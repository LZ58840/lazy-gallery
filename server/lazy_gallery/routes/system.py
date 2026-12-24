"""Status and scans."""

import json
import re
import sqlite3

from fastapi import APIRouter, Request

from ..library.item_files import current_item

router = APIRouter()

SHOWN_JOBS = 100
SHOWN_ISSUES = 500


@router.get("/api/status")
def status(request: Request) -> dict:
    state = request.app.state
    change = state.db.change  # before the data, so that a page can only refresh too often
    with state.db.read() as connection:
        scan = connection.execute(
            "SELECT state, progress FROM jobs WHERE dedupe_key = 'scan' AND state IN ('queued', 'running')"
        ).fetchone()
        issues = connection.execute(
            """SELECT d.name AS folder, s.rel_path, s.kind, s.detail, s.first_seen_at, s.last_seen_at
               FROM scan_issues s LEFT JOIN folders d ON d.id = s.folder_id ORDER BY s.id DESC LIMIT ?""",
            (SHOWN_ISSUES,),
        ).fetchall()

        def count(sql: str) -> int:
            return connection.execute(f"SELECT {sql}").fetchone()[0]

        return {
            "scan": dict(scan) if scan else None,
            "jobs": state.jobs.counts(connection),
            "failed_jobs": _failed_jobs(connection),
            "issues": [{**issue, "item_id": _named_item(connection, issue["detail"])} for issue in issues],
            "issue_count": count("count(*) FROM scan_issues"),
            "cache": {
                "bytes": count("coalesce(sum(bytes), 0) FROM cache_entries"),
                "limit_bytes": state.config.cache_limit_gb * 10**9,
                "grace_bytes": state.config.cache_grace_gb * 10**9,
            },
            "folders": count("count(*) FROM folders WHERE active = 1"),
            "items": count("count(*) FROM items WHERE missing_since IS NULL"),
            "missing": count("count(*) FROM items WHERE missing_since IS NOT NULL"),
            "slideshow_seconds": state.config.slideshow_seconds,
            "change": change,
        }


def _named_item(connection: sqlite3.Connection, detail: str | None) -> int | None:
    """The item that the text of an issue names. scan.DETAILS has the texts."""
    named = re.search(r"\bItem (\d+)", detail or "")
    return current_item(connection, int(named[1])) if named else None


def _failed_jobs(connection: sqlite3.Connection) -> list[dict]:
    """The newest failed jobs, with the item that each one was for."""
    rows = connection.execute(
        """SELECT kind, payload, error, finished_at FROM jobs WHERE state = 'failed'
           ORDER BY finished_at DESC, id DESC LIMIT ?""",
        (SHOWN_JOBS,),
    ).fetchall()
    failed = []
    for row in rows:
        item_id = json.loads(row["payload"]).get("item_id")
        item = None
        if item_id is not None:
            item = connection.execute(
                "SELECT id, name FROM items WHERE id = ?", (current_item(connection, item_id),)
            ).fetchone()
        failed.append(
            {
                "kind": row["kind"],
                "item_id": item and item["id"],
                "name": item and item["name"],
                "error": row["error"],
                "finished_at": row["finished_at"],
            }
        )
    return failed


@router.post("/api/scans", status_code=202)
def start_scan(request: Request) -> dict:
    """Returns the current job if a scan is waiting or running."""
    state = request.app.state
    with state.db.write() as connection:
        return {"job": state.jobs.enqueue(connection, "scan", "scan")}
