"""入库并行流水线与自适应控制器。

结构：
- 文档 worker（线程，4～8 路自适应，默认从 4 开始）：从 SQLite 原子认领文档 → 执行转换/分诊/解析/切片/
  Embedding/落库/推送（各阶段由独立有界信号量限流：DOC 转换、OCR 进程池队列、Embedding 并发、FastGPT 推送并发）
  → 推送成功后把"索引确认"任务放入有界 index 队列（不阻塞文档 worker，继续认领下一份）；
- 索引 worker（独立线程池）：执行 wait_indexed 索引确认与最终一致性核对，完成后标 ready 或清理残留标 failed/retryable；
- 控制器线程：每 10 秒采样 CPU / RSS / 可用内存 / 各队列长度 / 状态计数 / SQLite busy / Embedding 429/5xx /
  FastGPT 429/5xx / OCR 队列等待 / 吞吐，按规则自适应调整文档并行度、Embedding/推送并发与 OCR 进程数，
  每次调整记录原因与前后值；
- 背压：下游信号量/队列满时上游阻塞等待（不无限创建线程/Future/协程）；文档待处理队列即 SQLite 中的
  uploaded/retryable 文档，由 worker 数量自然限流。
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil

from .. import db
from ..config import get_settings
from . import ingest

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class ResizableGate:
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

    def acquire(self, timeout: float | None = None, stop_event: threading.Event | None = None) -> bool:
        deadline = None if timeout is None else time.time() + timeout
        with self._cond:
            while self._active >= self._limit:
                if stop_event is not None and stop_event.is_set():
                    return False
                if deadline is not None and time.time() >= deadline:
                    return False
                self._cond.wait(timeout=0.5)
            if stop_event is not None and stop_event.is_set():
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify()


class IngestPipeline:
    def __init__(self) -> None:
        self.s = get_settings()
        self._started = False
        self._start_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._gate = ResizableGate(self.s.ingest_workers_start)
        self._index_queue: queue.Queue = queue.Queue(maxsize=max(1, int(self.s.ingest_index_queue_max)))
        self._threads: list[threading.Thread] = []
        self._controller_thread: threading.Thread | None = None
        self._metrics_dir = (Path(self.s.ingest_metrics_dir) if self.s.ingest_metrics_dir
                             else self.s.data_path / "metrics")
        self._metrics_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self.counters = {
            "docs_claimed": 0, "docs_ready": 0, "docs_failed": 0, "docs_retryable": 0,
            "index_submitted": 0, "index_done": 0, "index_failed": 0,
            "worker_errors": 0, "started_at": time.time(),
        }
        self._last_sample_epoch = time.time()
        self._last_completed = 0
        self._embed_max = int(self.s.ingest_embed_concurrency)
        self._push_max = int(self.s.ingest_push_concurrency)
        self._embed_prev = {"http_429": 0, "http_5xx": 0}
        self._push_prev = {"http_429": 0, "http_5xx": 0}
        self._sqlite_prev = 0
        self._cpu_high_streak = 0
        self._stable_streak = 0
        self._ocr_cooldown_until = 0.0
        self._embed_recover_streak = 0
        self._push_recover_streak = 0
        self._batch_id = ""

    # ------------------------------ 生命周期 ------------------------------
    @property
    def started(self) -> bool:
        return self._started

    def start(self) -> None:
        with self._start_lock:
            if self._started:
                return
            self._started = True
            self._stop.clear()
            try:
                rec = db.recover_stale_documents(self.s.ingest_claim_lease_seconds, self.s.ingest_max_attempts)
                if rec.get("recovered") or rec.get("exhausted"):
                    self._log_event("recover_stale", rec)
            except Exception as exc:  # noqa: BLE001
                log.warning("启动恢复过期任务失败: %s", exc)
            # 预热 OCR 进程池（后台，避免阻塞服务启动）
            threading.Thread(target=self._warmup_ocr, name="ocr-warmup", daemon=True).start()
            max_workers = max(self.s.ingest_workers_max, self.s.ingest_workers_start)
            for i in range(max_workers):
                t = threading.Thread(target=self._doc_worker_loop, args=(i,), name=f"ingest-doc-{i}", daemon=True)
                t.start()
                self._threads.append(t)
            for i in range(max(1, int(self.s.ingest_index_workers))):
                t = threading.Thread(target=self._index_worker_loop, args=(i,), name=f"ingest-index-{i}", daemon=True)
                t.start()
                self._threads.append(t)
            self._controller_thread = threading.Thread(target=self._controller_loop, name="ingest-controller", daemon=True)
            self._controller_thread.start()
            self._log_event("pipeline_started", {"workers_start": self.s.ingest_workers_start,
                                                 "workers_max": max_workers,
                                                 "ocr_processes": self.s.ingest_ocr_processes,
                                                 "embed_concurrency": self.s.ingest_embed_concurrency,
                                                 "push_concurrency": self.s.ingest_push_concurrency,
                                                 "index_workers": self.s.ingest_index_workers})

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._gate.set_limit(1 << 30)
        try:
            from .ocr import reset_ocr_pool

            reset_ocr_pool()
        except Exception:  # noqa: BLE001
            pass
        for t in self._threads:
            try:
                t.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        if self._controller_thread is not None:
            try:
                self._controller_thread.join(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
        self._threads = []
        self._controller_thread = None
        self._started = False

    def wake(self) -> None:
        self._wake.set()

    def _warmup_ocr(self) -> None:
        try:
            from .ocr import get_ocr_pool

            t0 = time.time()
            pool = get_ocr_pool()
            pool.warmup()
            self._log_event("ocr_warmup_done", {"elapsed_ms": round((time.time() - t0) * 1000, 1),
                                                "processes": pool.processes})
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR 预热失败: %s", exc)
            self._log_event("ocr_warmup_failed", {"error": str(exc)[:200]})

    # ------------------------------ 文档 worker ------------------------------
    def _doc_worker_loop(self, idx: int) -> None:
        worker_id = f"w{idx}-{threading.get_ident() % 10000}"
        while not self._stop.is_set():
            if not self._gate.acquire(timeout=0.5, stop_event=self._stop):
                continue
            try:
                doc = db.claim_next_document(worker_id, self._batch_id or None)
                if not doc:
                    self._wake.wait(timeout=0.15)
                    self._wake.clear()
                    continue
                doc_id = doc["id"]
                with self._stats_lock:
                    self.counters["docs_claimed"] += 1
                hb_stop = threading.Event()

                def hb_loop(doc_id=doc_id, worker_id=worker_id, hb_stop=hb_stop):
                    while not hb_stop.wait(self.s.ingest_heartbeat_seconds):
                        try:
                            db.heartbeat_document(doc_id, worker_id)
                        except Exception:  # noqa: BLE001
                            pass

                hb_thread = threading.Thread(target=hb_loop, name=f"hb-{doc_id[-6:]}", daemon=True)
                hb_thread.start()
                try:
                    res = ingest.process_claimed(doc_id, worker_id=worker_id, defer_index=True)
                except BaseException as exc:  # noqa: BLE001  （含 SystemExit：环境钩子等 BaseException 不得静默杀死 worker 线程）
                    with self._stats_lock:
                        self.counters["worker_errors"] += 1
                    log.exception("文档 %s 处理线程异常: %s", doc_id, exc)
                    try:
                        ingest._fail_document(doc_id, f"{type(exc).__name__}: {exc}",
                                              ingest.classify_error(str(exc)), True, {}, time.time(), stage="worker")
                    except Exception:  # noqa: BLE001
                        pass
                    res = None
                finally:
                    hb_stop.set()
                if isinstance(res, dict) and res.get("status") == "indexing":
                    job = {"doc_id": doc_id, "collection_id": res["collection_id"], "data_ids": res["data_ids"],
                           "probe_texts": res.get("probe_texts") or [], "timings": res.get("timings") or {},
                           "start_epoch": res.get("start_epoch") or time.time(), "worker_id": worker_id}
                    self._index_queue.put(job)  # 队列满时阻塞（背压）
                    with self._stats_lock:
                        self.counters["index_submitted"] += 1
                elif isinstance(res, dict):
                    st = res.get("status")
                    with self._stats_lock:
                        if st == "ready":
                            self.counters["docs_ready"] += 1
                        elif st == "failed":
                            self.counters["docs_failed"] += 1
                        elif st == "retryable":
                            self.counters["docs_retryable"] += 1
            except BaseException as exc:  # noqa: BLE001
                with self._stats_lock:
                    self.counters["worker_errors"] += 1
                log.exception("doc worker %s 异常: %s", worker_id, exc)
                time.sleep(0.5)
            finally:
                self._gate.release()
        log.warning("doc worker %s 退出（stop=%s）", worker_id, self._stop.is_set())

    # ------------------------------ 索引 worker ------------------------------
    def _index_worker_loop(self, idx: int) -> None:
        while not self._stop.is_set():
            try:
                job = self._index_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                doc = ingest.finish_indexing(job)
                st = (doc or {}).get("status")
                with self._stats_lock:
                    self.counters["index_done"] += 1
                    if st == "ready":
                        self.counters["docs_ready"] += 1
                    elif st == "failed":
                        self.counters["docs_failed"] += 1
                    elif st == "retryable":
                        self.counters["docs_retryable"] += 1
            except Exception as exc:  # noqa: BLE001
                with self._stats_lock:
                    self.counters["index_failed"] += 1
                log.exception("索引确认线程异常 doc=%s: %s", job.get("doc_id"), exc)
                try:
                    ingest._fail_document(job["doc_id"], f"索引确认异常: {type(exc).__name__}: {exc}",
                                          "fastgpt_sync_failed", True, job.get("timings") or {},
                                          float(job.get("start_epoch") or time.time()), stage="indexing")
                except Exception:  # noqa: BLE001
                    pass
            finally:
                self._index_queue.task_done()

    # ------------------------------ 控制器：采样 + 自适应 ------------------------------
    def _log_event(self, event: str, data: dict) -> None:
        try:
            rec = {"ts": _now(), "epoch": time.time(), "event": event, **data}
            with (self._metrics_dir / "pipeline_events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass

    def _log_adjustment(self, before: dict, after: dict, reason: str, snapshot: dict) -> None:
        try:
            rec = {"ts": _now(), "epoch": time.time(), "before": before, "after": after, "reason": reason,
                   "sample": {k: snapshot.get(k) for k in ("cpu_percent", "mem_avail_pct", "doc_target",
                                                           "doc_active", "pending", "embed", "push", "ocr")}}
            with (self._metrics_dir / "concurrency_adjustments.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._log_event("concurrency_adjust", rec)
        except Exception:  # noqa: BLE001
            pass

    def _collect_sample(self) -> dict:
        s = self.s
        from . import fastgpt_sync
        from .embedding import embedding_stats
        from .ocr import get_ocr_pool

        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        try:
            rss_mib = round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
        except Exception:  # noqa: BLE001
            rss_mib = 0.0
        status_counts = db.document_status_counts(self._batch_id or None)
        pending = status_counts.get("uploaded", 0) + status_counts.get("retryable", 0)
        active_docs = sum(status_counts.get(k, 0) for k in
                          ("claimed", "converting", "parsing", "chunking", "embedding", "syncing", "indexing"))
        try:
            ocr_snap = get_ocr_pool().snapshot()
        except Exception:  # noqa: BLE001
            ocr_snap = {}
        embed_snap = embedding_stats()
        push_snap = fastgpt_sync.push_stats()
        with self._stats_lock:
            counters = dict(self.counters)
        now = time.time()
        dt = max(0.001, now - self._last_sample_epoch)
        completed_now = status_counts.get("ready", 0) + status_counts.get("failed", 0)
        throughput = round((completed_now - self._last_completed) / dt * 60, 2)
        return {
            "ts": _now(), "epoch": now, "interval_s": round(dt, 2),
            "cpu_percent": cpu, "rss_mib": rss_mib,
            "mem_total_gb": round(vm.total / 1024**3, 1), "mem_avail_gb": round(vm.available / 1024**3, 1),
            "mem_avail_pct": round(vm.available / vm.total * 100, 1),
            "doc_target": self._gate.limit, "doc_active": self._gate.active,
            "index_queue": self._index_queue.qsize(), "index_queue_max": self._index_queue.maxsize,
            "status_counts": status_counts, "pending": pending, "active_docs": active_docs,
            "ready": status_counts.get("ready", 0), "failed": status_counts.get("failed", 0),
            "ocr": ocr_snap, "embed": embed_snap, "push": push_snap,
            "sqlite_busy_total": db.sqlite_busy_count(),
            "throughput_docs_per_min": throughput,
            "counters": counters,
            "batch_id": self._batch_id,
        }

    def _controller_loop(self) -> None:
        s = self.s
        psutil.cpu_percent(interval=None)
        while not self._stop.is_set():
            self._stop.wait(s.ingest_sample_interval)
            if self._stop.is_set():
                break
            try:
                sample = self._collect_sample()
                self._last_sample_epoch = sample["epoch"]
                self._last_completed = sample["ready"] + sample["failed"]
                with (self._metrics_dir / "resource_samples.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(sample, ensure_ascii=False) + "\n")
                if s.ingest_adaptive_enabled:
                    self._adapt(sample)
            except Exception as exc:  # noqa: BLE001
                log.warning("控制器采样/自适应异常: %s", exc)

    def _adapt(self, sample: dict) -> None:
        from .embedding import set_embedding_concurrency
        from . import fastgpt_sync
        from .ocr import get_ocr_pool

        s = self.s
        emb = sample.get("embed") or {}
        push = sample.get("push") or {}
        d_emb_429 = int(emb.get("http_429", 0)) - self._embed_prev["http_429"]
        d_emb_5xx = int(emb.get("http_5xx", 0)) - self._embed_prev["http_5xx"]
        d_push_429 = int(push.get("http_429", 0)) - self._push_prev["http_429"]
        d_push_5xx = int(push.get("http_5xx", 0)) - self._push_prev["http_5xx"]
        d_sqlite = int(sample.get("sqlite_busy_total", 0)) - self._sqlite_prev
        self._embed_prev = {"http_429": int(emb.get("http_429", 0)), "http_5xx": int(emb.get("http_5xx", 0))}
        self._push_prev = {"http_429": int(push.get("http_429", 0)), "http_5xx": int(push.get("http_5xx", 0))}
        self._sqlite_prev = int(sample.get("sqlite_busy_total", 0))

        before = {"doc_target": self._gate.limit, "embed_concurrency": emb.get("concurrency_limit"),
                  "push_concurrency": push.get("concurrency_limit"),
                  "ocr_processes": (sample.get("ocr") or {}).get("processes")}
        reasons: list[str] = []

        # 1) Embedding 429/5xx → 降并发；稳定且打满时逐级恢复
        cur_emb = int(emb.get("concurrency_limit") or self._embed_max)
        new_emb = cur_emb
        if d_emb_429 > 0 or d_emb_5xx > 0:
            new_emb = max(1, cur_emb - (2 if d_emb_429 >= 2 else 1))
            self._embed_recover_streak = 0
            reasons.append(f"Embedding 429/5xx 增加(429+{d_emb_429},5xx+{d_emb_5xx})，并发 {cur_emb}→{new_emb}")
        elif cur_emb < self._embed_max and int(emb.get("concurrency_active", 0)) >= cur_emb:
            self._embed_recover_streak += 1
            if self._embed_recover_streak >= 3:
                new_emb = min(self._embed_max, cur_emb + 1)
                self._embed_recover_streak = 0
                reasons.append(f"Embedding 连续 3 个采样无 429/5xx 且并发打满，恢复并发 {cur_emb}→{new_emb}")
        else:
            self._embed_recover_streak = 0
        if new_emb != cur_emb:
            set_embedding_concurrency(new_emb)

        # 2) FastGPT 推送 429/5xx → 降并发；稳定恢复
        cur_push = int(push.get("concurrency_limit") or self._push_max)
        new_push = cur_push
        if d_push_429 > 0 or d_push_5xx > 0:
            new_push = max(1, cur_push - 1)
            self._push_recover_streak = 0
            reasons.append(f"FastGPT 429/5xx 增加(429+{d_push_429},5xx+{d_push_5xx})，推送并发 {cur_push}→{new_push}")
        elif cur_push < self._push_max and int(push.get("active", 0)) >= cur_push:
            self._push_recover_streak += 1
            if self._push_recover_streak >= 3:
                new_push = min(self._push_max, cur_push + 1)
                self._push_recover_streak = 0
                reasons.append(f"FastGPT 连续 3 个采样无 429/5xx 且推送并发打满，恢复推送并发 {cur_push}→{new_push}")
        else:
            self._push_recover_streak = 0
        if new_push != cur_push:
            fastgpt_sync.set_push_concurrency(new_push)

        # 3) CPU / 内存 → 调整文档并行度与 OCR 进程数
        cpu = float(sample.get("cpu_percent") or 0)
        mem_pct = float(sample.get("mem_avail_pct") or 100)
        pending = int(sample.get("pending") or 0)
        active_docs = int(sample.get("active_docs") or 0)
        target = self._gate.limit
        new_target = target
        new_ocr = int((sample.get("ocr") or {}).get("processes") or s.ingest_ocr_processes)
        cur_ocr = new_ocr
        if cpu > s.ingest_cpu_high:
            self._cpu_high_streak += 1
        else:
            self._cpu_high_streak = 0
        if mem_pct < s.ingest_mem_low_pct:
            new_target = s.ingest_workers_min
            reasons.append(f"可用内存低于 {s.ingest_mem_low_pct}%（当前 {mem_pct}%），降文档并行至 {new_target}（OCR 进程池运行期不重建，避免中断在途 OCR 任务）")
            self._stable_streak = 0
        elif self._cpu_high_streak >= 2:
            if target > s.ingest_workers_min:
                new_target = max(s.ingest_workers_min, target - 1)
                reasons.append(f"CPU 连续 2 次采样 > {s.ingest_cpu_high}%（当前 {cpu}%），文档并行 {target}→{new_target}")
            # 注意：OCR 本身是 CPU 密集阶段，CPU 高不代表要减少 OCR 进程（OCR 进程数由队列等待与内存驱动）
            self._stable_streak = 0
        elif d_sqlite > 0:
            if target > s.ingest_workers_min:
                new_target = max(s.ingest_workers_min, target - 1)
                reasons.append(f"SQLite busy/locked 增加 {d_sqlite} 次，文档并行 {target}→{new_target}")
            self._stable_streak = 0
        else:
            # 资源稳定且队列持续积压 → 逐步提高文档并行度（不超过 max）
            if pending > active_docs and cpu < 75 and mem_pct > 25:
                self._stable_streak += 1
                if self._stable_streak >= 2 and target < s.ingest_workers_max:
                    new_target = min(s.ingest_workers_max, target + 1)
                    self._stable_streak = 0
                    reasons.append(f"资源稳定且待处理队列积压(pending={pending},active={active_docs})，文档并行 {target}→{new_target}")
                # OCR 进程数由配置决定，运行期不重建进程池（避免在途 OCR future 被中断）
            else:
                self._stable_streak = 0
        if new_target != target:
            self._gate.set_limit(new_target)
        # 运行期不调整 OCR 进程池（保持进程稳定，OCR 并发由独立进程池与队列背压控制）
        new_ocr = cur_ocr
        if reasons:
            after = {"doc_target": self._gate.limit, "embed_concurrency": new_emb,
                     "push_concurrency": new_push, "ocr_processes": new_ocr}
            self._log_adjustment(before, after, "；".join(reasons), sample)

    # ------------------------------ 对外状态 ------------------------------
    def set_batch(self, batch_id: str) -> None:
        self._batch_id = batch_id or ""
        self.wake()

    def snapshot(self) -> dict:
        from . import fastgpt_sync
        from .embedding import embedding_stats
        from .ocr import get_ocr_pool

        try:
            ocr_snap = get_ocr_pool().snapshot()
        except Exception:  # noqa: BLE001
            ocr_snap = {}
        with self._stats_lock:
            counters = dict(self.counters)
        return {
            "started": self._started, "batch_id": self._batch_id,
            "doc_workers": {"target": self._gate.limit, "active": self._gate.active,
                            "min": self.s.ingest_workers_min, "max": self.s.ingest_workers_max},
            "index_queue": {"size": self._index_queue.qsize(), "max": self._index_queue.maxsize,
                            "workers": self.s.ingest_index_workers},
            "ocr": ocr_snap, "embed": embedding_stats(), "push": fastgpt_sync.push_stats(),
            "sqlite_busy_total": db.sqlite_busy_count(),
            "status_counts": db.document_status_counts(self._batch_id or None),
            "counters": counters,
            "config": {
                "workers_start": self.s.ingest_workers_start, "workers_min": self.s.ingest_workers_min,
                "workers_max": self.s.ingest_workers_max, "ocr_processes": self.s.ingest_ocr_processes,
                "ocr_queue_max": self.s.ingest_ocr_queue_max, "embed_concurrency": self.s.ingest_embed_concurrency,
                "push_concurrency": self.s.ingest_push_concurrency, "index_workers": self.s.ingest_index_workers,
                "index_queue_max": self.s.ingest_index_queue_max, "sample_interval": self.s.ingest_sample_interval,
                "max_attempts": self.s.ingest_max_attempts, "claim_lease_seconds": self.s.ingest_claim_lease_seconds,
            },
        }


_pipeline: IngestPipeline | None = None
_pipeline_lock = threading.Lock()


def get_pipeline() -> IngestPipeline:
    global _pipeline
    if _pipeline is None:
        with _pipeline_lock:
            if _pipeline is None:
                _pipeline = IngestPipeline()
    return _pipeline


def reset_pipeline() -> None:
    global _pipeline
    if _pipeline is not None:
        try:
            _pipeline.stop()
        except Exception:  # noqa: BLE001
            pass
    _pipeline = None
