"""
SQLite database layer with WAL mode for concurrent read/write access.
"""

import sqlite3
import os
import threading

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crawler.db")

_local = threading.local()


def get_connection() -> sqlite3.Connection:
    """Return a thread-local SQLite connection with WAL mode enabled."""
    if not hasattr(_local, "conn") or _local.conn is None:
        _local.conn = sqlite3.connect(DB_PATH, timeout=30)
        _local.conn.execute("PRAGMA journal_mode=WAL")
        _local.conn.execute("PRAGMA synchronous=NORMAL")
        _local.conn.execute("PRAGMA busy_timeout=5000")
        _local.conn.row_factory = sqlite3.Row
    return _local.conn


def init_db():
    """Create tables if they don't exist."""
    conn = get_connection()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS crawl_jobs (
            id              TEXT PRIMARY KEY,
            origin_url      TEXT NOT NULL,
            max_depth       INTEGER NOT NULL,
            status          TEXT NOT NULL DEFAULT 'running',
            pages_crawled   INTEGER NOT NULL DEFAULT 0,
            pages_queued    INTEGER NOT NULL DEFAULT 0,
            max_rate        REAL NOT NULL DEFAULT 5.0,
            max_queue_depth INTEGER NOT NULL DEFAULT 1000,
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS pages (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            url          TEXT NOT NULL,
            job_id       TEXT NOT NULL,
            origin_url   TEXT NOT NULL,
            depth        INTEGER NOT NULL,
            title        TEXT,
            content_text TEXT,
            crawled_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (job_id) REFERENCES crawl_jobs(id),
            UNIQUE(url, job_id)
        );

        CREATE TABLE IF NOT EXISTS word_index (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            word       TEXT NOT NULL,
            url        TEXT NOT NULL,
            origin_url TEXT NOT NULL,
            depth      INTEGER NOT NULL,
            frequency  INTEGER NOT NULL DEFAULT 1,
            job_id     TEXT NOT NULL,
            FOREIGN KEY (job_id) REFERENCES crawl_jobs(id)
        );

        CREATE INDEX IF NOT EXISTS idx_word ON word_index(word);
        CREATE INDEX IF NOT EXISTS idx_word_job ON word_index(word, job_id);
        CREATE INDEX IF NOT EXISTS idx_pages_url_job ON pages(url, job_id);

        CREATE TABLE IF NOT EXISTS crawl_queue (
            id     INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            url    TEXT NOT NULL,
            depth  INTEGER NOT NULL,
            FOREIGN KEY (job_id) REFERENCES crawl_jobs(id)
        );

        CREATE INDEX IF NOT EXISTS idx_queue_job ON crawl_queue(job_id);
    """)
    conn.commit()


# ---------------------------------------------------------------------------
# Crawl-job helpers
# ---------------------------------------------------------------------------

def create_job(job_id: str, origin_url: str, max_depth: int,
               max_rate: float = 5.0, max_queue_depth: int = 1000) -> dict:
    conn = get_connection()
    conn.execute(
        "INSERT INTO crawl_jobs (id, origin_url, max_depth, max_rate, max_queue_depth) "
        "VALUES (?, ?, ?, ?, ?)",
        (job_id, origin_url, max_depth, max_rate, max_queue_depth),
    )
    conn.commit()
    return get_job(job_id)


def get_job(job_id: str) -> dict | None:
    conn = get_connection()
    row = conn.execute("SELECT * FROM crawl_jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs() -> list[dict]:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM crawl_jobs ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def update_job(job_id: str, **fields):
    conn = get_connection()
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values())
    vals.append(job_id)
    conn.execute(
        f"UPDATE crawl_jobs SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        vals,
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Page helpers
# ---------------------------------------------------------------------------

def insert_page(url: str, job_id: str, origin_url: str, depth: int,
                title: str, content_text: str) -> bool:
    """Insert a page row. Returns False if the URL was already stored for this job."""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO pages (url, job_id, origin_url, depth, title, content_text) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (url, job_id, origin_url, depth, title, content_text),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False


def is_page_visited(url: str, job_id: str) -> bool:
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM pages WHERE url = ? AND job_id = ?", (url, job_id)
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# Word-index helpers
# ---------------------------------------------------------------------------

def insert_words(words: list[tuple]):
    """Bulk-insert (word, url, origin_url, depth, frequency, job_id) tuples."""
    if not words:
        return
    conn = get_connection()
    conn.executemany(
        "INSERT INTO word_index (word, url, origin_url, depth, frequency, job_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        words,
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Crawl-queue helpers (persistence for resume)
# ---------------------------------------------------------------------------

def enqueue_urls(job_id: str, urls: list[tuple]):
    """Persist [(url, depth), ...] into the crawl_queue table."""
    if not urls:
        return
    conn = get_connection()
    conn.executemany(
        "INSERT INTO crawl_queue (job_id, url, depth) VALUES (?, ?, ?)",
        [(job_id, u, d) for u, d in urls],
    )
    conn.commit()


def load_queue(job_id: str) -> list[tuple]:
    """Return persisted queue entries as [(url, depth), ...]."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT url, depth FROM crawl_queue WHERE job_id = ? ORDER BY id",
        (job_id,),
    ).fetchall()
    return [(r["url"], r["depth"]) for r in rows]


def clear_queue(job_id: str):
    conn = get_connection()
    conn.execute("DELETE FROM crawl_queue WHERE job_id = ?", (job_id,))
    conn.commit()


def get_interrupted_jobs() -> list[dict]:
    """Return jobs that were left in 'running' state (i.e. interrupted)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM crawl_jobs WHERE status = 'running' ORDER BY created_at DESC"
    ).fetchall()
    return [dict(r) for r in rows]
