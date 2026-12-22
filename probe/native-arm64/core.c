// A guest's arm64 code translated as it runs into the form the LFI verifier takes,
// block by block, to be run in a 4 GiB sandbox. What includes this file says where
// things are in the sandbox, which addresses hold the guest's code, how the cache is
// made writable and executable, and what a system call does; each has a plain answer
// here when it is not given.
#define main rewrite_main
#define VERIFY_BLOCKS_ONLY
#include "rewrite.c"
#undef main
#include <time.h>

typedef struct { uint32_t p_type, p_flags; uint64_t p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align; } Elf64_Phdr;
typedef struct { uint64_t d_tag, d_val; } Elf64_Dyn;
typedef struct { uint64_t r_offset, r_info; int64_t r_addend; } Elf64_Rela;
typedef struct { uint32_t st_name; uint8_t st_info, st_other; uint16_t st_shndx; uint64_t st_value, st_size; } Elf64_Sym;

struct ctx {
    uint64_t unused[2], thread, pad;
    uint64_t g[31], sp, nzcv, pad2;
    uint8_t v[512];
    uint64_t host[12], host_sp, resume, reason, link, host_d[8], base;
};
_Static_assert(__builtin_offsetof(struct ctx, g) == 32, "g");
_Static_assert(__builtin_offsetof(struct ctx, sp) == 280, "sp");
_Static_assert(__builtin_offsetof(struct ctx, v) == 304, "v");
_Static_assert(__builtin_offsetof(struct ctx, host) == 816, "host");
_Static_assert(__builtin_offsetof(struct ctx, resume) == 920, "resume");
_Static_assert(__builtin_offsetof(struct ctx, base) == 1008, "base");
uint64_t jit_enter(struct ctx *c);
void rt_direct(void), rt_indirect(void), rt_svc(void), rt_exit(void);

// Where things are in the sandbox, as offsets from its base. A guest instruction at
// offset a has the place of its translation in the word at a ^ SHADOW.
#ifndef LAYOUT_GIVEN
enum { BLOCK_AT = 0x800000, STACK_AT = 0x1000000, STACK_SIZE = 0x800000, HEAP_AT = 0x2000000, HEAP_SIZE = 0x4000000,
       GUEST_AT = 0x10000000, CACHE_AT = 0x20000000, CACHE_SIZE = 0x4000000, SHADOW = 0x40000000 };
#define NATIVE_AT 0x90000000u
// eor wS, wN, #SHADOW and eor wS, wN, #SHADOW_DATA, without their registers.
#define EOR_SHADOW 0x52020000u
#define EOR_SHADOW_DATA 0x52030400u
#endif
#ifndef NOTE_ORIGIN
#define NOTE_ORIGIN(word, g)
#endif
#ifndef PATCHED
#define PATCHED(word)
#endif
#ifndef NOTE_LENT
#define NOTE_LENT(word, which)
#endif
// A way out begins at this word of the cache, and the guest is at `from` when it is taken
// (its low bit says x30's value is in memory). Nothing is lent there.
#ifndef NOTE_WAY_OUT
#define NOTE_WAY_OUT(word, from)
#endif
// Nothing is known about this word of the cache any more.
#ifndef NOTE_NOTHING
#define NOTE_NOTHING(word)
#endif

static uint64_t base;
static uint32_t *cache;
static uint32_t used;
static uint32_t text_lo, text_hi;
static uint64_t translated_in, translated_out, misses_direct, misses_indirect, data_entries;
static bool is_writable;

static void fatal(const char *what, uint32_t at, uint32_t w) {
    struct Da64Inst d;
    char t[128];
    da64_decode(w, &d);
    da64_format(&d, t);
    fprintf(stderr, "cannot go on: %s, at %#x: %08x %s\n", what, at, w, t);
    exit(2);
}

#ifndef CACHE_VIEWS_GIVEN
static void writable(void) {
    if (is_writable) return;
    mprotect(cache, CACHE_SIZE, PROT_READ | PROT_WRITE);
    is_writable = true;
}
static void executable(void) {
    if (!is_writable) return;
    mprotect(cache, CACHE_SIZE, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)cache, (char *)(cache + used));
    is_writable = false;
}
#endif

// Code is translated in one of two ways. In the second the guest's x30 lives in the
// thread's block, for code that carries data in it across a branch; each way has
// its own table of where a guest instruction's translation is.
#ifndef LAYOUT_GIVEN
enum { SHADOW_DATA = 0x60000000 };
#endif
#ifndef SLOT_GIVEN
static uint32_t *slot_in(uint32_t g, int mode) { return (uint32_t *)(base + (g ^ (mode ? SHADOW_DATA : SHADOW))); }
#endif
#define slot(g) slot_in(g, mode)
#ifndef IN_TEXT_GIVEN
static bool in_text(uint32_t g) { return g >= text_lo && g < text_hi && !(g & 3); }
#endif
static uint32_t at(uint32_t word) { return CACHE_AT + word * 4; }
static void E(uint32_t w) {
    if (used >= CACHE_SIZE / 4 - 64) { fprintf(stderr, "the cache is full\n"); exit(2); }
    cache[used++] = w;
}

// A place translated code leaves from to ask for more: which guest address it wants,
// and what to change once that is known.
// TO_ELSEWHERE is for what cannot be translated: whoever includes this with GIVES_UP is
// told to run the instruction at the target some other way.
enum { TO_ADDRESS, TO_REGISTER, TO_SYSTEM, TO_HOST, TO_ELSEWHERE };
static bool unreadable, block_refused;
// from: where the guest is when the way out is taken, with x30's way in the low bit, when
// that is not its target (a jump through a register is at the jump itself).
struct stub { uint8_t kind, reg, call, mode; uint32_t target, site, own, cont, from; };
static struct stub *stubs;
static uint32_t nstubs, *stub_at;

#ifndef STUBS_MOST
#define STUBS_MOST (1u << 20)
#endif
static uint32_t stub(int entry, struct stub s) {
    uint32_t own = used;
    if (nstubs >= STUBS_MOST) { fprintf(stderr, "no room for another way out of translated code\n"); exit(2); }
    // The first of its words saves x30 below the guest's stack pointer, which may be
    // nowhere: what the guest was about to do is then someone else's to run.
    NOTE_WAY_OUT(own, s.from ? s.from : (s.kind == TO_SYSTEM ? s.target - 4 : s.target) | s.mode);
    E(0xf81f0ffeu);
    E(0xf9400000u | (uint32_t)entry << 10 | BASE << 5 | LR);
    E(0xd63f03c0u);
    s.own = own;
    stubs[nstubs] = s;
    stub_at[used] = ++nstubs;
    return own;
}
static uint32_t branch(uint32_t op, uint32_t from, uint32_t to) { return op | ((to - from) & 0x3ffffff); }

static uint32_t translate(uint32_t g, int mode);

// Three of the registers the verifier keeps for itself are ones compiled code uses all
// the time (x25, x27, x28: saved across calls, so they hold what a loop works on), and
// each use of one costs a trip to the thread's block. With SWAP_REGISTERS they change
// places with three that compiled code hardly names: every instruction is read with
// the two sets exchanged, so the guest's x25 lives in the processor's x18 and the
// guest's x18 in the thread's block, and so on.
#ifdef SWAP_REGISTERS
static const int swap_hot[] = {25, 27, 28}, swap_cold[] = {18, 15, 14};
static bool in_swap(int r) { for (int i = 0; i < 3; i++) if (swap_hot[i] == r || swap_cold[i] == r) return true; return false; }
static bool swapped(uint32_t w, uint32_t *res, struct Da64Inst *as) {
    uint32_t v = w;
    memset(as, 0, sizeof *as);
    da64_decode(w, as);
    if (as->mnem == DA64I_UNKNOWN || !(named(as) & (1u << 25 | 1u << 27 | 1u << 28 | 1u << 18 | 1u << 15 | 1u << 14))) { *res = w; return true; }
    for (int i = 0; i < 3; i++) {
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(v, &d);
        if (d.mnem == DA64I_UNKNOWN) break;
        int h = swap_hot[i], c = swap_cold[i];
        bool has_h = names(&d, h), has_c = names(&d, c);
        if (has_h && has_c) {
            int t = -1;
            for (int r = 0; r < 31 && t < 0; r++) if (!names(&d, r) && !in_swap(r)) t = r;
            if (t < 0 || !renamed(v, h, t, &v) || !renamed(v, c, h, &v) || !renamed(v, t, c, &v)) return false;
        } else if (has_h) {
            if (!renamed(v, h, c, &v)) return false;
        } else if (has_c) {
            if (!renamed(v, c, h, &v)) return false;
        }
    }
    *res = v;
    memset(as, 0, sizeof *as);
    da64_decode(v, as);
    return true;
}
#else
static bool swapped(uint32_t w, uint32_t *res, struct Da64Inst *as) { *res = w; memset(as, 0, sizeof *as); da64_decode(w, as); return true; }
#endif
// The guest's instruction at g as the translator reads it, and what it decodes to.
static uint32_t guest_word(uint32_t g, struct Da64Inst *as) {
    uint32_t w = *(uint32_t *)(base + g), v;
    if (!swapped(w, &v, as)) {
#ifdef GIVES_UP
        unreadable = true;
        return w;
#else
        fatal("registers that cannot change places in this instruction", g, w);
#endif
    }
    return v;
}
// Whether a register's guest value is always in the thread's block (x30's is only in the second way).
static bool has_home(int r) { for (int i = 0; i < (int)(sizeof kept / sizeof kept[0]) - 1; i++) if (kept[i] == r) return true; return false; }

// An address made in a register: the low half, the high half, and the base.
static void address(int r, uint32_t value) {
    E(0x52800000u | (value & 0xffff) << 5 | r);
    E(0x72a00000u | (value >> 16) << 5 | r);
}

struct later { uint32_t site, target; int kind; };

// Whether what an instruction at g left in x30 is used by nothing but the return
// that follows it, with no branch between: then x30 can stay in the register.
static bool only_returned(uint32_t g) {
    for (int i = 0; i < 64; i++) {
        g += 4;
        if (!in_text(g)) return false;
        uint32_t w = *(uint32_t *)(base + g);
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(w, &d);
        if ((d.mnem == DA64I_RET || d.mnem == DA64I_BR) && (w >> 5 & 31) == LR) return true;
        int grp = DA64_GROUP(d.mnem);
        if (d.mnem == DA64I_UNKNOWN || grp == DA64G_BRANCH || grp == DA64G_BCOND || grp == DA64G_BRANCHREG || grp == DA64G_CBZ || grp == DA64G_TBZ || d.mnem == DA64I_SVC) return false;
        if (names(&d, LR)) return false;
    }
    return false;
}

// The same for x30 loaded back from the stack, which by the calling convention is the
// address to return to: a jump that leaves the function with it (a tail call) counts as
// the return does.
static bool is_frame_load(uint32_t w) {
    return (w & 0xffc07fffu) == 0xa8c07bfdu || (w & 0xffc07fffu) == 0xa9407bfdu || (w & 0xffe00fffu) == 0xf84007feu;
}
static bool only_left_with(uint32_t g) {
    for (int i = 0; i < 64; i++) {
        g += 4;
        if (!in_text(g)) return false;
        uint32_t w = *(uint32_t *)(base + g);
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(w, &d);
        if ((d.mnem == DA64I_RET || d.mnem == DA64I_BR) && (w >> 5 & 31) == LR) return true;
        if ((w & 0xfc000000u) == 0x14000000u) return true;
        if (d.mnem == DA64I_BR && (w >> 5 & 31) != LR) return true;
        int grp = DA64_GROUP(d.mnem);
        if (d.mnem == DA64I_UNKNOWN || grp == DA64G_BRANCH || grp == DA64G_BCOND || grp == DA64G_BRANCHREG || grp == DA64G_CBZ || grp == DA64G_TBZ || d.mnem == DA64I_SVC) return false;
        if (names(&d, LR)) return false;
    }
    return false;
}

// A block that names a kept register often has it lent a register the block does not
// name at all: on the way in that register's own value is put aside in the thread's
// block and the kept register's value read into it, the block's instructions are read
// with the one in place of the other, and on every way out the two go back. So code that
// uses every register in long straight runs, as hashing does, pays at the ends of a
// block and not at each instruction. Only the block's first instruction can be jumped
// to from outside while anything is lent.
enum { SPILL = 64 };
struct lending { int n, h[4], f[4]; };
static uint32_t block_w[512];
static struct Da64Inst block_d[512];
static int block_n, block_most = 512;
static uint32_t lending_now;
static bool lend_nothing;
static uint64_t lendings;
#ifdef TMP_REGISTER
static void lend(struct lending *l, bool in) {
    if (!l->n) return;
    E(ldr_off(TMP_REGISTER, CTX, 16));
    E(add_uxtw(ADDR, BASE, TMP_REGISTER));
    for (int i = 0; i < l->n; i++) {
        if (in) { E(str_off(l->f[i], ADDR, SPILL + 8 * i)); E(ldr_off(l->f[i], ADDR, home_of(l->h[i]))); }
        else { E(str_off(l->f[i], ADDR, home_of(l->h[i]))); E(ldr_off(l->f[i], ADDR, SPILL + 8 * i)); }
    }
}
// The instruction with each kept register that is lent one replaced by it.
static uint32_t lent(struct lending *l, uint32_t w, uint32_t g) {
    for (int i = 0; i < l->n; i++) {
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(w, &d);
        if (d.mnem != DA64I_UNKNOWN && (named(&d) >> l->h[i] & 1) && !renamed(w, l->h[i], l->f[i], &w)) {
#ifdef GIVES_UP
            unreadable = true;
            return w;
#else
            fatal("a kept register that cannot be lent another here", g, w);
#endif
        }
    }
    return w;
}
// What is lent in the block that starts at g: the block is read through once before any
// of it is translated, and what was read is kept for the translating.
static void plan(uint32_t g, struct lending *l) {
    l->n = 0;
    uint32_t all = 0;
    int uses[32] = {0}, leaves = 0, count = 0;
    for (; count < block_most; count++, g += 4) {
        if (!in_text(g) || (count && *slot_in(g, link_kept))) break;
        struct Da64Inst *d = &block_d[count];
        uint32_t w = block_w[count] = guest_word(g, d);
        if (unreadable) { unreadable = false; break; }
        if (d->mnem == DA64I_UNKNOWN) continue;
        uint32_t m = named(d);
        all |= m;
        for (int i = 0; i < KEPT; i++) if (m >> kept[i] & 1) uses[kept[i]]++;
        bool direct = (w & 0x7c000000u) == 0x14000000u;
        if ((direct && (w >> 31)) || d->mnem == DA64I_BLR || d->mnem == DA64I_SVC) leaves++;
        if ((direct && !(w >> 31)) || d->mnem == DA64I_RET || d->mnem == DA64I_BR) { count++; break; }
    }
    block_n = count;
    if (lend_nothing) return;
    for (int i = 0; i < KEPT && l->n < 4; i++) {
        int h = kept[i], f = -1;
        // Lending costs a few instructions at each end of the block and around each call in it.
        if (uses[h] < 3 + 3 * leaves) continue;
        for (int r = 0; r < 30 && f < 0; r++) {
            if ((all >> r & 1) || (kept_mask() >> r & 1)) continue;
            bool gone = false;
            for (int k = 0; k < l->n; k++) if (l->f[k] == r) gone = true;
            if (!gone) f = r;
        }
        if (f < 0) break;
        bool can = true;
        for (int k = 0; k < count && can; k++) {
            struct Da64Inst *d = &block_d[k];
            uint32_t v;
            if (d->mnem == DA64I_UNKNOWN || d->mnem == DA64I_RET || d->mnem == DA64I_BR || d->mnem == DA64I_BLR) continue;
            if ((named(d) >> h & 1) && !renamed(block_w[k], h, f, &v)) can = false;
        }
        if (!can) continue;
        l->h[l->n] = h;
        l->f[l->n++] = f;
    }
    if (l->n) lendings++;
#ifdef LENDING_KEPT
    lending_now = l->n ? LENDING_KEPT(l) : 0;
#endif
}
#else
static void lend(struct lending *l, bool in) { (void)l; (void)in; }
static uint32_t lent(struct lending *l, uint32_t w, uint32_t g) { (void)l; (void)g; return w; }
static void plan(uint32_t g, struct lending *l) { (void)g; l->n = 0; block_n = 0; }
#endif

// With GIVES_UP an instruction that cannot be translated ends the block at a way out
// that says so, and a block the verifier refuses is taken back and tried again one
// instruction at a time, so that only the instruction at fault is left to someone else.
#ifdef GIVES_UP
#define CANNOT(what) { (void)(what); used = before; lend(&l, false); stub(0, (struct stub){.mode = mode, .kind = TO_ELSEWHERE, .target = g}); translated_out += used - before; break; }
#else
#define CANNOT(what) fatal(what, g, w)
#endif
static uint32_t translate_some(uint32_t g, int mode);
static uint32_t translate(uint32_t g, int mode) {
    if (*slot(g)) return *slot(g);
#ifdef GIVES_UP
    if (!in_text(g) || used > CACHE_SIZE / 4 - 16384 || nstubs > STUBS_MOST - 4096) return 0;
    block_most = 512;
    uint32_t to = translate_some(g, mode);
    if (!to && block_refused) {
        block_refused = false;
        block_most = 1;
        to = translate_some(g, mode);
        block_most = 512;
        if (!to) {
            // Not even alone: the instruction is someone else's to run.
            block_refused = false;
            to = at(used);
            *slot(g) = to;
            NOTE_ORIGIN(used, g);
            stub(0, (struct stub){.mode = mode, .kind = TO_ELSEWHERE, .target = g});
        }
    }
    return to;
#else
    return translate_some(g, mode);
#endif
}
static uint32_t translate_some(uint32_t g, int mode) {
    link_kept = mode;
    if (!in_text(g)) fatal("a jump out of the guest's code", g, 0);
    uint32_t start = used, g0 = g, body = used, stubs_before = nstubs;
    struct later waits[600];
    int nwaits = 0;
    struct lending l;
    plan(g, &l);
    for (int count = 0;; count++, g += 4) {
#ifdef GIVES_UP
        if (!in_text(g)) { lend(&l, false); stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = g, .site = used}); break; }
#else
        if (!in_text(g)) { E(UDF); break; }
#endif
        if (count && *slot(g)) { lend(&l, false); E(branch(0x14000000u, used, (*slot(g) - CACHE_AT) / 4)); break; }
        if (count >= block_most) { lend(&l, false); stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = g, .site = used}); break; }
        if (!l.n || !count) *slot(g) = at(used);
        NOTE_ORIGIN(used, g);
        if (!count) { lend(&l, true); body = used; if (l.n) NOTE_ORIGIN(used, g); }
        NOTE_LENT(used, l.n ? lending_now : 0);
        // Jumps through a register are read as the guest wrote them: what was lent goes back first.
        struct Da64Inst d;
        uint32_t w0, w, before = used;
        if (count < block_n) { w0 = block_w[count]; d = block_d[count]; }
        else w0 = guest_word(g, &d);
        w = w0;
        bool through = d.mnem == DA64I_BR || d.mnem == DA64I_BLR || d.mnem == DA64I_RET;
        if (l.n && !through && !unreadable) { w = lent(&l, w0, g); memset(&d, 0, sizeof d); da64_decode(w, &d); }
        if (unreadable) { unreadable = false; CANNOT("registers that cannot be renamed in this instruction"); }
        translated_in++;
        bool any_kept = (named(&d) & kept_mask()) != 0;
        if ((w & 0x7c000000u) == 0x14000000u) {
            uint32_t to = g + (uint32_t)((int32_t)(w << 6) >> 4);
            bool call = w >> 31;
            if (!call) {
                // A jump back to the block's own start stays with what is lent.
                if (l.n && to == g0) E(branch(0x14000000u, used, body));
                else {
                    lend(&l, false);
                    if (*slot(to)) E(branch(0x14000000u, used, (*slot(to) - CACHE_AT) / 4));
                    else stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = to, .site = used});
                }
                translated_out += used - before;
                break;
            }
            lend(&l, false);
            if (mode) {
                // The callee is entered with its return address in x30 itself, and so is what follows the call.
                if (*slot_in(to, 0)) E(branch(0x94000000u, used, (*slot_in(to, 0) - CACHE_AT) / 4));
                else { uint32_t site = used; E(0x94000000u); E(0x14000004u); stub(0, (struct stub){.mode = 0, .kind = TO_ADDRESS, .target = to, .site = site, .call = 1}); cache[site] = branch(0x94000000u, site, used - 3); }
                stub(0, (struct stub){.mode = 0, .kind = TO_ADDRESS, .target = g + 4, .site = used});
                translated_out += used - before;
                break;
            }
            if (*slot(to)) E(branch(0x94000000u, used, (*slot(to) - CACHE_AT) / 4));
            else { waits[nwaits++] = (struct later){used, to, 2}; E(0x94000000u); }
            lend(&l, true);
        } else if ((w & 0xff000010u) == 0x54000000u || ((w & 0x7e000000u) == 0x34000000u && !any_kept) || ((w & 0x7e000000u) == 0x36000000u && !any_kept)) {
            bool tb = (w & 0x7e000000u) == 0x36000000u;
            int32_t off = tb ? (int32_t)(w << 13) >> 18 << 2 : (int32_t)(w << 8) >> 13 << 2;
            waits[nwaits++] = (struct later){used, g + (uint32_t)off, tb ? 1 : 0};
            E(w);
        } else if ((w & 0x7e000000u) == 0x34000000u || (w & 0x7e000000u) == 0x36000000u) {
            // A test of a kept register: the rewriter ends it with the branch taken, which is joined here.
            bool tb = (w & 0x7e000000u) == 0x36000000u;
            int32_t off = tb ? (int32_t)(w << 13) >> 18 << 2 : (int32_t)(w << 8) >> 13 << 2;
            if (rewrite(w) == FAILED) CANNOT(why);
            for (int i = 0; i < n - 1; i++) E(out[i]);
            waits[nwaits++] = (struct later){used, g + (uint32_t)off, 3};
            E(0x14000000u);
        } else if ((d.mnem == DA64I_RET || d.mnem == DA64I_BR) && (w >> 5 & 31) == LR) {
            // A return, or a jump through x30 as longjmp makes: in the second way x30's value is
            // in the thread's block, and the rewriter brings it from there.
            lend(&l, false);
            if (mode) { if (rewrite(w) == FAILED) CANNOT(why); for (int i = 0; i < n; i++) E(out[i]); }
            else E(w);
            translated_out += used - before;
            break;
        } else if (d.mnem == DA64I_BR || d.mnem == DA64I_BLR || d.mnem == DA64I_RET) {
            int r = w >> 5 & 31;
            bool call = d.mnem == DA64I_BLR;
            lend(&l, false);
            if (r == LR) {
                if (mode) CANNOT("a call through x30 while its value is kept in memory");
                E(w);
                lend(&l, true);
                continue;
            }
            bool homed = has_home(r);
#ifdef TMP_REGISTER
            // The register kept for the translator holds the place looked up: nothing is saved.
            int s = TMP_REGISTER;
            if (homed) { E(ldr_off(s, CTX, 16)); E(add_uxtw(ADDR, BASE, s)); E(ldr_off(s, ADDR, home_of(r))); }
#ifdef UPPER_HALF_IS_NOT_CODE
            // A target in the sandbox's upper half is a place in translated code or nothing of
            // the guest's: its word in the table would be another instruction's.
            E(0x37f80000u | (uint32_t)(call ? 7 : 6) << 5 | (uint32_t)(homed ? s : r));
#endif
            E((mode && !call ? EOR_SHADOW_DATA : EOR_SHADOW) | (uint32_t)(homed ? s : r) << 5 | s);
            E(0xb8604800u | (uint32_t)s << 16 | BASE << 5 | s);
            E(0x34000000u | (uint32_t)(call ? 4 : 3) << 5 | s);
            E(add_uxtw(ADDR, BASE, s));
            E(call ? 0xd63f0380u : 0xd61f0380u);
            if (call) E(0x14000004u);
#else
            int s = r == 9 ? 10 : 9;
            E(push1(s));
            // A kept register's guest value is in the thread's block: it is read from there.
            if (homed) { E(ldr_off(s, CTX, 16)); E(add_uxtw(ADDR, BASE, s)); E(ldr_off(s, ADDR, home_of(r))); }
            E((mode && !call ? EOR_SHADOW_DATA : EOR_SHADOW) | (uint32_t)(homed ? s : r) << 5 | s);
            E(0xb8604800u | (uint32_t)s << 16 | BASE << 5 | s);
            E(0x34000000u | (uint32_t)(call ? 5 : 4) << 5 | s);
            E(add_uxtw(ADDR, BASE, s));
            E(pop1(s));
            E(call ? 0xd63f0380u : 0xd61f0380u);
            if (call) E(0x14000005u);
            E(pop1(s));
#endif
            stub(1, (struct stub){.mode = call ? 0 : mode, .kind = TO_REGISTER, .reg = r, .call = call, .from = g | (uint32_t)mode});
            stubs[nstubs - 1].cont = at(used);
            if (!call) { translated_out += used - before; break; }
            if (mode) { stub(0, (struct stub){.mode = 0, .kind = TO_ADDRESS, .target = g + 4, .site = used}); translated_out += used - before; break; }
            lend(&l, true);
        } else if ((w & 0x1f000000u) == 0x10000000u) {
            // adr and adrp: the address they stand for, made from the sandbox's base.
            int64_t imm = ((int64_t)(int32_t)(((w >> 5 & 0x7ffff) << 2 | (w >> 29 & 3)) << 11)) >> 11;
            uint32_t value = (w >> 31) ? (g & ~0xfffu) + (uint32_t)(imm << 12) : g + (uint32_t)imm;
            int r = w & 31;
            // The address is the guest's: where the thing is in the sandbox, with no base.
            if (r == LR && !mode) {
                // In x30 it is data: from here x30's value is kept in the thread's block.
                data_entries++;
                lend(&l, false);
                E(push1(9)); E(ldr_off(9, CTX, 16)); E(add_uxtw(ADDR, BASE, 9)); E(str_off(LR, ADDR, HOME30)); E(pop1(9));
                stub(0, (struct stub){.mode = 1, .kind = TO_ADDRESS, .target = g, .site = used});
                translated_out += used - before;
                break;
            }
            if (reserved(r)) {
                int a = 9, b = 10;
                E(0xa9bf0000u | (uint32_t)b << 10 | 31 << 5 | a);
                E(ldr_off(a, CTX, 16));
                E(add_uxtw(ADDR, BASE, a));
                address(b, value);
                E(str_off(b, ADDR, home_of(r)));
                E(0xa8c10000u | (uint32_t)b << 10 | 31 << 5 | a);
            } else if (r != 31) {
                if (value >> 16) address(r, value);
                else E(0x52800000u | value << 5 | (uint32_t)r);
            }
        } else if ((w & 0x3b000000u) == 0x18000000u) {
            // A load of a literal beside the code: its address made, then the load.
            int r = w & 31, opc = w >> 30;
            uint32_t value = g + (uint32_t)((int32_t)(w << 8) >> 13 << 2);
            if ((w >> 26 & 1) || reserved(r) || opc == 3) CANNOT("a literal load of a form not handled yet");
            address(r, value);
            E((opc == 1 ? 0xf8604800u : opc == 0 ? 0xb8604800u : 0xb8a04800u) | (uint32_t)r << 16 | BASE << 5 | r);
        } else if (d.mnem == DA64I_SVC) {
            lend(&l, false);
            stub(2, (struct stub){.mode = mode, .kind = TO_SYSTEM, .target = g + 4});
            lend(&l, true);
        } else {
            if (rewrite(w) == FAILED) CANNOT(why);
            if (!mode && n && out[n - 1] == add_uxtw(LR, BASE, LR) && !(is_frame_load(w) ? only_left_with(g) : only_returned(g))) {
                // x30 is written and then carried over a branch or read: from here the guest's x30
                // lives in the thread's block. What it holds now is put there first.
                data_entries++;
                lend(&l, false);
                E(push1(9)); E(ldr_off(9, CTX, 16)); E(add_uxtw(ADDR, BASE, 9)); E(str_off(LR, ADDR, HOME30)); E(pop1(9));
                stub(0, (struct stub){.mode = 1, .kind = TO_ADDRESS, .target = g, .site = used});
                translated_out += used - before;
                break;
            }
            for (int i = 0; i < n; i++) E(out[i]);
        }
        translated_out += used - before;
        // A test's branch reaches 32 KiB: the block ends while its ways out are still that near.
        if (nwaits >= (l.n ? 300 : 590) || used - start > 4000) { lend(&l, false); stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = g + 4, .site = used}); break; }
    }
    link_kept = false;
    // What the block's branches wait for: a place that asks for the target the first time it is taken.
    for (int i = 0; i < nwaits; i++) {
        uint32_t site = waits[i].site, to = waits[i].target;
        uint32_t there;
        if (*slot(to) && (waits[i].kind == 2 || (waits[i].kind == 3 && !l.n))) there = (*slot(to) - CACHE_AT) / 4;
        else if (waits[i].kind == 2) there = stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = to, .site = site, .call = 1});
        else if (l.n && to == g0) there = body;
        else {
            // A branch that leaves the block gives back what was lent on its way.
            there = used;
            lend(&l, false);
            stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = to, .site = used});
        }
        uint32_t delta = there - site;
        if (waits[i].kind == 0) cache[site] = (cache[site] & ~(0x7ffffu << 5)) | (delta & 0x7ffff) << 5;
        else if (waits[i].kind == 1) cache[site] = (cache[site] & ~(0x3fffu << 5)) | (delta & 0x3fff) << 5;
        else cache[site] = (cache[site] & 0xfc000000u) | (delta & 0x3ffffff);
    }
    said[0] = 0;
    if (!lfiv_verify_arm64((char *)(cache + start), (size_t)(used - start) * 4, base + at(start), &opts)) {
#ifdef GIVES_UP
        // Taken back whole: its words, its ways out, and what said where its instructions were.
        for (uint32_t a = g0; a <= g; a += 4) if (in_text(a) && *slot(a) >= at(start) && *slot(a) < at(used)) *slot(a) = 0;
        // Its words are in the cache the guest can jump into, and were refused: they go too.
        for (uint32_t k = start; k <= used; k++) { if (k > start) stub_at[k] = 0; NOTE_NOTHING(k); cache[k] = UDF; }
        // The first word's way out is the block's before this one: its call returns there.
        nstubs = stubs_before;
        used = start;
        block_refused = true;
        return 0;
#else
        fprintf(stderr, "the verifier refuses a translated block: %s\n", said);
        exit(2);
#endif
    }
    (void)stubs_before;
    return at(start);
}

// Translated code asked for something: a block not yet translated, or the way out.
uint64_t jit_runtime(struct ctx *c) {
#ifdef SIGNALLED
    if (c->reason == 4) return SIGNALLED(c);
#endif
    uint32_t link = (uint32_t)(c->link - base - CACHE_AT) / 4;
    if (c->link < base + CACHE_AT || link >= CACHE_SIZE / 4 || !stub_at[link]) { fprintf(stderr, "a call of the runtime from nowhere known: %#llx\n", (unsigned long long)c->link); exit(2); }
    struct stub *s = &stubs[stub_at[link] - 1];
    if (s->kind == TO_HOST) return 0;
#ifdef LEAVES
    if (s->kind == TO_SYSTEM || s->kind == TO_ELSEWHERE) return LEAVES(c, s->kind, s->target, s->mode);
#elif defined(SYSTEM_CALL)
    if (s->kind == TO_SYSTEM) { SYSTEM_CALL(c); c->resume = c->link; return 1; }
#else
    if (s->kind == TO_SYSTEM) { fprintf(stderr, "the guest made a system call\n"); exit(2); }
#endif
    writable();
    uint32_t to;
    if (s->kind == TO_ADDRESS) {
        misses_direct++;
        to = translate(s->target, s->mode);
        s = &stubs[stub_at[link] - 1];
#ifdef LEAVES
        if (!to) return LEAVES(c, TO_ELSEWHERE, s->target, s->mode);
#endif
        // From now on the branch goes there itself.
        uint32_t there = (to - CACHE_AT) / 4;
        cache[s->site] = s->call ? branch(0x94000000u, s->site, there) : branch(0x14000000u, s->site, there);
        PATCHED(s->site);
    } else {
        misses_indirect++;
        uint64_t want = has_home(s->reg) ? ((uint64_t *)c->thread)[home_of(s->reg) / 8] : c->g[s->reg];
        // What it holds is a guest address, or a place in translated code (a return address).
        uint32_t g = (uint32_t)want;
        if (g >= CACHE_AT && g - CACHE_AT < CACHE_SIZE) to = g;
        else to = translate(g, s->mode);
        s = &stubs[stub_at[link] - 1];
        if (s->call) c->g[30] = base + s->cont;
#ifdef LEAVES
        if (!to) return LEAVES(c, TO_ELSEWHERE, g, s->call ? 0 : s->mode);
#endif
    }
    executable();
    c->resume = base + to;
    return 1;
}

