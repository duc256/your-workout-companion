"""Look inside a downloaded app package on Windows, independently of the cloud build. Changes nothing.

usage: python ios/tools/inspect_ipa.py path/to/file.ipa
"""
import hashlib
import pathlib
import plistlib
import re
import struct
import sys
import zipfile

BUNDLE = "dev.ywc.companion"
USAGE = ("NSMicrophoneUsageDescription", "NSSpeechRecognitionUsageDescription", "NSLocalNetworkUsageDescription")
UNWANTED = re.compile(r"\.(mobileprovision|json|db|sqlite\w*|xctest|log|pem|key|crt|p12|wav|dylib)(/|$)|_CodeSignature", re.I)
PRIVATE = re.compile(rb"AIza[0-9A-Za-z_-]{20}|gh[pousr]_[0-9A-Za-z]{20}|BEGIN [A-Z ]*PRIVATE KEY|@gmail\.com|duc256|C:\\Users|192\.168\.(?!1\.20\b)\d")
SIGNATURE, BUILD_VERSION, ARM64, EXECUTABLE, IOS = 0x1D, 0x32, 0x0100000C, 2, 2


def mach_o(data):
    magic, cpu, _, kind, count = struct.unpack_from("<5I", data)
    if magic != 0xFEEDFACF:
        return {"thin": False}
    offset, commands, platform = 32, set(), None
    for _ in range(count):
        command, size = struct.unpack_from("<2I", data, offset)
        commands.add(command)
        if command == BUILD_VERSION:
            platform = struct.unpack_from("<I", data, offset + 8)[0]
        offset += size
    return {"thin": True, "arm64": cpu == ARM64, "executable": kind == EXECUTABLE, "platform": platform, "signed": SIGNATURE in commands}


def inspect(path):
    """(checks, facts): checks is [(name, passed)]."""
    package = zipfile.ZipFile(path)
    names = package.namelist()
    root = "Payload/WorkoutCompanion.app/"
    info = plistlib.loads(package.read(root + "Info.plist"))
    code = package.read(root + "WorkoutCompanion")
    built = mach_o(code)
    transport = info.get("NSAppTransportSecurity", {})
    files = [n for n in names if not n.endswith("/")]
    checks = [
        ("archive is intact", package.testzip() is None),
        ("holds one app and nothing beside it", all(n == "Payload/" or n.startswith(root) for n in names)),
        ("built for a real iPhone: arm64, iOS", all(built.get(k) for k in ("thin", "arm64", "executable")) and built["platform"] == IOS),
        ("not signed yet, no signing profile", not built.get("signed")),
        ("bundle identifier", info.get("CFBundleIdentifier") == BUNDLE),
        ("runs on iOS 17.4 and later", info.get("MinimumOSVersion") == "17.4"),
        ("asks for microphone, speech and local network with a reason", all(info.get(k) for k in USAGE)),
        ("background audio and nothing else", info.get("UIBackgroundModes") == ["audio"]),
        ("transport security kept: only local networking is allowed", transport == {"NSAllowsLocalNetworking": True}),
        ("no data, certificates, logs, tests or extra code", not any(UNWANTED.search(n) for n in names)),
        ("no secret or private detail in any file", not any(PRIVATE.search(package.read(n)) for n in files)),
        ("no debug input field", b"Test line (debug build)" not in code),
    ]
    facts = {"file": pathlib.Path(path).name, "bytes": pathlib.Path(path).stat().st_size, "sha256": hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest(),
             "version": info.get("CFBundleShortVersionString"), "build": info.get("CFBundleVersion"), "sdk": info.get("DTSDKName"), "contents": files}
    return checks, facts


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    checks, facts = inspect(sys.argv[1])
    for name, value in facts.items():
        print(f"{name}: {value}")
    for name, passed in checks:
        print("ok  " if passed else "FAIL", name)
    print(f"{sum(p for _, p in checks)}/{len(checks)} checks passed. This does not show that it can be signed or runs on a phone.")
    return 0 if all(p for _, p in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
