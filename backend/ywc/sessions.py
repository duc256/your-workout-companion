"""The life of a call: opened, resumed, seen alive, closed. Closing never removes committed sets or memories."""
import uuid
from datetime import datetime, timedelta, timezone

from . import db as database

GRACE_MINUTES = 30
HEARTBEAT_S = 60


def open_session(connection, profile_id, session_id=None):
    """Resume this profile's unended session, or start one. Returns (id, resumed)."""
    if session_id:
        row = connection.execute("SELECT id FROM sessions WHERE id=? AND profile_id=? AND ended_at IS NULL", (session_id, profile_id)).fetchone()
        if row:
            seen(connection, session_id)
            return session_id, True
    new, now = uuid.uuid4().hex, database.now()
    connection.execute("INSERT INTO sessions (id, profile_id, started_at, last_seen_at) VALUES (?,?,?,?)", (new, profile_id, now, now))
    return new, False


def seen(connection, session_id):
    connection.execute("UPDATE sessions SET last_seen_at=? WHERE id=? AND ended_at IS NULL", (database.now(), session_id))


def close(connection, session_id, when=None):
    """End a call: unsaved candidates and open questions go, a running timer is cancelled. Safe to repeat."""
    with database.transaction(connection):
        connection.execute("UPDATE timers SET state='cancelled' WHERE session_id=? AND state='running'", (session_id,))
        connection.execute("UPDATE sessions SET ended_at=COALESCE(ended_at, ?), pending=NULL WHERE id=?", (when or database.now(), session_id))
        connection.execute("DELETE FROM applied WHERE session_id=? AND result LIKE '%\"exercise_new\"%'", (session_id,))  # names nobody confirmed
        connection.execute("DELETE FROM memory_ops WHERE session_id=?", (session_id,))


def expire(connection, active, grace_minutes=GRACE_MINUTES, now=None):
    """Close calls nobody came back to. A connected call is never touched, however silent it is."""
    limit = (now or datetime.now(timezone.utc)) - timedelta(minutes=grace_minutes)
    closed = []
    for row in connection.execute("SELECT id, COALESCE(last_seen_at, started_at) AS seen FROM sessions WHERE ended_at IS NULL").fetchall():
        if row["id"] not in active and datetime.fromisoformat(row["seen"]) < limit:
            close(connection, row["id"], row["seen"])
            closed.append(row["id"])
    return closed
