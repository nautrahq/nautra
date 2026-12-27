#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""What a Linux guest of nautra keeps when things go wrong around it.

killed   nautra is killed (SIGKILL) while redis writes to a mount. What redis
         had said was written is there when it is run again.
banks    the same of sqlite, which is whole as well.
kept     nautra is killed while it translates. The run after answers right.
hurt     what nautra keeps is cut short and changed. The runs after answer right.
         (Not the large files of native code, which are on the disk before they
         have their name and which only the user can write: ADR-0009.)
full     the disk fills. The guest is told so and goes on, and so does nautra
         when it is its own directory that is full. (Linux, as root.)
many     guests run side by side, each with its own answers.
older    what the release before kept is used by this one. (--older NAUTRA)
"""
import argparse, atexit, os, pathlib, random, shutil, signal, socket, subprocess, sys, tempfile, threading, time

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("--only", default="killed,banks,kept,hurt,full,many,older")
parser.add_argument("--rounds", type=int, default=8)
parser.add_argument("--guests", type=int, default=16)
parser.add_argument("--older", default="")
parser.add_argument("--seed", type=int, default=int(time.time()))
args = parser.parse_args()
nautra = str(pathlib.Path(args.nautra).resolve())
work = pathlib.Path(tempfile.mkdtemp(prefix="hard-times-")).resolve()
atexit.register(shutil.rmtree, work, ignore_errors=True)
home = pathlib.Path(os.environ.get("NAUTRA_HOME") or work / "home")
rng = random.Random(args.seed)
print(f"seed {args.seed}", flush=True)
REDIS, PYTHON = "mirror.gcr.io/library/redis:7-alpine", "mirror.gcr.io/library/python:3.13-slim"
failed = 0


def expect(what, ok, said=""):
    global failed
    failed += not ok
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {str(said)[-1500:]}"), flush=True)


def env(at=None):
    return {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": str(at or home)}


def run(*words, at=None, binary=nautra, limit=300):
    try:
        got = subprocess.run([binary, "run", "--linux", "-q", *map(str, words)], env=env(at), capture_output=True, text=True, timeout=limit)
        return got.returncode, got.stdout, got.stderr
    except subprocess.TimeoutExpired as late:
        return "late", str(late.stdout), str(late.stderr)


def start(*words, at=None):
    return subprocess.Popen([nautra, "run", "--linux", "-q", *map(str, words)], env=env(at), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)


def end(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        pass


def kill(child):
    end(child)
    return child.communicate()[0].decode(errors="replace")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Redis:
    def __init__(self, port, child):
        until = time.time() + 120
        while True:
            try:
                self.conn = socket.create_connection(("127.0.0.1", port), 60)
                self.file = self.conn.makefile("rb")
                if self.ask("PING") == b"+PONG":
                    return
            except OSError:
                pass
            if child.poll() is not None or time.time() > until:
                raise SystemExit(f"redis did not start: {child.poll()} {kill(child)[-1500:]}")
            time.sleep(0.2)

    def ask(self, *words):
        words = [str(w).encode() for w in words]
        self.conn.sendall(b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(w), w) for w in words))
        head = self.file.readline()
        if not head.endswith(b"\r\n"):
            raise OSError("the connection ended")
        if head[:1] == b"$":
            return None if head == b"$-1\r\n" else self.file.read(int(head[1:]) + 2)[:-2]
        return head[:-2]


bank = """
import os, sqlite3, sys
db = sqlite3.connect("/data/bank.db", isolation_level=None)
db.execute("PRAGMA journal_mode=" + sys.argv[1]); db.execute("PRAGMA synchronous=FULL")
db.execute("CREATE TABLE IF NOT EXISTS held(who INTEGER PRIMARY KEY, much INTEGER)")
db.execute("CREATE TABLE IF NOT EXISTS moved(n INTEGER PRIMARY KEY)")
print("check", db.execute("PRAGMA integrity_check").fetchone()[0], db.execute("SELECT count(*), sum(much) FROM held").fetchone(), db.execute("SELECT max(n) FROM moved").fetchone()[0] or 0, flush=True)
if db.execute("SELECT count(*) FROM held").fetchone()[0] == 0:
    db.execute("BEGIN"); db.executemany("INSERT INTO held VALUES(?, 100)", [(k,) for k in range(100)]); db.execute("COMMIT")
n = db.execute("SELECT max(n) FROM moved").fetchone()[0] or 0
while len(sys.argv) < 3:
    n += 1
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE held SET much = much - 1 WHERE who = ?", (n % 100,))
    db.execute("UPDATE held SET much = much + 1 WHERE who = ?", (n * 7 % 100,))
    db.execute("INSERT INTO moved VALUES(?)", (n,))
    db.execute("COMMIT")
    print("moved", n, flush=True)
"""


def killed():
    data = work / "redis"
    data.mkdir()
    said, lost = {}, []
    for turn in range(args.rounds + 1):
        port = free_port()
        child = start("-p", f"127.0.0.1:{port}:6379", "-v", f"{data}:/data", REDIS, "redis-server", "--appendonly", "yes", "--appendfsync", "always", "--save", "2 10", "--auto-aof-rewrite-min-size", "20kb")
        link = Redis(port, child)
        for name, value in said.items():
            got = link.ask("GET", name)
            if got not in value:
                lost.append((turn, name, got, value))
        if turn == args.rounds or lost:
            kill(child)
            break
        timer = threading.Timer(rng.uniform(0.3, 4), lambda: end(child))
        timer.start()
        n = 0
        try:
            while True:
                name, value = f"k{rng.randrange(400)}", f"{turn}.{n}." + "x" * rng.choice([1, 50, 2000])
                # Killed between the write and the answer, either is right.
                said[name] = [*said.get(name, [None])[-1:], value.encode()]
                if link.ask("SET", name, value) != b"+OK":
                    lost.append((turn, name, "not OK"))
                said[name] = [value.encode()]
                n += 1
        except OSError:
            pass
        kill(child)
    expect(f"redis has all it said it had written, killed {args.rounds} times", not lost and len(said) > 50, lost[:3] or len(said))


def banks():
    for mode in ["wal", "delete"]:
        data = work / f"bank-{mode}"
        data.mkdir()
        last, wrong = 0, []
        for turn in range(args.rounds):
            child = start("-v", f"{data}:/data", PYTHON, "python3", "-c", bank, mode)
            first = child.stdout.readline().decode()
            timer = threading.Timer(rng.uniform(0.3, 3), lambda: end(child))
            timer.start()
            lines = (first + child.communicate()[0].decode(errors="replace")).splitlines()
            good = first.startswith("check ok (100, 10000)") or (last == 0 and first.startswith("check ok (0, None)"))
            if not good or int(first.split()[-1]) < last:
                wrong.append((turn, last, lines[:12]))
                break
            last = max([last] + [int(line.split()[1]) for line in lines if line.startswith("moved ") and line.split()[1].isdigit()][:-1])
        code, out, err = run("-v", f"{data}:/data", PYTHON, "python3", "-c", bank, mode, "look")
        expect(f"sqlite ({mode}) is whole and has all it had committed, killed {args.rounds} times", not wrong and last > 20 and code == 0 and out.startswith("check ok (100, 10000)") and int(out.split()[-1]) >= last, (wrong, last, code, out, err))


sums = "import hashlib,json,re; d=json.dumps([[k,str(k)*3] for k in range(20000)]); print(hashlib.sha256(d.encode()).hexdigest()[:16], len(re.findall(r'7+', d)), sum(a[0] for a in json.loads(d)))"


def with_own(name):
    own = work / name
    if (home / "store").exists():
        shutil.copytree(home, own, ignore=shutil.ignore_patterns("compiled"), symlinks=True)
    code, right, err = run(PYTHON, "python3", "-c", sums, at=own)
    expect("a first run answers", code == 0, (code, right, err))
    return own, right


def kept():
    own, right = with_own("kept")
    shutil.rmtree(own / "cache" / "compiled", ignore_errors=True)
    wrong = []
    for turn in range(args.rounds):
        child = start(PYTHON, "python3", "-c", sums, at=own)
        time.sleep(rng.uniform(0.2, 3))
        kill(child)
        got = run(PYTHON, "python3", "-c", sums, at=own)
        if got[:2] != (0, right):
            wrong.append((turn, got))
        if turn % 3 == 2:
            shutil.rmtree(own / "cache" / "compiled", ignore_errors=True)
    expect(f"killed {args.rounds} times while it translates, the run after answers the same", not wrong, wrong[:2])


def hurt():
    own, right = with_own("hurt")
    wrong, count = [], 0
    for turn in range(args.rounds * 2):
        time.sleep(1)
        # What is kept of many regions together is made again from the rest.
        if turn % 2:
            for file in (own / "cache" / "compiled").glob("translated-*/index/*.*"):
                file.unlink()
        files = [f for f in (own / "cache" / "compiled").rglob("*") if f.is_file() and f.stat().st_size and not f.name.startswith(("module-", "."))]
        for file in rng.sample(files, max(1, len(files) // 4)):
            # nautra may have found it damaged, and taken it away.
            try:
                size, how = file.stat().st_size, rng.randrange(5)
                file.chmod(0o600)
                with open(file, "r+b") as f:
                    if how == 0:
                        f.truncate(rng.randrange(size))
                    elif how == 1:
                        f.truncate(0)
                    elif how == 4:
                        # A number that is another number, in an index or in code.
                        held = bytearray(f.read())
                        digits = [k for k, b in enumerate(held) if 48 <= b < 56]
                        for k in rng.sample(digits, min(len(digits), 20)):
                            held[k] ^= 1
                        f.seek(0)
                        f.write(held)
                    else:
                        for _ in range(1 if how == 2 else 40):
                            f.seek(rng.randrange(size))
                            f.write(rng.randbytes(1))
                count += 1
            except FileNotFoundError:
                pass
        got = run(PYTHON, "python3", "-c", sums, at=own)
        if got[:2] != (0, right):
            wrong.append((turn, got))
    expect(f"with {count} kept files cut short or changed, each run answers the same", not wrong, (len(wrong), wrong[:2]))


filling = """
import errno, os
n, seen = 0, None
with open("/data/big", "wb", buffering=0) as f:
    try:
        while n < 64 << 20:
            n += f.write(b"x" * 65536)
            if n % (1 << 20) == 0: os.fsync(f.fileno())
    except OSError as e: seen = e.errno
print(seen == errno.ENOSPC, 1 << 20 < n < 64 << 20)
os.remove("/data/big")
with open("/data/small", "w") as f:
    f.write("there is room again")
    f.flush()
    os.fsync(f.fileno())
"""


def full():
    if sys.platform != "linux":
        return print("skip full: it mounts a small tmpfs")
    small = work / "small"
    small.mkdir()

    def sized(size):
        subprocess.run(["sudo", "umount", str(small)], capture_output=True)
        subprocess.run(["sudo", "mount", "-t", "tmpfs", "-o", f"size={size},uid={os.getuid()},mode=700", "tmpfs", str(small)], check=True)

    sized("8m")
    got = run("-v", f"{small}:/data", PYTHON, "python3", "-c", filling)
    there = small / "small"
    expect("a guest that fills a mount is told, and goes on once there is room", got[:2] == (0, "True True\n") and there.exists() and there.read_text() == "there is room again", got)
    code, right, err = run(PYTHON, "python3", "-c", sums)
    used = sum(f.stat().st_size for f in home.rglob("*") if f.is_file() and not f.is_symlink() and "compiled" not in f.parts)
    sized(f"{(used >> 20) + 60}m")
    own = small / "home"
    subprocess.run(["cp", "-a", str(home), str(own)], capture_output=True)
    shutil.rmtree(own / "cache" / "compiled", ignore_errors=True)
    (own / "cache" / "compiled").mkdir(parents=True, exist_ok=True)
    with open(small / "filler", "wb", buffering=0) as f:
        try:
            while f.write(b"x" * 65536):
                pass
        except OSError:
            pass
    got = run(PYTHON, "python3", "-c", sums, at=own)
    expect("with its own directory full, nautra keeps nothing and answers the same", got[:2] == (0, right), got)
    os.remove(small / "filler")
    got = run(PYTHON, "python3", "-c", sums, at=own)
    expect("and once there is room as well", got[:2] == (0, right), got)
    subprocess.run(["sudo", "umount", str(small)], capture_output=True)


def many():
    code, right, err = run(PYTHON, "python3", "-c", sums)
    own = [None] * args.guests

    def one(k):
        own[k] = run(PYTHON, "python3", "-c", f"import os; open('/tmp/mine','w').write('{k}'); " + sums + "; print(open('/tmp/mine').read(), len(os.listdir('/tmp')))", limit=900)

    guests = [threading.Thread(target=one, args=(k,)) for k in range(args.guests)]
    [g.start() for g in guests]
    [g.join() for g in guests]
    wrong = [(k, got) for k, got in enumerate(own) if got[:2] != (0, f"{right}{k} 1\n")]
    expect(f"{args.guests} guests at once each have their own answer", code == 0 and not wrong, (right, wrong[:2]))


def older():
    if not args.older:
        return print("skip older: no --older NAUTRA given")
    old, own = str(pathlib.Path(args.older).resolve()), work / "older"
    code, right, err = run(PYTHON, "python3", "-c", sums, at=own, binary=old)
    expect("the release before answers", code == 0, (code, right, err))
    began = subprocess.run([old, "run", "-d", "--name", "past", "--linux", "-q", PYTHON, "python3", "-c", "print('from before')"], env=env(own), capture_output=True, text=True)
    subprocess.run([old, "wait", "past"], env=env(own), capture_output=True)
    for turn in range(2):
        got = run(PYTHON, "python3", "-c", sums, at=own)
        expect(f"this one answers the same from what that kept ({turn + 1})", got[:2] == (0, right), got)
    n = lambda *words: subprocess.run([nautra, *words], env=env(own), capture_output=True, text=True)
    expect("its background run is still listed, with its log", "past" in n("ps", "-a").stdout and n("logs", "past").stdout == "from before\n", (began.stderr, n("ps", "-a"), n("logs", "past")))
    got = run(PYTHON, "python3", "-c", sums, at=own, binary=old)
    expect("and going back to it works", got[:2] == (0, right), got)


for part in args.only.split(","):
    print(f"-- {part}", flush=True)
    {"killed": killed, "banks": banks, "kept": kept, "hurt": hurt, "full": full, "many": many, "older": older}[part]()
sys.exit(1 if failed else 0)
