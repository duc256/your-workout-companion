"""Owner-device enrolment: a one-time code from the PC becomes a revocable random token.

Only hashes are stored. The profile comes from the token, never from a request.
"""
import hashlib
import secrets
import time
import uuid

from . import db as database

CODE_TTL_S = 600
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def create_profile(connection, voice="Kore", profile_id=None):
    profile_id = profile_id or uuid.uuid4().hex
    connection.execute("INSERT INTO profiles (id, voice, created_at) VALUES (?,?,?)", (profile_id, voice, database.now()))
    return profile_id


def new_code(connection, profile_id, clock=time.time):
    code = "".join(secrets.choice(_ALPHABET) for _ in range(10))
    connection.execute("INSERT INTO enrollment_codes (code_hash, profile_id, expires_at) VALUES (?,?,?)", (_hash(code), profile_id, clock() + CODE_TTL_S))
    return code


def enroll(connection, code, device_name, clock=time.time):
    with database.transaction(connection):
        row = connection.execute("SELECT * FROM enrollment_codes WHERE code_hash=?", (_hash(code.strip().upper()),)).fetchone()
        if not row or row["used_at"] or row["expires_at"] < clock():
            return None
        connection.execute("UPDATE enrollment_codes SET used_at=? WHERE code_hash=?", (database.now(), row["code_hash"]))
        device_id, token = uuid.uuid4().hex, secrets.token_urlsafe(32)
        connection.execute("INSERT INTO devices (id, profile_id, name, token_hash, created_at) VALUES (?,?,?,?,?)",
                           (device_id, row["profile_id"], device_name[:60], _hash(token), database.now()))
    return {"device_id": device_id, "token": token, "profile_id": row["profile_id"]}


def device_for(connection, authorization):
    """The device row for 'Bearer <token>', or None."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return connection.execute("SELECT * FROM devices WHERE token_hash=? AND revoked_at IS NULL", (_hash(token),)).fetchone()


def revoke(connection, device_id):
    return connection.execute("UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (database.now(), device_id)).rowcount == 1
