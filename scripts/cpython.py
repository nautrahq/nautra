#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CPython's own tests, on nautra's kernel.

    python3 scripts/cpython.py target/nautra WHERE      WHERE keeps the source it fetches

kernel/check/cpython.txt names the files of tests that run on arm64 Linux in the
published image of the same Python, some 43,000 cases. This fails when one of them
fails here, but for the cases named there after "- ", and names those of them
that pass.

    --only TEXT      the files whose name this pattern finds
    --part 1/2       the first of two parts, to share the work
    --on docker      the same on Linux
    --record FILE    what each said, as JSON"""
import argparse, atexit, collections, concurrent.futures, hashlib, json, os, pathlib, re, shutil, signal, subprocess, sys, tarfile, tempfile, time, urllib.request
import xml.etree.ElementTree as tree

here = pathlib.Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nautra")
parser.add_argument("where")
parser.add_argument("--only", default="")
parser.add_argument("--part", default="1/1")
parser.add_argument("--on", choices=["nautra", "docker"], default="nautra")
parser.add_argument("--jobs", type=int, default=os.cpu_count())
parser.add_argument("--limit", type=int, default=1500, help="seconds for one file")
parser.add_argument("--record", default="")
args = parser.parse_args()

version = "3.13.18"
source = f"https://www.python.org/ftp/python/{version}/Python-{version}.tgz"
source_sha256 = "99dbc847fb6a3fb26358370fb4c591215864116ebb584f2b89ab0b74c51dfa2a"
image = "mirror.gcr.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f"

where = pathlib.Path(args.where).resolve()
tests = where / f"Python-{version}/Lib/test"
if not tests.is_dir():
    where.mkdir(parents=True, exist_ok=True)
    packed = where / "python.tgz"
    with urllib.request.urlopen(source, timeout=120) as reply:
        packed.write_bytes(reply.read())
    if hashlib.sha256(packed.read_bytes()).hexdigest() != source_sha256:
        sys.exit(f"{source} is not what it was")
    with tarfile.open(packed) as all_of_it:
        all_of_it.extractall(where, [one for one in all_of_it if one.name.startswith(f"Python-{version}/Lib/test/")], filter="data")
    packed.unlink()

home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {**os.environ, "NAUTRA_HOME": home}

lines = [line for line in (here / "kernel/check/cpython.txt").read_text().splitlines() if line and not line.startswith("#")]
marked = {line[2:].split()[0] for line in lines if line.startswith("- ")}
part, parts = map(int, args.part.split("/"))
names = [name for name in lines if not name.startswith("- ")][part - 1 :: parts]
wanted = [name for name in names if re.search(args.only, name)]


def ran(name):
    box = f"cpython-{os.getpid()}-{name}"
    start = ["docker", "run", "--rm", "--platform", "linux/arm64", "--name", box] if args.on == "docker" else [str(pathlib.Path(args.nautra).resolve()), "run", "--linux", "-q", "-i", "-m", "2g"]
    run = f"cd /tmp && python3 -m test --junit-xml /tmp/said.xml -W --timeout {args.limit - 60} {name} 2>&1 | tail -c 12000; echo; echo =====; cat /tmp/said.xml"
    begun = time.monotonic()
    going = subprocess.Popen([*start, "-v", f"{tests}:/usr/local/lib/python3.13/test:ro", image, "sh", "-c", run], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = going.communicate(timeout=args.limit)[0]
    except subprocess.TimeoutExpired:
        if args.on == "docker":
            subprocess.run(["docker", "kill", box], capture_output=True)
        os.killpg(going.pid, signal.SIGKILL)
        out = going.communicate()[0]
    said, _, report = out.decode(errors="replace").rpartition("\n=====\n")
    cases = {}
    try:
        for case in tree.fromstring(report[report.index("<") :]).iter("testcase"):
            cases[case.get("name")] = "skipped" if case.find("skipped") is not None else "failed" if case.find("failure") is not None or case.find("error") is not None else "passed"
    except (ValueError, tree.ParseError):
        said = said or out.decode(errors="replace")
    return {"cases": cases, "seconds": round(time.monotonic() - begun, 1), "out": said[-6000:]}


def lost_in(said):
    return [case for case, how in said["cases"].items() if how == "failed" and case not in marked]


def judged(name):
    first = ran(name)
    # Some of the tests measure time, and this machine runs several at once.
    said = first if first["cases"] and not lost_in(first) else ran(name)
    print(f"{'ok  ' if said['cases'] and not lost_in(said) else 'FAIL'} {name}  ({said['seconds']:.0f}s)", flush=True)
    return name, said


# Installing CPython compiles its tests too. Without that, each process a test
# starts would compile the modules it imports again.
# (The image has its library uncompiled too: Python writes that down in the box.)
compiled = tests / "__pycache__/_test_multiprocessing.cpython-313.pyc"
if not compiled.is_file():
    start = ["docker", "run", "--rm", "--platform", "linux/arm64"] if args.on == "docker" else [args.nautra, "run", "--linux", "-q", "-m", "2g"]
    inside = "/usr/local/lib/python3.13/test"
    subprocess.run([*start, "-v", f"{tests}:{inside}", image, "python3", "-m", "compileall", "-q", "-x", "bad_coding|badsyntax", inside], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    if not compiled.is_file():
        sys.exit("the tests did not compile")
elif args.on == "nautra":
    subprocess.run([args.nautra, "run", "--linux", "-q", image, "python3", "-c", "pass"], env=env, check=True)
with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
    got = dict(pool.map(judged, wanted))
if args.record:
    pathlib.Path(args.record).write_text(json.dumps(got, indent=1))
lost = 0
for name, said in got.items():
    if not said["cases"] or lost_in(said):
        lost += 1
        print(f"\nFAIL {name}: {' '.join(lost_in(said)) or 'it gave no answer'}\n{said['out'][-3000:]}")
won = sorted(marked & {case for said in got.values() for case, how in said["cases"].items() if how == "passed"})
if won:
    print(f"pass now, and may lose their mark in kernel/check/cpython.txt: {' '.join(won)}")
print(f"{len(got)} files, {dict(collections.Counter(how for said in got.values() for how in said['cases'].values()))}")
sys.exit(1 if lost else 0)
