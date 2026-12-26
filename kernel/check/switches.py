#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import argparse
import hashlib
import os
import shutil
import statistics
import struct
import subprocess
import sys

IMAGE = "mirror.gcr.io/library/alpine:3.22"
PER_TURN = {"steady": {1: 5, 2: 405}, "wide": {1: 6, 2: 405}}

args = argparse.ArgumentParser()
args.add_argument("nautra")
args.add_argument("programs")
args.add_argument("home")
args.add_argument("--runs", type=int, default=10)
args.add_argument("--strict", action="store_true")
args = args.parse_args()
nautra = os.path.realpath(args.nautra)
programs = os.path.realpath(args.programs)
home = os.path.realpath(args.home)


def forget():
    cache = os.path.join(home, "cache", "compiled")
    for name in os.listdir(cache) if os.path.isdir(cache) else []:
        if name.startswith("translated"):
            shutil.rmtree(os.path.join(cache, name))


def run(program, env):
    done = subprocess.run(
        [nautra, "run", "--linux", "-q", "-v", f"{programs}:/t:ro", IMAGE, f"/t/{program}"],
        env={**os.environ, "NAUTRA_HOME": home, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    if done.returncode or len(done.stdout) != 4096:
        sys.exit(f"{program} {env}: exit {done.returncode}, {len(done.stdout)} bytes: {done.stderr.decode()[-500:]}")
    return list(struct.iter_unpack("<qq", done.stdout))


def slices(log, program):
    last, out = {}, []
    for who, count in log:
        if who in last:
            out.append((count - last[who]) * PER_TURN[program][who])
        last[who] = count
    return out


WAYS = [
    ("interpreter", {"NAUTRA_KERNEL_JIT": "off"}, False),
    ("first run", {}, True),
    ("first run, 1 compiler", {"NAUTRA_COMPILE_THREADS": "1"}, True),
    ("later run", {}, False),
]

every = {}
bad = False
for program in ("steady", "wide"):
    run(program, {"NAUTRA_KERNEL_JIT": "off"})
    for name, env, cold in WAYS:
        logs = []
        for k in range(args.runs + (0 if cold or "JIT" in str(env) else 3)):
            if cold:
                forget()
            logs.append(run(program, env))
        logs = logs[-args.runs:]
        every[program, name] = logs
        kinds = {hashlib.sha256(repr(log).encode()).hexdigest() for log in logs}
        firsts = [next((i for i, (a, b) in enumerate(zip(logs[0], log)) if a != b), None) for log in logs[1:]]
        firsts = [f for f in firsts if f is not None]
        against = every[program, "interpreter"][0]
        apart = [next((i for i, (a, b) in enumerate(zip(against, log)) if a != b), None) for log in logs]
        off = [s - 200000 for log in logs for s in slices(log, program)]
        last = [log[-1][1] for log in logs]
        print(f"{program:7}{name:23} distinct {len(kinds):2}/{len(logs)}  first split between runs {min(firsts) if firsts else '-':>3}  "
              f"first split from interpreter {min((a for a in apart if a is not None), default='-'):>3}  "
              f"slice-200000: min {min(off)} median {statistics.median(off):.0f} max {max(off)}  last count {min(last)}..{max(last)}", flush=True)
        bad = bad or len(kinds) > 1 or any(a is not None for a in apart)
sys.exit(1 if bad and args.strict else 0)
