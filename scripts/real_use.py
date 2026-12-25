#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import argparse, atexit, json, os, pathlib, shutil, socket, subprocess, sys, tempfile, time, urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("--only", default="")
parser.add_argument("--no-network", action="store_true")
args = parser.parse_args()
nautra = str(pathlib.Path(args.nautra).resolve())
here = pathlib.Path(__file__).resolve().parent.parent
home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": home}
if os.environ.get("NAUTRA_KERNEL_WASM"):
    env["NAUTRA_KERNEL_WASM"] = os.environ["NAUTRA_KERNEL_WASM"]

debian = "mirror.gcr.io/library/debian:trixie-slim"
python = "mirror.gcr.io/library/python:3.13-slim"
small_python = "mirror.gcr.io/library/python:3.13-alpine"
node = "mirror.gcr.io/library/node:22-slim"
redis = "mirror.gcr.io/library/redis:7-alpine"
caddy = "mirror.gcr.io/library/caddy:2-alpine"

quietly = "{ %s; } >/tmp/log 2>&1 || { tail -30 /tmp/log >&2; exit 9; }; "

threads_and_processes = """
import concurrent.futures, queue, subprocess, threading
found = queue.Queue()
def work(k):
    for i in range(5):
        found.put(int(subprocess.run(["sh", "-c", f"echo $(({k} * 100 + {i}))"], capture_output=True, text=True, check=True).stdout))
threads = [threading.Thread(target=work, args=(k,)) for k in range(6)]
[t.start() for t in threads]
[t.join() for t in threads]
print(sorted(found.get() for _ in range(found.qsize())))
with concurrent.futures.ProcessPoolExecutor(3) as pool:
    print(list(pool.map(pow, range(8), [3] * 8)))
"""

commands = {
    "apt": (debian, ["deb.debian.org:80", "security.debian.org:80"], ["sh", "-c", quietly % "apt-get update && apt-get install -y --no-install-recommends jq" + "echo '{\"a\":[1,2,3]}' | jq -c '.a | map(. * 2)'; dpkg -s jq | grep Status; jq . /etc/passwd 2>/dev/null; echo $?"]),
    "pip": (python, ["pypi.org:443", "files.pythonhosted.org:443"], ["sh", "-c", quietly % "pip install --no-cache-dir markupsafe==3.0.3 pyyaml==6.0.3" + "python3 -c 'import markupsafe, markupsafe._speedups, yaml; print(markupsafe.escape(\"<a href=1>\"), yaml.load(\"a: [1, 2.5, {b: c}]\", Loader=yaml.CSafeLoader), yaml.__with_libyaml__)'"]),
    "numpy": (python, ["pypi.org:443", "files.pythonhosted.org:443"], ["sh", "-c", quietly % "pip install --no-cache-dir numpy==2.3.5" + "python3 -c 'import numpy as n; a = n.arange(12.0).reshape(3, 4); print((a @ a.T).tolist(), n.linalg.solve([[2.0, 1.0], [1.0, 3.0]], [3.0, 5.0]).round(6).tolist(), n.sort(n.array([3, 1, 2])).tolist(), float(a.std().round(9)))'"]),
    "npm": (node, ["registry.npmjs.org:443"], ["sh", "-c", "mkdir /a && cd /a && " + quietly % "npm init -y && npm install --no-audit --no-fund semver@7.7.3 lodash@4.17.21" + "node -e 'const s = require(\"semver\"), l = require(\"lodash\"); console.log(s.gt(\"2.0.0\", \"1.9.9\"), s.inc(\"1.2.3\", \"minor\"), JSON.stringify(l.groupBy([6.1, 4.2, 6.3], Math.floor)), l.chunk([1, 2, 3, 4, 5], 2).length)'; ls node_modules"]),
    "javascript": (node, [], ["node", "-e", "let s = 0; const f = (i) => i * 2 + 1; for (let i = 0; i < 2e6; i++) s += f(i); const m = new Map(); for (let i = 0; i < 1e5; i++) m.set('k' + i % 977, (m.get('k' + i % 977) ?? 0) + i); console.log(s, m.size, m.get('k5'), [5, 3, 1].sort().join(), /(\\d+)-(\\d+)/.exec('a 12-34 b').slice(1), (123.456).toFixed(1)); setTimeout(() => console.log('later'), 50); Promise.resolve(1).then(console.log)"]),
    "threads": (python, [], ["python3", "-c", threads_and_processes]),
    "signals": (small_python, [], ["sh", "-c", "sh -c 'kill -9 $$'; echo $?; sh -c 'kill -15 $$'; echo $?; kill -9 $$; echo still here; kill -15 $$; echo and here; python3 -c 'import ctypes; ctypes.string_at(0)'; echo $?; exit 5"]),
    "a fault ends the first program": (small_python, [], ["python3", "-c", "import ctypes; print('here', flush=True); ctypes.string_at(0)"]),
    "go": (caddy, [], ["caddy", "fmt", "/etc/caddy/Caddyfile"]),
}


def grants(hosts):
    return [] if args.no_network else [word for host in hosts for word in ("--allow-net", host)]


def ran(words, **more):
    began = time.time()
    try:
        done = subprocess.run(words, env=env, capture_output=True, text=True, timeout=400, **more)
        return (done.returncode, done.stdout), done.stderr, time.time() - began
    except subprocess.TimeoutExpired as error:
        return ("no end", (error.stdout or b"").decode(errors="replace")), (error.stderr or b"").decode(errors="replace"), time.time() - began


def redis_says(port):
    def ask(conn, *words):
        conn.sendall(b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(w), w) for w in words))

    def line(file):
        return file.readline().rstrip(b"\r\n")

    def answer(file):
        head = line(file)
        if head[:1] == b"$":
            return None if head == b"$-1" else file.read(int(head[1:]) + 2)[:-2]
        if head[:1] == b"*":
            return [answer(file) for _ in range(int(head[1:]))]
        return head

    until = time.time() + 120
    while True:
        try:
            conn = socket.create_connection(("127.0.0.1", port), 5)
            file = conn.makefile("rb")
            ask(conn, b"PING")
            if line(file) == b"+PONG":
                break
        except OSError:
            pass
        if time.time() > until:
            return "never answered"
        time.sleep(0.3)
    conn.settimeout(60)
    big = bytes(range(256)) * 4000
    asked = [(b"SET", b"a", b"1"), (b"INCR", b"a"), (b"GET", b"a"), (b"SET", b"big", big), (b"STRLEN", b"big"), (b"RPUSH", b"l", b"x", b"y", b"z"), (b"LRANGE", b"l", b"0", b"-1"), (b"HSET", b"h", b"f", b"v"), (b"HGETALL", b"h"), (b"EVAL", b"return redis.call('INCRBY', KEYS[1], ARGV[1])", b"1", b"a", b"40"), (b"SAVE",), (b"NOSUCH",), (b"DBSIZE",)]
    said = []
    for words in asked:
        ask(conn, *words)
        said.append(answer(file))
    ask(conn, b"GET", b"big")
    said.append(answer(file) == big)
    for k in range(500):
        ask(conn, b"INCRBY", b"n", str(k).encode())
    said.append([answer(file) for _ in range(500)][-1])
    others = [socket.create_connection(("127.0.0.1", port), 60) for _ in range(20)]
    for k, other in enumerate(others):
        ask(other, b"INCR", b"many")
    said.append(sorted(answer(other.makefile("rb")) for other in others))
    return repr(said)


def web_says(port):
    until = time.time() + 120
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=30) as reply:
                body = reply.read()
                return repr((reply.status, reply.headers.get_content_type(), len(body), body[:60]))
        except OSError as error:
            if time.time() > until:
                return f"never answered: {error}"
            time.sleep(0.3)


services = {
    "redis published": (redis, 6379, redis_says),
    "go web server published": (caddy, 80, web_says),
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def served(engine, image, port, says):
    at = free_port()
    start = [*engine, "run", *(["--linux"] if engine == [nautra] else ["--platform", "linux/arm64"]), "-d", "-p", f"127.0.0.1:{at}:{port}", image]
    began = time.time()
    started = subprocess.run(start, env=env, capture_output=True, text=True)
    name = started.stdout.strip().split("\n")[-1]
    if started.returncode != 0 or not name:
        return f"did not start: {started.returncode}", started.stderr, 0
    try:
        said = says(at)
    except Exception as error:
        said = f"{type(error).__name__}: {error}"
    logs = subprocess.run([*engine, "logs", name], env=env, capture_output=True, text=True)
    subprocess.run([*engine, "rm", "-f", name], env=env, capture_output=True)
    return said, logs.stdout[-1500:] + logs.stderr[-1500:], time.time() - began


gentle = """
import signal, sys, time
def end(number, frame):
    print("asked to end", number, flush=True)
    sys.exit(3)
signal.signal(signal.SIGTERM, end)
print("up", flush=True)
while True:
    time.sleep(1)
"""


def stopped(engine):
    start = [*engine, "run", *(["--linux"] if engine == [nautra] else ["--platform", "linux/arm64"]), "-d", "--name", "gentle", small_python, "python3", "-c", gentle]
    began = time.time()
    started = subprocess.run(start, env=env, capture_output=True, text=True)
    logs = ""
    while "up" not in logs and time.time() - began < 120:
        time.sleep(0.3)
        logs = subprocess.run([*engine, "logs", "gentle"], env=env, capture_output=True, text=True).stdout
    subprocess.run([*engine, "stop", "gentle"], env=env, capture_output=True)
    time.sleep(1)
    logs = subprocess.run([*engine, "logs", "gentle"], env=env, capture_output=True, text=True).stdout
    shown = subprocess.run([*engine, "ps", "-a", "--format", "{{.Names}} {{.Status}}"], env=env, capture_output=True, text=True).stdout
    subprocess.run([*engine, "rm", "-f", "gentle"], env=env, capture_output=True)
    status = next((line.split(")")[0] for line in shown.splitlines() if line.startswith("gentle ")), "not listed")
    return (logs, status), started.stderr, time.time() - began


failed = []


def judged(name, real, got):
    same = real[0] == got[0]
    print(f"{'ok  ' if same else 'DIFF'} {name}  ({real[2]:.1f}s on Linux, {got[2]:.1f}s on nautra)", flush=True)
    if not same:
        failed.append(name)
        for who, (said, also, _) in (("Linux", real), ("nautra", got)):
            print(f"     {who}: {str(said)[:1500]}\n       {str(also)[-1500:]}", flush=True)


def behaviours(image):
    program = (here / "kernel/check/posix.py").read_text()
    real = ran(["docker", "run", "--rm", "--platform", "linux/arm64", image, "python3", "-c", program])
    got = ran([nautra, "run", "--linux", "-q", image, "python3", "-c", program])
    lines = [dict(line.split(": ", 1) for line in said[0][1].splitlines() if ": " in line) for said in (real, got)]
    if len(lines[0]) < 50:
        failed.append(f"the {image} checks ran {len(lines[0])} of at least 50 on Linux")
    for name, said in lines[0].items():
        if lines[1].get(name) != said:
            failed.append(f"{name} on {image}")
            print(f"DIFF {name}\n     Linux:  {said[:600]}\n     nautra: {str(lines[1].get(name))[:600]}", flush=True)
    print(f"     {sum(lines[1].get(name) == said for name, said in lines[0].items())} of {len(lines[0])} behaviours the same on {image}  ({real[2]:.1f}s, {got[2]:.1f}s) {got[1][-600:]}", flush=True)


for name, (image, hosts, words) in commands.items():
    if args.only in name:
        subprocess.run(["docker", "pull", "-q", "--platform", "linux/arm64", image], capture_output=True)
        judged(name, ran(["docker", "run", "--rm", "--platform", "linux/arm64", image, *words]), ran([nautra, "run", "--linux", "-q", *grants(hosts), image, *words]))
for name, (image, port, says) in services.items():
    if args.only in name:
        judged(name, served(["docker"], image, port, says), served([nautra], image, port, says))
if args.only in "stopped":
    judged("stopped", stopped(["docker"]), stopped([nautra]))
for image in (small_python, python):
    if args.only in "behaviours":
        behaviours(image)
sys.exit(f"{len(failed)} differ from Linux: {failed}" if failed else 0)
