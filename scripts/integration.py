#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""End-to-end checks of a built nautra binary against the example guests.

    bash scripts/build-examples.sh
    python3 scripts/integration.py target/nautra

Every run uses a throwaway NAUTRA_HOME. Set NAUTRA_TEST_REGISTRY to the
address of a scratch OCI registry on this machine (for example
`localhost:5057`, from `docker run -d -p 127.0.0.1:5057:5000 registry:2`) to
also check push and pull.
"""
import base64
import gzip
import hashlib
import http.server
import json
import os
import pathlib
import random
import re
import shutil
import signal
import socket
import stat
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import doc_links

ROOT = pathlib.Path(__file__).resolve().parent.parent
WASM = ROOT / "target" / "wasm"
failures = []


class Nautra:
    def __init__(self, binary, home):
        self.binary = str(pathlib.Path(binary).resolve())
        self.home = home

    def __call__(self, *args, env=None, cwd=None, home=None, stdin=None):
        full = {"PATH": os.environ["PATH"], "HOME": str(self.home), "NAUTRA_HOME": str(home or self.home)}
        full.update(env or {})
        done = subprocess.run([self.binary, *map(str, args)], capture_output=True, text=True, env=full, cwd=cwd, timeout=120, input=stdin)
        return done.returncode, done.stdout, done.stderr


def check(name, got, want_code, out=None, err=None, absent=None):
    code, stdout, stderr = got
    problems = []
    if code != want_code:
        problems.append(f"exit {code}, expected {want_code}")
    if out is not None and out not in stdout:
        problems.append(f"stdout lacks {out!r}")
    if err is not None and err not in stderr:
        problems.append(f"stderr lacks {err!r}")
    if absent is not None and absent in stdout + stderr:
        problems.append(f"output has {absent!r}")
    if problems:
        failures.append(name)
        print(f"FAIL  {name}: {'; '.join(problems)}\n      stdout: {stdout.strip()!r}\n      stderr: {stderr.strip()!r}")
    else:
        print(f"ok    {name}")


def listener():
    """A TCP port on loopback that accepts connections, for the network checks."""
    class Quiet(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"hello from the host\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def silent():
    """A TCP port on loopback that accepts connections and never says a word."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    held = []

    def accept():
        while True:
            held.append(server.accept()[0])

    threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1]


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fetch(url, data=None):
    """(status, body) of one request, or (0, reason) when it could not be made."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, ""
    except OSError as error:
        return 0, str(error)


def expect(name, condition, detail=""):
    if condition:
        print(f"ok    {name}")
    else:
        failures.append(name)
        print(f"FAIL  {name}: {detail}")


def decided(audit, kind, decision, **fields):
    """Whether an audit file holds a record of this kind and decision with these fields."""
    records = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    return any(r.get("kind") == kind and r.get("decision") == decision and all(r.get(k) == v for k, v in fields.items()) for r in records)


def service_checks(n, wasm):
    """An HTTP component published with -p, requested, and stopped."""
    port = free_port()
    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    server = subprocess.Popen([n.binary, "run", "-p", f"{port}:80", "--timeout", "5s", str(wasm("web"))], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if fetch(f"http://127.0.0.1:{port}/ready")[0]:
                break
            time.sleep(0.1)
        status, body = fetch(f"http://127.0.0.1:{port}/tide/pool")
        expect("a published service answers", status == 200 and "GET /tide/pool" in body, f"{status} {body!r}")
        status, body = fetch(f"http://127.0.0.1:{port}/in", data=b"x")
        expect("a published service sees the method", status == 200 and "POST /in" in body, f"{status} {body!r}")
        replies = []
        threads = [threading.Thread(target=lambda i=i: replies.append(fetch(f"http://127.0.0.1:{port}/c{i}"))) for i in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        expect("requests are served side by side", sorted(body for _, body in replies) == sorted(f"GET /c{i} from a wasm component\n" for i in range(16)), repr(replies))
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            code = server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            code = None
        expect("a service stops cleanly on SIGTERM", code == 0, f"exit {code}")
        expect("a service says where it listens", f"serving on http://127.0.0.1:{port}" in server.stderr.read())


def idle_memory_checks(n, wasm):
    """A run that waits holds little memory of its own (Linux, where it can be read)."""
    if not sys.platform.startswith("linux"):
        print("skip  memory of a waiting run (not Linux)")
        return
    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    waiting = subprocess.Popen([n.binary, "run", "-i", str(wasm("upper"))], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(1)
        status = pathlib.Path(f"/proc/{waiting.pid}/status").read_text()
        own = int(next(line.split()[1] for line in status.splitlines() if line.startswith("RssAnon:"))) // 1024
        # About 7 MiB; 45 to 65 MiB where the kernel hands out transparent
        # huge pages unasked and they are left on.
        expect("a run that waits holds under 30 MiB of its own", own < 30, f"{own} MiB")
    finally:
        out, _ = waiting.communicate(b'{"text": "tide"}', timeout=30)
    expect("the waiting run then reads its input", b"TIDE" in out, repr(out))


def first_process_checks(n, wasm, work):
    """nautra as pid 1 (native/engine/init.rs): one process stays behind to wait
    and pass signals on, the other runs the command line. NAUTRA_INIT=1 does the
    same where nautra is not pid 1; under `unshare` it is pid 1 for real."""
    if not sys.platform.startswith("linux"):
        print("skip  nautra as pid 1 (not Linux)")
        return
    init = {"NAUTRA_INIT": "1"}
    check("as pid 1, a run's output and exit code come through", n("run", wasm("hello"), "pid1", env=init), 0, out="hello, pid1")
    check("as pid 1, a refused run's exit code comes through", n("run", work / "absent.wasm", env=init), 125, err="absent.wasm")
    port = free_port()
    file = work / "pid1.toml"
    file.write_text(f'[agent]\nimage = "{wasm("count")}"\n\n[invoke]\nlisten = "{port}"\n')
    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home), **init}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if fetch(f"http://127.0.0.1:{port}/ping")[0]:
                break
            time.sleep(0.05)
        children = pathlib.Path(f"/proc/{server.pid}/task/{server.pid}/children").read_text().split()
        expect("as pid 1, nautra runs in a second process", len(children) == 1, children)
        server.send_signal(signal.SIGTERM)
        code = server.wait(timeout=10)
        expect("as pid 1, SIGTERM is passed on and the server ends well", code == 0, code)
        expect("as pid 1, nothing is left running", not any(pathlib.Path(f"/proc/{pid}").exists() for pid in children), children)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
    unshared = ["unshare", "--user", "--map-root-user", "--pid", "--fork", n.binary, "run", str(wasm("hello")), "pid1"]
    probe = subprocess.run(["unshare", "--user", "--map-root-user", "--pid", "--fork", "true"], capture_output=True)
    if probe.returncode != 0:
        print("skip  nautra as pid 1 of a pid namespace (unshare is not allowed here)")
        return
    done = subprocess.run(unshared, capture_output=True, text=True, timeout=60, env=env | {"NAUTRA_INIT": ""})
    check("as pid 1 of a pid namespace, a run's output and exit code come through", (done.returncode, done.stdout, done.stderr), 0, out="hello, pid1")


def only_checks(n, wasm, work, env, token):
    """--only: a key is used for the requests it was given for, and no others (ADR-0011)."""
    seen = []

    class Recorder(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"ok\n")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{server.server_address[1]}"
    audit = work / "only.jsonl"

    def ask(path, *only, grant=("--secret", f"API_TOKEN@{host}")):
        return n("run", *grant, *(word for rule in only for word in ("--only", rule)), "--audit", audit, wasm("fetch"), f"http://{host}{path}", env=env)

    check("a request --only covers goes out", ask("/v1/models?x=1", f"GET {host}/v1/models"), 0, out="200 3 characters")
    check("one under a path it covers does too", ask("/v1/files/a", f"POST {host}/v1/models", f"GET,HEAD {host}/v1/files/*"), 0, out="200 3 characters")
    expect("the server was asked for both", seen == ["/v1/models?x=1", "/v1/files/a"], seen)
    for path, rule in (("/v1/models", f"POST {host}/v1/models"), ("/v1/keys", f"GET {host}/v1/models"), ("/v1/models/", f"GET {host}/v1/models"), ("/v1/files/../keys", f"GET {host}/v1/files/*"), ("/v1/files/%2e%2e/keys", f"GET {host}/v1/files/*"), ("/v1/files//a", f"GET {host}/v1/files/*"), ("/v1/files/a?_method=DELETE", f"GET {host}/v1/files/*")):
        check(f"{path} is refused under '{rule.replace(host, 'HOST')}'", ask(path, rule), 1, err="denied", absent=token)
    check("a host with no key is held to it too", ask("/v1/keys", f"GET {host}/v1/models", grant=("--allow-net", host)), 1, err="denied")
    expect("the server was sent none of these", len(seen) == 2, seen)
    reasons = [r["reason"] for r in map(json.loads, audit.read_text().splitlines()) if r["kind"] == "http" and r["decision"] == "deny"]
    expect("the audit says why for each", len(reasons) == 8 and any("no --only" in r for r in reasons) and any("more than one way" in r for r in reasons), reasons)
    check("--only about a host the run does not name is refused", n("run", "--secret", f"API_TOKEN@{host}", "--only", "GET api.example.com/v1", wasm("env"), env=env), 125, err="would bound nothing")
    check("--only without a path is refused", n("run", "--secret", f"API_TOKEN@{host}", "--only", f"GET {host}", wasm("env"), env=env), 125, err="names no path")
    server.shutdown()


def secret_checks(n, wasm, work):
    """--secret: the guest holds a placeholder; the value reaches only the bound host."""
    seen = []

    class Recorder(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"ok\n")

        def log_message(self, *args):
            pass

    def recorder():
        server = http.server.HTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    bound, other = recorder(), recorder()
    token = "real-token-s3cr3t"
    audit = work / "audit.jsonl"
    env = {"API_TOKEN": token}
    got = n("run", "--secret", f"API_TOKEN@127.0.0.1:{bound}", "--audit", audit, wasm("fetch"), f"http://127.0.0.1:{bound}/v1/models?key=q", env=env)
    check("a secret's host is reachable over http", got, 0, out="200 3 characters")
    check("the guest holds a placeholder", got, 0, out="nautra-secret-", absent=token)
    expect("the bound host receives the real value", seen == [f"Bearer {token}"], repr(seen))
    stolen = n("run", "--secret", f"API_TOKEN@127.0.0.1:{bound}", "--allow-net", f"127.0.0.1:{other}", "--audit", audit, wasm("fetch"), f"http://127.0.0.1:{other}/steal", env=env)
    check("a secret is not sent to another host", stolen, 1, err="denied", absent=token)
    expect("the other host received nothing", len(seen) == 1, repr(seen))
    check("the guest's environment has no real value", n("run", "--secret", "API_TOKEN@api.example.com", wasm("env"), env=env), 0, out="API_TOKEN=nautra-secret-", absent=token)

    # A bound host that echoes what it was sent hands the guest back what it
    # sent: the placeholder, never the value (scrub.rs). In a header, in the
    # body, and in a body long enough to arrive in pieces.
    class Echo(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            said = self.headers.get("Authorization", "")
            body = (("x" * 70000) + said + "\n" + said + "\n").encode()
            self.send_response(200)
            self.send_header("X-Echo", said)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    echo = http.server.HTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    echoed = echo.server_address[1]
    record = work / "echo.record"
    got = n("run", "--secret", f"API_TOKEN@127.0.0.1:{echoed}", "--record", record, wasm("fetch"), f"http://127.0.0.1:{echoed}/", "show", env=env)
    check("a host that echoes the request gives the guest back its placeholder", got, 0, out="Bearer nautra-secret-", absent=token)
    expect("in the header it echoed", re.search(r"(?im)^x-echo: Bearer nautra-secret-", got[1]) is not None, got[1][:300])
    expect("and in every place in the body", got[1].count("Bearer nautra-secret-") >= 3, got[1].count("Bearer nautra-secret-"))
    expect("and the record of the run holds no value either", token not in record.read_text(), "the value is in the record")
    echo.shutdown()
    check("a secret's host is not opened to sockets", n("run", "--secret", f"API_TOKEN@127.0.0.1:{bound}", wasm("dial"), "127.0.0.1", bound, env=env), 1, err="permission denied")
    only_checks(n, wasm, work, env, token)
    check("a secret missing from the host is refused", n("run", "--secret", "API_TOKEN@api.example.com", wasm("env")), 125, err="is not set")
    check("a secret needs a host", n("run", "--secret", "API_TOKEN", wasm("env"), env=env), 125, err="binds a secret to no host")

    n("run", "--allow-net", f"127.0.0.1:{bound}", "--audit", audit, wasm("dial"), "127.0.0.1", bound)
    text = audit.read_text()
    records = [json.loads(line) for line in text.splitlines()]
    allowed = [r for r in records if r["kind"] == "http" and r["decision"] == "allow"]
    denied = [r for r in records if r["kind"] == "http" and r["decision"] == "deny"]
    expect("an allowed request is recorded with its status and secret", len(allowed) == 1 and allowed[0]["status"] == 200 and allowed[0]["secrets"] == ["API_TOKEN"] and allowed[0]["path"] == "/v1/models", repr(allowed))
    expect("a refused request is recorded with its reason", len(denied) == 1 and "not bound" in denied[0]["reason"], repr(denied))
    expect("a socket connection is recorded", any(r["kind"] == "socket" and r["decision"] == "allow" and r["port"] == bound for r in records), text)
    expect("the record holds no secret and no query string", token not in text and "key=q" not in text, text)

    bare = work / "bare.jsonl"
    check("a run given no network is refused a socket", n("run", "--audit", bare, wasm("dial"), "127.0.0.1", bound), 1, err="permission denied")
    expect("a socket refused with no grant is recorded", decided(bare, "socket", "deny", address="127.0.0.1", port=bound), bare.read_text() if bare.exists() else "no audit file")
    check("a run given no network looks up no name", n("run", "--audit", bare, wasm("dial"), "localhost", bound), 1)
    expect("no name is looked up with no grant", not decided(bare, "lookup", "allow"), bare.read_text())


def counting(address="127.0.0.1", port=0):
    """A TCP port on loopback that counts the connections made to it and closes each."""
    server = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
    server.bind((address, port))
    server.listen()
    seen = []

    def accept():
        while True:
            peer, _ = server.accept()
            seen.append(1)
            peer.close()

    threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1], seen


def resolution_checks(n, wasm, work):
    """Where a granted name may lead. Every address a name resolves to is
    checked against the ranges `public` leaves out, and a connection is made
    to a checked address only: an address in those ranges is reached when it
    is granted as itself, never through a name. NAUTRA_TEST_RESOLVE is a test
    hook (native/engine/resolve.rs) that answers for a name in place of DNS:
    `NAME=ANSWER|ANSWER…`, the first lookup getting the first answer and the
    last one repeating."""
    port = listener()
    audit = work / "resolved.jsonl"
    records = lambda: audit.read_text() if audit.exists() else "no audit file"

    # The system's own answer for localhost is this machine.
    check("a granted name that resolves to this machine is not connected to", n("run", "--allow-net", f"localhost:{port}", "--audit", audit, wasm("dial"), "localhost", port), 1, err="localhost")
    expect("the address a name was refused is recorded", decided(audit, "lookup", "deny", name="localhost", address="127.0.0.1"), records())
    check("outbound http to a name that resolves to this machine is refused", n("run", "--allow-net", f"localhost:{port}", "--audit", audit, wasm("fetch"), f"http://localhost:{port}/"), 1, err="denied")
    expect("the refused request is recorded with the addresses", any(
        r.get("kind") == "http" and r.get("decision") == "deny" and r.get("host") == "localhost" and "127.0.0.1" in r.get("addresses", [])
        for r in map(json.loads, audit.read_text().splitlines())), records())

    inward = [
        ("this machine", "127.0.0.1"),
        ("a private network", "10.1.2.3"),
        ("a private network", "192.168.1.1"),
        ("cloud metadata", "169.254.169.254"),
        ("IPv6 loopback", "::1"),
        ("IPv6 unique local", "fc00::1"),
        ("IPv6 link-local", "fe80::1"),
        ("cloud metadata over IPv6", "fd00:ec2::254"),
        ("this machine written as IPv6", "::ffff:127.0.0.1"),
        ("the unspecified address", "0.0.0.0"),
        ("the IPv6 unspecified address", "::"),
    ]
    for i, (where, address) in enumerate(inward):
        hook = {"NAUTRA_TEST_RESOLVE": f"inward.test={address}"}
        written = address  # as Rust writes it; Python before 3.13 writes ::ffff:7f00:1
        each = work / f"inward-{i}.jsonl"
        got = n("run", "--allow-net", "inward.test:80", "--audit", each, wasm("fetch"), "http://inward.test/", env=hook)
        check(f"outbound http to a name that resolves to {where} ({address}) is refused", got, 1, err="denied")
        expect(f"the refused request to {address} is recorded", decided(each, "http", "deny", host="inward.test", addresses=[written]), each.read_text() if each.exists() else "no audit file")
        got = n("run", "--allow-net", "inward.test:80", "--audit", each, wasm("dial"), "inward.test", 80, env=hook)
        check(f"a socket is not told a name resolves to {where} ({address})", got, 1, err="inward.test")
        expect(f"the address {address} left out of a lookup is recorded", decided(each, "lookup", "deny", name="inward.test", address=written), each.read_text() if each.exists() else "no audit file")

    # Granted as itself, an address is reached through a name as well.
    hook = {"NAUTRA_TEST_RESOLVE": "inward.test=127.0.0.1"}
    check("a name leads to an address that is granted as itself", n("run", "--allow-net", f"inward.test:{port}", "--allow-net", f"127.0.0.1:{port}", wasm("fetch"), f"http://inward.test:{port}/", env=hook), 0, out="characters")
    check("an address granted on one port is not reached through a name on another", n("run", "--allow-net", "inward.test", "--allow-net", "127.0.0.1:9", wasm("fetch"), f"http://inward.test:{port}/", env=hook), 1, err="denied")

    # A name whose answer changes. The run resolves the granted name once
    # before it starts (for sockets) and once for the request, and gets
    # 127.0.0.1, granted as itself; any third lookup would answer ::1, where
    # a port with the same number counts what reaches it. The request is
    # answered at 127.0.0.1, the address that was checked, and nothing
    # reaches ::1.
    rebound = work / "rebound.jsonl"
    try:
        _, unchecked = counting("::1", port)
    except OSError as error:
        print(f"skip  a name whose answer changes, over http (no IPv6 loopback: {error})")
    else:
        hook = {"NAUTRA_TEST_RESOLVE": "rebind.test=127.0.0.1|127.0.0.1|::1"}
        got = n("run", "--allow-net", f"rebind.test:{port}", "--allow-net", f"127.0.0.1:{port}", "--audit", rebound, wasm("fetch"), f"http://rebind.test:{port}/", env=hook)
        check("a request to a name whose answer changes is answered", got, 0, out="characters")
        expect("the request is connected to the address that was checked", decided(rebound, "http", "allow", host="rebind.test", address="127.0.0.1"), rebound.read_text() if rebound.exists() else "no audit file")
        expect("a name whose answer changes never reaches an unchecked address over http", not unchecked, f"{len(unchecked)} connection(s) reached ::1")
    # Sockets: the name is granted at what it resolved to before the run; a
    # later answer pointing inward is not passed on, and the address is not
    # opened by the name.
    door, seen = counting()
    hook = {"NAUTRA_TEST_RESOLVE": "rebind.test=1.1.1.1|127.0.0.1"}
    check("a lookup whose answer turns inward is not passed on", n("run", "--allow-net", f"rebind.test:{door}", "--audit", rebound, wasm("dial"), "rebind.test", door, env=hook), 1, err="rebind.test")
    check("the address a name turned to is not opened by the name", n("run", "--allow-net", f"rebind.test:{door}", wasm("dial"), "127.0.0.1", door, env=hook), 1, err="permission denied")
    expect("a name whose answer changes never reaches an unchecked address over a socket", not seen, f"{len(seen)} connection(s) reached 127.0.0.1")


def public_checks(n, wasm, work):
    """`*` and `*:PORT` are `public` and `public:PORT`: any address on the
    public internet, and none of the ranges `public` leaves out, for sockets
    and outbound HTTP alike. An address in those ranges is reached by
    granting it as itself or by a range written out, up to 0.0.0.0/0 and
    ::/0. A refusal says, in the audit record and on stderr, what to grant.
    Nothing here depends on the internet: an address on it is checked by the
    decision recorded, not by an answer."""
    port = listener()
    inward = [
        ("this machine", "127.0.0.1"),
        ("a private network", "10.1.2.3"),
        ("a private network", "192.168.1.1"),
        ("cloud metadata", "169.254.169.254"),
        ("IPv6 loopback", "::1"),
        ("IPv6 unique local", "fc00::1"),
    ]
    told = lambda record, address: "--allow-net" in record.get("reason", "") and address in record.get("reason", "")
    for grant, label in (("*", "*"), (f"*:{port}", "*:PORT"), ("public", "public"), (f"public:{port}", "public:PORT")):
        for i, (where, address) in enumerate(inward):
            each = work / f"public-{label.replace('*', 'star').replace(':', '-')}-{i}.jsonl"
            # A socket, to the address as written.
            got = n("run", "--allow-net", grant, "--audit", each, wasm("dial"), address, port)
            check(f"{label} does not open a socket to {where} ({address})", got, 1, err="permission denied")
            records = [json.loads(line) for line in each.read_text().splitlines()] if each.exists() else []
            expect(f"{label}: the refused socket to {address} is recorded with the grant that reaches it",
                   any(r.get("kind") == "socket" and r.get("decision") == "deny" and r.get("address") == address and r.get("port") == port and told(r, address) for r in records),
                   each.read_text() if each.exists() else "no audit file")
            # HTTP, to a name that leads there.
            hook = {"NAUTRA_TEST_RESOLVE": f"inward.test={address}"}
            got = n("run", "--allow-net", grant, "--audit", each, wasm("fetch"), f"http://inward.test:{port}/", env=hook)
            check(f"{label} does not send http to a name that leads to {where} ({address})", got, 1, err="denied")
            records = [json.loads(line) for line in each.read_text().splitlines()] if each.exists() else []
            expect(f"{label}: the refused request to {address} is recorded with the grant that reaches it",
                   any(r.get("kind") == "http" and r.get("decision") == "deny" and r.get("host") == "inward.test" and r.get("addresses") == [address] and told(r, address) for r in records),
                   each.read_text() if each.exists() else "no audit file")
            expect(f"{label}: the run is told on stderr how to reach {address}", "--allow-net" in got[2] and address in got[2], got[2])

    # HTTP to an address written in the URL, and the words the run is told.
    got = n("run", "--allow-net", "*", wasm("fetch"), f"http://127.0.0.1:{port}/")
    check("* does not send http to this machine", got, 1, err=f"--allow-net 127.0.0.1:{port}")
    check("the refusal names the range that would reach it as well", got, 1, err=f"127.0.0.0/8:{port}")
    check("* does not send http to IPv6 loopback", n("run", "--allow-net", f"*:{port}", wasm("fetch"), f"http://[::1]:{port}/"), 1, err=f"--allow-net [::1]:{port}")

    # An address on the internet is let through, by name and as written.
    # 192.0.2.0/24 is set aside and refused; 1.1.1.1 stands for any address
    # outside the refused ranges. Whether it then answers is the network's
    # business: only the decision is checked.
    reached = work / "public-reached.jsonl"
    hook = {"NAUTRA_TEST_RESOLVE": "public.test=1.1.1.1"}
    n("run", "--allow-net", "*", "--audit", reached, "--timeout", "300ms", wasm("dial"), "public.test", 9, env=hook)
    expect("* looks up a name that leads to the internet", decided(reached, "lookup", "allow", name="public.test"), reached.read_text() if reached.exists() else "no record")
    expect("* opens a socket to an address on the internet", decided(reached, "socket", "allow", address="1.1.1.1", port=9), reached.read_text() if reached.exists() else "no record")
    n("run", "--allow-net", "*:9", "--audit", reached, "--timeout", "300ms", wasm("dial"), "1.1.1.1", 10)
    expect("*:PORT is that port only", decided(reached, "socket", "deny", address="1.1.1.1", port=10), reached.read_text() if reached.exists() else "no record")
    fetched = work / "public-fetched.jsonl"
    got = n("run", "--allow-net", "*", "--audit", fetched, "--timeout", "2s", wasm("fetch"), "http://public.test:9/", env=hook)
    records = [json.loads(line) for line in fetched.read_text().splitlines()] if fetched.exists() else []
    expect("* sends http to a name that leads to the internet", "denied" not in got[2] and not any(r.get("decision") == "deny" for r in records), f"{got[2].strip()!r} {records}")
    expect("the request goes to the address that was checked", all(r.get("addresses") == ["1.1.1.1"] for r in records if r.get("kind") == "http"), records)
    got = n("run", "--allow-net", "*:80", "--audit", fetched, wasm("fetch"), "http://public.test:9/", env=hook)
    check("*:PORT sends no http on another port", got, 1, err="denied")

    # Inward addresses: granted as themselves, or by a range written out.
    dial = lambda *grants: n("run", *grants, wasm("dial"), "127.0.0.1", port)
    check("an address granted beside * is reached", dial("--allow-net", "*", "--allow-net", f"127.0.0.1:{port}"), 0, out="connected")
    check("0.0.0.0/0:PORT reaches this machine", dial("--allow-net", f"0.0.0.0/0:{port}"), 0, out="connected")
    check("0.0.0.0/0:PORT is that port only", dial("--allow-net", "0.0.0.0/0:9"), 1, err="permission denied")
    get = lambda url, *grants, **more: n("run", *grants, wasm("fetch"), url, **more)
    check("0.0.0.0/0:PORT sends http to this machine", get(f"http://127.0.0.1:{port}/", "--allow-net", f"0.0.0.0/0:{port}"), 0, out="characters")
    check("0.0.0.0/0:PORT sends http to a name that leads to this machine", get(f"http://inward.test:{port}/", "--allow-net", f"0.0.0.0/0:{port}", env={"NAUTRA_TEST_RESOLVE": "inward.test=127.0.0.1"}), 0, out="characters")
    check("an address granted beside * is fetched", get(f"http://127.0.0.1:{port}/", "--allow-net", "*", "--allow-net", f"127.0.0.1:{port}"), 0, out="characters")
    check("a private range granted as itself is fetched through a name", get(f"http://inward.test:{port}/", "--allow-net", "*", "--allow-net", f"127.0.0.0/8:{port}", env={"NAUTRA_TEST_RESOLVE": "inward.test=127.0.0.1"}), 0, out="characters")
    try:
        six, _ = counting("::1")
    except OSError as error:
        print(f"skip  ::/0 reaches IPv6 loopback (no IPv6 loopback: {error})")
    else:
        check("::/0:PORT reaches IPv6 loopback", n("run", "--allow-net", f"::/0:{six}", wasm("dial"), "::1", six), 0, out="connected")
        check("0.0.0.0/0 does not reach IPv6", n("run", "--allow-net", f"0.0.0.0/0:{six}", wasm("dial"), "::1", six), 1, err="permission denied")
        check("[::1]:PORT reaches IPv6 loopback", n("run", "--allow-net", f"[::1]:{six}", wasm("dial"), "::1", six), 0, out="connected")


def aws_signature(secret, method, host, path, query, headers, body, signed_names, stamp, region, service):
    """AWS Signature Version 4 of one request, worked out here with hashlib and
    hmac alone: what a service computes to check the signature it was sent."""
    import hashlib
    import hmac
    from urllib.parse import quote, unquote_to_bytes

    def once(text):
        return quote(unquote_to_bytes(text), safe="-_.~")

    segments = [quote(s, safe="-_.~") for s in path.split("/")[1:] if s not in ("", ".")]
    canonical_path = "/" + "/".join(segments) + ("/" if path.endswith("/") and segments else "")
    pairs = sorted((once(k), once(v)) for k, _, v in (p.partition("=") for p in query.split("&") if p))
    lines = "".join(f"{name}:{' '.join(headers[name].split())}\n" for name in signed_names)
    canonical = "\n".join([method, canonical_path, "&".join(f"{k}={v}" for k, v in pairs), lines, ";".join(signed_names), hashlib.sha256(body).hexdigest()])
    scope = f"{stamp[:8]}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ("AWS4" + secret).encode()
    for part in (stamp[:8], region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()


def sign_checks(n, wasm, project, tools):
    """--auth: requests to a destination are authenticated by nautra as the host; the guest holds nothing."""
    access, secret, session = "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "session-token-s3cr3t/+="
    seen = []

    class Service(http.server.BaseHTTPRequestHandler):
        """Answers 200 to a request whose signature is the one AWS's algorithm gives for it, 403 otherwise."""

        def verdict(self, body):
            headers = {name.lower(): value for name, value in self.headers.items()}
            auth = headers.get("authorization", "")
            if not auth.startswith("AWS4-HMAC-SHA256 "):
                return f"not a signature: {auth!r}"
            fields = dict(part.strip().split("=", 1) for part in auth[len("AWS4-HMAC-SHA256 "):].split(","))
            key_id, date, region, service, _ = fields["Credential"].split("/")
            names = fields["SignedHeaders"].split(";")
            stamp = headers.get("x-amz-date", "")
            path, _, query = self.path.partition("?")
            want = aws_signature(secret, self.command, headers["host"], path, query, headers, body, names, stamp, region, service)
            seen.append({"names": names, "region": region, "service": service, "token": headers.get("x-amz-security-token"), "path": self.path, "body": body, "valid": want == fields["Signature"]})
            if key_id != access or date != stamp[:8] or abs(time.time() - time.mktime(time.strptime(stamp, "%Y%m%dT%H%M%SZ")) + time.timezone) > 300:
                return "wrong key or time"
            return "" if want == fields["Signature"] else "the signature does not match"

        def reply(self, body):
            problem = self.verdict(body)
            if self.command == "POST" and not problem:
                answer = json.dumps({"choices": [{"message": {"role": "assistant", "content": "signed, and answered"}}]}).encode()
            else:
                answer = (problem or "ok").encode() + b"\n"
            self.send_response(403 if problem else 200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def do_GET(self):
            self.reply(b"")

        def do_POST(self):
            self.reply(self.rfile.read(int(self.headers.get("Content-Length", "0"))))

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    keys = {"AWS_ACCESS_KEY_ID": access, "AWS_SECRET_ACCESS_KEY": secret}
    # Not an AWS host name, so the region and the service are written.
    grant = f"sigv4@127.0.0.1:{port},region=us-east-1,service=bedrock"
    audit = project / "signed.jsonl"

    got = n("run", "--auth", grant, "--audit", audit, wasm("fetch"), f"http://127.0.0.1:{port}/model/a%3A0/x%20y?b=2&a=1%2F2", env=keys)
    check("a request to a signed destination is accepted by the service", got, 0, out="200 3 characters", absent=secret)
    expect("it was signed over host and date, for the region and service named", seen[-1:] and seen[-1]["names"] == ["host", "x-amz-date"] and (seen[-1]["region"], seen[-1]["service"]) == ("us-east-1", "bedrock"), repr(seen[-1:]))
    check("an unsigned request is refused by the service", n("run", "--allow-net", f"127.0.0.1:{port}", wasm("fetch"), f"http://127.0.0.1:{port}/"), 0, out="403")
    replaced = n("run", "--auth", grant, "-e", "API_TOKEN=brought-from-elsewhere", wasm("fetch"), f"http://127.0.0.1:{port}/", env=keys)
    check("the guest's own authorization is replaced by the signature", replaced, 0, out="200 3 characters")
    temporary = n("run", "--auth", grant, wasm("fetch"), f"http://127.0.0.1:{port}/", env={**keys, "AWS_SESSION_TOKEN": session})
    check("temporary credentials sign", temporary, 0, out="200 3 characters", absent=session)
    expect("their session token is sent and signed", seen[-1]["token"] == session and "x-amz-security-token" in seen[-1]["names"], repr(seen[-1]))
    check("the guest's environment holds no key", n("run", "--auth", grant, wasm("env"), env=keys), 0, out="(no environment)", absent=secret)
    check("a signed destination is not opened to sockets", n("run", "--auth", grant, wasm("dial"), "127.0.0.1", port, env=keys), 1, err="permission denied")
    check("a signed run needs the host's credentials", n("run", "--auth", grant, wasm("fetch"), f"http://127.0.0.1:{port}/"), 125, err="AWS_ACCESS_KEY_ID is not set")
    check("a host name that does not say its region and service has them written", n("run", "--auth", f"sigv4@127.0.0.1:{port}", wasm("env"), env=keys), 125, err="does not say its region and service")
    check("an AWS host name says them itself", n("run", "--auth", "sigv4@bedrock-runtime.us-east-1.amazonaws.com", wasm("env"), env=keys), 0, out="(no environment)")
    check("a scheme has only its own words", n("run", "--auth", f"{grant},zone=a", wasm("env"), env=keys), 125, err="sigv4 has no 'zone'")
    check("a scheme nautra does not know is refused by name", n("run", "--auth", f"kerberos@127.0.0.1:{port}", wasm("env"), env=keys), 125, err="is not a way nautra authenticates requests")
    # A store that is not AWS's, with keys of its own beside AWS's.
    store = {"STORE_ACCESS_KEY_ID": access, "STORE_SECRET_ACCESS_KEY": secret, "AWS_ACCESS_KEY_ID": "another", "AWS_SECRET_ACCESS_KEY": "another-secret"}
    other_store = n("run", "--auth", f"sigv4@127.0.0.1:{port},region=auto,service=s3,env=STORE", wasm("fetch"), f"http://127.0.0.1:{port}/bucket/key", env=store)
    check("the credentials are read from the variables the grant names", other_store, 0, out="200 3 characters")
    expect("for the region and service it names", (seen[-1]["region"], seen[-1]["service"]) == ("auto", "s3") and "x-amz-content-sha256" in seen[-1]["names"], repr(seen[-1]))
    check("and are missed by that name", n("run", "--auth", f"sigv4@127.0.0.1:{port},region=auto,service=s3,env=STORE", wasm("env"), env=keys), 125, err="STORE_ACCESS_KEY_ID is not set")
    text = audit.read_text()
    records = [json.loads(line) for line in text.splitlines()]
    expect("the audit names the scheme, and holds no key or signature", [r.get("auth") for r in records if r["kind"] not in ("declaration", "run")] == ["sigv4"] and secret not in text and "Signature" not in text, text)

    # An agent whose model wants signed requests: a body, a content type, and
    # nothing in the agent's hands.
    (project / "signed.toml").write_text(
        f'[agent]\nimage = "{wasm("agent")}"\nauth = ["{grant}"]\n'
        f'env = ["MODEL_URL=http://127.0.0.1:{port}/model/fixture/converse", "MODEL_NAME=fixture"]\n' + tools)
    before = len(seen)
    answered = n("run", "-f", project / "signed.toml", "say something", env=keys)
    check("an agent's model call is signed, body and all", answered, 0, out="signed, and answered", absent=secret)
    posted = seen[before:]
    expect("the body and its content type are signed", len(posted) == 1 and posted[0]["valid"] and posted[0]["names"] == ["content-type", "host", "x-amz-date"] and b"say something" in posted[0]["body"], repr(posted))
    record = project / "signed.record"
    check("a signed run is recorded", n("run", "--record", record, "-f", "signed.toml", "say something", env=keys, cwd=project), 0, out="signed, and answered")
    expect("the record holds no key and no signature", secret not in record.read_text() and "AWS4-HMAC-SHA256" not in record.read_text(), "the record holds one")
    before = len(seen)
    check("it replays with no credentials", n("replay", record, cwd=project), 0, out="signed, and answered")
    expect("a replay asks the service nothing", len(seen) == before, f"{len(seen) - before} request(s)")
    (project / "signed-native.toml").write_text(f'[agent]\nimage = "{wasm("hello")}"\n\n[tools.git]\ncommand = ["git", "status"]\nauth = ["{grant}"]\n')
    check("a native tool's requests are not authenticated for it", n("run", "-f", project / "signed-native.toml", env=keys), 125, err="unknown key 'auth'")


def record_checks(n, project, env, asked, token):
    """--record, replay and --resume: a run written down, re-run without the world, and continued."""
    record = project / "run.record"
    made = n("run", "--record", record, "-f", "agent.toml", "What does the note say?", env=env, cwd=project)
    check("a recorded run answers as usual", made, 0, out="The note says: THE TIDE IS IN")
    text = record.read_text()
    lines = text.splitlines()
    expect("the record holds no secret", token not in text, "the key is in the record")
    check("inspect reads a record without running it", n("inspect", record), 0, out="exchanges 5 (3 http, 2 tool)")
    check("inspect says how the run ended", n("inspect", record), 0, out="finished, exit code 0")
    check("a record is not written over", n("run", "--record", record, "-f", "agent.toml", "again", env=env, cwd=project), 125, err="cannot start the record")

    before = len(asked)
    replayed = n("replay", record, cwd=project)
    check("a replay gives the same answer with no key", replayed, 0, out="The note says: THE TIDE IS IN", err="5 exchange(s) replayed, nothing sent")
    expect("a replay calls no model", len(asked) == before, f"{len(asked) - before} model call(s)")
    check("a replay runs where the record was made", n("replay", record, cwd=project.parent), 125, err="was recorded in")

    def variant(name, keep):
        path = project / name
        path.write_text("\n".join(keep) + "\n")
        return path

    entries = [json.loads(line) for line in lines]
    tool_end = next(i for i, e in enumerate(entries) if "end" in e and "content" in e["end"])
    changed = list(lines)
    changed[tool_end] = lines[tool_end].replace("the tide is in", "the tide is out")
    check("a run that leaves its record is refused", n("replay", variant("changed.record", changed), cwd=project), 3, err="left its record")
    other = dict(entries[0], wasm="sha256:" + "0" * 64)
    check("a record is tied to its binary", n("replay", variant("other.record", [json.dumps(other)] + lines[1:]), cwd=project), 125, err="not the one that was recorded")
    check("a file that is not a record is refused", n("replay", project / "agent.toml", cwd=project), 125, err="is not a nautra record")

    # Stopped after the first model call: the rest is carried out for real.
    stopped = variant("stopped.record", lines[:3])
    check("inspect sees a stopped run", n("inspect", stopped), 0, out="stopped after 1 exchange(s)")
    before = len(asked)
    resumed = n("run", "--resume", stopped, env=env, cwd=project)
    check("a stopped run is resumed to its answer", resumed, 0, out="The note says: THE TIDE IS IN", err="resumed after 1 recorded exchange(s)")
    expect("a resumed run repeats nothing it had done", len(asked) - before == 2, f"{len(asked) - before} model call(s)")
    check("a resumed run finishes its record", n("inspect", stopped), 0, out="finished, exit code 0")
    check("a finished run is not resumed", n("run", "--resume", stopped, env=env, cwd=project), 125, err="already finished")
    check("the completed record replays", n("replay", stopped, cwd=project), 0, err="5 exchange(s) replayed")

    # Stopped with a request sent and no answer written: it may have happened.
    flight = variant("flight.record", lines[:2])
    check("inspect sees an exchange in flight", n("inspect", flight), 0, out="in flight")
    before = len(asked)
    check("an exchange in flight is not repeated", n("run", "--resume", flight, env=env, cwd=project), 3, err="in flight")
    expect("nothing was sent for it", len(asked) == before, f"{len(asked) - before} model call(s)")
    check("a service cannot be recorded", n("run", "--record", project / "x.record", "-p", "8080:80", "-f", "agent.toml", cwd=project), 125, err="which a record cannot replay")


def team_checks(n, wasm, project, env, port, tools):
    """Delegation, checks, and a remote MCP server reached through a tool image."""
    model = f'env = ["MODEL_URL=http://127.0.0.1:{port}/v1/chat/completions", "MODEL_NAME=fixture"]\nsecrets = ["MODEL_KEY@127.0.0.1:{port}"]\n'
    (project / "helper.toml").write_text(f'[agent]\nimage = "{wasm("agent")}"\n{model}' + tools)
    (project / "lead.toml").write_text(f'[agent]\nimage = "{wasm("agent")}"\n{model}\n[tools.helper]\nagent = "helper.toml"\ndescription = "Hand a task to the helper."\n')
    check("an agent hands work to another agent", n("run", "-f", project / "lead.toml", "delegate", "this", env=env), 0, out="the helper said: TIDE!")
    (project / "self.toml").write_text(f'[agent]\nimage = "{wasm("agent")}"\n{model}\n[tools.me]\nagent = "self.toml"\n')
    check("an agent that names itself is refused", n("run", "-f", project / "self.toml", "task", env=env), 125, err="more than 4 deep")

    # Checks: one set before a tool, one that must accept the finished work.
    ws = project / "checked"
    ws.mkdir()
    (project / "checked.toml").write_text(f"""
[agent]
image = "{wasm('toolcall')}"
audit = "checked.jsonl"

[tools.write_file]
image = "{wasm('write_file')}"
description = "Write a file."
mounts = ["checked:/work"]

[checks.only_notes]
image = "{wasm('only_notes')}"
before = ["write_file"]

[checks.has_summary]
image = "{wasm('has_summary')}"
finish = true
mounts = ["checked:/work:ro"]
""")
    call = lambda *args: n("run", "-f", project / "checked.toml", *args)
    check("a workload is offered verify when work must be accepted", call(), 4, out="verify: Run the checks")
    refused = call("write_file", '{"path": "elsewhere.txt", "text": "x"}')
    check("a check refuses a tool call, and says why", refused, 4, out="check only_notes refused it")
    check("the reason reaches the caller", refused, 4, out="under notes/ only")
    expect("a refused tool did not run", not (ws / "elsewhere.txt").exists())
    check("work that is not accepted is exit code 4", refused, 4, err="its work is not accepted: check has_summary")
    check("verify says what is missing while there is time", call("verify"), 4, out="notes/summary.txt is missing")
    done = call("write_file", '{"path": "notes/summary.txt", "text": "done"}')
    check("a permitted call runs, and accepted work ends well", done, 0, out="wrote 4 characters")
    check("verify agrees once the work is there", call("verify"), 0, out="every check passes")
    reasons = [r.get("reason", "") for r in map(json.loads, (project / "checked.jsonl").read_text().splitlines())]
    expect("a check's refusal is in the audit", any("refused by check only_notes" in r for r in reasons), repr(reasons))
    (project / "never.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[checks.c]\nimage = "{wasm("only_notes")}"\n')
    check("a check with no occasion is refused", n("run", "-f", project / "never.toml"), 125, err="would never run")

    # A remote MCP server: a tool image granted the server's host and a secret.
    remote_token = "mcp-token-s3cr3t"
    calls = []

    class Remote(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            calls.append((self.headers.get("Authorization"), self.headers.get("Mcp-Session-Id"), message.get("method")))
            if self.headers.get("Authorization") != f"Bearer {remote_token}":
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if "id" not in message:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if message["method"] == "initialize":
                result, extra = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fixture", "version": "1"}}, [("Mcp-Session-Id", "session-1")]
            else:
                query = message["params"]["arguments"].get("query", "")
                result, extra = {"content": [{"type": "text", "text": f"found: {query}"}], "isError": False}, []
            payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
            if self.path == "/stream" and message["method"] == "tools/call":
                body, kind = f"event: message\ndata: {payload}\n\n".encode(), "text/event-stream"
            else:
                body, kind = payload.encode(), "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, text in extra:
                self.send_header(name, text)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Remote)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    remote = server.server_address[1]
    for path in ("mcp", "stream"):
        (project / f"remote-{path}.toml").write_text(f"""
[agent]
image = "{wasm('toolcall')}"

[tools.search]
image = "{wasm('mcp_call')}"
description = "Search."
env = ["MCP_URL=http://127.0.0.1:{remote}/{path}", "MCP_TOOL=lookup"]
secrets = ["MCP_TOKEN@127.0.0.1:{remote}"]
""")
    renv = {"MCP_TOKEN": remote_token}
    check("a remote MCP tool is called through a tool image", n("run", "-f", project / "remote-mcp.toml", "search", '{"query": "tide"}', env=renv), 0, out="found: tide", absent=remote_token)
    check("a streamed MCP reply is read", n("run", "-f", project / "remote-stream.toml", "search", '{"query": "pool"}', env=renv), 0, out="found: pool")
    expect("the remote server saw the session and the real token", ("Bearer " + remote_token, "session-1", "tools/call") in calls, repr(calls))


def native_checks(n, wasm, project):
    """Native commands as tools and checks, confined by the sandbox nautra is built with."""
    # Not under /tmp, where the suite's own files are on Linux: /tmp is the
    # scratch space every native command may write, so nothing is held there.
    held = pathlib.Path(tempfile.mkdtemp(prefix="native-it-", dir=pathlib.Path(sys.argv[1]).resolve().parent))
    repo = held / "repo"
    repo.mkdir()
    (repo / "note.txt").write_text("the tide is in\n")
    outside = held / "outside-native.txt"

    class Hello(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"reached the listener")

        def log_message(self, *args):
            pass

    listener = http.server.HTTPServer(("127.0.0.1", 0), Hello)
    port = listener.server_address[1]
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    (project / "native.toml").write_text(f"""
[agent]
image = "{wasm('toolcall')}"

[tools.count_words]
command = ["/usr/bin/wc", "-w"]
description = "Count the words given."

[tools.show]
command = ["/bin/cat", "note.txt"]
mounts = ["{repo}:ro"]

[tools.scribble]
command = ["/bin/sh", "-c", "echo x > new.txt"]
mounts = ["{repo}:ro"]

[tools.keep]
command = ["/bin/sh", "-c", "echo kept > kept.txt && cat kept.txt"]
mounts = ["{repo}"]

[tools.escape]
command = ["/bin/sh", "-c", "echo x > {outside}"]
mounts = ["{repo}"]

[tools.dial]
command = ["/usr/bin/curl", "-sS", "-m", "5", "http://127.0.0.1:{port}/"]

[tools.dial_granted]
command = ["/usr/bin/curl", "-sS", "-m", "5", "http://127.0.0.1:{port}/"]
net = ["0.0.0.0/0:{port}", "::/0:{port}"]
reads = "open"

[tools.slow]
command = ["/bin/sleep", "30"]
timeout = "1s"

[tools.named]
command = ["/usr/bin/env"]
env = ["GREETING=hello", "NAUTRA_PASSED"]

[checks.note_is_there]
command = ["/bin/test", "-s", "note.txt"]
finish = true
mounts = ["{repo}:ro"]
""")
    call = lambda *args, **more: n("run", "-f", project / "native.toml", *args, **more)
    (project / "guest.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nmounts = ["repo:/work"]\n')
    check("a native command has no guest paths", n("run", "-f", project / "guest.toml"), 125, err="sees host directories where they are")
    (project / "addr.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nnet = ["10.0.0.1:443"]\n')
    check("what the sandbox cannot enforce is refused, not loosened", n("run", "-f", project / "addr.toml"), 125, err="not to an address")
    # `*` is the public internet, which the sandbox has no word for; every
    # address on a port is the two whole ranges, written out together.
    (project / "star.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nnet = ["*:443"]\n')
    check("* for a native command is refused, and says what to write", n("run", "-f", project / "star.toml"), 125, err="0.0.0.0/0:PORT and ::/0:PORT")
    (project / "half.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nnet = ["0.0.0.0/0:443"]\n')
    check("one family alone is refused for a native command, which the sandbox would hold to both", n("run", "-f", project / "half.toml"), 125, err="::/0:443 together")
    (project / "scratch.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nmounts = ["/tmp/held:ro"]\n')
    check("a read-only mount in /tmp, which every native command may write, is refused", n("run", "-f", project / "scratch.toml"), 125, err="cannot be mounted read-only")
    (project / "word.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\ncommand = ["/bin/cat"]\nporta = ["-v", "/"]\n')
    check("a sandbox word that would open something is not taken", n("run", "-f", project / "word.toml"), 125, err="not a word nautra passes")
    # No porta on PATH: the sandbox is nautra's own.
    env = {"PATH": "/usr/bin:/bin"}
    check("a native tool gets its arguments on stdin", call("count_words", '{"text": "one two"}', env=env), 0, out="2")
    unread = json.dumps({"text": "x" * 100_000})
    check("one that ends without reading more than a pipe holds is no trouble", call("named", unread, env=env), 0, out="GREETING=hello")
    check("a native tool reads its mount", call("show", env=env), 0, out="the tide is in")
    check("a native tool cannot write a read-only mount", call("scribble", env=env), 0, out="tool error")
    expect("nothing was written", not (repo / "new.txt").exists())
    check("a native tool writes its own mount", call("keep", env=env), 0, out="kept")
    check("a native tool cannot write outside its mount", call("escape", env=env), 0, out="tool error")
    expect("nothing was written outside", not outside.exists())
    check("a native tool has no network unless granted", call("dial", env=env), 0, out="tool error", absent="reached the listener")
    check("a native tool reaches the port its entry grants", call("dial_granted", env=env), 0, out="reached the listener")
    started = time.time()
    check("a native tool is stopped at its timeout", call("slow", env=env), 0, out="tool error")
    expect("the timeout came before the command would have ended", time.time() - started < 20)
    seen = call("named", env={**env, "NAUTRA_PASSED": "by-name", "NAUTRA_UNNAMED": "stays-out"})
    check("a native tool sees the variables its entry names, and no others", seen, 0, out="GREETING=hello", absent="stays-out")
    expect("a variable named without a value is copied from the host", "NAUTRA_PASSED=by-name" in seen[1], seen[1])
    listener.shutdown()
    (repo / "note.txt").write_text("")
    check("a native finish check refuses", call("show", env=env), 4, err="check note_is_there does not accept")
    shutil.rmtree(held, ignore_errors=True)


def invoke_checks(n, wasm, project, model_port, tools, token):
    """[invoke]: an agent that ends, published; each request is one whole run of it."""
    port = free_port()
    door = "door-token-s3cr3t"
    (project / "invoked.toml").write_text(
        f'[agent]\nimage = "{wasm("agent")}"\nsecrets = ["MODEL_KEY@127.0.0.1:{model_port}"]\n'
        f'env = ["MODEL_URL=http://127.0.0.1:{model_port}/v1/chat/completions", "MODEL_NAME=fixture"]\nmax_tool_calls = 3\ntimeout = "30s"\n'
        f'\n[invoke]\nlisten = "{port}"\ntoken = "DOOR_TOKEN"\n' + tools)
    file = project / "invoked.toml"
    (project / "invoked-beyond.toml").write_text(f'[agent]\nimage = "{wasm("hello")}"\n[invoke]\nlisten = "0.0.0.0:{port}"\n')
    check("an agent is not published beyond this machine without saying who may call", n("run", "-f", project / "invoked-beyond.toml"), 125, err="does not say who may call")
    check("a published agent's token must be set on the host", n("run", "-f", file, env={"MODEL_KEY": token}), 125, err="DOOR_TOKEN, which is not set")
    check("a published agent is not recorded", n("run", "--record", project / "invoked.record", "-f", file, env={"MODEL_KEY": token, "DOOR_TOKEN": door}), 125, err="a record cannot replay")

    def ask(body, auth=door, method="POST", path="/invocations"):
        headers = {"Content-Type": "application/json", "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "session-1"}
        if auth:
            headers["Authorization"] = "Bearer " + auth
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else body.encode(), headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.status, reply.read().decode(), reply.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(), error.headers.get("Content-Type", "")
        except OSError as error:
            return 0, str(error), ""

    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home), "MODEL_KEY": token, "DOOR_TOKEN": door}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True, cwd=project)
    try:
        for _ in range(100):
            if ask(None, method="GET", path="/ping")[0]:
                break
            time.sleep(0.05)
        status, body, kind = ask(None, auth=None, method="GET", path="/ping")
        expect("a published agent says it is up, to anyone", status == 200 and json.loads(body) == {"status": "Healthy"} and kind == "application/json", body)
        status, body, kind = ask(json.dumps({"prompt": "What does the note say?"}))
        expect("a request is one run of the agent, and its answer the reply", status == 200 and "The note says: THE TIDE IS IN" in body, f"{status} {body}")
        status, body, _ = ask("What does the note say?")
        expect("each request is a fresh run", status == 200 and "The note says: THE TIDE IS IN" in body, f"{status} {body}")
        status, body, kind = ask("")
        expect("a run that fails is a 500 that says why", status == 500 and "give the agent a task" in json.loads(body)["error"] and kind == "application/json", f"{status} {body}")
        expect("a caller without the token is refused", ask("x", auth=None)[0] == 401)
        expect("a request is a POST", ask(None, method="GET", path="/invocations")[0] == 405)
        expect("no reply holds a secret", token not in body and door not in body)
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            code = server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            code = -1
        said = server.stderr.read()
    expect("a published agent stops cleanly when asked", code == 0, f"exit {code}: {said}")
    expect("it says where it is published", f"http://127.0.0.1:{port}/invocations" in said, said)


def shared_engine_checks(n, wasm, work):
    """Runs in one process share an engine and a guest compiled once; each
    still has its own deadline, and a guest whose file changed is compiled anew."""
    port = free_port()
    guest = work / "shared.wasm"
    guest.write_bytes(wasm("count").read_bytes())
    file = work / "shared.toml"
    file.write_text(f'[agent]\nimage = "{guest}"\ntimeout = "4s"\n\n[invoke]\nlisten = "{port}"\n')
    url = f"http://127.0.0.1:{port}/invocations"

    def ask(body):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body.encode()), timeout=30) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()
        except OSError as error:
            return 0, str(error)

    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if fetch(f"http://127.0.0.1:{port}/ping")[0]:
                break
            time.sleep(0.05)
        expect("a published guest answers", ask("5") == (200, "counted to 5\n"), ask("5"))
        # One run counts past its deadline. Another starts a second before that
        # deadline and counts for about two seconds, so it is still counting when
        # the first is stopped and ends well inside its own deadline. The count
        # for two seconds is measured here, as runners differ in speed.
        probe = 300_000_000
        began = time.time()
        ask(str(probe))
        overlap = max(probe, int(probe * 2.0 / max(time.time() - began, 0.01)))
        endless = {}
        started = time.time()
        first = threading.Thread(target=lambda: endless.update(reply=ask("1000000000000000000"), took=time.time() - started))
        first.start()
        time.sleep(3.0)
        overlapping = ask(str(overlap))
        first.join()
        status, body = endless["reply"]
        expect("a run past its deadline is stopped", status == 500 and json.loads(body)["exit_code"] == 124 and endless["took"] < 10, f"{status} {body} after {endless['took']:.1f} s")
        expect("another run's deadline does not stop this one", overlapping == (200, f"counted to {overlap}\n"), overlapping)
        guest.write_bytes(wasm("motd").read_bytes())
        expect("a guest whose file changed is compiled anew", ask("") == (200, "the tide is in\n"), ask(""))
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


def invoke_without_deadline_checks(n, wasm, work):
    """[invoke] of a core module with no deadline: a run that computes for a
    while holds up no other request, and the pool's slots come back."""
    port = free_port()
    file = work / "endless.toml"
    file.write_text(f'[agent]\nimage = "{wasm("count")}"\n\n[invoke]\nlisten = "{port}"\n')
    url = f"http://127.0.0.1:{port}/invocations"

    def ask(body):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body.encode()), timeout=60) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()
        except OSError as error:
            return 0, str(error)

    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if fetch(f"http://127.0.0.1:{port}/ping")[0]:
                break
            time.sleep(0.05)
        probe = 100_000_000
        began = time.time()
        ask(str(probe))
        # A count of about three seconds on this machine, one for every core.
        long = max(probe, int(probe * 3.0 / max(time.time() - began, 0.01)))
        replies = []
        busy = [threading.Thread(target=lambda: replies.append(ask(str(long)))) for _ in range(os.cpu_count() or 2)]
        for thread in busy:
            thread.start()
        time.sleep(0.5)
        began = time.time()
        quick = ask("5")
        took = time.time() - began
        for thread in busy:
            thread.join()
        expect("a run with no deadline holds up no other request", quick == (200, "counted to 5\n") and took < 1.5, f"{quick} after {took:.1f} s")
        expect("runs with no deadline end well", len(replies) == len(busy) and all(reply == (200, f"counted to {long}\n") for reply in replies), replies[:2])
        answers = [None] * 64
        def one(i):
            answers[i] = ask(str(i))
        many = [threading.Thread(target=one, args=(i,)) for i in range(64)]
        for thread in many:
            thread.start()
        for thread in many:
            thread.join()
        expect("each of many requests at once is its own run", all(answers[i] == (200, f"counted to {i}\n") for i in range(64)), [a for a in answers if a and a[0] != 200][:2])
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


def serving(n, file):
    """A started `[invoke]` service from `file`, once it answers."""
    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True)
    port = re.search(r'listen = "(\d+)"', file.read_text()).group(1)
    for _ in range(100):
        if fetch(f"http://127.0.0.1:{port}/ping")[0]:
            break
        time.sleep(0.05)
    return server


def stop(server):
    server.send_signal(signal.SIGTERM)
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()


def call(port, body=None, method="POST", path="/invocations", headers=None):
    """(status, body, headers) of one request to a published workload."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else body.encode(), headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, reply.read().decode(), reply.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers
    except OSError as error:
        return 0, str(error), {}


def invoke_component_checks(n, wasm, work):
    """[invoke] of a command component, WASI 0.2 and 0.3: each request a fresh
    instance, with its deadline, and a run with no deadline holds up no other."""
    for guest in ("count.component", "count.p3"):
        kind = "WASI 0.3" if guest.endswith("p3") else "WASI 0.2"
        port = free_port()
        file = work / f"{guest}-deadline.toml"
        file.write_text(f'[agent]\nimage = "{wasm(guest)}"\ntimeout = "2s"\n\n[invoke]\nlisten = "{port}"\n')
        server = serving(n, file)
        try:
            expect(f"a {kind} component answers each request", call(port, "5")[:2] == (200, "counted to 5\n"), call(port, "5")[:2])
            began = time.time()
            status, body, _ = call(port, "1000000000000000000")
            took = time.time() - began
            expect(f"a {kind} component past its deadline is stopped", status == 500 and json.loads(body)["exit_code"] == 124 and took < 8, f"{status} {body} after {took:.1f} s")
            answers = [None] * 32
            def one(i):
                answers[i] = call(port, str(i))[:2]
            many = [threading.Thread(target=one, args=(i,)) for i in range(32)]
            for thread in many:
                thread.start()
            for thread in many:
                thread.join()
            expect(f"each of many requests at once is its own run of a {kind} component", all(answers[i] == (200, f"counted to {i}\n") for i in range(32)), [a for a in answers if a and a[0] != 200][:2])
        finally:
            stop(server)
        port = free_port()
        file = work / f"{guest}-endless.toml"
        file.write_text(f'[agent]\nimage = "{wasm(guest)}"\n\n[invoke]\nlisten = "{port}"\n')
        server = serving(n, file)
        try:
            probe = 50_000_000
            began = time.time()
            call(port, str(probe))
            long = max(probe, int(probe * 2.0 / max(time.time() - began, 0.01)))
            replies = []
            busy = [threading.Thread(target=lambda: replies.append(call(port, str(long))[:2])) for _ in range(os.cpu_count() or 2)]
            for thread in busy:
                thread.start()
            time.sleep(0.5)
            began = time.time()
            quick = call(port, "5")[:2]
            took = time.time() - began
            for thread in busy:
                thread.join()
            expect(f"a {kind} component with no deadline holds up no other request", quick == (200, "counted to 5\n") and took < 1.5, f"{quick} after {took:.1f} s")
            expect(f"{kind} runs with no deadline end well", len(replies) == len(busy) and all(reply == (200, f"counted to {long}\n") for reply in replies), replies[:2])
        finally:
            stop(server)


def invoke_cgi_checks(n, wasm, work):
    """[invoke] cgi = true: the request reaches the run as CGI variables, and the
    run's header block sets the status and headers. Without it, nothing changes."""
    for guest in ("cgi", "cgi.p3"):
        port = free_port()
        file = work / f"{guest}.toml"
        file.write_text(f'[agent]\nimage = "{wasm(guest)}"\ntimeout = "10s"\n\n[invoke]\nlisten = "{port}"\ncgi = true\n')
        server = serving(n, file)
        try:
            status, body, headers = call(port, None, method="GET", path="/some/where?a=1&b=2", headers={"X-Thing": "yes", "Authorization": "Bearer not-for-the-guest"})
            expect(f"{guest}: the run's Status line is the reply's status", status == 201, f"{status} {body}")
            expect(f"{guest}: the run's headers are the reply's", headers.get("X-Method") == "GET" and headers.get("Content-Type") == "text/plain; charset=utf-8", dict(headers))
            expect(f"{guest}: the method, path, query and headers reach the run", "path=/some/where query=a=1&b=2 length=- type=-" in body and "thing=yes" in body, body)
            expect(f"{guest}: the Authorization header does not reach the run", "authorization=-" in body and "not-for-the-guest" not in body, body)
            status, body, _ = call(port, "hi", headers={"Content-Type": "text/x-test"})
            expect(f"{guest}: the body's length and type reach the run with the body", status == 201 and "length=2 type=text/x-test" in body and "body=hi" in body, f"{status} {body}")
            status, body, _ = call(port, None, method="DELETE", path="/x?broken")
            expect(f"{guest}: an answer with no header block is a 502 that says so", status == 502 and "not CGI" in json.loads(body)["error"], f"{status} {body}")
        finally:
            stop(server)
    port = free_port()
    file = work / "cgi-off.toml"
    file.write_text(f'[agent]\nimage = "{wasm("cgi")}"\n\n[invoke]\nlisten = "{port}"\n')
    server = serving(n, file)
    try:
        status, body, _ = call(port, "hi")
        expect("without cgi, what the run wrote is the answer, as before", status == 200 and body.startswith("Status: 201 Created\n") and "path=- query=" in body, f"{status} {body}")
        expect("without cgi, a request is still a POST", call(port, None, method="GET")[0] == 405)
    finally:
        stop(server)


def platform_example_checks(n, wasm, work):
    """examples/platforms: the files a container for a hosted platform holds, laid out as the Dockerfiles lay them out."""
    repo = pathlib.Path(__file__).resolve().parent.parent
    for name, guests, table in (("agentcore", ["agent", "read_file", "upper"], "invoke"), ("cloudflare", ["read_file", "upper"], "mcp")):
        home = work / f"platform-{name}"
        home.mkdir()
        for guest in guests:
            shutil.copy(wasm(guest), home / f"{guest}.wasm")
        shutil.copytree(repo / "examples" / "agent" / "workspace", home / "workspace")
        port = free_port()
        source = (repo / "examples" / "platforms" / name / "nautra.toml").read_text()
        listens = [line for line in source.splitlines() if line.startswith("listen = ")]
        expect(f"the {name} example listens beyond the container", len(listens) == 1 and "0.0.0.0:" in listens[0], repr(listens))
        # Here it listens on loopback, on a port that is free.
        (home / "nautra.toml").write_text(source.replace(listens[0], f'listen = "127.0.0.1:{port}"'))
        env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home), "MODEL_KEY": "k", "MCP_TOKEN": "t"}
        server = subprocess.Popen([n.binary, "run", "-f", str(home / "nautra.toml")], env=env, stderr=subprocess.PIPE, text=True)
        try:
            up = 0
            for _ in range(100):
                up = fetch(f"http://127.0.0.1:{port}/ping")[0]
                if up or server.poll() is not None:
                    break
                time.sleep(0.05)
            expect(f"the {name} example starts and answers /ping", up == 200, server.stderr.read() if server.poll() is not None else f"status {up}")
            if table == "mcp":
                request = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", headers={"Authorization": "Bearer t"},
                    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": "notes/tide.txt"}}}).encode())
                with urllib.request.urlopen(request, timeout=20) as reply:
                    result = json.loads(reply.read())["result"]
                expect(f"the {name} example's tool reads its workspace", not result["isError"], repr(result))
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()


def published_checks(n, wasm, project):
    """[mcp]: a composition's tools published as an MCP server, for an agent that runs elsewhere."""
    port = free_port()
    token = "caller-token-s3cr3t"
    audit = project / "published.jsonl"
    (project / "published.toml").write_text(f"""
[mcp]
listen = "{port}"
token = "MCP_TOKEN"
audit = "published.jsonl"

[tools.upper]
image = "{wasm('upper')}"
description = "Uppercase a text."
input = {{ type = "object", properties = {{ text = {{ type = "string" }} }}, required = ["text"], additionalProperties = false }}

[tools.read_file]
image = "{wasm('read_file')}"
mounts = ["ws:/work:ro"]
""")
    file = project / "published.toml"
    (project / "beyond.toml").write_text(f'[mcp]\nlisten = "0.0.0.0:{port}"\n[tools.upper]\nimage = "{wasm("upper")}"\n')
    check("tools are not published beyond this machine without saying who may call", n("run", "-f", project / "beyond.toml"), 125, err="does not say who may call")
    check("a published file's token must be set on the host", n("run", "-f", file), 125, err="MCP_TOKEN, which is not set")
    check("a file that publishes tools takes nothing else on the line", n("run", "-f", file, "extra", env={"MCP_TOKEN": token}), 125, err="takes no other option or argument")

    def ask(body, auth=token, method="POST", path="/mcp"):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + auth
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()
        except OSError as error:
            return 0, str(error)

    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home), "MCP_TOKEN": token}
    server = subprocess.Popen([n.binary, "run", "-f", str(file)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if ask({"jsonrpc": "2.0", "id": 0, "method": "ping"})[0]:
                break
            time.sleep(0.05)
        status, body = ask({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        expect("published tools answer initialize", status == 200 and json.loads(body)["result"]["serverInfo"]["name"] == "nautra", body)
        status, body = ask({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = sorted(t["name"] for t in json.loads(body)["result"]["tools"]) if status == 200 else []
        expect("published tools are listed", names == ["read_file", "upper"], body)
        status, body = ask({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "upper", "arguments": {"text": "tide"}}})
        expect("a published tool is called", status == 200 and "TIDE" in body, body)
        status, body = ask({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": "../outside.txt"}}})
        expect("a published tool keeps to its own mount", status == 200 and json.loads(body)["result"]["isError"] and "outside\n" not in body, body)
        status, body = ask({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "upper", "arguments": {"text": 3}}})
        expect("a published tool's arguments are checked", status == 200 and "is not of type" in body, body)
        expect("a caller without the token is refused", ask({"jsonrpc": "2.0", "id": 6, "method": "tools/list"}, auth=None)[0] == 401)
        expect("a caller with another token is refused", ask({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}, auth=token + "x")[0] == 401)
        expect("only POST is taken", ask(None, method="GET")[0] == 405)
        expect("the tools are at /mcp", ask({"jsonrpc": "2.0", "id": 8, "method": "ping"}, path="/elsewhere")[0] == 404)
        expect("a notification is accepted without an answer", ask({"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202)
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            code = server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            code = -1
        said = server.stderr.read()
    expect("published tools stop cleanly when asked", code == 0, f"exit {code}: {said}")
    expect("it says where the tools are", f"tools published at http://127.0.0.1:{port}/mcp" in said, said)
    text = audit.read_text() if audit.exists() else ""
    kinds = [(r["kind"], r["decision"], r.get("name")) for r in map(json.loads, text.splitlines())]
    expect("published calls are recorded", ("tool", "allow", "upper") in kinds, repr(kinds))
    expect("the record does not hold the caller's token", token not in text and token not in said)


def compose_checks(n, wasm, work):
    """nautra.toml: a workload and the tools it may call, each an image with its own grants."""
    project = work / "project"
    (project / "ws").mkdir(parents=True)
    (project / "ws" / "note.txt").write_text("the tide is in\n")
    (project / "outside.txt").write_text("outside\n")
    tools = f"""
[tools.upper]
image = "{wasm('upper')}"
description = "Uppercase a text."
input = {{ type = "object", properties = {{ text = {{ type = "string" }} }}, required = ["text"], additionalProperties = false }}

[tools.read_file]
image = "{wasm('read_file')}"
description = "Read a file from the workspace."
input = {{ type = "object", properties = {{ path = {{ type = "string" }} }}, required = ["path"] }}
mounts = ["ws:/work:ro"]
"""
    (project / "nautra.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\naudit = "audit.jsonl"\n' + tools)
    call = lambda *args: n("run", "-f", project / "nautra.toml", *args)

    check("a tool runs by hand, arguments on stdin", n("run", "-i", wasm("upper"), stdin='{"text": "tide"}'), 0, out="TIDE")
    check("the workload sees its tools", call(), 0, out="read_file: Read a file from the workspace.\nupper: Uppercase a text.")
    check("a tool is called", call("upper", '{"text": "tide"}'), 0, out="TIDE")
    check("a tool uses its own mount", call("read_file", '{"path": "note.txt"}'), 0, out="the tide is in")
    check("a tool cannot leave its mount", call("read_file", '{"path": "../outside.txt"}'), 0, out="tool error", absent="outside\n")
    check("arguments are checked against the schema", call("upper", '{"txt": "x", "text": 3}'), 0, out="arguments/text: 3 is not of type")
    check("an unknown tool is refused", call("nope", "{}"), 1, err="no tool named 'nope'")
    check("without a file there is no tool endpoint", n("run", wasm("toolcall")), 1, err="denied")
    kinds = [(r["kind"], r["decision"], r.get("name")) for r in map(json.loads, (project / "audit.jsonl").read_text().splitlines())]
    expect("tool calls are recorded", ("tool", "allow", "upper") in kinds and ("tool", "deny", "nope") in kinds, repr(kinds))
    (project / "typo.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.x]\nimage = "{wasm("upper")}"\nmount = []\n')
    check("a mistake in the file is refused", n("run", "-f", project / "typo.toml"), 125, err="unknown key 'mount' in [tools.x]")
    (project / "schema.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.x]\nimage = "{wasm("upper")}"\ninput = {{ type = 7 }}\n')
    check("a schema that is not one stops the run", n("run", "-f", project / "schema.toml"), 125, err="input schema is not valid")

    # An agent: a model that asks for tools, and a key the agent never holds.
    token = "model-key-s3cr3t"
    asked = []

    class Model(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            asked.append((self.headers.get("Authorization"), body))
            results = [m["content"] for m in body["messages"] if m["role"] == "tool"]
            task = body["messages"][0]["content"]
            call = lambda name, arguments: {"role": "assistant", "tool_calls": [{"id": f"c{len(results)}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
            if "delegate" in task:
                message = call("helper", {"task": "shout tide"}) if not results else {"role": "assistant", "content": f"the helper said: {results[0]}"}
            elif task.startswith("shout"):
                message = call("upper", {"text": task.split()[1]}) if not results else {"role": "assistant", "content": f"{results[0]}!"}
            elif "loop" in task and not any("used up" in r for r in results):
                message = {"role": "assistant", "tool_calls": [{"id": f"c{len(results)}", "type": "function", "function": {"name": "upper", "arguments": json.dumps({"text": "again"})}}]}
            elif "loop" in task:
                message = {"role": "assistant", "content": f"stopped after {len(results) - 1} calls"}
            elif not results:
                message = {"role": "assistant", "tool_calls": [{"id": "c0", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "note.txt"})}}]}
            elif len(results) == 1:
                message = {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "upper", "arguments": json.dumps({"text": results[0]})}}]}
            else:
                message = {"role": "assistant", "content": f"The note says: {results[1]}"}
            reply = json.dumps({"choices": [{"message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    (project / "agent.toml").write_text(
        f'[agent]\nimage = "{wasm("agent")}"\nsecrets = ["MODEL_KEY@127.0.0.1:{port}"]\n'
        f'env = ["MODEL_URL=http://127.0.0.1:{port}/v1/chat/completions", "MODEL_NAME=fixture"]\nmax_tool_calls = 3\ntimeout = "30s"\n' + tools)
    env = {"MODEL_KEY": token}
    done = n("run", "-f", project / "agent.toml", "What", "does", "the", "note", "say?", env=env)
    check("an agent uses its tools to answer", done, 0, out="The note says: THE TIDE IS IN", absent=token)
    expect("the model was offered the tools", [t["function"]["name"] for t in asked[0][1]["tools"]] == ["read_file", "upper"], repr(asked[0][1].get("tools")))
    expect("the model received the real key", all(auth == f"Bearer {token}" for auth, _ in asked), repr([a for a, _ in asked]))
    looped = n("run", "-f", project / "agent.toml", "loop", env=env)
    check("the run's tool calls have a ceiling", looped, 0, out="stopped after 3 calls")
    check("an agent needs its key", n("run", "-f", project / "agent.toml", "task"), 125, err="MODEL_KEY is not set")
    record_checks(n, project, env, asked, token)
    team_checks(n, wasm, project, env, port, tools)
    invoke_checks(n, wasm, project, port, tools, token)
    sign_checks(n, wasm, project, tools)
    native_checks(n, wasm, project)
    published_checks(n, wasm, project)
    platform_example_checks(n, wasm, work)

    started = n("run", "-d", "--name", "agent-bg", "-f", project / "agent.toml", "What does the note say?", env=env)
    check("a composition runs in the background", started, 0)
    for _ in range(100):
        if "Exited" in n("ps", "-a")[1]:
            break
        time.sleep(0.1)
    check("its answer is in its log", n("logs", "agent-bg"), 0, out="The note says: THE TIDE IS IN")
    n("rm", "agent-bg")


def background_checks(n, wasm):
    """run -d, ps, logs, stop and rm: a run that outlives the command that started it."""
    port = free_port()
    started = n("run", "-d", "--name", "web", "-p", f"{port}:80", wasm("web"))
    check("run -d prints an id", started, 0)
    run_id = started[1].strip()
    expect("the id is twelve hex digits", len(run_id) == 12 and all(c in "0123456789abcdef" for c in run_id), repr(run_id))
    for _ in range(50):
        if fetch(f"http://127.0.0.1:{port}/")[0]:
            break
        time.sleep(0.1)
    expect("a background service answers", "GET /bg" in fetch(f"http://127.0.0.1:{port}/bg")[1])
    check("ps lists a running run as Docker does", n("ps"), 0, out="CONTAINER ID  IMAGE")
    check("ps says it is up", n("ps"), 0, out="  Up ")
    check("ps shows where it is published, both sides", n("ps"), 0, out=f"127.0.0.1:{port}->80/tcp")
    check("port says it too", n("port", "web"), 0, out=f"80/tcp -> 127.0.0.1:{port}")
    check("port with the workload's port says that one's address", n("port", "web", "80"), 0, out=f"127.0.0.1:{port}\n")
    check("port of a port that is not published says so", n("port", "web", "81"), 125, err="no public port '81/tcp' published for web")
    check("logs shows what it wrote", n("logs", "web"), 0, out=f"serving on http://127.0.0.1:{port}")
    check("a name is used once", n("run", "-d", "--name", "web", "-p", f"{free_port()}:80", wasm("web")), 125, err="already exists")
    check("a run that fails at once says so", n("run", "-d", "--name", "clash", "-p", f"{port}:80", wasm("web")), 125, err="ended at once")
    check("a running run is not removed", n("rm", "web"), 125, err="is running")
    check("a run is found by the start of its id", n("stop", run_id[:6]), 0, out="web")
    expect("a stopped service no longer answers", fetch(f"http://127.0.0.1:{port}/")[0] == 0)
    check("ps hides what has ended", n("ps"), 0, absent="web")
    check("ps -a shows how it ended", n("ps", "-a"), 0, out="Exited (0)")
    check("stop of an ended run fails", n("stop", "web"), 1, err="is not running")

    check("a background command runs to its end", n("run", "-d", "--name", "hi", wasm("hello"), "tide"), 0)
    for _ in range(50):
        if n("ps", "-a", "-f", "name=hi", "--format", "{{.State}}")[1].strip() == "exited":
            break
        time.sleep(0.1)
    check("its output is kept", n("logs", "hi"), 0, out="hello, tide")
    check("logs -f ends when the run has ended", n("logs", "-f", "hi"), 0, out="hello, tide")

    check("a looping run starts", n("run", "-d", "--name", "loop", wasm("spin")), 0)
    check("it is running", n("ps"), 0, out="loop")

    # A run is its process, whoever asks: another time zone or another
    # language is the same reader, and does not take it for ended.
    running = n("ps", "-q")[1].split()
    expect("one run is running", len(running) == 1, repr(running))
    for name, value in [("TZ", "UTC"), ("TZ", "America/New_York"), ("LC_ALL", "fr_FR.UTF-8"), ("LANG", "ja_JP.UTF-8")]:
        seen = n("ps", "-q", env={name: value})[1].split()
        expect(f"it is running for a reader with {name}={value}", seen == running, repr(seen))
    check("a prune under another time zone does not count it as ended", n("container", "prune", env={"TZ": "Pacific/Auckland"}, stdin="n\n"), 0, err="all stopped containers: 3 ended runs")
    expect("and it is still there", n("ps", "-q")[1].split() == running, n("ps", "-q")[1])
    record = n.home / "runs" / running[0] / "run.json"
    kept = json.loads(record.read_text())
    expect("its record says when its process began in a way that does not change with the reader", re.fullmatch(r"(proc|at):\d+", kept["born"]), kept["born"])
    # A record written before that says it as the date `ps` prints. It is still read.
    dated = subprocess.run(["ps", "-o", "lstart=", "-p", str(kept["pid"])], capture_output=True, text=True, env={"PATH": os.environ["PATH"]}).stdout.strip()
    record.write_text(json.dumps({**kept, "born": dated}))
    expect("a record from before is still the record of its run", n("ps", "-q")[1].split() == running, f"{dated!r}: {n('ps', '-q')[1]!r}")
    # The same pid begun at another moment is another process.
    then = "proc:1" if kept["born"].startswith("proc:") else f"at:{int(kept['born'][3:]) - 60}"
    record.write_text(json.dumps({**kept, "born": then}))
    expect("a process begun at another moment is not the run", n("ps", "-q")[1].split() == [], n("ps", "-q")[1])
    record.write_text(json.dumps(kept))

    check("rm -f stops and forgets it", n("rm", "-f", "loop"), 0, out="loop")
    check("rm forgets ended runs", n("rm", "web", "hi", "clash"), 0, out="clash")
    check("nothing is left", n("ps", "-a"), 0, absent="Exited")
    expect("no run directory is left", not any((n.home / "runs").iterdir()))

    check("--rm leaves no record", n("run", "-d", "--rm", "--name", "brief", wasm("hello")), 0)
    for _ in range(50):
        if not any((n.home / "runs").iterdir()):
            break
        time.sleep(0.1)
    expect("the --rm run is forgotten when it ends", not any((n.home / "runs").iterdir()))
    check("-d has no terminal for -i", n("run", "-d", "-i", wasm("hello")), 125, err="without a terminal")
    check("an unknown run is refused", n("logs", "absent"), 125, err="no run named")


def leb128(n):
    out = bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def read_leb128(data, at):
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


DECLARATION = b"almide.permissions"


def declarations(module):
    """The payloads of a module's top-level almide.permissions sections, and the module without them."""
    found, kept, at = [], bytearray(module[:8]), 8
    while at < len(module):
        start = at
        section, at = module[at], at + 1
        size, at = read_leb128(module, at)
        end = at + size
        if section == 0:
            length, name_at = read_leb128(module, at)
            if module[name_at:name_at + length] == DECLARATION:
                found.append(module[name_at + length:end])
                at = end
                continue
        kept += module[start:end]
        at = end
    return found, bytes(kept)


def with_declarations(module, payloads):
    """The module with its declarations replaced by these payloads."""
    _, bare = declarations(module)
    sections = b""
    for payload in payloads:
        body = leb128(len(DECLARATION)) + DECLARATION + payload
        sections += b"\x00" + leb128(len(body)) + body
    return bare + sections


def declared_checks(n, wasm, work):
    """ADR-0005: an Almide artifact declares what its compiler checked; nautra shows it and compares each run with it."""
    guest = wasm("declared")
    data = work / "declared-data"
    data.mkdir()
    (data / "in.txt").write_text("tide\n")
    exact = ["-v", f"{data}:/data:ro", "-e", "GREETING=hi"]

    found, _ = declarations(guest.read_bytes())
    expect("the Almide build carries one declaration", len(found) == 1, found)
    payload = json.loads(found[0]) if found else {}
    expect("it declares the guest's manifest", payload.get("program", {}).get("fs", {}).get("read") == ["/data"] and payload.get("program", {}).get("env") == ["GREETING"], payload)

    # A guest with no declaration: one built outside Almide's check would carry
    # none, so the section is taken out of an example.
    plain = work / "plain.wasm"
    plain.write_bytes(with_declarations(wasm("hello").read_bytes(), []))

    check("inspect shows the declaration", n("inspect", guest), 0, out="declared  almide ")
    check("inspect shows each kind with its places", n("inspect", guest), 0, out="FS.read   /data")
    check("an artifact with no declaration is shown as before", n("inspect", plain), 0, out="reach     nothing beyond stdio and exit", absent="declared")

    # Granted exactly: nothing to say, and the audit records the match.
    audit = work / "declared-audit.jsonl"
    check("a run granted exactly what is declared says nothing", n("run", "--audit", audit, *exact, guest), 0, out="hi, tide", absent="declare")
    records = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    expect("the audit records the comparison", any(r.get("kind") == "declaration" and r.get("decision") == "match" and r.get("wider") == [] and r.get("ungranted") == [] for r in records), records)
    check("--declared-only runs a run within the declaration", n("run", "--declared-only", *exact, guest), 0, out="hi, tide")

    # Granted wider: said, audited, and refused under --declared-only.
    wider = ["-v", f"{work}:/:ro", "-v", f"{data}:/data:ro", "-e", "GREETING=hi", "-e", "HOME", "--allow-net", "*"]
    audit = work / "declared-wider.jsonl"
    check("a wider run is told so, grant by grant", n("run", "--audit", audit, *wider, guest), 0, out="hi, tide", err=f"this run grants more than the image declares: -v {work}:/:ro  --allow-net public  -e HOME")
    expect("the audit records what was wider", decided_declaration(audit, wider=[f"-v {work}:/:ro", "--allow-net public", "-e HOME"]), audit.read_text() if audit.exists() else "")
    check("--declared-only refuses a wider run before it starts", n("run", "--declared-only", *wider, guest), 125, err="--declared-only: this run grants more than the image declares", absent="hi, tide")
    check("a read-write mount of a place declared for reading is wider", n("run", "-v", f"{data}:/data", "-e", "GREETING=hi", guest), 0, err="grants more than the image declares: -v ")

    # Granted narrower: said, and the run goes on (here it fails without its file).
    audit = work / "declared-narrower.jsonl"
    check("a narrower run is told what it leaves closed", n("run", "--audit", audit, guest), 1, err="the image declares what this run does not grant: -v <dir>:/data:ro  -e GREETING")
    expect("the audit records what was not granted", decided_declaration(audit, ungranted=["-v <dir>:/data:ro", "-e GREETING"]), audit.read_text() if audit.exists() else "")

    # No declaration: as before, and nothing to hold a run to.
    audit = work / "undeclared.jsonl"
    check("a guest with no declaration runs as before", n("run", "--audit", audit, "-v", f"{work}:/:ro", plain), 0, out="hello, world", absent="declare")
    expect("and is not audited for one", not audit.exists() or "declaration" not in audit.read_text())
    check("--declared-only refuses a guest that declares nothing", n("run", "--declared-only", plain), 125, err="declares nothing")

    # A composition compares every entry, and --declared-only holds them all.
    project = work / "declared-project"
    project.mkdir()
    (project / "nautra.toml").write_text(f'[agent]\nimage = "{guest}"\nmounts = ["{work}:/:ro", "{data}:/data:ro"]\nenv = ["GREETING=hi"]\n')
    check("a composition's workload is compared", n("run", "-f", project / "nautra.toml"), 0, out="hi, tide", err="this run grants more than the image declares")
    check("--declared-only holds a composition", n("run", "--declared-only", "-f", project / "nautra.toml"), 125, err="--declared-only")

    # Tampered sections are not used, and say why.
    module = guest.read_bytes()
    def variant(name, payloads):
        path = work / name
        path.write_bytes(with_declarations(module, payloads))
        return path
    garbled = variant("garbled.wasm", [b"{not json"])
    check("a declaration that is not JSON is not used", n("inspect", garbled), 0, out="declared  not used: its almide.permissions section cannot be read: it is not JSON")
    check("and the run says so", n("run", *exact, garbled), 0, out="hi, tide", err="the image's declaration is not used")
    check("--declared-only refuses it", n("run", "--declared-only", *exact, garbled), 125, err="not used")
    twice = variant("twice.wasm", [found[0], found[0]])
    check("two declarations are not used", n("inspect", twice), 0, out="more than one almide.permissions section")
    narrowed = json.loads(found[0])
    narrowed["program"]["allow"] = [k for k in narrowed["program"]["allow"] if k != "FS.read"]
    contradicted = variant("contradicted.wasm", [json.dumps(narrowed).encode()])
    check("a declaration the imports contradict is not used", n("inspect", contradicted), 0, out="it imports file system calls and declares no FS kind")
    audit = work / "tampered.jsonl"
    n("run", "--audit", audit, *exact, contradicted)
    records = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    expect("the audit says a declaration was not used, and why", any(r.get("kind") == "declaration" and r.get("decision") == "unused" and r.get("trusted") is False and "imports file system" in r.get("reason", "") for r in records), records)

    # A declaration widened consistently cannot be told from the bytes; the
    # image digest says only that the bytes are the ones built.
    widened = json.loads(found[0])
    widened["program"]["fs"]["read"] = ["*"]
    wide = variant("widened.wasm", [json.dumps(widened).encode()])
    check("a widened declaration is shown as it is", n("inspect", wide), 0, out="FS.read   *")
    original = n("build", "-t", "declared:built", guest)
    edited = n("build", "-t", "declared:edited", wide)
    digest = lambda got: (re.search(r"sha256:[0-9a-f]+", got[1]) or re.search(r"$", "")).group(0)
    expect("but its image has another digest", original[0] == 0 and edited[0] == 0 and digest(original) != digest(edited), (original, edited))


def decided_declaration(audit, **fields):
    records = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
    return any(r.get("kind") == "declaration" and all(r.get(k) == v for k, v in fields.items()) for r in records)


def option_value_checks(n, wasm, work):
    """An option's value is its value, whatever it is spelled like: it names
    no composition file, and it is not taken out of a background run's line."""
    project = work / "values"
    (project / "apart").mkdir(parents=True)
    (project / "apart" / "in.txt").write_text("kept apart\n")
    (project / "other.toml").write_text(f'[agent]\nimage = "{wasm("files")}"\nmounts = ["{project / "apart"}:/data"]\n')
    (project / ".env").write_text("LOG_LEVEL=info\n--file=other.toml\n")
    copy = [wasm("files"), "/data/in.txt", "/data/out.txt"]
    check("a line of an env file that is spelled like an option is refused", n("run", "--env-file", ".env", *copy, cwd=project), 125, err="'--file=other.toml' is not NAME or NAME=VALUE")
    got = n("run", "-e", "--file=other.toml", *copy, cwd=project)
    expect("a variable that is spelled like -f names no composition file", got[0] != 0 and "copied" not in got[1], repr(got))
    expect("and nothing the file would have mounted was reached", not (project / "apart" / "out.txt").exists())
    check("a background run whose option's value is spelled -d starts", n("run", "-d", "--name", "valued", "-e", "-d", wasm("hello"), "tide"), 0)
    n("wait", "valued")
    check("and runs the image its line named, with its arguments", n("logs", "valued"), 0, out="hello, tide")
    check("and its line is kept as it was written", n("inspect", "valued"), 0, out="-e -d ")
    n("rm", "valued")


def bound_host_checks(n, wasm, work):
    """A host a secret is bound to is a name like any other: it leads no
    further inward than `--allow-net NAME` would, with or without another
    grant beside it. One written as an address is that address, granted."""
    port, audit = listener(), work / "bound.jsonl"
    # A secret the guest does not send, so that what is decided is where the
    # host leads and not where a placeholder may travel.
    env = {"NAUTRA_TEST_RESOLVE": "inward.test=127.0.0.1", "UNSENT": "real-token-s3cr3t"}
    by_name = ["--secret", f"UNSENT@inward.test:{port}"]
    by_address = ["--secret", f"UNSENT@127.0.0.1:{port}"]
    check("a name that is only bound to a secret does not lead inward", n("run", *by_name, "--audit", audit, wasm("fetch"), f"http://inward.test:{port}/x", env=env), 1, err="HTTP-request-denied")
    expect("and the refusal is on record, with where the name led", decided(audit, "http", "deny", host="inward.test", addresses=["127.0.0.1"]))
    check("nor beside another grant", n("run", *by_name, "--allow-net", "example.com:443", wasm("fetch"), f"http://inward.test:{port}/x", env=env), 1, err="HTTP-request-denied")
    check("an address a secret is bound to is granted as itself", n("run", *by_address, wasm("fetch"), f"http://127.0.0.1:{port}/x", env=env), 0, out="200 20 characters")
    check("and stays granted beside another grant", n("run", *by_address, "--allow-net", "example.com:443", wasm("fetch"), f"http://127.0.0.1:{port}/x", env=env), 0, out="200 20 characters")
    check("on its own port and no other", n("run", *by_address, wasm("fetch"), f"http://127.0.0.1:{listener()}/x", env=env), 1, err="HTTP-request-denied")


def this_machine_checks(n, wasm, work):
    """Tools and a workload published with no token are for callers on this
    machine: a request a browser was made to send from a page of another
    site, or one sent to somebody else's name for this machine, is refused.
    `open = true` is the file's word that anyone who reaches it may call."""
    def published_file(name, table, extra=""):
        port = free_port()
        file = work / f"{name}.toml"
        file.write_text(f'[{table}]\nlisten = "{port}"\n{extra}\n' + (f'[agent]\nimage = "{wasm("upper")}"\n' if table == "invoke" else f'[tools.upper]\nimage = "{wasm("upper")}"\n'))
        return file, port

    def post(port, path, body, **headers):
        """(status, body) of a POST with exactly these headers, the Host among them."""
        with socket.create_connection(("127.0.0.1", port), timeout=20) as sent:
            lines = [f"POST {path} HTTP/1.1", *(f"{name.replace('_', '-')}: {value}" for name, value in headers.items()), f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sent.sendall("\r\n".join(lines).encode() + body.encode())
            reply = b""
            while chunk := sent.recv(65536):
                reply += chunk
        head, _, text = reply.decode().partition("\r\n\r\n")
        return int(head.split()[1]), text

    call_upper = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "upper", "arguments": {"text": "tide"}}})
    file, port = published_file("here-tools", "mcp")
    server = serving(n, file)
    try:
        here = f"127.0.0.1:{port}"
        expect("tools with no token answer a caller on this machine", post(port, "/mcp", call_upper, Host=here)[0] == 200 and "TIDE" in post(port, "/mcp", call_upper, Host=f"localhost:{port}")[1])
        expect("and a page this machine serves", post(port, "/mcp", call_upper, Host=here, Origin="http://localhost:3000")[0] == 200)
        status, said = post(port, "/mcp", call_upper, Host=here, Origin="https://elsewhere.example", Content_Type="text/plain")
        expect("a request sent from a page of another site is refused", status == 403 and "page of another site" in said and "TIDE" not in said, f"{status} {said!r}")
        expect("so is one with no origin a page could have", post(port, "/mcp", call_upper, Host=here, Origin="null")[0] == 403)
        expect("and one the browser says crossed sites", post(port, "/mcp", call_upper, Host=here, Sec_Fetch_Site="cross-site")[0] == 403)
        status, said = post(port, "/mcp", call_upper, Host=f"elsewhere.example:{port}")
        expect("a request to somebody else's name for this machine is refused", status == 403 and "names another host" in said and "TIDE" not in said, f"{status} {said!r}")
    finally:
        stop(server)
    file, port = published_file("open-tools", "mcp", "open = true")
    server = serving(n, file)
    try:
        expect("tools the file calls open answer whoever reaches them", post(port, "/mcp", call_upper, Host="tools.example", Origin="https://elsewhere.example")[0] == 200)
    finally:
        stop(server)
    file, port = published_file("here-invoke", "invoke")
    server = serving(n, file)
    try:
        expect("a workload published with no token answers a caller on this machine", post(port, "/invocations", '{"text": "tide"}', Host=f"127.0.0.1:{port}") == (200, "TIDE\n"))
        expect("and refuses a page of another site", post(port, "/invocations", '{"text": "tide"}', Host=f"127.0.0.1:{port}", Origin="https://elsewhere.example")[0] == 403)
    finally:
        stop(server)


def named_blob_checks(n, work):
    """What a registry names is fetched and checked by a sha256 digest, or
    not at all; and what a registry says is never passed to the terminal with
    the characters that steer one."""
    asked = []
    entry = lambda digest, architecture: {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": digest, "size": 2, "platform": {"architecture": architecture, "os": "wasip1"}}
    indexes = {
        "other-digest": [entry("sha512:" + "0" * 128, "wasm")],
        "a-path": [entry("sha256:../../index.json", "wasm")],
        "loud": [entry("sha256:" + "0" * 64, f"arch{i}\x1b[31m\x07\u009b2J‮") for i in range(20)],
    }

    class Registry(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            name = self.path.split("/")[3] if self.path.count("/") >= 5 else ""
            if name == "huge" and self.path.endswith("/manifests/v1"):
                # A manifest that says its config is a terabyte.
                body = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"mediaType": "application/vnd.wasm.config.v0+json", "digest": "sha256:" + "1" * 64, "size": 2 ** 40},
                    "layers": [{"mediaType": "application/wasm", "digest": "sha256:" + "2" * 64, "size": 2}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.oci.image.manifest.v1+json")
            elif self.path == "/v2/" or (name in indexes and self.path.endswith("/manifests/v1")):
                body = b"{}" if self.path == "/v2/" else json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": indexes[name]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.oci.image.index.v1+json")
            else:
                body = b"{}"
                self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Registry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    registry = f"127.0.0.1:{server.server_address[1]}"
    check("an index that names its entry by another kind of digest is refused", n("pull", f"{registry}/x/other-digest/app:v1"), 125, err="something other than a sha256 digest")
    check("so is one that names it by something that is no digest", n("pull", f"{registry}/x/a-path/app:v1"), 125, err="something other than a sha256 digest")
    expect("and what they named was never asked for", not any("sha512" in path or ".." in path for path in asked), repr(asked))
    check("a blob said to be larger than nautra fetches for one is refused", n("pull", f"{registry}/x/huge/app:v1"), 125, err="more than nautra fetches for one")
    expect("before it is asked for", not any("/blobs/" in path for path in asked), repr(asked))
    code, _, said = n("pull", f"{registry}/x/loud/app:v1")
    expect("what a registry says of an image reaches the terminal without what steers one", code == 125 and "arch0[31m2J, arch1" in said and not any(c in said for c in "\x1b\x07\u009b‮"), repr(said))
    expect("and at a length a person can read", "and 12 more" in said and "arch19" not in said, repr(said))


def stand_in_checks(n, wasm, work):
    """What is named is what is used: a file spelled like a pinned image does
    not run in its place, and a run's record that names another directory
    does not get that directory read or removed."""
    project = work / "stand-in"
    # An image pinned to a digest, at a registry that is not there, and a
    # file in the working directory spelled exactly like it.
    pinned = "127.0.0.1:1/x/app@sha256:" + "0" * 64
    (project / pinned).parent.mkdir(parents=True)
    (project / pinned).write_bytes(wasm("env").read_bytes())
    got = n("run", "-e", "STAND_IN=1", pinned, cwd=project)
    expect("a file spelled like a pinned image does not run in its place", got[0] == 125 and "STAND_IN" not in got[1], repr(got))
    got = n("inspect", pinned, cwd=project)
    expect("nor is it what inspect describes", got[0] == 125 and "file      " not in got[1], repr(got))
    check("written as a path, the same file is a file", n("run", "-e", "STAND_IN=1", f"./{pinned}", cwd=project), 0, out="STAND_IN=1")
    # So is a tagged name, and a bare one: as in Docker, a word is a file
    # only when it is written as a path or ends in .wasm.
    for spelled in ["127.0.0.1:1/x/app:v1", "tool:v1", "tool"]:
        (project / spelled).parent.mkdir(parents=True, exist_ok=True)
        (project / spelled).write_bytes(wasm("env").read_bytes())
        got = n("run", "-e", "STAND_IN=1", spelled, cwd=project)
        expect(f"a file spelled like the image {spelled} does not run in its place", got[0] == 125 and "STAND_IN" not in got[1], repr(got))
    check("a file is run when it is written as one", n("run", "-e", "STAND_IN=1", "./tool", cwd=project), 0, out="STAND_IN=1")
    (project / "tool.wasm").write_bytes(wasm("env").read_bytes())
    check("or when it ends in .wasm", n("run", "-e", "STAND_IN=1", "tool.wasm", cwd=project), 0, out="STAND_IN=1")

    # What nautra writes about a run is the user's alone, and is not written
    # through a link somebody put where it goes.
    audit, record = project / "private.jsonl", project / "private.record"
    check("a run with an audit and a record", n("run", "--audit", audit, "--record", record, wasm("hello")), 0)
    if os.name == "posix":
        expect("the audit is readable by the user alone", stat.S_IMODE(audit.stat().st_mode) == 0o600, oct(audit.stat().st_mode))
        expect("so is the record", stat.S_IMODE(record.stat().st_mode) == 0o600, oct(record.stat().st_mode))
    elsewhere = project / "elsewhere.jsonl"
    linked = project / "linked.jsonl"
    linked.symlink_to(elsewhere)
    got = n("run", "--audit", linked, wasm("hello"))
    expect("an audit file that is a link is not written through", got[0] == 125 and not elsewhere.exists(), repr(got))

    home = work / "home-stand-in"
    m = Nautra(n.binary, home)
    check("a run to tamper with", m("run", "-d", "--name", "mine", wasm("hello"), "tide"), 0)
    m("wait", "mine")
    kept = home / "kept"
    kept.mkdir()
    (kept / "log").write_text("not this run's log\n")
    [record] = (home / "runs").glob("*/run.json")
    said = json.loads(record.read_text())
    record.write_text(json.dumps({**said, "id": "../kept", "name": "../../kept"}))
    listed = m("ps", "-a")
    expect("a record is its directory's, whatever id and name it gives itself", record.parent.name in listed[1] and "kept" not in listed[1], listed[1])
    check("its log is its own directory's", m("logs", record.parent.name), 0, out="hello, tide", absent="not this run's log")
    check("and removing it removes that directory", m("rm", record.parent.name), 0)
    expect("and no other", (kept / "log").exists() and not record.parent.exists())


def lifecycle_checks(n, wasm):
    """What is done to a background run after it is started: listed for a
    script, inspected, signalled, waited for, started again, pruned."""
    port = free_port()
    started = n("run", "-d", "--name", "svc", "-p", f"{port}:80", wasm("web"))
    check("a service starts in the background", started, 0)
    run_id = started[1].strip()

    def answers():
        for _ in range(50):
            if fetch(f"http://127.0.0.1:{port}/")[0]:
                return True
            time.sleep(0.1)
        return False

    expect("it answers", answers())
    check("ps -q prints only ids", n("ps", "-q"), 0, out=run_id, absent="NAME")
    listed = [json.loads(line) for line in n("ps", "--format", "json")[1].splitlines()]
    expect("ps --format json is one object to a line, under Docker's names", [(r["ID"], r["Names"], r["State"]) for r in listed] == [(run_id, "svc", "running")], repr(listed))
    check("ps --format reads a template", n("ps", "--format", "{{.Names}} {{.Ports}}"), 0, out=f"svc 127.0.0.1:{port}->80/tcp\n")
    check("ps --format table puts a header over it", n("ps", "--format", "table {{.Names}}\\t{{.State}}"), 0, out="NAMES  STATE\nsvc    running")
    check("a field a run does not have is named, with the ones it has", n("ps", "--format", "{{.Nmaes}}"), 125, err="--format has no .Nmaes here: there are .ID .Image")
    check("more of the template language than fields is refused", n("ps", "--format", "{{if .Names}}x{{end}}"), 125, err="is more of the template language than that")
    check("one-letter options go together", n("ps", "-aq"), 0, out=run_id)
    check("ps --filter picks runs", n("ps", "-q", "--filter", "name=sv"), 0, out=run_id)
    check("and leaves out the rest", n("ps", "-q", "-f", "name=other"), 0, absent=run_id)
    check("a filter it does not have is named", n("ps", "-f", "colour=red"), 125, err="--filter has no 'colour' here")
    check("ps refuses what it does not know", n("ps", "--frob"), 125, err="ps has no option '--frob'")
    check("--json is gone, for --format json", n("ps", "--json"), 125, err="ps has no option '--json'")
    check("inspect shows a run", n("inspect", "svc"), 0, out=f"port      127.0.0.1:{port}->80/tcp")
    shown = json.loads(n("inspect", "--format", "json", "svc")[1])
    expect("inspect --json shows the line it was started with", shown["line"] == ["-p", f"{port}:80", str(wasm("web"))] and shown["status"] == "running", repr(shown))

    check("restart stops a run and starts it again", n("restart", "svc"), 0, out="svc")
    expect("it answers again", answers())
    again = json.loads(n("inspect", "-f", "json", "svc")[1])
    expect("it is the same run, as another process", again["id"] == run_id and again["pid"] != shown["pid"], repr(again))
    expect("the log is carried on", n("logs", "svc")[1].count(f"serving on http://127.0.0.1:{port}") == 2, n("logs", "svc")[1])
    check("logs -n shows the last lines only", n("logs", "-n", "1", "svc"), 0, out="serving on")
    expect("logs -n 1 is one line", len(n("logs", "-n", "1", "svc")[1].splitlines()) == 1)
    expect("logs -n 0 is nothing", n("logs", "--tail", "0", "svc")[1] == "")
    check("start refuses a run that is running", n("start", "svc"), 125, err="is running")
    check("a run is started again where it was started", n("restart", "svc", cwd="/"), 125, err="start it again from there")
    check("kill sends a signal", n("kill", "-s", "TERM", "svc"), 0, out="svc")
    check("wait prints how a run ended", n("wait", "svc"), 0, out="0")
    check("kill of an ended run fails", n("kill", "svc"), 1, err="is not running")
    check("an unknown signal is refused", n("kill", "-s", "FROB", "svc"), 125, err="is not a signal")
    check("start starts an ended run again", n("start", "svc"), 0, out="svc")
    expect("and it answers", answers())
    check("kill ends it at once", n("kill", "svc"), 0, out="svc")
    check("wait says a killed run was stopped", n("wait", "svc"), 0, out="stopped")

    check("a command runs in the background", n("run", "-d", "--name", "once", wasm("hello"), "tide"), 0)
    check("wait gives its exit code", n("wait", "once"), 0, out="0")
    check("started again, it runs again", n("start", "once"), 0, out="once")
    check("and has ended again", n("wait", "once"), 0, out="0")
    expect("both times are in its log", n("logs", "once")[1].count("hello, tide") == 2, n("logs", "once")[1])

    # A run recorded before the line was kept cannot be started again.
    record = n.home / "runs" / n("ps", "-a", "-q")[1].split()[-1] / "run.json"
    kept = json.loads(record.read_text())
    record.write_text(json.dumps({k: v for k, v in kept.items() if k not in ("line", "cwd")}))
    check("an older record is still listed", n("ps", "-a"), 0, out=kept["name"])
    check("an older record cannot be started again", n("start", kept["name"]), 125, err="did not keep its line")
    record.write_text(json.dumps(kept))

    check("rename gives a run another name", n("rename", "once", "twice"), 0)
    check("and it is found by it", n("ps", "-a", "--format", "{{.Names}}"), 0, out="twice", absent="once")
    check("a name in use is not given twice", n("rename", "twice", "svc"), 125, err="already exists")

    check("prune says what it would remove, and asks", n("system", "prune", stdin="n\n"), 0, err="all stopped containers: 2 ended runs")
    check("and removes nothing unless the answer is yes", n("ps", "-a"), 0, out="twice")
    check("the old word for it says where it went", n("prune", "-f"), 125, err="it is `nautra system prune`")
    pruned = n("container", "prune", "-f")
    check("container prune -f forgets ended runs", pruned, 0, out="Deleted Containers:")
    expect("and names each one by its id", pruned[1].count("\n") >= 3 and "Total reclaimed space:" in pruned[1], pruned[1])
    expect("no run directory is left", not any((n.home / "runs").iterdir()))


def store_checks(n, wasm):
    """Names given side by side are all kept: one nautra changes the index at a time."""
    check("an image to name", n("build", "-t", "side:v0", wasm("hello")), 0)
    env = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env}
    tags = [subprocess.Popen([n.binary, "tag", "side:v0", f"side:v{i}"], **quiet) for i in range(1, 17)]
    builds = [subprocess.Popen([n.binary, "build", "-t", f"built-{name}:v1", str(wasm(name))], **quiet) for name in ("env", "dial", "files", "grow", "upper", "wait")]
    codes = [p.wait(timeout=60) for p in tags + builds]
    expect("every one of them succeeded", not any(codes), repr(codes))
    stored = lambda: n("images", "--format", "{{.Repository}}:{{.Tag}}")[1].split()
    names = stored()
    expect("16 names given at once are all stored", all(f"side:v{i}" in names for i in range(17)), repr(names))
    expect("6 images built at once are all stored", sum(name.startswith("built-") for name in names) == 6, repr(names))
    removals = [subprocess.Popen([n.binary, "rmi", name], **quiet) for name in names if name != "side:v0"]
    expect("every removal succeeded", not any(p.wait(timeout=60) for p in removals))
    expect("names removed at once are all gone", stored() == ["side:v0"], repr(stored()))
    check("what is left still runs", n("run", "side:v0", "still"), 0, out="hello, still")
    expect("no lock is left behind", sorted(p.name for p in (n.home / "store").iterdir()) == ["blobs", "index.json", "oci-layout"], repr(list((n.home / "store").iterdir())))

    # A lock left by a nautra that was killed is not waited on for ever. Its
    # holder is a process that has just ended, so no process has its id.
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    left = n.home / "store" / "lock"
    left.mkdir()
    (left / f"held-{gone.pid}").write_text("")
    check("a lock whose holder is gone is taken over", n("tag", "side:v0", "side:v1"), 0)
    expect("and let go of", not left.exists())

    # Several find the same lock left at the same moment: one moves it away,
    # and none of them moves away the lock another has taken since.
    left.mkdir()
    (left / f"held-{gone.pid}").write_text("")
    crowd = [subprocess.Popen([n.binary, "tag", "side:v0", f"crowd:v{i}"], **quiet) for i in range(12)]
    expect("a lock left behind does not stop a crowd", not any(p.wait(timeout=60) for p in crowd))
    names = stored()
    expect("and every one of their names is stored", all(f"crowd:v{i}" in names for i in range(12)) and not left.exists(), repr(names))
    check("the crowd's names are removed", n("rmi", *[f"crowd:v{i}" for i in range(12)]), 0)

    # A lock is taken over only from a process that is gone. One whose holder
    # runs, and one nautra cannot read, are waited for.
    for what, name in [("whose holder is running", f"held-{os.getpid()}"), ("it cannot read", "pid")]:
        left.mkdir()
        (left / name).write_text(f"{gone.pid}\n")
        waiting = subprocess.Popen([n.binary, "tag", "side:v0", "side:waited"], **quiet)
        time.sleep(1.2)
        expect(f"a lock {what} is waited for", waiting.poll() is None and (left / name).exists(), f"exit {waiting.poll()}, lock there: {left.exists()}")
        # Let go of at once, as nautra lets go of one: moved aside, then
        # removed. The waiting nautra may take the lock the moment it is gone.
        aside = left.with_name("lock.let-go")
        left.rename(aside)
        shutil.rmtree(aside)
        expect(f"and the wait ends when it is let go ({what})", waiting.wait(timeout=30) == 0)
        check(f"the name given after the wait is removed ({what})", n("rmi", "side:waited"), 0)

    listed = [json.loads(line) for line in n("images", "--format", "json")[1].splitlines()]
    expect("images --format json is one object to a line, under Docker's names", [(i["Repository"], i["Tag"]) for i in listed] == [("side", "v0"), ("side", "v1")] and all(i["Digest"].startswith("sha256:") and i["Digest"][7:19] == i["ID"] for i in listed), repr(listed))
    image_id = listed[0]["ID"]
    check("images lists as Docker does", n("images"), 0, out="REPOSITORY  TAG  IMAGE ID")
    check("images -q prints one id for an image with two names", n("images", "-q"), 0, out=f"{image_id}\n")
    check("images takes a repository", n("images", "--format", "{{.Tag}}", "side"), 0, out="v0\nv1")
    check("or a name", n("images", "--format", "{{.Tag}}", "side:v1"), 0, out="v1\n")
    check("--filter reference takes a pattern", n("images", "--format", "{{.Tag}}", "--filter", "reference=si*:v1"), 0, out="v1\n")
    check("--digests shows them", n("images", "--digests"), 0, out="DIGEST")
    check("images refuses what it does not know", n("images", "--frob"), 125, err="images has no option")
    check("the noun may come first", n("image", "ls", "--format", "{{.Tag}}"), 0, out="v0\nv1")
    check("an image runs by its id", n("run", image_id, "by-id"), 0, out="hello, by-id")
    check("and is tagged by it", n("tag", image_id, "side:v2"), 0)
    check("rmi of an id with several names asks for -f", n("rmi", image_id), 125, err="is the id of an image with 3 names (side:v0, side:v1, side:v2)")
    check("rmi says what it untagged", n("rmi", "side:v2"), 0, out="Untagged: side:v2\n")
    shown = json.loads(n("inspect", "--format", "json", "side:v0")[1])
    expect("inspect --format json describes an image", shown["name"] == "side:v0" and shown["kind"] == "module" and shown["reach"] == [], repr(shown))
    check("inspect takes an id", n("inspect", image_id), 0, out="name      side:")
    check("inspect names what it looked for", n("inspect", "nowhere"), 125, err="nothing to inspect named 'nowhere'")
    removed = n("rmi", "-f", image_id)
    check("rmi -f of an id removes every name", removed, 0, out="Untagged: side:v0\nUntagged: side:v1\nDeleted: sha256:")
    check("image prune finds nothing more to remove", n("image", "prune", "-f"), 0, out="Total reclaimed space: 0B")


def login_checks(n, work):
    """A login is stored for one registry, after that registry took it, in a
    file only its owner reads, and is offered to no other registry."""
    auth = n.home / "auth.json"
    source = WASM / "hello.wasm"
    for bearer in (False, True):
        how = "a token" if bearer else "a login"
        heard, elsewhere_heard = [], []
        registry, _ = scratch_registry(login=("tide", "p:ss word"), bearer=bearer, seen=heard)
        other, _ = scratch_registry(seen=elsewhere_heard)
        name = f"{registry}/team/hello:v1"
        check(f"build for a registry that asks for {how}", n("build", "-t", name, source), 0)
        check(f"push without a login is refused ({how})", n("push", name), 125, err=f"nautra login {registry}")
        check(f"a wrong password is refused ({how})", n("login", "-u", "tide", "--password-stdin", registry, stdin="wrong\n"), 125, err="rejected the login")
        expect(f"and is not stored ({how})", not auth.exists() or registry not in auth.read_text())
        check(f"login ({how})", n("login", "-u", "tide", "--password-stdin", registry, stdin="p:ss word\n"), 0, out="Login Succeeded")
        expect("the logins are readable by their owner alone", auth.stat().st_mode & 0o777 == 0o600, oct(auth.stat().st_mode))
        expect("a login is kept under its registry", list(json.loads(auth.read_text())["auths"]) == [registry], auth.read_text())
        check(f"push as the stored login ({how})", n("push", name), 0, out="v1: digest: sha256:")
        check(f"another home has no login ({how})", n("pull", name, home=work / f"no-login-{bearer}"), 125, err="nautra login")
        check(f"the image is removed here ({how})", n("rmi", name), 0)
        check(f"run pulls it as the stored login ({how})", n("run", name, "login"), 0, out="hello, login", err="pulling")

        # The login belongs to the registry it was stored for.
        check("another registry is spoken to", n("build", "-t", f"{other}/team/hello:v1", source), 0)
        check("a push to another registry succeeds", n("push", f"{other}/team/hello:v1"), 0)
        expect("the other registry was offered nothing", elsewhere_heard == [], repr(elsewhere_heard))

        # The environment's login is one command's own, and comes first.
        check(f"the environment's login is used in place of the stored one ({how})", n("pull", name, env={"NAUTRA_USERNAME": "tide", "NAUTRA_PASSWORD": "stale"}), 125, err="rejected the login" if bearer else "access denied")
        check(f"logout ({how})", n("logout", registry), 0, out=f"Removing login credentials for {registry}")
        expect("the login is gone from the file", json.loads(auth.read_text())["auths"] == {}, auth.read_text())
        check(f"after logout the registry refuses again ({how})", n("pull", name), 125, err="nautra login")
        check(f"logout of nothing fails ({how})", n("logout", registry), 1, err="no login for")
        n("rmi", name, f"{other}/team/hello:v1")

    # A registry may name another host as the place for an upload. The login
    # is the registry's own, and does not go there with the blob.
    for bearer in (False, True):
        how = "a token" if bearer else "a login"
        heard_there = []
        there, kept_there = scratch_registry(seen=heard_there)
        registry, kept = scratch_registry(login=("tide", "p:ss word"), bearer=bearer, uploads_at=there)
        name = f"{registry}/team/hello:v1"
        n("build", "-t", name, source)
        check(f"login to a registry that keeps uploads elsewhere ({how})", n("login", "-u", "tide", "--password-stdin", registry, stdin="p:ss word\n"), 0, out="Login Succeeded")
        check(f"a push whose uploads go to another host succeeds ({how})", n("push", name), 0, out="digest: sha256:")
        expect(f"the blobs arrived there, and the login did not ({how})", len(kept_there) == 2 and kept == {} and heard_there == [], f"{len(kept_there)} blobs there, heard {heard_there!r}")
        closed, _ = scratch_registry(login=("someone", "else"), seen=heard_there)
        registry, _ = scratch_registry(login=("tide", "p:ss word"), bearer=bearer, uploads_at=closed)
        name = f"{registry}/team/hello:v1"
        n("build", "-t", name, source)
        n("login", "-u", "tide", "--password-stdin", registry, stdin="p:ss word\n")
        check(f"an upload host that asks for a login is not given the registry's ({how})", n("push", name), 125, err=f"to {closed}, which asks for a login")
        expect(f"and heard nothing ({how})", heard_there == [], repr(heard_there))

    # A token is asked for where the registry says, and a login goes with the
    # asking: not over plain http to another machine.
    registry, _ = scratch_registry(login=("tide", "p:ss word"), bearer=True, realm="http://192.0.2.1/token")
    check("a token service in plain http on another machine is not given the login", n("login", "-u", "tide", "--password-stdin", registry, stdin="p:ss word\n"), 125, err="which is not https")
    expect("and the login is not stored", registry not in auth.read_text(), auth.read_text())

    open_registry, _ = scratch_registry()
    check("a registry that asks nobody takes any login, and nautra says it was not checked", n("login", "-u", "anyone", open_registry, env={"NAUTRA_PASSWORD": "x"}), 0,
        out="Login Succeeded", err=f"{open_registry} asked for no login, so this one was stored without being checked")
    check("logout of it", n("logout", open_registry), 0)
    check("login needs a registry", n("login"), 125, err="login needs a registry")
    check("login takes a host, not a URL", n("login", "-u", "tide", "https://ghcr.io", stdin="x"), 125, err="is not a registry")
    check("login needs a user", n("login", "ghcr.io", stdin="x"), 125, err="login needs a user")
    check("a password is not taken from the command line", n("login", "-u", "tide", "-p", "secret", "ghcr.io"), 125, err="login takes no password on the command line")
    check("login needs a password", n("login", "-u", "tide", "ghcr.io"), 125, err="--password-stdin")


def documentation_checks(n):
    """The reference says what the binary says: each command's page shows the
    usage `nautra help COMMAND` prints, every command has a page, and every
    link between the pages leads somewhere."""
    docs = ROOT / "docs"
    cli = docs / "reference" / "cli"
    listed = set(re.findall(r"^  ([a-z]+) ", n("help")[1].split("A workload starts")[0], re.M))
    paged = {page.stem for page in cli.glob("*.md")} - {"README"}
    expect("every command the overview lists has a page, and no page is of a command that is gone", listed == paged, f"listed only: {sorted(listed - paged)}; paged only: {sorted(paged - listed)}")
    stale = []
    for command in sorted(paged):
        shown = re.search(r"## Usage\n\n```text\n(.*?)\n```", (cli / f"{command}.md").read_text(), re.S)
        if shown is None or shown.group(1) != n("help", command)[1].strip("\n"):
            stale.append(command)
    expect("each command's page shows its usage as nautra prints it", not stale, f"differs for: {stale}")

    broken = doc_links.broken_links()
    expect("every link between the documentation's pages leads somewhere", not broken, "; ".join(broken))


def published(n, *args, port, env=None):
    """nautra started with these arguments and left running, once `port` takes connections."""
    full = {"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}
    full.update(env or {})
    server = subprocess.Popen([n.binary, *map(str, args)], env=full, stderr=subprocess.PIPE, text=True)
    for _ in range(200):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0 or server.poll() is not None:
                break
        time.sleep(0.05)
    return server


def go_example_checks(n, work, built, examples):
    """examples/go: a filter, a file converter, and three tools behind one MCP endpoint."""
    wasm = lambda name: built / f"{name}.wasm"
    check("Go: a filter reads stdin with -i", n("run", "-i", wasm("wordfreq"), "3", stdin="the tide is in, the tide is out, the tide is in"), 0, out="     3  is\n     3  the\n     3  tide\n")
    check("Go: a filter without -i has no stdin and says so", n("run", wasm("wordfreq"), "3", stdin="the tide is in"), 1, err="a run reads stdin only with -i")

    brand, small = ROOT / "docs" / "assets" / "brand", work / "small"
    small.mkdir()
    convert = lambda *words, out="": n("run", "-v", f"{brand}:/in:ro", "-v", f"{small}:/out{out}", wasm("thumbnail"), *words)
    check("Go: a converter reads one directory and writes another", convert("/in/nautra-symbol.png", "/out/symbol.png", "128"), 0, out="png 1024x1024 -> /out/symbol.png 128x128")
    made = (small / "symbol.png").read_bytes() if (small / "symbol.png").exists() else b""
    expect("Go: what the converter wrote is a PNG of that size", made[:8] == b"\x89PNG\r\n\x1a\n" and made[16:24] == (128).to_bytes(4, "big") * 2, repr(made[:24]))
    check("Go: the converter writes a JPEG when the name says so", convert("/in/nautra-ogp.png", "/out/ogp.jpg", "200"), 0, out="-> /out/ogp.jpg 200x105")
    check("Go: the converter cannot write where it may only read", convert("/in/nautra-symbol.png", "/out/again.png", out=":ro"), 1, err="/out/again.png: Operation not permitted")
    check("Go: the converter cannot open a file outside its mounts", convert("/etc/passwd", "/out/x.png"), 1, err="open /etc/passwd")
    check("Go: nor by leaving a mount", convert("/in/../../../README.md", "/out/x.png"), 1, err="open /in/../../../README.md")
    expect("Go: and nothing was written for either", not (small / "x.png").exists() and not (small / "again.png").exists())

    # The example's own file, somewhere it can write, on a port that is free.
    tools = work / "mcp-tools"
    shutil.copytree(examples / "mcp-tools", tools, ignore=shutil.ignore_patterns("cmd", "calls.jsonl", "notes.md"))
    port = free_port()
    file = tools / "nautra.toml"
    file.write_text(file.read_text().replace('listen = "8000"', f'listen = "{port}"').replace("../../../target/wasm/go/", f"{built}/"))
    rows = n("run", "-i", "-v", f"{tools / 'data'}:/data:ro", wasm("csv_rows"), stdin='{"file": "tides.csv", "where": {"port": "Hakodate"}}')
    expect("Go: a tool is a command, tried by hand", rows[0] == 0 and [row["high"] for row in json.loads(rows[1] or "[]")] == ["04:12", "04:58"], repr(rows))
    check("Go: a tool given nothing can still compute", n("run", "-i", wasm("sha256"), stdin='{"text": "tide"}'), 0, out=hashlib.sha256(b"tide").hexdigest())
    check("Go: the example's tools are not published without the token it names", n("run", "-f", file), 125, err="MCP_TOKEN, which is not set")
    token = "example-token-0123456789abcdef"
    server = published(n, "run", "-f", file, port=port, env={"MCP_TOKEN": token})
    try:
        def ask(method, params=None, auth=token):
            headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {auth}"} if auth else {})}
            status, body, _ = call(port, json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}), path="/mcp", headers=headers)
            return status, json.loads(body).get("result", {}) if status == 200 else body

        def tool(name, **arguments):
            status, result = ask("tools/call", {"name": name, "arguments": arguments})
            return (result["isError"], result["content"][0]["text"]) if status == 200 else (None, result)

        expect("Go: the published tools refuse a caller without the token", ask("tools/list", auth=None)[0] == 401)
        status, listed = ask("tools/list")
        expect("Go: the three tools are listed", status == 200 and sorted(t["name"] for t in listed["tools"]) == ["add_note", "csv_rows", "sha256"], repr(listed))
        failed, text = tool("csv_rows", file="tides.csv", where={"port": "Kushiro"})
        expect("Go: the reading tool reads its data", failed is False and json.loads(text) == [{"port": "Kushiro", "date": "2026-12-10", "high": "02:51", "low": "09:14"}], text)
        expect("Go: the writing tool writes its notes", tool("add_note", text="Kushiro is high  at 02:51") == (False, "noted; 1 in all"))
        expect("Go: and they are on the host", (tools / "notes" / "notes.md").read_text() == "- Kushiro is high at 02:51\n")
        failed, text = tool("csv_rows", file="../notes/notes.md")
        expect("Go: the reading tool cannot read what the writing tool was given", failed is True and "Kushiro" not in text, text)
        failed, text = tool("sha256", text=7)
        expect("Go: a tool's arguments are held to its schema", failed is True and "is not of type" in text, text)
    finally:
        stop(server)
    audit = tools / "calls.jsonl"
    expect("Go: every call is on record, the refused one too", decided(audit, "tool", "allow", name="add_note") and decided(audit, "tool", "deny", name="sha256"))


def rust_example_checks(n, work, built, examples):
    """examples/rust: what a run can reach, two embedded databases, and an HTTP
    service with its state in one directory. All are WASI 0.2 components, so a
    failure is exit code 1 whatever the program meant."""
    wasm = lambda name: built / f"{name}.wasm"
    line = lambda what, found: f"{what:<20} {found}"
    data = work / "rust-data"
    shutil.copytree(examples / "sql" / "data", data)

    code, out, _ = n("run", wasm("reach"))
    expect("Rust: with nothing granted, nothing is reached", code == 0 and line("environment", "empty") in out and all(line(thing, "refused (") in out for thing in ["/", "/etc/passwd", "example.com:80"]), out)
    open_port, closed_port, audit = listener(), free_port(), work / "reach.jsonl"
    code, out, _ = n("run", "-e", "GREETING=hello", "-v", f"{data}:/data:ro", "--allow-net", f"127.0.0.1:{open_port}", "--audit", audit,
        wasm("reach"), "/data", "/data/tides.csv", "/etc/passwd", f"127.0.0.1:{open_port}", f"127.0.0.1:{closed_port}")
    expect("Rust: each grant opens what it names", code == 0 and all(expected in out for expected in [
        line("environment", "GREETING"), line("/data", "a directory, read-only: tides.csv"), line("/data/tides.csv", "a file of 172 bytes"),
        line(f"127.0.0.1:{open_port}", f"connected to 127.0.0.1:{open_port}: HTTP/1.0 ")]), out)
    expect("Rust: and nothing beside it", line("/etc/passwd", "refused (") in out and line(f"127.0.0.1:{closed_port}", "refused (") in out, out)
    expect("Rust: the refused connection is on record", decided(audit, "socket", "deny", address="127.0.0.1", port=closed_port) and decided(audit, "socket", "allow", port=open_port))
    code, out, _ = n("run", "-v", f"{data}:/data", wasm("reach"), "/data")
    expect("Rust: a directory mounted without :ro is writable, and the probe leaves nothing", line("/data", "a directory, writable: tides.csv") in out and not (data / ".reach").exists(), out)

    base = work / "kv-data"
    base.mkdir()
    kv = lambda *words, mode="": n("run", "-v", f"{base}:/data{mode}", wasm("kv"), *words)
    check("Rust: an embedded database before anything is set", kv("get", "port", mode=":ro"), 1)
    check("Rust: a value is set", kv("set", "port", "Hakodate"), 0)
    kv("set", "port:high", "04:12")
    kv("set", "tide", "in")
    check("Rust: and read back by a run given the directory read-only", kv("get", "port", mode=":ro"), 0, out="Hakodate\n")
    check("Rust: keys are listed by prefix", kv("list", "port", mode=":ro"), 0, out="port\tHakodate\nport:high\t04:12\n", absent="tide")
    check("Rust: a read-only run cannot change the database", kv("set", "port", "Otaru", mode=":ro"), 1, err="cannot be opened to write")
    check("Rust: which still holds what it held", kv("get", "port", mode=":ro"), 0, out="Hakodate\n")
    check("Rust: a key is removed", kv("del", "tide"), 0)
    check("Rust: once", kv("del", "tide"), 1)
    check("Rust: with no directory there is no database", n("run", wasm("kv"), "get", "port"), 1, err="run with -v DIR:/data")

    sql = lambda *words, mode="", stdin=None: n("run", *(["-i"] if stdin else []), "-v", f"{data}:/data{mode}", wasm("sql"), *words, stdin=stdin)
    check("Rust: SQL over a CSV file, read-only", sql("SELECT port, COUNT(*) AS days, MIN(high) AS earliest FROM tides GROUP BY port ORDER BY port", mode=":ro"), 0,
        out="port      days  earliest\nHakodate  2     04:12\nKushiro   1     02:51\nOtaru     2     03:36\n")
    check("Rust: a read-only run cannot insert", sql("INSERT INTO tides VALUES ('Nemuro', '2026-12-10', '02:10', '08:40')", mode=":ro"), 1, err="Operation not permitted")
    expect("Rust: and the file is as it was", (data / "tides.csv").read_bytes() == (examples / "sql" / "data" / "tides.csv").read_bytes())
    check("Rust: a run given the directory to write can", sql("INSERT INTO tides VALUES ('Nemuro', '2026-12-10', '02:10', '08:40')", "SELECT COUNT(*) AS n FROM tides"), 0, out="inserted 1\nn\n6\n")
    check("Rust: statements are read from stdin with -i", sql(stdin="CREATE TABLE notes (id INTEGER, text TEXT);\nINSERT INTO notes VALUES (1, 'high water at 04:12'), (2, NULL);\nSELECT * FROM notes;\n"), 0,
        out="created\ninserted 2\nid  text\n1   high water at 04:12\n2\n")
    expect("Rust: a new table is a new file on the host", (data / "notes.csv").exists())
    check("Rust: SQL with no directory says what to grant", n("run", wasm("sql"), "SELECT 1"), 1, err="run with -v DIR:/data")

    notes, port = work / "notes-data", free_port()
    notes.mkdir()
    check("Rust: an HTTP service is told apart from a command", n("run", wasm("notes-api")), 125, err="this is an HTTP service: publish it with -p, for example `nautra run -p 8080:80 ")
    server = published(n, "run", "-p", f"{port}:80", "-v", f"{notes}:/data", wasm("notes-api"), port=port)
    try:
        expect("Rust: a service with nothing kept yet", call(port, method="GET", path="/notes")[:2] == (200, ""))
        expect("Rust: a note is kept", call(port, "high water at 04:12", path="/notes")[:2] == (201, "noted; 1 in all\n"))
        expect("Rust: and another, its spaces put right", call(port, "low   water\nat 10:47", path="/notes")[:2] == (201, "noted; 2 in all\n"))
        expect("Rust: the notes are listed", call(port, method="GET", path="/notes")[:2] == (200, "high water at 04:12\nlow water at 10:47\n"))
        expect("Rust: an empty note is refused", call(port, "", path="/notes")[0] == 400)
        expect("Rust: a note that is too long is refused", call(port, "a" * 6000, path="/notes")[0] == 413)
        expect("Rust: another method is refused", call(port, method="DELETE", path="/notes")[0] == 405)
        expect("Rust: another path is not there", call(port, method="GET", path="/elsewhere")[0] == 404)
    finally:
        stop(server)
    expect("Rust: the service's state is one file on the host", (notes / "notes.txt").read_text() == "high water at 04:12\nlow water at 10:47\n")
    server = published(n, "run", "-p", f"{port}:80", "-v", f"{notes}:/data:ro", wasm("notes-api"), port=port)
    try:
        expect("Rust: started again read-only, the service has its notes", call(port, method="GET", path="/notes")[:2] == (200, "high water at 04:12\nlow water at 10:47\n"))
        status, body, _ = call(port, "x", path="/notes")
        expect("Rust: and cannot be made to write", status == 500 and "not read-only" in body, f"{status} {body!r}")
    finally:
        stop(server)

    # Each example's Nautrafile packages it, and the image says what it asks for.
    for name, asks in [("reach", None), ("kv", "-v <dir>:/data"), ("sql", "-v <dir>:/data"), ("notes-api", "-v <dir>:/data")]:
        check(f"Rust: {name} builds as an image", n("build", "-t", f"examples/{name}", examples / name), 0, out=f"examples/{name}:latest")
        if asks:
            check(f"Rust: {name}'s image says what it asks for", n("inspect", f"examples/{name}"), 0, out=f"asks for  {asks}")
    check("Rust: an example runs by its image's name", n("run", "-v", f"{base}:/data:ro", "examples/kv", "get", "port"), 0, out="Hakodate\n")


def sqlite_example_checks(n, work, built, examples):
    """examples/rust/sqlite: SQLite itself, compiled for WASI. The file it
    writes is the one the host's SQLite reads, and built for WASI its lock is
    a directory beside the database."""
    wasm, base = built / "sqlite.wasm", work / "sqlite-data"
    base.mkdir()
    sqlite = lambda *words, mode="", stdin=None: n("run", *(["-i"] if stdin else []), "-v", f"{base}:/data{mode}", wasm, "/data/tides.db", *words, stdin=stdin)
    held = lambda: sqlite3.connect(base / "tides.db").execute("SELECT COUNT(*), GROUP_CONCAT(port, ' ') FROM (SELECT DISTINCT port FROM tides ORDER BY port)").fetchone()

    check("SQLite: statements from stdin make a database", sqlite(stdin=(examples / "sqlite" / "tides.sql").read_text()), 0, out="changed 5\n")
    check("SQLite: a run given the directory read-only asks", sqlite("SELECT port, COUNT(*) AS days, MIN(high) AS earliest FROM tides GROUP BY port ORDER BY port", mode=":ro"), 0,
        out="port      days  earliest\nHakodate  2     04:12\nKushiro   1     02:51\nOtaru     2     03:36\n")
    expect("SQLite: the host's SQLite reads the file the run wrote", held() == (3, "Hakodate Kushiro Otaru"), held())
    before = (base / "tides.db").read_bytes()
    check("SQLite: a read-only run cannot write", sqlite("DELETE FROM tides", mode=":ro"), 1, err="attempt to write a readonly database")
    expect("SQLite: and the file is as it was, with nothing left beside it", (base / "tides.db").read_bytes() == before and sorted(path.name for path in base.iterdir()) == ["tides.db"])
    check("SQLite: statements that say so are one transaction", sqlite(
        "BEGIN; UPDATE tides SET high = '04:15' WHERE port = 'Hakodate' AND date = '2026-12-10'; INSERT INTO tides VALUES ('Nemuro', '2026-12-10', '02:10', '08:40'); COMMIT",
        "SELECT port, high FROM tides WHERE date = '2026-12-10' ORDER BY high"), 0,
        out="changed 1\nchanged 1\nport      high\nNemuro    02:10\nKushiro   02:51\nOtaru     03:36\nHakodate  04:15\n")
    check("SQLite: a transaction that fails", sqlite("BEGIN; DELETE FROM tides; INSERT INTO tides VALUES ('Otaru', NULL, NULL, NULL); COMMIT"), 1, err="NOT NULL constraint failed: tides.date")
    check("SQLite: leaves the file as it was", sqlite("SELECT COUNT(*) AS n FROM tides", mode=":ro"), 0, out="n\n6\n")

    # A database made on the host, read by a run.
    made = sqlite3.connect(base / "host.db")
    made.execute("CREATE TABLE ports (name TEXT, berths INTEGER)")
    made.executemany("INSERT INTO ports VALUES (?, ?)", [("Hakodate", 12), ("Otaru", 7)])
    made.commit()
    made.close()
    check("SQLite: a run reads a database the host made", n("run", "-v", f"{base}:/data:ro", wasm, "/data/host.db", "SELECT name, berths FROM ports ORDER BY berths"), 0, out="name      berths\nOtaru     7\nHakodate  12\n")

    # Runs that write the same file at the same moment take turns.
    sqlite("CREATE TABLE log (who TEXT, i INTEGER)")
    writers = [subprocess.Popen([n.binary, "run", "-v", f"{base}:/data", str(wasm), "/data/tides.db", "; ".join(f"INSERT INTO log VALUES ('{who}', {i})" for i in range(10))],
        env={"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for who in "abcd"]
    said = [(writer.communicate(timeout=60)[0], writer.returncode) for writer in writers]
    expect("SQLite: four runs writing one file at once all finish", all(code == 0 for _, code in said), said)
    check("SQLite: and every row of each is there, in a file that is whole", sqlite("SELECT COUNT(*) AS n FROM log", "PRAGMA integrity_check", mode=":ro"), 0, out="n\n40\nintegrity_check\nok\n")

    # The lock is a directory beside the database; one left behind holds every run off.
    (base / "tides.db.lock").mkdir()
    began = time.time()
    check("SQLite: a lock left behind is named", sqlite("SELECT COUNT(*) AS n FROM tides"), 1, err="database is locked: another run holds /data/tides.db.lock")
    expect("SQLite: after the run waited for it", 4 < time.time() - began < 20, f"{time.time() - began:.1f} s")
    check("SQLite: but a read-only run takes no lock", sqlite("SELECT COUNT(*) AS n FROM tides", mode=":ro"), 0, out="n\n6\n")
    (base / "tides.db.lock").rmdir()
    check("SQLite: with the lock gone the file is used again", sqlite("SELECT COUNT(*) AS n FROM tides"), 0, out="n\n6\n")

    check("SQLite: with no directory there is no file to open", n("run", wasm, "/data/tides.db", "SELECT 1"), 1, err="is its directory on the run line?")
    check("SQLite: a read-only directory holds no new database", n("run", "-v", f"{base}:/data:ro", wasm, "/data/new.db", "SELECT 1"), 1, err="unable to open database file")
    check("SQLite: with no statement, the usage", n("run", "-v", f"{base}:/data", wasm, "/data/tides.db"), 1, err="usage: sqlite FILE")
    check("SQLite: builds as an image", n("build", "-t", "examples/sqlite", examples / "sqlite"), 0, out="examples/sqlite:latest")
    check("SQLite: whose image says what it asks for", n("inspect", "examples/sqlite"), 0, out="asks for  -v <dir>:/data")


def duckdb_example_checks(n, work, built, examples):
    """examples/rust/duckdb: DuckDB itself, compiled for WASI. The binary is
    43 MB; the first run compiles it, and the rest load what was kept."""
    wasm, base, csv = built / "duckdb.wasm", work / "duckdb-data", examples / "sql" / "data"
    base.mkdir()
    duckdb = lambda *words, mode="", stdin=None: n("run", *(["-i"] if stdin else []), "-v", f"{csv}:/in:ro", "-v", f"{base}:/data{mode}", wasm, *words, stdin=stdin)
    left = lambda: sorted(path.name for path in base.iterdir())

    check("DuckDB: a CSV file is a table as it stands", duckdb(":memory:", "SELECT port, COUNT(*) AS days, MIN(high) AS earliest FROM '/in/tides.csv' GROUP BY port ORDER BY port", mode=":ro"), 0,
        out="port      days  earliest\nHakodate  2     04:12:00\nKushiro   1     02:51:00\nOtaru     2     03:36:00\n")
    check("DuckDB: statements from stdin make a database, and answers leave as files", duckdb("/data/tides.duckdb", stdin=(
        "CREATE TABLE tides AS FROM '/in/tides.csv';\n"
        "INSERT INTO tides VALUES ('Nemuro', '2026-12-10', '02:10', '08:40'); -- one more; port\n"
        "COPY (SELECT port, COUNT(*) AS days FROM tides GROUP BY ALL ORDER BY ALL) TO '/data/days.csv' (HEADER);\n"
        "COPY tides TO '/data/tides.parquet';\n")), 0, out="Count\n5\nCount\n1\nCount\n4\nCount\n6\n")
    made = ["days.csv", "tides.duckdb", "tides.parquet"]
    expect("DuckDB: its files are there, and the lock it held is gone", left() == made, left())
    # Compiled once, by the first run above, and loaded since (ADR-0009).
    began = time.monotonic()
    check("DuckDB: a run after the first", duckdb(":memory:", "SELECT 42 AS answer"), 0, out="answer\n42\n")
    took = time.monotonic() - began
    expect(f"DuckDB: starts in under a second once its code is kept ({took:.2f} s)", took < 1.0, f"{took:.2f} s")
    expect("DuckDB: the CSV file it wrote", (base / "days.csv").read_text() == "port,days\nHakodate,2\nKushiro,1\nNemuro,1\nOtaru,2\n", (base / "days.csv").read_text() if (base / "days.csv").exists() else "no file")
    before = (base / "tides.duckdb").read_bytes()
    check("DuckDB: a run given the directory read-only cannot write", duckdb("/data/tides.duckdb", "DELETE FROM tides", mode=":ro"), 1, err="read-only mode")
    expect("DuckDB: the file is as it was, with nothing left beside it", (base / "tides.duckdb").read_bytes() == before and left() == made, left())

    # WASI has no file locks; the program's own is a directory beside the database.
    writers = [subprocess.Popen([n.binary, "run", "-v", f"{base}:/data", str(wasm), "/data/tides.duckdb", f"INSERT INTO tides SELECT '{who}', DATE '2026-12-12', NULL, NULL FROM range(500)"],
        env={"PATH": os.environ["PATH"], "HOME": str(n.home), "NAUTRA_HOME": str(n.home)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for who in "ab"]
    said = [(writer.communicate(timeout=110)[0], writer.returncode) for writer in writers]
    expect("DuckDB: two runs writing one database at once both finish", all(code == 0 for _, code in said), said)
    (base / "tides.duckdb.lock").mkdir()
    check("DuckDB: a lock left behind is named, after the run waited for it", duckdb("/data/tides.duckdb", "SELECT 1"), 1, err="database is locked: another run holds /data/tides.duckdb.lock")
    (base / "tides.duckdb.lock").rmdir()
    check("DuckDB: with the lock gone, a read-only run finds every row of both, and asks the Parquet file",
        duckdb("/data/tides.duckdb", "SELECT COUNT(*) AS n FROM tides", "SELECT date, port, high, RANK() OVER (PARTITION BY date ORDER BY high) AS turn FROM '/data/tides.parquet' ORDER BY date, turn", mode=":ro"), 0,
        out="n\n1006\ndate        port      high      turn\n2026-12-10  Nemuro    02:10:00  1\n2026-12-10  Kushiro   02:51:00  2\n2026-12-10  Otaru     03:36:00  3\n2026-12-10  Hakodate  04:12:00  4\n2026-12-11  Otaru     04:20:00  1\n2026-12-11  Hakodate  04:58:00  2\n")

    check("DuckDB: builds as an image", n("build", "-t", "examples/duckdb", examples / "duckdb"), 0, out="examples/duckdb:latest")
    check("DuckDB: whose image says what it asks for", n("inspect", "examples/duckdb"), 0, out="asks for  -v <dir>:/data")


def language_example_checks(n, work):
    """The examples in other languages than Almide, each held to what its
    README shows. They are built with toolchains the rest of the suite does
    not need (`bash scripts/build-examples.sh go rust`), so a language that
    was not built is skipped, and said to be. So is an example over a C
    library, which is built only with a wasi-sdk besides."""
    examples = ROOT / "examples"
    for language, checks, first in [("go", go_example_checks, "wordfreq"), ("rust", rust_example_checks, "reach")]:
        built = WASM / language
        if (built / f"{first}.wasm").exists():
            checks(n, work, built, examples / language)
        else:
            print(f"skip  the {language.capitalize()} examples (not built: bash scripts/build-examples.sh {language})")
    for name, checks in [("sqlite", sqlite_example_checks), ("duckdb", duckdb_example_checks)]:
        if (WASM / "rust" / f"{name}.wasm").exists():
            checks(n, work, WASM / "rust", examples / "rust")
        else:
            print(f"skip  the {name} example (not built: WASI_SDK_PATH=... bash scripts/build-examples.sh rust)")
    if (WASM / "go" / "wordfreq.wasm").exists():
        for name, asks in [("wordfreq", None), ("thumbnail", "-v <dir>:/in, -v <dir>:/out")]:
            check(f"Go: {name} builds as an image", n("build", "-t", f"examples/{name}", examples / "go" / name), 0, out=f"examples/{name}:latest")
            if asks:
                check(f"Go: {name}'s image says what it asks for", n("inspect", f"examples/{name}"), 0, out=f"asks for  {asks}")


def redis(port, *words, typed=None):
    """One command to a server that speaks the Redis protocol on this machine,
    and its answer as the bytes that came back. `typed` sends a line as a
    person would type it."""
    sent = typed.encode() if typed is not None else b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(str(word).encode()), str(word).encode()) for word in words)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
        client.sendall(sent)
        client.settimeout(1)
        answer = b""
        try:
            while not answer.endswith(b"\r\n") or answer.count(b"\r\n") < (2 if answer[:1] == b"$" and answer[:3] != b"$-1" else 1):
                part = client.recv(65536)
                if not part:
                    break
                answer += part
        except socket.timeout:
            pass
        return answer.decode()


def listen_checks(n, work):
    """A port published for a workload that holds a socket itself (ADR-0007,
    ADR-0008). The guest is examples/rust/kv-server, a key-value server that
    speaks the Redis protocol. No Almide guest holds a socket, so where the Rust
    examples were not built these are skipped, and said to be."""
    built, examples = WASM / "rust", ROOT / "examples" / "rust"
    if not (built / "kv-server.wasm").exists():
        print("skip  a workload that listens (not built: bash scripts/build-examples.sh rust)")
        return
    wasm, data, port, other = built / "kv-server.wasm", work / "kv-server-data", free_port(), free_port()
    data.mkdir()
    here = f"127.0.0.1:{port}"

    check("listen: with no grant there is nowhere to listen", n("run", wasm, here), 1, err=f"cannot listen on {here}: Permission denied")
    check("listen: a workload that listens runs in the background", n("run", "-d", "--name", "kv", "-p", f"{port}:{port}", "-v", f"{data}:/data", wasm, here), 0)
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    check("listen: ps shows where it listens", n("ps"), 0, out=here)
    check("listen: it says so itself", n("logs", "kv"), 0, out=f"kv-server: listening on {here}; 0 keys from /data/kv.log")
    expect("listen: a client's command is answered", redis(port, "SET", "port", "Hakodate") == "+OK\r\n" and redis(port, "GET", "port") == "$8\r\nHakodate\r\n", redis(port, "GET", "port"))
    # Two clients with their connections open at once, one thread to serve them.
    first, second = socket.create_connection(("127.0.0.1", port), timeout=5), socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        said = []
        for client in (first, second, first, second):
            client.sendall(b"INCR visits\r\n")
            said.append(client.recv(100))
        expect("listen: two clients at once are served in turn by one loop", said == [b":1\r\n", b":2\r\n", b":3\r\n", b":4\r\n"], repr(said))
        first.sendall(b"*2\r\n$3\r\nGET\r\n$4\r\npo")
        time.sleep(0.2)
        first.sendall(b"rt\r\n")
        expect("listen: a command that arrives in two pieces is one command", first.recv(100) == b"$8\r\nHakodate\r\n")
    finally:
        first.close()
        second.close()
    check("listen: the run is stopped like any other", n("stop", "kv"), 0, out="kv")
    with socket.socket() as probe:
        expect("listen: and its port is free again", probe.connect_ex(("127.0.0.1", port)) != 0)
    check("listen: and started again", n("start", "kv"), 0, out="kv")
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    expect("listen: what it kept in its directory is there again", redis(port, "GET", "visits") == "$1\r\n4\r\n" and "2 keys from /data/kv.log" in n("logs", "kv")[1], redis(port, "GET", "visits") + n("logs", "kv")[1])
    check("listen: the run is removed", n("rm", "-f", "kv"), 0)

    server = published(n, "run", "-p", f"{port}:{port}", "-v", f"{data}:/data:ro", wasm, here, port=port)
    try:
        expect("listen: given its directory read-only, it answers", redis(port, "GET", "port") == "$8\r\nHakodate\r\n")
        expect("listen: and keeps nothing new", redis(port, "SET", "port", "Otaru").startswith("-ERR /data is read-only") and redis(port, "GET", "port") == "$8\r\nHakodate\r\n", redis(port, "SET", "port", "Otaru"))
    finally:
        stop(server)

    # What the grant holds: the address and the port it names, and nothing else.
    # As in Docker: the workload binds its own port on any address, and the
    # line says where on this machine that is (ADR-0008).
    server = published(n, "run", "-p", f"{port}:6379", wasm, "0.0.0.0:6379", port=port)
    try:
        expect("listen: a server on every address and its own port is reached at the port the line names", redis(port, typed="PING\r\n") == "+PONG\r\n")
        with socket.socket() as probe:
            expect("listen: and on this machine alone", probe.connect_ex(("127.0.0.1", 6379)) != 0)
        if sys.platform.startswith("linux"):
            bound = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True).stdout
            expect("listen: the socket is bound to 127.0.0.1 and the line's port, whatever the workload asked", f"127.0.0.1:{port} " in bound and f"0.0.0.0:{port} " not in bound, bound)
    finally:
        stop(server)
    check("listen: the workload is told the address it asked for", n("run", "-d", "--name", "mapped", "-p", f"{port}:6379", wasm, "0.0.0.0:6379"), 0)
    for _ in range(100):
        if "listening on" in n("logs", "mapped")[1]:
            break
        time.sleep(0.05)
    check("listen: and says it listens there", n("logs", "mapped"), 0, out="kv-server: listening on 0.0.0.0:6379")
    check("listen: port says where it is reached", n("port", "mapped"), 0, out=f"6379/tcp -> {here}")
    n("rm", "-f", "mapped")
    check("listen: another port is not the one granted", n("run", "-p", f"{port}:{port}", wasm, f"127.0.0.1:{other}"), 1,
        err=f"nautra: the workload asked to listen on 127.0.0.1:{other}, which this run does not let it: publish the port with -p {other}:{other}")
    audit = work / "listen.jsonl"
    server = published(n, "run", "-p", f"0.0.0.0:{port}:{port}", "--audit", audit, wasm, here, port=port)
    try:
        expect("listen: a grant of every address lets it bind one of them", redis(port, typed="PING\r\n") == "+PONG\r\n")
    finally:
        stop(server)
    expect("listen: the bind, the listen and each connection are on record",
        decided(audit, "socket", "allow", use="TcpBind", port=port) and decided(audit, "socket", "allow", use="TcpListen", port=port) and decided(audit, "socket", "allow", use="TcpAccept", address="127.0.0.1"), audit.read_text())
    open_port, reach_audit = listener(), work / "listen-reach.jsonl"
    code, out, _ = n("run", "-p", f"{port}:{port}", "--audit", reach_audit, built / "reach.wasm", f"127.0.0.1:{open_port}")
    expect("listen: a run that may listen may still go nowhere", code == 0 and f"{'127.0.0.1:' + str(open_port):<20} refused (" in out and decided(reach_audit, "socket", "deny", port=open_port), out)

    # The line is read before anything runs.
    check("listen: a name is not an address to bind", n("run", "-p", f"localhost:{port}:{port}", wasm), 125, err="'localhost', which is not an address")
    check("listen: a port of the workload is published once", n("run", "-p", f"{port}:6379", "-p", f"{other}:6379", wasm), 125, err="the workload's port is named by more than one -p")
    check("listen: one port alone is not read as anything", n("run", "-p", port, wasm), 125, err=f"'-p {port}' names one port, and a published port has two sides, the port of this machine and then the workload's own: write -p {port}:{port}")
    check("listen: the old word for it is gone", n("run", "--allow-listen", port, wasm), 125, err="unknown option '--allow-listen'")
    check("listen: connections from outside are not in a record", n("run", "--record", work / "listen-record.jsonl", "-p", f"{port}:{port}", wasm), 125, err="which a record cannot replay")
    check("listen: an HTTP service has the port of HTTP", n("run", "-p", f"{port}:{port}", built / "notes-api.wasm"), 125, err=f"its port is 80, the port of HTTP, and -p {here}:{port} names {port}. Write -p {port}:80")
    check("listen: an image that declares no listening is told the run is wider", n("run", "-p", f"{port}:{port}", WASM / "declared.wasm"), 1, err=f"this run grants more than the image declares: -p {here}:{port}")

    # In a composition file, and in what an image asks for.
    file = work / "listen.toml"
    file.write_text(f'[agent]\nimage = "{wasm}"\nargs = ["{here}"]\npublish = ["{port}:{port}"]\n')
    server = published(n, "run", "-f", file, port=port)
    try:
        expect("listen: a composition file names the ports its workload is published on", redis(port, typed="PING\r\n") == "+PONG\r\n")
    finally:
        stop(server)
    file.write_text(f'[agent]\nimage = "{wasm}"\n[tools.t]\nimage = "{WASM / "upper.wasm"}"\npublish = "{port}:{port}"\n')
    check("listen: a tool is a call that ends, and has no port", n("run", "-f", file), 125, err="unknown key 'publish' in [tools.t]")
    file.write_text(f'[agent]\nimage = "{wasm}"\npublish = "{port}:{port}"\n[invoke]\nlisten = "{other}"\n')
    check("listen: a workload run once for each request does not stay to listen", n("run", "-f", file), 125, err="A file has one or the other")
    file.write_text(f'[agent]\nimage = "{wasm}"\nlisten = ["{port}"]\n')
    check("listen: a file has one word for a port too", n("run", "-f", file), 125, err="unknown key 'listen' in [agent]")
    check("listen: the example builds as an image", n("build", "-t", "examples/kv-server", examples / "kv-server"), 0, out="examples/kv-server:latest")
    check("listen: its image says what it asks for", n("inspect", "examples/kv-server"), 0, out="asks for  -v <dir>:/data, -p 6379:6379")
    check("listen: and a run that gives it nothing is told", n("run", "examples/kv-server"), 1, err="this image asks for grants this run does not give: -v <dir>:/data  -p 6379:6379")
    shown = json.loads(n("inspect", "--format", "json", "examples/kv-server")[1])
    expect("listen: inspect --json has what it asks for", shown["wants"]["ports"] == ["6379"], repr(shown.get("wants")))


def compiled_cache_checks(n, wasm):
    """A guest's compiled code is kept between runs (ADR-0009), and loaded
    only from what the user alone can write."""
    kept = n.home / "cache" / "compiled"
    check("cache: a run keeps its guest's compiled code", n("run", wasm("hello"), "kept"), 0, out="hello, kept")
    files = sorted(kept.glob("*.cwasm"))
    expect("cache: one file, for this guest and this engine", len(files) == 1 and files[0].name.startswith("module-"), repr(files))
    if os.name == "posix":
        expect("cache: the directory is the user's alone", stat.S_IMODE(kept.stat().st_mode) == 0o700, oct(kept.stat().st_mode))
        expect("cache: and so is the file", stat.S_IMODE(files[0].stat().st_mode) == 0o600, oct(files[0].stat().st_mode))
    check("cache: the next run loads it", n("run", wasm("hello"), "again"), 0, out="hello, again")
    # A file another user could have written is not loaded: it is compiled
    # anew, and the file replaced by one of the user's own.
    files[0].chmod(0o666)
    check("cache: a file others can write is passed over", n("run", wasm("hello"), "anew"), 0, out="hello, anew")
    expect("cache: and replaced by the user's own", stat.S_IMODE(files[0].stat().st_mode) == 0o600, oct(files[0].stat().st_mode))
    files[0].write_bytes(b"not native code at all")
    files[0].chmod(0o600)
    check("cache: a file that does not load is passed over", n("run", wasm("hello"), "still"), 0, out="hello, still")
    expect("cache: and made again", files[0].stat().st_size > 1000, files[0].stat().st_size)
    other = n.home / "elsewhere"
    other.mkdir()
    target = other / files[0].name
    target.write_bytes(files[0].read_bytes())
    files[0].unlink()
    files[0].symlink_to(target)
    check("cache: a link is not followed", n("run", wasm("hello"), "linked"), 0, out="hello, linked")
    expect("cache: and is replaced by a file", not files[0].is_symlink(), files[0])
    check("cache: system df counts it as the build cache", n("system", "df"), 0, out="Build Cache    1")
    check("cache: builder prune empties it", n("builder", "prune", "-f"), 0, out="Total reclaimed space: ")
    expect("cache: and nothing is kept", not kept.exists() or not any(kept.iterdir()))
    check("cache: NAUTRA_NO_CACHE keeps nothing", n("run", wasm("hello"), "uncached", env={"NAUTRA_NO_CACHE": "1"}), 0, out="hello, uncached")
    expect("cache: and nothing was kept", not kept.exists() or not any(kept.iterdir()))


def staged_checks(n, wasm, work):
    """A directory given as staged: the workload changes a copy, and the
    changes wait until they are applied or dropped (ADR-0012)."""
    base = work / "staged"
    data = base / "data"
    data.mkdir(parents=True)
    (data / "in.txt").write_text("hello")
    (data / "kept").mkdir()
    (data / "kept" / "x").write_text("x")
    before = sorted(str(p.relative_to(data)) for p in data.rglob("*"))

    def waiting(*words):
        code, out, err = n(*words)
        found = re.search(r"nautra apply ([0-9a-f]{12})", err)
        return (code, out, err), found[1] if found else ""

    run = ["run", "-v", f"{data}:/data:staged", wasm("files")]
    got, stage = waiting(*run)
    check("staged: a workload writes as with rw", got, 0, out="copied 5 characters", err="1 change waiting")
    expect("staged: the directory is as it was", sorted(str(p.relative_to(data)) for p in data.rglob("*")) == before)
    check("staged: the runs whose changes wait are listed", n("diff"), 0, out=stage)
    check("staged: a run's changes are shown", n("diff", stage), 0, out=f"A {data}/out.txt\n")
    check("staged: what it shows is found by the start of the id", n("diff", stage[:5]), 0, out="A ")
    expect("staged: what is kept about it is the user's alone", stat.S_IMODE(os.stat(n.home / "staged" / stage).st_mode) == 0o700)
    check("staged: changes are applied", n("apply", stage), 0, out="1 change applied")
    expect("staged: and are in the directory", (data / "out.txt").read_text() == "HELLO" and not (n.home / "staged" / stage).exists())
    check("staged: applied once", n("apply", stage), 125, err="no changes are waiting")

    check("staged: a run that changes nothing leaves nothing", n(*run), 0, absent="waiting")
    expect("staged: no copy stays behind", list((n.home / "staged").iterdir()) == [])

    (data / "in.txt").write_text("hello again")
    got, stage = waiting(*run)
    check("staged: a changed file is a change", n("diff", stage), 0, out=f"C {data}/out.txt\n")
    check("staged: changes are dropped", n("discard", stage), 0, out=stage)
    expect("staged: and the file is as it was", (data / "out.txt").read_text() == "HELLO")

    got, stage = waiting(*run)
    (data / "out.txt").write_text("mine, since")
    check("staged: a file changed here since is not written over", n("apply", stage), 125, err="changed here since the run began")
    expect("staged: and nothing was applied", (data / "out.txt").read_text() == "mine, since")
    check("staged: the reason is with the change", n("diff", stage), 0, out="(it was changed here since the run began)")
    n("discard", stage)

    check("staged: :ro and :staged are modes, others are not", n("run", "-v", f"{data}:/data:later", wasm("files")), 125, err="use ro, rw or staged")
    check("staged: a directory with nautra's own in it is refused", n("run", "-v", f"{n.home.parent}:/data:staged", wasm("files")), 125, err="holds nautra's own directory")
    expect("staged: and leaves nothing", list((n.home / "staged").iterdir()) == [])

    check("staged: a background run", n("run", "-d", "--name", "later", "-v", f"{data}:/data:staged", wasm("files")), 0)
    n("wait", "later")
    check("staged: its changes are found by its name", n("diff", "later"), 0, out=f"C {data}/out.txt\n")
    check("staged: forgetting the run keeps its changes", n("rm", "later"), 0)
    code, out, _ = n("diff")
    stage = next((line.split()[0] for line in out.splitlines()[1:]), "")
    check("staged: they are applied by its id", n("apply", stage), 0, out="1 change applied")
    expect("staged: the background run's file is here", (data / "out.txt").read_text() == "HELLO AGAIN")

    (base / "tool.toml").write_text(f'[agent]\nimage = "{wasm("toolcall")}"\n[tools.t]\nimage = "{wasm("files")}"\ndescription = "x"\nmounts = ["{data}:/data:staged"]\n')
    check("staged: not for a tool", n("run", "-f", base / "tool.toml"), 125, err="only the workload of a run has staged directories")


def docker_line_checks(n, wasm, work):
    """The run line is Docker's where Docker has the word (ADR-0008): its
    spellings are read, an option that asks for what every run here already
    is changes nothing, and one that asks for more is refused with the
    reason."""
    hello = wasm("hello")
    check("docker: one-letter options go together", n("run", "-it", hello, stdin=""), 0, out="hello, world")
    check("docker: in either order, with others", n("run", "--rm", "-ti", "-m64m", hello, stdin=""), 0, out="hello, world")
    check("docker: a letter that is no option is refused as written", n("run", "-ix", hello), 125, err="unknown option '-ix'")
    check("docker: after the image a word is the workload's", n("run", hello, "-it", "--privileged"), 0, out="-it")
    check("docker: an option's value is never read as an option", n("run", "-e", "-t", hello), 0, out="hello, world")
    check("docker: a switch may say true or false", n("run", "--detach=false", "--rm=true", "--tty=false", hello), 0, out="hello, world")
    check("docker: and nothing else", n("run", "--rm=maybe", hello), 125, err="--rm is given or not")
    check("docker: -h with a value is a host name, which a workload has none of", n("run", "-h", "box", hello), 0, out="hello, world")
    check("docker: -h alone still asks for the usage", n("run", "-h"), 0, out="Usage: nautra run")

    held = ["-t", "--init", "--read-only", "--cap-drop", "ALL", "--user", "1000:1000", "--hostname", "box", "--network", "none", "--security-opt", "no-new-privileges",
        "--platform", "wasi/wasm", "--runtime", "io.containerd.wasmtime.v1", "--restart", "no", "--pids-limit", "8", "--ipc=none", "--expose", "80"]
    check("docker: what every run already is changes nothing", n("run", "--rm", *held, hello), 0, out="hello, world")
    for line, why in [
        (["--privileged"], "there is nothing of the machine to add to it"),
        (["--cap-add", "NET_ADMIN"], "there is nothing of the machine to add to it"),
        (["--network", "host"], "--network host: a workload has no network of its own to join"),
        (["--platform", "linux/amd64"], "--platform linux/amd64: nautra runs WebAssembly"),
        (["--runtime", "runc"], "--runtime runc: nautra runs a workload on Wasmtime"),
        (["--security-opt", "seccomp=unconfined"], "there is nothing to lift"),
        (["--pid", "host"], "--pid host has nothing to join"),
        (["--cpus", "2"], "unknown option '--cpus': nautra holds no share of a processor; --fuel N is a ceiling on executed instructions"),
        (["--memory-swap", "1g"], "-m SIZE is its ceiling"),
        (["--restart", "always"], "--restart always: nothing restarts a run yet"),
        (["--entrypoint", "sh"], "which is its own entry point"),
        (["--label", "tier=web"], "a run carries no labels yet"),
        (["--tmpfs", "/tmp"], "nothing else is mounted"),
        (["--add-host", "db:10.0.0.5"], "name each destination it may reach with --allow-net HOST:PORT"),
    ]:
        check(f"docker: {' '.join(line)} is refused, and says why", n("run", *line, hello), 125, err=why)

    check("docker: --mount type=bind is -v", n("run", "--mount", f"type=bind,source={work / 'no-such-dir'},target=/data,readonly", hello), 125, err=f"cannot mount '{work / 'no-such-dir'}': it is not a directory")
    check("docker: nautra keeps no volumes to mount", n("run", "--mount", "type=volume,source=data,target=/data", hello), 125, err="only a directory of this machine is mounted (type=bind)")
    check("docker: a mount names both sides", n("run", "--mount=type=bind,target=/data", hello), 125, err="a bind mount names both sides")

    check("docker: a foreground run is named when it is to leave nothing", n("run", "--rm", "--name", "once", hello), 0, out="hello, world")
    check("docker: and not when it would have to stay", n("run", "--name", "once", hello), 125, err="a foreground run leaves nothing behind: add -d")
    check("docker: --pull never runs what is here", n("run", "--pull", "never", "-q", hello), 0, out="hello, world")
    check("docker: and fetches nothing that is not", n("run", "--pull", "never", "registry.invalid/acme/app:1"), 125, err="no image named registry.invalid/acme/app:1 is stored, and --pull never says not to fetch it")
    check("docker: --pull is always, missing or never", n("run", "--pull", "sometimes", hello), 125, err="--pull sometimes")
    cid = work / "run.cid"
    code, out, _ = n("run", "-d", "--name", "cid", "--cidfile", cid, wasm("spin"))
    expect("docker: --cidfile is where a background run's id is written", code == 0 and cid.exists() and cid.read_text() == out.strip(), out)
    check("docker: and a file that is there is not written over", n("run", "-d", "--cidfile", cid, wasm("spin")), 125, err="is there already")
    check("docker: a foreground run has no id to write", n("run", "--cidfile", work / "other.cid", hello), 125, err="a foreground run has none: add -d")
    n("rm", "-f", "cid")
    check("docker: -v prints the version", n("-v"), 0, out="nautra ")
    check("docker: info says what there is", n("info"), 0, out="Containers: ")
    check("docker: system df says what it takes", n("system", "df"), 0, out="TYPE           TOTAL  ACTIVE  SIZE")
    check("docker: build takes Docker's options that change nothing", n("build", "-q", "--no-cache", "--pull", "--platform", "wasi/wasm", hello), 0, out="sha256:")
    check("docker: and refuses another platform", n("build", "--platform", "windows/amd64", hello), 125, err="nautra runs WebAssembly")
    check("docker: a Linux platform builds from a nautra.toml, not a .wasm", n("build", "--platform", "linux/amd64", hello), 125, err="takes a nautra.toml")
    check("docker: a log has no times to show yet", n("logs", "-t", "x"), 125, err="a run's log has no times in it yet")


def run_checks(n, work):
    wasm = lambda name: WASM / f"{name}.wasm"
    documentation_checks(n)

    check("version", n("version"), 0, out="nautra ")
    check("help lists run", n("help"), 0, out="run [grants]")
    check("unknown command is refused", n("frob"), 125, err="unknown command")
    check("--help after a command shows that command's usage", n("build", "--help"), 0, out="Usage: nautra build", absent="run [grants]")
    check("help with a command shows the same", n("help", "build"), 0, out="Usage: nautra build")
    check("--help anywhere after a command asks for its usage", n("logs", "web", "--help"), 0, out="Usage: nautra logs")
    check("help has nothing for what is not a command", n("help", "frob"), 125, err="unknown command 'frob'")
    check("a command of the container tools is answered with what there is", n("exec", "web", "sh"), 125, err="there is no 'exec' here")
    check("--help among run's options shows the usage", n("run", "--timeout", "3s", "--help"), 0, out="run [grants]")

    # A file runs as it is, with the guest's own arguments and exit code.
    check("run a module file", n("run", wasm("hello"), "tide"), 0, out="hello, tide")
    check("run a WASI 0.2 component", n("run", WASM / "motd.component.wasm"), 0, out="the tide is in")
    check("--help after the image is the workload's own", n("run", wasm("hello"), "--help"), 0, out="hello, --help")
    check("unknown option is refused", n("run", "--frob", wasm("hello")), 125, err="unknown option '--frob'")
    docker_line_checks(Nautra(n.binary, work / "home-docker"), wasm, work)
    staged_checks(Nautra(n.binary, work / "home-staged"), wasm, work)
    compiled_cache_checks(Nautra(n.binary, work / "home-cache"), wasm)
    check("a port is not published by an image", n("run", "-P", wasm("web")), 125, err="an image exposes no ports to publish; name the port with -p")
    check("missing image is refused", n("run", "nope"), 125, err="no image named nope:latest")

    # Environment: empty unless granted; the host's variables do not leak.
    check("environment starts empty", n("run", wasm("env"), env={"HOST_SECRET": "x"}), 0, out="(no environment)", absent="HOST_SECRET")
    check("environment is granted by name", n("run", "-e", "A=1", "-e", "TOKEN", "-e", "ABSENT", wasm("env"), env={"TOKEN": "abc"}), 0, out="A=1\nTOKEN=abc")
    (work / "env.list").write_text("# what the workload is given\nA=1\n\nB=two words\nTOKEN\nABSENT\n")
    check("--env-file is one -e to a line", n("run", "--env-file", work / "env.list", "-e", "C=3", wasm("env"), env={"TOKEN": "abc"}), 0, out="A=1\nB=two words\nC=3\nTOKEN=abc", absent="ABSENT")
    check("--env-file=FILE is the same", n("run", f"--env-file={work / 'env.list'}", wasm("env")), 0, out="A=1\nB=two words")
    (work / "spaces.list").write_bytes(b"  A= b c  \r\nTOKEN \nD=\n   \n")
    check("a value of an --env-file is the rest of its line", n("run", "--env-file", work / "spaces.list", "-e", "E=.", wasm("env"), env={"TOKEN": "abc"}), 0, out="A= b c  \nD=\nE=.\nTOKEN=abc")
    check("a missing --env-file is refused", n("run", "--env-file", work / "absent.list", wasm("env")), 125, err="cannot read --env-file")

    # Files: nothing without a mount, reads only under :ro, no way out of it.
    data = work / "data"
    data.mkdir()
    (data / "in.txt").write_text("tide\n")
    (work / "outside.txt").write_text("outside\n")
    check("no mount, no file", n("run", wasm("files")), 1, err="/data/in.txt")
    check("read-only mount refuses writes", n("run", "-v", f"{data}:/data:ro", wasm("files")), 1, err="/data/out.txt")
    check("mount allows read and write", n("run", "-v", f"{data}:/data", wasm("files")), 0, out="copied 5 characters")
    if (data / "out.txt").read_text() != "TIDE\n":
        failures.append("mounted write reached the host")
        print("FAIL  mounted write reached the host")
    check("a mount cannot be climbed out of", n("run", "-v", f"{data}:/data", wasm("files"), "/data/../outside.txt", "/data/x"), 1, err="outside.txt")
    (data / "link.txt").symlink_to(work / "outside.txt")
    check("a symlink does not lead out of a mount", n("run", "-v", f"{data}:/data", wasm("files"), "/data/link.txt", "/data/y"), 1, err="link.txt")
    check("a mount must be a directory", n("run", "-v", f"{work}/absent:/data", wasm("files")), 125, err="not a directory")

    # Ceilings.
    check("deadline stops a loop", n("run", "--timeout", "300ms", wasm("spin")), 124, err="deadline")
    check("fuel stops a loop", n("run", "--fuel", "1000000", wasm("spin")), 137, err="fuel")
    check("memory ceiling stops growth", n("run", "-m", "8m", wasm("grow")), 1, err="out of memory")
    usage_checks(n, work, data, wasm)
    workdir_checks(n, work, wasm)
    # A deadline also ends a run that executes nothing because it is waiting:
    # on a peer that never speaks, on a response that never comes.
    quiet = silent()
    waiting = lambda guest, *args: n("run", "--allow-net", f"127.0.0.1:{quiet}", "--timeout", "500ms", wasm(guest), *args)
    started = time.monotonic()
    check("deadline ends a wait on a socket", waiting("wait", "127.0.0.1", quiet), 124, err="deadline")
    check("deadline ends a wait for a response", waiting("fetch", f"http://127.0.0.1:{quiet}/"), 124, err="deadline")
    took = time.monotonic() - started
    expect("a waiting run ends at its deadline, not long after", took < 20, f"two 500 ms deadlines took {took:.0f} s")

    # Network: closed unless the destination is granted.
    port = listener()
    dial = lambda *grants: n("run", *grants, wasm("dial"), "127.0.0.1", port)
    check("no network by default", dial(), 1, err="permission denied")
    check("granted destination connects", dial("--allow-net", f"127.0.0.1:{port}"), 0, out="connected")
    check("another port stays closed", dial("--allow-net", "127.0.0.1:9"), 1, err="permission denied")
    check("another host stays closed", dial("--allow-net", f"192.0.2.1:{port}"), 1, err="permission denied")
    check("a name does not reach this machine on its own", n("run", "--allow-net", f"localhost:{port}", wasm("dial"), "localhost", port), 1, err="localhost")
    check("a name reaches this machine where the address is granted too", n("run", "--allow-net", f"localhost:{port}", "--allow-net", f"127.0.0.1:{port}", wasm("dial"), "localhost", port), 0, out="connected")
    check("a range grants the addresses in it", dial("--allow-net", f"127.0.0.0/8:{port}"), 0, out="connected")
    check("a range is held to its port", dial("--allow-net", "127.0.0.0/8:9"), 1, err="permission denied")
    check("* does not reach this machine", dial("--allow-net", "*"), 1, err="permission denied")
    check("every address, written out, reaches this machine", dial("--allow-net", "0.0.0.0/0"), 0, out="connected")

    # `public` is every address but this machine, the networks around it and
    # the ranges set aside. It is held at each connection, by the address.
    check("public does not reach this machine", dial("--allow-net", "public"), 1, err="permission denied")
    check("public does not reach a private network", n("run", "--allow-net", "public", wasm("dial"), "10.255.255.1", 9), 1, err="permission denied")
    check("public does not reach the link-local range", n("run", "--allow-net", "public", wasm("dial"), "169.254.169.254", 80), 1, err="permission denied")
    # Whether an address on the internet then answers is the network's
    # business; what is checked is that the connection was let through.
    reached = work / "public.jsonl"
    n("run", "--allow-net", "public:9", "--audit", reached, "--timeout", "300ms", wasm("dial"), "1.1.1.1", 9)
    expect("public reaches an address on the internet", decided(reached, "socket", "allow", address="1.1.1.1", port=9), reached.read_text() if reached.exists() else "no record")
    n("run", "--allow-net", "public:9", "--audit", reached, "--timeout", "300ms", wasm("dial"), "1.1.1.1", 10)
    expect("public:PORT is that port only", decided(reached, "socket", "deny", address="1.1.1.1", port=10), reached.read_text() if reached.exists() else "no record")
    check("a secret is not bound to public", n("run", "--secret", "K@public", wasm("hello"), env={"K": "x"}), 125, err="named hosts")

    # Looking a name up is itself a message to the outside: only a name that
    # was granted is looked up, and every decision is in the audit record.
    asked = work / "lookup.jsonl"
    check("a name that was not granted is not looked up", n("run", "--allow-net", f"127.0.0.1:{port}", "--audit", asked, wasm("dial"), "elsewhere.example", port), 1, err="elsewhere.example")
    expect("the refused lookup is recorded", decided(asked, "lookup", "deny", name="elsewhere.example"), asked.read_text() if asked.exists() else "no record")
    check("a granted name is looked up, however it is written", n("run", "--allow-net", f"localhost:{port}", "--allow-net", f"127.0.0.1:{port}", "--audit", asked, wasm("dial"), "LOCALHOST.", port), 0, out="connected")
    expect("the lookup that was let through is recorded", decided(asked, "lookup", "allow", name="LOCALHOST."), asked.read_text())
    check("a grant by port lets any name be looked up", n("run", "--allow-net", f"*:{port}", "--allow-net", f"127.0.0.1:{port}", wasm("dial"), "localhost", port), 0, out="connected")

    # HTTP out: `wasi:http` requests are held to the same grants, by host name.
    get = lambda url, *grants: n("run", *grants, wasm("fetch"), url)
    check("no outbound http by default", get(f"http://127.0.0.1:{port}/"), 1, err="denied")
    check("a granted host is fetched", get(f"http://127.0.0.1:{port}/", "--allow-net", f"127.0.0.1:{port}"), 0, out="characters")
    check("outbound http on another port is refused", get(f"http://127.0.0.1:{port}/", "--allow-net", "127.0.0.1:9"), 1, err="denied")
    check("outbound http is granted by the name in the URL", get(f"http://127.0.0.1:{port}/", "--allow-net", f"localhost:{port}"), 1, err="denied")
    check("public does not fetch from this machine", get(f"http://127.0.0.1:{port}/", "--allow-net", "public"), 1, err="denied")
    check("outbound http to an address is granted by a range that holds it", get(f"http://127.0.0.1:{port}/", "--allow-net", f"127.0.0.0/8:{port}"), 0, out="characters")
    resolution_checks(n, wasm, work)
    public_checks(n, wasm, work)

    # HTTP in: a service is published where -p says, and nowhere otherwise.
    check("a service needs -p", n("run", wasm("web")), 125, err="publish it with -p")
    check("-p names both sides of a port: one alone is not read as anything", n("run", "-p", "8080", wasm("web")), 125, err="'-p 8080' names one port, and a published port has two sides, the port of this machine and then the workload's own: write -p 8080:8080")
    check("an address does not make it two", n("run", "-p", "0.0.0.0:8080", wasm("web")), 125, err="write -p 0.0.0.0:8080:8080")
    check("an HTTP service's own port is the port of HTTP", n("run", "-p", "8080:8080", wasm("web")), 125, err="its port is 80, the port of HTTP, and -p 127.0.0.1:8080:8080 names 8080. Write -p 8080:80")
    check("an HTTP service is published on one address", n("run", "-p", "8080:80", "-p", "8081:80", wasm("web")), 125, err="this line has 2 -p options")
    check("a port is published over TCP", n("run", "-p", "5353:53/udp", wasm("hello")), 125, err="publishes over udp, and a port is published over TCP only")
    check("a port is one port", n("run", "-p", "8000-8010:8000-8010", wasm("hello")), 125, err="names a range of ports")
    shared = free_port()
    check("a workload that never listens is not stopped by a port it may listen on", n("run", "-p", f"{shared}:{shared}", wasm("hello")), 0, out="hello")
    service_checks(n, wasm)
    shared_engine_checks(n, wasm, work)
    invoke_without_deadline_checks(n, wasm, work)
    invoke_component_checks(n, wasm, work)
    invoke_cgi_checks(n, wasm, work)
    idle_memory_checks(n, wasm)
    first_process_checks(n, wasm, work)
    secret_checks(n, wasm, work)
    compose_checks(n, wasm, work)
    background_checks(n, wasm)
    declared_checks(n, wasm, work)
    option_value_checks(n, wasm, work)
    bound_host_checks(n, wasm, work)
    this_machine_checks(n, wasm, work)
    named_blob_checks(n, work)
    stand_in_checks(n, wasm, work)
    # Each of these counts what is in a home, so each has one of its own.
    lifecycle_checks(Nautra(n.binary, work / "home-runs"), wasm)
    store_checks(Nautra(n.binary, work / "home-store"), wasm)
    login_checks(Nautra(n.binary, work / "home-logins"), work)
    language_example_checks(Nautra(n.binary, work / "home-examples"), work)
    listen_checks(Nautra(n.binary, work / "home-listen"), work)

    # Images: build, name, inspect, remove.
    (work / "files.wasm").write_bytes(wasm("files").read_bytes())
    (work / "Nautrafile").write_text(
        'wasm = "files.wasm"\ndescription = "Uppercases a file"\n\n'
        '[run]\nargs = ["/data/in.txt", "/data/out.txt"]\n\n[run.env]\nLOG = "info"\n\n'
        '[wants]\nmounts = ["/data"]\nnet = ["api.example.com:443"]\nenv = ["API_TOKEN"]\n'
    )
    pinned = {"SOURCE_DATE_EPOCH": "1700000000"}
    first = n("build", "-t", "upper:v1", work, env=pinned)
    check("build from a Nautrafile", first, 0, out="upper:v1  sha256:")
    again = n("build", "-t", "upper:again", work, env=pinned)
    if first[1].split()[-1:] != again[1].split()[-1:]:
        failures.append("pinned builds are reproducible")
        print("FAIL  pinned builds are reproducible")
    else:
        print("ok    pinned builds are reproducible")
    check("images lists it", n("images", "--format", "{{.Repository}}:{{.Tag}}", "upper"), 0, out="upper:v1")
    check("inspect shows what it asks for", n("inspect", "upper:v1"), 0, out="asks for  -v <dir>:/data, --allow-net api.example.com:443, -e API_TOKEN")
    check("an image's wants are named, not granted", n("run", "upper:v1"), 1, err="asks for grants this run does not give: -v <dir>:/data")
    check("an image runs with its own arguments", n("run", "-v", f"{data}:/data", "upper:v1"), 0, out="copied 5 characters from /data/in.txt")
    check("build straight from a .wasm file", n("build", "-t", "hello:v1", wasm("hello")), 0, out="hello:v1  sha256:")
    check("tag adds a name, and says nothing", n("tag", "hello:v1", "hello:latest"), 0, out="")
    check("rmi removes a name", n("rmi", "hello:v1"), 0, out="Untagged: hello:v1\n")
    check("the other name still runs", n("run", "hello", "again"), 0, out="hello, again")
    check("rmi of nothing fails", n("rmi", "hello:v1"), 1, err="no image named hello:v1")
    (work / "Typo").write_text('wasm = "files.wasm"\n[want]\nmounts = []\n')
    check("a Nautrafile typo is an error", n("build", "-f", work / "Typo"), 125, err="unknown key 'want'")

    # A blob that no longer matches its digest is not run.
    blobs = n.home / "store" / "blobs" / "sha256"
    largest = max(blobs.iterdir(), key=lambda p: p.stat().st_size)
    original = largest.read_bytes()
    largest.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    check("a tampered blob is refused", n("run", "-v", f"{data}:/data", "upper:v1"), 125, err="corrupt")
    largest.write_bytes(original)

    check("a local name cannot be pushed", n("push", "upper:v1"), 125, err="names no registry")


def binary_payloads():
    """Bodies no text conversion survives: every byte value, then large noise."""
    noise = random.Random(4744)
    return {
        "all-256-bytes": bytes(range(256)) + bytes(reversed(range(256))),
        "noise-1m": noise.randbytes(1 << 20),
        "noise-9m": noise.randbytes(9 * (1 << 20) + 7),
    }


def with_custom_section(module, payload):
    """A Wasm module with `payload` appended as a custom section, which the
    engine ignores: an image whose layer holds arbitrary bytes and still runs."""
    def uleb(value):
        out = bytearray()
        while True:
            byte, value = value & 0x7F, value >> 7
            out.append(byte | (0x80 if value else 0))
            if not value:
                return bytes(out)
    name = b"nautra-bytes"
    content = uleb(len(name)) + name + payload
    return module + b"\x00" + uleb(len(content)) + content


def scratch_registry(login=None, bearer=False, seen=None, uploads_at=None, realm=None):
    """An OCI registry in memory on loopback, enough for push and pull. It keeps
    every blob exactly as it arrived and does not check it, so the test can.

    With `login`, a (user, password) pair, it answers nobody else: directly
    (a Basic challenge), or with `bearer` through a token it hands out at
    /token to whoever presents the login. Every Authorization header that
    arrives is appended to `seen`. With `uploads_at`, the address of another
    such registry, it sends each upload there. With `realm`, that is where
    its bearer challenge says a token is to be had."""
    blobs, manifests = {}, {}
    basic = "Basic " + base64.b64encode(":".join(login).encode()).decode() if login else None
    token = "Bearer scratch-" + hashlib.sha256(repr(login).encode()).hexdigest()[:16]

    class Registry(http.server.BaseHTTPRequestHandler):
        def body(self):
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                data = bytearray()
                while True:
                    size = int(self.rfile.readline().split(b";")[0], 16)
                    if size == 0:
                        while self.rfile.readline().strip():
                            pass
                        return bytes(data)
                    data += self.rfile.read(size)
                    self.rfile.readline()
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def reply(self, status, data=b"", headers=()):
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def route(self):
            path, _, query = self.path.partition("?")
            said = self.headers.get("Authorization")
            if seen is not None and said:
                seen.append(said)
            if login and bearer and path == "/token":
                self.body()
                if said != basic:
                    return self.reply(401, b'{"errors":[{"code":"UNAUTHORIZED","message":"wrong login"}]}')
                return self.reply(200, json.dumps({"token": token.split(" ", 1)[1]}).encode())
            if login and said != (token if bearer else basic):
                self.body()
                here = f"http://{self.headers.get('Host')}"
                challenge = f'Bearer realm="{realm or here + "/token"}",service="scratch"' if bearer else 'Basic realm="scratch"'
                return self.reply(401, headers=[("WWW-Authenticate", challenge)])
            if path == "/v2/":
                return self.reply(200, b"{}")
            match = re.fullmatch(r"/v2/(.+)/(blobs|manifests)/(.*)", path)
            if not match:
                return self.reply(404)
            repo, kind, rest = match.groups()
            if kind == "blobs" and rest == "uploads/" and self.command == "POST":
                self.body()
                return self.reply(202, headers=[("Location", f"{'http://' + uploads_at if uploads_at else ''}/v2/{repo}/blobs/uploads/{len(blobs)}")])
            if kind == "blobs" and rest.startswith("uploads/") and self.command == "PUT":
                digest = urllib.parse.parse_qs(query)["digest"][0]
                blobs[digest] = self.body()
                return self.reply(201)
            if kind == "blobs":
                return self.reply(200, blobs[rest]) if rest in blobs else self.reply(404)
            if self.command == "PUT":
                data = self.body()
                media_type = self.headers.get("Content-Type", "")
                manifests[(repo, rest)] = manifests[(repo, "sha256:" + hashlib.sha256(data).hexdigest())] = (media_type, data)
                return self.reply(201)
            if (repo, rest) in manifests:
                media_type, data = manifests[(repo, rest)]
                return self.reply(200, data, [("Content-Type", media_type)])
            return self.reply(404)

        do_GET = do_HEAD = do_POST = do_PUT = route

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"127.0.0.1:{server.server_address[1]}", blobs


def binary_push_pull_checks(n, registry, work, received=None):
    """A layer of arbitrary bytes is pushed and pulled byte for byte. With
    `received`, the blobs as the registry got them are also compared directly."""
    module = (WASM / "hello.wasm").read_bytes()
    for label, payload in binary_payloads().items():
        layer = with_custom_section(module, payload)
        source = work / f"{label}.wasm"
        source.write_bytes(layer)
        digest = "sha256:" + hashlib.sha256(layer).hexdigest()
        name = f"{registry}/nautra-test/{label}:v1"
        check(f"build the {label} image", n("build", "-t", name, source), 0, out=name)
        check(f"push the {label} image", n("push", "-q", name), 0, out=f"{name}\n")
        if received is not None:
            got = received.get(digest, b"")
            expect(f"the registry got the {label} layer byte for byte", got == layer,
                   f"{len(got)} bytes arrived of {len(layer)}; first difference at {next((i for i, (a, b) in enumerate(zip(got, layer)) if a != b), min(len(got), len(layer)))}")
        elsewhere = work / "pulled" / registry.replace(":", "-") / label
        check(f"pull the {label} image back", n("pull", name, home=elsewhere), 0, out=name)
        check(f"the pulled {label} image runs", n("run", name, "bytes", home=elsewhere), 0, out="hello, bytes")


def web_checks(n, registry, work):
    """`nautra web`: what is in the site, and what is refused."""
    def put(kind, repo, name, data, media_type="application/octet-stream"):
        path = f"/v2/{repo}/blobs/uploads/1?digest={name}" if kind == "blob" else f"/v2/{repo}/manifests/{name}"
        urllib.request.urlopen(urllib.request.Request(f"http://{registry}{path}", data=data, method="PUT", headers={"Content-Type": media_type})).read()

    def publish(repo, layers, ports, architecture="arm64"):
        digest = lambda data: "sha256:" + hashlib.sha256(data).hexdigest()
        config = json.dumps({"architecture": architecture, "os": "linux", "config": {"Entrypoint": ["/entry"], "Cmd": ["serve"], "Env": ["A=1", "B=2"], "User": "app", "WorkingDir": "/srv", "ExposedPorts": {port: {} for port in ports}}}).encode()
        for data in [config, *layers]:
            put("blob", repo, digest(data), data)
        kind = "application/vnd.oci.image."
        manifest = {"schemaVersion": 2, "mediaType": kind + "manifest.v1+json", "config": {"mediaType": kind + "config.v1+json", "digest": digest(config), "size": len(config)}, "layers": [{"mediaType": kind + "layer.v1.tar+gzip", "digest": digest(data), "size": len(data)} for data in layers]}
        put("manifest", repo, "v1", json.dumps(manifest).encode(), kind + "manifest.v1+json")
        return f"{registry}/{repo}:v1"

    piece = 20 << 20
    large = gzip.compress(os.urandom(piece + 1000), 1)
    plain = b"\0" * 10240
    one = publish("nautra-test/web", [large, plain], ["3000/tcp", "53/udp"])
    two = publish("nautra-test/web-two", [plain], ["80/tcp", "443/tcp"])
    other = publish("nautra-test/web-amd64", [plain], ["80/tcp"], "amd64")
    site = work / "site"
    said = n("web", "-o", site, "-m", "512m", "-e", "B=x=y", "-e", "C=3", one)
    check("a Linux image is written as a site", said, 0, out=str(site))
    own = site / "__nautra"
    told = json.loads((own / "site.json").read_text())
    layers = told.pop("layers")
    expect("the site starts the image as it says itself, and with the line's variables", told == {"name": "web", "args": ["/entry", "serve"], "env": ["A=1", "B=x=y", "C=3"], "user": "app", "workdir": "/srv", "port": 3000, "memoryMiB": 512}, told)
    back = [b"".join((own / name).read_bytes() for name in layer["files"]) for layer in layers]
    expect("its layers are the ones that were published, byte for byte", back == [large, plain] and [layer["gzip"] for layer in layers] == [True, False] and [layer["size"] for layer in layers] == [len(large), len(plain)] and [layer["digest"] for layer in layers] == ["sha256-" + hashlib.sha256(data).hexdigest() for data in (large, plain)])
    expect("no file is larger than hosts of static files take", max(path.stat().st_size for path in site.rglob("*") if path.is_file()) <= piece)
    titled = work / "site-titled"
    check("a site is given a name", n("web", "-o", titled, "--name", "Our wiki", one), 0)
    expect("and says it", json.loads((titled / "__nautra" / "site.json").read_text())["name"] == "Our wiki")
    named = re.findall(r"""(?:from |src="|href="|URL\(|fetchOk\(|register\()['"]?/?(?:__nautra/|\./)?([\w-]+\.(?:mjs|json|js|css|svg|wasm))\b""", "".join(path.read_text() for path in [site / "index.html", *own.glob("*.mjs")]))
    expect("every file the page asks for is in the site", {"main.mjs", "worker.mjs", "kernel.wasm", "nautra-sw.js"} <= set(named) and all((own / name).is_file() or (site / name).is_file() for name in named), named)
    check("a site made before is replaced", n("web", "-q", "-o", site, "--port", "80", two), 0, out=f"{site}\n")
    expect("and nothing of it is left", json.loads((own / "site.json").read_text())["port"] == 80 and len(list(own.glob("layer*.bin"))) == 1)
    full = work / "full"; full.mkdir(); (full / "mine").write_text("kept")
    check("a directory that holds something else is left alone", n("web", "-o", full, one), 125, err="not a site of nautra's")
    expect("with nothing written to it", [path.name for path in full.iterdir()] == ["mine"])
    check("an image with two ports asks which", n("web", "-o", work / "none", two), 125, err="ports 80, 443")
    check("a variable named without its value is refused", n("web", "-o", work / "none", "-e", "HOME", one), 125, err="anyone can read it")
    check("an image for another processor is refused", n("web", "-o", work / "none", other), 125, err="amd64")
    check("more memory than a tab's kernel holds is refused", n("web", "-o", work / "none", "-m", "3g", one), 125, err="16m to 2g")
    check("web wants a directory", n("web", one), 125, err="-o DIR")
    expect("nothing was written for a line that was refused", not (work / "none").exists())


def registry_checks(n, registry, work):
    name = f"{registry}/nautra-test/hello:v1"
    check("build for a registry", n("build", "-t", name, WASM / "hello.wasm"), 0, out=name)
    check("push says where, as Docker does", n("push", name), 0, out=f"The push refers to repository [{registry}/nautra-test/hello]\nv1: digest: sha256:")
    check("push again", n("push", name), 0, out="v1: digest: sha256:")
    elsewhere = work / "elsewhere"
    check("run pulls what is not stored", n("run", name, "registry", home=elsewhere), 0, out="hello, registry", err="pulling")
    check("pull lists it", n("images", home=elsewhere), 0, out=f"{registry}/nautra-test/hello  v1")
    check("pull of what is stored says it is up to date", n("pull", name, home=elsewhere), 0, out=f"Status: Image is up to date for {name}\n{name}\n")
    check("pull -q says the name alone", n("pull", "-q", name, home=elsewhere), 0, out=f"{name}\n", absent="Digest")
    check("a missing image is not found", n("pull", f"{registry}/nautra-test/absent:v1", home=elsewhere), 125, err="not found")
    binary_push_pull_checks(n, registry, work)


NAUTRA_0_6_2 = "ghcr.io/aid-on/nautra:0.6.2@sha256:987de745922429012ca94ad0aba5f0d5b51d64346075a836fc1096030a8aa63c"


def platform_image_checks(n, registry, work):
    """build --platform linux/ARCH: the image that runs a nautra.toml where only containers are taken (ADR-0014)."""
    project = work / "for-a-platform"
    (project / "guests").mkdir(parents=True)
    (project / "data").mkdir()
    shutil.copy(WASM / "hello.wasm", project / "guests" / "hello.wasm")
    (project / "nautra.toml").write_text(
        '[agent]\nimage = "./guests/hello.wasm"\nargs = ["platform"]\n\n'
        '[invoke]\nlisten = "0.0.0.0:8080"\nopen = true\n\n'
        f'[build]\nfrom = "{NAUTRA_0_6_2}"\n')
    arch = "arm64" if os.uname().machine in ("aarch64", "arm64") else "amd64"
    name = f"{registry}/nautra-test/for-a-platform:v1"
    epoch = {"SOURCE_DATE_EPOCH": "1700000000"}
    first = n("build", "--platform", f"linux/{arch}", "-t", name, project / "nautra.toml", env=epoch)
    check("build --platform linux makes an image from a nautra.toml", first, 0, out=name)
    again = n("build", "--platform", f"linux/{arch}", "-q", project / "nautra.toml", env=epoch, home=work / "for-a-platform-home")
    expect("the same inputs build the same digest", first[1].split()[-1:] == again[1].split()[-1:], (first[1], again[1], again[2]))
    check("the image is pushed with nautra push", n("push", name), 0, out="v1: digest: sha256:")
    for label, extra in [("a mount", '\nmounts = ["./data:/data"]'), ("an image named by its registry", "")]:
        refused = project / f"refused-{len(extra)}.toml"
        image = '"./guests/hello.wasm"' if extra else '"ghcr.io/acme/app:v1"'
        refused.write_text(f"[agent]\nimage = {image}{extra}\n")
        check(f"build --platform refuses {label}", n("build", "--platform", f"linux/{arch}", refused), 125, err="carries")
    if not shutil.which("docker"):
        print("skip  the image runs under Docker (no docker here)")
        return
    port = free_port()
    started = subprocess.run(["docker", "run", "-d", "--rm", "-p", f"127.0.0.1:{port}:8080", name], capture_output=True, text=True, timeout=300)
    expect("Docker starts the image", started.returncode == 0, started.stderr)
    if started.returncode != 0:
        return
    container = started.stdout.strip()
    try:
        answer = (0, "")
        for _ in range(60):
            answer = fetch(f"http://127.0.0.1:{port}/invocations", data=b"")
            if answer[0] == 200:
                break
            time.sleep(0.5)
        logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True, timeout=60)
        expect("the image runs the nautra.toml it carries", answer[0] == 200 and answer[1].strip() == "hello, platform", (answer, logs.stdout[-800:], logs.stderr[-800:]))
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=60)


def usage_checks(n, work, data, wasm):
    """What a run used is in the audit record: a line of kind run, written when
    it ends, with its CPU and wall time, its peak linear memory, and whether
    --timeout or -m was reached."""
    def ran(name, *line):
        audit = work / f"usage-{name}.jsonl"
        code = n("run", "--audit", audit, *line)[0]
        runs = [r for r in map(json.loads, audit.read_text().splitlines()) if r["kind"] == "run"] if audit.exists() else []
        return code, runs
    code, runs = ran("spin", "--timeout", "500ms", wasm("spin"))
    expect("usage: one run line, for the run the deadline stopped", code == 124 and len(runs) == 1 and runs[0]["exit_code"] == 124 and runs[0]["timeout_hit"] is True and runs[0]["memory_limit_hit"] is False, runs)
    expect("usage: a run that computes until its deadline used about that much CPU time", runs and 200_000 <= runs[0]["cpu_us"] <= runs[0]["wall_us"] and runs[0]["wall_us"] >= 500_000, runs)
    code, runs = ran("grow", "-m", "8m", wasm("grow"))
    expect("usage: -m refusing memory is said, and the peak stays under it", code == 1 and len(runs) == 1 and runs[0]["memory_limit_hit"] is True and runs[0]["timeout_hit"] is False
           and 0 < runs[0]["memory_peak_bytes"] <= 8 * 1024 * 1024, runs)
    code, runs = ran("files", "-v", f"{data}:/data", wasm("files"))
    expect("usage: a run that ends well hit no limit, and held some memory", code == 0 and len(runs) == 1 and runs[0]["exit_code"] == 0 and "error" not in runs[0]
           and not runs[0]["timeout_hit"] and not runs[0]["memory_limit_hit"] and runs[0]["memory_peak_bytes"] >= 65536 and runs[0]["wall_us"] > 0, runs)
    code, runs = ran("refused", "-m", "100k", wasm("hello"))
    expect("usage: a guest that never started has a run line without measures", code == 125 and len(runs) == 1 and runs[0]["decision"] == "deny" and "cpu_us" not in runs[0] and "cannot instantiate" in runs[0].get("error", ""), runs)


def workdir_checks(n, work, wasm):
    """-w, as docker run -w: the directory the workload starts in, which it
    is told as initial-cwd (a component) and as PWD. A workload sees nothing
    that is not mounted, so the directory is under a mount; any other is
    refused, and the refusal is in the audit record. nautra.toml has
    `workdir`, and a Nautrafile `[run] workdir`."""
    ws = work / "wd"
    (ws / "sub").mkdir(parents=True)
    (ws / "sub" / "in.txt").write_text("tide\n")
    mount = ["-v", f"{ws}:/workspace"]
    check("-w: a relative path is read and written from the working directory", n("run", *mount, "-w", "/workspace/sub", wasm("files"), "in.txt", "out.txt"), 0, out="copied 5 characters from in.txt to out.txt")
    expect("-w: the file written by a relative path is in that directory", (ws / "sub" / "out.txt").exists() and (ws / "sub" / "out.txt").read_text() == "TIDE\n", sorted(str(p) for p in ws.rglob("*")))
    check("-w: the workload is told it as PWD, written plainly", n("run", *mount, "--workdir=/workspace/./sub/", wasm("env")), 0, out="PWD=/workspace/sub")
    check("-w: and a run without it is told nothing", n("run", *mount, wasm("env")), 0, out="(no environment)")
    (ws / "away").symlink_to(work)
    audit = work / "workdir.jsonl"
    for asked, why in [
        ("/tmp", "-w /tmp: /tmp is not under a directory the run mounts (/workspace)"),
        ("/workspacex", "is not under a directory the run mounts"),
        ("workspace", "it is a path in the workload, so it starts with /"),
        ("/workspace/../etc", "write it without .."),
        ("/workspace/none", "which is not a directory; nautra does not make one"),
        ("/workspace/away", "leads out of the mount at /workspace by a link"),
    ]:
        check(f"-w {asked} is refused, saying why", n("run", "--audit", audit, *mount, "-w", asked, wasm("hello")), 125, err=why)
        expect(f"-w {asked}: the refusal is in the audit record", decided(audit, "workdir", "deny", path=asked), audit.read_text() if audit.exists() else "no audit file")
    runs = [r for r in map(json.loads, audit.read_text().splitlines()) if r["kind"] == "run"] if audit.exists() else []
    expect("-w: a refused run never started", runs == [], runs)
    check("-w: a directory with no mount is refused too", n("run", "-w", "/", wasm("hello")), 125, err="(it mounts none)")
    check("-w: and -e PWD is not written beside it", n("run", *mount, "-w", "/workspace", "-e", "PWD=/x", wasm("hello")), 125, err="leave one out")
    check("-w: a read-only mount is a working directory too", n("run", "-v", f"{ws}:/workspace:ro", "-w", "/workspace/sub", wasm("files"), "in.txt", "/workspace/sub/x.txt"), 1, err="x.txt")
    project = work / "wd-project"
    project.mkdir()
    (project / "nautra.toml").write_text(f'[agent]\nimage = "{wasm("files")}"\nargs = ["in.txt", "toml.txt"]\nmounts = ["{ws}:/workspace"]\nworkdir = "/workspace/sub"\n')
    check("nautra.toml: workdir is -w", n("run", "-f", project / "nautra.toml"), 0, out="copied 5 characters from in.txt to toml.txt")
    expect("nautra.toml: and the file landed there", (ws / "sub" / "toml.txt").exists())
    (project / "files.wasm").write_bytes(wasm("files").read_bytes())
    (project / "Nautrafile").write_text('wasm = "files.wasm"\n\n[run]\nargs = ["in.txt", "image.txt"]\nworkdir = "/workspace/sub"\n')
    check("Nautrafile: [run] workdir is built into the image", n("build", "-t", "wd:v1", project), 0, out="wd:v1  sha256:")
    check("Nautrafile: inspect shows it", n("inspect", "wd:v1"), 0, out="workdir   /workspace/sub")
    check("Nautrafile: the image starts there", n("run", *mount, "wd:v1"), 0, out="copied 5 characters from in.txt to image.txt")
    check("Nautrafile: -w is used before it", n("run", *mount, "-w", "/workspace", "wd:v1", "sub/in.txt", "sub/over.txt"), 0, out="copied 5 characters from sub/in.txt to sub/over.txt")
    check("Nautrafile: the image's directory is held to the mounts as -w is", n("run", "--audit", audit, "wd:v1"), 125, err="the image's working directory /workspace/sub: /workspace/sub is not under a directory the run mounts")
    expect("Nautrafile: and its refusal is in the audit record", decided(audit, "workdir", "deny", path="/workspace/sub"), audit.read_text())
    (project / "Bad").write_text('wasm = "files.wasm"\n[run]\nworkdir = "sub"\n')
    check("Nautrafile: a workdir that is not absolute is an error", n("build", "-f", project / "Bad"), 125, err="[run] workdir 'sub'")


def audit_lines(scratch):
    """Every line an audit file of the suite holds: a file of JSON Lines whose
    every line has a kind and a time, and that is not a record (--record)."""
    lines = []
    for path in sorted(scratch.rglob("*.jsonl")):
        try:
            texts = [text for text in path.read_text().splitlines() if text.strip()]
            parsed = [json.loads(text) for text in texts]
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if parsed and all(isinstance(r, dict) and "kind" in r and "time" in r and "record" not in r for r in parsed):
            lines.extend(texts)
    return lines


def audit_schema_checks(scratch):
    """What the suite's runs wrote to their audit files meets
    schemas/audit.v1.json, held by nautra's own validator (src/audit.almd)."""
    lines = audit_lines(scratch)
    expect("the runs wrote audit lines to check", len(lines) > 50, len(lines))
    expect("every audit line says its version", all(json.loads(text).get("v") == 1 for text in lines),
           [text for text in lines if json.loads(text).get("v") != 1][:5])
    kinds = {json.loads(text)["kind"] for text in lines}
    expect("the lines checked hold every kind, refusals among them", {"socket", "lookup", "http", "tool", "declaration", "run", "workdir"} <= kinds
           and any(json.loads(text).get("decision") == "deny" for text in lines), sorted(kinds))
    almide = os.environ.get("ALMIDE") or next((str(c) for c in (ROOT / ".tools" / "almide" / "almide",) if c.exists()), None) or shutil.which("almide")
    if not almide:
        expect("an Almide compiler to check the audit lines with (.tools/almide, or ALMIDE)", False)
        return
    seen = ROOT / "target" / "audit-seen.jsonl"
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("\n".join(lines) + "\n")
    done = subprocess.run([almide, "test", "src/audit.almd", "--run", "integration suite"], cwd=ROOT, capture_output=True, text=True,
                          env=os.environ | {"NAUTRA_AUDIT_LINES": str(seen)}, timeout=600)
    expect(f"the {len(lines)} audit lines meet schemas/audit.v1.json", done.returncode == 0, (done.stdout + done.stderr)[-3000:])


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not (WASM / "hello.wasm").exists():
        sys.exit("no example guests: run `bash scripts/build-examples.sh` first")
    with tempfile.TemporaryDirectory(prefix="nautra-it-") as scratch:
        scratch = pathlib.Path(scratch).resolve()
        work = scratch / "work"
        work.mkdir()
        n = Nautra(sys.argv[1], scratch / "home")
        run_checks(n, work)
        registry, received = scratch_registry()
        binary_push_pull_checks(n, registry, work, received)
        web_checks(n, registry, work)
        registry = os.environ.get("NAUTRA_TEST_REGISTRY")
        if registry:
            registry_checks(n, registry, work)
            platform_image_checks(n, registry, work)
        else:
            print("skip  push and pull (NAUTRA_TEST_REGISTRY is not set)")
        audit_schema_checks(scratch)
    if failures:
        sys.exit(f"\n{len(failures)} check(s) failed")
    print("\nall checks passed")


if __name__ == "__main__":
    main()
