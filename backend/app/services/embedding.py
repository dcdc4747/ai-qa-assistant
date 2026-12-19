"""Embedding 服务：OpenAI 兼容 /embeddings 接口（当前为硅基流动 BAAI/bge-m3）。

并发与保护：
- 模块级共享 httpx.Client（连接池复用），跨文档/跨批次用全局信号量控制并发请求数（可配置/自适应调整）；
- 单文档内多个 batch 并发提交，返回顺序与输入顺序严格一致；
- 校验返回数量、向量维度、数值有效性（NaN/Inf 视为失败）；
- 最多 5 次重试，429/5xx 指数退避（尊重 Retry-After）；400 或返回条数不符时二分拆分；
- 每次请求记录：请求条数、batch_size、并发数、耗时、HTTP 状态、重试次数、拆分次数、返回数量、维度、失败原因。
失败必须显式抛错，由调用方把文档标记失败；绝不静默跳过向量。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)


class EmbeddingError(Exception):
    pass


class _AdaptiveSemaphore:
    """可动态调整并发上限的信号量（自适应控制器用）。"""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._cond = threading.Condition()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        with self._cond:
            return self._active

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self._limit = max(1, int(limit))
            self._cond.notify_all()

    def acquire(self) -> None:
        with self._cond:
            while self._active >= self._limit:
                self._cond.wait(timeout=1.0)
            self._active += 1

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify()


_state_lock = threading.Lock()
_client: httpx.Client | None = None
_sem: _AdaptiveSemaphore | None = None
_counters_lock = threading.Lock()
_counters: dict = {
    "requests": 0, "success": 0, "failed": 0, "retries": 0, "splits": 0,
    "http_429": 0, "http_5xx": 0, "http_4xx_other": 0, "batches_input": 0, "vectors_returned": 0,
    "total_ms": 0.0, "max_concurrency_observed": 0,
}
_log_lock = threading.Lock()


def _get_settings():
    return get_settings()


def _get_client() -> httpx.Client:
    global _client
    if _client is None:
        with _state_lock:
            if _client is None:
                _client = httpx.Client(
                    timeout=httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=30.0),
                    limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
                )
    return _client


def _get_sem() -> _AdaptiveSemaphore:
    global _sem
    if _sem is None:
        with _state_lock:
            if _sem is None:
                _sem = _AdaptiveSemaphore(get_settings().ingest_embed_concurrency)
    return _sem


def set_embedding_concurrency(n: int) -> None:
    _get_sem().set_limit(max(1, int(n)))


def embedding_stats() -> dict:
    sem = _get_sem()
    with _counters_lock:
        c = dict(_counters)
    c.update({"concurrency_limit": sem.limit, "concurrency_active": sem.active,
              "batch_size": get_settings().embedding_batch_size})
    return c


def reset_embedding_counters() -> None:
    with _counters_lock:
        for k in _counters:
            _counters[k] = 0 if isinstance(_counters[k], int) else 0.0


def _metrics_log_path() -> Path | None:
    try:
        s = get_settings()
        base = Path(s.ingest_metrics_dir) if s.ingest_metrics_dir else s.data_path / "metrics"
        base.mkdir(parents=True, exist_ok=True)
        return base / "embedding_requests.jsonl"
    except Exception:  # noqa: BLE001
        return None


def _log_request(rec: dict) -> None:
    p = _metrics_log_path()
    if not p:
        return
    try:
        line = json.dumps(rec, ensure_ascii=False)
        with _log_lock:
            with p.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


class EmbeddingService:
    def __init__(self) -> None:
        self.s = get_settings()

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.s.embedding_configured:
            raise EmbeddingError("Embedding 模型未配置（EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL）")
        if not texts:
            return []
        batch_size = max(1, self.s.embedding_batch_size)
        cleaned = [self._clean(t)[:6000] or " " for t in texts]
        batches = [cleaned[i:i + batch_size] for i in range(0, len(cleaned), batch_size)]
        results: list[list[list[float]] | None] = [None] * len(batches)
        errors: list[Exception] = []
        max_workers = min(len(batches), max(1, _get_sem().limit))

        def run_batch(idx: int, batch: list[str]) -> None:
            try:
                results[idx] = self._embed_batch_resilient(batch, batch_size)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        if max_workers <= 1 or len(batches) == 1:
            for i, b in enumerate(batches):
                run_batch(i, b)
        else:
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="embed") as ex:
                futs = [ex.submit(run_batch, i, b) for i, b in enumerate(batches)]
                for f in futs:
                    f.result()
        if errors:
            raise errors[0]
        vectors: list[list[float]] = []
        for part in results:
            if part is None:
                raise EmbeddingError("Embedding 批次结果缺失")
            vectors.extend(part)
        if len(vectors) != len(texts):
            raise EmbeddingError(f"Embedding 总数不符：请求 {len(texts)} 条，得到 {len(vectors)} 条")
        return vectors

    @staticmethod
    def _clean(t: str) -> str:
        # 去除 NUL/控制字符（零宽/控制符可能触发上游 400 parameter invalid），保留换行与常规空白
        return "".join(ch for ch in (t or "") if ch in "\n\t " or ord(ch) >= 32)

    def _embed_batch_resilient(self, batch: list[str], orig_batch_size: int, depth: int = 0) -> list[list[float]]:
        """正常整批调用；上游返回 400（参数校验，常见于批次中个别文本异常）时二分拆分定位，单条仍失败则如实抛错。"""
        try:
            return self._use_batch(batch, orig_batch_size)
        except EmbeddingError as exc:
            if len(batch) > 1 and ("HTTP 400" in str(exc) or "返回条数不符" in str(exc)):
                log.warning("Embedding 批次(%s 条)失败，二分拆分重试：%s", len(batch), str(exc)[:160])
                with _counters_lock:
                    _counters["splits"] += 1
                mid = len(batch) // 2
                return self._embed_batch_resilient(batch[:mid], orig_batch_size, depth + 1) + \
                    self._embed_batch_resilient(batch[mid:], orig_batch_size, depth + 1)
            raise

    def _use_batch(self, batch: list[str], orig_batch_size: int) -> list[list[float]]:
        data, http_status, elapsed_ms, retries = self._request_with_retry(batch, orig_batch_size)
        items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
        if len(items) != len(batch):
            raise EmbeddingError(f"Embedding 返回条数不符：请求 {len(batch)} 条，返回 {len(items)} 条")
        out: list[list[float]] = []
        expected_dim = int(self.s.embedding_dim or 0)
        for it in items:
            vec = it.get("embedding")
            if not vec:
                raise EmbeddingError("Embedding 返回空向量")
            if expected_dim and len(vec) != expected_dim:
                raise EmbeddingError(f"Embedding 向量维度不符：期望 {expected_dim}，实际 {len(vec)}")
            if not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in vec):
                raise EmbeddingError("Embedding 返回向量包含非法数值（NaN/Inf/非数值）")
            out.append(vec)
        with _counters_lock:
            _counters["batches_input"] += len(batch)
            _counters["vectors_returned"] += len(out)
        return out

    def _request_with_retry(self, batch: list[str], orig_batch_size: int) -> tuple[dict, int, float, int]:
        url = self.s.embedding_base_url.rstrip("/") + "/embeddings"
        headers = {"Authorization": f"Bearer {self.s.embedding_api_key}", "Content-Type": "application/json"}
        payload = {"model": self.s.embedding_model, "input": batch, "encoding_format": "float"}
        client = _get_client()
        sem = _get_sem()
        last_err: Exception | None = None
        for attempt in range(5):
            sem.acquire()
            t0 = time.time()
            status = 0
            err_text = ""
            try:
                with _counters_lock:
                    _counters["requests"] += 1
                    _counters["max_concurrency_observed"] = max(_counters["max_concurrency_observed"],
                                                                sem.active)
                resp = client.post(url, headers=headers, json=payload)
                elapsed_ms = round((time.time() - t0) * 1000, 1)
                status = resp.status_code
                if status == 429 or status >= 500:
                    if status == 429:
                        with _counters_lock:
                            _counters["http_429"] += 1
                    else:
                        with _counters_lock:
                            _counters["http_5xx"] += 1
                    wait = min(2 ** attempt * 2, 30)
                    ra = resp.headers.get("Retry-After")
                    if ra and ra.isdigit():
                        wait = min(int(ra), 40)
                    log.warning("Embedding 限流/服务端错误 %s，%.1fs 后重试（第 %s 次）", status, wait, attempt + 1)
                    err_text = f"HTTP {status}: {resp.text[:200]}"
                    last_err = EmbeddingError(err_text)
                    _log_request({"ts": time.time(), "kind": "embed", "batch_size": len(batch),
                                  "orig_batch_size": orig_batch_size, "concurrency_limit": sem.limit,
                                  "elapsed_ms": elapsed_ms, "http_status": status, "attempt": attempt + 1,
                                  "retries": attempt, "returned": 0, "dim": 0, "ok": False, "error": err_text})
                    if attempt < 4:
                        sem.release()
                        with _counters_lock:
                            _counters["retries"] += 1
                        time.sleep(wait)
                        continue
                    raise last_err
                if status >= 400:
                    with _counters_lock:
                        _counters["http_4xx_other"] += 1
                    err_text = f"Embedding 调用失败 HTTP {status}: {resp.text[:300]}"
                    _log_request({"ts": time.time(), "kind": "embed", "batch_size": len(batch),
                                  "orig_batch_size": orig_batch_size, "concurrency_limit": sem.limit,
                                  "elapsed_ms": elapsed_ms, "http_status": status, "attempt": attempt + 1,
                                  "retries": attempt, "returned": 0, "dim": 0, "ok": False, "error": err_text[:300]})
                    raise EmbeddingError(err_text)
                data = resp.json()
                with _counters_lock:
                    _counters["success"] += 1
                    _counters["total_ms"] += elapsed_ms
                items = data.get("data") or []
                dim = len(items[0].get("embedding") or []) if items else 0
                _log_request({"ts": time.time(), "kind": "embed", "batch_size": len(batch),
                              "orig_batch_size": orig_batch_size, "concurrency_limit": sem.limit,
                              "elapsed_ms": elapsed_ms, "http_status": status, "attempt": attempt + 1,
                              "retries": attempt, "returned": len(items), "dim": dim, "ok": True, "error": ""})
                sem.release()
                return data, status, elapsed_ms, attempt
            except httpx.HTTPError as exc:
                elapsed_ms = round((time.time() - t0) * 1000, 1)
                last_err = exc
                with _counters_lock:
                    _counters["failed"] += 1
                _log_request({"ts": time.time(), "kind": "embed", "batch_size": len(batch),
                              "orig_batch_size": orig_batch_size, "concurrency_limit": sem.limit,
                              "elapsed_ms": elapsed_ms, "http_status": status, "attempt": attempt + 1,
                              "retries": attempt, "returned": 0, "dim": 0, "ok": False,
                              "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                try:
                    sem.release()
                except Exception:  # noqa: BLE001
                    pass
                if attempt < 4:
                    with _counters_lock:
                        _counters["retries"] += 1
                    time.sleep(min(2 ** attempt, 10))
                    continue
                break
            except Exception:
                try:
                    sem.release()
                except Exception:  # noqa: BLE001
                    pass
                raise
        with _counters_lock:
            _counters["failed"] += 1
        raise EmbeddingError(f"Embedding 调用重试 5 次仍失败: {last_err}")

    def embed_query(self, text: str) -> list[float]:
        return self.embed([text])[0]
