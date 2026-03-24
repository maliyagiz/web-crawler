# Product Requirements Document (PRD)

## Web Crawler & Search Engine

**Version:** 1.0
**Date:** March 2026
**Author:** AI-Aided Computer Engineering — Homework 1

---

## 1. Overview

Build a web crawler and real-time search engine that runs entirely on localhost. The system exposes two core capabilities — **index** and **search** — through a REST API and a web-based dashboard. The crawler fetches pages starting from an origin URL up to a configurable depth, indexes their textual content, and makes them searchable immediately — even while crawling is still in progress.

## 2. Goals

- Demonstrate architectural sensibility in concurrent system design.
- Implement back-pressure mechanisms to manage crawler load.
- Use language-native libraries (no Scrapy, BeautifulSoup, or similar high-level frameworks).
- Provide a real-time dashboard showing system state.
- Support resumption of interrupted crawl jobs.

## 3. Technical Requirements

### 3.1 Index (Crawler)

| Requirement | Details |
|---|---|
| **Input** | `origin` (URL) and `k` (max depth, integer) |
| **Behavior** | BFS traversal starting from `origin`, following discovered links up to `k` hops away |
| **Uniqueness** | A visited-URL set with **URL canonicalization** ensures no page is crawled twice within a job (handles encoding variants, trailing slashes, etc.) |
| **Back Pressure** | Token-bucket rate limiter (max pages/sec) + blocking bounded queue + concurrent request semaphore. Producers **block** when the queue is full; URLs are never dropped |
| **Scale** | Designed for large crawls on a single machine (thread pool, bounded queues) |
| **Persistence** | Crawl queue and visited pages stored in SQLite so jobs survive restarts |

### 3.2 Search

| Requirement | Details |
|---|---|
| **Input** | `query` (string) |
| **Output** | List of **all** `(relevant_url, origin_url, depth)` triples matching the query |
| **Relevancy** | TF-based keyword frequency scoring across indexed page content |
| **Unicode** | Queries and indexed text are normalized (`casefold` + NFC/NFD) so Turkish and other non-ASCII keywords match correctly |
| **Live results** | Search reads from the same SQLite database (WAL mode) that the crawler writes to, so new pages appear in results immediately |
| **Concurrency** | SQLite WAL mode allows concurrent readers and a single writer without blocking |

### 3.3 UI / Dashboard

| Page | Purpose |
|---|---|
| **Dashboard** | Start a new crawl job (origin URL, depth, optional rate/queue limits); list all jobs with status |
| **Status** | Real-time view of a single job — pages crawled, queue depth, back-pressure state, logs (via Server-Sent Events) |
| **Search** | Query input, paginated results table showing relevant_url, origin_url, depth |

### 3.4 Resume After Interruption (Bonus)

- On startup, detect jobs left in `running` state and expose a "Resume" action.
- The crawl queue is persisted in SQLite; already-visited URLs are not re-fetched.

## 4. Technology Stack

| Layer | Choice | Rationale |
|---|---|---|
| Language | Python 3.10+ | Widely available, rich standard library |
| HTTP client | `urllib.request` | Language-native; avoids `requests` / `httpx` |
| HTML parser | `html.parser.HTMLParser` | Language-native; avoids BeautifulSoup / lxml |
| Concurrency | `threading`, `queue` | Language-native thread pool and bounded queues |
| Database | SQLite 3 (WAL mode) | Built into Python, zero-setup, file-based |
| Web framework | Flask | Lightweight; does not perform core crawl work |

## 5. Architecture

```
┌─────────────────────────────────────────────────┐
│                   Flask Server                   │
│  POST /api/index ── GET /api/search             │
│  GET  /api/jobs  ── GET /api/status/<id>        │
│  GET  /api/status/<id>/stream  (SSE)            │
├─────────────────────────────────────────────────┤
│              Crawler Engine                       │
│  ┌──────────┐  ┌────────────┐  ┌─────────────┐ │
│  │ BFS Loop │──│ HTML Parser│──│ Word Indexer │ │
│  └──────────┘  └────────────┘  └─────────────┘ │
│       │                                          │
│  ┌──────────────────────────────────────────┐   │
│  │ Back Pressure: Token Bucket + Queue Cap  │   │
│  └──────────────────────────────────────────┘   │
├─────────────────────────────────────────────────┤
│              SQLite (WAL Mode)                   │
│  crawl_jobs │ pages │ word_index │ crawl_queue  │
└─────────────────────────────────────────────────┘
```

## 6. Database Schema

### crawl_jobs
Stores metadata for each crawl job.

| Column | Type | Notes |
|---|---|---|
| id | TEXT PK | UUID |
| origin_url | TEXT | Starting URL |
| max_depth | INTEGER | Max hop count |
| status | TEXT | running / completed / paused / failed / interrupted |
| pages_crawled | INTEGER | Counter |
| pages_queued | INTEGER | Current queue size |
| max_rate | REAL | Pages per second limit |
| max_queue_depth | INTEGER | Queue capacity |
| created_at | TIMESTAMP | Auto |
| updated_at | TIMESTAMP | Auto |

### pages
Stores every successfully crawled page.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | Auto-increment |
| url | TEXT | Page URL |
| job_id | TEXT FK | References crawl_jobs |
| origin_url | TEXT | Origin of the crawl |
| depth | INTEGER | Hop distance from origin |
| title | TEXT | Page title |
| content_text | TEXT | Extracted visible text |
| crawled_at | TIMESTAMP | Auto |
| UNIQUE(url, job_id) | | Prevents duplicates |

### word_index
Inverted index mapping words to pages.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | Auto-increment |
| word | TEXT | Lowercased token |
| url | TEXT | Page where word was found |
| origin_url | TEXT | Origin URL for the crawl |
| depth | INTEGER | Depth of the page |
| frequency | INTEGER | Occurrences of this word on this page |
| job_id | TEXT FK | References crawl_jobs |

### crawl_queue
Persisted frontier for resume support.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | Auto-increment |
| job_id | TEXT FK | References crawl_jobs |
| url | TEXT | URL to crawl |
| depth | INTEGER | Depth of this URL |

## 7. Back-Pressure Strategy

1. **Token Bucket Rate Limiter** — configurable tokens per second; each HTTP fetch consumes one token; thread blocks when bucket is empty.
2. **Blocking Bounded Queue** — the URL frontier (Python `queue.Queue`) has a `maxsize`; producers **block** (wait) when the queue is full, ensuring no URLs are dropped.
3. **Concurrency Semaphore** — limits the number of in-flight HTTP requests via `threading.Semaphore`.

## 8. Non-Functional Requirements

- The entire system runs on `localhost` with zero external services.
- Installation: `pip install -r requirements.txt && python app.py`.
- The UI must be usable in any modern browser.
- Code must be clean, well-structured, and explainable.

## 9. Deliverables

| File | Purpose |
|---|---|
| `product_prd.md` | This document |
| `readme.md` | Human-readable project documentation |
| `recommendation.md` | Production deployment recommendations |
| `app.py` | Flask entry point |
| `crawler.py` | Crawler engine |
| `search.py` | Search engine |
| `database.py` | Database layer |
| `html_parser.py` | Native HTML parser |
| `templates/` | Jinja2 HTML templates |
| `static/` | CSS and JavaScript assets |
| `data/storage/` | Crawled word index files (one per letter: `a.data` … `z.data`) |
| `requirements.txt` | Python dependencies |
