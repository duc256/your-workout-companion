"""Copy exactly what a cloud build needs into ios/cloud/export/ and check it. Uploads nothing."""
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "ios" / "cloud" / "export"
INCLUDE = [
    ("ios/WorkoutCompanion", "ios/WorkoutCompanion", ("*.swift", "*.plist", "*.json", "*.pbxproj", "*.xcscheme")),
    ("backend/ywc", "backend/ywc", ("*.py", "*.sql")),
    ("backend/fixtures", "backend/fixtures", ("demo.json",)),
    ("backend", "backend", ("requirements.txt",)),
    ("ios/cloud", ".github/workflows", ("build-ios.yml",)),
    ("ios/cloud", "scripts", ("ci.sh", "package.sh")),
]
SECRET = re.compile(r"AIza[0-9A-Za-z_-]{20}|gh[pousr]_[0-9A-Za-z]{20}|BEGIN [A-Z ]*PRIVATE KEY|@gmail\.com|duc256|C:\\Users")
NON_RECURSIVE = ("backend", "ios/cloud")


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    files, problems = [], []
    for source, target, patterns in INCLUDE:
        base = ROOT / source
        for pattern in patterns:
            for path in sorted(base.glob(pattern) if source in NON_RECURSIVE else base.rglob(pattern)):
                destination = OUT / target / path.relative_to(base)
                destination.parent.mkdir(parents=True, exist_ok=True)
                data = path.read_bytes().replace(b"\r\n", b"\n")  # the runner's shell needs LF
                if SECRET.search(data.decode("utf-8")):
                    problems.append(str(path.relative_to(ROOT)))
                destination.write_bytes(data)
                files.append((destination.relative_to(OUT).as_posix(), len(data)))
    for name, size in sorted(files):
        print(f"{size:7d}  {name}")
    print(f"{len(files)} files, {sum(s for _, s in files)} bytes in {OUT.relative_to(ROOT).as_posix()}")
    if problems:
        print("POSSIBLE SECRET OR PERSONAL DETAIL in:", ", ".join(problems))
        return 1
    print("secret and personal-detail scan: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
