#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# The same work in python:3.13-alpine four ways on one machine: on the processor itself and
# under run (both in the image's files as a root), under nautra, and under go-linux with its
# JIT. Median of 5 runs in ms after one thrown away (two for nautra, whose first run translates).
#
#   sudo allbench.py ROOT NAUTRA GLBENCH
import os, statistics, subprocess, sys, time

root, nautra, glbench = sys.argv[1:4]
py = "/usr/local/bin/python3"
works = [
    ("echo x", ["/bin/busybox", "echo", "x"], ["echo", "x"]),
    ("python3 -c pass", [py, "-c", "pass"], None),
    ("JSON round trips", [py, "-c", "import json\nd={'a':list(range(100)),'b':{'c':'x'*50}}\nfor _ in range(20000): d=json.loads(json.dumps(d))\nprint(len(d['a']))"], None),
    ("a loop of 1,000,000", [py, "-c", "s=0\nfor i in range(1000000): s+=i\nprint(s)"], None),
    ("calls, 300,000", [py, "-c", "def f(a, b):\n    return a + b\ns = 0\nfor i in range(300000): s = f(s, i)\nprint(s)"], None),
    ("SHA-256 of 64 MB", [py, "-c", "import _sha2\nprint(_sha2.sha256(bytes(67108864)).hexdigest())"], None),
]
image = "mirror.gcr.io/library/python:3.13-alpine"
home = "/tmp/nautra-home-bench"
ways = {
    "the processor": lambda cmd, plain: ["chroot", root] + cmd,
    "run": lambda cmd, plain: ["chroot", root, "/nrun"] + cmd,
    "nautra main": lambda cmd, plain: [nautra, "run", "--linux", image] + (plain or ["python3"] + cmd[1:]),
}
table = {}
for name, cmd, plain in works:
    expected = None
    for way, make in ways.items():
        took, note = [], ""
        skip = 2 if way == "nautra main" else 1
        for i in range(5 + skip):
            began = time.time()
            out = subprocess.run(make(cmd, plain), capture_output=True, text=True, timeout=900, env=dict(os.environ, NAUTRA_HOME=home), stdin=subprocess.DEVNULL)
            ms = (time.time() - began) * 1000
            if out.returncode != 0:
                note = f"exit {out.returncode}: {out.stderr.strip()[-200:]}"
                break
            if expected is None:
                expected = out.stdout
            if out.stdout != expected:
                note = f"answered {out.stdout.strip()[:50]!r}, not {expected.strip()[:50]!r}"
                break
            if i >= skip:
                took.append(ms)
        table[(name, way)] = (statistics.median(took) if took and not note else None, note)
        print(f"{name:<22} {way:<14} " + (f"{statistics.median(took):9.1f} ms" if took and not note else note), flush=True)
# go-linux times itself: from linux.New to the result, its image pulled once before.
gl = subprocess.run([glbench], capture_output=True, text=True, env=dict(os.environ, JIT="1", HOME=os.environ.get("HOME", "/root")), timeout=3600)
for line in gl.stdout.splitlines():
    for name, _, _ in works:
        if line.startswith(name):
            table[(name, "go-linux JIT")] = (float(line[len(name):].split()[0]), "")
print(gl.stdout, gl.stderr[-600:], flush=True)
cols = list(ways) + ["go-linux JIT"]
print("| Work | " + " | ".join(cols) + " |")
print("| --- |" + " --- |" * len(cols))
for name, _, _ in works:
    cells = []
    for way in cols:
        ms, note = table.get((name, way), (None, "none"))
        cells.append("failed" if ms is None else f"{ms:.1f}")
    print(f"| {name} | " + " | ".join(cells) + " |")
