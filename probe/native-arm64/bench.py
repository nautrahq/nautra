#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Times the same work on the processor itself and under each translator given:
# the median of 5 runs in ms, after one that is thrown away.
#
#   bench.py NAME=COMMAND-PREFIX ...     e.g. dynamorio="/opt/dr/bin64/drrun --"
import shlex, shutil, statistics, subprocess, sys, time

python = shutil.which("python3")
works = [
    ("python3 -c pass", [python, "-c", "pass"]),
    ("JSON round trips", [python, "-c", "import json\nd={'a':list(range(100)),'b':{'c':'x'*50}}\nfor _ in range(20000): d=json.loads(json.dumps(d))\nprint(len(d['a']))"]),
    ("a loop of 1,000,000", [python, "-c", "s=0\nfor i in range(1000000): s+=i\nprint(s)"]),
    ("calls, 300,000 of a Python function", [python, "-c", "def f(a, b):\n    return a + b\ns = 0\nfor i in range(300000): s = f(s, i)\nprint(s)"]),
    ("SHA-256 of 64 MB", [shutil.which("sha256sum"), "/tmp/zeros"]),
]
with open("/tmp/zeros", "wb") as f:
    f.write(bytes(67108864))
ways = [("the processor", [])] + [(a.split("=", 1)[0], shlex.split(a.split("=", 1)[1])) for a in sys.argv[1:]]
table = {}
for name, cmd in works:
    expected = None
    for way, prefix in ways:
        took = []
        note = ""
        for i in range(6):
            began = time.time()
            try:
                out = subprocess.run(prefix + cmd, capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired:
                note = "took over 600 s"
                break
            ms = (time.time() - began) * 1000
            if out.returncode != 0:
                note = f"exit {out.returncode}: {out.stderr.strip()[-200:]}"
                break
            if expected is None:
                expected = out.stdout
            if out.stdout != expected:
                note = f"answered {out.stdout.strip()[:60]!r}, not {expected.strip()[:60]!r}"
                break
            if i:
                took.append(ms)
        table[(name, way)] = (statistics.median(took) if took and not note else None, note)
        print(f"{name:<38} {way:<14} " + (f"{statistics.median(took):9.0f} ms" if took and not note else note), flush=True)
print()
print("| Work | " + " | ".join(w for w, _ in ways) + " |")
print("| --- |" + " --- |" * len(ways))
for name, _ in works:
    base = table[(name, "the processor")][0]
    cells = []
    for way, _ in ways:
        ms, note = table[(name, way)]
        cells.append("failed" if ms is None else f"{ms:.0f}" + ("" if way == "the processor" or not base else f" ({ms / base:.2f} times)"))
    print(f"| {name} | " + " | ".join(cells) + " |")
