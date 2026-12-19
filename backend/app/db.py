"""SQLite 存储层：文档、切片、测试题、测试结果。"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import get_settings

_LOCK = threading.RLock()
_conn: sqlite3.Connection | None = None
# 任何写入后自增，用于让检索缓存失效
STORE_VERSION = 0
SQLITE_BUSY_COUNT = 0


def sqlite_busy_count() -> int:
    return int(SQLITE_BUSY_COUNT)


def _commit(conn: sqlite3.Connection, retries: int = 3) -> None:
    """提交事务；遇到 SQLite busy/locked 记录计数并短暂重试（不掩盖其他错误）。"""
    global SQLITE_BUSY_COUNT
    import time as _time

    for i in range(retries + 1):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and i < retries:
                SQLITE_BUSY_COUNT += 1
                _time.sleep(0.05 * (i + 1))
                continue
            if "locked" in msg or "busy" in msg:
                SQLITE_BUSY_COUNT += 1
            raise


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_tls = threading.local()


def _open_conn() -> sqlite3.Connection:
    db_path = get_settings().data_path / "app.db"
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    with _LOCK:
        _init_schema(conn)
    return conn


def get_conn() -> sqlite3.Connection:
    """每线程独立连接（WAL 下读并发、写串行），主线程连接保留在模块级 _conn 以兼容既有测试/工具。"""
    global _conn
    if threading.current_thread() is threading.main_thread():
        if _conn is None:
            _conn = _open_conn()
        return _conn
    conn = getattr(_tls, "conn", None)
    if conn is None:
        conn = _open_conn()
        _tls.conn = conn
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'uploaded',
            progress INTEGER NOT NULL DEFAULT 0,
            error TEXT DEFAULT '',
            year TEXT DEFAULT '',
            version TEXT DEFAULT '',
            source_status TEXT DEFAULT 'active',
            access_level TEXT DEFAULT 'team',
            upload_time TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            meta TEXT DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS chunks (
            id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            type TEXT NOT NULL DEFAULT 'text',
            question TEXT DEFAULT '',
            answer TEXT DEFAULT '',
            text TEXT NOT NULL,
            page INTEGER DEFAULT 0,
            section TEXT DEFAULT '',
            ocr_conf REAL,
            embed BLOB,
            dim INTEGER DEFAULT 0,
            meta TEXT DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
        CREATE TABLE IF NOT EXISTS fastgpt_map (
            data_id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL,
            chunk_id TEXT NOT NULL,
            meta TEXT DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_fgmap_doc ON fastgpt_map(doc_id);
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            state TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS session_turns (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            turn_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            normalized_question TEXT DEFAULT '',
            resolved_question TEXT DEFAULT '',
            answer TEXT DEFAULT '',
            evidence_status TEXT DEFAULT '',
            refused INTEGER NOT NULL DEFAULT 0,
            verified INTEGER NOT NULL DEFAULT 0,
            resolution TEXT DEFAULT '{}',
            state_before TEXT DEFAULT '{}',
            state_after TEXT DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_turns_session ON session_turns(session_id, turn_id);
        CREATE TABLE IF NOT EXISTS qa_audit (
            request_id TEXT PRIMARY KEY,
            session_id TEXT DEFAULT '',
            turn_id INTEGER DEFAULT 0,
            question TEXT NOT NULL,
            normalized_question TEXT DEFAULT '',
            resolved_question TEXT DEFAULT '',
            intent TEXT DEFAULT '',
            intent_confidence REAL DEFAULT 0,
            query_rewrites TEXT DEFAULT '[]',
            vector_candidates TEXT DEFAULT '[]',
            bm25_candidates TEXT DEFAULT '[]',
            merged_candidates TEXT DEFAULT '[]',
            reranked_candidates TEXT DEFAULT '[]',
            expanded_chunks TEXT DEFAULT '[]',
            final_evidence_ids TEXT DEFAULT '[]',
            claims TEXT DEFAULT '[]',
            validation_result TEXT DEFAULT '{}',
            evidence_status TEXT DEFAULT '',
            refusal_type TEXT DEFAULT '',
            answer TEXT DEFAULT '',
            latency_ms INTEGER DEFAULT 0,
            stages_ms TEXT DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS test_cases (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL DEFAULT '其他',
            question TEXT NOT NULL,
            standard_answer TEXT DEFAULT '',
            key_facts TEXT DEFAULT '[]',
            expect_refusal INTEGER NOT NULL DEFAULT 0,
            allow_evidence TEXT DEFAULT '',
            grading_rule TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS test_results (
            id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL,
            run_group TEXT NOT NULL,
            question TEXT NOT NULL,
            answer TEXT DEFAULT '',
            refused INTEGER NOT NULL DEFAULT 0,
            insufficient INTEGER NOT NULL DEFAULT 0,
            refusal_reason TEXT DEFAULT '',
            claims TEXT DEFAULT '[]',
            citations TEXT DEFAULT '[]',
            evidence TEXT DEFAULT '[]',
            conflicts TEXT DEFAULT '[]',
            latency_ms INTEGER DEFAULT 0,
            auto_verdict TEXT DEFAULT 'unverified',
            auto_note TEXT DEFAULT '',
            manual_verdict TEXT DEFAULT 'pending',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS active_collections (
            collection_id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    # 兼容旧库的增量列（幂等）
    for ddl in (
        "ALTER TABLE test_results ADD COLUMN refusal_category TEXT DEFAULT ''",
        "ALTER TABLE test_cases ADD COLUMN expected_category TEXT DEFAULT ''",
        # 入库任务状态机（跨进程原子认领 / 心跳 / 恢复 / 批次追踪 / 阶段耗时）
        "ALTER TABLE documents ADD COLUMN batch_id TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN worker_id TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN claimed_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN heartbeat_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN started_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN finished_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN queue_enter_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN next_attempt_at TEXT DEFAULT ''",
        "ALTER TABLE documents ADD COLUMN attempts INTEGER DEFAULT 0",
        "ALTER TABLE documents ADD COLUMN retry_count INTEGER DEFAULT 0",
        "ALTER TABLE documents ADD COLUMN timings TEXT DEFAULT '{}'",
    ):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_batch ON documents(batch_id)")
    conn.commit()


def bump_version() -> None:
    global STORE_VERSION
    STORE_VERSION += 1


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for key in ("meta", "key_facts", "claims", "citations", "evidence", "conflicts", "timings"):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except Exception:
                pass
    return d


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:16]


# ----------------------------- documents -----------------------------
def create_document(doc_id: str, filename: str, file_type: str, size_bytes: int,
                    year: str = "", version: str = "", access_level: str = "team",
                    meta: dict | None = None, batch_id: str = "") -> dict:
    now = now_iso()
    with _LOCK:
        conn = get_conn()
        conn.execute(
            """INSERT INTO documents(id, filename, file_type, size_bytes, status, progress,
               year, version, access_level, upload_time, meta, batch_id, queue_enter_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (doc_id, filename, file_type, size_bytes, "uploaded", 0, year, version,
             access_level, now, json.dumps(meta or {}, ensure_ascii=False), batch_id, now),
        )
        _commit(conn)
        bump_version()
        return get_document(doc_id)  # type: ignore


def update_document(doc_id: str, **fields: Any) -> None:
    if not fields:
        return
    if "meta" in fields and not isinstance(fields["meta"], str):
        fields["meta"] = json.dumps(fields["meta"], ensure_ascii=False)
    cols = ", ".join(f"{k}=?" for k in fields)
    with _LOCK:
        conn = get_conn()
        conn.execute(f"UPDATE documents SET {cols} WHERE id=?", (*fields.values(), doc_id))
        _commit(conn)
        bump_version()


def get_document(doc_id: str) -> dict | None:
    conn = get_conn()
    return row_to_dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())


def list_documents() -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM documents ORDER BY upload_time DESC").fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


def delete_document(doc_id: str) -> int:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        removed = cur.rowcount
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        _commit(conn)
        bump_version()
        return removed


# ----------------------------- chunks -----------------------------
def insert_chunks(doc_id: str, chunks: list[dict]) -> None:
    """chunks: [{type, question, answer, text, page, section, ocr_conf, embed(bytes), dim, meta}]"""
    with _LOCK:
        conn = get_conn()
        conn.executemany(
            """INSERT INTO chunks(id, doc_id, seq, type, question, answer, text, page, section,
               ocr_conf, embed, dim, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                (c["id"], doc_id, c["seq"], c.get("type", "text"), c.get("question", ""),
                 c.get("answer", ""), c["text"], c.get("page", 0), c.get("section", ""),
                 c.get("ocr_conf"), c.get("embed"), c.get("dim", 0),
                 json.dumps(c.get("meta", {}), ensure_ascii=False))
                for c in chunks
            ],
        )
        conn.execute(
            "UPDATE documents SET chunk_count=(SELECT COUNT(*) FROM chunks WHERE doc_id=?), progress=90 WHERE id=?",
            (doc_id, doc_id),
        )
        _commit(conn)
        bump_version()


def list_chunks(doc_id: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,)).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


def count_chunks(doc_id: str | None = None) -> int:
    conn = get_conn()
    if doc_id:
        return conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (doc_id,)).fetchone()[0]
    return conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]


def load_all_chunks_for_retrieval() -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        """SELECT c.id, c.doc_id, c.seq, c.type, c.question, c.answer, c.text, c.page,
                  c.section, c.ocr_conf, c.embed, c.dim, c.meta,
                  d.filename AS doc_name, d.year, d.version, d.source_status,
                  d.access_level, d.upload_time
           FROM chunks c JOIN documents d ON d.id = c.doc_id
           WHERE d.status='ready' ORDER BY d.upload_time, c.seq"""
    ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


# ----------------------------- test cases / results -----------------------------
def create_case(data: dict) -> dict:
    with _LOCK:
        conn = get_conn()
        cid = data.get("id") or new_id("case_")
        conn.execute(
            """INSERT OR REPLACE INTO test_cases(id, category, question, standard_answer, key_facts,
               expect_refusal, allow_evidence, grading_rule, created_at, expected_category)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (cid, data.get("category", "其他"), data["question"], data.get("standard_answer", ""),
             json.dumps(data.get("key_facts", []), ensure_ascii=False),
             1 if data.get("expect_refusal") else 0, data.get("allow_evidence", ""),
             data.get("grading_rule", ""), now_iso(), data.get("expected_category", "") or ""),
        )
        conn.commit()
        return get_case(cid)  # type: ignore


def get_case(cid: str) -> dict | None:
    conn = get_conn()
    return row_to_dict(conn.execute("SELECT * FROM test_cases WHERE id=?", (cid,)).fetchone())


def list_cases() -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM test_cases ORDER BY created_at, id").fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


def update_case(cid: str, data: dict) -> dict | None:
    allowed = {"category", "question", "standard_answer", "expect_refusal", "allow_evidence", "grading_rule", "expected_category"}
    fields = {}
    for k, v in data.items():
        if k == "key_facts" and isinstance(v, list):
            fields["key_facts"] = json.dumps(v, ensure_ascii=False)
        elif k in ("expect_refusal",):
            fields[k] = 1 if v else 0
        elif k in allowed:
            fields[k] = v
    if fields:
        with _LOCK:
            conn = get_conn()
            cols = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE test_cases SET {cols} WHERE id=?", (*fields.values(), cid))
            conn.commit()
    return get_case(cid)


def delete_case(cid: str) -> bool:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM test_cases WHERE id=?", (cid,))
        conn.commit()
        return cur.rowcount > 0


def insert_result(r: dict) -> None:
    with _LOCK:
        conn = get_conn()
        conn.execute(
            """INSERT INTO test_results(id, case_id, run_group, question, answer, refused, insufficient,
               refusal_reason, refusal_category, claims, citations, evidence, conflicts, latency_ms,
               auto_verdict, auto_note, manual_verdict, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (r["id"], r["case_id"], r["run_group"], r["question"], r.get("answer", ""),
             1 if r.get("refused") else 0, 1 if r.get("insufficient") else 0,
             r.get("refusal_reason", ""), r.get("refusal_category", ""),
             json.dumps(r.get("claims", []), ensure_ascii=False),
             json.dumps(r.get("citations", []), ensure_ascii=False),
             json.dumps(r.get("evidence", []), ensure_ascii=False),
             json.dumps(r.get("conflicts", []), ensure_ascii=False),
             r.get("latency_ms", 0), r.get("auto_verdict", "unverified"), r.get("auto_note", ""),
             r.get("manual_verdict", "pending"), now_iso()),
        )
        conn.commit()


def list_results(run_group: str | None = None) -> list[dict]:
    conn = get_conn()
    if run_group:
        rows = conn.execute("SELECT * FROM test_results WHERE run_group=? ORDER BY created_at, rowid", (run_group,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM test_results ORDER BY created_at DESC, rowid DESC").fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


def update_result_verdict(rid: str, verdict: str) -> bool:
    if verdict not in ("pending", "pass", "fail"):
        return False
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("UPDATE test_results SET manual_verdict=? WHERE id=?", (verdict, rid))
        conn.commit()
        return cur.rowcount > 0


# ----------------------------- fastgpt chunk mapping -----------------------------
def add_fastgpt_mappings(rows: list[dict]) -> None:
    if not rows:
        return
    with _LOCK:
        conn = get_conn()
        conn.executemany(
            "INSERT OR REPLACE INTO fastgpt_map(data_id, doc_id, chunk_id, meta) VALUES (?,?,?,?)",
            [(r["data_id"], r["doc_id"], r["chunk_id"], json.dumps(r.get("meta", {}), ensure_ascii=False)) for r in rows],
        )
        _commit(conn)


def get_fastgpt_mapping(data_id: str) -> dict | None:
    """只返回属于 ready 文档的映射：failed/处理中文档的残留切片不得作为检索证据（防失败文档泄漏）。"""
    conn = get_conn()
    row = conn.execute(
        """SELECT m.* FROM fastgpt_map m JOIN documents d ON d.id = m.doc_id
           WHERE m.data_id=? AND d.status='ready'""",
        (data_id,),
    ).fetchone()
    return row_to_dict(row)


def list_fastgpt_mappings_for_doc(doc_id: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM fastgpt_map WHERE doc_id=?", (doc_id,)).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore


def delete_fastgpt_mappings_for_doc(doc_id: str) -> int:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM fastgpt_map WHERE doc_id=?", (doc_id,))
        _commit(conn)
        return cur.rowcount


def list_fastgpt_collection_ids() -> list[str]:
    conn = get_conn()
    rows = conn.execute(
        """SELECT m.meta FROM fastgpt_map m JOIN documents d ON d.id = m.doc_id WHERE d.status='ready'"""
    ).fetchall()
    out = set()
    for r in rows:
        try:
            cid = (json.loads(r["meta"]) or {}).get("collection_id")
            if cid:
                out.add(cid)
        except Exception:
            continue
    return sorted(out)


def find_ready_duplicate_chunk(text: str, exclude_doc_id: str = "") -> str | None:
    """在其它 ready 文档中查找完全相同文本的切片（用于 FastGPT 对跨集合重复内容不重复建索引时的等价覆盖判定）。"""
    if not text:
        return None
    conn = get_conn()
    for t in (text, " ".join(text.split())):
        if not t:
            continue
        row = conn.execute(
            """SELECT c.id FROM chunks c JOIN documents d ON d.id=c.doc_id
               WHERE d.status='ready' AND c.doc_id<>? AND c.text=? LIMIT 1""",
            (exclude_doc_id, t),
        ).fetchone()
        if row:
            return row["id"]
    return None


# ----------------------------- 入库任务队列（原子认领 / 心跳 / 恢复） -----------------------------
CLAIMABLE_STATUSES = ("uploaded", "retryable")
ACTIVE_STATUSES = ("claimed", "converting", "parsing", "chunking", "embedding", "syncing", "indexing")


def claim_next_document(worker_id: str, batch_id: str | None = None) -> dict | None:
    """SQLite 原子认领：单条 UPDATE ... RETURNING，多线程/多进程安全，不会重复认领同一文档。"""
    now = now_iso()
    conn = get_conn()
    with _LOCK:
        if batch_id:
            row = conn.execute(
                """UPDATE documents SET status='claimed', worker_id=?, claimed_at=?, heartbeat_at=?,
                       started_at=?, attempts=COALESCE(attempts,0)+1, progress=0, error='', next_attempt_at=''
                   WHERE id = (
                       SELECT id FROM documents
                       WHERE status IN ('uploaded','retryable')
                         AND batch_id=?
                         AND (next_attempt_at='' OR next_attempt_at IS NULL OR next_attempt_at<=?)
                       ORDER BY upload_time, rowid LIMIT 1
                   )
                   RETURNING id""",
                (worker_id, now, now, now, batch_id, now),
            ).fetchone()
        else:
            row = conn.execute(
                """UPDATE documents SET status='claimed', worker_id=?, claimed_at=?, heartbeat_at=?,
                       started_at=?, attempts=COALESCE(attempts,0)+1, progress=0, error='', next_attempt_at=''
                   WHERE id = (
                       SELECT id FROM documents
                       WHERE status IN ('uploaded','retryable')
                         AND (next_attempt_at='' OR next_attempt_at IS NULL OR next_attempt_at<=?)
                       ORDER BY upload_time, rowid LIMIT 1
                   )
                   RETURNING id""",
                (worker_id, now, now, now, now),
            ).fetchone()
        _commit(conn)
        if row:
            bump_version()
            return get_document(row["id"])
    return None


def claim_document(doc_id: str, worker_id: str) -> dict | None:
    """认领指定文档（直接同步调用/测试用）；只有处于可认领状态才成功，已被认领返回 None。"""
    now = now_iso()
    conn = get_conn()
    with _LOCK:
        cur = conn.execute(
            """UPDATE documents SET status='claimed', worker_id=?, claimed_at=?, heartbeat_at=?,
                   started_at=?, attempts=COALESCE(attempts,0)+1, progress=0, error='', next_attempt_at=''
               WHERE id=? AND status IN ('uploaded','retryable')""",
            (worker_id, now, now, now, doc_id),
        )
        _commit(conn)
        if cur.rowcount:
            bump_version()
            return get_document(doc_id)
    return None


def heartbeat_document(doc_id: str, worker_id: str | None = None) -> bool:
    now = now_iso()
    conn = get_conn()
    with _LOCK:
        if worker_id:
            cur = conn.execute(
                "UPDATE documents SET heartbeat_at=? WHERE id=? AND worker_id=? AND status IN (%s)"
                % ",".join("?" for _ in ACTIVE_STATUSES),
                (now, doc_id, worker_id, *ACTIVE_STATUSES),
            )
        else:
            cur = conn.execute(
                "UPDATE documents SET heartbeat_at=? WHERE id=? AND status IN (%s)"
                % ",".join("?" for _ in ACTIVE_STATUSES),
                (now, doc_id, *ACTIVE_STATUSES),
            )
        _commit(conn)
        return cur.rowcount > 0


def recover_stale_documents(lease_seconds: int = 90, max_attempts: int = 3) -> dict:
    """进程异常退出后的过期认领恢复：心跳超时的活动任务转为 retryable（超过最大尝试次数则 failed）。"""
    from datetime import datetime, timedelta

    cutoff = (datetime.now(timezone.utc).astimezone() - timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
    conn = get_conn()
    recovered, exhausted = [], []
    with _LOCK:
        rows = conn.execute(
            """SELECT id, status, attempts FROM documents
               WHERE status IN (%s) AND (heartbeat_at='' OR heartbeat_at IS NULL OR heartbeat_at < ?)"""
            % ",".join("?" for _ in ACTIVE_STATUSES),
            (*ACTIVE_STATUSES, cutoff),
        ).fetchall()
        for r in rows:
            if int(r["attempts"] or 0) >= max_attempts:
                conn.execute(
                    "UPDATE documents SET status='failed', error=?, progress=0, finished_at=?, worker_id='' WHERE id=?",
                    (f"任务认领过期且已达最大尝试次数({max_attempts})，恢复时标记失败", now_iso(), r["id"]),
                )
                exhausted.append(r["id"])
            else:
                conn.execute(
                    "UPDATE documents SET status='retryable', error=?, progress=0, worker_id='', "
                    "retry_count=COALESCE(retry_count,0)+1, next_attempt_at='' WHERE id=?",
                    (f"任务认领过期（>{lease_seconds}s 无心跳），自动恢复重试（原状态 {r['status']}）", r["id"]),
                )
                recovered.append(r["id"])
        _commit(conn)
        if rows:
            bump_version()
    return {"recovered": recovered, "exhausted": exhausted, "cutoff": cutoff}


def set_document_stage(doc_id: str, status: str, progress: int | None = None, **fields: Any) -> None:
    if "meta" in fields and not isinstance(fields["meta"], str):
        fields["meta"] = json.dumps(fields["meta"], ensure_ascii=False)
    if "timings" in fields and not isinstance(fields["timings"], str):
        fields["timings"] = json.dumps(fields["timings"], ensure_ascii=False)
    fields["status"] = status
    if progress is not None:
        fields["progress"] = progress
    fields.setdefault("heartbeat_at", now_iso())
    update_document(doc_id, **fields)


def document_status_counts(batch_id: str | None = None) -> dict[str, int]:
    conn = get_conn()
    if batch_id:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM documents WHERE batch_id=? GROUP BY status",
                            (batch_id,)).fetchall()
    else:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM documents GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


def delete_chunks_for_doc(doc_id: str) -> int:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        _commit(conn)
        if cur.rowcount:
            bump_version()
        return cur.rowcount


def reset_document_for_retry(doc_id: str, batch_id: str | None = None) -> None:
    now = now_iso()
    fields: dict[str, Any] = {"status": "uploaded", "progress": 0, "error": "", "worker_id": "",
                              "claimed_at": "", "heartbeat_at": "", "started_at": "", "finished_at": "",
                              "queue_enter_at": now, "next_attempt_at": "", "attempts": 0, "chunk_count": 0,
                              "timings": "{}"}
    if batch_id is not None:
        fields["batch_id"] = batch_id
    update_document(doc_id, **fields)


# ----------------------------- active collection 登记（GC 竞态防护） -----------------------------
def add_active_collection(collection_id: str, doc_id: str) -> None:
    with _LOCK:
        conn = get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO active_collections(collection_id, doc_id, created_at) VALUES (?,?,?)",
            (collection_id, doc_id, now_iso()),
        )
        _commit(conn)


def remove_active_collection(collection_id: str) -> None:
    with _LOCK:
        conn = get_conn()
        conn.execute("DELETE FROM active_collections WHERE collection_id=?", (collection_id,))
        _commit(conn)


def list_active_collection_ids() -> list[str]:
    conn = get_conn()
    rows = conn.execute("SELECT collection_id FROM active_collections").fetchall()
    return sorted({r["collection_id"] for r in rows if r["collection_id"]})


# ----------------------------- chunk lookups -----------------------------
def get_chunks_full_by_ids(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    conn = get_conn()
    qs = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""SELECT c.*, d.filename AS doc_name, d.year AS doc_year, d.version AS doc_version,
                   d.access_level AS doc_access_level, d.meta AS doc_meta
            FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.id IN ({qs})""",
        ids,
    ).fetchall()
    out = {}
    for r in rows:
        d = row_to_dict(r)
        out[d["id"]] = d  # type: ignore
    return out


def get_doc_chunks_by_seq(doc_id: str) -> dict[int, dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,)).fetchall()
    return {r["seq"]: row_to_dict(r) for r in rows}  # type: ignore


# ----------------------------- sessions / turns -----------------------------
def get_session_row(session_id: str) -> dict | None:
    conn = get_conn()
    return row_to_dict(conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone())


def upsert_session(session_id: str, state: dict) -> None:
    with _LOCK:
        conn = get_conn()
        now = now_iso()
        row = conn.execute("SELECT session_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row:
            conn.execute("UPDATE sessions SET state=?, updated_at=? WHERE session_id=?",
                         (json.dumps(state, ensure_ascii=False), now, session_id))
        else:
            conn.execute("INSERT INTO sessions(session_id, state, created_at, updated_at) VALUES (?,?,?,?)",
                         (session_id, json.dumps(state, ensure_ascii=False), now, now))
        conn.commit()


def next_turn_id(session_id: str) -> int:
    conn = get_conn()
    row = conn.execute("SELECT MAX(turn_id) AS m FROM session_turns WHERE session_id=?", (session_id,)).fetchone()
    return int(row["m"] or 0) + 1


def add_session_turn(data: dict) -> None:
    with _LOCK:
        conn = get_conn()
        conn.execute(
            """INSERT INTO session_turns(id, session_id, turn_id, question, normalized_question, resolved_question,
               answer, evidence_status, refused, verified, resolution, state_before, state_after, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (data["id"], data["session_id"], data["turn_id"], data["question"], data.get("normalized_question", ""),
             data.get("resolved_question", ""), data.get("answer", ""), data.get("evidence_status", ""),
             1 if data.get("refused") else 0, 1 if data.get("verified") else 0,
             json.dumps(data.get("resolution", {}), ensure_ascii=False),
             json.dumps(data.get("state_before", {}), ensure_ascii=False),
             json.dumps(data.get("state_after", {}), ensure_ascii=False), now_iso()),
        )
        conn.commit()


def list_session_turns(session_id: str, limit: int = 5) -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM session_turns WHERE session_id=? ORDER BY turn_id DESC LIMIT ?", (session_id, limit)).fetchall()
    out = [row_to_dict(r) for r in reversed(rows)]
    for d in out:  # type: ignore
        for k in ("resolution", "state_before", "state_after"):
            try:
                d[k] = json.loads(d.get(k) or "{}")
            except Exception:
                d[k] = {}
    return out  # type: ignore


# ----------------------------- audit -----------------------------
def add_qa_audit(record: dict) -> None:
    with _LOCK:
        conn = get_conn()
        cols = ["request_id", "session_id", "turn_id", "question", "normalized_question", "resolved_question",
                "intent", "intent_confidence", "query_rewrites", "vector_candidates", "bm25_candidates",
                "merged_candidates", "reranked_candidates", "expanded_chunks", "final_evidence_ids", "claims",
                "validation_result", "evidence_status", "refusal_type", "answer", "latency_ms", "stages_ms", "created_at"]
        vals = []
        for c in cols:
            v = record.get(c)
            if c == "created_at":
                v = now_iso()
            elif isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        conn.execute(f"INSERT OR REPLACE INTO qa_audit({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", vals)
        conn.commit()


def get_qa_audit(request_id: str) -> dict | None:
    conn = get_conn()
    d = row_to_dict(conn.execute("SELECT * FROM qa_audit WHERE request_id=?", (request_id,)).fetchone())
    if d:
        for k in ("query_rewrites", "vector_candidates", "bm25_candidates", "merged_candidates", "reranked_candidates",
                  "expanded_chunks", "final_evidence_ids", "claims", "validation_result", "stages_ms"):
            try:
                d[k] = json.loads(d.get(k) or "[]")
            except Exception:
                pass
    return d
