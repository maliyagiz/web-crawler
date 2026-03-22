"""
Core crawler engine with BFS traversal, thread-pool workers, and back-pressure.

Back-pressure mechanisms:
  1. Token-bucket rate limiter  (max pages / second)
  2. Bounded queue              (queue.Queue maxsize)
  3. Concurrency semaphore      (max in-flight HTTP requests)
"""

import queue
import re
import threading
import time
import unicodedata
import uuid
from collections import Counter
from urllib.parse import urlparse, urlsplit, urlunsplit, quote, unquote
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

import database as db
from html_parser import parse_html

_WORD_RE = re.compile(r"\w{2,}", re.UNICODE)

_active_jobs: dict[str, "CrawlJob"] = {}
_jobs_lock = threading.Lock()

USER_AGENT = (
    "Mozilla/5.0 (compatible; MiniCrawler/1.0; +http://localhost)"
)
FETCH_TIMEOUT = 15  # seconds


def _safe_url(url: str) -> str:
    """Percent-encode non-ASCII characters so urllib can handle any URL."""
    parts = urlsplit(url)
    path = quote(parts.path, safe="/:@!$&'()*+,;=-._~")
    qs = quote(parts.query, safe="=&/:@!$'()*+,;-._~?")
    return urlunsplit((parts.scheme, parts.netloc, path, qs, parts.fragment))


def _canonicalize_url(url: str) -> str:
    """Normalize equivalent URLs into a single comparable representation."""
    raw = (url or "").strip()
    parts = urlsplit(raw)

    scheme = (parts.scheme or "https").lower()
    hostname = (parts.hostname or "").strip()
    if hostname:
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except Exception:
            pass
        hostname = hostname.lower()

    netloc = hostname
    if parts.port and not (
        (scheme == "http" and parts.port == 80) or
        (scheme == "https" and parts.port == 443)
    ):
        netloc = f"{hostname}:{parts.port}"

    path = quote(unquote(parts.path or "/"), safe="/:@-._~!$&'()*+,;=")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query = quote(unquote(parts.query), safe="=&/:@-._~!$'()*+,;?")
    return urlunsplit((scheme, netloc, path, query, ""))


def _normalize_text(text: str) -> str:
    """Normalize unicode text so Turkish queries match consistently."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


# ---------------------------------------------------------------------------
# Token-bucket rate limiter
# ---------------------------------------------------------------------------

class TokenBucket:
    """Simple token-bucket that refills at *rate* tokens per second."""

    def __init__(self, rate: float, capacity: int | None = None):
        self.rate = rate
        self.capacity = capacity or max(int(rate * 2), 1)
        self._tokens = float(self.capacity)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self):
        """Block until a token is available."""
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(
                    self.capacity,
                    self._tokens + (now - self._last) * self.rate,
                )
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
            time.sleep(0.05)


# ---------------------------------------------------------------------------
# Crawl job
# ---------------------------------------------------------------------------

class CrawlJob:
    """
    Manages a single crawl starting from *origin_url* up to depth *max_depth*.

    The job runs a pool of worker threads that pull URLs from a bounded queue,
    fetch them via urllib, parse links + text, index the words into SQLite,
    and push newly discovered URLs back onto the queue.
    """

    NUM_WORKERS = 4

    def __init__(self, origin_url: str, max_depth: int,
                 max_rate: float = 5.0, max_queue_depth: int = 1000,
                 job_id: str | None = None, resume: bool = False):
        self.job_id = job_id or uuid.uuid4().hex[:12]
        self.origin_url = _canonicalize_url(origin_url)
        self.max_depth = max_depth
        self.max_rate = max_rate
        self.max_queue_depth = max_queue_depth

        self._queue: queue.Queue[tuple[str, int]] = queue.Queue(
            maxsize=max_queue_depth,
        )
        self._visited: set[str] = set()
        self._visited_lock = threading.Lock()
        self._bucket = TokenBucket(rate=max_rate)
        self._semaphore = threading.Semaphore(self.NUM_WORKERS)

        self.pages_crawled = 0
        self.pages_queued = 0
        self._stats_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._paused_event.set()  # not paused initially
        self.back_pressure_active = False
        self.logs: list[str] = []
        self._logs_lock = threading.Lock()
        self._active_workers = 0
        self._active_lock = threading.Lock()
        self.status_text = "running"

        self._resume = resume

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self):
        """Create the DB record and launch workers in a daemon thread."""
        if not self._resume:
            db.create_job(
                self.job_id, self.origin_url, self.max_depth,
                self.max_rate, self.max_queue_depth,
            )
        with _jobs_lock:
            _active_jobs[self.job_id] = self
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.status_text = "paused"
        self._stop_event.set()

    @property
    def is_running(self) -> bool:
        return not self._stop_event.is_set()

    def get_status(self) -> dict:
        job = db.get_job(self.job_id) or {}
        with self._stats_lock:
            job["pages_crawled"] = self.pages_crawled
            job["pages_queued"] = self._queue.qsize()
        job["back_pressure_active"] = self.back_pressure_active
        job["status"] = self.status_text
        job["is_running"] = self.is_running
        return job

    def recent_logs(self, n: int = 50) -> list[str]:
        with self._logs_lock:
            return list(self.logs[-n:])

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        with self._logs_lock:
            self.logs.append(entry)
            if len(self.logs) > 500:
                self.logs = self.logs[-300:]

    def _run(self):
        """Coordinator: seed the queue, start workers, wait for completion."""
        workers = []
        try:
            self._log(f"Crawl started: {self.origin_url} (depth={self.max_depth})")

            if self._resume:
                self._restore_state()
            else:
                self._enqueue(self.origin_url, 0)

            for i in range(self.NUM_WORKERS):
                t = threading.Thread(target=self._worker, args=(i,), daemon=True)
                t.start()
                workers.append(t)

            # Wait until the queue is drained AND no workers are busy.
            while not self._stop_event.is_set():
                time.sleep(1)
                with self._active_lock:
                    busy = self._active_workers
                if self._queue.empty() and busy == 0:
                    time.sleep(2)
                    with self._active_lock:
                        busy = self._active_workers
                    if self._queue.empty() and busy == 0:
                        break

            if self.status_text == "paused":
                status = "paused"
                self._log("Crawl paused.")
            else:
                status = "completed"
                self.status_text = status
                self._log("Crawl completed.")
        except Exception as exc:
            status = "failed"
            self.status_text = status
            self._log(f"Crawl failed: {exc}")
        finally:
            self._stop_event.set()
            for t in workers:
                t.join(timeout=5)
            db.update_job(self.job_id, status=status,
                          pages_crawled=self.pages_crawled,
                          pages_queued=0)
            db.clear_queue(self.job_id)
            with _jobs_lock:
                _active_jobs.pop(self.job_id, None)

    def _worker(self, worker_id: int):
        """Pull URLs from the queue, fetch, parse, and index."""
        while not self._stop_event.is_set():
            try:
                url, depth = self._queue.get(timeout=2)
            except queue.Empty:
                continue

            with self._active_lock:
                self._active_workers += 1
            try:
                self._paused_event.wait()

                self._bucket.acquire()
                self._semaphore.acquire()
                try:
                    self._process_url(url, depth)
                finally:
                    self._semaphore.release()
            except Exception as exc:
                self._log(f"Error processing {url}: {exc}")
            finally:
                with self._active_lock:
                    self._active_workers -= 1
                self._queue.task_done()

    def _process_url(self, url: str, depth: int):
        """Fetch a single URL, extract text + links, store in DB."""
        if self._stop_event.is_set():
            return

        parts = urlsplit(url)
        # IDNA encoding for the domain name (netloc)
        try:
            netloc = parts.netloc.encode("idna").decode("ascii")
        except Exception:
            netloc = parts.netloc

        # Normalize percent-encoded paths once. Some Wikipedia links already
        # arrive encoded, so we decode first and then encode exactly once.
        normalized_path = quote(
            unquote(parts.path),
            safe="/:@-._~!$&'()*+,;=%",
        )
        normalized_query = quote(
            unquote(parts.query),
            safe="=&/:@-._~!$'()*+,;?%",
        )

        fetch_url = urlunsplit((
            parts.scheme,
            netloc,
            normalized_path,
            normalized_query,
            "",
        ))

        self._log(f"Fetching (d={depth}): {fetch_url}")

        try:
            req = Request(fetch_url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                if resp.status != 200:
                    self._log(f"HTTP {resp.status}: {fetch_url}")
                    return
                content_type = resp.headers.get("Content-Type", "")
                if "text/html" not in content_type:
                    self._log(f"Skipping non-HTML: {fetch_url}")
                    return
                html = resp.read(5 * 1024 * 1024).decode("utf-8", errors="replace")
        except Exception as exc:
            self._log(f"Fetch error {fetch_url}: {exc}")
            return

        title, text, links = parse_html(html, url)

        stored = db.insert_page(url, self.job_id, self.origin_url, depth,
                                title, text[:50000])
        if not stored:
            return

        with self._stats_lock:
            self.pages_crawled += 1

        self._index_words(text, url, depth)

        if depth < self.max_depth:
            for link in links:
                self._enqueue(link, depth + 1)

        self._persist_queue_snapshot()
        self._update_db_stats()

    def _index_words(self, text: str, url: str, depth: int):
        words = _WORD_RE.findall(_normalize_text(text))
        freq = Counter(words)
        rows = [
            (w, url, self.origin_url, depth, c, self.job_id)
            for w, c in freq.items()
        ]
        db.insert_words(rows)

    def _enqueue(self, url: str, depth: int):
        try:
            url = _canonicalize_url(url)
        except Exception as exc:
            self._log(f"Invalid URL skipped {url}: {exc}")
            return

        with self._visited_lock:
            if url in self._visited:
                return
            self._visited.add(url)

        announced_back_pressure = False
        while not self._stop_event.is_set():
            try:
                self._queue.put((url, depth), timeout=0.25)
                with self._stats_lock:
                    self.pages_queued = self._queue.qsize()
                self.back_pressure_active = False
                return
            except queue.Full:
                self.back_pressure_active = True
                if not announced_back_pressure:
                    self._log("Queue full — back pressure active, waiting for space")
                    announced_back_pressure = True

        with self._visited_lock:
            self._visited.discard(url)

    def _persist_queue_snapshot(self):
        """Periodically persist the current queue for resume support."""
        if self.pages_crawled % 10 == 0:
            items = []
            temp: list[tuple[str, int]] = []
            while not self._queue.empty():
                try:
                    item = self._queue.get_nowait()
                    temp.append(item)
                    items.append((item[0], item[1]))
                except queue.Empty:
                    break
            for item in temp:
                try:
                    self._queue.put_nowait(item)
                except queue.Full:
                    break
            db.clear_queue(self.job_id)
            db.enqueue_urls(self.job_id, items)

    def _update_db_stats(self):
        if self.pages_crawled % 5 == 0:
            db.update_job(
                self.job_id,
                pages_crawled=self.pages_crawled,
                pages_queued=self._queue.qsize(),
            )

    def _restore_state(self):
        """Reload visited URLs and queue from DB for resume."""
        self._log("Resuming crawl from saved state...")
        conn = db.get_connection()
        rows = conn.execute(
            "SELECT url FROM pages WHERE job_id = ?", (self.job_id,)
        ).fetchall()
        with self._visited_lock:
            for r in rows:
                self._visited.add(r["url"])
        self.pages_crawled = len(self._visited)

        saved_queue = db.load_queue(self.job_id)
        for url, depth in saved_queue:
            self._enqueue(url, depth)
        self._log(
            f"Restored {len(self._visited)} visited URLs, "
            f"{len(saved_queue)} queued URLs"
        )
        db.update_job(self.job_id, status="running")


# ---------------------------------------------------------------------------
# Module-level helpers used by app.py
# ---------------------------------------------------------------------------

def start_crawl(origin_url: str, max_depth: int,
                max_rate: float = 5.0, max_queue_depth: int = 1000) -> str:
    job = CrawlJob(origin_url, max_depth, max_rate, max_queue_depth)
    job.start()
    return job.job_id


def resume_crawl(job_id: str) -> str | None:
    job_data = db.get_job(job_id)
    if not job_data:
        return None
    job = CrawlJob(
        origin_url=job_data["origin_url"],
        max_depth=job_data["max_depth"],
        max_rate=job_data["max_rate"],
        max_queue_depth=job_data["max_queue_depth"],
        job_id=job_id,
        resume=True,
    )
    job.start()
    return job_id


def get_active_job(job_id: str) -> CrawlJob | None:
    with _jobs_lock:
        return _active_jobs.get(job_id)


def stop_crawl(job_id: str) -> bool:
    job = get_active_job(job_id)
    if job:
        job.stop()
        db.update_job(job_id, status="paused")
        return True
    return False
