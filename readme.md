# Web Crawler & Search Engine

A web crawler and real-time search engine built with Python. The system crawls web pages starting from an origin URL up to a configurable depth, indexes their content, and makes them searchable — even while crawling is still in progress.

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run the application
python app.py
```

Open your browser at **http://localhost:5000**.

## Features

### Crawler (Index)
- **BFS traversal** from an origin URL up to depth *k*
- **Visited-URL set** with URL canonicalization prevents duplicate crawls
- **Back-pressure** controls (the crawler **blocks** when overloaded, never drops URLs):
  - Token-bucket rate limiter (configurable pages/second)
  - Bounded queue with blocking put (configurable max queue depth)
  - Concurrency semaphore (limits in-flight HTTP requests)
- **Thread pool** with 4 worker threads per job
- **Unicode URL support** — handles non-ASCII characters in URLs (e.g. Turkish, Arabic, CJK)

### Search
- Keyword-frequency (TF) scoring across all indexed pages
- Returns **all relevant URLs** as `(relevant_url, origin_url, depth)` triples
- Unicode normalization ensures Turkish queries like `İstanbul`, `istanbul`, `nüfus`, `nufus` all match
- The web UI paginates results; the API returns all results by default (optional `limit`/`offset`)
- **Concurrent with active crawls** — new pages appear in results immediately thanks to SQLite WAL mode

### Web Dashboard
- **Dashboard page** — start new crawl jobs, view all jobs with live status
- **Status page** — real-time view of a single job via Server-Sent Events (pages crawled, queue depth, back-pressure indicator, live logs)
- **Search page** — query indexed content with scored results

### Resume After Interruption
- Crawl queue and visited pages are persisted in SQLite
- On restart, interrupted jobs are detected automatically
- Click "Resume" on the dashboard to continue where the crawl left off

## Architecture

```
Flask Server (app.py)
    ├── REST API
    │     POST /api/index          Start a crawl
    │     GET  /api/jobs           List all jobs
    │     GET  /api/status/<id>    Job status (JSON)
    │     GET  /api/status/<id>/stream   SSE live stream
    │     GET  /api/search?q=...   Search indexed pages
    │     POST /api/stop/<id>      Pause a crawl
    │     POST /api/resume/<id>    Resume interrupted crawl
    │
    ├── Crawler Engine (crawler.py)
    │     Token-bucket rate limiter
    │     Bounded queue (back pressure)
    │     Worker thread pool
    │     BFS depth-limited traversal
    │
    ├── HTML Parser (html_parser.py)
    │     Language-native html.parser.HTMLParser
    │     Extracts links, title, and visible text
    │
    ├── Search Engine (search.py)
    │     TF-based keyword scoring
    │     Concurrent reads via SQLite WAL
    │
    └── SQLite Database (database.py)
          WAL mode for concurrent read/write
          Tables: crawl_jobs, pages, word_index, crawl_queue
```

## Technology Choices

| Component | Technology | Rationale |
|---|---|---|
| HTTP client | `urllib.request` | Python standard library (language-native) |
| HTML parser | `html.parser.HTMLParser` | Python standard library (language-native) |
| Concurrency | `threading` + `queue` | Python standard library |
| Database | SQLite 3 (WAL mode) | Built into Python, zero external setup |
| Web framework | Flask | Lightweight; serves API/UI only |

No high-level crawling frameworks (Scrapy) or HTML parsing libraries (BeautifulSoup, lxml) are used. All core functionality relies on Python's standard library. Unicode normalization (`unicodedata`, `casefold`) and IDNA encoding ensure correct behaviour across languages.

## Project Structure

```
web-crawler/
├── app.py              Flask application & API routes
├── crawler.py          Core crawler engine
├── search.py           Search engine
├── database.py         SQLite database layer
├── html_parser.py      Language-native HTML parser
├── templates/
│   ├── base.html       Base template (navbar, layout)
│   ├── dashboard.html  Start crawls + job list
│   ├── status.html     Single job real-time status
│   └── search.html     Search interface
├── static/
│   ├── css/style.css   Dashboard styles
│   └── js/app.js       Client-side utilities
├── data/
│   └── storage/        Crawled word index exported by first letter
│       ├── a.data      Words starting with 'a' (word  url  origin  depth  freq)
│       ├── b.data
│       └── ...z.data
├── requirements.txt    Python dependencies
├── product_prd.md      Product Requirements Document
├── recommendation.md   Production deployment recommendations
└── readme.md           This file
```

## Configuration

When starting a crawl, you can configure:

| Parameter | Default | Description |
|---|---|---|
| `origin_url` | *(required)* | URL to start crawling from |
| `max_depth` | 2 | Maximum number of hops from origin |
| `max_rate` | 5.0 | Maximum pages fetched per second |
| `max_queue_depth` | 1000 | Maximum URLs in the crawl queue |

These can be set via the web UI or the REST API.

## API Reference

### Start a crawl
```
POST /api/index
Body: {"origin_url": "https://example.com", "max_depth": 2}
Response: {"job_id": "abc123", "status": "running"}
```

### Search
```
GET /api/search?q=python+tutorial
Response: {"query": "...", "results": [...], "count": N, "returned": N}
```

Optional pagination:
```
GET /api/search?q=python+tutorial&limit=50&offset=0
```

### Job status
```
GET /api/status/<job_id>
Response: {pages_crawled, pages_queued, back_pressure_active, status, logs}
```

### Live status stream (SSE)
```
GET /api/status/<job_id>/stream
```

### List all jobs
```
GET /api/jobs
```

### Stop / Resume
```
POST /api/stop/<job_id>
POST /api/resume/<job_id>
```
