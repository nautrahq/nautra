#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Node's own tests, on nautra's kernel.

    python3 scripts/nodetests.py target/nautra WHERE      WHERE keeps the source it fetches

The tests are those of the source of the same Node as the published image has, in
the directories named in SUITES. kernel/check/nodetests.txt names those that do not
count, after "- ", with the reason: they fail on arm64 Linux in that image too, or
measure how fast the machine is. This fails when any other fails here.

    --only TEXT      the tests whose name this pattern finds
    --part 1/2       the first of two parts, to share the work
    --on docker      the same on Linux
    --record FILE    what each said, as JSON"""
import argparse, atexit, collections, concurrent.futures, hashlib, json, os, pathlib, re, shutil, signal, subprocess, sys, tarfile, tempfile, time, urllib.request

here = pathlib.Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("nautra")
parser.add_argument("where")
parser.add_argument("--only", default="")
parser.add_argument("--part", default="1/1")
parser.add_argument("--on", choices=["nautra", "docker"], default="nautra")
parser.add_argument("--jobs", type=int, default=max(1, min(os.cpu_count(), 4)))
parser.add_argument("--limit", type=int, default=240, help="seconds for one test")
parser.add_argument("--record", default="")
args = parser.parse_args()

SUITES = ["parallel", "sequential", "es-module", "async-hooks", "module-hooks"]
version = "24.24.0"
source = f"https://nodejs.org/dist/v{version}/node-v{version}.tar.xz"
source_sha256 = "8ee4652b61182ed3770d20d2d2e3ac9cdab571328ebd3f0289359ae2392fbbdd"
image = "mirror.gcr.io/library/node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202"

where = pathlib.Path(args.where).resolve()
root = where / f"node-v{version}"
if not (root / "test").is_dir():
    where.mkdir(parents=True, exist_ok=True)
    packed = where / "node.tar.xz"
    with urllib.request.urlopen(source, timeout=120) as reply:
        packed.write_bytes(reply.read())
    if hashlib.sha256(packed.read_bytes()).hexdigest() != source_sha256:
        sys.exit(f"{source} is not what it was")
    # The tests look at Node's own library, tools, npm and documentation as well.
    kept = tuple(f"node-v{version}/{one}" for one in ["test/", "tools/", "lib/", "doc/", "deps/npm/", "benchmark/", "src/node_version.h"])
    with tarfile.open(packed) as every:
        every.extractall(where, [m for m in every if m.name.startswith(kept)], filter="tar")
    packed.unlink()

lines = [line for line in (here / "kernel/check/nodetests.txt").read_text().splitlines() if line and not line.startswith("#")]
marked = {line[2:].split()[0] for line in lines if line.startswith("- ")}
part, parts = map(int, args.part.split("/"))
names = sorted(f"{suite}/{one.name}" for suite in SUITES for one in (root / "test" / suite).iterdir() if re.fullmatch(r"test-.*\.m?js", one.name))
wanted = [name for name in names[part - 1 :: parts] if re.search(args.only, name)]

home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {**os.environ, "NAUTRA_HOME": home}

# Runs in the box, one test after another, and says how each ended.
RUNNER = r"""
const { spawn } = require('node:child_process');
const { readFileSync, mkdirSync } = require('node:fs');
const [limit, ...names] = process.argv.slice(2);
mkdirSync('/tmp/t', { recursive: true });
const one = (name) => new Promise((done) => {
  const text = readFileSync(`/node/test/${name}`, 'latin1');
  const words = (kind) => [...text.matchAll(new RegExp(`^//\\s+${kind}:(.*)`, 'gm'))].flatMap((m) => m[1].trim().split(/\s+/)).filter(Boolean);
  const env = { ...process.env, TEST_THREAD_ID: '1', TEST_SERIAL_ID: '1', NODE_TEST_DIR: '/tmp/t' };
  // Those that need a port of their own ask whether others run beside them.
  if (!name.startsWith('sequential/')) env.TEST_PARALLEL = '1';
  for (const word of words('Env')) env[word.slice(0, word.indexOf('='))] = word.slice(word.indexOf('=') + 1);
  const began = Date.now();
  const child = spawn(process.execPath, [...words('Flags'), `/node/test/${name}`], { env, cwd: '/node', stdio: ['ignore', 'pipe', 'pipe'], detached: true });
  let out = '', late = false, over = false;
  for (const from of [child.stdout, child.stderr]) from.on('data', (d) => { out += d; if (out.length > 60000) out = out.slice(0, 2000) + out.slice(-20000); });
  const killed = () => { try { process.kill(-child.pid, 'SIGKILL'); } catch {} };
  const timer = setTimeout(() => { late = true; killed(); }, limit * 1000);
  const end = (code, sig) => {
    if (over) return;
    over = true;
    clearTimeout(timer);
    killed();
    const how = late ? 'late' : code !== 0 ? 'failed' : /^1\.\.0 # Skipped/m.test(out) ? 'skipped' : 'passed';
    console.log(JSON.stringify({ name, how, code, sig, seconds: (Date.now() - began) / 1000, out: how === 'passed' ? '' : out.slice(-4000) }));
    done();
  };
  // What it left running may hold its output open.
  child.on('exit', (code, sig) => setTimeout(end, 200, code, sig));
  child.on('close', end);
});
(async () => { for (const name of names) await one(name); })();
"""
(where / "runner").mkdir(exist_ok=True)
(where / "runner/run.cjs").write_text(RUNNER)


def ran(group):
    """The tests of a group, in one box. What the box did not come to is late."""
    box = f"nodetests-{os.getpid()}-{abs(hash(group[0]))}"
    # A shell is the first process, as it waits for those that lost their parent.
    start = ["docker", "run", "--rm", "-i", "--platform", "linux/arm64", "--name", box] if args.on == "docker" else [str(pathlib.Path(args.nautra).resolve()), "run", "--linux", "-q", "-i", "-m", "3g"]
    going = subprocess.Popen([*start, "-v", f"{root}:/node:ro", "-v", f"{where / 'runner'}:/runner:ro", image, "sh", "-c", 'node /runner/run.cjs "$@"; true', "sh", str(args.limit), *group], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = going.communicate(timeout=args.limit * 2 + 30 * len(group))[0]
    except subprocess.TimeoutExpired:
        if args.on == "docker":
            subprocess.run(["docker", "kill", box], capture_output=True)
        os.killpg(going.pid, signal.SIGKILL)
        out = going.communicate()[0]
    said, beside = {}, []
    for line in out.decode(errors="replace").splitlines():
        try:
            one = json.loads(line)
            said[one["name"]] = one
        except (ValueError, KeyError, TypeError):
            beside.append(line)
    for name in group:
        said.setdefault(name, {"name": name, "how": "late", "seconds": 0, "out": "the box ended before it\n" + "\n".join(beside)[-2000:]})
    return said


def bad(one):
    return one["how"] in ("failed", "late")


def judged(group):
    said = ran(group)
    # Some of the tests measure time, and this machine runs several at once.
    again = [name for name, one in said.items() if bad(one) and name not in marked]
    for name in again:
        said.update(ran([name]))
    lost = [name for name in again if bad(said[name])]
    print(f"{'FAIL' if lost else 'ok  '} {len(group)} tests from {group[0]}  ({sum(one['seconds'] for one in said.values()):.0f}s) {' '.join(lost)}", flush=True)
    return said


got = {}
groups = [wanted[at : at + 40] for at in range(0, len(wanted), 40)]
if args.on == "nautra":
    subprocess.run([args.nautra, "run", "--linux", "-q", "-m", "3g", image, "node", "-e", "0"], env=env, check=True)
with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
    for said in pool.map(judged, groups):
        got.update(said)
if args.record:
    pathlib.Path(args.record).write_text(json.dumps(got, indent=1))
lost = [name for name, one in got.items() if bad(one) and name not in marked]
for name in lost:
    print(f"\nFAIL {name}: {got[name]['how']}\n{got[name]['out'][-3000:]}")
won = sorted(name for name in marked if got.get(name, {}).get("how") == "passed")
if won:
    print(f"pass now, and may lose their mark in kernel/check/nodetests.txt: {' '.join(won)}")
print(f"{len(got)} tests, {dict(collections.Counter(one['how'] for one in got.values()))}")
sys.exit(1 if lost else 0)
