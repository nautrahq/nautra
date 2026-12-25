#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import atexit, os, pathlib, shutil, subprocess, sys, tempfile, time

nautra = pathlib.Path(sys.argv[1]).resolve()
work = pathlib.Path(tempfile.mkdtemp())
home = pathlib.Path(tempfile.mkdtemp())
for made in (work, home):
    atexit.register(shutil.rmtree, made, ignore_errors=True)
env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NAUTRA_HOME": str(home)}
if os.environ.get("NAUTRA_KERNEL_WASM"):
    env["NAUTRA_KERNEL_WASM"] = os.environ["NAUTRA_KERNEL_WASM"]
failed = []


def run(*args, stdin=""):
    done = subprocess.run([str(nautra), "run", *args], cwd=work, env=env, input=stdin, capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout, done.stderr


def check(name, ok, seen):
    print(f"{'ok  ' if ok else 'FAIL'} {name}", flush=True)
    if not ok:
        print(f"      {seen!r}"[:600])
        failed.append(name)


code, out, err = run("--linux", "-q", "mirror.gcr.io/nginxinc/nginx-unprivileged:alpine", "sh", "-c",
                     "id; echo $HOME; touch /etc/x 2>&1; cat /etc/shadow 2>&1; cd /tmp && touch y && ls -ln y")
check("the image's user runs the program and is held to the file modes",
      code == 0 and out.startswith("uid=101(nginx) gid=101(nginx) groups=101(nginx),101(nginx)\n/var/cache/nginx\n")
      and "touch: /etc/x: Permission denied" in out and "can't open '/etc/shadow': Permission denied" in out
      and "-rw-r--r--" in out and "101      101" in out, (code, out, err))

code, out, err = run("--linux", "-q", "mirror.gcr.io/library/redis:7-alpine", "pwd")
check("the image's working directory is where the program starts", (code, out) == (0, "/data\n"), (code, out, err))
code, out, err = run("-w", "/usr/local", "--linux", "-q", "mirror.gcr.io/library/redis:7-alpine", "pwd")
check("-w is where the program starts, before the image's own", (code, out) == (0, "/usr/local\n"), (code, out, err))

(work / "rw" / "sub").mkdir(parents=True)
(work / "ro").mkdir()
(work / "rw" / "a.txt").write_text("hello\n")
(work / "rw" / "sub" / "b").write_text("inner\n")
(work / "rw" / "s.sh").write_text("#!/bin/sh\necho script ran\n")
(work / "rw" / "s.sh").chmod(0o755)
(work / "ro" / "k").write_text("keep\n")
code, out, err = run("-v", "./rw:/work", "-v", "./ro:/etc/conf:ro", "--linux", "-q", "mirror.gcr.io/library/alpine:3.22", "sh", "-c",
                     "cat /work/a.txt /work/sub/b; /work/s.sh; echo new > /work/n.txt; mkdir /work/d; echo x > /work/d/y; "
                     "rm /work/sub/b; mv /work/a.txt /work/c.txt; cat /etc/conf/k; echo z > /etc/conf/k; echo $?")
check("a mounted directory is read, and written back", code == 0 and out.startswith("hello\ninner\nscript ran\nkeep\n")
      and "Read-only file system" in err and out.endswith("1\n"), (code, out, err))
files = sorted(str(p.relative_to(work)) for p in work.rglob("*"))
check("the changes are on this machine, and the read-only one is not changed",
      files == ["ro", "ro/k", "rw", "rw/c.txt", "rw/d", "rw/d/y", "rw/n.txt", "rw/s.sh", "rw/sub"]
      and (work / "rw" / "n.txt").read_text() == "new\n" and (work / "rw" / "c.txt").read_text() == "hello\n"
      and (work / "ro" / "k").read_text() == "keep\n", files)

watched = """
import os, select, stat
print(stat.S_ISFIFO(os.fstat(0).st_mode), flush=True)
watch = select.epoll()
watch.register(0, select.EPOLLIN | select.EPOLLET)
for _ in range(3):
    print(watch.poll(60), watch.poll(0.2), os.read(0, 100), flush=True)
"""
going = subprocess.Popen([str(nautra), "run", "--linux", "-q", "-i", "mirror.gcr.io/library/python:3.13-alpine", "python3", "-c", watched], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
heard = [going.stdout.readline()]
for line in ("one\n", "two\n"):
    going.stdin.write(line)
    going.stdin.flush()
    heard.append(going.stdout.readline())
going.stdin.close()
heard.append(going.stdout.readline())
check("with -i the input is a pipe, and each arrival on it is told once", going.wait(60) == 0 and heard == [
    "True\n", "[(0, 1)] [] b'one\\n'\n", "[(0, 1)] [] b'two\\n'\n", heard[3]] and heard[3].endswith("[] b''\n"), heard)

program = "import json, sys; print(json.load(sys.stdin)['a'] * 2)"
answers = [run("--linux", "-q", "--warm", "-i", "mirror.gcr.io/library/python:3.13-alpine", "python3", "-c", program, stdin=f'{{"a": {k}}}') for k in [1, 2, 3]]
check("a --warm program is started once and each run goes on from it",
      [(c, o) for c, o, _ in answers] == [(0, "2\n"), (0, "4\n"), (0, "6\n")]
      and len(list(home.rglob("*.kept"))) == 1, (answers, list(home.rglob("*.kept"))))

code, out, err = run("--linux", "-q", "mirror.gcr.io/library/python:3.13-alpine", "python3", "-c",
                     (pathlib.Path(__file__).resolve().parent.parent / "kernel/check/room.py").read_text())
check("memory a program gives back is used again, and what it holds is kept",
      (code, out) == (0, "maps given back 1000 times\nblocks 1280\nthreads 150\nmixed 0 wrong\nchildren 0 1 2 3 4 5 6 7\n"), (code, out, err))

sys.exit(f"{len(failed)} failed: {failed}" if failed else 0)
