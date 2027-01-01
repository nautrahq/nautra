#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Runs each piece of work of rcheck.py on the processor itself (in the image's files,
# with chroot) and under nautra's Linux kernel, and says where what they print, or how
# they end, differs.
#
#   sudo ncheck.py ROOT NAUTRA IMAGE [NAME=VALUE ...]
#   e.g. sudo ncheck.py ~/root-py ~/nat/target/nautra-rel mirror.gcr.io/library/python:3.13-alpine NAUTRA_KERNEL_NATIVE=1
import os, subprocess, sys, time
from rcheck import works

root, nautra, image = sys.argv[1:4]
env = dict(os.environ)
for pair in sys.argv[4:]:
    name, _, value = pair.partition("=")
    env[name] = value
bad = 0
for cmd in works:
    native = subprocess.run(["chroot", root] + cmd, capture_output=True, timeout=300)
    began = time.time()
    try:
        under = subprocess.run([nautra, "run", "--linux", image] + cmd, capture_output=True, timeout=300, env=env)
        got = (under.returncode, under.stdout, under.stderr)
    except subprocess.TimeoutExpired as e:
        got = (-1, e.stdout or b"", (e.stderr or b"") + b" [no end after 300 s]")
    took = time.time() - began
    same = (native.returncode, native.stdout, native.stderr) == got
    label = " ".join(cmd)[:90].replace("\n", "\\n")
    print(("ok   " if same else "DIFF ") + f"{took * 1000:8.0f} ms  " + label, flush=True)
    if not same:
        bad += 1
        print(f"     the processor: exit {native.returncode}, {native.stdout[-200:]!r} {native.stderr[-200:]!r}")
        print(f"     nautra:        exit {got[0]}, {got[1][-200:]!r} {got[2][-300:]!r}")
print(f"{len(works) - bad} of {len(works)} agree")
sys.exit(1 if bad else 0)
