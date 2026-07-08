"""SQLite storage for request metrics."""

import os
import sqlite3
import threading

DB_PATH = os.environ.get(
    "PROXY_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ollama_proxy.db")
)

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    method TEXT,
    path TEXT,
    model TEXT,
    status INTEGER,
    duration_ms REAL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    tokens_per_sec REAL,
    cpu_avg REAL,
    cpu_peak REAL,
    ram_avg_mb REAL,
    ram_peak_mb REAL,
    gpu_avg REAL,
    gpu_peak REAL,
    vram_avg_mb REAL,
    vram_peak_mb REAL,
    client_ip TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests (ts);
CREATE INDEX IF NOT EXISTS idx_requests_model ON requests (model);
"""

COLUMNS = [
    "ts", "method", "path", "model", "status", "duration_ms",
    "prompt_tokens", "completion_tokens", "tokens_per_sec",
    "cpu_avg", "cpu_peak", "ram_avg_mb", "ram_peak_mb",
    "gpu_avg", "gpu_peak", "vram_avg_mb", "vram_peak_mb",
    "client_ip", "error",
]


def init() -> None:
    global _conn
    _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.executescript(SCHEMA)
    _conn.commit()


def record(**kw) -> None:
    values = [kw.get(c) for c in COLUMNS]
    placeholders = ", ".join("?" * len(COLUMNS))
    with _lock:
        _conn.execute(
            f"INSERT INTO requests ({', '.join(COLUMNS)}) VALUES ({placeholders})", values
        )
        _conn.commit()


def query(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        return [dict(row) for row in _conn.execute(sql, args).fetchall()]
