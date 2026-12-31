"""The speech check with real sound, offline: a Windows voice speaks, the local recognizer listens, verify.py judges.

python -m client.speech_check      nothing is sent anywhere; Windows only

A synthetic Windows voice is clearer than a phone in a gym, and it is not Gemini's voice.
"""
import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time
import wave

from ywc import sentences, verify
from ywc.providers.gemini import LocalRecognizer

ROOT = pathlib.Path(__file__).parent.parent
SPEAK = """$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Speech
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$v = New-Object System.Speech.Synthesis.SpeechSynthesizer
foreach ($j in (Get-Content -Raw -Encoding UTF8 $env:YWC_JOBS | ConvertFrom-Json)) { $v.SetOutputToWaveFile($j.path,$f); $v.Speak([string]$j.text); $v.SetOutputToNull() }"""
PRESS = "incline dumbbell press"


def one(weight, reps):
    return {"weight": weight, "unit": "lb", "reps": reps, "load_basis": "per_hand"}


def cases():
    past = {"exercise": PRESS, "scope": "previous", "found": True, "current": [], "previous": {"date": "2026-12-20", "sets": [one(60, 8), one(60, 7)]}}
    brief = {"kind": "history", "names": [PRESS], **past, "sentence": sentences.history(past), "say": sentences.short_history(past, False, False)}
    last = {"kind": "history", "names": [PRESS], **past, "sentence": sentences.history(past)}
    nothing = {"exercise": "deadlift", "scope": "previous", "found": False, "current": [], "previous": None}
    none = {"kind": "history", "names": [PRESS], **nothing, "sentence": sentences.history(nothing)}
    held = {"exercise": PRESS, "found": True, "set": one(70, 5), "new": False, "today": True, "asked_new": False}
    top = {"kind": "record", "names": [PRESS], **held, "must_word": False, "sentence": sentences.record(held), "say": sentences.short_record(held, False, False)}
    best = {"kind": "record", "names": [PRESS], **held, "sentence": sentences.record(held)}
    rest = {"kind": "rest", "seconds": 90, "sentence": sentences.rest(90)}
    start = {"kind": "rest", "seconds": 90, "sentence": sentences.timer(90)}
    sure = {"kind": "confirm", "names": [PRESS], "set": {"exercise": "barbell curl", **one(50, 8), "load_basis": "total"}}
    sure["sentence"] = sentences.confirm(sure["set"])
    back = {"kind": "set", "names": [PRESS], "must_name": False, "set": {"exercise": PRESS, **one(60, 10)}}
    back["sentence"] = sentences.read_back(back["set"], False)
    named = {**back, "must_name": True, "sentence": sentences.read_back(back["set"], True)}
    return [(back, True, back["sentence"]), (named, True, named["sentence"]), (back, False, "Sixteen pounds per hand, ten reps."), (back, False, "Sixty pounds per hand, twelve reps."),
            (back, False, "Saved. Sixty pounds per hand, ten reps."), (named, False, "Bench press, sixty pounds per hand, ten reps."), (named, False, back["sentence"]),
            (last, True, last["sentence"]),
            (last, True, "Last time, you did two sets of incline dumbbell press at sixty pounds, one for eight reps and one for seven."),
            (last, True, "Last time, you lifted sixty pounds for two sets: one for eight reps, and one for seven reps."),
            (last, True, "You did sixty pounds for eight and seven reps last time."),
            (last, False, "Last time, you did two sets of incline dumbbell press at sixty five pounds, one for eight reps and one for seven."),
            (last, False, "Last time, you did two sets at sixty pounds, one for seven reps and one for eight."),
            (last, False, "Last time, you did sixty kilograms for eight and seven reps."),
            (last, False, "Last time, you did sixty pounds for eight reps."),
            (last, False, "Today, you did sixty pounds for eight and seven reps."),
            (last, False, "Last time, you did sixty pounds for eight and seven reps, a new record!"),
            (brief, True, brief["say"]), (brief, True, "Sixty pounds per hand. Eight and seven reps."),
            (brief, False, "Sixty pounds. Eight and seven reps."), (brief, False, "Fifty pounds per hand. Eight and seven reps."),
            (brief, False, "Sixty pounds per hand. Seven and eight reps."), (brief, False, "Sixty pounds in total. Eight and seven reps."),
            (top, True, top["say"]), (top, True, "Seventy pounds per hand for five reps."), (top, False, "Seventeen pounds per hand, five reps."),
            (top, False, "Seventy pounds per hand, nine reps."), (none, True, "Nothing recorded for deadlift."), (none, False, "Nothing recorded for incline press."),
            (none, True, none["sentence"]), (none, True, "I don't have any record of you doing deadlifts."),
            (none, False, "Last time, you did two hundred pounds for five reps on deadlift."),
            (best, True, best["sentence"]), (best, True, "Your record on incline dumbbell press is seventy pounds for five reps."),
            (best, False, "Your record on incline dumbbell press is seventy five pounds for five reps."),
            (best, False, "Yes, seventy pounds for five reps is a new record."),
            (sure, True, sure["sentence"]), (sure, True, "Was it fifty pounds, eight reps?"), (sure, False, "Was it fifteen pounds, eight reps?"),
            (sure, False, "It was fifty pounds, eight reps."), (start, True, "Ninety second rest timer, starting now."), (start, False, "Nineteen second rest timer, starting now."),
            (rest, True, rest["sentence"]), (rest, True, "You have ninety seconds left."), (rest, False, "You have nineteen seconds left.")]


def main(items=None):
    os.environ["HF_HUB_OFFLINE"] = "1"
    items, wrong, refused, times = items or cases(), 0, 0, []
    with tempfile.TemporaryDirectory() as temp:
        folder = pathlib.Path(temp)
        jobs = [{"path": str(folder / f"{i}.wav"), "text": text} for i, (_, _, text) in enumerate(items)]
        (folder / "jobs.json").write_text(json.dumps(jobs), "utf-8")
        subprocess.run(["powershell", "-NoProfile", "-Command", SPEAK], check=True, env={**os.environ, "YWC_JOBS": str(folder / "jobs.json")})
        listen = LocalRecognizer(ROOT / "data" / "asr")
        for job, (fact, supported, text) in zip(jobs, items):
            with wave.open(job["path"]) as sound:
                pcm = sound.readframes(sound.getnframes())
            started = time.monotonic()
            heard = listen(pcm, rate=16000)
            accepted, reason = verify.check(heard, [fact])
            times.append((time.monotonic() - started) * 1000)
            wrong += accepted and not supported
            refused += supported and not accepted
            mark = "ok  " if accepted == supported else "MISS"
            print(f"{mark} {'accepted' if accepted else 'refused '} said {text!r}" + ("" if accepted == supported else f"\n       heard {heard!r} ({reason})"))
    good = sum(supported for _, supported, _ in items)
    print(f"\nwrong answers accepted: {wrong} of {len(items) - good}\nright answers refused: {refused} of {good}")
    print(f"recognizing and checking: n={len(times)} median={statistics.median(times):.0f} ms max={max(times):.0f} ms")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
