"""A data folder for real workouts. The rule belongs to the folder, not to a flag that can be forgotten.

In such a folder only the silent local logger runs: no AI service, no test sounds, no words shown, no memory,
and this program cannot open a connection to anything but this PC. It fails instead of falling back.
"""
import ipaddress
import pathlib
import sys

MARKER = "PRIVATE.txt"
NOTE = ("Real workouts. This folder is used only with the silent local logger.\n"
        "Nothing here may be copied into tests, builds, Git, chats or a portfolio.\nDo not delete this file: it keeps the protection on.\n")
_SERVICES = ("google", "faster_whisper")


def is_private(folder):
    return (pathlib.Path(folder) / MARKER).exists()


def make(folder):
    folder = pathlib.Path(folder)
    if not is_private(folder):
        if folder.exists() and any(folder.iterdir()):
            raise RuntimeError("a folder for real workouts must start empty; choose a new name")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / MARKER).write_text(NOTE, "utf-8")


def why_not(args, connection):
    """What makes this start unsafe for real workouts, or None."""
    if args.provider != "mock":
        return "only the silent local logger may run here, no voice service"
    for name in ("show_heard", "sound_check", "mock_today", "confirm_free_tier", "max_connections"):
        if getattr(args, name):
            return f"--{name.replace('_', '-')} is for tests with invented sentences"
    if connection.execute("SELECT 1 FROM profiles WHERE fixture_only=1 LIMIT 1").fetchone():
        return "there is a fictional profile in this folder"
    if connection.execute("SELECT 1 FROM profiles WHERE memory_on=1 LIMIT 1").fetchone():
        return "personal memory is on for a profile in this folder"
    return None


def _local(host, own):
    if host in (None, "", b"", "localhost", own):
        return True
    try:
        return ipaddress.ip_address(host.decode() if isinstance(host, bytes) else host).is_loopback
    except ValueError:
        return False


def lock_network(own):
    """For the rest of this process: no outgoing connection, no name lookup and no AI library. The phone still connects to us."""
    def hook(event, args):
        if event in ("socket.connect", "socket.sendto"):
            address = args[1]
            if isinstance(address, tuple) and not _local(address[0], None):
                raise PermissionError("private mode: outgoing connections are blocked")
        elif event in ("socket.getaddrinfo", "socket.gethostbyname") and not _local(args[0], own):
            raise PermissionError("private mode: name lookups are blocked")
        elif event == "import" and args[0].startswith(_SERVICES):
            raise PermissionError("private mode: voice services are blocked")
    sys.addaudithook(hook)
