#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The tests of Go's standard library, on nautra's kernel.

    python3 scripts/gotests.py target/nautra WHERE      WHERE keeps the tests once built

Docker builds them, in the published image of Go. kernel/check/gotests.txt
names the packages, some 60,000 cases that pass on arm64 Linux. This fails when
one of them fails here, or a package does not come to its end, but for the cases
named there after "- ", and names those of them that pass. A test named after
"! " is not run. "in 6" after a name runs its tests as six packages would be,
each a sixth of them.

    --only TEXT      the packages whose name this pattern finds
    --part 1/2       the first of two parts, to share the work
    --on docker      the same on Linux
    --record FILE    what each said, as JSON"""
import argparse, atexit, collections, concurrent.futures, json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time

here = pathlib.Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nautra")
parser.add_argument("where")
parser.add_argument("--only", default="")
parser.add_argument("--part", default="1/1")
parser.add_argument("--on", choices=["nautra", "docker"], default="nautra")
parser.add_argument("--jobs", type=int, default=os.cpu_count())
parser.add_argument("--limit", type=int, default=2400, help="seconds for one package")
parser.add_argument("--record", default="")
args = parser.parse_args()

image = "mirror.gcr.io/library/golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59"
where = pathlib.Path(args.where).resolve()
lines = [line for line in (here / "kernel/check/gotests.txt").read_text().splitlines() if line and not line.startswith("#")]
marked = {tuple(line[2:].split()[:2]) for line in lines if line.startswith("- ")}
left_out = [tuple(line[2:].split()[:2]) for line in lines if line.startswith("! ")]
# Each as its name, or as one of its shares: "runtime 2/6".
listed = []
for line in lines:
    if not line.startswith(("- ", "! ")):
        name, _, shares = line.partition(" in ")
        listed += [f"{name} {k + 1}/{shares}" for k in range(int(shares))] if shares else [name]
part, parts = map(int, args.part.split("/"))
wanted = [name for name in listed[part - 1 :: parts] if re.search(args.only, name)]


def kept(name):
    name = name.split()[0]
    return where / name.replace("/", "_")


missing = [name for name in wanted if not (kept(name) / "t").is_file()]
if missing:
    where.mkdir(parents=True, exist_ok=True)
    build = 'cd /usr/local/go/src && xargs -P "$(nproc)" -I{} sh -c \'go test -c -vet=off -ldflags="-s -w" -o /out/$(echo {} | tr / _)/t {}\''
    subprocess.run(["docker", "run", "--rm", "-i", "--platform", "linux/arm64", "-e", "CGO_ENABLED=0", "-v", f"{where}:/out", image, "sh", "-c", build], input="\n".join(sorted({name.split()[0] for name in missing})), text=True, check=True)

home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {**os.environ, "NAUTRA_HOME": home}


def ran(name):
    box = f"gotests-{os.getpid()}-{re.sub('[/ ]', '_', name)}"
    package, _, share = name.partition(" ")
    only = ""
    if share:
        k, n = share.split("/")
        only = f"""-test.run "^($(/t/t -test.list . | grep -E '^(Test|Example|Fuzz)' | awk 'NR % {n} == {int(k) - 1}' | paste -sd '|' -))\\$" """
    skipped = "|".join(case for of, case in left_out if of == package)
    if skipped:
        only += f"-test.skip '^({skipped})$' "
    start = ["docker", "run", "--rm", "--platform", "linux/arm64", "--name", box] if args.on == "docker" else [str(pathlib.Path(args.nautra).resolve()), "run", "--linux", "-q", "-i", "-m", "2g"]
    run = f"cd /usr/local/go/src/{package} && /t/t {only}-test.short -test.v -test.timeout {args.limit - 60}s 2>&1; echo; echo ended $?"
    begun = time.monotonic()
    going = subprocess.Popen([*start, "-v", f"{kept(name)}:/t:ro", image, "sh", "-c", run], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = going.communicate(timeout=args.limit)[0]
    except subprocess.TimeoutExpired:
        if args.on == "docker":
            subprocess.run(["docker", "kill", box], capture_output=True)
        os.killpg(going.pid, signal.SIGKILL)
        out = going.communicate()[0]
    text = out.decode(errors="replace")
    cases = {case: how for how, case in re.findall(r"^\s*--- (PASS|FAIL|SKIP): (\S+)", text, re.M)}
    # A test that ends the process early leaves neither word on a line of its own.
    whole = re.search(r"^(PASS|FAIL)$", text, re.M) is not None and re.search(r"^ended [01]$", text, re.M) is not None
    said = [line for line in text.splitlines() if not re.match(r"\s*(=== |--- (PASS|SKIP))", line)]
    begun_tests = re.findall(r"^=== RUN\s+(\S+)", text, re.M)
    return {"cases": cases, "whole": whole, "begun": begun_tests, "seconds": round(time.monotonic() - begun, 1), "out": "\n".join(said)[-8000:]}


def lost_in(name, said):
    # A test fails with any part of it: the parts are what is told and marked.
    failed = {case for case, how in said["cases"].items() if how == "FAIL"}
    ends = {case for case in failed if not any(other.startswith(case + "/") for other in failed)}
    return sorted(case for case in ends if (name.split()[0], case) not in marked)


def good(name, said):
    return said["whole"] and bool(said["cases"]) and not lost_in(name, said)


def judged(name):
    first = ran(name)
    # Some of the tests measure time, and this machine runs several at once.
    # What the first run said is told now: a second that hangs as well can
    # outlast the job, and then nothing after this is printed.
    if good(name, first):
        said = first
    else:
        begun = first["begun"][-1] if first["begun"] else "nothing"
        print(f"again {name}  ({first['seconds']:.0f}s): {' '.join(lost_in(name, first)) or 'it did not come to its end'}; the last test begun was {begun}\n{first['out'][-1500:]}", flush=True)
        said = ran(name)
    print(f"{'ok  ' if good(name, said) else 'FAIL'} {name}  ({said['seconds']:.0f}s)", flush=True)
    return name, said


if args.on == "nautra":
    subprocess.run([args.nautra, "run", "--linux", "-q", image, "go", "version"], env=env, check=True)
with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
    got = dict(pool.map(judged, wanted))
if args.record:
    pathlib.Path(args.record).write_text(json.dumps(got, indent=1))
lost = [name for name, said in got.items() if not good(name, said)]
for name in lost:
    print(f"\nFAIL {name}: {' '.join(lost_in(name, got[name])) or 'it did not come to its end'}\n{got[name]['out'][-3000:]}")
passed = {(name.split()[0], case) for name, said in got.items() for case, how in said["cases"].items() if how == "PASS"}
won = sorted(" ".join(one) for one in marked & passed)
if won:
    print(f"pass now, and may lose their mark in kernel/check/gotests.txt: {', '.join(won)}")
print(f"{len(got)} packages, {dict(collections.Counter(how for said in got.values() for how in said['cases'].values()))}")
sys.exit(1 if lost else 0)
