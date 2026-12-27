#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import argparse, atexit, hashlib, http.client, json, os, pathlib, random, shutil, signal, socket, statistics, subprocess, sys, tempfile, threading, time

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("what", choices=["redis", "python"])
parser.add_argument("--minutes", type=float, default=60)
parser.add_argument("--clients", type=int, default=6)
parser.add_argument("--leak", action="store_true")
parser.add_argument("--report", default="")
args = parser.parse_args()
home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": home}
nautra = str(pathlib.Path(args.nautra).resolve())

server = """
import hashlib, http.server, json, subprocess, sys, threading
leak, kept, lock, count = len(sys.argv) > 1, [], threading.Lock(), 0
class Answer(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *_): pass
    def reply(self, body):
        global count
        with lock:
            count += 1
            mine = count
        if leak: kept.append(bytes(range(256)) * 40)
        said = {"sha": hashlib.sha256(self.path.encode() + body).hexdigest(), "n": len(body)}
        if mine % 100 == 0: said["child"] = subprocess.run(["echo", "from a child"], capture_output=True, text=True).stdout
        data = json.dumps(said).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self): self.reply(b"")
    def do_POST(self): self.reply(self.rfile.read(int(self.headers["Content-Length"])))
class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
Server(("0.0.0.0", 8000), Answer).serve_forever()
"""

image, inside, words = {
    "redis": ("mirror.gcr.io/library/redis:7-alpine", 6379, ["redis-server", "--save", "30 1"]),
    "python": ("mirror.gcr.io/library/python:3.13-slim", 8000, ["python3", "-c", server] + (["leak"] if args.leak else [])),
}[args.what]
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
run = subprocess.Popen([nautra, "run", "--linux", "-q", "-p", f"127.0.0.1:{port}:{inside}", image, *words], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
tail = []


def listen():
    for line in run.stdout:
        tail.append(line.decode(errors="replace").rstrip())
        del tail[:-40]


threading.Thread(target=listen, daemon=True).start()
wrong, done, stopping = [], [0] * args.clients, threading.Event()


def fail(what):
    wrong.append(what[:400])
    stopping.set()


class Redis:
    def __init__(self):
        self.conn = socket.create_connection(("127.0.0.1", port), 120)
        self.file = self.conn.makefile("rb")

    def ask(self, *words):
        words = [w if isinstance(w, bytes) else str(w).encode() for w in words]
        self.conn.sendall(b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(w), w) for w in words))
        return self.answer()

    def answer(self):
        head = self.file.readline()
        if not head.endswith(b"\r\n"):
            raise OSError("the connection ended")
        kind, rest = head[:1], head[1:-2]
        if kind == b"$":
            return None if rest == b"-1" else self.file.read(int(rest) + 2)[:-2]
        if kind == b"*":
            return [self.answer() for _ in range(int(rest))]
        return int(rest) if kind == b":" else rest


def redis_client(k):
    rng, model, count, queue = random.Random(k), {}, 0, []
    link = Redis()
    while not stopping.is_set():
        if rng.random() < 0.002:
            link.conn.close()
            link = Redis()
        pick, name = rng.random(), f"c{k}:{rng.randrange(500)}"
        if pick < 0.4:
            value = rng.randbytes(rng.choice([3, 100, 3000]))
            model[name] = value
            said, meant = link.ask("SET", name, value), b"OK"
        elif pick < 0.8:
            said, meant = link.ask("GET", name), model.get(name)
        elif pick < 0.9:
            count += 1
            said, meant = link.ask("INCR", f"n{k}"), count
        elif pick < 0.95:
            queue = ([name.encode()] + queue)[:50]
            link.ask("LPUSH", f"l{k}", name)
            link.ask("LTRIM", f"l{k}", 0, 49)
            said, meant = link.ask("LRANGE", f"l{k}", 0, -1), queue
        else:
            said, meant = link.ask("DEL", name), int(name in model)
            model.pop(name, None)
        if said != meant:
            return fail(f"client {k}, request {done[k]}: {said!r} where {meant!r} was meant")
        done[k] += 1


def python_client(k):
    rng = random.Random(k)
    kept = None
    while not stopping.is_set():
        path, body = f"/{k}/{rng.randrange(10**9)}", rng.randbytes(rng.choice([0, 10, 5000, 60000]))
        link = kept or http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        link.request("POST" if body else "GET", path, body or None)
        reply = link.getresponse()
        said = json.loads(reply.read())
        meant = {"sha": hashlib.sha256(path.encode() + body).hexdigest(), "n": len(body)}
        if said.pop("child", "from a child\n") != "from a child\n" or said != meant or reply.status != 200:
            return fail(f"client {k}, request {done[k]}: {reply.status} {said} where {meant} was meant")
        kept = link if rng.random() < 0.5 else link.close()
        done[k] += 1


def client(k):
    try:
        (redis_client if args.what == "redis" else python_client)(k)
    except Exception as error:
        if not stopping.is_set():
            fail(f"client {k}, request {done[k]}: {type(error).__name__}: {error}")


def held():
    text = pathlib.Path(f"/proc/{run.pid}/status").read_text()
    return int(next(line for line in text.splitlines() if line.startswith("VmRSS")).split()[1]) / 1024


def parts():
    sizes = []
    for line in pathlib.Path(f"/proc/{run.pid}/smaps").read_text().splitlines():
        word = line.split()
        if line[0] in "0123456789abcdef" and "-" in word[0]:
            lo, hi = (int(x, 16) for x in word[0].split("-"))
            sizes.append([lo, hi, word[1], word[5] if len(word) > 5 else "", 0])
        elif word[0] == "Rss:":
            sizes[-1][4] = int(word[1]) // 1024
    runs = []
    for lo, hi, rights, name, rss in sizes:
        if runs and runs[-1][1] == lo and runs[-1][3] == name == "":
            runs[-1][1], runs[-1][2] = hi, runs[-1][2] + rss
        else:
            runs.append([lo, hi, rss, name])
    most = sorted(runs, key=lambda r: -r[2])[:6]
    return [[(hi - lo) >> 20, rss, name] for lo, hi, rss, name in most]


until = time.time() + 180
while True:
    try:
        if args.what == "redis":
            Redis().ask("PING")
        else:
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            link.request("GET", "/")
            link.getresponse().read()
        break
    except (OSError, http.client.HTTPException):
        if run.poll() is not None or time.time() > until:
            sys.exit(f"{args.what} did not start: {run.poll()} {tail}")
        time.sleep(0.5)

clients = [threading.Thread(target=client, args=(k,)) for k in range(args.clients)]
began = time.time()
[c.start() for c in clients]
samples, held_by = [], []
while time.time() - began < args.minutes * 60 and not stopping.is_set():
    time.sleep(min(10, args.minutes))
    if run.poll() is not None:
        fail(f"nautra ended with {run.returncode}")
        break
    samples.append((time.time() - began, held(), sum(done)))
    if len(samples) % 6 == 0:
        held_by.append((round(samples[-1][0]), parts()))
    if len(samples) % 30 == 0:
        print(f"{samples[-1][0] / 60:5.1f} min  {samples[-1][1]:7.0f} MiB  {samples[-1][2]} answers right", flush=True)
stopping.set()
[c.join(130) for c in clients]
if run.poll() is None:
    os.killpg(run.pid, signal.SIGKILL)
half = [(at, size) for at, size, _ in samples if at >= args.minutes * 30]
grown = 0.0
if len(half) > 5:
    third = len(half) // 3
    grown = statistics.median(size for _, size in half[-third:]) - statistics.median(size for _, size in half[:third])
    # What an allocator holds goes up and down by itself. A leak also passes the
    # most that was held before.
    before = max(size for at, size, _ in samples if at < args.minutes * 30)
    if grown > max(8, half[0][1] * 0.02) and statistics.median(size for _, size in half[-third:]) > before:
        wrong.append(f"memory grew by {grown:.0f} MiB in the last half, from {half[0][1]:.0f} to {half[-1][1]:.0f} MiB")
else:
    wrong.append(f"only {len(half)} samples of memory were taken in the last half")
if sum(done) < 100:
    wrong.append(f"only {sum(done)} requests were answered")
summary = {"what": args.what, "minutes": round((samples[-1][0] if samples else 0) / 60, 1), "answers": sum(done), "most_mib": round(max([size for _, size, _ in samples] or [0])), "grown_mib": round(grown, 1), "wrong": wrong}
print(json.dumps(summary))
if args.report:
    pathlib.Path(args.report).write_text(json.dumps({**summary, "samples": samples, "held_by": held_by}))
if wrong:
    print("\n".join(tail[-20:]))
sys.exit(1 if wrong else 0)
