"""
Search engine that queries the word_index built by the crawler.

Relevancy is scored by summing keyword frequencies across all query terms
for each URL. Results are returned as (relevant_url, origin_url, depth)
triples, sorted by descending score.

Because SQLite is in WAL mode, search reads do not block the crawler writer
and new pages become searchable immediately.
"""

import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit, quote, unquote
import database as db

_WORD_RE = re.compile(r"\w{2,}", re.UNICODE)


def _normalize_text(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def _canonicalize_url(url: str) -> str:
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


def search(query: str, limit: int | None = None, offset: int = 0) -> tuple[list[dict], int]:
    """
    Search indexed pages for *query*.

    Returns (results, total_count), where each result is a triple-shaped dict:
        {relevant_url, origin_url, depth}

    Results are ranked internally by keyword-frequency score. Repeated crawls
    of the same (url, origin_url, depth) triple are de-duplicated by keeping
    the best score seen for that triple.
    """
    words = _WORD_RE.findall(_normalize_text(query))
    if not words:
        return [], 0

    conn = db.get_connection()

    placeholders = ", ".join("?" for _ in words)
    ranked_sql = f"""
        SELECT url AS relevant_url,
               origin_url,
               depth,
               job_id,
               SUM(frequency) AS score
        FROM   word_index
        WHERE  word IN ({placeholders})
        GROUP  BY url, origin_url, depth, job_id
        ORDER  BY score DESC, relevant_url ASC
    """

    rows = conn.execute(ranked_sql, words).fetchall()

    deduped: dict[tuple[str, str], dict] = {}
    for row in rows:
        relevant_url = _canonicalize_url(row["relevant_url"])
        origin_url = _canonicalize_url(row["origin_url"])
        key = (relevant_url, origin_url)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = {
                "relevant_url": relevant_url,
                "origin_url": origin_url,
                "depth": row["depth"],
                "score": row["score"],
            }
            continue

        existing["depth"] = min(existing["depth"], row["depth"])
        existing["score"] = max(existing["score"], row["score"])

    ordered = sorted(
        deduped.values(),
        key=lambda item: (-item["score"], item["relevant_url"]),
    )
    total_count = len(ordered)

    if limit is None:
        page_rows = ordered[offset:]
    else:
        page_rows = ordered[offset: offset + limit]

    results = [
        {
            "relevant_url": row["relevant_url"],
            "origin_url": row["origin_url"],
            "depth": row["depth"],
        }
        for row in page_rows
    ]
    return results, total_count
