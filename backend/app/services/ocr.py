"""真实 OCR 封装（RapidOCR / PP-OCR onnxruntime 本地推理）。

并发安全设计：
- 推理优先走独立 OCR 进程池（multiprocessing spawn）：每个 worker 进程独立初始化 RapidOCR 与
  ONNX Runtime session（intra-op 线程数可配置，避免多进程线程过度叠加），进程内复用模型；
- 父进程侧用有界信号量限制在途任务数（背压），任务记录文档 ID / 页码 / 耗时 / 失败原因；
- 兼容接口 ocr_image_bytes / ocr_image_file 仍可用：进程内单例 + 推理锁（不允许多线程并发调用同一实例）。
"""
from __future__ import annotations

import atexit
import io
import logging
import os
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

_engine = None
_lock = threading.Lock()          # 初始化锁
_infer_lock = threading.Lock()    # 进程内推理串行锁（RapidOCR/ORT 实例不保证线程安全）
_pool: "OcrPool | None" = None


@dataclass
class OcrLine:
    text: str
    score: float


@dataclass
class OcrResult:
    lines: list[OcrLine] = field(default_factory=list)
    engine: str = "rapidocr-onnxruntime"

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines if l.text.strip())

    @property
    def avg_conf(self) -> float:
        scores = [l.score for l in self.lines if l.text.strip()]
        return round(sum(scores) / len(scores), 4) if scores else 0.0

    @property
    def min_conf(self) -> float:
        scores = [l.score for l in self.lines if l.text.strip()]
        return round(min(scores), 4) if scores else 0.0


def _get_engine():
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                from rapidocr_onnxruntime import RapidOCR

                _engine = RapidOCR()
    return _engine


def ocr_image_bytes(image_bytes: bytes) -> OcrResult:
    """对图片字节做真实 OCR（进程内单例 + 推理锁）。失败抛出异常，由上层标记文档失败。"""
    import numpy as np
    from PIL import Image

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    arr = np.array(img)
    engine = _get_engine()
    with _infer_lock:
        result, _ = engine(arr)
    res = OcrResult()
    if not result:
        return res
    for item in result:
        try:
            text = str(item[1]).strip()
            score = float(item[2])
        except Exception:  # noqa: BLE001
            continue
        if text:
            res.lines.append(OcrLine(text=text, score=score))
    return res


def ocr_image_file(path: str | Path) -> OcrResult:
    return ocr_image_bytes(Path(path).read_bytes())


# ============================== OCR 进程池 ==============================
def _patch_ort_threads(intra_threads: int) -> None:
    """限制 RapidOCR 内部 ONNX Runtime 会话线程数（每个进程独立 session）。"""
    try:
        import onnxruntime as ort
        import rapidocr_onnxruntime.utils as ru

        if getattr(ru, "_kb_patched", False):
            return
        orig = ru.InferenceSession

        def make_session(path_or_bytes, sess_options=None, *args, **kwargs):  # noqa: ANN001
            if sess_options is None:
                sess_options = ort.SessionOptions()
            sess_options.intra_op_num_threads = max(1, int(intra_threads))
            sess_options.inter_op_num_threads = 1
            sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            return orig(path_or_bytes, sess_options, *args, **kwargs)

        ru.InferenceSession = make_session
        ru._kb_patched = True
    except Exception as exc:  # noqa: BLE001
        log.warning("设置 OCR 线程数失败（继续使用默认值）: %s", exc)


_WORKER_ENGINE = None


def _ocr_worker_init(intra_threads: int) -> None:
    global _WORKER_ENGINE
    try:
        os.environ.setdefault("OMP_NUM_THREADS", str(max(1, int(intra_threads))))
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        os.environ.setdefault("MKL_NUM_THREADS", "1")
        try:
            import cv2

            cv2.setNumThreads(1)  # 防止 OpenCV 预处理在多进程里再开满核线程导致争用
        except Exception:  # noqa: BLE001
            pass
        _patch_ort_threads(intra_threads)
        from rapidocr_onnxruntime import RapidOCR

        _WORKER_ENGINE = RapidOCR()
    except Exception as exc:  # noqa: BLE001
        _WORKER_ENGINE = None
        raise RuntimeError(f"OCR worker 初始化失败: {exc}") from exc


def _ocr_worker_run(payload: bytes) -> dict:
    """子进程入口：对图片字节做 OCR，返回可序列化结果。"""
    t0 = time.time()
    try:
        if _WORKER_ENGINE is None:
            raise RuntimeError("OCR worker 未初始化")
        import numpy as np
        from PIL import Image

        img = Image.open(io.BytesIO(payload)).convert("RGB")
        arr = np.array(img)
        result, _ = _WORKER_ENGINE(arr)
        lines = []
        for item in result or []:
            try:
                text = str(item[1]).strip()
                score = float(item[2])
            except Exception:  # noqa: BLE001
                continue
            if text:
                lines.append([text, score])
        return {"ok": True, "lines": lines, "elapsed_ms": round((time.time() - t0) * 1000, 1),
                "error": "", "pid": os.getpid()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "lines": [], "elapsed_ms": round((time.time() - t0) * 1000, 1),
                "error": f"{type(exc).__name__}: {exc}", "pid": os.getpid()}


def _blank_png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class OcrPool:
    """有界并发 OCR 进程池（spawn，Windows 兼容）。"""

    def __init__(self, processes: int = 2, queue_max: int = 32, intra_threads: int = 1,
                 recycle_tasks: int = 0) -> None:
        self.processes = max(1, int(processes))
        self.queue_max = max(1, int(queue_max))
        self.intra_threads = max(1, int(intra_threads))
        self.recycle_after = max(0, int(recycle_tasks)) * self.processes
        self._done_since_recycle = 0
        self._recycling = False
        self._sem = threading.Semaphore(self.queue_max)
        self._executor: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._stats_lock = threading.Lock()
        self.stats = {"submitted": 0, "done": 0, "failed": 0, "queue_wait_ms_total": 0.0,
                      "ocr_ms_total": 0.0, "peak_inflight": 0, "inflight": 0, "queue_rejected": 0}

    def _ensure(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._executor is None:
                import multiprocessing as mp
                from concurrent.futures import ProcessPoolExecutor

                self._executor = ProcessPoolExecutor(
                    max_workers=self.processes, mp_context=mp.get_context("spawn"),
                    initializer=_ocr_worker_init, initargs=(self.intra_threads,),
                )
            return self._executor

    def warmup(self) -> None:
        """启动全部 worker 并完成模型加载（预热），避免首份文档承担冷启动。"""
        try:
            futs = [self._ensure().submit(_ocr_worker_run, _blank_png_bytes()) for _ in range(self.processes)]
            for f in futs:
                f.result(timeout=120)
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR 进程池预热失败（将在首次调用时重试）: %s", exc)

    def submit(self, image_bytes: bytes, meta: dict | None = None) -> Future:
        """提交 OCR 任务；队列满时阻塞等待（背压）。返回 Future[dict]。"""
        if self._closed:
            raise RuntimeError("OCR 进程池已关闭")
        t_wait = time.time()
        acquired = self._sem.acquire(timeout=600)
        if not acquired:
            with self._stats_lock:
                self.stats["queue_rejected"] += 1
            raise RuntimeError("OCR 队列持续满载（等待 >600s），拒绝新任务")
        wait_ms = (time.time() - t_wait) * 1000
        try:
            ex = self._ensure()
            fut = ex.submit(_ocr_worker_run, image_bytes)
        except Exception:
            self._sem.release()
            raise
        with self._stats_lock:
            self.stats["submitted"] += 1
            self.stats["inflight"] += 1
            self.stats["queue_wait_ms_total"] += wait_ms
            self.stats["peak_inflight"] = max(self.stats["peak_inflight"], self.stats["inflight"])

        def _done(f: Future) -> None:
            self._sem.release()
            need_recycle = False
            with self._stats_lock:
                self.stats["inflight"] = max(0, self.stats["inflight"] - 1)
                try:
                    res = f.result()
                    if res.get("ok"):
                        self.stats["done"] += 1
                        self.stats["ocr_ms_total"] += float(res.get("elapsed_ms") or 0)
                    else:
                        self.stats["failed"] += 1
                except Exception:  # noqa: BLE001
                    self.stats["failed"] += 1
                self._done_since_recycle += 1
                if (self.recycle_after and self._done_since_recycle >= self.recycle_after
                        and self.stats["inflight"] == 0 and not self._recycling and not self._closed):
                    self._recycling = True
                    need_recycle = True
            if need_recycle:
                threading.Thread(target=self._recycle_workers, name="ocr-recycle", daemon=True).start()

        fut.add_done_callback(_done)
        if meta:
            fut.kb_meta = meta  # type: ignore[attr-defined]
        return fut

    def run(self, image_bytes: bytes, timeout: float = 600.0) -> OcrResult:
        fut = self.submit(image_bytes)
        res = fut.result(timeout=timeout)
        return result_from_worker(res)

    def _recycle_workers(self) -> None:
        """回收并重建 OCR 进程池（仅在无在途任务时调用），释放长期累积的内存。"""
        try:
            with self._lock:
                old = self._executor
                self._executor = None
                self._done_since_recycle = 0
            if old is not None:
                old.shutdown(wait=False, cancel_futures=False)
            log.info("OCR 进程池回收重建（累计完成任务达到阈值 %s）", self.recycle_after)
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR 进程池回收失败: %s", exc)
        finally:
            self._recycling = False

    def resize(self, processes: int) -> None:
        processes = max(1, int(processes))
        if processes == self.processes:
            return
        old = self._executor
        with self._lock:
            self.processes = processes
            self._executor = None
        if old is not None:
            old.shutdown(wait=False, cancel_futures=False)
        self._ensure()

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            ex = self._executor
            self._executor = None
        if ex is not None:
            ex.shutdown(wait=True, cancel_futures=True)

    def snapshot(self) -> dict:
        with self._stats_lock:
            s = dict(self.stats)
        s.update({"processes": self.processes, "queue_max": self.queue_max, "intra_threads": self.intra_threads})
        return s


def result_from_worker(res: dict) -> OcrResult:
    out = OcrResult()
    if not res.get("ok"):
        raise RuntimeError(f"OCR 失败: {res.get('error')}")
    for t, sc in res.get("lines") or []:
        out.lines.append(OcrLine(text=str(t), score=float(sc)))
    return out


def get_ocr_pool() -> OcrPool:
    global _pool
    if _pool is None:
        from ..config import get_settings

        s = get_settings()
        _pool = OcrPool(processes=s.ingest_ocr_processes, queue_max=s.ingest_ocr_queue_max,
                        intra_threads=s.ingest_ocr_intra_threads,
                        recycle_tasks=getattr(s, "ingest_ocr_recycle_tasks", 60))
    return _pool


def reset_ocr_pool() -> None:
    global _pool
    if _pool is not None:
        try:
            _pool.shutdown()
        except Exception:  # noqa: BLE001
            pass
    _pool = None


atexit.register(lambda: reset_ocr_pool())
