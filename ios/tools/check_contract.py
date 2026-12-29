"""Windows-runnable checks of the Swift client against the server contract. Not a compile.

    backend\\.venv\\Scripts\\python ios\\tools\\check_contract.py
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from ywc import protocol  # noqa: E402

APP = ROOT / "ios" / "WorkoutCompanion" / "App"


def main():
    swift = {p.name: p.read_text("utf-8") for p in APP.glob("*.swift")}
    wire = swift["Protocol.swift"] + swift["Memory.swift"]
    log = json.loads((ROOT / "ios/WorkoutCompanion/Tests/call.json").read_text("utf-8"))
    failures = []

    def check(name, ok, note=""):
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  {note}"))
        if not ok:
            failures.append(name)

    outgoing = [e["msg"] for e in log if e["dir"] == "out"]
    for message in outgoing:
        protocol.CLIENT.validate_python(message)
    check(f"server accepts all {len(outgoing)} recorded client messages", True)
    built = set(re.findall(r'"type": "([a-z_.]+)"', wire))
    accepted = set(re.findall(r'Literal\["([a-z_.]+)"\]', (ROOT / "backend/ywc/protocol.py").read_text("utf-8")))
    check("Swift builds only message types the server accepts", built <= accepted, built - accepted)
    incoming = [e["msg"] for e in log if e["dir"] == "in"]
    types = {m["type"] for m in incoming}
    handled = set(re.findall(r'case "([a-z_.]+)": event', wire))
    check("every recorded server type is handled", types <= handled, types - handled)
    named = set(re.findall(r'"([a-z_0-9]+)"', wire)) | set(re.findall(r"\blet (\w+):", wire))
    for keys in re.findall(r"enum CodingKeys: String, CodingKey \{([^}]*)\}", wire):
        named |= {part.strip() for part in re.sub(r"\bcase\b", ",", keys).split(",") if part.strip() and "=" not in part}
    missing = set()

    def walk(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                if key not in named and key != "timing":
                    missing.add(key)
                if key != "timing":
                    walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)
    walk(incoming)
    check("every server field has a Swift name", not missing, missing)
    required = {"state": {"quiet", "muted", "effort"}, "screen": {"utterance_id", "text", "status"},
                "turn.done": {"utterance_id", "outcome", "reason"}, "error": {"code", "message", "retryable"}}
    short = {(m["type"], tuple(sorted(required[m["type"]] - set(m)))) for m in incoming if m["type"] in required and required[m["type"]] - set(m)}
    check("recorded messages carry every field Swift requires", not short, short)
    everything = "\n".join(swift.values())
    check("on-device recognition is required", "requiresOnDeviceRecognition = true" in everything and "requiresOnDeviceRecognition = false" not in everything)
    check("no audio is written or uploaded", not re.search(r"AVAudioRecorder|AVAudioFile|\.upload\(|\.data\(buffer", everything))
    check("no cleartext or accept-all transport", "NSAllowsArbitraryLoads" not in (APP.parent / "Info.plist").read_text("utf-8"))
    check("no API key or provider address in the app", not re.search(r"AIza|googleapis|GEMINI_API_KEY", everything))
    check("no logging calls", not re.search(r"\bprint\(|NSLog|os_log|Logger\(", everything))
    for name, text in swift.items():
        code = re.sub(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|//[^\n]*', "", text)
        for open_, close in ("{}", "()", "[]"):
            if code.count(open_) != code.count(close):
                failures.append(name)
                print(f"FAIL  {name}: unbalanced {open_}{close}")
    print(f"\n{'all checks passed' if not failures else str(len(failures)) + ' problem(s)'}; Swift was NOT compiled")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
