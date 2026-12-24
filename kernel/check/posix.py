# SPDX-License-Identifier: Apache-2.0
import asyncio, ctypes, errno, fcntl, mmap, multiprocessing, os, pathlib, pwd, queue, resource, select, signal, socket, stat, struct, subprocess, sys, tempfile, threading, time

checks = []


def check(work):
    checks.append(work)
    return work


def named(work):
    try:
        return work()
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
def asked_about_memory_that_is_not_there():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.madvise.argtypes = libc.msync.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    page, private = 65536, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS

    def asked(at, size):
        told = []
        for call, last in ((libc.madvise, 0), (libc.msync, 1), (libc.mincore, ctypes.create_string_buffer(64))):
            ctypes.set_errno(0)
            told.append((call(at, size, last), errno.errorcode.get(ctypes.get_errno())))
        return told

    held = libc.mmap(None, 3 * page, 3, private, -1, 0)
    ctypes.memset(held, 1, 3 * page)
    seen = [asked(0, 4096), asked(held, 3 * page), asked(held + 1, 4096)]
    libc.munmap(held + page, page)
    seen += [asked(held, page), asked(held + page, page), asked(held, 3 * page), asked(held + 2 * page, page)]
    for low in (4096, 8192, 61440):
        seen.append(asked(low, 4096))
    ctypes.set_errno(0)
    seen.append((libc.mmap(8192, 4096, 3, private | 16, -1, 0) == 2**64 - 1, errno.errorcode.get(ctypes.get_errno())))
    kept = libc.mmap(None, page, 0, private, -1, 0)
    return seen + [asked(kept, page), libc.madvise(held, page, 4), ctypes.string_at(held, 2)]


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
