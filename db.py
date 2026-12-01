"""SQLite persistence layer for the job application tracker."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

DB_PATH = Path(__file__).with_name("applications.db")
STATUSES: list[str] = ["None", "Viewed", "Applied", "Interview", "Offer", "Reject or Expired"]
EDITABLE = ["position", "company", "location", "status", "notes", "job_url"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    position     TEXT NOT NULL,
    company      TEXT NOT NULL,
    location     TEXT,
    status       TEXT NOT NULL DEFAULT 'None',
    date_added   DATE NOT NULL DEFAULT (date('now')),
    date_updated DATE NOT NULL DEFAULT (date('now')),
    notes        TEXT,
    job_url      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_position_company
    ON applications (lower(position), lower(company));
"""


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Yield a connection that commits on success and rolls back on error."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create the table and unique index if they do not exist."""
    with get_conn() as conn:
        conn.executescript(SCHEMA)


def fetch_all() -> pd.DataFrame:
    """Return every application as a DataFrame (newest first)."""
    with get_conn() as conn:
        return pd.read_sql_query(
            "SELECT id, position, company, location, status, date_added, "
            "date_updated, notes, job_url FROM applications ORDER BY date_updated DESC, id DESC",
            conn,
        )


def add_application(position: str, company: str, location: str = "", status: str = "None",
                    notes: str = "", job_url: str = "") -> bool:
    """Insert one application. Returns False if it is a duplicate."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO applications (position, company, location, status, notes, job_url) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (position.strip(), company.strip(), location.strip() or None, status,
             notes.strip() or None, job_url.strip() or None),
        )
        return cur.rowcount == 1


def bulk_insert(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Insert many rows, skipping duplicates. Returns (inserted, duplicates)."""
    inserted = 0
    with get_conn() as conn:
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO applications (position, company, location, status, notes, job_url, "
                "date_added, date_updated) VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, date('now')), COALESCE(?, date('now')))",
                (r["position"], r["company"], r.get("location") or None, r.get("status", "None"),
                 r.get("notes") or None, r.get("job_url") or None, r.get("date"), r.get("date")),
            )
            inserted += cur.rowcount
    return inserted, len(rows) - inserted


def update_application(app_id: int, fields: dict[str, Any]) -> None:
    """Update whitelisted columns of one row and bump date_updated.

    Raises sqlite3.IntegrityError if the change would create a duplicate.
    """
    cols = [c for c in fields if c in EDITABLE]
    if not cols:
        return
    sets = ", ".join(f"{c} = ?" for c in cols)  # column names come from a whitelist
    with get_conn() as conn:
        conn.execute(f"UPDATE applications SET {sets}, date_updated = date('now') WHERE id = ?",
                     [fields[c] for c in cols] + [app_id])


def delete_applications(ids: list[int]) -> int:
    """Delete rows by id. Returns the number deleted."""
    if not ids:
        return 0
    with get_conn() as conn:
        cur = conn.executemany("DELETE FROM applications WHERE id = ?", [(int(i),) for i in ids])
        return cur.rowcount


def upsert_captured(rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Insert new rows; for existing ones update status only if still None/Viewed/Applied.

    Manual progress (Interview, Offer, Reject or Expired) is never overwritten.
    Returns (inserted, updated, unchanged).
    """
    ins = upd = same = 0
    with get_conn() as conn:
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO applications (position, company, location, status, notes, job_url, "
                "date_added, date_updated) VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, date('now')), COALESCE(?, date('now')))",
                (r["position"], r["company"], r.get("location") or None, r["status"], r.get("notes") or None,
                 r.get("job_url") or None, r.get("date"), r.get("date")))
            if cur.rowcount:
                ins += 1
                continue
            ex = conn.execute("SELECT id, status FROM applications WHERE lower(position) = lower(?) "
                              "AND lower(company) = lower(?)", (r["position"], r["company"])).fetchone()
            if ex and ex["status"] != r["status"] and ex["status"] in ("None", "Viewed", "Applied"):
                conn.execute("UPDATE applications SET status = ?, date_updated = COALESCE(?, date('now')) "
                             "WHERE id = ?", (r["status"], r.get("date"), ex["id"]))
                upd += 1
            else:
                same += 1
    return ins, upd, same


def delete_all() -> int:
    """Delete every application and restart ids from 1. Returns the number deleted."""
    with get_conn() as conn:
        n = conn.execute("DELETE FROM applications").rowcount
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'applications'")
        return n