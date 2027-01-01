// SPDX-License-Identifier: Apache-2.0
// See ncpu.h. The translator is core.c; this file is the sandbox around it: where
// things are, how the guest's pages come to be in it, and how translated code is
// entered and left.
#define _GNU_SOURCE
#define LAYOUT_GIVEN
#define IN_TEXT_GIVEN
#define CACHE_VIEWS_GIVEN
#define SLOT_GIVEN
#define GIVES_UP
#define UPPER_HALF_IS_NOT_CODE
// Offsets from the sandbox's base. The first 4 KiB are the runtime's (the verifier has
// calls of the runtime go through words at the base). The rest of the first GiB is the
// guest's. The word that says where a guest instruction's translation is lies 1 GiB
// above the instruction, or 2 GiB above for code translated the second way: the guest
// can read those words and not write them. The translations are in the fourth GiB, and
// so is the thread's block.
#define GUEST_LO 0x1000u
#define GUEST_HI 0x40000000u
#define SHADOW 0x40000000u
#define SHADOW_DATA 0x80000000u
#define CACHE_AT 0xC0000000u
#define CACHE_SIZE 0x10000000u
#define BLOCK_AT 0xE0000000u
#define EOR_SHADOW 0x52020000u
#define EOR_SHADOW_DATA 0x52010000u
#define STUBS_MOST (1u << 23)
#define SWAP_REGISTERS
#define TMP_REGISTER 13

#include <stdint.h>
#include <stdbool.h>
#include "ncpu.h"

struct ctx;
struct lending;
static uint8_t *tables;
static uint32_t nothing_there;
static uint32_t *slot_in(uint32_t g, int mode) {
    if (g >= GUEST_HI) { nothing_there = 0; return &nothing_there; }
    return (uint32_t *)(tables + (mode ? 0x40000000u : 0) + g);
}
static bool present(uint32_t g);
static bool in_text(uint32_t g) { return !(g & 3) && g >= GUEST_LO && g < GUEST_HI && present(g); }
static uint32_t *origin, *lent_at;
#define NOTE_ORIGIN(word, g) (origin[word] = (g) | (uint32_t)mode)
#define NOTE_LENT(word, which) (lent_at[word] = (which))
#define NOTE_WAY_OUT(word, from) (origin[word] = (from), lent_at[word] = 0)
#define NOTE_NOTHING(word) (origin[word] = 0, lent_at[word] = 0)
static void writable(void);
static void executable(void);
static void patched(uint32_t word);
#define PATCHED(word) patched(word)
static uint64_t leaves(struct ctx *c, int kind, uint32_t target, int mode);
#define LEAVES(c, kind, target, mode) leaves(c, kind, target, mode)
static uint64_t signalled(struct ctx *c);
#define SIGNALLED(c) signalled(c)
static uint32_t keep_lending(struct lending *l);
#define LENDING_KEPT(l) keep_lending(l)

#include "core.c"

#include <errno.h>
#include <signal.h>
#include <ucontext.h>
#include <unistd.h>

void rt_signal(void);

enum { NOT_SIGNALLED, RAN_TO_AN_ADDRESS, CANNOT_GO_ON };

struct ncpu {
    uint64_t base;
    void *all;
    int memory_fd;
    ncpu_where where;
    void *arg;
    // Which of the guest's 64 KiB pages are in the sandbox now, and which hold code that was translated.
    uint8_t here[2048], translated[2048];
    uint64_t *block;
    struct ctx ctx;
    // The translations: the cache and the tables, each seen twice (as the guest runs or reads
    // them, and as this program writes them), and what is kept about each word of the cache.
    uint32_t *cache_rw, used, flushed, nstubs;
    uint8_t *tables_rw;
    struct stub *stubs;
    uint32_t *stub_at, *origin, *lent_at;
    struct lending *lendings;
    uint32_t nlendings, lendings_room;
    // Places the guest was left at while x30's value was in memory: entered that way again.
    uint32_t second_way[4096];
    // How translated code was last left, and what a signal's handler found.
    int left_kind, left_mode;
    uint32_t left_pc;
    int signal_kind, signal_mode;
    uint32_t signal_pc, signal_lent;
    uint64_t signal_address, stopped_at;
};

// The address space that is being translated for or run. One at a time.
static struct ncpu *now;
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

static void taken_up(struct ncpu *cpu) {
    now = cpu;
    base = cpu->base;
    cache = cpu->cache_rw;
    tables = cpu->tables_rw;
    used = cpu->used;
    flushed = cpu->flushed;
    stubs = cpu->stubs;
    nstubs = cpu->nstubs;
    stub_at = cpu->stub_at;
    origin = cpu->origin;
    lent_at = cpu->lent_at;
}
static void put_down(struct ncpu *cpu) {
    cpu->used = used;
    cpu->flushed = flushed;
    cpu->nstubs = nstubs;
}

// The guest's page that holds g, mapped from the memory file if it has anything behind
// it. This runs in a signal's handler too: it asks where, and maps.
static bool brought(struct ncpu *cpu, uint32_t g) {
    uint32_t page = g & ~0xffffu, skip = page ? 0 : 4096;
    uint64_t offset;
    if (g < GUEST_LO || g >= GUEST_HI || !cpu->where(cpu->arg, page, &offset)) return false;
    if (mmap((void *)(cpu->base + page + skip), 65536 - skip, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, cpu->memory_fd, (off_t)(offset + skip)) == MAP_FAILED) return false;
    cpu->here[page >> 19] |= (uint8_t)(1 << (page >> 16 & 7));
    return true;
}
static bool present(uint32_t g) {
    if (now->here[g >> 19] >> (g >> 16 & 7) & 1) {
        now->translated[g >> 19] |= (uint8_t)(1 << (g >> 16 & 7));
        return true;
    }
    if (!brought(now, g)) return false;
    now->translated[g >> 19] |= (uint8_t)(1 << (g >> 16 & 7));
    return true;
}

static uint32_t keep_lending(struct lending *l) {
    struct ncpu *cpu = now;
    if (cpu->nlendings == cpu->lendings_room) {
        cpu->lendings_room = cpu->lendings_room ? cpu->lendings_room * 2 : 256;
        cpu->lendings = realloc(cpu->lendings, cpu->lendings_room * sizeof *cpu->lendings);
    }
    cpu->lendings[cpu->nlendings] = *l;
    return ++cpu->nlendings;
}

static int host_of(int r) {
    for (int i = 0; i < 3; i++) {
        if (r == swap_hot[i]) return swap_cold[i];
        if (r == swap_cold[i]) return swap_hot[i];
    }
    return r;
}

static uint64_t leaves(struct ctx *c, int kind, uint32_t target, int mode) {
    (void)c;
    now->left_kind = kind;
    now->left_pc = target;
    now->left_mode = mode;
    return 0;
}

// Translated code was sent out by a signal's handler.
static uint64_t signalled(struct ctx *c) {
    struct ncpu *cpu = now;
    int kind = cpu->signal_kind;
    cpu->signal_kind = NOT_SIGNALLED;
    if (kind == RAN_TO_AN_ADDRESS) {
        // It jumped or returned to a guest address: what the kernel or an instruction run for
        // it left in x30, or code not translated yet reached through a register nobody looked up.
        uint32_t to = translate(cpu->signal_pc, 0);
        if (!to) return leaves(c, TO_ELSEWHERE, cpu->signal_pc, 0);
        executable();
        c->resume = base + to;
        return 1;
    }
    // An instruction could not finish. What its block was lent goes back, and the
    // instruction is someone else's to run from the start.
    cpu->stopped_at = cpu->signal_address;
    if (cpu->signal_lent) {
        struct lending *l = &cpu->lendings[cpu->signal_lent - 1];
        for (int i = 0; i < l->n; i++) {
            cpu->block[home_of(l->h[i]) / 8] = c->g[l->f[i]];
            c->g[l->f[i]] = cpu->block[(SPILL + 8 * i) / 8];
        }
    }
    return leaves(c, TO_ELSEWHERE, cpu->signal_pc, cpu->signal_mode);
}

// An instruction that cannot finish has, on its way there, moved the stack pointer or
// saved below it the registers it borrowed. The words of its translation that ran say
// which, and all of it is put back: the guest's registers are then what they were before
// the instruction, which is someone else's to run from its start.
static void undone(struct ncpu *cpu, ucontext_t *uc, uint32_t from, uint32_t to) {
    int64_t moved = 0, slot[32];
    bool saved[32] = {false};
    for (uint32_t i = from; i < to; i++) {
        uint32_t w = cpu->cache_rw[i];
        if ((w >> 5 & 31) != 31) continue;
        int t = w & 31, t2 = w >> 10 & 31;
        int64_t pair = (int64_t)(((int32_t)(w >> 15 & 0x7f) ^ 0x40) - 0x40) * 8;
        int64_t one = ((int32_t)(w >> 12 & 0x1ff) ^ 0x100) - 0x100;
        uint32_t two = w & 0xffc00000u, single = w & 0xffe00c00u;
        if (two == 0xa9800000u) { moved += pair; saved[t] = saved[t2] = true; slot[t] = moved; slot[t2] = moved + 8; }
        else if (two == 0xa9000000u) { saved[t] = saved[t2] = true; slot[t] = moved + pair; slot[t2] = moved + pair + 8; }
        else if (single == 0xf8000c00u) { moved += one; saved[t] = true; slot[t] = moved; }
        else if (two == 0xf9000000u) { saved[t] = true; slot[t] = moved + (int64_t)(w >> 10 & 0xfff) * 8; }
        else if (two == 0xa8c00000u) { saved[t] = saved[t2] = false; moved += pair; }
        else if (two == 0xa9400000u) saved[t] = saved[t2] = false;
        else if (single == 0xf8400400u) { saved[t] = false; moved += one; }
        else if (two == 0xf9400000u) saved[t] = false;
    }
    uint64_t was = uc->uc_mcontext.sp - (uint64_t)moved;
    for (int r = 0; r < 31; r++) {
        uint64_t at = was + (uint64_t)slot[r];
        if (saved[r] && at >= cpu->base + GUEST_LO && at - cpu->base <= GUEST_HI - 8) uc->uc_mcontext.regs[r] = *(uint64_t *)at;
    }
    uc->uc_mcontext.sp = was;
}

static struct sigaction before_us[32];
static void on_signal(int sig, siginfo_t *info, void *uc_) {
    ucontext_t *uc = uc_;
    struct ncpu *cpu = now;
    uint64_t pc = uc->uc_mcontext.pc, address = (uint64_t)info->si_addr;
    if (cpu && pc >= cpu->base && pc - cpu->base < (1ull << 32)) {
        uint64_t in = pc - cpu->base;
        if (in >= CACHE_AT && in < CACHE_AT + CACHE_SIZE) {
            // A page of the guest's that is not in the sandbox yet: brought, and the instruction runs again.
            if ((sig == SIGSEGV || sig == SIGBUS) && address >= cpu->base && address - cpu->base < GUEST_HI && brought(cpu, (uint32_t)(address - cpu->base))) return;
            uint32_t word = (uint32_t)(in - CACHE_AT) / 4, back = word;
            while (back && !cpu->origin[back]) back--;
            cpu->signal_kind = CANNOT_GO_ON;
            cpu->signal_pc = cpu->origin[back] & ~3u;
            cpu->signal_mode = cpu->origin[back] & 1;
            cpu->signal_lent = cpu->lent_at[back];
            cpu->signal_address = sig == SIGSEGV || sig == SIGBUS ? address : 0;
            undone(cpu, uc, back, word);
        } else {
            cpu->signal_kind = RAN_TO_AN_ADDRESS;
            cpu->signal_pc = (uint32_t)in;
        }
        uc->uc_mcontext.pc = (uint64_t)rt_signal;
        return;
    }
    // Not ours: whoever handled this signal before does.
    struct sigaction *old = &before_us[sig];
    if (old->sa_flags & SA_SIGINFO) { old->sa_sigaction(sig, info, uc_); return; }
    if (old->sa_handler == SIG_IGN) return;
    if (old->sa_handler != SIG_DFL) { old->sa_handler(sig); return; }
    signal(sig, SIG_DFL);
    raise(sig);
}

static bool handlers_set;
static __thread bool stack_set;
static void ready_for_signals(void) {
    if (!stack_set) {
        // The handler runs on a stack of its own: the guest's may be anything. One the
        // thread already has, as a program that handles its own faults gives it, will do.
        stack_t has;
        if (sigaltstack(0, &has) || (has.ss_flags & SS_DISABLE) || has.ss_size < 65536) {
            stack_t ss = {.ss_sp = mmap(NULL, 1 << 20, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0), .ss_size = 1 << 20};
            if (ss.ss_sp != MAP_FAILED) sigaltstack(&ss, 0);
        }
        stack_set = true;
    }
    if (handlers_set) return;
    handlers_set = true;
    static const int which[] = {SIGSEGV, SIGBUS, SIGILL, SIGTRAP};
    for (unsigned i = 0; i < sizeof which / sizeof which[0]; i++) {
        struct sigaction sa = {.sa_sigaction = on_signal, .sa_flags = SA_SIGINFO | SA_ONSTACK | SA_NODEFER};
        sigemptyset(&sa.sa_mask);
        sigaction(which[i], &sa, &before_us[which[i]]);
    }
}

int ncpu_available(void) { return sysconf(_SC_PAGESIZE) <= 65536; }

struct ncpu *ncpu_open(int memory_fd, ncpu_where where, void *arg) {
    const uint64_t G = 1ull << 32;
    struct ncpu *cpu = calloc(1, sizeof *cpu);
    if (!cpu) return 0;
    cpu->memory_fd = memory_fd;
    cpu->where = where;
    cpu->arg = arg;
    // 4 GiB at an address whose low half is zeros, with room that nothing is in on both sides.
    cpu->all = mmap(NULL, 3 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
    if (cpu->all == MAP_FAILED) { free(cpu); return 0; }
    cpu->base = ((uint64_t)cpu->all + (1 << 20) + G - 1) & ~(G - 1);
    uint64_t *table = mmap((void *)cpu->base, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    int tables_fd = memfd_create("ncpu-tables", 0), cache_fd = memfd_create("ncpu-cache", 0);
    bool ok = table != MAP_FAILED && tables_fd >= 0 && cache_fd >= 0 && !ftruncate(tables_fd, 2 * (off_t)GUEST_HI) && !ftruncate(cache_fd, CACHE_SIZE);
    if (ok) {
        table[0] = (uint64_t)rt_direct; table[1] = (uint64_t)rt_indirect; table[2] = (uint64_t)rt_svc; table[3] = (uint64_t)rt_exit;
        mprotect(table, 4096, PROT_READ);
        cpu->tables_rw = mmap(NULL, 2 * (size_t)GUEST_HI, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_NORESERVE, tables_fd, 0);
        cpu->cache_rw = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, cache_fd, 0);
        cpu->block = mmap((void *)(cpu->base + BLOCK_AT), 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
        cpu->stubs = mmap(NULL, (size_t)STUBS_MOST * sizeof *cpu->stubs, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
        cpu->stub_at = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
        cpu->origin = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
        cpu->lent_at = mmap(NULL, CACHE_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
        ok = cpu->tables_rw != MAP_FAILED && cpu->cache_rw != MAP_FAILED && cpu->block != MAP_FAILED && cpu->stubs != MAP_FAILED && cpu->stub_at != MAP_FAILED && cpu->origin != MAP_FAILED && cpu->lent_at != MAP_FAILED
            && mmap((void *)(cpu->base + SHADOW), GUEST_HI, PROT_READ, MAP_SHARED | MAP_FIXED | MAP_NORESERVE, tables_fd, 0) != MAP_FAILED
            && mmap((void *)(cpu->base + SHADOW_DATA), GUEST_HI, PROT_READ, MAP_SHARED | MAP_FIXED | MAP_NORESERVE, tables_fd, GUEST_HI) != MAP_FAILED
            && mmap((void *)(cpu->base + CACHE_AT), CACHE_SIZE, PROT_READ | PROT_EXEC, MAP_SHARED | MAP_FIXED, cache_fd, 0) != MAP_FAILED;
    }
    if (tables_fd >= 0) close(tables_fd);
    if (cache_fd >= 0) close(cache_fd);
    if (!ok) { ncpu_close(cpu); return 0; }
    cpu->used = 16;
    cpu->ctx.thread = (uint64_t)cpu->block;
    cpu->ctx.base = cpu->base;
    return cpu;
}

void ncpu_close(struct ncpu *cpu) {
    const uint64_t G = 1ull << 32;
    if (!cpu) return;
    if (now == cpu) now = 0;
    if (cpu->all && cpu->all != MAP_FAILED) munmap(cpu->all, 3 * G);
    if (cpu->tables_rw && cpu->tables_rw != MAP_FAILED) munmap(cpu->tables_rw, 2 * (size_t)GUEST_HI);
    if (cpu->cache_rw && cpu->cache_rw != MAP_FAILED) munmap(cpu->cache_rw, CACHE_SIZE);
    if (cpu->stubs && (void *)cpu->stubs != MAP_FAILED) munmap(cpu->stubs, (size_t)STUBS_MOST * sizeof *cpu->stubs);
    if (cpu->stub_at && (void *)cpu->stub_at != MAP_FAILED) munmap(cpu->stub_at, CACHE_SIZE);
    if (cpu->origin && (void *)cpu->origin != MAP_FAILED) munmap(cpu->origin, CACHE_SIZE);
    if (cpu->lent_at && (void *)cpu->lent_at != MAP_FAILED) munmap(cpu->lent_at, CACHE_SIZE);
    free(cpu->lendings);
    free(cpu);
}

void ncpu_pages_changed(struct ncpu *cpu, uint32_t guest, uint64_t length) {
    uint64_t end = (uint64_t)guest + length;
    if (end > GUEST_HI) end = GUEST_HI;
    for (uint64_t page = guest & ~0xffffu; page < end; page += 65536) {
        if (!(cpu->here[page >> 19] >> (page >> 16 & 7) & 1)) continue;
        uint32_t skip = page ? 0 : 4096;
        mmap((void *)(cpu->base + page + skip), 65536 - skip, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_FIXED | MAP_NORESERVE, -1, 0);
        cpu->here[page >> 19] &= (uint8_t)~(1 << (page >> 16 & 7));
    }
}

void ncpu_code_changed(struct ncpu *cpu, uint32_t guest, uint64_t length) {
    uint64_t end = (uint64_t)guest + length;
    if (end > GUEST_HI) end = GUEST_HI;
    for (uint64_t page = guest & ~0xffffu; page < end; page += 65536) {
        if (!(cpu->translated[page >> 19] >> (page >> 16 & 7) & 1)) continue;
        // Nothing finds the old translations of this page by address any more. A branch that
        // was already joined to one still reaches it: code that changes under a running
        // program is not followed yet.
        uint64_t from = page < guest ? guest & ~3ull : page, to = page + 65536 < end ? page + 65536 : end;
        memset(cpu->tables_rw + from, 0, to - from);
        memset(cpu->tables_rw + GUEST_HI + from, 0, to - from);
        if (from == page && to == page + 65536) cpu->translated[page >> 19] &= (uint8_t)~(1 << (page >> 16 & 7));
    }
}

int64_t ncpu_stopped_at(struct ncpu *cpu) {
    uint64_t in = cpu->stopped_at - cpu->base;
    return cpu->stopped_at && in < (1ull << 32) ? (int64_t)in : -1;
}

void ncpu_counts(struct ncpu *cpu, uint64_t counts[8]) {
    counts[0] = translated_in; counts[1] = translated_out; counts[2] = cpu->used; counts[3] = misses_direct;
    counts[4] = misses_indirect; counts[5] = data_entries; counts[6] = lendings; counts[7] = cpu->nstubs;
}

static uint64_t fpcr(void) { uint64_t v; __asm__ volatile("mrs %0, fpcr" : "=r"(v)); return v; }
static uint64_t fpsr(void) { uint64_t v; __asm__ volatile("mrs %0, fpsr" : "=r"(v)); return v; }
static void set_fpcr(uint64_t v) { __asm__ volatile("msr fpcr, %0" : : "r"(v)); }
static void set_fpsr(uint64_t v) { __asm__ volatile("msr fpsr, %0" : : "r"(v)); }
static double seconds(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

int64_t ncpu_run(struct ncpu *cpu, uint64_t *r, int64_t budget) {
    ready_for_signals();
    taken_up(cpu);
    struct ctx *c = &cpu->ctx;
    uint64_t pc = r[NCPU_PC];
    cpu->stopped_at = 0;
    if (pc >> 32) return 0;
    // The way it was left at this place, if x30's value was in memory then.
    uint32_t key = ((uint32_t)pc >> 2) & 4095;
    int mode = cpu->second_way[key] == (uint32_t)pc;
    uint32_t to = translate((uint32_t)pc, mode);
    if (!to) { put_down(cpu); return 0; }
    executable();
    // The guest's registers go where translated code keeps them: most in the processor's
    // own, some of those under another number, the rest in the thread's block.
    for (int g = 0; g < 30; g++) {
        int h = host_of(g);
        if (has_home(h)) cpu->block[home_of(h) / 8] = r[g];
        else c->g[h] = r[g];
    }
    if (mode) cpu->block[HOME30 / 8] = r[30];
    // x30 and the stack pointer are places in the sandbox, as the verifier counts on.
    c->g[30] = cpu->base + (uint32_t)r[30];
    c->sp = cpu->base + (uint32_t)r[31];
    c->nzcv = (r[NCPU_FLAGS] & 15) << 28;
    cpu->block[T_POINTER / 8] = r[NCPU_TLS];
    memcpy(c->v, &r[NCPU_V], 512);
    c->resume = cpu->base + to;
    uint64_t our_fpcr = fpcr(), our_fpsr = fpsr();
    set_fpcr(r[NCPU_FPCR]);
    set_fpsr(r[NCPU_FPSR]);
    double began = seconds();
    jit_enter(c);
    double took = seconds() - began;
    r[NCPU_FPCR] = fpcr();
    r[NCPU_FPSR] = fpsr();
    set_fpcr(our_fpcr);
    set_fpsr(our_fpsr);
    for (int g = 0; g < 30; g++) {
        int h = host_of(g);
        r[g] = has_home(h) ? cpu->block[home_of(h) / 8] : c->g[h];
    }
    r[30] = cpu->left_mode ? cpu->block[HOME30 / 8] : c->g[30];
    r[31] = c->sp - cpu->base;
    r[NCPU_FLAGS] = c->nzcv >> 28 & 15;
    r[NCPU_TLS] = cpu->block[T_POINTER / 8];
    memcpy(&r[NCPU_V], c->v, 512);
    r[NCPU_PC] = cpu->left_pc;
    if (cpu->left_mode) cpu->second_way[(cpu->left_pc >> 2) & 4095] = cpu->left_pc;
    else if (cpu->second_way[(cpu->left_pc >> 2) & 4095] == cpu->left_pc && !mode) cpu->second_way[(cpu->left_pc >> 2) & 4095] = 0;
    put_down(cpu);
    if (cpu->left_kind == TO_SYSTEM) { r[NCPU_STOP] = NCPU_SYSTEM_CALL; r[NCPU_DETAIL] = 0; }
    else if (cpu->left_pc == (uint32_t)pc) return 0;
    // About two instructions a nanosecond, which is all that is known of how many ran.
    int64_t ran = (int64_t)(took * 2e9);
    return ran < 1 ? 1 : ran > budget && budget > 0 ? budget : ran;
}
