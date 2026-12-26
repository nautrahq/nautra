#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""gVisor's system call tests, on nautra's kernel.

    python3 scripts/gvisor.py target/nautra TESTS      TESTS is what scripts/build-gvisor.sh made

kernel/check/gvisor.txt has a line for each program, with how many of its cases
are to pass, and below it those that do not: after "~ " one that does not pass on
Linux in a container either, after "- " one that does, and why it does not here.
This fails when a case that is not named there does not pass, when fewer pass
than the line says (a case may also find that it does not apply), and names the
ones marked "- " that pass.

    --only TEXT      the programs whose name this pattern finds
    --part K/N       the K-th of N parts of them
    --on docker      the same on Linux
    --record FILE    what each case came to, as JSON"""
import argparse, atexit, concurrent.futures, fnmatch, json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time

here = pathlib.Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nautra")
parser.add_argument("tests")
parser.add_argument("--only", default="")
parser.add_argument("--part", default="1/1")
parser.add_argument("--on", choices=["nautra", "docker"], default="nautra")
parser.add_argument("--jobs", type=int, default=os.cpu_count())
parser.add_argument("--limit", type=int, default=120, help="seconds without a case beginning or ending")
parser.add_argument("--record", default="")
args = parser.parse_args()

image = "mirror.gcr.io/library/debian:trixie-slim"
nautra, tests = pathlib.Path(args.nautra).resolve(), pathlib.Path(args.tests).resolve()
home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {**os.environ, "NAUTRA_HOME": home}


def listed():
    """By program: how many cases are to pass, and the patterns of those that do not, by their mark."""
    programs, now = {}, None
    for line in (here / "kernel/check/gvisor.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith(("~ ", "- ")):
            now[line[0]].append(line.split()[1])
        else:
            name, count = line.split()
            now = programs[name] = {"passes": int(count), "~": [], "-": []}
    return programs


programs = listed()
part, parts = map(int, args.part.split("/"))
wanted = [name for name in programs if re.search(args.only, name)][part - 1::parts]


def excused(name, case, marks="~-"):
    return any(fnmatch.fnmatchcase(case, pattern) for mark in marks for pattern in programs[name][mark])


def once(name, cases):
    """What one run says, and whether it was stopped for saying nothing more."""
    box = f"gvisor-{os.getpid()}-{name}-{time.monotonic_ns()}"
    start = ["docker", "run", "--rm", "--init", "--platform", "linux/arm64", "--name", box] if args.on == "docker" else [str(nautra), "run", "--linux", "-q", "-m", "2g"]
    # Docker's containers may open as many files as they like; the same here.
    script = f'ulimit -n 1048576; cd /tmp && /tests/bin/{name} --gtest_color=no --gtest_filter="$0" 2>&1; echo; echo ended $?'
    with tempfile.TemporaryFile() as out:
        going = subprocess.Popen([*start, "-v", f"{tests}:/tests:ro", "-e", "TEST_TMPDIR=/tmp", image, "sh", "-c", script, cases], env=env,
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        size, since, late = 0, time.monotonic(), False
        while going.poll() is None and not late:
            time.sleep(0.1)
            now = os.fstat(out.fileno()).st_size
            if now != size:
                size, since = now, time.monotonic()
            late = time.monotonic() - since > args.limit
        if late:
            if args.on == "docker":
                subprocess.run(["docker", "kill", box], capture_output=True)
            os.killpg(going.pid, signal.SIGKILL)
            going.wait()
        out.seek(0)
        return out.read().decode(errors="replace")


def judged(name):
    """What each case of a program came to. One that hangs or takes the program with
    it is lost, and the rest runs without it. What should have passed is tried once
    more alone: some measure time or wait for what an earlier one used up."""
    got, said = {}, {}

    def run(cases):
        text = once(name, cases)
        for how, case in re.findall(r"^\[\s*(OK|FAILED|SKIPPED)\s*\] (\S+?)(?:,|\s\(|$)", text, re.M):
            got.setdefault(case, how)
        begun = re.findall(r"^\[ RUN      \] (\S+)", text, re.M)
        lost = [case for case in begun if case not in got]
        for case in lost:
            got[case] = "LOST"
        for case in begun:
            if got[case] in ("FAILED", "LOST"):
                words = text.split(f"[ RUN      ] {case}\n", 1)[-1].split("[ RUN ", 1)[0].split("[  FAILED  ]", 1)[0].strip()
                said[case] = " | ".join(words.splitlines())[:300]
        return lost

    if not (tests / "bin" / name).exists():
        return name, got, {"": "it was not built"}
    lost = run("*")
    while lost:
        lost = run("*-" + ":".join(got))
    for case in [case for case, how in got.items() if how in ("FAILED", "LOST") and not excused(name, case)]:
        first = got.pop(case)
        run(case)
        got.setdefault(case, first)
    return name, got, said


if args.on == "nautra":
    subprocess.run([str(nautra), "run", "--linux", "-q", image, "true"], env=env, check=True)
wrong, won, record, passed = 0, [], {}, 0
with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
    for name, got, said in pool.map(judged, wanted):
        record[name] = got
        good = sum(how == "OK" for how in got.values())
        passed += good
        for case, how in got.items():
            if how in ("FAILED", "LOST") and not excused(name, case):
                wrong += 1
                print(f"{how} {name} {case}: {said.get(case, '')}", flush=True)
        won += [f"{name} {case}" for case, how in got.items() if how == "OK" and excused(name, case, "-")]
        if good < programs[name]["passes"]:
            wrong += 1
            print(f"{name}: {good} cases passed, and {programs[name]['passes']} are to {said.get('', '')}", flush=True)
if args.record:
    pathlib.Path(args.record).write_text(json.dumps(record, indent=1))
if won:
    print("pass now, and may lose their mark in kernel/check/gvisor.txt:", *won, sep="\n  ")
print(f"{passed} cases of {len(wanted)} programs passed; {sum(programs[name]['passes'] for name in wanted)} are to")
sys.exit(1 if wrong else 0)
