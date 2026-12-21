#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# A Rails application made and served in the official Ruby image, once on
# arm64 Linux (docker) and once on nautra's kernel: gems are installed, C
# extensions built, an application made with a scaffold, its database
# migrated, and the server asked over a published port to list, make and show
# a record. Each step's time is printed for both.
import argparse, atexit, http.cookiejar, os, pathlib, re, shutil, socket, subprocess, sys, tempfile, time, urllib.parse, urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("nautra")
parser.add_argument("--only", choices=["linux", "nautra"], default=None)
parser.add_argument("--memory", default="3g")
parser.add_argument("--limit", type=int, default=7200, help="seconds each engine may take to answer")
args = parser.parse_args()
nautra = str(pathlib.Path(args.nautra).resolve())
home = os.environ.get("NAUTRA_HOME")
if not home:
    home = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": home, **({"NAUTRA_KERNEL_WASM": os.environ["NAUTRA_KERNEL_WASM"]} if os.environ.get("NAUTRA_KERNEL_WASM") else {})}

image = "mirror.gcr.io/library/ruby:3.4-alpine"
rails = "8.1.4.1"
steps = ["start", "packages", "gems", "application", "database"]
script = " && ".join([
    "echo STEP start $(date +%s)",
    "apk add -q build-base yaml-dev sqlite-dev tzdata git",
    "echo STEP packages $(date +%s)",
    f"gem install -N rails -v {rails} >/tmp/gems.log 2>&1 || {{ tail -30 /tmp/gems.log; exit 9; }}",
    "echo STEP gems $(date +%s)",
    "cd /tmp && rails new kaigi --minimal --skip-git --skip-docker >/tmp/new.log 2>&1 || { tail -30 /tmp/new.log; exit 9; }",
    "cd /tmp/kaigi && bin/rails generate scaffold Talk title:string >/dev/null",
    "echo STEP application $(date +%s)",
    "bin/rails db:migrate >/dev/null",
    "echo STEP database $(date +%s)",
    "exec bin/rails server -b 0.0.0.0 -p 3000",
])
title = "Running Native Ruby Binaries in WebAssembly Without Rebuilding Ruby"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def asked(port):
    jar = http.cookiejar.CookieJar()
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    base = f"http://127.0.0.1:{port}"
    listed = web.open(f"{base}/talks", timeout=30)
    if listed.status != 200 or "<h1>Talks</h1>" not in listed.read().decode():
        return "the list did not answer"
    form = web.open(f"{base}/talks/new", timeout=30).read().decode()
    token = re.search(r'name="authenticity_token" value="([^"]+)"', form)
    if not token:
        return "the form has no token"
    body = urllib.parse.urlencode({"authenticity_token": token[1], "talk[title]": title}).encode()
    made = web.open(f"{base}/talks", data=body, timeout=30)
    if not re.search(r"/talks/\d+$", made.url) or title not in made.read().decode():
        return f"the record was not made: {made.url}"
    if title not in web.open(f"{base}/talks", timeout=30).read().decode():
        return "the record is not in the list"
    return "listed, made and shown"


def answered(port, began):
    while time.time() - began < args.limit:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/talks", timeout=10) as reply:
                if reply.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(10)
    return False


def served(engine):
    port = free_port()
    words = [nautra, "run", "--linux", "-m", args.memory, "--allow-net", "*:443"] if engine == "nautra" else ["docker", "run", "--platform", "linux/arm64"]
    began = time.time()
    started = subprocess.run([*words, "-d", "-p", f"127.0.0.1:{port}:3000", image, "sh", "-c", script], env=env, capture_output=True, text=True)
    name = started.stdout.strip().split("\n")[-1]
    tool = nautra if engine == "nautra" else "docker"
    if started.returncode != 0 or not name:
        return f"did not start: {started.stderr.strip()[-600:]}", {}, 0
    try:
        up = answered(port, began)
        ready = time.time() - began
        said = asked(port) if up else "no answer"
    except Exception as error:
        said, ready = f"{type(error).__name__}: {error}", time.time() - began
    logs = subprocess.run([tool, "logs", name], env=env, capture_output=True, text=True)
    subprocess.run([tool, "rm", "-f", name], env=env, capture_output=True)
    at = {m[1]: int(m[2]) for m in re.finditer(r"^STEP (\w+) (\d+)$", logs.stdout, re.M)}
    if said != "listed, made and shown":
        print(f"     {engine}: {logs.stdout[-1500:]}{logs.stderr[-1500:]}", flush=True)
    return said, at, ready


def spans(at):
    return {b: at[b] - at[a] for a, b in zip(steps, steps[1:]) if a in at and b in at}


results = {}
for engine in ("linux", "nautra"):
    if args.only in (None, engine):
        if engine == "linux":
            subprocess.run(["docker", "pull", "-q", "--platform", "linux/arm64", image], capture_output=True)
        results[engine] = served(engine)
        said, at, ready = results[engine]
        print(f"{'ok  ' if said == 'listed, made and shown' else 'FAIL'} {engine}: {said}  ({ready:.0f}s to the first answer)", flush=True)

print("step         " + "".join(f"{engine:>10}" for engine in results))
for step in steps[1:]:
    print(f"{step:<13}" + "".join(f"{spans(at).get(step, float('nan')):>9.0f}s" for _, at, _ in results.values()))
print(f"{'first answer':<13}" + "".join(f"{ready:>9.0f}s" for _, _, ready in results.values()))
failed = [engine for engine, (said, _, _) in results.items() if said != "listed, made and shown"]
sys.exit(f"Rails did not answer on: {failed}" if failed else 0)
