"""
Flask application — REST API + HTML dashboard for the web crawler.
"""

import json
import time
from flask import Flask, request, jsonify, render_template, Response

import database as db
import crawler
import search as search_engine

app = Flask(__name__)


def _parse_positive_int(raw_value, default: int) -> int:
    try:
        value = int(raw_value)
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------

@app.route("/")
def index_page():
    jobs = db.list_jobs()
    interrupted = db.get_interrupted_jobs()
    return render_template("dashboard.html", jobs=jobs, interrupted=interrupted)


@app.route("/status/<job_id>")
def status_page(job_id):
    job = db.get_job(job_id)
    if not job:
        return "Job not found", 404
    return render_template("status.html", job=job)


@app.route("/search")
def search_page():
    query = request.args.get("q", "")
    page = _parse_positive_int(request.args.get("page"), 1)
    per_page = min(_parse_positive_int(request.args.get("per_page"), 50), 200)
    results = []
    total_count = 0
    total_pages = 0
    if query:
        offset = (page - 1) * per_page
        results, total_count = search_engine.search(
            query,
            limit=per_page,
            offset=offset,
        )
        total_pages = (total_count + per_page - 1) // per_page if total_count else 0
        if total_pages and page > total_pages:
            page = total_pages
            offset = (page - 1) * per_page
            results, total_count = search_engine.search(
                query,
                limit=per_page,
                offset=offset,
            )
    return render_template(
        "search.html",
        query=query,
        results=results,
        total_count=total_count,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
    )


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------

@app.route("/api/index", methods=["POST"])
def api_index():
    data = request.get_json(force=True)
    origin = data.get("origin_url", "").strip()
    max_depth = int(data.get("max_depth", 2))
    max_rate = float(data.get("max_rate", 5.0))
    max_queue_depth = int(data.get("max_queue_depth", 1000))

    if not origin:
        return jsonify({"error": "origin_url is required"}), 400
    if not origin.startswith(("http://", "https://")):
        return jsonify({"error": "origin_url must start with http:// or https://"}), 400

    job_id = crawler.start_crawl(origin, max_depth, max_rate, max_queue_depth)
    return jsonify({"job_id": job_id, "status": "running"}), 201


@app.route("/api/jobs", methods=["GET"])
def api_jobs():
    jobs = db.list_jobs()
    for j in jobs:
        active = crawler.get_active_job(j["id"])
        if active:
            s = active.get_status()
            j["pages_crawled"] = s["pages_crawled"]
            j["pages_queued"] = s["pages_queued"]
            j["back_pressure_active"] = s["back_pressure_active"]
            j["is_running"] = s["is_running"]
            j["status"] = s["status"]
        else:
            j["back_pressure_active"] = False
            j["is_running"] = False
    return jsonify(jobs)


@app.route("/api/status/<job_id>", methods=["GET"])
def api_status(job_id):
    active = crawler.get_active_job(job_id)
    if active:
        status = active.get_status()
        status["logs"] = active.recent_logs(30)
        return jsonify(status)
    job = db.get_job(job_id)
    if not job:
        return jsonify({"error": "not found"}), 404
    job["is_running"] = False
    job["back_pressure_active"] = False
    job["logs"] = []
    return jsonify(job)


@app.route("/api/status/<job_id>/stream")
def api_status_stream(job_id):
    """Server-Sent Events stream for real-time status updates."""
    def generate():
        last_log_count = 0
        while True:
            active = crawler.get_active_job(job_id)
            if active:
                status = active.get_status()
                logs = active.recent_logs(10)
                payload = {
                    "pages_crawled": status["pages_crawled"],
                    "pages_queued": status["pages_queued"],
                    "back_pressure_active": status["back_pressure_active"],
                    "is_running": status["is_running"],
                    "status": status.get("status", "running"),
                    "logs": logs,
                }
            else:
                job = db.get_job(job_id)
                if not job:
                    break
                payload = {
                    "pages_crawled": job["pages_crawled"],
                    "pages_queued": job["pages_queued"],
                    "back_pressure_active": False,
                    "is_running": False,
                    "status": job["status"],
                    "logs": [],
                }

            yield f"data: {json.dumps(payload)}\n\n"

            if not payload["is_running"]:
                break
            time.sleep(1)

    return Response(generate(), mimetype="text/event-stream")


@app.route("/api/search", methods=["GET"])
def api_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "query is required"}), 400
    limit_raw = request.args.get("limit")
    offset = max(0, _parse_positive_int(request.args.get("offset"), 0))
    limit = None
    if limit_raw not in (None, "", "all"):
        limit = _parse_positive_int(limit_raw, 100)

    results, total_count = search_engine.search(query, limit=limit, offset=offset)
    return jsonify({
        "query": query,
        "results": results,
        "count": total_count,
        "returned": len(results),
        "offset": offset,
        "limit": limit,
    })


@app.route("/api/stop/<job_id>", methods=["POST"])
def api_stop(job_id):
    ok = crawler.stop_crawl(job_id)
    if ok:
        return jsonify({"status": "paused"})
    return jsonify({"error": "job not active"}), 404


@app.route("/api/resume/<job_id>", methods=["POST"])
def api_resume(job_id):
    result = crawler.resume_crawl(job_id)
    if result:
        return jsonify({"job_id": result, "status": "running"})
    return jsonify({"error": "job not found"}), 404


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    db.init_db()

    interrupted = db.get_interrupted_jobs()
    if interrupted:
        for j in interrupted:
            db.update_job(j["id"], status="interrupted")
        print(f"[INFO] {len(interrupted)} interrupted job(s) detected — "
              "visit the dashboard to resume them.")

    print("[INFO] Starting server at http://localhost:5000")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
