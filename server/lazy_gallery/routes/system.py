"""Status and scans."""

from fastapi import APIRouter, Request

router = APIRouter()

SHOWN = 100


@router.get("/api/status")
def status(request: Request) -> dict:
    state = request.app.state
    with state.db.read() as connection:
        queued = connection.execute(
            "SELECT kind, count(*) AS count FROM jobs WHERE state = 'queued' GROUP BY kind"
        ).fetchall()
        running = connection.execute(
            "SELECT id, kind, progress, started_at FROM jobs WHERE state = 'running' ORDER BY priority, id"
        ).fetchall()
        failed_count = connection.execute("SELECT count(*) FROM jobs WHERE state = 'failed'").fetchone()[0]
        failed = connection.execute(
            "SELECT id, kind, error, finished_at FROM jobs WHERE state = 'failed' ORDER BY id DESC LIMIT ?",
            (SHOWN,),
        ).fetchall()
        cache_bytes = connection.execute("SELECT coalesce(sum(bytes), 0) FROM cache_entries").fetchone()[0]
    return {
        "jobs": {
            "queued": {row["kind"]: row["count"] for row in queued},
            "running": [dict(row) for row in running],
            "failed_count": failed_count,
            "failed": [dict(row) for row in failed],  # the newest ones
        },
        "cache": {"bytes": cache_bytes, "limit_bytes": state.config.cache_limit_gb * 10**9},
    }


@router.post("/api/scans")
def start_scan(request: Request) -> dict:
    """Returns the current job if a scan is waiting or running."""
    state = request.app.state
    with state.db.write() as connection:
        return {"job_id": state.jobs.enqueue(connection, "scan", "scan")}
