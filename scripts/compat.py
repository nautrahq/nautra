#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import argparse, atexit, json, os, pathlib, shutil, subprocess, sys, tempfile, time

common = [
    ["sh", "-c", "head -2 /etc/os-release"],
    ["ls", "/"],
    ["sh", "-c", "echo $((6 * 7)) $HOME $PATH"],
    ["id"],
    ["uname", "-sm"],
    ["sh", "-c", "mkdir -p /tmp/a/b && echo x > /tmp/a/b/f && cat /tmp/a/b/f && ls -R /tmp/a"],
    ["sh", "-c", "seq 1 5 | sort -r | tr '\\n' ' '"],
]

images = {
    "mirror.gcr.io/library/alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f": [],
    "mirror.gcr.io/library/busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec": [["busybox", "--help"]],
    "mirror.gcr.io/library/python:3.13-alpine@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d": [["python3", "-c", "import json, sys; print(json.dumps({'v': sys.version_info[:2]}))"]],
    "mirror.gcr.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7": [["python3", "-c", "import sqlite3; print(sqlite3.sqlite_version)"]],
    "mirror.gcr.io/library/debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e": [["sh", "-c", "dpkg -l | wc -l"], ["apt-get", "--version"]],
    "mirror.gcr.io/library/ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391": [["sh", "-c", "dpkg -l | wc -l"], ["bash", "-c", "for i in 1 2 3; do echo $i; done"]],
    "mirror.gcr.io/library/node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498": [["node", "-e", "console.log([1, 2, 3].map((x) => x * 2).join(','))"]],
    "mirror.gcr.io/library/node:22-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070": [["node", "-e", "console.log(require('os').platform())"]],
    "mirror.gcr.io/library/redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe": [["redis-server", "--version"]],
    "mirror.gcr.io/library/ruby:3.3-alpine@sha256:0de7723f84a4dbb502c197e3aa48da12f26b5e292e1fe39be84f83d37c9506d8": [["ruby", "-e", "puts [1, 2, 3].sum"]],
    "mirror.gcr.io/library/caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0": [["caddy", "version"], ["caddy", "fmt", "/etc/caddy/Caddyfile"]],
    "mirror.gcr.io/library/golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59": [["go", "version"], ["go", "env", "GOOS", "GOARCH"]],
}

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("--floor", default="")
parser.add_argument("--only", default="")
parser.add_argument("--record", default="")
parser.add_argument("--expected", default=str(pathlib.Path(__file__).resolve().parent.parent / "kernel/check/compat-expected.json"))
args = parser.parse_args()
nautra = pathlib.Path(args.nautra).resolve()
home = pathlib.Path(os.environ.get("COMPAT_HOME") or tempfile.mkdtemp())
if not os.environ.get("COMPAT_HOME"):
    atexit.register(shutil.rmtree, home, ignore_errors=True)
base = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": str(home)}
for name in ["NAUTRA_KERNEL_WASM"]:
    if os.environ.get(name):
        base[name] = os.environ[name]


def run(image, command):
    try:
        done = subprocess.run([str(nautra), "run", "--linux", "-q", image, *command], env=base, capture_output=True, text=True, timeout=int(os.environ.get("COMPAT_TIMEOUT") or 600))
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timed out"


def on_linux(image, command):
    done = subprocess.run(["docker", "run", "--rm", "--platform", "linux/arm64", image, *command], capture_output=True, text=True)
    return [done.returncode, done.stdout]


if args.record:
    taken = {image: {json.dumps(command): on_linux(image, command) for command in common + own} for image, own in images.items()}
    pathlib.Path(args.record).write_text(json.dumps(taken, indent=1, sort_keys=True) + "\n")
    kept = json.loads(pathlib.Path(args.expected).read_text())
    wrong = [(image, command, kept.get(image, {}).get(command), said) for image, all_said in taken.items() for command, said in all_said.items() if kept.get(image, {}).get(command) != said]
    for image, command, had, said in wrong:
        print(f"{image.split('/')[-1][:30]} {command}\n   recorded: {had}\n   Linux:    {said}")
    sys.exit(f"{len(wrong)} of the recorded answers are not Linux's" if wrong else 0)

answers = json.loads(pathlib.Path(args.expected).read_text())


def reference(image, command):
    kept = answers.get(image, {}).get(json.dumps(command))
    return (kept[0], kept[1], "") if kept else (-2, "", "no answer was recorded")


agree = total = 0
rows = []
for image, own in images.items():
    if args.only and args.only not in image:
        continue
    pulled = run(image, ["true"])
    if pulled[0] != 0 and "not found" in pulled[2] and "true" not in pulled[2]:
        print(f"skip {image}: {pulled[2].strip()[-200:]}", flush=True)
        continue
    here = 0
    cases = common + own
    for command in cases:
        total += 1
        began = time.time()
        expected = reference(image, command)
        middle = time.time()
        got = run(image, command)
        ended = time.time()
        same = expected[:2] == got[:2]
        here += same
        agree += same
        shown = " ".join(command)[:70]
        print(f"{'ok  ' if same else 'DIFF'} {image.split('/')[-1]:24} {shown}  ({middle - began:.1f}s / {ended - middle:.1f}s)", flush=True)
        if not same:
            print(f"      recorded: {expected[0]} {expected[1][-200:]!r}")
            print(f"      nautra:   {got[0]} {got[1][-200:]!r} {got[2][-300:]!r}")
    rows.append((image, here, len(cases)))

print()
for image, here, count in rows:
    print(f"{here:3}/{count:<3} {image}")
print(f"{agree} of {total} agree")
if args.floor:
    floor = int(pathlib.Path(args.floor).read_text().split()[0])
    if agree < floor:
        sys.exit(f"{agree} agree, under the floor of {floor} ({args.floor})")
    if agree > floor:
        print(f"{agree} agree, over the floor of {floor}: raise {args.floor}")
