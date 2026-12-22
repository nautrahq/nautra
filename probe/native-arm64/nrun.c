// SPDX-License-Identifier: Apache-2.0
// A whole arm64 Linux program run through ncpu, to try the library by itself: the
// guest's memory is a file in memory that this program reads and writes as a kernel
// would, its pages reach the sandbox when the guest first touches them, and each system
// call comes back here and is made on the host's Linux. One thread, no signals delivered.
//
//   nrun <program> [arguments]      (paths as the guest sees them: run it in the guest's root)
//
// RUN_STATS=1 prints what was translated when the guest ends; RUN_TRACE=1 prints each system call.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <linux/falloc.h>
#include <linux/futex.h>
#include "ncpu.h"

unsigned long getauxval(unsigned long type);
enum { AT_NULL = 0, AT_PHDR = 3, AT_PHENT = 4, AT_PHNUM = 5, AT_PAGESZ = 6, AT_BASE = 7, AT_FLAGS = 8, AT_ENTRY = 9, AT_UID = 11, AT_EUID = 12,
       AT_GID = 13, AT_EGID = 14, AT_PLATFORM = 15, AT_HWCAP = 16, AT_CLKTCK = 17, AT_SECURE = 23, AT_RANDOM = 25, AT_HWCAP2 = 26, AT_EXECFN = 31 };
typedef struct { unsigned char e_ident[16]; uint16_t e_type, e_machine; uint32_t e_version; uint64_t e_entry, e_phoff, e_shoff; uint32_t e_flags; uint16_t e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx; } Elf64_Ehdr;
typedef struct { uint32_t p_type, p_flags; uint64_t p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align; } Elf64_Phdr;

// The guest's memory: its first GiB, a place in it being the guest's address.
#define GUEST_LO 0x10000u
#define GUEST_HI 0x40000000u
#define STACK_SIZE 0x800000u
static int memory_fd;
static uint8_t *memory;
static struct ncpu *cpu;
static bool trace, stats;
static uint64_t calls_made, calls_unknown, entered;
static double began;
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

// Which 4 KiB pages of the guest's memory are taken, a bit a page.
static uint8_t page_bits[1 << 15];
static bool taken(uint64_t g) { return page_bits[g >> 15] >> (g >> 12 & 7) & 1; }
static void mark(uint64_t g, uint64_t len, bool on) {
    for (uint64_t a = g; a < g + len; a += 4096) {
        if (on) page_bits[a >> 15] |= (uint8_t)(1 << (a >> 12 & 7));
        else page_bits[a >> 15] &= (uint8_t)~(1 << (a >> 12 & 7));
    }
}
static bool any(uint64_t g, uint64_t len) {
    for (uint64_t a = g; a < g + len; a += 4096) if (taken(a)) return true;
    return false;
}
static bool inside(uint64_t g, uint64_t len) { return g >= GUEST_LO && len <= GUEST_HI - GUEST_LO && g + len <= GUEST_HI; }
static uint32_t free_run(uint64_t len) {
    uint64_t run = 0;
    for (uint64_t a = GUEST_HI; a > GUEST_LO;) {
        a -= 4096;
        run = taken(a) ? 0 : run + 4096;
        if (run >= len) return (uint32_t)a;
    }
    return 0;
}
// With RUN_LAZY a page has nothing behind it until the guest was stopped at it once, as
// under a kernel that gives a page its memory when it is first touched: every first touch
// then ends a run in the middle of an instruction, which is run again from its start.
// RUN_LAZY=N with N of 4 or more keeps only the last N such pages: the one seen longest
// ago leaves the sandbox again, so that runs end at instructions of every kind.
static bool lazy;
static uint64_t lazy_stops;
static uint8_t seen_bits[1 << 11];
static bool seen(uint64_t g) { return seen_bits[g >> 19] >> (g >> 16 & 7) & 1; }
static uint32_t lately[4096];
static int lately_most, lately_n;
static void see(uint64_t g) {
    uint32_t page = (uint32_t)g & ~0xffffu;
    seen_bits[page >> 19] |= (uint8_t)(1 << (page >> 16 & 7));
    if (lately_most < 4) return;
    int at = lately_n++ % lately_most;
    if (lately_n > lately_most) {
        uint32_t old = lately[at];
        seen_bits[old >> 19] &= (uint8_t)~(1 << (old >> 16 & 7));
        ncpu_pages_changed(cpu, old, 65536);
    }
    lately[at] = page;
}
// Where a 64 KiB page of the guest's is in the memory file: at its own address, when any of it is taken.
static int where(void *arg, uint32_t page, uint64_t *offset) {
    (void)arg;
    if (page >= GUEST_HI || !any(page, 65536)) return 0;
    if (lazy && !seen(page)) return 0;
    *offset = page;
    return 1;
}
// A range given up: zeros again, and no longer in the sandbox where none of its 64 KiB page is taken.
static void vacate(uint64_t g, uint64_t len) {
    fallocate(memory_fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, (off_t)g, (off_t)len);
    mark(g, len, false);
    for (uint64_t page = g & ~0xffffull; page < g + len; page += 65536) if (!any(page, 65536)) ncpu_pages_changed(cpu, (uint32_t)page, 65536);
    ncpu_code_changed(cpu, (uint32_t)g, len);
}

static long guest_mmap(uint64_t addr, uint64_t len, int prot, int flags, int fd, uint64_t off) {
    (void)prot;
    len = (len + 4095) & ~4095ull;
    if (!len || len > GUEST_HI - GUEST_LO) return -ENOMEM;
    uint64_t g = addr;
    if (flags & (MAP_FIXED | MAP_FIXED_NOREPLACE)) {
        if (g & 4095) return -EINVAL;
        if (!inside(g, len)) return -ENOMEM;
        if ((flags & MAP_FIXED_NOREPLACE) && any(g, len)) return -EEXIST;
    } else if (!addr || (g & 4095) || !inside(g, len) || any(g, len)) {
        g = free_run(len);
        if (!g) return -ENOMEM;
    }
    if (any(g, len)) {
        fallocate(memory_fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, (off_t)g, (off_t)len);
        ncpu_code_changed(cpu, (uint32_t)g, len);
    }
    mark(g, len, true);
    if (!(flags & MAP_ANONYMOUS)) {
        // A file is read into the guest's memory: the guest's own copy of it.
        uint64_t got = 0;
        while (got < len) {
            ssize_t k = pread(fd, memory + g + got, len - got, (off_t)(off + got));
            if (k <= 0) break;
            got += (uint64_t)k;
        }
    }
    return (long)g;
}
static long guest_mprotect(uint64_t addr, uint64_t len, int prot) {
    (void)prot;
    len = (len + 4095) & ~4095ull;
    return (addr & 4095) || !inside(addr, len) ? -ENOMEM : 0;
}
static long guest_munmap(uint64_t addr, uint64_t len) {
    len = (len + 4095) & ~4095ull;
    if ((addr & 4095) || !inside(addr, len)) return -EINVAL;
    vacate(addr, len);
    return 0;
}
static long guest_mremap(uint64_t addr, uint64_t old, uint64_t new, int flags) {
    old = (old + 4095) & ~4095ull;
    new = (new + 4095) & ~4095ull;
    if ((addr & 4095) || !inside(addr, old) || !new || (flags & MREMAP_FIXED)) return -EINVAL;
    if (new == old) return (long)addr;
    if (new < old) { vacate(addr + new, old - new); return (long)addr; }
    if (!(flags & MREMAP_MAYMOVE)) return -ENOMEM;
    uint32_t to = free_run(new);
    if (!to) return -ENOMEM;
    mark(to, new, true);
    memcpy(memory + to, memory + addr, old);
    vacate(addr, old);
    return (long)to;
}

// A pointer the guest handed over, as the place in its memory it stands for; 0 stays no
// pointer, and one past the guest's memory is no place.
static void *P(uint64_t v) { return v && v < GUEST_HI ? memory + v : 0; }
static void *span(uint64_t v, uint64_t len) { return v && v < GUEST_HI && len <= GUEST_HI - v ? memory + v : 0; }
static long R(long r) { return r == -1 ? -errno : r; }

static char guest_program[4096];
static uint32_t brk_at;
static struct { uint64_t handler, flags, mask; } actions[65];

static void ended(int code) {
    if (stats) {
        uint64_t n[8];
        ncpu_counts(cpu, n);
        fprintf(stderr, "[nrun] %.1f ms in all; translated %llu guest instructions into %llu, %llu words of cache; asked the runtime %llu times for a branch's target, %llu times for a jump through a register; the form that keeps x30 in memory entered at %llu places; registers lent in %llu blocks; %llu system calls; entered %llu times\n",
                (now() - began) * 1e3, (unsigned long long)n[0], (unsigned long long)n[1], (unsigned long long)n[2], (unsigned long long)n[3], (unsigned long long)n[4],
                (unsigned long long)n[5], (unsigned long long)n[6], (unsigned long long)calls_made, (unsigned long long)entered);
        if (lazy) fprintf(stderr, "[nrun] stopped %llu times at a page first touched\n", (unsigned long long)lazy_stops);
    }
    exit(code);
}

static void system_call(uint64_t *a) {
    uint64_t n = a[8];
    long r;
    calls_made++;
    switch (n) {
    case SYS_getcwd: r = span(a[0], a[1]) ? R(syscall(n, P(a[0]), a[1])) : -EFAULT; break;
    case SYS_dup: case SYS_dup3: case SYS_close: case SYS_lseek: case SYS_fsync: case SYS_fdatasync: case SYS_ftruncate:
    case SYS_getpid: case SYS_getppid: case SYS_getuid: case SYS_geteuid: case SYS_getgid: case SYS_getegid: case SYS_gettid:
    case SYS_umask: case SYS_sched_yield: case SYS_flock: case SYS_fchmod: case SYS_fchown: case SYS_kill: case SYS_tkill: case SYS_tgkill:
    case SYS_getpgid: case SYS_getsid: case SYS_setsid: case SYS_fchdir:
        r = R(syscall(n, a[0], a[1], a[2], a[3])); break;
    case SYS_fcntl: r = R(syscall(n, a[0], a[1], a[1] == F_GETLK || a[1] == F_SETLK || a[1] == F_SETLKW ? (uint64_t)P(a[2]) : a[2])); break;
    case SYS_ioctl: r = R(syscall(n, a[0], a[1], (uint64_t)P(a[2]))); break;
    case SYS_openat: r = R(syscall(n, a[0], P(a[1]), a[2], a[3])); break;
    case SYS_mkdirat: case SYS_unlinkat: case SYS_faccessat: case SYS_faccessat2: case SYS_fchmodat: case SYS_fchownat:
        r = R(syscall(n, a[0], P(a[1]), a[2], a[3], a[4])); break;
    case SYS_chdir: case SYS_truncate: r = R(syscall(n, P(a[0]), a[1])); break;
    case SYS_renameat: case SYS_renameat2: case SYS_linkat: r = R(syscall(n, a[0], P(a[1]), a[2], P(a[3]), a[4])); break;
    case SYS_symlinkat: r = R(syscall(n, P(a[0]), a[1], P(a[2]))); break;
    case SYS_pipe2: r = R(syscall(n, P(a[0]), a[1])); break;
    case SYS_sendfile: r = R(syscall(n, a[0], a[1], P(a[2]), a[3])); break;
    case SYS_getdents64: case SYS_read: case SYS_write:
        r = span(a[1], a[2]) || !a[2] ? R(syscall(n, a[0], P(a[1]), a[2])) : -EFAULT; break;
    case SYS_pread64: case SYS_pwrite64:
        r = span(a[1], a[2]) || !a[2] ? R(syscall(n, a[0], P(a[1]), a[2], a[3])) : -EFAULT; break;
    case SYS_readv: case SYS_writev: {
        struct iovec *theirs = span(a[1], a[2] * sizeof *theirs), mine[64];
        if (!theirs || a[2] > 64) { r = -EINVAL; break; }
        r = 0;
        for (uint64_t i = 0; i < a[2]; i++) {
            if (theirs[i].iov_len && !span((uint64_t)theirs[i].iov_base, theirs[i].iov_len)) r = -EFAULT;
            mine[i].iov_base = P((uint64_t)theirs[i].iov_base);
            mine[i].iov_len = theirs[i].iov_len;
        }
        if (!r) r = R(syscall(n, a[0], mine, a[2]));
        break;
    }
    case SYS_readlinkat: {
        const char *path = P(a[1]);
        if (!span(a[2], a[3])) { r = -EFAULT; break; }
        if (path && !strcmp(path, "/proc/self/exe")) {
            size_t len = strlen(guest_program);
            if (len > a[3]) len = a[3];
            memcpy(P(a[2]), guest_program, len);
            r = (long)len;
        } else r = R(syscall(n, a[0], path, P(a[2]), a[3]));
        break;
    }
    case SYS_newfstatat: r = R(syscall(n, a[0], P(a[1]), P(a[2]), a[3])); break;
    case SYS_statx: r = R(syscall(n, a[0], P(a[1]), a[2], a[3], P(a[4]))); break;
    case SYS_fstat: case SYS_fstatfs: r = R(syscall(n, a[0], P(a[1]))); break;
    case SYS_statfs: r = R(syscall(n, P(a[0]), P(a[1]))); break;
    case SYS_utimensat: r = R(syscall(n, a[0], P(a[1]), P(a[2]), a[3])); break;
    case SYS_exit: case SYS_exit_group: ended((int)a[0]); r = 0; break;
    case SYS_set_tid_address: r = R(syscall(SYS_gettid)); break;
    case SYS_set_robust_list: r = 0; break;
    case SYS_futex: {
        int op = (int)a[1] & FUTEX_CMD_MASK;
        uint32_t *word = P(a[0]);
        // One thread: nobody is there to wake, and a wait for a word that already changed says so.
        if (op == FUTEX_WAIT || op == FUTEX_WAIT_BITSET) r = word && *word != (uint32_t)a[2] ? -EAGAIN : -ETIMEDOUT;
        else r = 0;
        break;
    }
    case SYS_nanosleep: r = R(syscall(n, P(a[0]), P(a[1]))); break;
    case SYS_clock_gettime: case SYS_clock_getres: r = R(syscall(n, a[0], P(a[1]))); break;
    case SYS_clock_nanosleep: r = R(syscall(n, a[0], a[1], P(a[2]), P(a[3]))); break;
    case SYS_gettimeofday: r = R(syscall(n, P(a[0]), P(a[1]))); break;
    case SYS_times: case SYS_uname: case SYS_sysinfo: r = R(syscall(n, P(a[0]))); break;
    case SYS_getrusage: r = R(syscall(n, a[0], P(a[1]))); break;
    case SYS_sched_getaffinity: r = span(a[2], a[1]) ? R(syscall(n, a[0], a[1], P(a[2]))) : -EFAULT; break;
    case SYS_sched_setaffinity: r = 0; break;
    case SYS_sigaltstack: r = 0; break;
    case SYS_rt_sigaction: {
        uint64_t *act = P(a[1]), *old = P(a[2]);
        if (a[0] < 1 || a[0] > 64) { r = -EINVAL; break; }
        if (old) memcpy(old, &actions[a[0]], 24);
        if (act) memcpy(&actions[a[0]], act, 24);
        r = 0;
        break;
    }
    case SYS_rt_sigprocmask: {
        uint64_t *old = P(a[2]);
        if (old) *old = 0;
        r = 0;
        break;
    }
    case SYS_prctl: r = a[0] == PR_SET_NAME || a[0] == PR_GET_NAME ? R(syscall(n, a[0], P(a[1]))) : -EINVAL; break;
    case SYS_prlimit64: r = R(syscall(n, a[0], a[1], P(a[2]), P(a[3]))); break;
    case SYS_getrandom: r = span(a[0], a[1]) ? R(syscall(n, P(a[0]), a[1], a[2])) : -EFAULT; break;
    case SYS_ppoll: r = R(syscall(n, P(a[0]), a[1], P(a[2]), 0, 0)); break;
    case SYS_brk: r = (long)brk_at; break;
    case SYS_mmap: r = guest_mmap(a[0], a[1], (int)a[2], (int)a[3], (int)a[4], a[5]); break;
    case SYS_mprotect: r = guest_mprotect(a[0], a[1], (int)a[2]); break;
    case SYS_munmap: r = guest_munmap(a[0], a[1]); break;
    case SYS_mremap: r = guest_mremap(a[0], a[1], a[2], (int)a[3]); break;
    case SYS_madvise: {
        uint64_t len = (a[1] + 4095) & ~4095ull;
        if (inside(a[0], len) && !(a[0] & 4095) && a[2] == MADV_DONTNEED) fallocate(memory_fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, (off_t)a[0], (off_t)len);
        r = 0;
        break;
    }
    case SYS_msync: r = 0; break;
    case SYS_wait4: r = -ECHILD; break;
    case SYS_clone: case SYS_clone3: case SYS_execve: case SYS_rseq: case SYS_membarrier:
        r = -ENOSYS; break;
    default:
        calls_unknown++;
        fprintf(stderr, "[nrun] system call %llu is not handled: the guest is told so\n", (unsigned long long)n);
        r = -ENOSYS;
    }
    if (trace) fprintf(stderr, "[nrun] call %llu(%#llx, %#llx, %#llx, %#llx) = %ld\n", (unsigned long long)n, (unsigned long long)a[0], (unsigned long long)a[1], (unsigned long long)a[2], (unsigned long long)a[3], r);
    a[0] = (uint64_t)r;
}

// An executable or its loader, read into the guest's memory where the kernel would place it.
struct placed { uint32_t bias, entry, phdr, end; int phnum; char loader[256]; };
static struct placed place(const char *path) {
    struct placed p = {0};
    int fd = open(path, O_RDONLY);
    Elf64_Ehdr eh;
    if (fd < 0 || pread(fd, &eh, sizeof eh, 0) != sizeof eh || memcmp(eh.e_ident, "\177ELF", 4) || eh.e_machine != 183) {
        fprintf(stderr, "nrun: %s is not an arm64 ELF file that can be read\n", path);
        exit(127);
    }
    Elf64_Phdr ph[64];
    if (eh.e_phnum > 64 || pread(fd, ph, sizeof ph[0] * eh.e_phnum, (off_t)eh.e_phoff) != (ssize_t)(sizeof ph[0] * eh.e_phnum)) { fprintf(stderr, "nrun: %s has headers this cannot read\n", path); exit(127); }
    uint64_t lo = ~0ull, hi = 0;
    for (int i = 0; i < eh.e_phnum; i++) if (ph[i].p_type == 1) {
        if (ph[i].p_vaddr < lo) lo = ph[i].p_vaddr & ~4095ull;
        if (ph[i].p_vaddr + ph[i].p_memsz > hi) hi = (ph[i].p_vaddr + ph[i].p_memsz + 4095) & ~4095ull;
    }
    if (eh.e_type == 3) {
        uint32_t at_ = free_run(hi - lo + 0x10000);
        if (!at_) { fprintf(stderr, "nrun: no room for %s\n", path); exit(127); }
        p.bias = (uint32_t)(at_ - lo);
    } else if (!inside(lo, hi - lo)) { fprintf(stderr, "nrun: %s wants addresses outside the guest's memory\n", path); exit(127); }
    for (int i = 0; i < eh.e_phnum; i++) {
        if (ph[i].p_type == 3) pread(fd, p.loader, ph[i].p_filesz < 255 ? ph[i].p_filesz : 255, (off_t)ph[i].p_offset);
        if (ph[i].p_type == 6) p.phdr = p.bias + (uint32_t)ph[i].p_vaddr;
        if (ph[i].p_type != 1) continue;
        uint64_t from = ph[i].p_vaddr & ~4095ull, in_all = (ph[i].p_vaddr - from + ph[i].p_memsz + 4095) & ~4095ull;
        if (guest_mmap(p.bias + from, in_all, 0, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) < 0) { fprintf(stderr, "nrun: cannot place %s\n", path); exit(127); }
        if (pread(fd, memory + p.bias + ph[i].p_vaddr, ph[i].p_filesz, (off_t)ph[i].p_offset) != (ssize_t)ph[i].p_filesz) { fprintf(stderr, "nrun: cannot read %s\n", path); exit(127); }
        if (!p.phdr && eh.e_phoff >= ph[i].p_offset && eh.e_phoff < ph[i].p_offset + ph[i].p_filesz) p.phdr = p.bias + (uint32_t)(ph[i].p_vaddr + eh.e_phoff - ph[i].p_offset);
    }
    close(fd);
    p.entry = p.bias + (uint32_t)eh.e_entry;
    p.end = p.bias + (uint32_t)hi;
    p.phnum = eh.e_phnum;
    return p;
}

extern char **environ;
int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: nrun <program> [arguments]\n"); return 2; }
    began = now();
    trace = getenv("RUN_TRACE") != 0;
    stats = getenv("RUN_STATS") != 0;
    lazy = getenv("RUN_LAZY") != 0;
    lately_most = lazy ? atoi(getenv("RUN_LAZY")) : 0;
    if (lately_most > 4096) lately_most = 4096;
    memory_fd = memfd_create("guest", 0);
    if (memory_fd < 0 || ftruncate(memory_fd, GUEST_HI)) { perror("nrun: the guest's memory"); return 2; }
    memory = mmap(NULL, GUEST_HI, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_NORESERVE, memory_fd, 0);
    cpu = ncpu_available() ? ncpu_open(memory_fd, where, 0) : 0;
    if (memory == MAP_FAILED || !cpu) { fprintf(stderr, "nrun: the sandbox cannot be made here\n"); return 2; }

    // The stack first, at the top; then the program, and its loader when it names one.
    uint32_t stack_lo = GUEST_HI - STACK_SIZE;
    guest_mmap(stack_lo, STACK_SIZE, 0, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    if (!realpath(argv[1], guest_program)) snprintf(guest_program, sizeof guest_program, "%s", argv[1]);
    struct placed prog = place(argv[1]), loader = {0};
    brk_at = prog.end;
    if (prog.loader[0]) loader = place(prog.loader);

    // The stack as a new program finds it: the strings, then the vectors that point at them.
    uint8_t *top = memory + GUEST_HI;
    #define PUT(s) (top -= strlen(s) + 1, strcpy((char *)top, (s)), (uint64_t)(top - memory))
    int envc = 0;
    while (environ[envc]) envc++;
    uint64_t *args = calloc((size_t)argc + envc + 4, sizeof *args), *envs = args + argc + 1;
    for (int i = 1; i < argc; i++) args[i - 1] = PUT(argv[i]);
    int kept_env = 0;
    for (int i = 0; i < envc; i++) if (strncmp(environ[i], "RUN_", 4)) envs[kept_env++] = PUT(environ[i]);
    uint64_t platform = PUT("aarch64"), execfn = PUT(guest_program);
    top -= 16;
    if (getrandom(top, 16, 0) != 16) memset(top, 0x5a, 16);
    uint64_t random = (uint64_t)(top - memory);
    uint64_t hwcap = getauxval(AT_HWCAP) & 0x183ull;
    uint64_t aux[] = {AT_PHDR, prog.phdr, AT_PHENT, 56, AT_PHNUM, (uint64_t)prog.phnum, AT_PAGESZ, 4096, AT_BASE, prog.loader[0] ? loader.bias : 0,
                      AT_FLAGS, 0, AT_ENTRY, prog.entry, AT_UID, getuid(), AT_EUID, geteuid(), AT_GID, getgid(), AT_EGID, getegid(),
                      AT_PLATFORM, platform, AT_HWCAP, hwcap, AT_CLKTCK, 100, AT_SECURE, 0, AT_RANDOM, random, AT_HWCAP2, 0, AT_EXECFN, execfn, AT_NULL, 0};
    uint64_t words = 1 + (uint64_t)(argc - 1) + 1 + (uint64_t)kept_env + 1 + sizeof aux / 8;
    uint64_t *sp = (uint64_t *)(((uint64_t)top - words * 8) & ~15ull), *w = sp;
    *w++ = (uint64_t)(argc - 1);
    for (int i = 0; i < argc - 1; i++) *w++ = args[i];
    *w++ = 0;
    for (int i = 0; i < kept_env; i++) *w++ = envs[i];
    *w++ = 0;
    memcpy(w, aux, sizeof aux);

    static uint64_t regs[128];
    regs[31] = (uint64_t)((uint8_t *)sp - memory);
    regs[NCPU_PC] = prog.loader[0] ? loader.entry : prog.entry;
    for (;;) {
        entered++;
        int64_t ran = ncpu_run(cpu, regs, 200000);
        if (regs[NCPU_STOP] == NCPU_SYSTEM_CALL) {
            regs[NCPU_STOP] = 0;
            system_call(regs);
        } else if (!ran) {
            uint64_t pc = regs[NCPU_PC];
            int64_t stopped = ncpu_stopped_at(cpu);
            uint64_t want = stopped >= 0 ? (uint64_t)stopped : pc;
            if (lazy && want < GUEST_HI && any(want & ~0xffffull, 65536) && !seen(want)) {
                see(want);
                lazy_stops++;
                continue;
            }
            // Nothing here runs an instruction any other way.
            fprintf(stderr, "nrun: the guest cannot go on at %#llx", (unsigned long long)pc);
            if (pc < GUEST_HI - 4 && any(pc & ~4095ull, 4096)) fprintf(stderr, " (the instruction is %08x)", *(uint32_t *)(memory + pc));
            fprintf(stderr, "; x0 %#llx x1 %#llx x2 %#llx sp %#llx x30 %#llx\n", (unsigned long long)regs[0], (unsigned long long)regs[1], (unsigned long long)regs[2], (unsigned long long)regs[31], (unsigned long long)regs[30]);
            ended(139);
        }
    }
}
