import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture()
def temp_app(tmp_path, monkeypatch):
    """使用临时 DATA_DIR 的隔离存储（不触碰真实数据）。"""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    # 单测严禁触碰真实 FastGPT 底座：关闭混合架构同步与集合 GC（隔离测试数据）
    monkeypatch.setenv("RAG_HYBRID_ENABLED", "false")
    monkeypatch.setenv("RAG_HYBRID_GC", "false")
    from app import db
    from app.config import get_settings

    get_settings.cache_clear()
    if db._conn is not None:
        try:
            db._conn.close()
        except Exception:
            pass
    db._conn = None
    yield db
    if db._conn is not None:
        db._conn.close()
    db._conn = None
    get_settings.cache_clear()
