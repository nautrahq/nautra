#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Runs each piece of work in the guest's root on the processor itself and under a
# translator, and says where what they print, or how they end, differs.
#
#   sudo rcheck.py ROOT COMMAND-PREFIX      e.g. sudo rcheck.py ~/root-py /nrun
import subprocess, sys

py = "/usr/local/bin/python3"
bb = "/bin/busybox"
works = [
    [bb, "echo", "x"],
    [bb, "sh", "-c", "i=0; s=0; while [ $i -lt 2000 ]; do s=$((s+i*i)); i=$((i+1)); done; echo $s"],
    [bb, "ls", "/usr/local/lib/python3.13"],
    [bb, "wc", "/usr/local/lib/python3.13/os.py"],
    [bb, "sort", "-r", "/etc/passwd"],
    [bb, "sha256sum", "/lib/ld-musl-aarch64.so.1"],
    [bb, "md5sum", "/bin/busybox"],
    [bb, "sh", "-c", "seq 1 3000 | awk '{s+=$1*$1} END {print s}'"],
    [bb, "sh", "-c", "grep -c def /usr/local/lib/python3.13/*.py | tail -5"],
    [bb, "tar", "-cf", "/dev/null", "/usr/local/lib/python3.13/json"],
    [bb, "gzip", "-c", "/usr/local/lib/python3.13/os.py"],
    [bb, "dd", "if=/dev/zero", "bs=1024", "count=64", "status=none"],
    [py, "-c", "print(1+1)"],
    [py, "-c", "import sys; print(sys.version_info[:2], sys.platform, sys.maxsize)"],
    [py, "-c", "import json; d={'a':list(range(50)),'b':{'c':'x'*20,'d':[1.5,None,True]}}; print(json.dumps(json.loads(json.dumps(d)), sort_keys=True))"],
    [py, "-c", "import re; print(re.findall(r'(\\w+)@(\\w+)\\.com', 'a@b.com, cc@dd.com; e@f.org'), re.sub(r'\\d+', lambda m: str(int(m[0])*2), 'a1b22c333'))"],
    [py, "-c", "import hashlib; d=bytes(range(256))*4000; print(hashlib.sha256(d).hexdigest(), hashlib.md5(d).hexdigest(), hashlib.sha512(d).hexdigest()[:32], hashlib.blake2b(d).hexdigest()[:32])"],
    [py, "-c", "import zlib, base64; d=b'nautra '*5000; z=zlib.compress(d, 9); print(len(z), zlib.crc32(d), base64.b64encode(z[:30]), zlib.decompress(z)==d)"],
    [py, "-c", "import sqlite3; c=sqlite3.connect(':memory:'); c.execute('create table t(a int, b text)'); c.executemany('insert into t values(?,?)', [(i, str(i*i)) for i in range(500)]); print(c.execute('select sum(a), count(*), max(length(b)) from t where a%7=3').fetchall())"],
    [py, "-c", "from decimal import Decimal, getcontext; getcontext().prec=60; print(Decimal(2).sqrt(), Decimal(1)/Decimal(7))"],
    [py, "-c", "import math; print([round(f(x), 12) for f in (math.sin, math.exp, math.log1p, math.sqrt, math.atan) for x in (0.1, 1.5, 7.25)], math.factorial(40), math.gcd(2**64-1, 3**40))"],
    [py, "-c", "print(2**4000 % 10**40, pow(3, 10**6, 10**9+7), (10**50)//7, divmod(-17, 5), 1e308*10, float('nan') != float('nan'), 0.1+0.2)"],
    [py, "-c", "import random; random.seed(7); a=[random.random() for _ in range(5000)]; a.sort(); print(a[0], a[2500], a[-1], sum(a))"],
    [py, "-c", "import struct; print(struct.pack('<IdHq', 1, 2.5, 3, -4).hex(), struct.unpack('>3sf', b'abc\\x40\\x49\\x0f\\xdb'))"],
    [py, "-c", "import itertools, collections; print(collections.Counter(''.join(p) for p in itertools.permutations('abcd', 3)).most_common(2), sum(1 for _ in itertools.combinations(range(20), 5)))"],
    [py, "-c", "s=0\nfor i in range(200000): s+=i*i%7\nprint(s)"],
    [py, "-c", "def fib(n): return n if n<2 else fib(n-1)+fib(n-2)\nprint(fib(24))"],
    [py, "-c", "class A:\n    def __init__(s, v): s.v=v\n    def __lt__(s, o): return s.v<o.v\nprint(sorted([A(i*37%101) for i in range(300)])[17].v)"],
    [py, "-c", "import datetime, calendar; d=datetime.datetime(2027, 4, 22, 10, 30); print(d.isoformat(), d.strftime('%A %j'), calendar.isleap(2028), (d-datetime.datetime(1970,1,1)).total_seconds())"],
    [py, "-c", "print('%.17g %r %s' % (1/3, 2.5e-300, 10**20), f'{12345.678:,.2f} {255:#x} {-7:05d}', 'ĀÉí日本語'.encode('utf-8').hex(), 'straße'.upper(), 'x'.join(map(str, range(12))))"],
    [py, "-c", "import os, tempfile; d=tempfile.mkdtemp(); p=os.path.join(d,'f'); open(p,'w').write('kept\\n'*100); print(os.path.getsize(p), open(p).read(10).strip(), sorted(os.listdir(d))); os.remove(p); os.rmdir(d)"],
    [py, "-c", "import array, bisect, heapq; a=array.array('d', (i*0.5 for i in range(1000))); h=[(i*31)%97 for i in range(200)]; heapq.heapify(h); print(sum(a), bisect.bisect(a, 250.25), [heapq.heappop(h) for _ in range(5)])"],
    [py, "-c", "try:\n    {}['k']\nexcept KeyError as e:\n    print('caught', repr(e))\ntry:\n    1/0\nexcept ZeroDivisionError as e:\n    print(e)\nimport traceback\ndef f(): raise ValueError('deep')\ntry:\n    f()\nexcept ValueError:\n    print(traceback.format_exc().splitlines()[-1])"],
    [py, "-c", "import sys; sys.setrecursionlimit(5000)\ndef d(n): return 0 if n==0 else 1+d(n-1)\nprint(d(3000))"],
    [py, "-c", "g=(x*x for x in range(10**5)); print(sum(g)); import functools; print(functools.reduce(lambda a,b:(a*31+b)%1000003, range(50000)))"],
    [py, "-c", "import ast, dis, io; t=ast.parse('a=[i for i in range(9) if i%2]'); print(ast.dump(t)[:80]); s=io.StringIO(); dis.dis(compile(t,'x','exec'), file=s); print(len(s.getvalue().splitlines()))"],
    [py, "-c", "import sys; sys.exit(3)"],
    [py, "-c", "import os; os.write(2, b'to stderr\\n'); raise SystemExit('bye')"],
]


def main():
    root, prefix = sys.argv[1], sys.argv[2:]
    bad = 0
    for cmd in works:
        native = subprocess.run(["chroot", root] + cmd, capture_output=True, timeout=300)
        under = subprocess.run(["chroot", root] + prefix + cmd, capture_output=True, timeout=300)
        same = (native.returncode, native.stdout, native.stderr) == (under.returncode, under.stdout, under.stderr)
        label = " ".join(cmd)[:90].replace("\n", "\\n")
        print(("ok   " if same else "DIFF ") + label, flush=True)
        if not same:
            bad += 1
            print(f"     the processor: exit {native.returncode}, {native.stdout[-200:]!r} {native.stderr[-200:]!r}")
            print(f"     translated:    exit {under.returncode}, {under.stdout[-200:]!r} {under.stderr[-300:]!r}")
    print(f"{len(works) - bad} of {len(works)} agree")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
