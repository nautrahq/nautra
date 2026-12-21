#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import atexit, hashlib, io, json, os, pathlib, re, shutil, subprocess, sys, tarfile, tempfile, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
import argparse
parser = argparse.ArgumentParser()
parser.add_argument("nautra", nargs="?", default="")
parser.add_argument("kernel", nargs="?", default="")
parser.add_argument("--record", default="")
parser.add_argument("--expected", default=str(pathlib.Path(__file__).resolve().parent.parent / "kernel/check/oracle-expected.json"))
given = parser.parse_args()
nautra = pathlib.Path(given.nautra).resolve()
kernel = pathlib.Path(given.kernel).resolve()
answers = json.loads(pathlib.Path(given.expected).read_text())
work = pathlib.Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, work, ignore_errors=True)
image = "mirror.gcr.io/library/alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f"
python_image = "mirror.gcr.io/library/python:3.13-alpine@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d"
busybox_apk = "https://dl-cdn.alpinelinux.org/alpine/v3.22/main/aarch64/busybox-static-1.37.0-r21.apk"
busybox_sha256 = "0abd6363fa000084690b08e3df5500c3ea890a641d6807666c06ad2b0fa60541"
env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}

cases = [
    ["/bin/echo", "hello", "from", "nautra"],
    ["/bin/cat", "/etc/os-release"],
    ["/bin/cat", "/etc/passwd", "/etc/group"],
    ["/bin/ls", "/"],
    ["/bin/ls", "-a", "/etc/apk"],
    ["/bin/ls", "-lnL", "/lib"],
    ["/bin/ls", "/usr/bin"],
    ["/bin/ls", "-lR", "/etc/apk"],
    ["/bin/ls", "-lL", "/sbin/apk"],
    ["/bin/ls", "/no/such/place"],
    ["/bin/cat", "/etc"],
    ["/usr/bin/env", "-i", "A=1", "B=two words", "/usr/bin/env"],
    ["/bin/uname", "-m"],
    ["/usr/bin/basename", "/a/b/c.txt", ".txt"],
    ["/usr/bin/seq", "3"],
    ["/usr/bin/expr", "6", "*", "7"],
    ["/usr/bin/printf", "%5.2f|%x|%s\\n", "3.14159", "255", "end"],
]

shell = [
    "echo a | cat; echo $?",
    "x=$(echo sub); echo \"got $x\"",
    "sh -c 'exit 7'; echo $?; (exit 3); echo $?",
    "sleep 0 & wait $!; echo $?",
    "for i in 1 2 3; do echo $i; done | tac",
    "cat <<EOF\nhere $((6*7))\nEOF",
    "trap 'echo trapped' USR1; kill -USR1 $$; echo after",
    "sh -c 'kill -TERM $$'; echo $?",
    "false | true; echo $?; set -o pipefail; false | true; echo $?",
    "mkdir /tmp/w && cd /tmp/w && echo one > a && echo two >> a && cat a && wc -l < a && mkdir -p d/e && mv a d/e/b && ls -R d && rm -r d && ls -A",
    "echo x > /etc/hostname; cat /etc/hostname; sed -i s/x/y/ /etc/hostname; cat /etc/hostname",
    "ln -s /etc/os-release /tmp/l; head -1 /tmp/l; touch /tmp/t; chmod 600 /tmp/t; ls -l /tmp/t | cut -c1-10",
    "ls /etc | head -3 | wc -l",
    "echo 'a b c' | awk '{print $2}'",
    "seq 1 100 | sort -rn | head -2",
    "echo hello | tr a-z A-Z",
    "echo 1 2 3 | xargs -n1 echo n",
    "find /etc/apk -type f | sort",
    "i=0; while [ $i -lt 50 ]; do i=$((i+1)); done; echo $i",
    "exit 42",
]
cases += [["/bin/sh", "-c", line] for line in shell]


def fetch_busybox():
    raw = urllib.request.urlopen(busybox_apk, timeout=60).read()
    if hashlib.sha256(raw).hexdigest() != busybox_sha256:
        sys.exit("busybox-static does not have the expected contents")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        data = tar.extractfile("bin/busybox.static").read()
    path = work / "busybox.static"
    path.write_bytes(data)
    return path


python_lines = [
    "print(6 * 7)",
    "import json, re, hashlib, _sha2, math, collections\nprint(json.dumps({'a': [1, 2, 3], 'b': math.sqrt(2)}))\nprint(re.sub(r'(\\w+)@(\\w+)', r'\\2 at \\1', 'user@example'))\nprint(hashlib.sha256(b'nautra').hexdigest(), _sha2.sha256(b'nautra').hexdigest(), hashlib.sha512(b'nautra').hexdigest()[:32], hashlib.md5(b'nautra').hexdigest())\nprint(sorted(collections.Counter('mississippi').items()))\nprint(sum(i * i for i in range(10000)))",
    "import subprocess, sqlite3, zlib, base64\nfrom decimal import Decimal\nprint(subprocess.run(['echo', 'from a child'], capture_output=True, text=True).stdout.strip())\nprint(sqlite3.connect(':memory:').execute('select 6 * 7').fetchone()[0])\nprint(Decimal(1) / Decimal(7))\nprint(base64.b64encode(zlib.compress(b'nautra' * 10)).decode())",
    "open('/tmp/x', 'w').write('kept\\n'); import os; print(open('/tmp/x').read().strip(), os.path.getsize('/tmp/x'), os.uname().machine)",
    "import sys; sys.exit(3)",
    "1 / 0",
]
python_cases = [["/usr/local/bin/python3", "-c", line] for line in python_lines]


def recorded(image, home, args):
    kept = answers.get(image, {}).get(json.dumps(args))
    return (kept[0], kept[1]) if kept else (-2, "no answer was recorded")


def layers(home):
    blobs = home / "store/blobs/sha256"
    index = json.loads((home / "store/index.json").read_text())
    manifest = json.loads((blobs / index["manifests"][0]["digest"][7:]).read_text())
    config = json.loads((blobs / manifest["config"]["digest"][7:]).read_text())
    return [blobs / layer["digest"][7:] for layer in manifest["layers"]], config["config"].get("Env", [])


def ours(args, parts, extra):
    command = [str(kernel)]
    for part in parts:
        command += ["--layer", str(part)]
    command += [*extra, "--", *args]
    done = subprocess.run(command, capture_output=True, text=True, timeout=900)
    return done.returncode, done.stdout, done.stderr


busybox = fetch_busybox()


def on_linux(image, image_cases):
    root = work / hashlib.sha256(image.encode()).hexdigest()[:12]
    root.mkdir()
    subprocess.run(["docker", "pull", "-q", "--platform", "linux/arm64", image], check=True, capture_output=True)
    said = {}
    config = json.loads(subprocess.run(["docker", "image", "inspect", image], check=True, capture_output=True, text=True).stdout)[0]["Config"]
    for at, args in enumerate(image_cases):
        here = root / str(at)
        here.mkdir()
        made = subprocess.run(["docker", "create", "--platform", "linux/arm64", image, "true"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(f"docker export {made} | sudo tar -x -C {here}", shell=True, check=True)
        subprocess.run(["docker", "rm", made], check=True, capture_output=True)
        if image != python_image:
            subprocess.run(["sudo", "install", "-m", "755", str(busybox), str(here / "bin/busybox")], check=True)
        subprocess.run(["sudo", "rm", "-f", str(here / ".dockerenv")], check=True)
        done = subprocess.run(["sudo", "unshare", "--mount", "--pid", "--fork", "sh", "-c", f'mount -t proc proc {here}/proc && mount --rbind /dev {here}/dev && exec chroot {here} /usr/bin/env -i HOME=/root "$@"', "sh", *config["Env"], *args], capture_output=True, text=True)
        said[json.dumps(args)] = [done.returncode, done.stdout]
    return said


if given.record:
    taken = {image: on_linux(image, image_cases) for image, image_cases in [(image, cases), (python_image, python_cases)]}
    pathlib.Path(given.record).write_text(json.dumps(taken, indent=1, sort_keys=True) + "\n")
    wrong = [(command, answers.get(image, {}).get(command), said) for image, every in taken.items() for command, said in every.items() if answers.get(image, {}).get(command) != said]
    for command, had, said in wrong:
        print(f"{command}\n   recorded: {had}\n   Linux:    {said}")
    sys.exit(f"{len(wrong)} of the recorded answers are not Linux's" if wrong else 0)
failed = 0
total = 0
for image, image_cases, own in [(image, cases, ["--file", f"/bin/busybox={busybox}"]), (python_image, python_cases, ["--memory", "256"])]:
    home = work / image.replace("/", "_").replace(":", "_")
    first = subprocess.run([str(nautra), "run", "--linux", image, "/bin/true"], env={**env, "NAUTRA_HOME": str(home)}, capture_output=True, text=True, timeout=600)
    if first.returncode != 0:
        sys.exit(f"{image} did not run: {first.returncode} {first.stderr[-600:]}")
    parts, image_env = layers(home)
    extra = own + [x for e in image_env for x in ("--env", e)]
    for args in image_cases:
        total += 1
        expected = recorded(image, home, args)
        got_code, got_out, got_err = ours(args, parts, extra)
        same = expected == (got_code, got_out)
        print(("ok   " if same else "FAIL ") + image.split("/")[-1] + " " + " ".join(args).replace("\n", "; ")[:120], flush=True)
        if not same:
            failed += 1
            print(f"     recorded: {expected!r}")
            print(f"     nautra:   {(got_code, got_out)!r}")
            print(f"     stderr:   {got_err[-600:]!r}")
    if image != python_image:
        continue
    for args in image_cases[:4]:
        total += 1
        expected = recorded(image, home, args)
        done = subprocess.run([str(nautra), "run", "--linux", image, *args], env={**env, "NAUTRA_HOME": str(home)}, capture_output=True, text=True, timeout=900)
        same = expected == (done.returncode, done.stdout)
        print(("ok   " if same else "FAIL ") + "nautra run --linux " + " ".join(args).replace("\n", "; ")[:110], flush=True)
        if not same:
            failed += 1
            print(f"     recorded: {expected!r}")
            print(f"     nautra:   {(done.returncode, done.stdout)!r}")
            print(f"     stderr:   {done.stderr[-600:]!r}")
print(f"{total - failed} of {total} agree")
sys.exit(1 if failed else 0)
