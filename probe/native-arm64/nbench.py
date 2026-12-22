#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# The work of allbench.py under nautra's Linux kernel two ways: translated to WebAssembly,
# and with NAUTRA_KERNEL_NATIVE=1 on the processor itself. Median of 5 runs in ms after
# two thrown away.
#
#   nbench.py NAUTRA
import os, statistics, subprocess, sys, time

nautra = sys.argv[1]
image = "mirror.gcr.io/library/python:3.13-alpine"
works = [
    ("echo x", ["echo", "x"]),
    ("python3 -c pass", ["python3", "-c", "pass"]),
    ("JSON round trips", ["python3", "-c", "import json\nd={'a':list(range(100)),'b':{'c':'x'*50}}\nfor _ in range(20000): d=json.loads(json.dumps(d))\nprint(len(d['a']))"]),
    ("a loop of 1,000,000", ["python3", "-c", "s=0\nfor i in range(1000000): s+=i\nprint(s)"]),
    ("calls, 300,000", ["python3", "-c", "def f(a, b):\n    return a + b\ns = 0\nfor i in range(300000): s = f(s, i)\nprint(s)"]),
    ("SHA-256 of 64 MB", ["python3", "-c", "import _sha2\nprint(_sha2.sha256(bytes(67108864)).hexdigest())"]),
]
ways = {"to WebAssembly": {}, "on the processor": {"NAUTRA_KERNEL_NATIVE": "1"}}
print("| Work | " + " | ".join(ways) + " |")
print("| --- |" + " --- |" * len(ways), flush=True)
for name, cmd in works:
    cells, answers = [], set()
    for way, more in ways.items():
        took, note = [], ""
        for i in range(7):
            began = time.time()
            out = subprocess.run([nautra, "run", "--linux", image] + cmd, capture_output=True, text=True, timeout=900, env=dict(os.environ, **more), stdin=subprocess.DEVNULL)
            ms = (time.time() - began) * 1000
            if out.returncode != 0:
                note = f"exit {out.returncode}: {out.stderr.strip()[-160:]}"
                break
            answers.add(out.stdout)
            if i >= 2:
                took.append(ms)
        cells.append(note or f"{statistics.median(took):.1f}")
    print(f"| {name} | " + " | ".join(cells) + " |" + ("" if len(answers) == 1 else " the answers differ"), flush=True)
