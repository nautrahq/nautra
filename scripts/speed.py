#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Whether a Linux guest is slower than it was, or takes more memory.

The two nautras do the same work in turns on the same machine, and it is the
ratio that counts: a machine of CI is not as fast one day as the next. Of each,
the quickest turn is taken, as whatever else the machine does only adds time.
Of the memory it is the middle one: now and then a turn takes much less.
What looks slower is measured again, with more turns, before it is called so.
kernel/check/speed.txt names what is to be slower, with the reason.

Less than about a tenth of the processor time cannot be told from chance, however
many turns there are: python that makes no system call took from 0.96 to 1.09 times
as long on one x86-64 machine with kernels built of neighbouring commits.

start    a guest that does nothing.
first    python, with none of it translated yet. (The kernel is: a release has it
         compiled in, and what is built here has not.)
compute  python counting, hashing and reading JSON.
calls    system calls that do little.
switch   two processes answering each other through pipes.
threads  two threads handing one another a turn.
spawn    a shell running programs one after another.
files    small files made, listed, read, renamed and removed on a mount.
banks    sqlite committing to a mount.
redis    redis, asked by its own benchmark.
"""
import argparse, atexit, json, os, pathlib, shutil, statistics, subprocess, sys, tempfile, threading, time

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("before", help="the nautra to be compared with")
parser.add_argument("--only", default="")
parser.add_argument("--turns", type=int, default=5)
parser.add_argument("--more", type=int, default=10, help="turns for what looks slower")
parser.add_argument("--cpu", type=float, default=1.15, help="how many times the processor time is too much")
parser.add_argument("--time", type=float, default=1.3, help="the same of the time that passes, which is less steady")
parser.add_argument("--memory", type=float, default=1.15)
parser.add_argument("--report", default="")
args = parser.parse_args()
work = pathlib.Path(tempfile.mkdtemp(prefix="speed-")).resolve()
atexit.register(shutil.rmtree, work, ignore_errors=True)
PYTHON, REDIS = "mirror.gcr.io/library/python:3.13-slim", "mirror.gcr.io/library/redis:7-alpine"

COMPUTE = """
import hashlib, json
n = 0
for i in range(1_500_000): n = (n * 31 + i) & 0xffffffff
h = hashlib.sha256()
for i in range(100): h.update(bytes(range(256)) * 1024)
words = json.dumps([{"n": i, "s": str(i)} for i in range(50_000)])
for i in range(3): got = json.loads(words)
print(n, h.hexdigest()[:8], len(got))
"""
CALLS = """
import os
for i in range(500_000): os.getppid()
print("done")
"""
SWITCH = """
import os
a, b = os.pipe(), os.pipe()
if os.fork() == 0:
    for i in range(80_000): os.write(b[1], os.read(a[0], 1))
    os._exit(0)
for i in range(80_000):
    os.write(a[1], b"x")
    os.read(b[0], 1)
print("done")
"""
THREADS = """
import threading
a, b = threading.Semaphore(0), threading.Semaphore(0)
def other():
    for i in range(30_000): a.acquire(); b.release()
t = threading.Thread(target=other); t.start()
for i in range(30_000): a.release(); b.acquire()
t.join()
print("done")
"""
FILES = """
import os
os.makedirs("/data/d", exist_ok=True); os.chdir("/data/d")
for turn in range(2):
    for i in range(1500):
        with open(f"f{i}", "wb") as f: f.write(b"x" * 3000)
    assert len(os.listdir(".")) == 1500
    for i in range(1500):
        with open(f"f{i}", "rb") as f: assert len(f.read()) == 3000
        os.rename(f"f{i}", f"g{i}")
    for i in range(1500): os.stat(f"g{i}"); os.unlink(f"g{i}")
print("done")
"""
BANKS = """
import os, sqlite3
if os.path.exists("/data/bank"): os.unlink("/data/bank")
db = sqlite3.connect("/data/bank", isolation_level=None)
db.execute("pragma journal_mode=wal"); db.execute("create table t(a integer primary key, b text)")
for i in range(8000): db.execute("insert into t(b) values(?)", ("x" * 100,))
print(db.execute("select count(*) from t").fetchone()[0])
"""
ASK = "redis-server --save '' --daemonize yes >/dev/null; until redis-cli ping >/dev/null 2>&1; do :; done; redis-benchmark -q -n 20000 -c 20 -t set,get >/dev/null; redis-cli shutdown nosave; echo done"
WORK = {
    "start": (PYTHON, ["true"], ""),
    "first": (PYTHON, ["python3", "-c", "import json; print('done')"], "done"),
    "compute": (PYTHON, ["python3", "-c", COMPUTE], "50000"),
    "calls": (PYTHON, ["python3", "-c", CALLS], "done"),
    "switch": (PYTHON, ["python3", "-c", SWITCH], "done"),
    "threads": (PYTHON, ["python3", "-c", THREADS], "done"),
    "spawn": (PYTHON, ["sh", "-c", "i=0; while [ $i -lt 500 ]; do /bin/true; i=$((i+1)); done; echo done"], "done"),
    "files": (PYTHON, ["python3", "-c", FILES], "done"),
    "banks": (PYTHON, ["python3", "-c", BANKS], "8000"),
    "redis": (REDIS, ["sh", "-c", ASK], "done"),
}
names = args.only.split(",") if args.only else list(WORK)


class Nautra:
    def __init__(self, path, name):
        self.path, self.home, self.data = str(pathlib.Path(path).resolve()), work / name, work / (name + "-data")
        self.data.mkdir()

    def settle(self):
        """What a guest leaves running behind it is not to run beside the next."""
        for _ in range(600):
            said = subprocess.run(["ps", "-axww", "-o", "command"], capture_output=True, text=True).stdout
            if not any(self.path in line and "__bundle" in line for line in said.splitlines()): return
            time.sleep(0.1)

    def turn(self, name):
        image, words, last = WORK[name]
        if name == "first":
            for kept in (self.home / "cache" / "compiled").glob("translated-*"): shutil.rmtree(kept)
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": str(self.home)}
        out = open(work / "said", "w+")
        began = time.monotonic()
        child = subprocess.Popen([self.path, "run", "--linux", "-q", "-v", f"{self.data}:/data", image, *words], env=env, stdout=out, stderr=subprocess.STDOUT)
        late = threading.Timer(300, child.kill)
        late.start()
        _, status, used = os.wait4(child.pid, 0)
        took = time.monotonic() - began
        late.cancel()
        child.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        said = out.read()
        if child.returncode != 0 or not said.strip().endswith(last):
            sys.exit(f"FAIL {name}: {self.path} ended with {child.returncode}: {said[-1500:]}")
        self.settle()
        return {"time": took, "cpu": used.ru_utime + used.ru_stime, "memory": used.ru_maxrss * (1 if sys.platform == "darwin" else 1024) / (1 << 20)}


now, before = Nautra(args.nautra, "now"), Nautra(args.before, "before")
LIMIT = {"time": args.time, "cpu": args.cpu, "memory": args.memory}


allowed = {}
for line in (pathlib.Path(__file__).resolve().parent.parent / "kernel/check/speed.txt").read_text().splitlines():
    if line and not line.startswith("#"):
        name, what, times, why = line.split(None, 3)
        if name not in WORK or what not in LIMIT: sys.exit(f"kernel/check/speed.txt: {line}")
        allowed[name, what] = float(times)


def over(name, ratio):
    return [what for what in LIMIT if ratio[what] > allowed.get((name, what), LIMIT[what])]


def measured(name, turns, had):
    for i in range(turns):
        for which in ((now, before), (before, now))[i % 2]:
            had[which].append(which.turn(name))
    least = {which: {what: (statistics.median if what == "memory" else min)(t[what] for t in had[which]) for what in LIMIT} for which in had}
    return least, {what: least[now][what] / least[before][what] for what in LIMIT}


report, slower = {}, []
print(f"{'':9}{'time s':>16}{'cpu s':>21}{'memory MiB':>21}", flush=True)
for name in names:
    had = {now: [], before: []}
    for which in had:
        for _ in range(1 if name == "first" else 3): which.turn(name)
    least, ratio = measured(name, args.turns, had)
    if over(name, ratio): least, ratio = measured(name, args.more, had)
    much = over(name, ratio)
    print(f"{name:9}" + "  ".join(f"{least[before][w]:6.{d}f}→{least[now][w]:6.{d}f} ×{ratio[w]:.2f}" for w, d in (("time", 2), ("cpu", 2), ("memory", 0))) + ("   FAIL: more " + ", ".join(much) if much else ""), flush=True)
    report[name] = {"ratio": ratio, "now": had[now], "before": had[before]}
    slower += [f"{name} ({', '.join(much)})"] if much else []
if args.report: pathlib.Path(args.report).write_text(json.dumps(report, indent=1))
if slower: sys.exit("slower than before, or larger: " + "; ".join(slower))
print("no slower than before, and no larger")
