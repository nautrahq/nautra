# SPDX-License-Identifier: Apache-2.0
import asyncio, ctypes, errno, fcntl, mmap, multiprocessing, os, pathlib, platform, pwd, queue, resource, select, signal, socket, stat, struct, subprocess, sys, tempfile, threading, time

checks = []


def check(work):
    checks.append(work)
    return work


def named(work):
    try:
        return work()
    except OSError as error:
        return errno.errorcode.get(error.errno, str(error))


def failure(work, *given):
    """The name of the error a call ends with, or None."""
    try:
        work(*given)
    except OSError as error:
        return errno.errorcode.get(error.errno, str(error))


def near(seconds, wanted, late=2.0):
    return "on time" if wanted * 0.9 <= seconds < wanted + late else f"{seconds:.2f} s instead of {wanted}"


def sh(line, **more):
    done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=60, **more)
    return done.returncode, done.stdout, done.stderr


@check
def far_up_in_memory():
    import platform
    libc = ctypes.CDLL(None)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    words = [0xad400400, 0x3dc00803, 0x529fffe2, 0x4e032004, 0x4ea41c83, 0x71000442, 0x54ffffa1, 0x3d800024, 0xd65f03c0]

    def looked_up(data):
        if platform.machine() == "aarch64":
            code = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
            code.write(struct.pack(f"<{len(words)}I", *words))
            out = ctypes.create_string_buffer(16)
            run = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_char_p)(ctypes.addressof(ctypes.c_char.from_buffer(code)))
            for _ in range(4):
                run(data, ctypes.cast(out, ctypes.c_char_p))
            return out.raw.hex()
        table, at = data[:32], data[32:]
        for _ in range(65535):
            found = bytes(table[x] if x < 32 else 0 for x in at)
            at = found
        return found.hex()

    reserved = libc.mmap(None, 940 << 20, 0, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS, -1, 0)
    r, w = os.pipe()
    for depth in range(3):
        os.write(w, looked_up(bytes((x * 7 + 3 + depth) % 32 for x in range(48))).encode() + b" ")
        if depth == 2:
            os._exit(0)
        if os.fork() != 0:
            os.wait()
            if depth:
                os._exit(0)
            return reserved not in (None, 2**64 - 1), os.read(r, 4096)


@check
def children_share_an_offset():
    return sh("(echo a; sh -c 'echo b'; cat /dev/null; echo c) > f; cat f; { read x; cat; } < f")[1]


@check
def duplicates_share_an_offset():
    fd = os.open("d", os.O_RDWR | os.O_CREAT)
    other = os.dup(fd)
    os.write(fd, b"one")
    os.write(other, b"two")
    pid = os.fork()
    if pid == 0:
        os.write(fd, b"three")
        os._exit(0)
    os.waitpid(pid, 0)
    os.write(other, b"four")
    return open("d").read(), os.lseek(fd, 0, 1)


@check
def appending():
    a = os.open("ap", os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    b = os.open("ap", os.O_WRONLY | os.O_APPEND)
    for k in range(3):
        os.write(a, b"a")
        os.write(b, b"b")
    return open("ap").read()


@check
def a_sleep_holds_up_no_other_thread():
    seen = []
    begun = time.monotonic()
    group = [threading.Thread(target=lambda: (time.sleep(0.5), seen.append(1))) for _ in range(8)]
    [t.start() for t in group]
    [t.join() for t in group]
    return len(seen), near(time.monotonic() - begun, 0.5)


@check
def a_sleep_holds_up_no_other_process():
    begun = time.monotonic()
    group = [subprocess.Popen(["sleep", "1"]) for _ in range(4)]
    codes = [p.wait() for p in group]
    return codes, near(time.monotonic() - begun, 1)


@check
def waits_that_end():
    begun = time.monotonic()
    event = threading.Event()
    lock = threading.Lock()
    lock.acquire()
    said = [event.wait(0.3), lock.acquire(timeout=0.3)]
    try:
        queue.Queue().get(timeout=0.3)
    except queue.Empty:
        said.append("empty")
    return said, near(time.monotonic() - begun, 0.9)


@check
def a_condition_is_passed_on():
    turn = [0]
    ready = threading.Condition()
    order = []

    def play(me):
        for _ in range(20):
            with ready:
                ready.wait_for(lambda: turn[0] % 3 == me)
                order.append(me)
                turn[0] += 1
                ready.notify_all()

    group = [threading.Thread(target=play, args=(k,)) for k in range(3)]
    [t.start() for t in group]
    [t.join() for t in group]
    return order == [0, 1, 2] * 20


@check
def selecting():
    r, w = os.pipe()
    begun = time.monotonic()
    first = select.select([r], [w], [], 0.2)
    second = select.select([r], [], [], 0.2)
    os.write(w, b"x")
    third = select.select([r], [], [], 5)
    poller = select.poll()
    poller.register(r, select.POLLIN)
    return len(first[1]), second, len(third[0]), len(poller.poll(1000)), near(time.monotonic() - begun, 0.2)


@check
def edge_triggered():
    a, b = socket.socketpair()
    watch = select.epoll()
    watch.register(a.fileno(), select.EPOLLIN | select.EPOLLET)
    b.send(b"xx")
    said = [len(watch.poll(0.1)), len(watch.poll(0.1))]
    b.send(b"y")
    said.append(len(watch.poll(0.1)))
    watch.modify(a.fileno(), select.EPOLLIN | select.EPOLLONESHOT)
    return said + [len(watch.poll(0.1)), len(watch.poll(0.1))]


@check
def another_user_and_back():
    os.setegid(1000)
    os.seteuid(1000)
    away = os.geteuid(), os.getegid(), os.getuid()
    os.seteuid(0)
    os.setegid(0)
    back = os.geteuid(), os.getegid()
    os.setresuid(-1, 5, 0)
    return away, back, os.getresuid()


@check
def given_away_for_good():
    os.setgid(33)
    os.setuid(33)
    return os.getresuid(), named(lambda: os.setuid(0))


@check
def files_and_their_owners():
    pathlib.Path("o").write_text("x")
    os.chown("o", 33, 34)
    os.chmod("o", 0o640)
    os.utime("o", (1000, 2000))
    s = os.stat("o")
    os.truncate("o", 10)
    return s.st_uid, s.st_gid, oct(s.st_mode), s.st_atime, s.st_mtime, os.path.getsize("o"), open("o", "rb").read()


@check
def links():
    pathlib.Path("l").write_text("x")
    os.link("l", "l2")
    os.symlink("l", "s")
    pathlib.Path("l2").write_text("changed")
    said = open("l").read(), os.stat("l").st_nlink, os.readlink("s"), os.stat("l").st_ino == os.stat("l2").st_ino
    os.unlink("l")
    return said, open("l2").read(), os.path.exists("s"), os.stat("l2").st_nlink


@check
def an_open_file_outlives_its_name():
    f = open("gone", "w+")
    f.write("still here")
    f.flush()
    os.unlink("gone")
    pathlib.Path("gone").write_text("another")
    f.seek(0)
    return f.read(), open("gone").read(), os.fstat(f.fileno()).st_nlink


@check
def renamed_while_open():
    f = open("was", "w")
    f.write("one")
    f.flush()
    os.rename("was", "is")
    f.write("two")
    f.close()
    return open("is").read(), os.path.exists("was")


@check
def at_a_place():
    fd = os.open("pos", os.O_RDWR | os.O_CREAT)
    os.pwrite(fd, b"tail", 10)
    os.write(fd, b"head")
    return os.pread(fd, 20, 0), os.lseek(fd, 0, 1), os.lseek(fd, -2, 2), os.preadv(fd, [bytearray(4)], 10), named(lambda: os.posix_fallocate(fd, 0, 100)), os.fstat(fd).st_size


@check
def refused():
    os.mkdir("dir")
    pathlib.Path("dir/in").write_text("")
    return [named(w) for w in [lambda: os.rmdir("dir"), lambda: os.mkdir("dir"), lambda: os.open("none", 0), lambda: os.open("dir", os.O_WRONLY), lambda: os.open("dir/in", os.O_CREAT | os.O_EXCL), lambda: os.read(99, 1), lambda: os.unlink("dir"), lambda: os.rename("dir", "dir/in2"), lambda: os.listdir("dir/in"), lambda: os.open("dir/in/x", 0), lambda: os.readlink("dir"), lambda: os.write(os.open("dir/in", 0), b"x"), lambda: os.open("x" * 300, os.O_CREAT), lambda: os.lseek(os.pipe()[0], 0, 0)]]


@check
def locks():
    f = open("lock", "w")
    g = open("lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    held = named(lambda: fcntl.flock(g, fcntl.LOCK_EX | fcntl.LOCK_NB))
    fcntl.flock(f, fcntl.LOCK_UN)
    free = named(lambda: fcntl.flock(g, fcntl.LOCK_EX | fcntl.LOCK_NB))
    fcntl.lockf(f, fcntl.LOCK_EX)
    pid = os.fork()
    if pid == 0:
        os._exit(7 if named(lambda: fcntl.lockf(g, fcntl.LOCK_EX | fcntl.LOCK_NB)) in ("EAGAIN", "EACCES") else 8)
    return held, free, os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


@check
def many_names():
    os.mkdir("many")
    for k in range(700):
        pathlib.Path(f"many/{k}").write_text(str(k))
    names = sorted(os.listdir("many"), key=int)
    for k in range(0, 700, 2):
        os.unlink(f"many/{k}")
    return len(names), names[-1], len(os.listdir("many")), sum(int(open(f"many/{k}").read()) for k in range(1, 700, 2))


@check
def mapped_files():
    pathlib.Path("map").write_bytes(b"a" * 8192)
    with open("map", "r+b") as f:
        m = mmap.mmap(f.fileno(), 8192)
        m[0:4] = b"MMAP"
        m[5000:5003] = b"two"
        m.flush()
        seen = open("map", "rb").read()
        f.seek(100)
        f.write(b"written")
        f.flush()
        through = m[99:108]
        if os.fork() == 0:
            with open("map", "r+b") as other:
                other.seek(200)
                other.write(b"by a child")
            m[300:304] = b"both"
            os._exit(0)
        os.wait()
        shared = m[199:211], m[299:305], open("map", "rb").read()[299:305]
        m.close()
    return seen[:6], seen[4999:5004], through, shared


@check
def memory_given_back_and_moved():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = libc.mremap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mremap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int, ctypes.c_void_p]
    mib, private, fixed = 1 << 20, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS, 16
    at = libc.mmap(None, 12 * mib, 3, private, -1, 0)
    for k in range(12):
        ctypes.memset(at + k * mib, 65 + k, mib)
    seen = [libc.munmap(at + 4 * mib, 4 * mib)]
    seen.append((ctypes.string_at(at + 4 * mib - 2, 2), ctypes.string_at(at + 8 * mib, 2)))
    again = libc.mmap(at + 4 * mib, 4 * mib, 3, private | fixed, -1, 0)
    seen.append((again == at + 4 * mib, ctypes.string_at(at + 4 * mib, 4 * mib).count(0) == 4 * mib))
    ctypes.memset(at + 5 * mib, 90, 4096)
    libc.madvise(ctypes.c_void_p(at + 8 * mib), ctypes.c_size_t(2 * mib), 4)
    seen.append((ctypes.string_at(at + 9 * mib, 3), ctypes.string_at(at + 10 * mib, 3)))
    held = libc.mmap(None, 4096, 3, private, -1, 0)
    moved = libc.mremap(at, 12 * mib, 40 * mib, 1, None)
    seen.append([ctypes.string_at(moved + k * mib, 1) for k in range(14)] + [ctypes.string_at(moved + 5 * mib + 4095, 2)])
    seen.append(ctypes.string_at(moved + 12 * mib, 28 * mib).count(0) == 28 * mib)
    over = libc.mremap(moved, 8 * mib, 8 * mib, 3, moved + 4 * mib)
    seen.append((over == 2**64 - 1, errno.errorcode.get(ctypes.get_errno())))
    other = libc.mmap(None, 8 * mib, 3, private, -1, 0)
    placed = libc.mremap(moved, 8 * mib, 8 * mib, 3, other)
    seen.append((placed == other, ctypes.string_at(other + 3 * mib, 1), ctypes.string_at(moved + 10 * mib, 1)))
    ctypes.memset(moved + 20 * mib, 1, 12 * mib)
    seen.append((libc.munmap(moved + 8 * mib, 32 * mib), libc.munmap(other, 8 * mib), libc.munmap(held, 4096)))
    fresh = libc.mmap(None, 44 * mib, 3, private, -1, 0)
    seen.append(ctypes.string_at(fresh, 44 * mib).count(0) == 44 * mib)
    return seen


@check
def shown_at_more_places():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype, libc.mmap.argtypes = ctypes.c_uint64, [ctypes.c_uint64, ctypes.c_uint64, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int64]
    libc.munmap.argtypes = [ctypes.c_uint64, ctypes.c_uint64]
    libc.mremap.restype, libc.mremap.argtypes = ctypes.c_uint64, [ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_int]
    S, P, F, A = 1, 2, 16, 32
    seen = []
    say = lambda *what: seen.append(what)
    def put(a, b): ctypes.memmove(a, b, len(b))
    def get(a, n): return ctypes.string_at(a, n)
    def other(f):
        r, w = os.pipe(); p = os.fork()
        if p == 0:
            try: os.write(w, repr(f()).encode())
            except BaseException as e: os.write(w, repr(e).encode())
            os._exit(0)
        os.close(w); os.waitpid(p, 0); s = os.read(r, 4000); os.close(r); return s.decode()
    fd = os.open("/tmp/shown-twice", os.O_RDWR | os.O_CREAT); os.write(fd, bytes(range(256)) * 1024)  # 256 KiB
    a = libc.mmap(0, 200000, 3, S, fd, 0)
    b = libc.mmap(0, 8192, 3, S, fd, 4096)            # the same bytes at another place
    put(a + 4100, b"one"); say(get(b + 4, 3), os.pread(fd, 3, 4100))
    put(b + 8, b"two"); say(get(a + 4104, 3), other(lambda: (get(a + 4104, 3), os.pread(os.open("/tmp/shown-twice", 0), 3, 4104))))
    say(other(lambda: put(a + 70000, b"child")), get(a + 70000, 5), os.pread(fd, 5, 70000))
    os.pwrite(fd, b"written", 100000); say(get(a + 100000, 7), other(lambda: get(a + 100000, 7)))
    # a hole in the middle, and something private in it
    say(libc.munmap(a + 65536 + 4096, 8192)); q = libc.mmap(a + 65536 + 4096, 4096, 3, P | A | F, -1, 0); put(q, b"mine")
    say(get(a + 65536, 4), get(a + 65536 + 12288, 4), get(q, 8), os.pread(fd, 4, 65536 + 4096))
    put(a + 65536, b"edge"); say(other(lambda: os.pread(fd, 4, 65536)), other(lambda: put(a + 65540, b"chld")), get(a + 65536, 8), get(q, 4))
    # at an address its frames do not fit
    r = libc.mmap(0, 1 << 20, 0, P | A, -1, 0); base = (r + 65535) // 65536 * 65536 + 4096
    c = libc.mmap(base, 12288, 3, S | F, fd, 131072); say(c == base, get(c, 4)); put(c, b"skew"); say(os.pread(fd, 4, 131072), other(lambda: get(a + 131072, 4)))
    say(other(lambda: put(a + 131076, b"back")), get(c, 8))
    # the file grows, and is cut
    os.ftruncate(fd, 1 << 20); d = libc.mmap(0, 1 << 20, 3, S, fd, 0); put(d + 1000000, b"far"); os.ftruncate(fd, 150000); os.ftruncate(fd, 1 << 20)
    say(get(d + 149998, 4), get(d + 1000000, 3), os.pread(fd, 3, 1000000))
    e = libc.mmap(0, 65536, 3, S | A, -1, 0); put(e + 65530, b"moved!"); g = libc.mremap(e, 65536, 131072, 1); say(get(g + 65530, 6))
    say(other(lambda: put(g + 5, b"kid")), get(g + 5, 3))
    libc.madvise(ctypes.c_uint64(g), ctypes.c_size_t(4096), 4); say(get(g + 5, 3))
    for x, n in ((a, 200000), (b, 8192), (c, 12288), (d, 1 << 20)): libc.munmap(x, n)
    say(os.pread(fd, 8, 131072), os.pread(fd, 3, 4100), os.pread(fd, 8, 65536)); os.close(fd); say(open("/tmp/shown-twice", "rb").read()[4100:4107])
    os.unlink("/tmp/shown-twice")
    return seen


@check
def a_fork_shares_until_written():
    # What either side writes the other does not see, whoever writes first, and
    # what nobody writes is there for both, however many there are.
    size, mine = 24 << 20, bytearray(b"m" * (24 << 20))
    def child(act):
        r, w = os.pipe()
        p = os.fork()
        if p == 0:
            os.close(r)
            os.write(w, repr(act()).encode())
            os._exit(0)
        os.close(w)
        said = b"".join(iter(lambda: os.read(r, 4096), b"")).decode()
        os.close(r)
        return said, os.waitpid(p, 0)[1]
    def writes():
        mine[5], mine[size - 1] = 1, 2
        return mine[5], mine[6], mine[size - 1], child(lambda: (mine[5], mine.count(b"m")))
    seen = [child(writes), mine[5], mine[size - 1], child(lambda: mine.count(b"m") == size)]
    go, gate = os.pipe()
    all = []
    for k in range(200):
        p = os.fork()
        if p == 0:
            os.close(gate)
            os.read(go, 1)
            mine[k * 4096] = k % 100
            os._exit(mine[k * 4096] + (mine[k * 4096 + 4096] != 109))
        all.append(p)
    mine[0] = 200
    os.close(gate)
    ends = [os.waitpid(p, 0)[1] >> 8 for p in all]
    os.close(go)
    return seen + [ends == [k % 100 for k in range(200)], mine[0], mine.count(b"m") == size - 1]


@check
def what_proc_says_and_takes():
    def put(path, text):
        with open(path, "w") as f:
            f.write(text)
    adjust = "/proc/self/oom_score_adj"
    seen = [named(lambda: put(adjust, text)) for text in ("500", "1001", "x", "-1000")] + [open(adjust).read()]
    put(adjust, "0")
    seen += [open(adjust).read(), named(lambda: put("/proc/sys/kernel/shmmax", "1"))]
    for name in ("kernel/shmmax", "kernel/shmall", "kernel/shmmni", "kernel/sem", "kernel/msgmni", "kernel/overflowuid", "fs/lease-break-time", "fs/pipe-user-pages-soft", "fs/mqueue/msg_max", "fs/inotify/max_queued_events"):
        seen.append(open("/proc/sys/" + name).read())
    seen += [open("/proc/sysvipc/" + name).readline() for name in ("shm", "sem", "msg")]
    r, w = os.pipe()
    told = [line.split(":")[0] for line in open(f"/proc/self/fdinfo/{w}")]
    return seen + [told, str(w) in os.listdir("/proc/self/fdinfo")]


@check
def standard_streams_of_a_run_given_no_input():
    told = [(oct(stat.S_IFMT(os.fstat(fd).st_mode)), os.isatty(fd)) for fd in (0, 1, 2)]
    found = [told, os.fstat(0).st_rdev, os.readlink("/proc/self/fd/0"), os.read(0, 10), os.lseek(0, 0, 1)]
    watch = select.epoll()
    for fd in (0, *(os.open(path, os.O_RDWR) for path in ("/dev/null", "/dev/zero", "/dev/full"))):
        found.append(named(lambda: watch.register(fd, select.EPOLLIN)))
    return found


@check
def memory_shared_with_a_child():
    m = mmap.mmap(-1, 8192)
    pid = os.fork()
    if pid == 0:
        m[0:5] = b"child"
        os._exit(0)
    os.waitpid(pid, 0)
    return m[0:5]


@check
def a_pool_of_processes():
    with multiprocessing.get_context("fork").Pool(3) as pool:
        return pool.map(abs, range(-5, 5))


@check
def a_queue_between_processes():
    context = multiprocessing.get_context("fork")
    q = context.Queue()
    group = [context.Process(target=q.put, args=(k * k,)) for k in range(4)]
    [p.start() for p in group]
    got = sorted(q.get(timeout=20) for _ in group)
    [p.join() for p in group]
    return got, [p.exitcode for p in group]


@check
def much_through_a_pipe():
    done = subprocess.run(["sh", "-c", "cat | wc -c; head -c 300000 /dev/zero | tr '\\0' x"], input=b"y" * 1000000, capture_output=True)
    return done.stdout[:8], len(done.stdout), done.returncode


@check
def signals():
    got = []
    signal.signal(signal.SIGUSR1, lambda *a: got.append("usr1"))
    signal.signal(signal.SIGALRM, lambda *a: got.append("alarm"))
    os.kill(os.getpid(), signal.SIGUSR1)
    signal.setitimer(signal.ITIMER_REAL, 0.2)
    begun = time.monotonic()
    time.sleep(0.6)
    slept = near(time.monotonic() - begun, 0.6)
    child = subprocess.Popen(["sleep", "30"])
    child.terminate()
    stopped = child.wait()
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR2])
    os.kill(os.getpid(), signal.SIGUSR2)
    waited = signal.sigtimedwait([signal.SIGUSR2], 1).si_signo
    nothing = signal.sigtimedwait([signal.SIGUSR2], 0.2)
    return got, slept, stopped, waited, nothing


@check
def a_timer_ends_a_busy_loop():
    def stop(*_):
        raise TimeoutError
    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 0.3)
    begun = time.monotonic()
    try:
        while True:
            pass
    except TimeoutError:
        return near(time.monotonic() - begun, 0.3)


@check
def stopped_and_continued():
    child = subprocess.Popen(["sh", "-c", "kill -STOP $$; echo on"], stdout=subprocess.PIPE)
    _, status = os.waitpid(child.pid, os.WUNTRACED)
    said = os.WIFSTOPPED(status), os.WSTOPSIG(status)
    os.kill(child.pid, signal.SIGCONT)
    return said, child.stdout.read(), child.wait()


@check
def a_group_is_signalled():
    child = subprocess.Popen(["sh", "-c", "sleep 30 & sleep 30; echo no"], start_new_session=True)
    time.sleep(0.3)
    os.killpg(child.pid, signal.SIGKILL)
    return child.wait()


@check
def faults():
    said = []
    for code in ["import ctypes; ctypes.string_at(8)", "import os; os.abort()", "import os,signal; os.kill(os.getpid(), signal.SIGTERM)"]:
        said.append(subprocess.run([sys.executable, "-c", code], capture_output=True).returncode)
    found = subprocess.run([sys.executable, "-X", "faulthandler", "-c", "import ctypes; ctypes.string_at(8)"], capture_output=True, text=True).stderr.split("\n")[0]
    return said, found


def talk(family, address, wait=0.0):
    server = socket.socket(family, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(address)
    server.listen(5)
    said = []

    def serve():
        for _ in range(3):
            peer, _ = server.accept()
            with peer:
                got = b""
                while chunk := peer.recv(70000):
                    got += chunk
                peer.sendall(got.upper())

    thread = threading.Thread(target=serve)
    thread.start()
    for k in range(3):
        c = socket.socket(family, socket.SOCK_STREAM)
        c.connect(server.getsockname())
        c.sendall(b"hello" * (k * 30000 + 1))
        c.shutdown(socket.SHUT_WR)
        back = b""
        while chunk := c.recv(70000):
            back += chunk
        said.append((len(back), back[:5]))
        c.close()
    thread.join()
    server.close()
    return said


@check
def a_server_on_loopback():
    return talk(socket.AF_INET, ("127.0.0.1", 0))


@check
def a_server_on_loopback_six():
    return talk(socket.AF_INET6, ("::1", 0))


@check
def a_server_at_a_path():
    return talk(socket.AF_UNIX, "sock"), stat.S_ISSOCK(os.stat("sock").st_mode), talk(socket.AF_UNIX, "\0abstract")


@check
def between_processes_on_loopback():
    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]
    child = subprocess.Popen([sys.executable, "-c", f"import socket; s = socket.create_connection(('localhost', {port})); s.sendall(b'from a child'); print(s.recv(100).decode(), s.getpeername()[0])"], stdout=subprocess.PIPE, text=True)
    peer, where = server.accept()
    got = peer.recv(100)
    peer.sendall(b"answered")
    return got, where[0], child.communicate()[0], named(lambda: socket.create_connection(("127.0.0.1", 1), 2))


@check
def datagrams():
    a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    a.bind(("127.0.0.1", 0))
    b.sendto(b"one", a.getsockname())
    b.sendto(b"second", a.getsockname())
    said = a.recvfrom(10)[0], a.recvfrom(10)[0]
    c, d = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    c.send(b"x")
    c.send(b"yy")
    return said, d.recv(10), d.recv(10)


@check
def ports_by_address():
    def refused(*addresses):
        held = []
        try:
            for family, host, only in addresses:
                s = socket.socket(family)
                held.append(s)
                if family == socket.AF_INET6:
                    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, only)
                s.bind((host, held[0].getsockname()[1] if len(held) > 1 else 0))
                s.listen()
            return "both"
        except OSError as e:
            return errno.errorcode[e.errno]
        finally:
            for s in held:
                s.close()
    four, six = socket.AF_INET, socket.AF_INET6
    both = socket.create_server(("::", 0), family=six, dualstack_ipv6=True)
    plain = socket.create_connection(("127.0.0.1", both.getsockname()[1]))
    name, peer = both.accept()
    only_four = socket.create_server(("127.0.0.1", 0))
    s = socket.socket(six)
    return (refused((four, "127.0.0.1", 0), (six, "::1", 1)), refused((four, "0.0.0.0", 0), (six, "::", 1)), refused((four, "0.0.0.0", 0), (six, "::", 0)),
            refused((four, "127.0.0.1", 0), (four, "0.0.0.0", 0)), refused((four, "127.0.0.1", 0), (four, "127.0.0.2", 0)),
            peer[0], name.getsockname()[0], named(lambda: s.connect(("::1", only_four.getsockname()[1]))))


@check
def integers_are_thirty_two_bits():
    import platform
    arm = platform.machine() == "aarch64"
    libc = ctypes.CDLL(None, use_errno=True)

    def call(names, *given):
        ctypes.set_errno(0)
        said = libc.syscall(ctypes.c_long(names[0] if arm else names[1]), *[ctypes.c_ulong(x) if isinstance(x, int) else ctypes.c_char_p(x) for x in given])
        return said if said != -1 else errno.errorcode[ctypes.get_errno()]

    here, junk = 4294967196, 0x1234567800000000
    fd = call((56, 257), here, b"made", junk | os.O_CREAT | os.O_RDWR, 0o600)
    return (call((34, 258), here, b"d", 0o700), os.path.isdir("d"), fd == junk, os.path.exists("made"), call((48, 269), junk | here, b"made", 0),
            call((38, 264), here, b"made", here, b"moved"), os.path.exists("moved"), call((54, 260), here, b"moved", 4294967295, 4294967295, 0), os.stat("moved").st_uid,
            call((129, 62), junk | os.getpid(), junk), call((147, 117), 4294967295, 4294967295, 4294967295), os.getresuid() == (0, 0, 0),
            call((62, 8), junk | fd, 0, junk | 2), call((57, 3), junk | fd), call((57, 3), junk | fd), call((260, 61), 4294967295, 0, 0, 0))


@check
def a_descriptor_is_passed():
    a, b = socket.socketpair()
    pathlib.Path("passed").write_text("through")
    f = open("passed")
    socket.send_fds(a, [b"fd"], [f.fileno()])
    _, fds, _, _ = socket.recv_fds(b, 10, 1)
    return os.read(fds[0], 20)


@check
def an_event_loop():
    async def main():
        async def serve(r, w):
            w.write((await r.readline()).upper())
            await w.drain()
            w.close()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def ask(k):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(f"q{k}\n".encode())
            said = await r.read()
            w.close()
            return said
        answers = await asyncio.gather(*[ask(k) for k in range(10)])
        child = await asyncio.create_subprocess_exec("echo", "child", stdout=subprocess.PIPE)
        out, _ = await child.communicate()
        begun = time.monotonic()
        await asyncio.gather(*[asyncio.sleep(0.3) for _ in range(5)])
        return answers, out, near(time.monotonic() - begun, 0.3), await asyncio.to_thread(sum, [1, 2])
    return asyncio.run(main())


@check
def what_proc_says():
    me = open("/proc/self/status").read()
    return ("Pid:\t%d\n" % os.getpid()) in me, "VmRSS" in me, len(open("/proc/self/maps").read()) > 100, os.readlink("/proc/self/exe") == os.path.realpath(sys.executable), open("/proc/self/cmdline").read().split("\0")[0] != "", sorted(os.listdir("/proc/self/fd"))[:3], "MemTotal" in open("/proc/meminfo").read(), open("/proc/self/stat").read().split()[0] == str(os.getpid()), str(os.getpid()) in os.listdir("/proc"), "processor" in open("/proc/cpuinfo").read(), len(open("/proc/self/mountinfo").read()) > 0, int(open("/proc/sys/kernel/pid_max").read()) > 0


@check
def through_proc_and_dev():
    pathlib.Path("via").write_text("via fd")
    f = open("via")
    with open("/dev/null", "w") as n:
        n.write("x")
    return open(f"/proc/self/fd/{f.fileno()}").read(), open(f"/dev/fd/{f.fileno()}").read(), sh("echo to stderr > /dev/stderr"), sh("echo in | cat /dev/stdin")[1], os.path.exists("/dev/shm"), len(open("/dev/urandom", "rb").read(8)), stat.S_ISCHR(os.stat("/dev/null").st_mode)


@check
def limits_and_usage():
    resource.setrlimit(resource.RLIMIT_NOFILE, (100, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    fds = []
    said = named(lambda: [fds.append(os.open("/dev/null", 0)) for _ in range(200)])
    [os.close(fd) for fd in fds]
    used = resource.getrusage(resource.RUSAGE_SELF)
    return said, len(fds) > 80, resource.getrlimit(resource.RLIMIT_NOFILE)[0], used.ru_maxrss > 0, time.process_time() > 0, os.sysconf("SC_PAGE_SIZE"), os.cpu_count() >= 1


@check
def more_than_a_thousand_open():
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (4096, hard))
    fds = [os.open("/dev/null", 0) for _ in range(1500)]
    return len(set(fds))


@check
def copying():
    pathlib.Path("from").write_bytes(b"0123456789" * 1000)
    a = os.open("from", 0)
    b = os.open("to", os.O_RDWR | os.O_CREAT)
    sent = os.sendfile(b, a, 5, 100)
    copied = named(lambda: os.copy_file_range(a, b, 50, 0))
    return sent, copied, os.path.getsize("to"), pathlib.Path("to").read_bytes()[:10]


@check
def watched():
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(0o4000)
    os.mkdir("w")
    number = libc.inotify_add_watch(fd, b"w", 0x100 | 0x200 | 0x8)
    pathlib.Path("w/new").write_text("x")
    os.unlink("w/new")
    raw = os.read(fd, 4096)
    masks = []
    while raw:
        _, mask, _, size = struct.unpack_from("iIII", raw)
        masks.append((mask, raw[16:16 + size].split(b"\0")[0]))
        raw = raw[16 + size:]
    return number, masks


@check
def timers_as_descriptors():
    fd = os.timerfd_create(time.CLOCK_MONOTONIC)
    os.timerfd_settime(fd, initial=0.2, interval=0.1)
    begun = time.monotonic()
    first = struct.unpack("Q", os.read(fd, 8))[0]
    time.sleep(0.35)
    later = struct.unpack("Q", os.read(fd, 8))[0]
    return first, later in (3, 4), near(time.monotonic() - begun, 0.55)


def raw(arm, amd, *given):
    import platform
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    said = libc.syscall(ctypes.c_long(arm if platform.machine() == "aarch64" else amd), *[ctypes.c_long(x) if isinstance(x, int) else x for x in given])
    return said if said >= 0 else errno.errorcode[ctypes.get_errno()]


def pieces(*all):
    return ctypes.create_string_buffer(b"".join(struct.pack("<QQ", at, size) for at, size in all), max(16 * len(all), 16))


@check
def memory_of_another_process():
    read, write = (270, 310), (271, 311)
    told, tell = os.pipe()
    done, finish = os.pipe()
    theirs = ctypes.create_string_buffer(b"what the child holds" + bytes(200000), 200020)
    at = ctypes.addressof(theirs)
    child = os.fork()
    if child == 0:
        os.close(finish)
        theirs[:4] = b"WHAT"
        theirs[199990:199994] = b"last"
        os.write(tell, b"x")
        os.read(done, 1)
        os.write(tell, theirs[5:12])
        os._exit(0)
    os.read(told, 1)
    mine = ctypes.create_string_buffer(200020)
    here = ctypes.addressof(mine)
    one = raw(*read, child, pieces((here, 4), (here + 10, 16)), 2, pieces((at, 20)), 1, 0)
    first = (one, mine.raw[:4], mine.raw[10:26])
    whole = (raw(*read, child, pieces((here, 200020)), 1, pieces((at, 200020)), 1, 0), mine.raw[199988:199996])
    mine[:7] = b"written"
    wrote = raw(*write, child, pieces((here, 7)), 1, pieces((at + 5, 7)), 1, 0)
    own = (raw(*read, os.getpid(), pieces((here + 100, 7)), 1, pieces((here, 7)), 1, 0), mine.raw[100:107])
    hole = mmap.mmap(-1, 1 << 17)
    top = ctypes.addressof(ctypes.c_char.from_buffer(hole)) + 65535 & ~65535
    ctypes.CDLL(None).munmap(ctypes.c_void_p(top), ctypes.c_size_t(65536))
    wrong = [
        raw(*read, child, pieces((here, 4)), 1, pieces((8, 4)), 1, 0),
        raw(*read, os.getpid(), pieces((here, 4)), 1, pieces((top, 4)), 1, 0),
        raw(*read, os.getpid(), pieces((here, 8)), 1, pieces((here, 4), (top, 4)), 2, 0),
        raw(*read, os.getpid(), pieces((8, 4)), 1, pieces((here, 4)), 1, 0),
        raw(*read, child, pieces((here, 4)), 1, pieces((at, 4)), 1, 1),
        raw(*read, child, pieces((here, 0)), 1, pieces((at, 4)), 1, 0),
        raw(*read, child, pieces((here, 4)), 1, pieces((at, 4)), 1025, 0),
        raw(*read, 4000000, pieces((here, 4)), 1, pieces((at, 4)), 1, 0),
        raw(*read, child, 8, 1, pieces((at, 4)), 1, 0),
    ]
    os.close(finish)
    said = os.read(told, 7)
    os.waitpid(child, 0)
    return first, whole, wrote, own, wrong, said


@check
def spliced_through_pipes():
    r, w = os.pipe()
    r2, w2 = os.pipe()
    with open("from", "wb") as f:
        f.write(bytes(range(256)) * 1000)
    source, to = os.open("from", os.O_RDONLY), os.open("to", os.O_RDWR | os.O_CREAT)
    said = [os.splice(source, w, 10), os.splice(source, w, 10, offset_src=1000), os.lseek(source, 0, 1)]
    said += [raw(77, 276, r, w2, 15, 0), os.read(r2, 100).hex()]
    said += [os.splice(r, to, 100), os.splice(source, w, 5), os.splice(r, to, 100, offset_dst=30), os.lseek(to, 0, 1), os.pread(to, 100, 0).hex()]
    moved = 0
    while n := os.splice(source, w, 1 << 20):
        while n:
            k = os.splice(r, to, n)
            n, moved = n - k, moved + k
    said += [moved, os.fstat(to).st_size]
    room = os.splice(os.open("/dev/zero", os.O_RDONLY), w, 1 << 20)
    said += [room, named(lambda: os.splice(source, w, 1, offset_src=0, flags=2)), named(lambda: os.splice(r2, w, 1, flags=2))]
    said += [named(lambda: os.splice(source, to, 1)), named(lambda: os.splice(r, w, 1)), named(lambda: os.splice(r, to, 1, offset_src=0)), named(lambda: os.splice(w, to, 1)), named(lambda: os.splice(99, w, 1))]
    added = os.open("to", os.O_WRONLY | os.O_APPEND)
    said += [named(lambda: os.splice(r, added, 1)), raw(76, 275, r, 0, to, 0, 1, 64)]
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    os.close(r2)
    said += [named(lambda: os.splice(r, w2, 1)), os.splice(source, w, 0)]
    a, b = socket.socketpair()
    a.sendall(b"by a socket")
    r3, w3 = os.pipe()
    said += [os.splice(b.fileno(), w3, 100), os.splice(r3, b.fileno(), 100), a.recv(100)]
    os.close(w3)
    said += [os.splice(r3, to, 1)]
    return said


@check
def a_splice_waits():
    r, w = os.pipe()
    out = os.open("out", os.O_RDWR | os.O_CREAT)
    if os.fork() == 0:
        time.sleep(0.2)
        os.write(w, b"late")
        os._exit(0)
    start = time.monotonic()
    n = os.splice(r, out, 100)
    return n, os.pread(out, 10, 0), near(time.monotonic() - start, 0.2)


@check
def memory_into_a_pipe():
    r, w = os.pipe()
    data = ctypes.create_string_buffer(b"one two three", 13)
    at = ctypes.addressof(data)
    said = [raw(75, 278, w, pieces((at, 3), (at + 8, 5)), 2, 0), os.read(r, 100)]
    os.write(w, b"back")
    said += [raw(75, 278, r, pieces((at, 2), (at + 4, 100 % 9)), 2, 0), data.raw]
    said += [raw(75, 278, os.open("/dev/null", os.O_RDWR), pieces((at, 2)), 1, 0), raw(75, 278, w, pieces((8, 2)), 1, 0), raw(75, 278, w, pieces((at, 0)), 1, 0)]
    return said


def event(value, sig, notify, tid=0):
    return ctypes.create_string_buffer(struct.pack("<qiii", value, sig, notify, tid), 64)


def spec(first, every=0.0):
    split = lambda s: (int(s), round(s % 1 * 1e9))
    return ctypes.create_string_buffer(struct.pack("<qqqq", *split(every), *split(first)), 32)


@check
def timers_of_a_process():
    create, asked, missed, settime, delete = (107, 222), (108, 224), (109, 225), (110, 223), (111, 226)
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1, signal.SIGUSR2, signal.SIGALRM])
    made = ctypes.c_int(-1)
    said = [raw(*create, 1, event(77, signal.SIGUSR1, 0), ctypes.byref(made)), made.value]
    one = made.value
    start = time.monotonic()
    said += [raw(*settime, one, 0, spec(0.1), None)]
    got = signal.sigwaitinfo([signal.SIGUSR1])
    said += [near(time.monotonic() - start, 0.1), got.si_code, raw(*missed, one)]
    old = ctypes.create_string_buffer(32)
    said += [raw(*settime, one, 0, spec(100, 5), None), raw(*settime, one, 0, spec(0.02, 0.02), old)]
    every, _, left, _ = struct.unpack("<qqqq", old.raw)
    said += [every, left]
    time.sleep(0.3)
    signal.sigwaitinfo([signal.SIGUSR1])
    many = raw(*missed, one)
    said += ["many" if 8 <= many <= 30 else many]
    said += [raw(*settime, one, 0, spec(0), None), raw(*asked, one, old), old.raw == bytes(32)]
    now = time.time()
    said += [raw(*create, 0, None, ctypes.byref(made)), raw(*settime, made.value, 1, spec(now + 0.1), None)]
    start = time.monotonic()
    got = signal.sigwaitinfo([signal.SIGALRM])
    said += [near(time.monotonic() - start, 0.1), got.si_code]
    said += [raw(*create, 1, event(0, signal.SIGUSR2, 4, threading.get_native_id()), ctypes.byref(made)), raw(*settime, made.value, 0, spec(0.05), None), signal.sigwaitinfo([signal.SIGUSR2]).si_signo]
    said += [raw(*create, 1, event(0, 0, 1), ctypes.byref(made)), raw(*settime, made.value, 0, spec(50), None), raw(*asked, made.value, old), struct.unpack("<qqqq", old.raw)[2]]
    said += [raw(*delete, one), raw(*delete, one), raw(*asked, one, old), raw(*settime, made.value, 0, None, None)]
    said += [raw(*create, 1, event(0, 99, 0), ctypes.byref(made)), raw(*create, 1, event(0, 10, 9), ctypes.byref(made)), raw(*create, 1, event(0, 10, 4, 1), ctypes.byref(made)), raw(*create, 50, None, ctypes.byref(made)), raw(*create, 1, None, None)]
    if os.fork() == 0:
        os._exit(7 if raw(*delete, made.value) == "EINVAL" else 8)
    said += [os.waitstatus_to_exitcode(os.wait()[1])]
    return said


@check
def a_timer_of_work_done():
    create, settime = (107, 222), (110, 223)
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1])
    made = ctypes.c_int(-1)
    said = [raw(*create, 2, event(0, signal.SIGUSR1, 0), ctypes.byref(made)), raw(*settime, made.value, 0, spec(0.2), None)]
    time.sleep(0.5)
    said += [signal.sigtimedwait([signal.SIGUSR1], 0)]
    start = time.process_time()
    while signal.sigtimedwait([signal.SIGUSR1], 0) is None and time.process_time() - start < 5:
        pass
    return said + [near(time.process_time() - start, 0.15)]


@check
def a_terminal_is_asked_for():
    return os.isatty(0), named(lambda: os.ttyname(0)), named(lambda: os.get_terminal_size(1))


@check
def a_pseudo_terminal():
    import pty
    a, b = pty.openpty()
    os.write(a, b"typed\n")
    got = os.read(b, 100)
    os.write(b, b"shown\n")
    seen = b""
    while b"shown\r\n" not in seen:
        seen += os.read(a, 100)
    return os.isatty(b), got, seen


@check
def where_it_is():
    os.makedirs("x/y")
    os.chdir("x/y")
    here = os.getcwd().endswith("x/y")
    fd = os.open("..", os.O_RDONLY | os.O_DIRECTORY)
    pathlib.Path("../beside").write_text("b")
    f = os.open("beside", 0, dir_fd=fd)
    os.fchdir(fd)
    return here, os.read(f, 9), os.getcwd().endswith("/x"), sorted(os.listdir(fd)), os.access("beside", os.R_OK), oct(os.umask(0o27)), oct(os.umask(0))


@check
def deep_recursion_and_big_arguments():
    n = subprocess.run(["sh", "-c", "echo ${#1}", "x", "a" * 100000], capture_output=True, text=True).stdout
    return n, len(subprocess.run(["env"], env={"BIG": "b" * 50000}, capture_output=True, text=True).stdout)


@check
def a_script_and_what_is_not_one():
    pathlib.Path("s.py").write_text("#!/usr/bin/env python3\nimport sys\nprint(sys.argv[1:])\n")
    os.chmod("s.py", 0o755)
    pathlib.Path("no").write_text("x")
    return subprocess.run(["./s.py", "a b"], capture_output=True, text=True).stdout, named(lambda: subprocess.run(["./no"])), named(lambda: subprocess.run(["./none"])), sh("./no; echo $?; nothing; echo $?")[1]


@check
def a_child_is_its_parents():
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        if os.fork() == 0:
            time.sleep(0.3)
            os.write(w, b"init" if os.getppid() != pid else b"other")
            os._exit(0)
        os._exit(3)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), os.read(r, 9), named(lambda: os.waitpid(-1, 0))


def apart(work):
    """What work gives in a process of its own, or how that process ended."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        try:
            said = repr(work())
        except BaseException as error:
            said = f"! {type(error).__name__}: {error}"
        os.write(w, said.encode())
        os._exit(0)
    os.close(w)
    said = b""
    while chunk := os.read(r, 65536):
        said += chunk
    os.close(r)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return said.decode() if code == 0 else (code, said.decode())


def slept(work, seconds):
    start = time.monotonic()
    said = work()
    return said, near(time.monotonic() - start, seconds)


@check
def memory_by_number():
    get, attach, control, detach = (194, 29), (196, 30), (195, 31), (197, 67)
    key = 0x4E000000 + os.getpid()
    one = raw(*get, key, 10000, 0o1600)
    wrong = [raw(*get, key, 10000, 0o3600), raw(*get, key, 20000, 0), raw(*get, key + 1, 1, 0), raw(*get, 0, 0, 0o600), raw(*attach, one, 4097, 0), raw(*attach, 1 << 30, 0, 0), raw(*detach, 4096)]
    same = raw(*get, key, 100, 0) == one
    at = raw(*attach, one, 0, 0)
    ctypes.memmove(at, b"from the parent", 15)

    def attached():
        about = ctypes.create_string_buffer(112)
        raw(*control, one, 2, about)
        return struct.unpack_from("<Q", about, 48)[0], struct.unpack_from("<Q", about, 88)[0], struct.unpack_from("<I", about, 20)[0]

    def child():
        had = ctypes.string_at(at, 15)
        again = raw(*attach, one, 0, 0)
        ctypes.memmove(again + 9000, b"from the child", 14)
        return had, attached(), raw(*detach, again), attached()

    told = apart(child)
    back = ctypes.string_at(at + 9000, 14)
    marked = raw(*control, one, 0, 0), attached(), raw(*get, key, 100, 0)
    return wrong, same, told, back, marked, raw(*detach, at), raw(*control, one, 2, ctypes.create_string_buffer(112))


@check
def a_file_mapped_twice():
    fd = os.open("f", os.O_RDWR | os.O_CREAT)
    os.ftruncate(fd, 70000)
    here = mmap.mmap(fd, 70000)
    here[:4] = b"here"

    def child():
        there = mmap.mmap(fd, 70000)
        had = there[:4]
        there[4:9] = b"there"
        there[69990:69995] = b"there"
        here[9:13] = b"here"
        os.write(1, b"")
        there.close()
        return had, here[:13]

    return apart(child), here[:13], here[69990:69995], pathlib.Path("f").read_bytes()[:13]


@check
def semaphores():
    get, operate, control, timed = (190, 64), (193, 65), (191, 66), (192, 220)
    ops = lambda *all: ctypes.create_string_buffer(b"".join(struct.pack("<Hhh", *x) for x in all), 6 * len(all))
    do = lambda *all: raw(*operate, one, ops(*all), len(all))
    value = lambda n: raw(*control, one, n, 12)
    one = raw(*get, 0, 3, 0o600)
    first = raw(*control, one, 1, 16, 2), value(1), do((1, -1, 0), (0, 5, 0)), value(0), value(1), raw(*control, one, 0, 11) == os.getpid()
    whole = do((0, 1, 0), (1, -9, 2048)), value(0)
    wrong = [do((3, 1, 0)), do((0, 32767, 0)), raw(*control, one, 0, 16, 40000), raw(*control, one, 7, 12), raw(*get, 0, 0, 0o600), raw(*operate, one, ops((0, 0, 0)), 0), raw(*operate, 1 << 30, ops((0, 1, 0)), 1)]
    late = slept(lambda: raw(*timed, one, ops((2, -1, 0)), 1, ctypes.create_string_buffer(struct.pack("<QQ", 0, 200000000))), 0.2)

    def waits():
        return do((2, -2, 0)), value(2)

    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.write(w, repr(waits()).encode())
        os._exit(0)
    while raw(*control, one, 2, 14) != 1:
        time.sleep(0.01)
    woken = do((2, 3, 0)), os.read(r, 99), os.waitpid(pid, 0)[1]
    undone = apart(lambda: (do((0, -4, 4096)), value(0))), value(0)
    pid = os.fork()
    if pid == 0:
        os.write(w, repr(do((2, -9, 0))).encode())
        os._exit(0)
    while raw(*control, one, 2, 14) != 1:
        time.sleep(0.01)
    removed = raw(*control, one, 0, 0), os.read(r, 99), os.waitpid(pid, 0)[1], raw(*control, one, 0, 12)
    return first, whole, wrong, late, woken, undone, removed


@check
def messages():
    get, send, receive, control = (186, 68), (189, 69), (188, 70), (187, 71)
    one = raw(*get, 0, 0o600)
    put = lambda kind, text, flags=2048: raw(*send, one, ctypes.create_string_buffer(struct.pack("<q", kind) + text), len(text), flags)

    def take(kind, size=100, flags=2048):
        into = ctypes.create_string_buffer(8 + size)
        n = raw(*receive, one, into, size, kind, flags)
        return n if isinstance(n, str) else (struct.unpack_from("<q", into)[0], into.raw[8:8 + n])

    sent = [put(3, b"three"), put(1, b"one"), put(2, b"two"), put(2, b"again"), put(5, b""), put(0, b"x"), put(1, bytes(8193))]
    taken = [take(2), take(-2), take(-2), take(3, flags=2048 + 8192), take(9), take(0, 2), take(0, 2, 2048 + 4096), take(0)]
    full = [put(1, bytes(8000)), put(1, bytes(8000)), put(1, bytes(8000)), put(1, bytes(384)), put(1, b"x")]
    for _ in range(3):
        take(0, flags=2048 + 4096)
    r, w = os.pipe()

    def wait():
        os.write(w, repr(take(7, flags=0)).encode())
        os._exit(0)

    pid = os.fork()
    if pid == 0:
        wait()
    time.sleep(0.1)
    woken = put(7, b"at last"), os.read(r, 99), os.waitpid(pid, 0)[1]
    pid = os.fork()
    if pid == 0:
        wait()
    time.sleep(0.1)
    return sent, taken, full, woken, raw(*control, one, 0, 0), os.read(r, 99), os.waitpid(pid, 0)[1], put(1, b"x")


@check
def named_queues():
    make, unlink, send, receive, tell, about = (180, 240), (181, 241), (182, 242), (183, 243), (184, 244), (185, 245)
    name = ctypes.create_string_buffer(b"nautra-%d" % os.getpid())
    size = ctypes.create_string_buffer(struct.pack("<8q", 0, 3, 16, 0, 0, 0, 0, 0))
    absent = raw(*make, name, os.O_RDWR, 0, 0)
    q = raw(*make, name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, size)
    put = lambda text, order, until=0: raw(*send, q, text, len(text), order, until)

    def take(until=0, room=16):
        into, order = ctypes.create_string_buffer(room), ctypes.create_string_buffer(4)
        n = raw(*receive, q, into, room, order, until)
        return n if isinstance(n, str) else (into.raw[:n], struct.unpack("<I", order)[0])

    def shown(new=0):
        now = ctypes.create_string_buffer(64)
        return raw(*about, q, new, now), struct.unpack_from("<4q", now)

    ready = lambda: select.select([q], [q], [], 0) and [len(x) for x in select.select([q], [q], [], 0)[:2]]
    wrong = [absent, raw(*make, name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, size), raw(*make, b"a/b", os.O_RDWR | os.O_CREAT, 0o600, 0), put(bytes(17), 0), take(room=15), put(b"x", 32768)]
    order = [ready(), put(b"low", 1), put(b"high", 9), put(b"low too", 1), ready(), shown(), take(), take(), take(), ready()]
    soon = lambda: ctypes.create_string_buffer(struct.pack("<QQ", int(time.time()), 0))
    late = take(soon())
    quiet = shown(ctypes.create_string_buffer(struct.pack("<8q", 2048, *[0] * 7))), take()
    told = []
    signal.signal(signal.SIGUSR1, lambda *_: told.append("told"))
    asks = ctypes.create_string_buffer(struct.pack("<qii", 5, signal.SIGUSR1, 0), 64)
    notes = raw(*tell, q, asks), raw(*tell, q, asks), put(b"x", 0), put(b"y", 0), told, raw(*tell, q, asks), raw(*tell, q, 0)
    return wrong, order, late, quiet, notes, raw(*unlink, name), raw(*unlink, name), take()


@check
def processes_as_descriptors():
    wrong = [raw(434, 434, 0, 0), raw(434, 434, 4000000, 0), raw(434, 434, os.getpid(), 1), raw(424, 424, 0, 0, 0, 0)]
    child = os.fork()
    if child == 0:
        time.sleep(60)
        os._exit(1)
    fd = os.pidfd_open(child)
    waits = select.poll()
    waits.register(fd, select.POLLIN)
    many = select.epoll()
    many.register(fd, select.EPOLLIN)
    before = waits.poll(0), many.poll(0), os.waitid(os.P_PIDFD, fd, os.WEXITED | os.WNOHANG), fcntl.fcntl(fd, fcntl.F_GETFD)
    signal.pidfd_send_signal(fd, 0)
    signal.pidfd_send_signal(fd, signal.SIGTERM)
    after = [e for _, e in waits.poll(5000)], [e for _, e in many.poll(5)]
    ended = os.waitid(os.P_PIDFD, fd, os.WEXITED)
    gone = named(lambda: signal.pidfd_send_signal(fd, 0)), named(lambda: os.waitid(os.P_PIDFD, fd, os.WEXITED))
    return wrong, before, after, (ended.si_pid == child, ended.si_status, ended.si_code), gone, len(waits.poll(0))


@check
def names_beside_a_file():
    pathlib.Path("f").write_bytes(b"x")
    os.mkdir("d")
    os.symlink("f", "l")
    os.setxattr("f", "user.one", b"1")
    os.setxattr("l", "user.two", b"second")
    fd = os.open("f", os.O_RDWR)
    os.setxattr(fd, "user.one", b"first", os.XATTR_REPLACE)
    os.setxattr("d", "user.d", b"")
    had = sorted(os.listxattr("f")), os.getxattr(fd, "user.one"), os.getxattr("f", "user.two"), os.listxattr("d"), os.getxattr("d", "user.d"), os.listxattr("l", follow_symlinks=False)
    wrong = [named(w) for w in (
        lambda: os.setxattr("f", "user.one", b"", os.XATTR_CREATE), lambda: os.setxattr("f", "user.new", b"", os.XATTR_REPLACE), lambda: os.getxattr("f", "user.none"),
        lambda: os.setxattr("f", "strange", b""), lambda: os.setxattr("l", "user.l", b"", follow_symlinks=False), lambda: os.getxattr("none", "user.a"), lambda: os.setxattr("f", "trusted.a", b""),
        lambda: os.getxattr("f", "trusted.a"), lambda: os.setxattr("f", "user.", b""), lambda: os.removexattr("f", "user.none"))]
    os.removexattr("f", "user.one")
    small = raw(8, 191, b"f", b"user.two", ctypes.create_string_buffer(3), 3), raw(8, 191, b"f", b"user.two", 0, 0)
    os.rename("f", "g")
    return had, wrong, small, os.listxattr("g")


@check
def asking_to_be_scheduled():
    choose, chosen, ask, asked, top = (119, 144), (120, 145), (274, 314), (275, 315), (125, 146)
    param = lambda n: ctypes.create_string_buffer(struct.pack("<i", n))

    def about(who=0):
        got = ctypes.create_string_buffer(56)
        return raw(*asked, who, got, 56, 0), struct.unpack_from("<IIQiI", got)[1:]

    def work():
        before = os.getpriority(os.PRIO_PROCESS, 0), raw(*chosen, 0), about(), raw(31, 252, 1, 0)
        os.nice(5)
        after = raw(*choose, 0, 3, param(0)), raw(*chosen, 0), about(), raw(30, 251, 1, 0, (2 << 13) + 6), raw(31, 252, 1, 0), raw(30, 251, 1, 0, 1 << 13)
        nicer = ctypes.create_string_buffer(struct.pack("<IIQiIQQQ", 48, 0, 0, 9, 0, 0, 0, 0))
        wrong = [named(lambda: os.setpriority(os.PRIO_PROCESS, 0, 1)), raw(*choose, 0, 1, param(5)), raw(*choose, 0, 1, param(0)), raw(*choose, 0, 0, param(3)), named(lambda: os.getpriority(9, 0)), raw(*chosen, 4000000), raw(*top, 77), raw(*top, 1)]
        return before, after, wrong, raw(*ask, 0, nicer, 0), apart(about)

    return apart(work)


@check
def limits_are_kept():
    def attempt(work):
        try:
            return work()
        except (OSError, ValueError) as error:
            return type(error).__name__

    def work():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 4096))
        resource.setrlimit(resource.RLIMIT_CPU, (100, 200))
        child = apart(lambda: (resource.getrlimit(resource.RLIMIT_CORE), resource.getrlimit(resource.RLIMIT_CPU)))
        return child, attempt(lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 8192))), attempt(lambda: resource.setrlimit(resource.RLIMIT_CPU, (300, 200))), resource.getrlimit(resource.RLIMIT_CPU), sh("ulimit -H -c")[1]

    return apart(work)


@check
def filters_on_its_own_calls():
    import platform
    uid = 174 if platform.machine() == "aarch64" else 102
    prctl = ctypes.CDLL(None, use_errno=True).prctl

    def filtered(answer, number=uid, bare=False):
        steps = [(0x20, 0, 0, 0), (0x15, 0, 1, number), (6, 0, 0, answer), (6, 0, 0, 0x7FFF0000)]
        code = ctypes.create_string_buffer(b"".join(struct.pack("<HBBI", *s) for s in steps))
        if not bare:
            prctl(38, 1, 0, 0, 0)
        return raw(277, 317, 1, 0, ctypes.create_string_buffer(struct.pack("<HxxxxxxQ", len(steps), ctypes.addressof(code))))

    def refusing():
        said = filtered(0x50000 + errno.ENOTTY), raw(uid, uid), raw(173, 110) > 0, prctl(39, 0, 0, 0, 0)
        return said, apart(lambda: raw(uid, uid)), filtered(0x50000 + errno.EXDEV), raw(uid, uid), sh("id -u >/dev/null && echo passed")[0] != 99

    def trapped():
        came = []
        signal.signal(signal.SIGSYS, lambda n, _: came.append(n))
        filtered(0x30000)
        raw(uid, uid)
        return came

    unsound = ctypes.create_string_buffer(struct.pack("<HBBI", 0x20, 0, 0, 0))
    known = [raw(277, 317, 2, 0, ctypes.create_string_buffer(struct.pack("<I", v))) for v in (0x50000, 0x80000000, 5)]
    return apart(refusing), apart(trapped), apart(lambda: (filtered(0x80000000), raw(uid, uid))), known, raw(277, 317, 9, 0, 0), raw(277, 317, 1, 0, ctypes.create_string_buffer(struct.pack("<HxxxxxxQ", 0, ctypes.addressof(unsound))))


@check
def reads_and_writes_submitted():
    setup, destroy, submit, events, cancel = (0, 206), (1, 207), (2, 209), (4, 208), (3, 210)
    held = ctypes.create_string_buffer(8)
    made = raw(*setup, 8, held)
    ctx = struct.unpack("<Q", held)[0]
    fd = os.open("f", os.O_RDWR | os.O_CREAT)
    told = os.eventfd(0, os.EFD_NONBLOCK)
    text, into = ctypes.create_string_buffer(b"written this way"), ctypes.create_string_buffer(16)
    r, w = os.pipe()

    def block(data, op, on, buf, n, off, tell=None):
        return ctypes.create_string_buffer(struct.pack("<QIIHhIQQqQII", data, 0, 0, op, 0, on, buf, n, off, 0, 0 if tell is None else 1, tell or 0))

    all = [block(7, 1, fd, ctypes.addressof(text), 16, 4, told), block(8, 0, fd, ctypes.addressof(into), 16, 4, told), block(9, 5, r, 1, 0, 0), block(1, 77, fd, 0, 0, 0)]
    wants = ctypes.create_string_buffer(b"".join(struct.pack("<Q", ctypes.addressof(b)) for b in all))
    sent = raw(*submit, ctx, 4, wants)
    out = ctypes.create_string_buffer(32 * 8)
    got = raw(*events, ctx, 2, 8, out, 0)
    first = [(struct.unpack_from("<Q", out, 32 * k)[0], struct.unpack_from("<q", out, 32 * k + 16)[0]) for k in range(got)]
    late = slept(lambda: raw(*events, ctx, 1, 8, out, ctypes.create_string_buffer(struct.pack("<QQ", 0, 100000000))), 0.1)
    os.write(w, b"x")
    then = raw(*events, ctx, 1, 8, out, 0), out.raw[0], out.raw[16] & 1
    return made, sent, sorted(first), into.raw, os.eventfd_read(told), late, then, pathlib.Path("f").stat().st_size, raw(*submit, ctx, 1, ctypes.create_string_buffer(struct.pack("<Q", ctypes.addressof(all[3])))), raw(*destroy, ctx), raw(*destroy, ctx), raw(*setup, 0, ctypes.create_string_buffer(8))


@check
def opened_no_further_than_asked():
    os.makedirs("top/in")
    pathlib.Path("top/in/f").write_text("inside")
    pathlib.Path("out").write_text("outside")
    for link, to in (("in/up", "../../out"), ("in/near", "f"), ("root", "/in/f"), ("self", "self")):
        os.symlink(to, f"top/{link}")
    top = os.open("top", os.O_PATH)

    def tried(path, resolve, flags=os.O_RDONLY, mode=0, on=top):
        fd = raw(437, 437, on, path.encode(), ctypes.create_string_buffer(struct.pack("<QQQ", flags, mode, resolve)), 24)
        if isinstance(fd, str):
            return fd
        said = os.read(fd, 20) if flags == os.O_RDONLY else "open"
        os.close(fd)
        return said

    walks = [(path, [tried(path, how) for how in (0, 4, 8, 16)]) for path in ("in/f", "in/near", "in/up", "../out", "in/../in/f", "root", "self", "none")]
    made = tried("in/new", 8, os.O_CREAT | os.O_WRONLY, 0o640), oct(os.stat("top/in/new").st_mode)
    wrong = [tried("in/f", 64), tried("in/f", 24), tried("in/f", 0, os.O_RDONLY, 0o600), tried("in/f", 0, 1 << 40), raw(437, 437, top, b"in/f", ctypes.create_string_buffer(struct.pack("<QQ", 0, 0)), 16), raw(437, 437, top, b"in/f", ctypes.create_string_buffer(struct.pack("<QQQQ", 0, 0, 0, 1)), 32), raw(437, 437, top, b"in/f", ctypes.create_string_buffer(struct.pack("<QQQQ", 0, 0, 0, 0)), 32) > 2, tried("/proc/self/exe", 2, on=-100), tried("/proc/version", 1, on=-100)]
    return walks, made, wrong


@check
def another_root():
    raw(172, 39)
    os.makedirs("new/in")
    pathlib.Path("new/in/f").write_text("in the new root")
    os.symlink("/in/f", "new/link")

    def work():
        os.chroot("new")
        outside = ctypes.create_string_buffer(4096)
        raw(17, 79, outside, 4096)
        os.chdir("/in")
        return outside.value[:13], os.getcwd(), pathlib.Path("/link").read_text(), sorted(os.listdir("/../..")), os.path.exists("/usr"), named(lambda: os.chroot("/in/f")), apart(lambda: sorted(os.listdir("/")))

    def another():
        os.setuid(1000)
        return named(lambda: os.chroot("/"))

    return apart(work), apart(another), os.path.exists("/usr")


@check
def locks_of_the_dead_and_locks_with_owners():
    futex = 98, 202
    room = mmap.mmap(-1, 65536)
    at = ctypes.addressof(ctypes.c_char.from_buffer(room))
    word = lambda k: struct.unpack_from("<I", room, k)[0]

    def dies():
        struct.pack_into("<QqQ", room, 0, at + 64, 16, 0)
        struct.pack_into("<Q", room, 64, at + 128)
        struct.pack_into("<Q", room, 128, at)
        struct.pack_into("<I", room, 80, os.getpid() | 1 << 31)
        struct.pack_into("<I", room, 144, 12345)
        return raw(99, 273, at, 24), raw(99, 273, at, 25)

    ready, tell = os.pipe()
    waiter = os.fork()
    if waiter == 0:
        os.read(ready, 1)
        said = raw(*futex, at + 80, 0, word(80), 0, 0, 0) if word(80) >> 31 and not word(80) >> 30 & 1 else 0
        os._exit(7 if said in (0, "EAGAIN") else 8)
    dead = apart(dies)
    os.write(tell, b"x")
    robust = dead, hex(word(80)), word(144), os.waitpid(waiter, 0)[1]
    lock, unlock, tries = 6, 7, 8
    mine = raw(*futex, at + 200, lock, 0, 0), word(200) == threading.get_native_id(), raw(*futex, at + 200, lock, 0, 0), apart(lambda: raw(*futex, at + 200, tries, 0, 0)), apart(lambda: raw(*futex, at + 200, unlock, 0, 0))
    child = os.fork()
    if child == 0:
        got = raw(*futex, at + 200, lock, 0, 0)
        os._exit(20 + (got == 0 and word(200) & 0x3FFFFFFF == os.getpid()) + 2 * (raw(*futex, at + 200, unlock, 0, 0) == 0))
    while not word(200) >> 31:
        time.sleep(0.01)
    return robust, mine, raw(*futex, at + 200, unlock, 0, 0), os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), word(200)


@check
def waits_at_several_words():
    words = (ctypes.c_uint32 * 4)(5, 6, 7, 8)
    at = ctypes.addressof(words)
    row = lambda *all: ctypes.create_string_buffer(b"".join(struct.pack("<QQII", v, at + 4 * k, 2 | 128, 0) for k, v in all))
    soon = ctypes.create_string_buffer(struct.pack("<QQ", int(time.monotonic()), 0))
    wrong = [raw(449, 449, row((0, 5), (1, 0)), 2, 0, 0, 0), raw(449, 449, row((0, 5)), 0, 0, 0, 0), raw(449, 449, row((0, 5)), 1, 1, 0, 0), raw(449, 449, row((0, 5)), 1, 0, soon, 1)]
    said = []
    waits = threading.Thread(target=lambda: said.append(raw(449, 449, row((0, 5), (1, 6), (2, 7)), 3, 0, 0, 0)))
    waits.start()
    time.sleep(0.1)
    woke = [raw(98, 202, at + 12, 1 | 128, 9, 0, 0, 0), raw(98, 202, at + 8, 1 | 128, 9, 0, 0, 0)]
    waits.join(10)
    return wrong, woke, said


@check
def the_newer_of_the_old():
    pathlib.Path("f").write_bytes(b"x" * 9000)
    os.symlink("f", "l")
    fd = os.open("f", os.O_RDWR)
    modes = raw(452, 452, -100, b"f", 0o640, 0), oct(os.stat("f").st_mode), raw(452, 452, -100, b"l", 0o600, 256), raw(452, 452, fd, b"", 0o600, 4096), oct(os.stat("f").st_mode), raw(452, 452, -100, b"f", 0, 1)
    pages = ctypes.create_string_buffer(40)
    held = raw(451, 451, fd, ctypes.create_string_buffer(struct.pack("<QQ", 0, 0)), pages, 0), raw(451, 451, fd, ctypes.create_string_buffer(16), pages, 1), raw(451, 451, 999, 0, 0, 0)
    barrier = raw(283, 324, 0, 0, 0) > 0, raw(283, 324, 8, 0, 0), raw(283, 324, 16, 0, 0), raw(283, 324, 8, 0, 0), raw(283, 324, 1 << 20, 0, 0)
    clock = ctypes.create_string_buffer(208)
    asks = isinstance(raw(171, 159, clock), int), raw(171, 159, ctypes.create_string_buffer(struct.pack("<I", 1), 208))
    room = mmap.mmap(fd, 8192)
    at = ctypes.addressof(ctypes.c_char.from_buffer(room))
    locks = raw(284, 325, at, 4096, 1), raw(284, 325, at, 4096, 2), raw(228, 149, 1 << 40, 4096), raw(227, 26, at, 4096, 5), raw(233, 28, at, 4096, 77)
    keys = raw(288, 329, at, 4096, 3, -1), raw(290, 331, 9)
    return modes, held, barrier, asks, locks, keys


def ptrace(op, pid, at=0, data=0):
    return raw(117, 101, op, pid, at, data)


def standing(pid):
    """What a watched process stands at: before a call, after one, or neither."""
    into = ctypes.create_string_buffer(88)
    ptrace(0x420E, pid, 88, into)
    op, args = into.raw[0], struct.unpack_from("<q6Q", into, 24)
    return ("enters", args) if op == 1 else ("leaves", args[0], into.raw[32]) if op == 2 else ("stands",)


def said_of(pid, flags=0x40000000):
    _, word = os.waitpid(pid, flags)
    return hex(word)


@check
def one_process_watches_another():
    CONT, STEP, SYSCALL, OPTIONS, MESSAGE, SIGINFO, PEEK, POKE = 7, 9, 24, 0x4200, 0x4201, 0x4202, 2, 5
    word = ctypes.c_long(1234)
    at = ctypes.addressof(word)
    kills = 129 if os.uname().machine == "aarch64" else 62
    child = os.fork()
    if child == 0:
        first = ptrace(0, 0)
        os.kill(os.getpid(), signal.SIGSTOP)
        raw(129, 62, os.getpid(), 77)
        raw(129, 62, os.getpid(), 0)
        os.kill(os.getpid(), signal.SIGUSR1)
        os._exit(word.value % 200 + (first != 0))
    began = said_of(child), ptrace(OPTIONS, child, 0, 1), ptrace(OPTIONS, child, 0, 1 << 30)
    seen = ctypes.c_long()
    memory = ptrace(PEEK, child, at, ctypes.byref(seen)), seen.value, ptrace(POKE, child, at, 1307), ptrace(PEEK, child, 8, ctypes.byref(seen)), ptrace(PEEK, child, at, ctypes.byref(seen)), seen.value, word.value
    calls = []
    while len(calls) < 4:
        ptrace(SYSCALL, child)
        stop = said_of(child)
        now = standing(child)
        if now[0] == "enters" and now[1][0] == kills:
            calls.append((stop, now[1][1] == child, now[1][2]))
            ptrace(SYSCALL, child)
            calls.append((said_of(child), standing(child)))
    ptrace(CONT, child)
    info = ctypes.create_string_buffer(128)
    told = said_of(child), ptrace(SIGINFO, child, 0, info), struct.unpack_from("<iii", info), standing(child)
    steps = [(ptrace(STEP, child), said_of(child)) for _ in range(3)]
    return began, memory, calls, told, steps, ptrace(CONT, child), said_of(child), ptrace(CONT, child), ptrace(CONT, os.getpid())


@check
def what_a_watched_process_starts():
    child = os.fork()
    if child == 0:
        os.kill(os.getpid(), signal.SIGSTOP)
        grandchild = os.fork()
        if grandchild == 0:
            os._exit(4)
        os.waitpid(grandchild, 0)
        os.execv("/bin/sh", ["sh", "-c", "exit 9"])
    os.waitpid(child, os.WUNTRACED)
    # Told of a fork, of another program and of an end, and watching children too.
    seized = ptrace(0x4206, child, 0, 1 | 1 << 1 | 1 << 4 | 1 << 6), ptrace(0x4206, child, 0, 0), ptrace(0x4207, child)
    stops, message = [], ctypes.c_ulong()
    stops.append(said_of(child))
    os.kill(child, signal.SIGCONT)
    ptrace(7, child)
    left, other = {child}, None
    while left:
        pid, status = os.waitpid(-1, 0x40000000)
        if pid not in left:
            left.add(pid)
        who = "child" if pid == child else "grandchild"
        if os.WIFEXITED(status):
            left.discard(pid)
            stops.append((who, "ended", os.WEXITSTATUS(status)))
            continue
        event, sig = status >> 16, os.WSTOPSIG(status)
        if event in (1, 6):
            ptrace(0x4201, pid, 0, ctypes.byref(message))
        stops.append((who, event, sig, message.value if event == 6 else None))
        ptrace(7, pid, 0, sig if event == 0 else 0)
    alone = [s for s in stops if s[0] == "child"], [s for s in stops if s[0] == "grandchild"]
    return seized, stops[0], alone


@check
def watched_while_it_runs():
    child = os.fork()
    if child == 0:
        while True:
            time.sleep(0.01)
    time.sleep(0.05)
    got = ptrace(16, child), said_of(child), ptrace(16, child), ptrace(17, child)
    time.sleep(0.05)
    free = ptrace(7, child), os.waitpid(child, os.WNOHANG)
    again = ptrace(16, child), said_of(child), ptrace(8, child), said_of(child)
    return got, free, again, ptrace(16, os.getpid()), ptrace(16, 4000000)


@check
def a_slash_at_the_end():
    os.mkdir("d")
    pathlib.Path("f").write_text("x")
    os.symlink("d", "to_d")
    os.symlink("f", "to_f")
    os.symlink("f/", "to_f_slash")
    os.symlink("new/", "to_new_slash")
    make = os.O_CREAT | os.O_WRONLY
    return [
        named(lambda: os.link("f", "g/")),
        named(lambda: os.link("f", "d/")),
        named(lambda: os.link("f/", "h")),
        named(lambda: os.stat("f/") and None),
        named(lambda: os.stat("f/.") and None),
        named(lambda: os.stat("to_f/") and None),
        named(lambda: stat.S_ISDIR(os.lstat("to_d/").st_mode)),
        named(lambda: os.stat("to_f_slash") and None),
        named(lambda: os.close(os.open("to_new_slash", make))),
        named(lambda: os.close(os.open("n/", make))),
        sorted(os.listdir()),
    ]


@check
def children_that_end_without_a_signal():
    libc = ctypes.CDLL(None, use_errno=True)

    def cloned(sig):
        pid = libc.syscall(220, sig, 0, 0, 0, 0)
        if pid == 0:
            os._exit(3)
        return pid

    said = []
    for sig in (0, signal.SIGCHLD):
        for flags in (0, 0x80000000, 0x40000000):
            pid = cloned(sig)
            status = ctypes.c_int(0)
            got = libc.wait4(pid, ctypes.byref(status), ctypes.c_int(flags - (1 << 32) if flags >= 1 << 31 else flags), None)
            said.append((int(sig), hex(flags), got == pid, status.value, 0 if got > 0 else errno.errorcode.get(ctypes.get_errno())))
            if got != pid:
                os.waitpid(pid, 0x40000000)
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    # Only a child that ends with SIGCHLD is let go unseen.
    for sig in (0, signal.SIGCHLD):
        said.append(named(lambda: os.waitpid(cloned(sig), 0x40000000)[1]))
    heard = []
    signal.signal(signal.SIGUSR1, lambda number, _: heard.append(number))
    os.waitpid(cloned(signal.SIGUSR1), 0x40000000)
    return said + heard


@check
def a_woken_thread_runs_before_it_is_stopped_again():
    libc = ctypes.CDLL(None)
    page = mmap.mmap(-1, 4096)
    word = ctypes.c_int.from_buffer(page)
    # Lets the other go and stops it again at once, over and over: it has to see
    # the word let go some time, as it does where the woken one is run first.
    # Both are on one processor, as in nautra: with several, Linux wakes the other
    # on one that slept, and by then the word is taken back.
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    pid = os.fork()
    if pid == 0:
        seen = 0
        while seen < 20:
            if word.value == 1:
                seen += 1
            libc.syscall(98, ctypes.byref(word), 0, word.value if word.value != 1 else 2, None)
        os._exit(7)
    until = time.monotonic() + 20
    ended = 0
    while not ended and time.monotonic() < until:
        word.value = 1
        libc.syscall(98, ctypes.byref(word), 1, 1)
        word.value = 0
        time.sleep(0.0001)
        ended, status = os.waitpid(pid, os.WNOHANG)
    if not ended:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        return "never ran while it was let go"
    return os.waitstatus_to_exitcode(status)


@check
def threads_that_ask_for_a_lock_back_at_once():
    # Each that has the interpreter's lock is asked for it a microsecond later, and
    # wakes another both when it gives it and when it gets it; the calls take a
    # second lock, which one may have to give the first up with.
    from unittest import mock

    counted = mock.ThreadingMock()
    until = time.monotonic() + 20
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)

    def calls():
        for _ in range(50):
            if time.monotonic() < until:
                counted()

    try:
        threads = [threading.Thread(target=calls) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(before)
    return counted.call_count


@check
def times_far_from_now():
    open("f", "w").close()
    seen = []
    for t in [-355000000, -40691000000, -1000000000, 1, 2**31 * 10**9, 2**33 * 10**9 + 5]:
        os.utime("f", ns=(t, -t))
        seen.append((os.stat("f").st_atime_ns, os.stat("f").st_mtime_ns))
    libc = ctypes.CDLL(None, use_errno=True)
    for t in [-(2**40), -(2**31), 9223372035]:
        libc.utimensat(-100, b"f", (ctypes.c_long * 4)(t, 7, t, 7), 0)
        seen.append(os.stat("f").st_mtime_ns)
    return seen


@check
def renames_to_another_mount():
    # /c is where these checks are, and can only be read.
    os.mkdir("d")
    said = []
    for a, b in [("d", "/c"), ("d", "/c/new"), ("/c/none", "x"), ("/c/posix.py", "x"), ("/c/none", "/c/new"), ("d", "/proc/x"), ("none", "x"), ("d", "."), ("d/.", "e")]:
        try:
            os.rename(a, b)
            said.append(0)
        except OSError as e:
            said.append(errno.errorcode[e.errno])
    return said


@check
def where_a_connection_comes_from():
    said = []
    for bound, to in [(None, "127.0.0.1"), (None, "127.0.0.2"), ("127.0.0.2", "127.0.0.1"), ("127.0.0.3", "127.0.0.2"), ("0.0.0.0", "127.0.0.2")]:
        server = socket.create_server((to, 0))
        client = socket.socket()
        if bound:
            client.bind((bound, 0))
        client.connect(server.getsockname())
        there, who = server.accept()
        said.append((client.getsockname()[0], who[0], there.getsockname()[0], who == client.getsockname()))
        d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if bound:
            d.bind((bound, 0))
        d.connect((to, 9))
        said.append(d.getsockname()[0])
    # One socket taken from address to address, as getaddrinfo does to sort them.
    libc = ctypes.CDLL(None)
    for bound in [None, "::1", "::ffff:127.0.0.2"]:
        d = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        if bound:
            d.bind((bound, 0))
        for to in ["::1", "::ffff:127.0.0.1", "::1"]:
            try:
                d.connect((to, 9))
                said.append(d.getsockname()[0])
            except OSError as e:
                said.append(errno.errorcode[e.errno])
            libc.connect(d.fileno(), bytes(16), 16)
            said.append((d.getsockname()[0], d.getsockname()[1] != 0))
    return said


@check
def sizes_of_socket_buffers():
    said = []
    for s in [socket.socket(), socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_UNIX)]:
        for name in [socket.SO_RCVBUF, socket.SO_SNDBUF]:
            for n in [0, 1, 4096, 10000]:
                s.setsockopt(socket.SOL_SOCKET, name, n)
                said.append(s.getsockopt(socket.SOL_SOCKET, name))
    return said


@check
def the_interface_groups_are_reached_by():
    said = []
    d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for a in ["0.0.0.0", "127.0.0.1", "224.0.0.2", "8.8.8.8", "255.255.255.255"]:
        for tail in [b"", bytes(4), struct.pack("i", 1), struct.pack("i", 99)]:
            try:
                d.setsockopt(0, 32, (bytes(4) if tail else b"") + socket.inet_aton(a) + (tail if tail != bytes(4) else b""))
                said.append(0)
            except OSError as e:
                said.append(errno.errorcode[e.errno])
    six = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    for n in [0, 1, 99, -1]:
        try:
            six.setsockopt(41, 17, n)
            said.append(0)
        except OSError as e:
            said.append(errno.errorcode[e.errno])
    return said


@check
def memory_mapped_and_not_touched():
    held = [mmap.mmap(-1, 200 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS) for _ in range(40)]
    held[-1][5] = 7
    return len(held), held[-1][5], held[0][9]


@check
def waking_more_or_fewer_than_wait():
    libc = ctypes.CDLL(None, use_errno=True)
    a, b = ctypes.c_uint(0), ctypes.c_uint(0)
    ended = []

    def call(at, op, *rest):
        r = libc.syscall(98, at if at is None else ctypes.byref(at), op, *rest)
        return r if r >= 0 else errno.errorcode[ctypes.get_errno()]

    def waits():
        ended.append(call(a, 128, 0, None))

    said = []
    for op in [129, 1]:
        t = threading.Thread(target=waits)
        t.start()
        time.sleep(0.1)
        said += [call(a, op, 0), call(a, op, 5)] if op == 129 else [call(a, 1, 1), call(a, 129, 1)]
        t.join()
    two = [threading.Thread(target=waits) for _ in range(2)]
    for t in two:
        t.start()
    time.sleep(0.1)
    said += [call(a, 131, 0, 7, ctypes.byref(a)), call(a, 131, 1, 7, ctypes.byref(b)), call(a, 129, 9), call(b, 129, 9)]
    for t in two:
        t.join()
    # Nothing is read where it is only woken, if it is the process's own.
    said += [call(None, 129, 1), call(None, 1, 1), call(None, 133, 0, 0, ctypes.byref(b), 1 << 28 | 3 << 12), b.value]
    said += [call(a, 133, 0, 0, ctypes.byref(b), 5 << 28), call(a, 133, 0, 0, ctypes.byref(b), 6 << 24)]
    return said, ended


@check
def a_pipe_whose_reader_goes_in_the_middle():
    r, w = os.pipe()
    seen = []
    signal.signal(signal.SIGPIPE, lambda *_: seen.append(1))
    threading.Timer(0.2, lambda: os.close(r)).start()
    first = os.write(w, bytes(200000))
    try:
        os.write(w, b"x")
    except BrokenPipeError:
        return first, len(seen)


@check
def what_descriptors_say_they_are():
    os.mkfifo("p")
    opened = [os.open("p", os.O_RDWR), os.open("/dev/null", os.O_WRONLY), os.open("/dev/zero", os.O_RDONLY), os.pipe()[0], os.pipe()[1], os.eventfd(0), socket.socket().detach(), os.epoll_create() if hasattr(os, "epoll_create") else select.epoll().fileno()]
    room = (ctypes.c_long * 15)()
    kinds = []
    for fd in opened[3:7]:
        ctypes.CDLL(None).fstatfs(fd, room)
        kinds.append((hex(room[0]), room[1], room[2], room[8], room[9]))
    return [fcntl.fcntl(fd, fcntl.F_GETFL) for fd in opened[:7]], kinds


@check
def names_of_unix_sockets():
    a, b = socket.socketpair()
    server = socket.socket(socket.AF_UNIX)
    server.bind("s")
    server.listen()
    client = socket.socket(socket.AF_UNIX)
    client.connect("s")
    there, who = server.accept()
    return [a.getsockname(), a.getpeername(), who, client.getsockname(), client.getpeername(), there.getsockname()]


@check
def where_nothing_is():
    """What the calls on memory say of the lowest pages, of a hole, and of a
    range set aside with no rights."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    place = lambda at, size, flags: libc.mmap(ctypes.c_void_p(at), ctypes.c_size_t(size), 0, flags, -1, ctypes.c_long(0))
    whole = place(5 << 32, 1 << 20, 0x100022)
    libc.munmap(ctypes.c_void_p(whole + (1 << 19)), ctypes.c_size_t(1 << 18))
    into = ctypes.create_string_buffer(256)
    asks = lambda at, size: [raw(233, 28, at, size, 0), raw(233, 28, at, size, 4), raw(227, 26, at, size, 1), raw(232, 27, at, size, into)]
    low = [asks(at, 4096) for at in (0, 4096, 32768, 65536)]
    lowest = [errno.errorcode[ctypes.get_errno()] if place(at, 4096, 0x32) == ctypes.c_void_p(-1).value else "placed" for at in (0, 4096)]
    return low, lowest, asks(whole, 1 << 19), asks(whole + (1 << 19), 4096), asks(whole, 1 << 20)


@check
def connections_refused_and_cut_off():
    """A socket that does not wait is told that nobody listened, then that its
    attempt was given up; one nobody accepted finds its connection reset."""
    free = socket.create_server(("127.0.0.1", 0))
    where = free.getsockname()
    free.close()
    one = socket.socket()
    one.setblocking(False)
    said = [failure(one.connect, where)]
    ready = select.poll()
    ready.register(one, 0)
    said.append(ready.poll(2000)[0][1])
    said += [errno.errorcode[one.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)], one.recv(1)]
    one.setblocking(True)
    said.append(failure(one.connect, where))
    listener = socket.create_server(("127.0.0.1", 0), backlog=0)
    waiting = socket.create_connection(listener.getsockname())
    listener.close()
    said.append(failure(waiting.recv, 1))
    return said


@check
def held_back_and_looked_at():
    """TCP_CORK keeps what fills no segment; SO_PEEK_OFF looks on from where it
    looked last, and goes back by what is taken."""
    listener = socket.create_server(("127.0.0.1", 0))
    one = socket.create_connection(listener.getsockname())
    other = listener.accept()[0]
    one.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 1)
    one.send(b"held")
    said = [failure(other.recv, 9, socket.MSG_DONTWAIT)]
    one.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 0)
    said.append(other.recv(9))
    one, other = socket.socketpair()
    one.send(b"0123456789")
    other.setsockopt(socket.SOL_SOCKET, 42, 0)
    said += [other.recv(4, socket.MSG_PEEK), other.recv(4, socket.MSG_PEEK), other.getsockopt(socket.SOL_SOCKET, 42)]
    return said + [other.recv(3), other.getsockopt(socket.SOL_SOCKET, 42), other.recv(2, socket.MSG_PEEK)]


def until_it_waits(thread):
    """Until a thread has slept for a while, so that it is in the call it was made for."""
    slept = 0
    while slept < 5:
        with open(f"/proc/self/task/{thread.native_id}/stat") as f:
            slept = slept + 1 if f.read().rsplit(")", 1)[1].split()[0] == "S" else 0
        time.sleep(0.05)


@check
def closed_while_it_is_waited_on():
    """A thread that waits on a file goes on waiting though another closes it."""
    r, w = os.pipe()
    got = []
    reader = threading.Thread(target=lambda: got.append(os.read(r, 9)))
    reader.start()
    until_it_waits(reader)
    os.close(r)
    said = [failure(os.fstat, r), os.write(w, b"late")]
    reader.join(5)
    return said + got + [failure(os.write, w, b"x")]


def terminal(changes=None):
    """A new terminal: its master, its slave, both never waited for."""
    import pty, termios, tty
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    os.set_blocking(slave, False)
    if changes:
        modes = termios.tcgetattr(slave)
        changes(modes)
        termios.tcsetattr(slave, termios.TCSANOW, modes)
    return master, slave


def all_there_is(fd):
    out = b""
    for _ in range(20):
        time.sleep(0.02)
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            continue
        out += data
    return out


@check
def a_terminal_edits_a_line():
    """What is typed is edited, echoed and read as Linux's line discipline has it."""
    import termios
    said = []
    for typed, bits in (
        (b"one two\x17six\n", 0), (b"abc\x7f\x7fd\n", 0), (b"a\tb\t\x7f\x7fc\n", 0), (b"\x01\x02\x7fz\n", 0),
        (b"gone\x15kept\n", 0), (b"a\x16\x03b\n", 0), (b"abc\x12d\n", 0), (b"end\x04", 0), (b"x\x04\x04", 0),
        (b"abc\x7f\x7f\n", termios.ECHOPRT), (b"\xe3\x81\x82\x7fb\n", 0), (b"stop\x13go\x11on\n", 0),
    ):
        def changes(modes):
            modes[3] |= bits
        master, slave = terminal(changes)
        os.write(master, typed)
        time.sleep(0.05)
        lines = []
        for _ in range(3):
            try:
                lines.append(os.read(slave, 100))
            except BlockingIOError:
                break
        said.append((typed, lines, all_there_is(master)))
        os.close(slave)
        os.close(master)
    return said


@check
def what_a_terminal_shows():
    """What is written is shown as the output modes have it, and what a flush or an interrupt drops."""
    import fcntl, struct, termios
    said = []
    for bits, off in ((0, 0), (termios.OCRNL, 0), (termios.ONOCR, 0), (termios.ONLRET, 0), (termios.OLCUC, 0), (termios.TAB3, 0), (0, termios.OPOST)):
        def changes(modes):
            modes[1] = (modes[1] | bits) & ~off
        master, slave = terminal(changes)
        os.write(slave, b"\ra\tb\nc\r\n\bd\te")
        said.append(all_there_is(master))
        os.close(slave)
        os.close(master)
    for how in ("in at the slave", "out at the slave", "in at the master", "out at the master", "interrupt"):
        master, slave = terminal()
        os.write(master, b"typed\n")
        time.sleep(0.1)
        os.write(slave, b"shown")
        time.sleep(0.1)
        if how == "interrupt":
            os.write(master, b"\x03")
        else:
            termios.tcflush(slave if "slave" in how else master, termios.TCIFLUSH if how.startswith("in") else termios.TCOFLUSH)
        time.sleep(0.1)
        said.append((how, failure(os.read, slave, 99), all_there_is(master)))
        os.close(slave)
        os.close(master)
    return said


@check
def how_a_terminal_ends():
    """What each end finds before the other was opened and after it was closed."""
    import select
    said = []
    def asked(fd):
        p = select.poll()
        p.register(fd, 0x7df)
        return [event for _, event in p.poll(0)]
    master = os.open("/dev/ptmx", os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    name = os.ptsname(master)
    said += [asked(master), failure(os.read, master, 9), failure(os.write, master, b"early"), failure(os.open, name, os.O_RDWR | os.O_NOCTTY)]
    os.unlockpt(master)
    slave = os.open(name, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    # The echo of what was typed is not there at once.
    time.sleep(0.05)
    os.write(slave, b"last")
    os.close(slave)
    time.sleep(0.05)
    said += [asked(master), os.read(master, 9), asked(master), failure(os.read, master, 9), failure(os.write, master, b"late")]
    slave = os.open(name, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    time.sleep(0.1)
    said += [asked(master), all_there_is(master)]
    os.close(master)
    said += [asked(slave), failure(os.read, slave, 9), failure(os.write, slave, b"late"), os.path.exists(name)]
    os.close(slave)
    return said


def memory_calls():
    """mmap and mprotect with addresses as they are, and any call by its number."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.syscall.argtypes = [ctypes.c_long] + [ctypes.c_uint64] * 5
    def call(number, *a):
        ctypes.set_errno(0)
        done = libc.syscall(number, *a, *[0] * (5 - len(a)))
        return done if done >= 0 else errno.errorcode[ctypes.get_errno()]
    return ctypes, libc, call


@check
def only_what_may_be_run_is_run():
    """Code in memory with and without the right to be run, as that right comes and goes."""
    if platform.machine() != "aarch64":
        return "arm64 only"
    ctypes, libc, _ = memory_calls()
    code = struct.pack("<II", 0x52800540, 0xd65f03c0)  # mov w0, 42; ret
    def run(at, times=1):
        pid = os.fork()
        if pid == 0:
            function = ctypes.CFUNCTYPE(ctypes.c_int)(at)
            for _ in range(times):
                got = function()
            os._exit(got)
        # Whether it left a core is for the machine to say.
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    at = libc.mmap(None, 65536, 3, 34, -1, 0)
    ctypes.memmove(at, code, 8)
    ctypes.memmove(at + 8192, code, 8)
    said = [run(at)]
    for rights in (5, 1, 7, 3, 5):
        said += [libc.mprotect(at, 65536, rights), run(at, 200)]
    libc.mprotect(at, 65536, 3)
    libc.mprotect(at + 8192, 4096, 5)
    said += [run(at), run(at + 8192, 200)]
    # What was run often enough to be kept in another form is not run from there either.
    function = ctypes.CFUNCTYPE(ctypes.c_int)(at + 8192)
    said.append(sum(function() for _ in range(300)))
    libc.mprotect(at + 8192, 4096, 1)
    said.append(run(at + 8192))
    here = ctypes.create_string_buffer(code, 64)
    said.append(run(ctypes.addressof(here)))
    return said


@check
def addresses_with_a_tag():
    """The highest byte of an address, which the processor passes over and system calls only when asked to."""
    if platform.machine() != "aarch64":
        return "arm64 only"
    ctypes, libc, call = memory_calls()
    at = libc.mmap(None, 1 << 20, 3, 34, -1, 0)
    said = []
    for tag in (1, 0x7f, 0x80, 0xff):
        there = at | tag << 56
        ctypes.memset(there, tag, 70000)
        ctypes.memmove(there + 100000, there + 1, 60001)
        said.append((ctypes.string_at(at + 159999, 3), ctypes.c_uint64.from_address(there + 65532).value))
    there = at | 5 << 56
    read, write = os.pipe()
    calls = lambda: [call(64, write, there, 5), call(113, 1, there), call(233, there, 4096, 0), call(226, there, 4096, 3), call(229, there, 4096)]
    said += [calls(), [call(167, 56), call(167, 55, 1), call(167, 56), call(167, 55, 2), call(167, 55, 1, 1)], calls()]
    pid = os.fork()
    if pid == 0:
        os._exit(call(167, 56))
    said += [os.waitpid(pid, 0)[1], call(167, 55, 0), call(215, there, 1 << 20)]
    return said


@check
def the_time_told_without_a_call():
    """The library of the kernel's own in every program: what is in it, and that its clocks are those of the calls."""
    if platform.machine() != "aarch64":
        return "arm64 only"
    ctypes, libc, call = memory_calls()
    libc.getauxval.restype = ctypes.c_ulong
    libc.getauxval.argtypes = [ctypes.c_ulong]
    base = libc.getauxval(33)
    maps = [line.split() for line in open("/proc/self/maps")]
    said = [[line[1] for line in maps if line[-1] == "[vdso]" and int(line[0].split("-")[0], 16) == base], ctypes.string_at(base, 4)]
    read = lambda kind, at: struct.unpack_from("<" + kind, ctypes.string_at(at, struct.calcsize("<" + kind)))
    phoff, = read("Q", base + 32)
    count, = read("H", base + 56)
    dynamic = next(base + at for kind, _, _, at in (read("IIQQ", base + phoff + k * 56) for k in range(count)) if kind == 2)
    tags = {}
    while read("Q", dynamic)[0]:
        tag, value = read("QQ", dynamic)
        tags[tag] = value
        dynamic += 16
    text = lambda at: ctypes.string_at(base + tags[5] + at).decode()
    said.append(text(tags[14]))
    if 4 in tags:
        symbols = read("II", base + tags[4])[1]
    else:
        symbols = (tags[5] - tags[6]) // 24
    found, kinds = {}, {}
    for k in range(1, symbols):
        name, kind, _, home, value, _ = read("IBBHQQ", base + tags[6] + k * 24)
        if home:
            found[text(name)] = base + value
            kinds[text(name)] = kind
    said.append([kinds.get(name) for name in ("__kernel_rt_sigreturn", "__kernel_clock_gettime", "__kernel_gettimeofday", "__kernel_clock_getres")])
    tell = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(found["__kernel_clock_gettime"])
    day = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(found["__kernel_gettimeofday"])
    room = (ctypes.c_int64 * 2)()
    there = ctypes.addressof(room)
    def asked(clock):
        assert call(113, clock, there) == 0
        return room[0] * 10**9 + room[1]
    def between(clock, times):
        for _ in range(times):
            before = asked(clock)
            assert tell(clock, there) == 0
            now, fits = room[0] * 10**9 + room[1], 0 <= room[1] < 10**9
            if not (fits and before <= now <= asked(clock)):
                return False
        return True
    clocks = (0, 1, 2, 3, 4, 5, 6, 7, 11)
    said.append([between(clock, 300) for clock in clocks])
    said.append([tell(clock, there) for clock in (10, 12, 63, 1 << 20)])
    before = asked(0) // 1000
    said.append([day(there, None), before <= room[0] * 10**6 + room[1] <= asked(0) // 1000, day(None, None)])
    data = next(int(line[0].split("-")[0], 16) for line in maps if line[-1] == "[vvar]")
    said.append([call(226, data, 4096, 3), call(226, data, 4096, 1), call(226, base, 4096, 5)])
    # In a child, and in a thread, after a while.
    pid = os.fork()
    if pid == 0:
        time.sleep(0.01)
        os._exit(all(between(clock, 20) for clock in clocks))
    said.append(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
    thread = threading.Thread(target=lambda: said.append([between(clock, 20) for clock in clocks]))
    thread.start()
    thread.join()
    return said


@check
def sockets_shut_without_another_end():
    """What shutdown does to a socket that is not connected: what it says, and what one finds after it."""
    import select
    def finds(s):
        p = select.poll()
        p.register(s, 0x3fff)
        return [event for _, event in p.poll(0)]
    said = []
    there = socket.socket()
    there.bind(("127.0.0.1", 0))
    there.listen()
    for family, kind in ((socket.AF_INET, socket.SOCK_DGRAM), (socket.AF_INET, socket.SOCK_STREAM), (socket.AF_UNIX, socket.SOCK_DGRAM), (socket.AF_UNIX, socket.SOCK_STREAM)):
        for how in (0, 1, 2):
            with socket.socket(family, kind) as s:
                s.setblocking(False)
                if family == socket.AF_INET:
                    s.bind(("127.0.0.1", 0))
                row = [finds(s), failure(s.shutdown, how), finds(s), failure(s.recv, 5)]
                if family == socket.AF_INET and kind == socket.SOCK_DGRAM:
                    row += [failure(s.sendto, b"x", s.getsockname()), failure(s.recv, 5)]
                elif family == socket.AF_INET:
                    row += [failure(s.send, b"x"), failure(s.connect, there.getsockname())]
                    time.sleep(0.02)
                    row += [finds(s), failure(s.send, b"q"), failure(s.recv, 5)]
                said.append(row)
    # Who waits is woken by it.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        got = []
        waits = threading.Thread(target=lambda: got.append(s.recv(5)))
        waits.start()
        time.sleep(0.05)
        failure(s.shutdown, socket.SHUT_RD)
        waits.join(5)
        said.append(got)
    return said


@check
def whose_time_a_clock_counts():
    """The clocks of work done: of a thread, of another process, also when it has ended; sleeping by one; and which of two like signals is kept."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    def call(number, *a):
        room = (ctypes.c_long * 2)()
        ctypes.set_errno(0)
        done = libc.syscall(number, *[room if x is room_here else x for x in a])
        return errno.errorcode[ctypes.get_errno()] if done else room[0] + room[1] / 1e9
    room_here = object()
    read = lambda clock: call(113, clock, room_here)
    clock = lambda who, kind: (~who << 3) | kind
    said = []
    ready, go = threading.Event(), threading.Event()
    def works():
        while time.thread_time() < 0.3:
            pass
        said.append(0.3 <= time.thread_time() < 0.6)
        ready.set()
        go.wait()
    worker = threading.Thread(target=works)
    before = time.thread_time()
    worker.start()
    ready.wait()
    said += [time.thread_time() - before < 0.2, 0.3 <= read(clock(worker.native_id, 6)) < 0.6, read(clock(os.getpid(), 2)) >= 0.3, read(clock(worker.native_id, 2)), read(clock(os.getpid(), 3)), read(clock(1 << 20, 2))]
    go.set()
    worker.join()
    pid = os.fork()
    if pid == 0:
        while time.process_time() < 0.5:
            pass
        os._exit(0)
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    said += [0.5 <= read(clock(pid, 2)) < 1, read(clock(pid, 6))]
    os.wait()
    said.append(read(clock(pid, 2)))
    stop = []
    def spins():
        while not stop:
            pass
    spinner = threading.Thread(target=spins)
    spinner.start()
    for which in (2, clock(os.getpid(), 2)):
        begun = time.process_time()
        long = (ctypes.c_long * 2)(0, 200000000)
        said += [libc.syscall(115, which, 0, long, None), time.process_time() - begun >= 0.2]
    stop.append(1)
    spinner.join()
    had = signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1])
    os.kill(os.getpid(), signal.SIGUSR1)
    pid = os.fork()
    if pid == 0:
        os.kill(os.getppid(), signal.SIGUSR1)
        os._exit(0)
    os.waitpid(pid, 0)
    said.append(signal.sigwaitinfo([signal.SIGUSR1]).si_pid == os.getpid())
    signal.pthread_sigmask(signal.SIG_SETMASK, had)
    return said


@check
def what_is_told_of_lo():
    """Netlink's answers for the one interface there is everywhere, and to what cannot be answered."""
    def ask(kind, flags, body, proto=0):
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, proto) as s:
            s.settimeout(2)
            s.send(struct.pack("IHHII", 16 + len(body), kind, flags, 7, 0) + body)
            said = []
            while True:
                got = s.recv(65536)
                while got:
                    size, kind, flags, number, port = struct.unpack_from("IHHII", got)
                    said.append((kind, flags & 2, number, port == s.getsockname()[0], got[16:size]))
                    got = got[(size + 3) & ~3:]
                if said[-1][0] in (2, 3) or not said[-1][1]:
                    return said
    def attributes(body):
        there = {}
        while len(body) >= 4:
            size, kind = struct.unpack_from("HH", body)
            there[kind] = body[4:size]
            body = body[(size + 3) & ~3:]
        return there
    def told(answers, head, kinds, index=None):
        """The heads and a few of the attributes, of the interface asked for."""
        return [(a[:4], a[4][:head], [attributes(a[4][head:]).get(k) for k in kinds]) for a in answers
                if a[0] > 3 and (index is None or struct.unpack_from("i", a[4], 4)[0] == index)]
    def attribute(kind, value):
        return struct.pack("HH", 4 + len(value), kind) + value + bytes(-len(value) % 4)
    def link(index):
        return struct.pack("BxHiII", 0, 0, index, 0, 0)
    def route(to, flags=0):
        return struct.pack("BBBBBBBBI", 2, 32, 0, 0, 0, 0, 0, 0, flags) + attribute(1, bytes(to))
    refused = lambda answers: [(a[0], struct.unpack_from("i", a[4])[0]) for a in answers]
    here = (127, 0, 0, 1)
    said = [told(ask(18, 1, link(1)), 16, (3, 1, 2, 4)), told(ask(18, 1, link(0) + attribute(3, b"lo\0")), 16, (3,)),
            told(ask(22, 0x301, struct.pack("BBBBi", 2, 0, 0, 0, 0)), 8, (1, 2, 3), 1),
            told(ask(26, 1, route(here)), 12, (15, 1, 7, 4)), told(ask(26, 1, route(here, 0x2000)), 12, (15, 1, 7, 4))]
    said += [refused(ask(*a)) for a in ((18, 1, link(0)), (18, 1, link(0) + attribute(3, b"nope\0")), (18, 1, bytes(4)), (1000, 1, bytes(16)), (1002, 0x301, bytes(16)), (1, 5, b""))]
    with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 0) as s, socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0) as other:
        s.bind((0, 0))
        other.bind((0, 5))
        ours = [line.split()[1:4] for line in open("/proc/net/netlink").read().splitlines()[1:] if line.split()[2] == str(os.getpid())]
        said += [s.getsockopt(1, 3), s.getsockopt(1, 38), s.getsockname()[0] == os.getpid(), other.getsockname()[0] != os.getpid(), other.getsockname()[1],
                 [line[0] for line in ours], failure(s.bind, (1, 0)), failure(s.connect, (0, 0))]
    return said


@check
def how_long_a_terminal_waits():
    """A read without lines waits for so many characters, for so long."""
    import termios
    said = []
    for least, tenths, typed in ((0, 0, b""), (0, 2, b""), (0, 2, b"ab"), (3, 0, b"abc"), (3, 2, b"ab"), (1, 0, b"abc")):
        def changes(modes):
            modes[3] &= ~(termios.ICANON | termios.ECHO)
            modes[6][termios.VMIN] = least
            modes[6][termios.VTIME] = tenths
        master, slave = terminal(changes)
        os.set_blocking(slave, True)
        os.write(master, typed)
        start = time.monotonic()
        got = os.read(slave, 9)
        said.append((least, tenths, got, time.monotonic() - start > 0.15))
        os.close(slave)
        os.close(master)
    return said


@check
def who_has_a_terminal():
    """A session's leader takes the first terminal it opens, and gives it up again."""
    import fcntl, struct, termios
    def child(out):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        os.setsid()
        master, slave = os.openpty()
        name = os.ttyname(slave)
        ask = lambda fd, request: failure(lambda: struct.unpack("i", fcntl.ioctl(fd, request, b"\0" * 4))[0] == os.getpid())
        said = [failure(os.open, "/dev/tty", os.O_RDWR), ask(slave, termios.TIOCGPGRP), ask(master, 0x5429)]
        fd = os.open(name, os.O_RDWR)
        fields = open("/proc/self/stat").read().rsplit(")", 1)[1].split()
        said += [int(fields[4]) >> 8, int(fields[5]) == os.getpid(), ask(slave, termios.TIOCGPGRP), ask(master, 0x5429)]
        tty = os.open("/dev/tty", os.O_RDWR)
        said += [os.ttyname(tty) == "/dev/tty" or os.ttyname(tty) == name, failure(os.tcsetpgrp, slave, 999999), failure(fcntl.ioctl, master, termios.TIOCNOTTY)]
        said += [failure(fcntl.ioctl, slave, termios.TIOCNOTTY), failure(os.open, "/dev/tty", os.O_RDWR), ask(slave, termios.TIOCGPGRP)]
        os.write(out, repr(said).encode())
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            child(w)
        except BaseException as e:
            os.write(w, repr(e).encode())
        os._exit(0)
    os.close(w)
    said = os.read(r, 9999).decode()
    os.waitpid(pid, 0)
    return said


@check
def programs_that_cannot_be_loaded():
    """Why a file that is an ELF file in part is not run, and how one ends that is loaded in part."""
    import struct
    d = tempfile.mkdtemp()
    said = []
    def tried(change, args=None):
        head = bytearray(b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 2, 183, 1, 0x4000b0, 64, 0, 0, 64, 56, 2, 0, 0, 0))
        name = {"interpreter": b"/no/such\0", "machine": 183, "count": 2, "size": 56, "kind": 2, "off": 0, "more": 0}
        name.update(change)
        head[16:18], head[18:20] = struct.pack("<H", name["kind"]), struct.pack("<H", name["machine"])
        head[54:56], head[56:58] = struct.pack("<H", name["size"]), struct.pack("<H", name["count"])
        interpreter = name["interpreter"]
        first = struct.pack("<IIQQQQQQ", 3 if interpreter is not None else 0, 4, 192, 0, 0, len(interpreter or b""), 0, 1)
        load = struct.pack("<IIQQQQQQ", 1, 5, name["off"], 0x400000, 0x400000, 192, 192 + name["more"], 4096)
        path = os.path.join(d, "program")
        with open(path, "wb") as f:
            f.write(bytes(head) + first + load + bytes(16) + (interpreter or b""))
        os.chmod(path, 0o755)
        pid = os.fork()
        if pid == 0:
            try:
                os.execv(path, args or [path])
            except OSError as e:
                os._exit(e.errno)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    for change in (
        {}, {"interpreter": b"/no/such"}, {"interpreter": b"\0"}, {"interpreter": b"\0\0"}, {"interpreter": b"/etc/passwd\0"},
        {"interpreter": b"/etc\0"}, {"machine": 1}, {"kind": 1}, {"count": 0}, {"count": 40}, {"size": 32},
        {"interpreter": None, "off": 1}, {"interpreter": None},
    ):
        said.append((change, tried(change)))
    said.append(tried({}, ["x" * 131071]))
    said.append(tried({}, ["x" * 131072]))
    return said


@check
def what_a_closed_connection_leaves():
    """The end that closes first keeps its address for a while, the other does not, and a reset leaves nothing."""
    said = []
    def again(name, reuse):
        s = socket.socket()
        if reuse:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            return failure(s.bind, name)
        finally:
            s.close()
    for how in ("client first", "server first", "client shuts first", "both shut, client first", "reset", "server still open"):
        for reuse in (False, True):
            server = socket.socket()
            client = socket.socket()
            if reuse:
                for s in (server, client):
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            client.connect(server.getsockname())
            taken, _ = server.accept()
            here, there = client.getsockname(), server.getsockname()
            server.close()
            said.append((how, reuse, "open", again(here, reuse), again(there, False), again(there, reuse)))
            if how == "client shuts first":
                client.shutdown(socket.SHUT_WR)
                taken.close()
            elif how == "both shut, client first":
                client.shutdown(socket.SHUT_WR)
                taken.shutdown(socket.SHUT_WR)
                taken.close()
            elif how == "server first":
                taken.close()
            elif how == "reset":
                client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            client.close()
            if how != "server still open":
                taken.close()
            time.sleep(0.05)
            said.append((how, reuse, "closed", again(here, False), again(here, reuse), again(there, False), again(there, reuse)))
            taken.close()
    return said


@check
def what_watchers_of_files_are_told():
    """Which events inotify gives for calls that Linux tells of in ways of its own."""
    libc = ctypes.CDLL(None, use_errno=True)
    d = tempfile.mkdtemp()
    said = []
    fd = libc.inotify_init1(os.O_NONBLOCK)
    def watch(path, mask=0xfff):
        n = libc.inotify_add_watch(fd, os.fsencode(path), ctypes.c_uint32(mask))
        return n if n >= 0 else errno.errorcode[ctypes.get_errno()]
    def events():
        out = []
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return out
        while data:
            number, mask, _, length = struct.unpack_from("iIII", data)
            out.append((number, hex(mask), data[16:16 + length].rstrip(b"\0").decode()))
            data = data[16 + length:]
        return out
    file = os.path.join(d, "file")
    with open(file, "w") as f:
        f.write("#!/bin/true\n")
    os.chmod(file, 0o755)
    os.mkdir(os.path.join(d, "inner"))
    said += [watch(d), watch(file), watch(os.path.join(d, "inner")), watch(d, 0x1001), failure(os.write, fd, b"1234")]
    for what in (
        lambda: os.listdir(d), lambda: os.rmdir(os.path.join(d, "inner")), lambda: os.utime(file, (1, 2)),
        lambda: os.close(os.open(file, os.O_WRONLY | os.O_TRUNC)), lambda: os.truncate(file, 9), lambda: os.chmod(file, 0o700),
    ):
        what()
        said.append(events())
    with open(file, "w") as f:
        f.write("#!/bin/true\n")
    events()
    subprocess.run([file])
    said.append(events())
    kept = os.open(file, os.O_RDWR)
    os.unlink(file)
    os.ftruncate(kept, 3)
    os.fchmod(kept, 0o600)
    said.append(events())
    os.close(kept)
    said.append(events())
    watch("/proc/self/comm")
    with open("/proc/self/comm") as f:
        f.read(1)
    said.append(events())
    return said


@check
def mappings_at_their_bounds():
    """mmap, mremap, mlock and madvise where they refuse, and what a child has of its parent's memory."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = libc.mremap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.mremap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int, ctypes.c_void_p]
    for call in (libc.mlock, libc.munmap):
        call.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.madvise.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    page, bad = 4096, ctypes.c_void_p(-1).value
    why = lambda got: errno.errorcode[ctypes.get_errno()] if got in (bad, -1) else "done"
    new = lambda n, rights=3, flags=0x22, fd=-1, off=0: libc.mmap(None, n * page, rights, flags, fd, off)
    there = lambda at: any(int(line.split("-")[0], 16) <= at < int(line.split("-")[1].split()[0], 16) for line in open("/proc/self/maps"))
    said = []
    with tempfile.TemporaryFile() as f:
        f.write(b"a" * page + b"b" * page + b"c" * page)
        f.flush()
        for off in (-page, -(1 << 63), (1 << 63) - page):
            said.append(why(new(1, 1, 1, f.fileno(), off)))
        at = new(2, 3, 2, f.fileno())
        ctypes.memset(at + page, 100, page)
        at = libc.mremap(at, 2 * page, 3 * page, 1, None)
        said.append([ctypes.string_at(at + k * page, 1) for k in range(3)])
    r, w = os.pipe()
    said += [why(new(1, 1, 2, w)), why(new(1, 1, 2, r))]
    one, shared = new(1), new(1, 3, 0x21)
    said += [why(libc.mremap(one, 0, page, 1, None)), why(libc.mremap(shared, 0, page, 1, None)), why(libc.mremap(shared, 0, page, 3, shared)), there(shared)]
    said += [why(libc.mlock(new(1, 0), page))]
    three = new(3)
    ctypes.memset(three, 7, 3 * page)
    said.append(why(libc.madvise(three + page, page, 10)))
    pid = os.fork()
    if pid == 0:
        os._exit(there(three) + 2 * there(three + page) + 4 * there(three + 2 * page))
    said += [os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), ctypes.string_at(three + page, 1)]
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    said.append(os.wait4(pid, 0)[2].ru_maxrss > 0)
    pid = os.fork()
    if pid == 0:
        now = sum(int(b, 16) - int(a, 16) for a, b in (line.split()[0].split("-") for line in open("/proc/self/maps")))
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (page, page))
        locked = why(new(2, 3, 0x2022))
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (0, 0))
        locked += why(new(1, 3, 0x2022))
        resource.setrlimit(resource.RLIMIT_AS, (now + (64 << 20), -1))
        out = [locked, why(new(16 << 8)), why(new(64 << 8))]
        os.write(w, repr(out).encode())
        os._exit(0)
    os.waitpid(pid, 0)
    return said + [os.read(r, 999)]


@check
def what_is_partly_there():
    """Reads and writes that reach memory that is not there, and files with holes."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    for call in (libc.pread, libc.pwrite):
        call.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_long]
    for call in (libc.preadv, libc.pwritev):
        call.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    page = 4096
    at = libc.mmap(None, 2 * page, 3, 0x22, -1, 0)
    ctypes.memset(at, 97, 2 * page)
    libc.mprotect(at + page, page, 0)
    told = lambda n: n if n >= 0 else errno.errorcode[ctypes.get_errno()]
    said = []
    with tempfile.TemporaryDirectory(dir="/dev/shm") as d:
        f = os.open(d + "/f", os.O_RDWR | os.O_CREAT)
        os.write(f, b"b" * 3 * page)
        pieces = lambda *all: (ctypes.c_long * (2 * len(all)))(*[n for one in all for n in one])
        for one, two in ((libc.pread, libc.preadv), (libc.pwrite, libc.pwritev)):
            said += [told(one(f, at + page - 10, 100, 0)), told(one(f, at + page, 100, 0)), told(one(f, at, 100, (1 << 63) - 1))]
            said += [told(two(f, pieces((at, 10), (at + page - 5, 10), (at, 10)), 3, 0)), told(two(f, pieces((at + page, 10), (at, 10)), 2, 0))]
            said += [told(two(f, pieces((at, 10), (-page, 10)), 2, 0))]
        looks = lambda: (os.fstat(f).st_blocks, [failure(os.lseek, f, 0, how) or os.lseek(f, 0, how) for how in (3, 4)])
        os.ftruncate(f, 0)
        os.ftruncate(f, 16 * page)
        said.append(os.fstat(f).st_blocks)
        os.pwrite(f, b"\0", 8 * page)
        said.append(looks())
        os.posix_fallocate(f, 2 * page, 4 * page)
        said.append(looks())
        os.pwrite(f, b"x", 40 * page + 7)
        said += [looks(), os.lseek(f, 9 * page, 3), os.lseek(f, 40 * page, 4)]
        os.ftruncate(f, 3 * page)
        said.append(looks())
        os.ftruncate(f, 1)
        said.append(looks()[0])
        os.sendfile(f, f, 0, 0)
        os.pwrite(f, b"abc", 0)
        os.lseek(f, 3, 0)
        said += [os.sendfile(f, f, 1, 9), os.pread(f, 99, 0)]
        pid = os.fork()
        if pid == 0:
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
            resource.setrlimit(resource.RLIMIT_FSIZE, (1000, 1000))
            os._exit(os.pwrite(f, b"x" * 1000, 1) == 999)
        said.append(os.waitpid(pid, 0)[1])
    return said


@check
def asynchronous_reads_and_writes():
    """io_setup and its kin: the ring a library may read, moved, hidden and shared, and what is refused."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    libc.mremap.restype = ctypes.c_void_p
    libc.mremap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int]
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    long, page = ctypes.c_long, 4096
    first = 0 if os.uname().machine == "aarch64" else 206
    setup, destroy, submit, cancel, events = (0, 1, 2, 3, 4) if first == 0 else (206, 207, 209, 210, 208)
    call = lambda *a: (lambda r: r if r >= 0 else errno.errorcode[ctypes.get_errno()])(libc.syscall(*[long(x) for x in a]))
    ctx = long(0)
    said = [call(setup, 8, ctypes.addressof(ctx))]
    ring = lambda: struct.unpack("8I", ctypes.string_at(ctx.value, 32))
    f, w = os.memfd_create("f"), os.pipe()
    os.write(f, b"0123456789")
    text = ctypes.create_string_buffer(b"hello", 64)
    here = ctypes.addressof(text)
    keep = []

    def ask(op, fd, buf, n, off, ctx=ctx):
        block = ctypes.create_string_buffer(struct.pack("<QIIHhIQqqQII", 7, 0, 0, op, 0, fd, buf & ((1 << 64) - 1), n, off, 0, 0, 0), 64)
        at = long(ctypes.addressof(block))
        keep.append((block, at))
        return call(submit, ctx.value, 1, ctypes.addressof(at))

    def got(least=1):
        out, soon = ctypes.create_string_buffer(320), (long * 2)(0, 1000)
        n = call(events, ctx.value, least, 10, ctypes.addressof(out), ctypes.addressof(soon))
        return n if isinstance(n, str) else [struct.unpack_from("<QQqq", out, 32 * k)[::2] for k in range(n)]

    said += [ring()[2:5], ring()[7], ask(1, f, here, 5, 0), ring()[2:4], got(), ring()[2:4], os.pread(f, 99, 0)]
    vector = (long * 2)(here, 5)
    said += [ask(8, f, ctypes.addressof(vector), 1, 8), got(), os.pread(f, 99, 0)]
    said += [ask(op, f, at, n, off) for op, at, n, off in ((0, here, 5, -1), (0, -page, 5, 0), (0, here, -1, 0), (7, 1, 1, 0), (7, here, 1025, 0), (9, here, 5, 0))]
    said += [ask(0, w[1], here, 5, 0), ask(0, 99, here, 5, 0), got(0)]
    size = next(int(b, 16) - int(a, 16) for a, b in (line.split()[0].split("-") for line in open("/proc/self/maps") if "[aio]" in line))
    for n, m in ((0, size), (size, size + page)):
        said.append(libc.mremap(ctx.value, n, m, 1) == ctypes.c_void_p(-1).value and errno.errorcode[ctypes.get_errno()])
    pid = os.fork()
    if pid == 0:
        os._exit(ask(1, f, here, 5, 0) == "EINVAL")
    said.append(os.waitpid(pid, 0)[1])
    libc.mprotect(ctx.value, page, 0)
    said += [ask(1, f, here, 5, 0), got(), call(destroy, ctx.value)]
    libc.mprotect(ctx.value, page, 3)
    return said + [ask(1, f, here, 5, 0), call(destroy, ctx.value), call(destroy, ctx.value)]


@check
def a_lock_and_other_waits_on_one_word():
    """A word threads wait for as a lock is not woken as another, nor the other way round."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    number = 98 if os.uname().machine == "aarch64" else 202
    long = ctypes.c_long

    def futex(word, op, value=0, time=0, other=0, bits=0):
        r = libc.syscall(long(number), long(ctypes.addressof(word)), long(op | 128), long(value), long(time), long(other), long(bits))
        return r if r >= 0 else errno.errorcode[ctypes.get_errno()]

    said, me = [], threading.get_native_id()
    lock = ctypes.c_int(me)

    def takes():
        said.append(("took", futex(lock, 6)))
        said.append(futex(lock, 7))

    one = threading.Thread(target=takes)
    one.start()
    while lock.value == me:
        time.sleep(0.01)
    at = ctypes.addressof(lock)
    said += [futex(lock, 1, 1), futex(lock, 10, 1, bits=2), futex(lock, 3, 0, 1, at), futex(lock, 5, 1, 1, at, 1 << 28)]
    said.append(futex(lock, 7))
    one.join()
    said.append(lock.value)
    lock.value = me
    two = threading.Thread(target=lambda: said.append(("woke", futex(lock, 0, me))))
    two.start()
    until_it_waits(two)
    three = threading.Thread(target=lambda: said.append(futex(lock, 8)))
    three.start()
    three.join()
    said += [futex(lock, 7), lock.value == me, futex(lock, 1, 1)]
    two.join()
    return sorted(map(str, said + [futex(lock, 7), lock.value]))


@check
def signals_and_what_they_leave():
    """Masks with the highest signal in them, a child's SIGCHLD, ignored signals, payloads and orphaned groups."""
    said, some = [], {signal.SIGUSR1, signal.SIGRTMAX}
    was = signal.pthread_sigmask(signal.SIG_BLOCK, some)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    none, soon = (ctypes.c_long * 1)(0), (ctypes.c_long * 2)(0, 1000)
    number = 73 if os.uname().machine == "aarch64" else 271
    libc.syscall(ctypes.c_long(number), ctypes.c_long(0), ctypes.c_long(0), soon, none, ctypes.c_long(8))
    said.append(signal.pthread_sigmask(signal.SIG_BLOCK, []) >= some)
    fd = libc.signalfd(-1, (ctypes.c_ulong * 1)((1 << 63) | (1 << 9)), 0o4000)
    info = ctypes.create_string_buffer(struct.pack("<iiiiiiq", signal.SIGRTMAX, 77, -1, 0, os.getpid(), os.getuid(), 101), 128)
    queue = 138 if number == 73 else 129
    said.append(libc.syscall(ctypes.c_long(queue), ctypes.c_long(os.getpid()), ctypes.c_long(int(signal.SIGRTMAX)), info))
    got = os.read(fd, 128)
    said.append((struct.unpack_from("<Iii", got), struct.unpack_from("<iQ", got, 44)))
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGCHLD])
    pid = os.fork()
    if pid == 0:
        os._exit(3)
    os.waitpid(pid, 0)
    said += [signal.SIGCHLD in signal.sigpending(), (signal.sigtimedwait([signal.SIGCHLD], 1) or signal).si_status]
    old = signal.signal(signal.SIGUSR2, signal.SIG_IGN)
    late = threading.Timer(0.1, os.kill, (os.getpid(), signal.SIGUSR2))
    late.start()
    said.append(signal.sigtimedwait([signal.SIGUSR2], 0.4))
    late.join()
    signal.signal(signal.SIGUSR2, old)
    signal.pthread_sigmask(signal.SIG_SETMASK, was)
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.setsid()
        lead = os.fork()
        if lead == 0:
            os.setpgid(0, 0)
            member = os.fork()
            if member == 0:
                signal.signal(signal.SIGCONT, lambda *a: os.write(w, b"goes on "))
                signal.signal(signal.SIGHUP, lambda *a: os.write(w, b"hung up "))
                os.kill(os.getpid(), signal.SIGSTOP)
                time.sleep(0.2)
                os._exit(0)
            os.waitpid(member, os.WUNTRACED)
            os._exit(0)
        os.waitpid(lead, 0)
        os._exit(0)
    os.close(w)
    os.waitpid(pid, 0)
    told = b""
    while select.select([r], [], [], 5)[0]:
        more = os.read(r, 99)
        if not more:
            break
        told += more
    return said + [sorted(told.split())]


@check
def names_that_change_places():
    """renameat2: what it refuses, in what order, and what two directories that changed places are."""
    libc = ctypes.CDLL(None, use_errno=True)

    def rename(a, b, how=0):
        r = libc.renameat2(-100, a.encode(), -100, b.encode(), how)
        return errno.errorcode[ctypes.get_errno()] if r else "done"

    said = []
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        os.makedirs("a/b/c")
        os.mkdir("other")
        open("f", "w").close()
        os.link("f", "same")
        said += [rename("a", "a/b", 2), rename("a/b", "a", 2), rename("a/b", "a"), rename("a", "a/b/c/d"), rename("a/b", "other/", 2), rename("f", "same", 2), rename("f", "same")]
        said += [rename("a", "other/.", 1), rename("a", "other/."), rename("a", "other", 1), rename("a", "missing", 2), rename("a", "other", 3), rename("a", "other", 6), rename("f", "other"), rename("other", "f"), rename("f", "a/", 2)]
        os.chdir("other")
        said += [rename("../a", "../other", 2), os.getcwd() == d + "/a", os.path.isdir("../a/c"), os.stat("../a").st_nlink, os.stat("../other").st_nlink]
        os.chdir(d)
        for path in ("a/.", "a/..", "/"):
            said.append(failure(os.rmdir, path))
        os.chdir("/")
    return said


@check
def what_a_unix_stream_joins():
    """Bytes of two messages are received as one, but not across files that came
    with one of them; files sent with no bytes are gone; an end that reads no more
    takes nothing."""
    one, other = socket.socketpair()
    r, w = os.pipe()
    count = lambda ancillary: [len(data) // 4 for _, _, data in ancillary]
    for data, files in ((b"ab", []), (b"cd", [r]), (b"ef", []), (b"gh", [])):
        socket.send_fds(one, [data], files) if files else one.send(data)
    said = []
    for _ in range(2):
        data, ancillary, flags, _ = other.recvmsg(9, 64)
        said.append((data, count(ancillary), flags))
    one, other = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    other.shutdown(socket.SHUT_RD)
    said.append(failure(one.send, b"x"))
    lone = socket.socket(socket.AF_UNIX)
    return said + [failure(lone.sendto, b"x", "/nowhere"), failure(lone.send, b"x")]


@check
def bounds_of_ip_options():
    """What the options for hops and class take, and give back."""
    said = []
    for family in (socket.AF_INET, socket.AF_INET6):
        one = socket.socket(family, socket.SOCK_DGRAM)
        named = [(0, 1), (0, 2), (0, 33)] if family == socket.AF_INET else [(41, 16), (41, 67), (41, 18)]
        for level, name in named:
            for value in (-2, -1, 0, 1, 255, 256):
                said.append(failure(one.setsockopt, level, name, value) or one.getsockopt(level, name))
    return said


@check
def a_port_that_is_shared():
    """Sockets that share a port (SO_REUSEPORT) all get some of what comes."""
    listeners = [socket.socket() for _ in range(2)]
    for one in listeners:
        one.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        one.bind(("127.0.0.1", 0) if one is listeners[0] else listeners[0].getsockname())
        one.listen(100)
        one.setblocking(False)
    clients = [socket.create_connection(listeners[0].getsockname()) for _ in range(60)]
    counts = []
    for one in listeners:
        counts.append(0)
        while failure(lambda: clients.append(one.accept()[0])) is None:
            counts[-1] += 1
    return sum(counts), min(counts) > 0


@check
def files_asked_what_they_cannot():
    """Seeking, reading, copying and opening in ways that make no sense."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.lseek.argtypes = [ctypes.c_int, ctypes.c_long, ctypes.c_int]
    seek = lambda fd, off, how: libc.lseek(fd, off, how) if libc.lseek(fd, off, how) >= 0 else errno.errorcode[ctypes.get_errno()]
    with open("f", "w") as f:
        f.write("text")
    null, named, plain = os.open("/dev/null", os.O_RDWR), os.open("f", os.O_PATH), os.open("f", os.O_RDWR)
    added = os.open("g", os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    r, w = os.pipe()
    said = [seek(null, 5, 1), seek(null, 0, 9), seek(r, 0, 0), seek(r, 0, 9), seek(named, 0, 0), seek(os.open("/proc/meminfo", 0), 0, 2)]
    said += [failure(os.pread, named, 1, 0), failure(os.copy_file_range, plain, added, 1), failure(os.open, ".", os.O_TRUNC)]
    said += [failure(os.open, "f", os.O_PATH | os.O_DIRECTORY), failure(os.write, os.eventfd(0), bytes(16))]
    os.symlink("f", "l")
    link = os.open("l", os.O_PATH | os.O_NOFOLLOW)
    return said + [failure(os.open, f"/proc/self/fd/{link}", 0), failure(os.open, f"/proc/self/fd/{plain}/", 0), failure(os.mkdir, "/proc/new"), failure(os.mkdir, "/proc/self")]


@check
def sockets_in_proc():
    """The rows of /proc/net for sockets of our own, found by their inodes."""
    listener = socket.create_server(("127.0.0.1", 0))
    one = socket.create_connection(listener.getsockname())
    heard = socket.socket(type=socket.SOCK_DGRAM)
    heard.bind(("127.0.0.1", 0))
    path = socket.socket(socket.AF_UNIX)
    path.bind("\0a name")
    path.listen()
    said = []
    for table, sock, state, inode in (("tcp", listener, 3, 9), ("tcp", one, 3, 9), ("udp", heard, 3, 9), ("unix", path, 5, 6)):
        rows = [line.split() for line in open(f"/proc/net/{table}").read().splitlines()[1:]]
        mine = [row for row in rows if row[inode] == str(os.fstat(sock.fileno()).st_ino)]
        port = f"{sock.getsockname()[1]:04X}" if table != "unix" else ""
        said.append([(row[state], row[1].endswith(port), os.readlink(f"/proc/self/fd/{sock.fileno()}") == f"socket:[{row[inode]}]") for row in mine])
    return said, os.readlink("/proc/net")


@check
def a_process_in_proc():
    """Memory as a file, what was read and written, the environment a program
    started with, and the name of a thread."""
    libc = ctypes.CDLL(None, use_errno=True)
    data = ctypes.create_string_buffer(b"here it is")
    memory = os.open("/proc/self/mem", os.O_RDWR)
    said = [os.pread(memory, 10, ctypes.addressof(data)), os.pwrite(memory, b"HERE", ctypes.addressof(data)), data.value, failure(os.pread, memory, 1, 0)]
    counts = lambda: {k: int(v) for k, v in (line.split(": ") for line in open("/proc/thread-self/io").read().splitlines())}
    null, before = os.open("/dev/null", os.O_WRONLY), counts()
    for _ in range(5):
        os.write(null, bytes(100))
    after = counts()
    said.append((after["syscw"] - before["syscw"], after["wchar"] - before["wchar"]))
    said.append(subprocess.run(["cat", "/proc/self/environ"], env={"A": "1", "PATH": os.environ["PATH"]}, capture_output=True).stdout.split(b"\0")[0])
    with open("/proc/thread-self/comm", "w") as f:
        f.write("a name that is far too long")
    said.append(open("/proc/thread-self/comm").read())
    found = []
    thread = threading.Thread(target=lambda: found.extend([os.path.isdir(f"/proc/self/task/{threading.get_native_id()}/task"), os.path.isdir("/proc/self/task")]))
    thread.start()
    thread.join()
    return said + found


@check
def every_call_is_answered():
    """The numbers from 0 to 456 a container's kernel says it does not have: on
    arm64, one that needs an argument to be known and the one Docker hides."""
    import platform
    skipped = {93, 94, 139, 220, *range(244, 260), *range(295, 424)}
    if platform.machine() != "aarch64":
        return [98, 435]
    said = []
    for n in range(457):
        r, w = os.pipe()
        pid = 0 if n in skipped else os.fork()
        if n in skipped:
            continue
        if pid == 0:
            os.setpgid(0, 0)
            signal.alarm(1)
            if raw(n, n, *[-1] * 6) == "ENOSYS":
                os.write(w, b"x")
            os._exit(0)
        os.close(w)
        if os.read(r, 1):
            said.append(n)
        os.close(r)
        os.waitpid(pid, 0)
    return said


only = sys.argv[1:]
for work in checks:
    if only and work.__name__ not in only:
        continue
    r, w = os.pipe()
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        os.setpgid(0, 0)
        os.chdir(tempfile.mkdtemp())
        try:
            said = repr(work())
        except BaseException as error:
            said = f"! {type(error).__name__}: {error}"
        os.write(w, said.encode()[:60000])
        os._exit(0)
    os.close(w)
    said = b""
    until = time.monotonic() + 90
    while True:
        waiting = select.poll()
        waiting.register(r, select.POLLIN)
        if not waiting.poll(max(0, (until - time.monotonic()) * 1000)):
            said += b" ! still running after 90 s"
            os.kill(pid, signal.SIGKILL)
            break
        chunk = os.read(r, 65536)
        if not chunk:
            break
        said += chunk
    os.close(r)
    _, status = os.waitpid(pid, 0)
    end = "" if status == 0 or said else f" ! ended with {status}"
    print(f"{work.__name__}: {said.decode()}{end}", flush=True)
