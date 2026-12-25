#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The system call tests of the Linux Test Project, on nautra's kernel.

    python3 scripts/ltp.py target/nautra LTP      LTP is what scripts/build-ltp.sh made

kernel/check/ltp.txt names the tests that pass on arm64 Linux in a container
that Docker gives no more than its usual rights: those are what nautra is held
to. A name after "- " does not pass on nautra yet. This fails when a test
without that mark does not pass, and names the marked ones that do.

    --only TEXT      the tests whose name this pattern finds
    --all            the marked ones too
    --on docker      the same on Linux
    --record FILE    what each said, as JSON"""
import argparse, atexit, collections, concurrent.futures, json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time

here = pathlib.Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nautra")
parser.add_argument("ltp")
parser.add_argument("--only", default="")
parser.add_argument("--all", action="store_true")
parser.add_argument("--on", choices=["nautra", "docker"], default="nautra")
parser.add_argument("--jobs", type=int, default=os.cpu_count())
# Longer than the time LTP itself gives any of them, so that only one that hangs is stopped here.
parser.add_argument("--limit", type=int, default=240, help="seconds for one test")
parser.add_argument("--record", default="")
args = parser.parse_args()

image = "mirror.gcr.io/library/debian:trixie-slim"
nautra, ltp = pathlib.Path(args.nautra).resolve(), pathlib.Path(args.ltp).resolve()
home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {**os.environ, "NAUTRA_HOME": home}
inside = {"LTPROOT": "/opt/ltp", "PATH": "/opt/ltp/testcases/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LD_LIBRARY_PATH": "/opt/ltp/lib", "TMPDIR": "/tmp", "LTP_COLORIZE_OUTPUT": "n"}

lines = [line for line in (here / "kernel/check/ltp.txt").read_text().splitlines() if line and not line.startswith("#")]
marked = {line[2:] for line in lines if line.startswith("- ")}
names = [line.removeprefix("- ") for line in lines]
commands = dict(line.split(None, 1) for line in (ltp / "runtest/syscalls").read_text().splitlines() if len(line.split(None, 1)) == 2 and not line.startswith("#"))
wanted = [name for name in names if re.search(args.only, name) and (args.all or name not in marked)]


def ran(name):
    box = f"ltp-{os.getpid()}-{name}"
    start = ["docker", "run", "--rm", "--platform", "linux/arm64", "--name", box] if args.on == "docker" else [str(nautra), "run", "--linux", "-q", "-i", "-m", "1g"]
    given = [word for key, value in inside.items() for word in ("-e", f"{key}={value}")]
    began = time.monotonic()
    going = subprocess.Popen([*start, *given, "-v", f"{ltp}:/opt/ltp:ro", image, "sh", "-c", f"cd /tmp && {commands[name]}"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, code = going.communicate(timeout=args.limit)[0], going.returncode
    except subprocess.TimeoutExpired:
        if args.on == "docker":
            subprocess.run(["docker", "kill", box], capture_output=True)
        os.killpg(going.pid, signal.SIGKILL)
        out, code = going.communicate()[0], None
    # How a test of LTP ends: 1 a check failed, 2 it could not go on, 4 it warned, 32 it does not apply here.
    result = "timed out" if code is None else {0: "pass", 32: "does not apply"}.get(code) or ("fail" if code & 1 else "broken" if code & 2 else f"exit {code}")
    return {"result": result, "seconds": round(time.monotonic() - began, 1), "out": out.decode(errors="replace")[-6000:]}


def judged(name):
    if name not in commands:
        return name, {"result": "not built", "seconds": 0, "out": ""}
    first = ran(name)
    # Some of the tests measure time, and this machine runs several at once.
    return name, first if first["result"] == "pass" or name in marked else ran(name)


def why(said):
    told = [line for line in said["out"].splitlines() if re.search(r"TFAIL|TBROK|TCONF|segmentation|nautra:", line)]
    return (told or said["out"].strip().splitlines()[-1:] or ["it said nothing"])[0][:200]


if args.on == "nautra":
    subprocess.run([str(nautra), "run", "--linux", "-q", image, "true"], env=env, check=True)
with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
    got = dict(pool.map(judged, wanted))
if args.record:
    pathlib.Path(args.record).write_text(json.dumps(got, indent=1))
lost = [name for name in wanted if got[name]["result"] != "pass" and name not in marked]
won = [name for name in wanted if got[name]["result"] == "pass" and name in marked]
for name in lost:
    print(f"FAIL {name} ({got[name]['result']}): {why(got[name])}")
if won:
    print(f"pass now, and may lose their mark in kernel/check/ltp.txt: {' '.join(won)}")
print(f"{collections.Counter(said['result'] for said in got.values())}; {len(names) - len(marked)} of the {len(names)} that pass on Linux are to pass here")
sys.exit(1 if lost else 0)
