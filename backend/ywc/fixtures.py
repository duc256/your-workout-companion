"""The reviewed fictional content in fixtures/demo.json."""
import json
import pathlib

from . import auth
from . import db as database
from .records import Records

PATH = pathlib.Path(__file__).parent.parent / "fixtures" / "demo.json"


def load():
    return json.loads(PATH.read_text("utf-8"))


def texts():
    return frozenset(line["text"] for line in load()["lines"].values())


def mock_script():
    return {line["text"]: line["mock"] for line in load()["lines"].values()}


def seed(connection, voice="Kore"):
    """A new fixture-only profile with one earlier session. Returns its id."""
    data = load()["seed"]
    with database.transaction(connection):
        profile = auth.create_profile(connection, voice)
        connection.execute("UPDATE profiles SET fixture_only=1 WHERE id=?", (profile,))
        session = f"earlier-{profile}"
        connection.execute("INSERT INTO sessions (id, profile_id, started_at, ended_at) VALUES (?,?,?,?)",
                           (session, profile, data["started_at"], data["started_at"]))
        records = Records(connection, profile)
        for weight, reps in data["sets"]:
            records.log_sets(session, data["exercise"], weight, data["unit"], reps=reps)
    return profile
