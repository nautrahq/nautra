// SPDX-License-Identifier: Apache-2.0
// A guest's arm64 code translated as it runs into the form the LFI verifier takes,
// block by block, and run in a 4 GiB sandbox. The guest here is functions of the
// C library of python:3.13-alpine that make no system call, called from outside, so
// the same work can be timed on the processor itself beside it.
#define main rewrite_main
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
enum { BLOCK_AT = 0x800000, STACK_AT = 0x1000000, STACK_SIZE = 0x800000, HEAP_AT = 0x2000000, HEAP_SIZE = 0x4000000,
       GUEST_AT = 0x10000000, CACHE_AT = 0x20000000, CACHE_SIZE = 0x4000000, SHADOW = 0x40000000 };
#define NATIVE_AT 0x90000000u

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

// Code is translated in one of two ways. In the second the guest's x30 lives in the
// thread's block, for code that carries data in it across a branch; each way has
// its own table of where a guest instruction's translation is.
enum { SHADOW_DATA = 0x60000000 };
static uint32_t *slot_in(uint32_t g, int mode) { return (uint32_t *)(base + (g ^ (mode ? SHADOW_DATA : SHADOW))); }
#define slot(g) slot_in(g, mode)
static bool in_text(uint32_t g) { return g >= text_lo && g < text_hi && !(g & 3); }
static uint32_t at(uint32_t word) { return CACHE_AT + word * 4; }
static void E(uint32_t w) {
    if (used >= CACHE_SIZE / 4 - 64) { fprintf(stderr, "the cache is full\n"); exit(2); }
    cache[used++] = w;
}

// A place translated code leaves from to ask for more: which guest address it wants,
// and what to change once that is known.
enum { TO_ADDRESS, TO_REGISTER, TO_SYSTEM, TO_HOST };
struct stub { uint8_t kind, reg, call, mode; uint32_t target, site, own, cont; };
static struct stub *stubs;
static uint32_t nstubs, *stub_at;

static uint32_t stub(int entry, struct stub s) {
    uint32_t own = used;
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
        if (d.mnem == DA64I_RET && (w >> 5 & 31) == LR) return true;
        int grp = DA64_GROUP(d.mnem);
        if (d.mnem == DA64I_UNKNOWN || grp == DA64G_BRANCH || grp == DA64G_BCOND || grp == DA64G_BRANCHREG || grp == DA64G_CBZ || grp == DA64G_TBZ || d.mnem == DA64I_SVC) return false;
        if (names(&d, LR)) return false;
    }
    return false;
}

static uint32_t translate(uint32_t g, int mode) {
    if (*slot(g)) return *slot(g);
    link_kept = mode;
    if (!in_text(g)) fatal("a jump out of the guest's code", g, 0);
    uint32_t start = used;
    struct later waits[600];
    int nwaits = 0;
    for (int count = 0;; count++, g += 4) {
        if (!in_text(g)) { E(UDF); break; }
        if (count && *slot(g)) { E(branch(0x14000000u, used, (*slot(g) - CACHE_AT) / 4)); break; }
        if (count >= 512) { stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = g, .site = used}); break; }
        *slot(g) = at(used);
        uint32_t w = *(uint32_t *)(base + g);
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(w, &d);
        translated_in++;
        uint32_t before = used;
        bool any_kept = false;
        for (int i = 0; i < KEPT; i++) if (names(&d, kept[i])) any_kept = true;
        if ((w & 0x7c000000u) == 0x14000000u) {
            uint32_t to = g + (uint32_t)((int32_t)(w << 6) >> 4);
            bool call = w >> 31;
            if (!call) {
                if (*slot(to)) E(branch(0x14000000u, used, (*slot(to) - CACHE_AT) / 4));
                else stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = to, .site = used});
                translated_out += used - before;
                break;
            }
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
        } else if ((w & 0xff000010u) == 0x54000000u || ((w & 0x7e000000u) == 0x34000000u && !any_kept) || ((w & 0x7e000000u) == 0x36000000u && !any_kept)) {
            bool tb = (w & 0x7e000000u) == 0x36000000u;
            int32_t off = tb ? (int32_t)(w << 13) >> 18 << 2 : (int32_t)(w << 8) >> 13 << 2;
            waits[nwaits++] = (struct later){used, g + (uint32_t)off, tb ? 1 : 0};
            E(w);
        } else if ((w & 0x7e000000u) == 0x34000000u || (w & 0x7e000000u) == 0x36000000u) {
            // A test of a kept register: the rewriter ends it with the branch taken, which is joined here.
            bool tb = (w & 0x7e000000u) == 0x36000000u;
            int32_t off = tb ? (int32_t)(w << 13) >> 18 << 2 : (int32_t)(w << 8) >> 13 << 2;
            if (rewrite(w) == FAILED) fatal(why, g, w);
            for (int i = 0; i < n - 1; i++) E(out[i]);
            waits[nwaits++] = (struct later){used, g + (uint32_t)off, 3};
            E(0x14000000u);
        } else if (d.mnem == DA64I_RET && (w >> 5 & 31) == LR) {
            if (mode) { if (rewrite(w) == FAILED) fatal(why, g, w); for (int i = 0; i < n; i++) E(out[i]); }
            else E(w);
            translated_out += used - before;
            break;
        } else if (d.mnem == DA64I_BR || d.mnem == DA64I_BLR || d.mnem == DA64I_RET) {
            int r = w >> 5 & 31;
            bool call = d.mnem == DA64I_BLR;
            if (reserved(r)) fatal("a jump through a kept register", g, w);
            if (r == LR) { E(w); if (!call) { translated_out += used - before; break; } continue; }
            int s = r == 9 ? 10 : 9;
            E(push1(s));
            E((mode && !call ? 0x52030400u : 0x52020000u) | (uint32_t)r << 5 | s);
            E(0xb8604800u | (uint32_t)s << 16 | BASE << 5 | s);
            E(0x34000000u | (uint32_t)(call ? 5 : 4) << 5 | s);
            E(add_uxtw(ADDR, BASE, s));
            E(pop1(s));
            E(call ? 0xd63f0380u : 0xd61f0380u);
            if (call) E(0x14000005u);
            E(pop1(s));
            stub(1, (struct stub){.mode = call ? 0 : mode, .kind = TO_REGISTER, .reg = r, .call = call});
            stubs[nstubs - 1].cont = at(used);
            if (!call) { translated_out += used - before; break; }
            if (mode) { stub(0, (struct stub){.mode = 0, .kind = TO_ADDRESS, .target = g + 4, .site = used}); translated_out += used - before; break; }
        } else if ((w & 0x1f000000u) == 0x10000000u) {
            // adr and adrp: the address they stand for, made from the sandbox's base.
            int64_t imm = ((int64_t)(int32_t)(((w >> 5 & 0x7ffff) << 2 | (w >> 29 & 3)) << 11)) >> 11;
            uint32_t value = (w >> 31) ? (g & ~0xfffu) + (uint32_t)(imm << 12) : g + (uint32_t)imm;
            int r = w & 31;
            if (reserved(r)) {
                int a = 9, b = 10;
                E(0xa9bf0000u | (uint32_t)b << 10 | 31 << 5 | a);
                E(ldr_off(a, CTX, 16));
                E(add_uxtw(ADDR, BASE, a));
                address(b, value);
                E(add_uxtw(b, BASE, b));
                E(str_off(b, ADDR, home_of(r)));
                E(0xa8c10000u | (uint32_t)b << 10 | 31 << 5 | a);
            } else if (r != 31) {
                address(r, value);
                E(add_uxtw(r, BASE, r));
            }
        } else if ((w & 0x3b000000u) == 0x18000000u) {
            // A load of a literal beside the code: its address made, then the load.
            int r = w & 31, opc = w >> 30;
            uint32_t value = g + (uint32_t)((int32_t)(w << 8) >> 13 << 2);
            if ((w >> 26 & 1) || reserved(r) || opc == 3) fatal("a literal load of a form not handled yet", g, w);
            address(r, value);
            E((opc == 1 ? 0xf8604800u : opc == 0 ? 0xb8604800u : 0xb8a04800u) | (uint32_t)r << 16 | BASE << 5 | r);
        } else if (d.mnem == DA64I_SVC) {
            stub(2, (struct stub){.kind = TO_SYSTEM});
        } else {
            if (rewrite(w) == FAILED) fatal(why, g, w);
            if (!mode && n && out[n - 1] == add_uxtw(LR, BASE, LR) && !only_returned(g)) {
                // x30 is written and then carried over a branch or read: from here the guest's x30
                // lives in the thread's block. What it holds now is put there first.
                data_entries++;
                E(push1(9)); E(ldr_off(9, CTX, 16)); E(add_uxtw(ADDR, BASE, 9)); E(str_off(LR, ADDR, HOME30)); E(pop1(9));
                stub(0, (struct stub){.mode = 1, .kind = TO_ADDRESS, .target = g, .site = used});
                translated_out += used - before;
                break;
            }
            for (int i = 0; i < n; i++) E(out[i]);
        }
        translated_out += used - before;
        if (nwaits >= 590) { stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = g + 4, .site = used}); break; }
    }
    link_kept = false;
    // What the block's branches wait for: a place that asks for the target the first time it is taken.
    for (int i = 0; i < nwaits; i++) {
        uint32_t site = waits[i].site, to = waits[i].target;
        uint32_t there;
        if (*slot(to) && waits[i].kind >= 2) there = (*slot(to) - CACHE_AT) / 4;
        else there = stub(0, (struct stub){.mode = mode, .kind = TO_ADDRESS, .target = to, .site = waits[i].kind == 2 ? site : used, .call = waits[i].kind == 2});
        uint32_t delta = there - site;
        if (waits[i].kind == 0) cache[site] = (cache[site] & ~(0x7ffffu << 5)) | (delta & 0x7ffff) << 5;
        else if (waits[i].kind == 1) cache[site] = (cache[site] & ~(0x3fffu << 5)) | (delta & 0x3fff) << 5;
        else cache[site] = (cache[site] & 0xfc000000u) | (delta & 0x3ffffff);
    }
    said[0] = 0;
    if (!lfiv_verify_arm64((char *)(cache + start), (size_t)(used - start) * 4, base + at(start), &opts)) {
        fprintf(stderr, "the verifier refuses a translated block: %s\n", said);
        exit(2);
    }
    return at(start);
}

// Translated code asked for something: a block not yet translated, or the way out.
uint64_t jit_runtime(struct ctx *c) {
    uint32_t link = (uint32_t)(c->link - base - CACHE_AT) / 4;
    if (c->link < base + CACHE_AT || link >= CACHE_SIZE / 4 || !stub_at[link]) { fprintf(stderr, "a call of the runtime from nowhere known: %#llx\n", (unsigned long long)c->link); exit(2); }
    struct stub *s = &stubs[stub_at[link] - 1];
    if (s->kind == TO_HOST) return 0;
    if (s->kind == TO_SYSTEM) { fprintf(stderr, "the guest made a system call\n"); exit(2); }
    writable();
    uint32_t to;
    if (s->kind == TO_ADDRESS) {
        misses_direct++;
        to = translate(s->target, s->mode);
        s = &stubs[stub_at[link] - 1];
        // From now on the branch goes there itself.
        uint32_t there = (to - CACHE_AT) / 4;
        cache[s->site] = s->call ? branch(0x94000000u, s->site, there) : branch(0x14000000u, s->site, there);
    } else {
        misses_indirect++;
        uint64_t want = c->g[s->reg];
        uint32_t g = (uint32_t)(want - base);
        if (want >= base + CACHE_AT && want < base + CACHE_AT + CACHE_SIZE) to = g;
        else to = translate(g, s->mode);
        s = &stubs[stub_at[link] - 1];
        if (s->call) c->g[30] = base + s->cont;
    }
    executable();
    c->resume = base + to;
    return 1;
}

// An ELF shared object placed with its address 0 at where, its own references made good.
struct image { uint8_t *where; uint8_t *file; uint32_t lo, hi; };
static struct image load(const char *path, uint8_t *where) {
    int fd = open(path, O_RDONLY);
    struct stat st;
    fstat(fd, &st);
    uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
    Elf64_Phdr *ph = (Elf64_Phdr *)(file + eh->e_phoff);
    struct image im = {where, file, 0, 0};
    Elf64_Dyn *dyn = 0;
    for (int i = 0; i < eh->e_phnum; i++) {
        if (ph[i].p_type == 1) {
            memcpy(where + ph[i].p_vaddr, file + ph[i].p_offset, ph[i].p_filesz);
            if (ph[i].p_flags & 1) { im.lo = (uint32_t)ph[i].p_vaddr; im.hi = (uint32_t)(ph[i].p_vaddr + ph[i].p_filesz); }
        }
        if (ph[i].p_type == 2) dyn = (Elf64_Dyn *)(where + ph[i].p_vaddr);
    }
    uint64_t rela = 0, relasz = 0, relr = 0, relrsz = 0, symtab = 0, jmprel = 0, pltrelsz = 0;
    for (; dyn && dyn->d_tag; dyn++) {
        if (dyn->d_tag == 7) rela = dyn->d_val;
        if (dyn->d_tag == 8) relasz = dyn->d_val;
        if (dyn->d_tag == 36) relr = dyn->d_val;
        if (dyn->d_tag == 35) relrsz = dyn->d_val;
        if (dyn->d_tag == 6) symtab = dyn->d_val;
        if (dyn->d_tag == 23) jmprel = dyn->d_val;
        if (dyn->d_tag == 2) pltrelsz = dyn->d_val;
    }
    Elf64_Sym *syms = (Elf64_Sym *)(where + symtab);
    for (int pass = 0; pass < 2; pass++) {
        Elf64_Rela *r = (Elf64_Rela *)(where + (pass ? jmprel : rela));
        uint64_t count = (pass ? pltrelsz : relasz) / sizeof *r;
        if (!(pass ? jmprel : rela)) continue;
        for (uint64_t i = 0; i < count; i++) {
            uint32_t type = (uint32_t)r[i].r_info, sym = (uint32_t)(r[i].r_info >> 32);
            uint64_t *to = (uint64_t *)(where + r[i].r_offset);
            if (type == 1027) *to = (uint64_t)where + r[i].r_addend;
            else if (type == 1025 || type == 1026 || type == 257) *to = syms[sym].st_shndx ? (uint64_t)where + syms[sym].st_value + (type == 257 ? r[i].r_addend : 0) : 0;
        }
    }
    uint64_t *to = 0;
    for (uint64_t i = 0; i < relrsz / 8; i++) {
        uint64_t e = ((uint64_t *)(where + relr))[i];
        if (!(e & 1)) { to = (uint64_t *)(where + e); *to++ += (uint64_t)where; }
        else { for (int b = 1; b < 64; b++) if (e >> b & 1) to[b - 1] += (uint64_t)where; to += 63; }
    }
    return im;
}
static uint64_t symbol(struct image *im, const char *name) {
    Elf64_Ehdr *eh = (Elf64_Ehdr *)im->file;
    Elf64_Shdr *sh = (Elf64_Shdr *)(im->file + eh->e_shoff);
    for (int s = 0; s < eh->e_shnum; s++) {
        if (sh[s].sh_type != 11) continue;
        Elf64_Sym *syms = (Elf64_Sym *)(im->file + sh[s].sh_offset);
        const char *strs = (const char *)(im->file + sh[sh[s].sh_link].sh_offset);
        for (uint64_t i = 0; i < sh[s].sh_size / sizeof *syms; i++)
            if (syms[i].st_shndx && !strcmp(strs + syms[i].st_name, name)) return syms[i].st_value;
    }
    fprintf(stderr, "the guest's library has no %s\n", name);
    exit(2);
}

static struct ctx context;
static uint32_t way_out;
static uint64_t guest_call(uint32_t fn, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) {
    writable();
    uint32_t to = translate(fn, 0);
    executable();
    memset(context.g, 0, sizeof context.g);
    context.g[0] = a0; context.g[1] = a1; context.g[2] = a2; context.g[3] = a3;
    context.g[30] = base + way_out;
    context.sp = base + STACK_AT + STACK_SIZE - 64;
    context.resume = base + to;
    return jit_enter(&context);
}
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static void *region(uint64_t at_, uint64_t size, int prot) {
    void *p = mmap((void *)(base + at_), size, prot, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    if (p == MAP_FAILED) { perror("mmap"); exit(2); }
    return p;
}

int main(int argc, char **argv) {
    const uint64_t G = 1ull << 32;
    char *all = mmap(NULL, 4 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    base = ((uint64_t)all + 2 * G - 1) & ~(G - 1);
    uint64_t *table = region(0, 0x10000, PROT_READ | PROT_WRITE);
    table[0] = (uint64_t)rt_direct; table[1] = (uint64_t)rt_indirect; table[2] = (uint64_t)rt_svc; table[3] = (uint64_t)rt_exit;
    mprotect(table, 0x10000, PROT_READ);
    uint64_t *block = region(BLOCK_AT, 0x20000, PROT_READ | PROT_WRITE);
    block[T_POINTER / 8] = base + BLOCK_AT + 0x10000;
    region(STACK_AT, STACK_SIZE, PROT_READ | PROT_WRITE);
    uint8_t *heap = region(HEAP_AT, HEAP_SIZE, PROT_READ | PROT_WRITE);
    uint8_t *guest = region(GUEST_AT, 0x200000, PROT_READ | PROT_WRITE);
    cache = region(CACHE_AT, CACHE_SIZE, PROT_READ | PROT_WRITE);
    is_writable = true;
    region(GUEST_AT ^ SHADOW, 0x200000, PROT_READ | PROT_WRITE);
    region(CACHE_AT ^ SHADOW, CACHE_SIZE, PROT_READ | PROT_WRITE);
    region(GUEST_AT ^ SHADOW_DATA, 0x200000, PROT_READ | PROT_WRITE);
    region(CACHE_AT ^ SHADOW_DATA, CACHE_SIZE, PROT_READ | PROT_WRITE);
    stubs = calloc(1 << 20, sizeof *stubs);
    stub_at = calloc(CACHE_SIZE / 4, sizeof *stub_at);

    struct image im = load(argv[1], guest);
    text_lo = GUEST_AT + im.lo;
    text_hi = GUEST_AT + im.hi;
    uint8_t *native = region(NATIVE_AT, 0x200000, PROT_READ | PROT_WRITE);
    struct image nat = load(argv[1], native);
    mprotect(native, (nat.hi + 0xffff) & ~0xffffu, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)native, (char *)native + nat.hi);

    used = 16;
    way_out = at(stub(3, (struct stub){.kind = TO_HOST}));
    context.thread = (uint64_t)block;
    context.base = base;

    uint32_t f_crypt = GUEST_AT + (uint32_t)symbol(&im, "crypt_r"), f_qsort = GUEST_AT + (uint32_t)symbol(&im, "qsort"), f_strcmp = GUEST_AT + (uint32_t)symbol(&im, "strcmp");
    uint64_t n_crypt = (uint64_t)native + symbol(&im, "crypt_r"), n_qsort = (uint64_t)native + symbol(&im, "qsort"), n_strcmp = (uint64_t)native + symbol(&im, "strcmp");

    // Work 1: a password hashed with SHA-512, 50,000 rounds.
    char *key = (char *)heap, *salt = (char *)heap + 256, *data_t = (char *)heap + 1024, *data_n = (char *)heap + 2048;
    strcpy(key, "correct horse battery staple");
    strcpy(salt, "$6$rounds=50000$nautrasalt");
    double t0 = now();
    char *got_t = (char *)guest_call(f_crypt, (uint64_t)key, (uint64_t)salt, (uint64_t)data_t, 0);
    double first = now() - t0, best_t = 1e9, best_n = 1e9;
    for (int i = 0; i < 5; i++) { t0 = now(); got_t = (char *)guest_call(f_crypt, (uint64_t)key, (uint64_t)salt, (uint64_t)data_t, 0); double d = now() - t0; if (d < best_t) best_t = d; }
    char *got_n = 0;
    for (int i = 0; i < 5; i++) { t0 = now(); got_n = ((char *(*)(const char *, const char *, void *))n_crypt)(key, salt, data_n); double d = now() - t0; if (d < best_n) best_n = d; }
    // The answer as Python's hashlib gives it by the published method, worked out apart from this program.
    const char *right = "$6$rounds=50000$nautrasalt$N51Y0hBdi0EnftX4yNOEUTxI8sT9zEUC4Z1GujYlBePmKIhdjvlIwENm/7X/wtcpdGElzSSpOomQgD9EC0WCk.";
    printf("crypt_r, SHA-512, 50,000 rounds: on the processor %.1f ms; translated %.1f ms (%.2f times), the first time %.1f ms; the translated answer is %s; the processor's own is %s\n",
           best_n * 1e3, best_t * 1e3, best_t / best_n, first * 1e3, got_t && !strcmp(got_t, right) ? "right" : "WRONG",
           got_n && !strcmp(got_n, right) ? "right" : "wrong (on macOS the system takes x18, which this code uses)");
    printf("  translated:       %s\n  on the processor: %s\n", got_t ? got_t : "(none)", got_n ? got_n : "(none)");

    // Work 2: 200,000 strings of 7 letters sorted, each comparison a call through a pointer.
    enum { COUNT = 200000 };
    char *fresh = malloc(COUNT * 8), *arr_t = (char *)heap + 0x100000, *arr_n = (char *)heap + 0x400000;
    uint64_t seed = 88172645463325252ull;
    for (int i = 0; i < COUNT * 8; i++) { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; fresh[i] = (i & 7) == 7 ? 0 : 'a' + seed % 26; }
    best_t = best_n = 1e9;
    memcpy(arr_t, fresh, COUNT * 8);
    t0 = now();
    guest_call(f_qsort, (uint64_t)arr_t, COUNT, 8, base + f_strcmp);
    first = now() - t0;
    for (int i = 0; i < 5; i++) { memcpy(arr_t, fresh, COUNT * 8); t0 = now(); guest_call(f_qsort, (uint64_t)arr_t, COUNT, 8, base + f_strcmp); double d = now() - t0; if (d < best_t) best_t = d; }
    for (int i = 0; i < 5; i++) { memcpy(arr_n, fresh, COUNT * 8); t0 = now(); ((void (*)(void *, uint64_t, uint64_t, uint64_t))n_qsort)(arr_n, COUNT, 8, n_strcmp); double d = now() - t0; if (d < best_n) best_n = d; }
    bool sorted = true;
    for (int i = 1; i < COUNT; i++) if (strcmp(arr_t + (i - 1) * 8, arr_t + i * 8) > 0) sorted = false;
    printf("qsort of 200,000 strings with strcmp: on the processor %.1f ms; translated %.1f ms (%.2f times), the first time %.1f ms; %s, %s\n",
           best_n * 1e3, best_t * 1e3, best_t / best_n, first * 1e3, sorted ? "sorted" : "NOT SORTED", !memcmp(arr_t, arr_n, COUNT * 8) ? "the same as on the processor" : "DIFFERS");
    printf("translated %llu guest instructions into %llu (%.0f%% longer); asked the runtime %llu times for a branch's target and %llu times for a jump through a register; entered the form that keeps x30 in memory at %llu places\n",
           (unsigned long long)translated_in, (unsigned long long)translated_out, 100.0 * (translated_out - translated_in) / translated_in, (unsigned long long)misses_direct, (unsigned long long)misses_indirect, (unsigned long long)data_entries);
    return 0;
}
