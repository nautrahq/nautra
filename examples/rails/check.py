#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Starts the Rails example under nautra and uses it as a browser would: the
list, a new record through its form, and the list again. Prints the times.

    python3 examples/rails/check.py NAUTRA IMAGE [RUNS]"""
import http.cookiejar, re, socket, subprocess, sys, time, urllib.parse, urllib.request

nautra, image = sys.argv[1:3]
runs = int(sys.argv[3]) if len(sys.argv) > 3 else 2
LIMIT = 300
TITLE = "Rails with no Linux kernel under it"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def once():
    port = free_port()
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def page(path, form=None):
        data = urllib.parse.urlencode(form).encode() if form else None
        return web.open(f"http://127.0.0.1:{port}{path}", data=data, timeout=60).read().decode()

    began = time.time()
    run = subprocess.run([nautra, "run", "--linux", "-d", "-p", f"127.0.0.1:{port}:3000", image], stdout=subprocess.PIPE, text=True, check=True).stdout.split()[-1]
    try:
        while True:
            try:
                assert "<h1>Talks</h1>" in page("/"), "the list is not the list"
                break
            except OSError:
                if time.time() - began > LIMIT:
                    raise
                time.sleep(0.1)
        first = time.time() - began
        token = re.search(r'name="authenticity_token" value="([^"]+)"', page("/talks/new"))[1]
        page("/talks", {"authenticity_token": token, "talk[title]": TITLE})
        took = []
        for _ in range(20):
            asked = time.time()
            assert TITLE in page("/"), "the new record is not in the list"
            took.append(time.time() - asked)
        print(f"first page {first:.1f} s; then {sorted(took)[len(took) // 2] * 1000:.0f} ms a page, {max(took) * 1000:.0f} ms at most", flush=True)
    except BaseException:
        subprocess.run([nautra, "logs", "-n", "60", run])
        raise
    finally:
        subprocess.run([nautra, "rm", "-f", run], stdout=subprocess.DEVNULL)


for _ in range(runs):
    once()
