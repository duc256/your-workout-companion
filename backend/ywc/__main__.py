"""python -m ywc init | pair | devices | revoke | certs | serve"""
import argparse
import datetime
import ipaddress
import json
import pathlib
import sys

from . import auth, fixtures, operations, private
from . import db as database

ROOT = pathlib.Path(__file__).parent.parent
DEFAULTS = {"data_dir": "data", "host": "127.0.0.1", "port": 8765, "tls_cert": None, "tls_key": None, "voice": "Kore", "session_grace_minutes": 30}


def settings(args):
    config = dict(DEFAULTS)
    path = pathlib.Path(args.config) if args.config else ROOT / "config.json"
    if path.exists():
        given = json.loads(path.read_text("utf-8"))
        unknown = set(given) - set(DEFAULTS)
        if unknown:
            sys.exit(f"unknown settings in {path.name}: {', '.join(sorted(unknown))} (secrets do not belong in this file)")
        config.update(given)
    for name in DEFAULTS:
        if getattr(args, name, None) is not None:
            config[name] = getattr(args, name)
    if not isinstance(config["session_grace_minutes"], (int, float)) or isinstance(config["session_grace_minutes"], bool) or not 1 <= config["session_grace_minutes"] <= 1440:
        sys.exit("session_grace_minutes must be from 1 to 1440")
    config["data_dir"] = (ROOT / config["data_dir"]).resolve()
    return config


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parser():
    top = argparse.ArgumentParser(prog="python -m ywc")
    top.add_argument("--config")
    top.add_argument("--data-dir", dest="data_dir")
    commands = top.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create or update the database").add_argument("--real", action="store_true", help="a new, empty folder for real workouts: local logger only")
    pair = commands.add_parser("pair", help="print a one-time code for a device")
    pair.add_argument("--profile", help="existing profile id; default is the only one, or a new one")
    pair.add_argument("--fixture", action="store_true", help="new fictional profile with one earlier session")
    commands.add_parser("devices", help="list enrolled devices")
    commands.add_parser("revoke", help="revoke a device").add_argument("device_id")
    commands.add_parser("certs", help="create a TLS certificate").add_argument("--host", action="append", default=[], required=True)
    serve = commands.add_parser("serve", help="run the server")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.add_argument("--tls-cert", dest="tls_cert")
    serve.add_argument("--tls-key", dest="tls_key")
    serve.add_argument("--provider", choices=["mock", "gemini"], default="mock")
    serve.add_argument("--confirm-free-tier", action="store_true")
    serve.add_argument("--mock-today", type=datetime.date.fromisoformat, help="mock voice only: pretend it is this date, for demonstrations")
    serve.add_argument("--show-heard", action="store_true", help="mock voice only: show the recognized words in this window; they are not stored")
    serve.add_argument("--sound-check", action="store_true", help="mock voice only: play prepared test sounds, to try speaker, Bluetooth and interrupting without a voice service")
    serve.add_argument("--private", action="store_true", help="refuse to start unless this folder was made for real workouts (init --real)")
    serve.add_argument("--max-connections", type=int, help="live only: refuse to open more than this many in one run")
    return top


def build(config, provider, confirm_free_tier=False, max_connections=None, today=None, show_heard=False, sound_check=False, memory=True):
    """(app, label). The mock path never imports the Google SDK."""
    from .app import create_app

    data = config["data_dir"]
    grace = {"grace_minutes": config.get("session_grace_minutes", 30)}
    database_path = data / "companion.db"
    if provider == "mock":
        from .providers.mock import MockProvider

        script = fixtures.mock_script()
        if sound_check:
            from .providers import soundcheck

            clips = soundcheck.load(ROOT / "data" / "sound-check")
            return (create_app(database_path, lambda voice: soundcheck.SoundCheckProvider(script, clips, show_heard=show_heard), **grace),
                    f"MOCK voice with SOUND CHECK: {len(clips)} test sounds from this PC, not the companion's voice, nothing sent to Google")
        clock = {"clock": lambda: datetime.datetime.combine(today, datetime.time(12)).astimezone()} if today else {}
        return create_app(database_path, lambda voice: MockProvider(script, show_heard=show_heard), memory_allowed=memory, **clock, **grace), "MOCK voice (not speech, nothing sent to Google)"
    from .providers import gemini

    ledger = gemini.Ledger(ROOT / "data" / "live-connections.json", run_cap=max_connections, extra=gemini.APPROVED_EXTRA)  # one count, whatever data folder is used
    ledger.check()  # before asking for the key
    key = gemini.api_key(confirm_free_tier)
    client = gemini.build_client(key)
    print("loading the local speech recognizer...", flush=True)
    recognizer = gemini.LocalRecognizer(ROOT / "data" / "asr")

    def factory(voice):
        return gemini.GeminiProvider(client, ledger, recognizer, voice, operations.declarations())
    app = create_app(database_path, factory, live_texts=fixtures.texts(), clip_dir=data / "clips", **grace)
    return app, f"LIVE {gemini.MODEL}, fixture lines only"


def main(argv=None):
    args = parser().parse_args(argv)
    config = settings(args)
    data = config["data_dir"]
    if args.command == "certs":
        from . import tls

        cert, key, fingerprint = tls.generate(data / "tls", args.host)
        print(f"certificate: {cert}\nprivate key: {key} (keep on this PC)\nSHA-256 fingerprint for pinning: {fingerprint}\n"
              f"the same in groups, for reading or typing: {' '.join(fingerprint[i:i + 4] for i in range(0, 64, 4))}")
        return 0
    try:
        if args.command == "init" and args.real:
            private.make(data)
    except RuntimeError as error:
        print(f"BLOCKED: {error}", file=sys.stderr)
        return 2
    real = private.is_private(data)
    if args.command == "serve" and args.private and not real:
        print("BLOCKED: this folder was not made for real workouts (see init --real)", file=sys.stderr)
        return 2
    version = database.migrate(data / "companion.db")
    if args.command == "serve":
        if not is_loopback(config["host"]) and not (config["tls_cert"] and config["tls_key"]):
            print("refusing to listen beyond this PC without TLS: pass --tls-cert and --tls-key (see certs)", file=sys.stderr)
            return 2
        if args.sound_check and args.provider != "mock":
            print("--sound-check is only for the mock voice", file=sys.stderr)
            return 2
        if real:
            db = database.connect(data / "companion.db")
            unsafe = private.why_not(args, db)
            db.close()
            if unsafe:
                print(f"BLOCKED: this folder is for real workouts: {unsafe}", file=sys.stderr)
                return 2
            private.lock_network(config["host"])
        try:
            app, label = build(config, args.provider, args.confirm_free_tier, args.max_connections, args.mock_today, args.show_heard, args.sound_check, memory=not real)
            label += "\nPRIVATE: real workouts. Outgoing connections, shown words and memory are off." if real else ""
        except RuntimeError as error:
            print(f"BLOCKED: {error}", file=sys.stderr)
            return 2
        import uvicorn

        scheme = "https" if config["tls_cert"] else "http"
        print(f"{label}\nlistening on {scheme}://{config['host']}:{config['port']}", flush=True)
        uvicorn.run(app, host=config["host"], port=config["port"], ssl_certfile=config["tls_cert"], ssl_keyfile=config["tls_key"],
                    log_level="warning", access_log=False, ws_max_size=8192)
        return 0
    db = database.connect(data / "companion.db")
    try:
        if args.command == "init":
            print(f"database ready at version {version}: {data / 'companion.db'}")
        elif args.command == "pair":
            profile = args.profile
            if args.fixture and real:
                print("BLOCKED: this folder is for real workouts, not for a fictional profile", file=sys.stderr)
                return 2
            if args.fixture:
                profile = fixtures.seed(db, config["voice"])
            elif not profile:
                ids = [r["id"] for r in db.execute("SELECT id FROM profiles WHERE fixture_only=0")]
                if len(ids) > 1:
                    print("several profiles; pass --profile", file=sys.stderr)
                    return 2
                profile = ids[0] if ids else auth.create_profile(db, config["voice"])
            print(f"code (valid {auth.CODE_TTL_S // 60} minutes, one use): {auth.new_code(db, profile)}")
        elif args.command == "devices":
            for row in db.execute("SELECT id, name, created_at, revoked_at FROM devices ORDER BY created_at"):
                print(row["id"], row["name"], row["created_at"][:10], "REVOKED" if row["revoked_at"] else "")
        else:
            done = auth.revoke(db, args.device_id)
            print("revoked" if done else "no active device with that id")
            return 0 if done else 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
