// SPDX-License-Identifier: Apache-2.0
// A whole arm64 Linux program run in the sandbox: its executable and its loader are
// placed as the kernel would place them, and everything they run is translated by
// core.c. Linux arm64 hosts only: the guest's system calls are the host's own, made
// by this program after it has looked at them. One thread, no signals delivered.
//
//   run <program> [arguments]      (paths as the guest sees them: run it in the guest's root)
//
// RUN_STATS=1 prints what was translated when the guest ends; RUN_TRACE=1 prints each system call;
// RUN_PROFILE=1 samples where the time goes and prints it by guest instruction.
#define _GNU_SOURCE
#define LAYOUT_GIVEN
#define IN_TEXT_GIVEN
#define CACHE_VIEWS_GIVEN
// Offsets from the sandbox's base. The guest's memory is the first GiB less its first
// 256 MiB, which hold what this program keeps for it. The word that says where a guest
// instruction's translation is lies 1 GiB above the instruction, or 2 GiB above for
// code translated the second way; the translations are in the fourth GiB. A cache
// address looked up in either table lands on words of the first 256 MiB's, which no
// translation is ever noted for, so it is taken to the runtime.
#define BLOCK_AT 0x800000u
#define GUEST_LO 0x10000000u
#define GUEST_HI 0x40000000u
#define STACK_SIZE 0x800000u
#define SHADOW 0x40000000u
#define SHADOW_DATA 0x80000000u
#define CACHE_AT 0xC0000000u
#define CACHE_SIZE 0x10000000u
#define EOR_SHADOW 0x52020000u
#define EOR_SHADOW_DATA 0x52010000u
#define STUBS_MOST (1u << 23)
#ifndef NO_SWAP
#define SWAP_REGISTERS
#endif
#ifndef NO_TMP
#define TMP_REGISTER 13
#endif

#include <stdint.h>
#include <stdbool.h>
static uint8_t *exec_bits;
static uint32_t *origin;
static bool in_text(uint32_t g) { return !(g & 3) && g >= GUEST_LO && g < GUEST_HI && (exec_bits[g >> 15] >> (g >> 12 & 7) & 1); }
#define NOTE_ORIGIN(word, g) (origin[word] = (g) | (uint32_t)mode)
static void writable(void);
static void executable(void);
static void patched(uint32_t word);
#define PATCHED(word) patched(word)
struct ctx;
static void system_call(struct ctx *c);
#define SYSTEM_CALL(c) system_call(c)

#include "core.c"

#include <errno.h>
#include <signal.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/prctl.h>
// <sys/auxv.h> brings in <elf.h>, whose names rewrite.c already gives to its own types.
unsigned long getauxval(unsigned long type);
enum { AT_NULL = 0, AT_PHDR = 3, AT_PHENT = 4, AT_PHNUM = 5, AT_PAGESZ = 6, AT_BASE = 7, AT_FLAGS = 8, AT_ENTRY = 9, AT_UID = 11, AT_EUID = 12,
       AT_GID = 13, AT_EGID = 14, AT_PLATFORM = 15, AT_HWCAP = 16, AT_CLKTCK = 17, AT_SECURE = 23, AT_RANDOM = 25, AT_HWCAP2 = 26, AT_EXECFN = 31 };
#include <sys/random.h>
#include <linux/futex.h>
#include <ucontext.h>
#include <sys/time.h>

static uint32_t flushed;
static void writable(void) {}
static void executable(void) {
    if (used > flushed) {
        __builtin___clear_cache((char *)(base + CACHE_AT + (uint64_t)flushed * 4), (char *)(base + CACHE_AT + (uint64_t)used * 4));
        flushed = used;
    }
}
static void patched(uint32_t word) {
    if (word < flushed) __builtin___clear_cache((char *)(base + CACHE_AT + (uint64_t)word * 4), (char *)(base + CACHE_AT + (uint64_t)word * 4 + 4));
}

static bool trace, stats;
static struct ctx context;
static uint64_t calls_made, calls_unknown;
static double began;
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

// Which pages of the guest's memory are taken, a bit a page.
static uint8_t *page_bits;
static bool taken(uint32_t g) { return page_bits[g >> 15] >> (g >> 12 & 7) & 1; }
static void mark(uint8_t *bits, uint32_t g, uint64_t len, bool on) {
    for (uint64_t a = g; a < g + len; a += 4096) {
        if (on) bits[a >> 15] |= 1 << (a >> 12 & 7);
        else bits[a >> 15] &= ~(1 << (a >> 12 & 7));
    }
}
static bool any(uint8_t *bits, uint32_t g, uint64_t len) {
    for (uint64_t a = g; a < g + len; a += 4096) if (bits[a >> 15] >> (a >> 12 & 7) & 1) return true;
    return false;
}
static bool inside(uint64_t g, uint64_t len) { return g >= GUEST_LO && len <= GUEST_HI - GUEST_LO && g + len <= GUEST_HI; }
// A free run of len bytes, the highest there is; 0 when there is none.
static uint32_t free_run(uint64_t len) {
    uint64_t run = 0;
    for (uint64_t a = GUEST_HI; a > GUEST_LO;) {
        a -= 4096;
        run = taken((uint32_t)a) ? 0 : run + 4096;
        if (run >= len) return (uint32_t)a;
    }
    return 0;
}
// The translations of code in a range are forgotten, when the range held any.
static void forget(uint32_t g, uint64_t len) {
    if (!any(exec_bits, g, len)) return;
    madvise((void *)(base + (g ^ SHADOW)), len, MADV_DONTNEED);
    madvise((void *)(base + (g ^ SHADOW_DATA)), len, MADV_DONTNEED);
    mark(exec_bits, g, len, false);
}
// The guest's pages are never unmapped, so that nothing of this program's is ever placed among them.
static void vacate(uint32_t g, uint64_t len) {
    mmap((void *)(base + g), len, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_FIXED | MAP_NORESERVE, -1, 0);
    forget(g, len);
    mark(page_bits, g, len, false);
}

static long guest_mmap(uint64_t addr, uint64_t len, int prot, int flags, int fd, uint64_t off) {
    len = (len + 4095) & ~4095ull;
    if (!len || len > GUEST_HI - GUEST_LO) return -ENOMEM;
    uint32_t g = (uint32_t)addr;
    if (flags & (MAP_FIXED | MAP_FIXED_NOREPLACE)) {
        if (g & 4095) return -EINVAL;
        if (!inside(g, len)) return -ENOMEM;
        if ((flags & MAP_FIXED_NOREPLACE) && any(page_bits, g, len)) return -EEXIST;
    } else if (!addr || (g & 4095) || !inside(g, len) || any(page_bits, g, len)) {
        g = free_run(len);
        if (!g) return -ENOMEM;
    }
    forget(g, len);
    void *p = mmap((void *)(base + g), len, prot & ~PROT_EXEC, (flags & ~MAP_FIXED_NOREPLACE) | MAP_FIXED, fd, (off_t)off);
    if (p == MAP_FAILED) return -errno;
    mark(page_bits, g, len, true);
    if (prot & PROT_EXEC) mark(exec_bits, g, len, true);
    return (long)g;
}
static long guest_mprotect(uint64_t addr, uint64_t len, int prot) {
    uint32_t g = (uint32_t)addr;
    len = (len + 4095) & ~4095ull;
    if ((g & 4095) || !inside(g, len)) return -ENOMEM;
    if (mprotect((void *)(base + g), len, prot & ~PROT_EXEC)) return -errno;
    if (prot & PROT_EXEC) mark(exec_bits, g, len, true);
    else forget(g, len);
    return 0;
}
static long guest_munmap(uint64_t addr, uint64_t len) {
    uint32_t g = (uint32_t)addr;
    len = (len + 4095) & ~4095ull;
    if ((g & 4095) || !inside(g, len)) return -EINVAL;
    vacate(g, len);
    return 0;
}
static long guest_mremap(uint64_t addr, uint64_t old, uint64_t new, int flags) {
    uint32_t g = (uint32_t)addr;
    old = (old + 4095) & ~4095ull;
    new = (new + 4095) & ~4095ull;
    if ((g & 4095) || !inside(g, old) || !new || (flags & MREMAP_FIXED)) return -EINVAL;
    if (new == old) return (long)g;
    if (new < old) { vacate((uint32_t)(g + new), old - new); return (long)g; }
    if (!(flags & MREMAP_MAYMOVE)) return -ENOMEM;
    uint32_t to = free_run(new);
    if (!to) return -ENOMEM;
    bool x = any(exec_bits, g, old);
    if (mremap((void *)(base + g), old, new, MREMAP_MAYMOVE | MREMAP_FIXED, (void *)(base + to)) == MAP_FAILED) return -errno;
    mmap((void *)(base + g), old, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_FIXED | MAP_NORESERVE, -1, 0);
    forget(g, old);
    mark(page_bits, g, old, false);
    mark(page_bits, to, new, true);
    if (x) mark(exec_bits, to, new, true);
    return (long)to;
}

// A pointer the guest handed over, as the place in the sandbox it stands for; 0 stays no pointer.
static void *P(uint64_t v) { return v ? (void *)(base + (uint32_t)v) : 0; }
// The same for len bytes: no place when they would run past the sandbox's end.
static void *span(uint64_t v, uint64_t len) { return v && (uint64_t)(uint32_t)v + len <= (1ull << 32) ? (void *)(base + (uint32_t)v) : 0; }
static long R(long r) { return r == -1 ? -errno : r; }

static char guest_program[4096];
static uint32_t program_bias, loader_bias;
static uint32_t brk_at;
static struct { uint64_t handler, flags, mask; } actions[65];

// Where the time goes, by samples of the program counter: a count for each word of the cache,
// and one for everything outside it (this program's own code and the kernel's on its behalf).
static uint32_t *hits;
static uint64_t hits_outside, hits_all;
static void sampled(int sig, siginfo_t *info, void *uc_) {
    (void)sig; (void)info;
    uint64_t pc = ((ucontext_t *)uc_)->uc_mcontext.pc;
    hits_all++;
    if (pc >= base + CACHE_AT && pc < base + CACHE_AT + CACHE_SIZE) hits[(pc - base - CACHE_AT) / 4]++;
    else hits_outside++;
}
struct hot { uint32_t g; uint64_t count; uint32_t words; };
static int hotter(const void *a, const void *b) { return ((const struct hot *)a)->count < ((const struct hot *)b)->count ? 1 : -1; }
static void profile(void) {
    struct itimerval off = {0};
    setitimer(ITIMER_PROF, &off, 0);
    // Each sample goes to the guest instruction its word was translated from.
    struct hot *by = calloc(used + 1, sizeof *by);
    uint32_t nby = 0, g = 0;
    uint64_t in_cache = 0, by_reg[32] = {0}, homed = 0, jumps = 0, second_way = 0, plain_ = 0, by_len[4] = {0};
    for (uint32_t i = 0; i < used; i++) {
        if (origin[i]) { g = origin[i]; by[nby++] = (struct hot){g, 0, 0}; }
        if (!nby) continue;
        by[nby - 1].count += hits[i];
        by[nby - 1].words++;
    }
    for (uint32_t i = 0; i < nby; i++) {
        if (!by[i].count) continue;
        in_cache += by[i].count;
        uint32_t at_ = by[i].g & ~3u;
        if (at_ < GUEST_LO || at_ >= GUEST_HI) continue;
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(*(uint32_t *)(base + at_), &d);
        bool any_home = false;
        for (int r = 0; r < 31; r++) if (names(&d, r)) { by_reg[r] += by[i].count; if (has_home(r)) any_home = true; }
        bool jump = d.mnem == DA64I_BR || d.mnem == DA64I_BLR || (d.mnem == DA64I_RET && (*(uint32_t *)(base + at_) >> 5 & 31) != LR);
        if (any_home) homed += by[i].count; else if (jump) jumps += by[i].count; else plain_ += by[i].count;
        if (by[i].g & 1) second_way += by[i].count;
        by_len[by[i].words == 1 ? 0 : by[i].words <= 3 ? 1 : by[i].words <= 8 ? 2 : 3] += by[i].count;
    }
    double all = (double)(hits_all ? hits_all : 1), c = (double)(in_cache ? in_cache : 1);
    fprintf(stderr, "[profile] %llu samples: %.1f%% outside translated code, %.1f%% in it\n", (unsigned long long)hits_all, 100.0 * (double)hits_outside / all, 100.0 * (double)in_cache / all);
    fprintf(stderr, "[profile] of the time in translated code: %.1f%% in instructions that name a kept register, %.1f%% in jumps through a register, %.1f%% in the rest; %.1f%% in code translated the second way\n",
            100.0 * (double)homed / c, 100.0 * (double)jumps / c, 100.0 * (double)plain_ / c, 100.0 * (double)second_way / c);
    fprintf(stderr, "[profile] by what one guest instruction became: 1 word %.1f%%, 2-3 words %.1f%%, 4-8 words %.1f%%, more %.1f%%\n",
            100.0 * (double)by_len[0] / c, 100.0 * (double)by_len[1] / c, 100.0 * (double)by_len[2] / c, 100.0 * (double)by_len[3] / c);
    fprintf(stderr, "[profile] share of the time in instructions that name each register:");
    for (int r = 0; r < 31; r++) fprintf(stderr, " x%d %.1f%%", r, 100.0 * (double)by_reg[r] / c);
    fprintf(stderr, "\n");
    qsort(by, nby, sizeof *by, hotter);
    for (uint32_t i = 0; i < 30 && i < nby && by[i].count; i++) {
        uint32_t at_ = by[i].g & ~3u, w = *(uint32_t *)(base + at_);
        struct Da64Inst d;
        char t[128];
        da64_decode(w, &d);
        da64_format(&d, t);
        fprintf(stderr, "[profile] %5.2f%%  %#x  %-44s -> %u words%s\n", 100.0 * (double)by[i].count / c, at_, t, by[i].words, by[i].g & 1 ? " (second way)" : "");
    }
}

static bool profiling;
static void ended(int code) {
    if (profiling) profile();
    if (stats) {
        fprintf(stderr, "[run] %.1f ms in all; translated %llu guest instructions into %llu (%.0f%% longer), %u words of cache; asked the runtime %llu times for a branch's target, %llu times for a jump through a register; the form that keeps x30 in memory entered at %llu places; registers lent in %llu blocks; %llu system calls\n",
                (now() - began) * 1e3, (unsigned long long)translated_in, (unsigned long long)translated_out,
                translated_in ? 100.0 * (double)(translated_out - translated_in) / (double)translated_in : 0.0, used,
                (unsigned long long)misses_direct, (unsigned long long)misses_indirect, (unsigned long long)data_entries, (unsigned long long)lendings, (unsigned long long)calls_made);
    }
    exit(code);
}

static void system_call(struct ctx *c) {
    uint64_t *a = c->g, n = c->g[8];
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
        r = inside((uint32_t)a[0], len) && !((uint32_t)a[0] & 4095) && (a[2] == MADV_DONTNEED || a[2] == MADV_FREE || a[2] == MADV_NORMAL || a[2] == MADV_WILLNEED)
                ? R(syscall(n, P(a[0]), len, a[2])) : 0;
        break;
    }
    case SYS_msync: r = inside((uint32_t)a[0], a[1]) ? R(syscall(n, P(a[0]), a[1], a[2])) : -ENOMEM; break;
    case SYS_wait4: r = -ECHILD; break;
    case SYS_clone: case SYS_clone3: case SYS_execve: case SYS_rseq: case SYS_membarrier:
        r = -ENOSYS; break;
    default:
        calls_unknown++;
        fprintf(stderr, "[run] system call %llu is not handled: the guest is told so\n", (unsigned long long)n);
        r = -ENOSYS;
    }
    if (trace) fprintf(stderr, "[run] call %llu(%#llx, %#llx, %#llx, %#llx) = %ld\n", (unsigned long long)n, (unsigned long long)a[0], (unsigned long long)a[1], (unsigned long long)a[2], (unsigned long long)a[3], r);
    a[0] = (uint64_t)r;
}

// An executable or its loader, placed in the guest's memory as the kernel would place it.
struct placed { uint32_t bias, entry, phdr, end; int phnum; char loader[256]; };
static struct placed place(const char *path) {
    struct placed p = {0};
    int fd = open(path, O_RDONLY);
    Elf64_Ehdr eh;
    if (fd < 0 || pread(fd, &eh, sizeof eh, 0) != sizeof eh || memcmp(eh.e_ident, "\177ELF", 4) || eh.e_machine != 183) {
        fprintf(stderr, "run: %s is not an arm64 ELF file that can be read\n", path);
        exit(127);
    }
    Elf64_Phdr ph[64];
    if (eh.e_phnum > 64 || pread(fd, ph, sizeof ph[0] * eh.e_phnum, (off_t)eh.e_phoff) != (ssize_t)(sizeof ph[0] * eh.e_phnum)) { fprintf(stderr, "run: %s has headers this cannot read\n", path); exit(127); }
    uint64_t lo = ~0ull, hi = 0;
    for (int i = 0; i < eh.e_phnum; i++) if (ph[i].p_type == 1) {
        if (ph[i].p_vaddr < lo) lo = ph[i].p_vaddr & ~4095ull;
        if (ph[i].p_vaddr + ph[i].p_memsz > hi) hi = (ph[i].p_vaddr + ph[i].p_memsz + 4095) & ~4095ull;
    }
    if (eh.e_type == 3) {
        uint32_t at_ = free_run(hi - lo + 0x10000);
        if (!at_) { fprintf(stderr, "run: no room for %s\n", path); exit(127); }
        p.bias = (uint32_t)(at_ - lo);
    } else if (!inside(lo, hi - lo)) { fprintf(stderr, "run: %s wants addresses outside the guest's memory\n", path); exit(127); }
    for (int i = 0; i < eh.e_phnum; i++) {
        if (ph[i].p_type == 3) pread(fd, p.loader, ph[i].p_filesz < 255 ? ph[i].p_filesz : 255, (off_t)ph[i].p_offset);
        if (ph[i].p_type == 6) p.phdr = p.bias + (uint32_t)ph[i].p_vaddr;
        if (ph[i].p_type != 1) continue;
        uint64_t from = ph[i].p_vaddr & ~4095ull, lead = ph[i].p_vaddr - from;
        uint64_t in_file = (lead + ph[i].p_filesz + 4095) & ~4095ull, in_all = (lead + ph[i].p_memsz + 4095) & ~4095ull;
        int prot = (ph[i].p_flags & 4 ? PROT_READ : 0) | (ph[i].p_flags & 2 ? PROT_WRITE : 0) | (ph[i].p_flags & 1 ? PROT_EXEC : 0);
        uint32_t g = p.bias + (uint32_t)from;
        if (in_file && guest_mmap(g, in_file, prot, MAP_PRIVATE | MAP_FIXED, fd, ph[i].p_offset - lead) < 0) { fprintf(stderr, "run: cannot place %s\n", path); exit(127); }
        if (ph[i].p_memsz > ph[i].p_filesz) {
            // What the file does not hold is zeros: the rest of its last page, then pages of their own.
            uint64_t end_of_file = lead + ph[i].p_filesz;
            if (prot & PROT_WRITE) memset((void *)(base + g + end_of_file), 0, in_file - end_of_file);
            if (in_all > in_file && guest_mmap(g + in_file, in_all - in_file, prot, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0) < 0) { fprintf(stderr, "run: cannot place %s\n", path); exit(127); }
        }
        if (!p.phdr && eh.e_phoff >= ph[i].p_offset && eh.e_phoff < ph[i].p_offset + ph[i].p_filesz) p.phdr = p.bias + (uint32_t)(ph[i].p_vaddr + eh.e_phoff - ph[i].p_offset);
    }
    close(fd);
    p.entry = p.bias + (uint32_t)eh.e_entry;
    p.end = p.bias + (uint32_t)hi;
    p.phnum = eh.e_phnum;
    return p;
}

// What went wrong when the processor refuses something the guest's code did: where in
// the guest it was, by the instruction the translated code came from.
static void refused(int sig, siginfo_t *info, void *uc_) {
    ucontext_t *uc = uc_;
    uint64_t pc = uc->uc_mcontext.pc;
    fprintf(stderr, "[run] signal %d at host pc %#llx, address %#llx", sig, (unsigned long long)pc, (unsigned long long)(uint64_t)info->si_addr);
    if (pc >= base + CACHE_AT && pc < base + CACHE_AT + CACHE_SIZE) {
        uint32_t word = (uint32_t)(pc - base - CACHE_AT) / 4, back = word;
        while (back && !origin[back]) back--;
        uint32_t g = origin[back];
        fprintf(stderr, " (offset %#llx in the sandbox); in the translation of the guest's %#x", (unsigned long long)((uint64_t)info->si_addr - base), g);
        if (g >= GUEST_LO && g < GUEST_HI) {
            struct Da64Inst d;
            char t[128];
            uint32_t w = *(uint32_t *)(base + g);
            da64_decode(w, &d);
            da64_format(&d, t);
            fprintf(stderr, ": %08x %s", w, t);
        }
    }
    fprintf(stderr, "\n");
    for (int i = 0; i < 31; i++) fprintf(stderr, "  x%-2d %016llx%s", i, (unsigned long long)uc->uc_mcontext.regs[i], i % 4 == 3 ? "\n" : "");
    fprintf(stderr, "  sp  %016llx\n", (unsigned long long)uc->uc_mcontext.sp);
    // Who called: the frames the guest's code keeps, each return address taken back to the guest's.
    uint64_t link = uc->uc_mcontext.regs[30], frame = uc->uc_mcontext.regs[29];
    for (int depth = 0; depth < 16; depth++) {
        if (link >= base + CACHE_AT && link < base + CACHE_AT + CACHE_SIZE) {
            uint32_t back = (uint32_t)(link - base - CACHE_AT) / 4;
            while (back && !origin[back]) back--;
            fprintf(stderr, "  called from the guest's %#x\n", origin[back] & ~3u);
        } else fprintf(stderr, "  called from %#llx\n", (unsigned long long)link);
        uint32_t f = (uint32_t)frame;
        if (f < GUEST_LO || f >= GUEST_HI - 16 || !taken(f)) break;
        link = ((uint64_t *)(base + f))[1];
        frame = ((uint64_t *)(base + f))[0];
    }
    // And every word on the guest's stack that is a place in translated code, nearest first.
    uint32_t top_ = (uint32_t)uc->uc_mcontext.sp;
    fprintf(stderr, "  return addresses on the stack, as the guest's:");
    for (uint32_t a = top_, found = 0; a >= GUEST_LO && a < GUEST_HI - 8 && taken(a) && found < 24 && a < top_ + 0x4000; a += 8) {
        uint64_t v = *(uint64_t *)(base + a);
        if (v < base + CACHE_AT || v >= base + CACHE_AT + CACHE_SIZE) continue;
        uint32_t back = (uint32_t)(v - base - CACHE_AT) / 4;
        while (back && !origin[back]) back--;
        fprintf(stderr, " %#x", origin[back] & ~3u);
        found++;
    }
    fprintf(stderr, "\n");
    fprintf(stderr, "  loaded: the program at %#x, its loader at %#x\n", program_bias, loader_bias);
    _exit(139);
}

extern char **environ;
int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: run <program> [arguments]\n"); return 2; }
    began = now();
    trace = getenv("RUN_TRACE") != 0;
    stats = getenv("RUN_STATS") != 0;
    lend_nothing = getenv("RUN_LEND_NOTHING") != 0;
    const uint64_t G = 1ull << 32;
    char *all = mmap(NULL, 3 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
    if (all == MAP_FAILED) { perror("run: the sandbox"); return 2; }
    base = ((uint64_t)all + 2 * G - 1) & ~(G - 1);
    uint64_t *table = mmap((void *)base, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    table[0] = (uint64_t)rt_direct; table[1] = (uint64_t)rt_indirect; table[2] = (uint64_t)rt_svc; table[3] = (uint64_t)rt_exit;
    mprotect(table, 0x10000, PROT_READ);
    uint64_t *block = mmap((void *)(base + BLOCK_AT), 0x20000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    mmap((void *)(base + SHADOW), 0x40000000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED | MAP_NORESERVE, -1, 0);
    mmap((void *)(base + SHADOW_DATA), 0x40000000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED | MAP_NORESERVE, -1, 0);
    // The cache is one piece of memory seen twice: written from outside the sandbox, run inside it.
    int fd = memfd_create("cache", 0);
    if (fd < 0 || ftruncate(fd, CACHE_SIZE)) { perror("run: the cache"); return 2; }
    cache = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (cache == MAP_FAILED || mmap((void *)(base + CACHE_AT), CACHE_SIZE, PROT_READ | PROT_EXEC, MAP_SHARED | MAP_FIXED, fd, 0) == MAP_FAILED) { perror("run: the cache"); return 2; }
    close(fd);
    is_writable = true;
    stubs = mmap(NULL, (size_t)STUBS_MOST * sizeof *stubs, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
    stub_at = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
    origin = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
    exec_bits = calloc(1, 1 << 17);
    page_bits = calloc(1, 1 << 17);

    if (getenv("RUN_PROFILE")) {
        profiling = true;
        hits = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
        struct sigaction sp_ = {.sa_sigaction = sampled, .sa_flags = SA_SIGINFO | SA_RESTART};
        sigaction(SIGPROF, &sp_, 0);
        struct itimerval every = {{0, 250}, {0, 250}};
        setitimer(ITIMER_PROF, &every, 0);
    }
    struct sigaction sa = {.sa_sigaction = refused, .sa_flags = SA_SIGINFO};
    sigaction(SIGSEGV, &sa, 0); sigaction(SIGBUS, &sa, 0); sigaction(SIGILL, &sa, 0); sigaction(SIGTRAP, &sa, 0); sigaction(SIGQUIT, &sa, 0);

    // The stack first, at the top; then the program, and its loader when it names one.
    uint32_t stack_lo = GUEST_HI - STACK_SIZE;
    if (guest_mmap(stack_lo, STACK_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0) < 0) { perror("run: the stack"); return 2; }
    if (!realpath(argv[1], guest_program)) snprintf(guest_program, sizeof guest_program, "%s", argv[1]);
    struct placed prog = place(argv[1]), loader = {0};
    brk_at = prog.end;
    if (prog.loader[0]) loader = place(prog.loader);
    program_bias = prog.bias;
    loader_bias = loader.bias;

    // The stack as a new program finds it: the strings, then the vectors that point at them.
    uint8_t *top = (uint8_t *)(base + GUEST_HI);
    // What the guest is handed are its own addresses: places in the sandbox, without its base.
    #define PUT(s) (top -= strlen(s) + 1, strcpy((char *)top, (s)), (uint64_t)top - base)
    int envc = 0;
    while (environ[envc]) envc++;
    uint64_t *args = calloc((size_t)argc + envc + 4, sizeof *args), *envs = args + argc + 1;
    for (int i = 1; i < argc; i++) args[i - 1] = PUT(argv[i]);
    int kept_env = 0;
    for (int i = 0; i < envc; i++) if (strncmp(environ[i], "RUN_", 4)) envs[kept_env++] = PUT(environ[i]);
    uint64_t platform = PUT("aarch64"), execfn = PUT(guest_program);
    top -= 16;
    if (getrandom(top, 16, 0) != 16) memset(top, 0x5a, 16);
    uint64_t random = (uint64_t)top - base;
    // What the guest is told the processor can do: floating point, vectors, CRC32 and the
    // atomic instructions. The AES and SHA instructions are left out: the verifier's table
    // does not hold them yet, so code that used them would be refused.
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

    used = 16;
    context.thread = (uint64_t)block;
    context.base = base;
    context.sp = (uint64_t)sp;
    uint32_t to = translate(prog.loader[0] ? loader.entry : prog.entry, 0);
    executable();
    context.resume = base + to;
    jit_enter(&context);
    fprintf(stderr, "run: the guest came back without ending\n");
    return 2;
}
