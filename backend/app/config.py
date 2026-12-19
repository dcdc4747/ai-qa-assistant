"""应用配置：全部从环境变量 / deploy/.env 读取，密钥不进代码。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_DIR / "deploy" / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.0
    llm_max_tokens: int = 2048
    llm_timeout: float = 90.0

    # Embedding
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_dim: int = 1024
    embedding_batch_size: int = 16

    # Rerank
    rerank_base_url: str = ""
    rerank_api_key: str = ""
    rerank_model: str = ""
    rerank_enabled: bool = True

    # Retrieval（旧参数保留兼容；新分层检索使用下方 *_V2 参数，环境变量名见字段名大写）
    top_k: int = 8
    rerank_top_n: int = 5
    bm25_weight: float = 0.5

    # 分层检索 / 重排 / 相邻扩展（P0-1/P0-2/P1-3）
    vector_top_k: int = 30
    bm25_top_k: int = 30
    merged_candidate_max: int = 50
    rerank_top_k: int = 10
    final_evidence_max: int = 10
    layered_retrieval_enabled: bool = True
    rerank_max_candidates: int = 30
    neighbor_expand_enabled: bool = True
    neighbor_expand_side: int = 1
    # 查询改写 / 意图 / 多轮（P1-1/P1-2/P1-4）
    query_rewrite_enabled: bool = True
    query_rewrite_max: int = 3          # 总检索查询数上限（含原始问题），即最多 2 条改写
    rescue_retrieval_rounds: int = 2
    intent_confidence_threshold: float = 0.65
    coreference_auto_threshold: float = 0.85
    coreference_clarify_threshold: float = 0.65
    session_history_turns: int = 5
    audit_log_enabled: bool = True

    # RAG base platform
    rag_platform: str = "fastgpt"
    rag_url: str = "http://localhost:3000"
    rag_api_key: str = ""
    # 显示模式（仅影响展示与接口返回字段，不砍内部校验）：
    #   demo（默认）/ internal：返回并展示 citations、evidence、claims、conflicts、warnings；
    #   customer：/api/chat/ask 与 /api/eval/* 响应剥离出处/证据字段，界面仅显示回答与人话拒答原因。
    display_mode: str = "demo"

    # 混合架构：薄层解析/OCR 切片经 pushData 灌入 FastGPT，检索走 FastGPT
    rag_hybrid_enabled: bool = False
    rag_dataset_id: str = ""
    rag_collection_id: str = ""
    # 是否允许清理混合专用数据集里未被当前映射引用的旧集合（仅当该数据集为本项目专用时开启）
    rag_hybrid_gc: bool = False

    # 旧版 .doc 转换（LibreOffice headless 容器）
    libreoffice_enabled: bool = True
    libreoffice_image: str = "kb-lo-convert:7.x"
    libreoffice_timeout: int = 180
    # 常驻转换容器（避免每份 .doc 重新 docker run 冷启动）；失败时回退独立 docker run
    libreoffice_resident: bool = True
    libreoffice_container: str = "kb-lo-worker"

    # ---------------- 入库流水线 / 并发 / 自适应（全部可配置） ----------------
    ingest_pipeline_enabled: bool = True
    ingest_workers_start: int = 4          # 默认从 4 路开始
    ingest_workers_min: int = 4
    ingest_workers_max: int = 8            # 自适应上限，不无条件固定 8
    ingest_doc_queue_max: int = 16         # 文档队列（在途 + 待认领）容量提示
    ingest_ocr_processes: int = 2          # OCR 独立进程池进程数
    ingest_ocr_processes_min: int = 1
    ingest_ocr_processes_max: int = 4
    ingest_ocr_queue_max: int = 32         # OCR 有界队列
    ingest_ocr_intra_threads: int = 2      # 每个 OCR 进程 ORT intra-op 线程（实测 2 优于 1）
    ingest_ocr_dpi: int = 150              # 扫描页渲染 DPI
    ingest_ocr_recycle_tasks: int = 60     # 每个 OCR 进程处理多少页后回收重建（防止 ORT/内存长期增长）
    ingest_convert_concurrency: int = 2    # DOC 转换并发（LibreOffice 自身多线程，避免与 OCR 争抢 CPU）
    ingest_embed_concurrency: int = 4      # Embedding 并发请求数
    ingest_push_concurrency: int = 2       # FastGPT pushData 并发
    ingest_index_workers: int = 4          # 索引确认独立线程池
    ingest_index_queue_max: int = 32       # 索引确认队列容量
    ingest_max_attempts: int = 3           # 最大尝试次数（含首次）
    ingest_claim_lease_seconds: int = 90   # 认领租约：超过未心跳视为过期可恢复
    ingest_heartbeat_seconds: float = 5.0
    ingest_sample_interval: float = 10.0   # 资源/队列采样间隔（秒）
    ingest_adaptive_enabled: bool = True
    ingest_metrics_dir: str = ""           # 留空则使用 data_dir/metrics
    # 自适应阈值
    ingest_cpu_high: float = 85.0
    ingest_mem_low_pct: float = 15.0
    ingest_backlog_grow_seconds: int = 30

    # FastGPT 推送与索引确认
    fastgpt_push_batch_size: int = 100     # pushData 单次条数（FastGPT 上限 200）
    fastgpt_index_timeout: float = 150.0
    fastgpt_probe_topk: int = 50           # 探针检索 topk（FastGPT 单次上限 <200）
    fastgpt_index_verify_samples: int = 8  # 逐切片索引状态核对抽样数
    fastgpt_probe_required_ratio: float = 0.5  # 有效探针命中比例下限（且至少 1 条）
    fastgpt_collection_wait_seconds: float = 20.0

    # 页面分诊
    triage_enabled: bool = True
    triage_text_min_chars: int = 40
    triage_bad_ratio_max: float = 0.05
    triage_table_drawings_min: int = 4
    triage_image_area_min: float = 0.05
    triage_dpi: int = 150

    # Storage / data dir
    data_dir: str = "./data"

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = (BACKEND_DIR / p).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_base_url and self.embedding_api_key and self.embedding_model)

    @property
    def rerank_configured(self) -> bool:
        return bool(self.rerank_base_url and self.rerank_api_key and self.rerank_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
