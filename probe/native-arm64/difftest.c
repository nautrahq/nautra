// Runs each rewritten instruction beside the instruction it stands for, from the same
// registers and memory, and compares what both leave: registers, flags, vector
// registers, the stack pointer and memory. Instructions come from the ELF files named.
#define main rewrite_main
#include "rewrite.c"
#undef main
#include <setjmp.h>
#include <signal.h>
#include <time.h>

enum { H_X19 = 0, H_SP = 96, H_D8 = 104, G0 = 256, G_SP = 504, G_NZCV = 512, G_V = 528, STATE = 1040, SR = 17 };
static uint32_t stp_x(int a, int b, int nreg, int off) { return 0xa9000000u | ((uint32_t)(off / 8) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }
static uint32_t ldp_x(int a, int b, int nreg, int off) { return 0xa9400000u | ((uint32_t)(off / 8) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }
static uint32_t stp_q(int a, int b, int nreg, int off) { return 0xad000000u | ((uint32_t)(off / 16) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }
static uint32_t ldp_q(int a, int b, int nreg, int off) { return 0xad400000u | ((uint32_t)(off / 16) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }
static uint32_t stp_d(int a, int b, int nreg, int off) { return 0x6d000000u | ((uint32_t)(off / 8) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }
static uint32_t ldp_d(int a, int b, int nreg, int off) { return 0x6d400000u | ((uint32_t)(off / 8) & 0x7f) << 15 | b << 10 | nreg << 5 | a; }

// Code that gives the registers a test's values, runs what is under test, and takes
// what they hold afterwards. x17 carries the test's block throughout, and x18 is the
// system's, so neither is under test.
static int thunk(uint32_t *c, uint32_t *code, int count) {
    int k = 0;
    c[k++] = 0xaa0003e0u | SR;
    for (int r = 19; r < 30; r += 2) c[k++] = stp_x(r, r + 1, SR, H_X19 + (r - 19) * 8);
    c[k++] = 0x910003e9u; c[k++] = str_off(9, SR, H_SP);
    for (int r = 8; r < 16; r += 2) c[k++] = stp_d(r, r + 1, SR, H_D8 + (r - 8) * 8);
    for (int r = 0; r < 32; r += 2) c[k++] = ldp_q(r, r + 1, SR, G_V + r * 16);
    c[k++] = ldr_off(9, SR, G_NZCV); c[k++] = 0xd51b4209u;
    c[k++] = ldr_off(9, SR, G_SP); c[k++] = 0x9100013fu;
    for (int r = 0; r < 31; r++) if (r != SR && r != 18) c[k++] = ldr_off(r, SR, G0 + r * 8);
    for (int i = 0; i < count; i++) c[k++] = code[i];
    for (int r = 0; r < 31; r++) if (r != SR && r != 18) c[k++] = str_off(r, SR, G0 + r * 8);
    c[k++] = 0x910003e9u; c[k++] = str_off(9, SR, G_SP);
    c[k++] = 0xd53b4209u; c[k++] = str_off(9, SR, G_NZCV);
    for (int r = 0; r < 32; r += 2) c[k++] = stp_q(r, r + 1, SR, G_V + r * 16);
    c[k++] = ldr_off(9, SR, H_SP); c[k++] = 0x9100013fu;
    for (int r = 8; r < 16; r += 2) c[k++] = ldp_d(r, r + 1, SR, H_D8 + (r - 8) * 8);
    for (int r = 19; r < 30; r += 2) c[k++] = ldp_x(r, r + 1, SR, H_X19 + (r - 19) * 8);
    c[k++] = 0xd65f03c0u;
    return k;
}

static uint64_t seed = 0x9e3779b97f4a7c15ull;
static uint64_t rnd(void) { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; return seed; }

static sigjmp_buf out_of_it;
static void fault(int sig) { siglongjmp(out_of_it, sig); }

static bool testable(uint32_t w, struct Da64Inst *d) {
    int g = DA64_GROUP(d->mnem);
    if (d->mnem == DA64I_UNKNOWN || g == DA64G_BRANCH || g == DA64G_BCOND || g == DA64G_BRANCHREG || g == DA64G_CBZ || g == DA64G_TBZ) return false;
    if (d->mnem == DA64I_SVC || d->mnem == DA64I_BRK || d->mnem == DA64I_UDF || d->mnem == DA64I_MRS || d->mnem == DA64I_MSR || d->mnem == DA64I_SYS || d->mnem == DA64I_HVC || d->mnem == DA64I_SMC) return false;
    char text[128];
    da64_format(d, text);
    if (!strncmp(text, "ldx", 3) || !strncmp(text, "stx", 3) || !strncmp(text, "ldax", 4) || !strncmp(text, "stlx", 4)) return false;
    for (int o = 0; o < 5; o++) if (d->ops[o].type == DA_OP_RELADDR) return false;
    return !names(d, 17) && !names(d, 18);
}

static int cmp32(const void *a, const void *b) { uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b; return x < y ? -1 : x > y; }

int main(int argc, char **argv) {
    const uint64_t G = 1ull << 32;
    char *all = mmap(NULL, 4 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    uint64_t base = ((uint64_t)all + 2 * G - 1) & ~(G - 1);
    enum { WSZ = 0x18000 };
    uint8_t *win = mmap((void *)(base + 0x1000000), WSZ, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    uint64_t *block = mmap((void *)(base + 0x800000), 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    uint32_t *code = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    uint8_t *fresh = malloc(WSZ), *left = malloc(WSZ);
    static uint64_t ctx[8];
    ctx[2] = (uint64_t)block;
    for (int i = 0; i < WSZ; i++) fresh[i] = (uint8_t)rnd();
    struct sigaction sa = {.sa_handler = fault};
    sigaction(SIGSEGV, &sa, 0); sigaction(SIGBUS, &sa, 0); sigaction(SIGILL, &sa, 0); sigaction(SIGFPE, &sa, 0);

    // Every different instruction word of the files given.
    size_t cap = 1 << 22, count = 0;
    uint32_t *words = malloc(cap * 4);
    for (int f = 1; f < argc; f++) {
        int fd = open(argv[f], O_RDONLY);
        struct stat st;
        fstat(fd, &st);
        uint8_t *file = mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
        Elf64_Ehdr *eh = (Elf64_Ehdr *)file;
        Elf64_Shdr *sh = (Elf64_Shdr *)(file + eh->e_shoff);
        for (int s = 0; s < eh->e_shnum; s++) {
            if (!(sh[s].sh_flags & 4) || sh[s].sh_type != 1) continue;
            uint32_t *w = (uint32_t *)(file + sh[s].sh_offset);
            for (uint64_t i = 0; i < sh[s].sh_size / 4 && count < cap; i++) words[count++] = w[i];
        }
    }
    qsort(words, count, 4, cmp32);
    size_t uniq = 0;
    for (size_t i = 0; i < count; i++) if (!uniq || words[uniq - 1] != words[i]) words[uniq++] = words[i];

    uint64_t tested = 0, runs = 0, same = 0, link_as_address = 0, sp_as_address = 0, differ = 0, a_faulted = 0, b_faulted = 0, skipped = 0, unchanged = 0, shown = 0;
    static uint8_t sa_state[STATE], sb_state[STATE], init[STATE];
    for (size_t i = 0; i < uniq; i++) {
        uint32_t w = words[i];
        struct Da64Inst d;
        memset(&d, 0, sizeof d);
        da64_decode(w, &d);
        if (!testable(w, &d)) { skipped++; continue; }
        int kind = rewrite(w);
        if (kind == SAME) { unchanged++; continue; }
        if (kind != LONGER) { skipped++; continue; }
        uint32_t seq[64];
        int len = n;
        memcpy(seq, out, len * 4);
        mprotect(code, 0x10000, PROT_READ | PROT_WRITE);
        int ka = thunk(code, &w, 1);
        uint32_t *code_b = code + 0x1000;
        int kb = thunk(code_b, seq, len);
        mprotect(code, 0x10000, PROT_READ | PROT_EXEC);
        __builtin___clear_cache((char *)code, (char *)(code + ka));
        __builtin___clear_cache((char *)code_b, (char *)(code_b + kb));
        tested++;
        bool memory = false, writes_sp = d.ops[0].type == DA_OP_REGSP && (w & 31) == 31;
        // An instruction that reads the stack pointer as a value is rewritten to read the guest's:
        // the processor's without the sandbox's base. Its own run is given that value to read.
        bool reads_stack = false;
#ifdef TMP_REGISTER
        for (int o = 1; o < 5; o++) if (d.ops[o].type == DA_OP_REGSP && d.ops[o].reg == 31 && !writes_sp) reads_stack = true;
#endif
        for (int o = 0; o < 5; o++) if (is_mem(d.ops[o].type)) memory = true;
        for (int round = 0; round < 3; round++) {
            uint64_t *g = (uint64_t *)(init + G0);
            for (int r = 0; r < 31; r++) {
                uint64_t pick = rnd() % 10;
                g[r] = pick < 4 ? (uint64_t)win + 0x8000 + (rnd() % 0x800) * 8 : pick < 7 ? rnd() % 300 : rnd();
            }
            for (int o = 0; o < 5; o++) {
                if (!is_mem(d.ops[o].type)) continue;
                if (d.ops[o].reg < 31) g[d.ops[o].reg] = (uint64_t)win + 0x8000 + (rnd() % 0x800) * 8;
                if ((d.ops[o].type == DA_OP_MEMREG || d.ops[o].type == DA_OP_MEMREGPOST) && d.ops[o].memreg.offreg < 31 && d.ops[o].memreg.offreg != d.ops[o].reg) g[d.ops[o].memreg.offreg] = rnd() % 64;
            }
            if (writes_sp) for (int r = 0; r < 31; r++) if (names(&d, r) && rnd() % 4) g[r] = (uint64_t)win + 0x6000 + (rnd() % 64) * 16;
            *(uint64_t *)(init + G_SP) = (uint64_t)win + 0x6000 + (rnd() % 64) * 16;
            *(uint64_t *)(init + G_NZCV) = (rnd() & 0xf) << 28;
            for (int b = 0; b < 512; b++) init[G_V + b] = (uint8_t)rnd();
            runs++;
            // The instruction itself.
            memcpy(sa_state, init, STATE);
            if (reads_stack) *(uint64_t *)(sa_state + G_SP) = (uint32_t)*(uint64_t *)(init + G_SP);
            memcpy(win, fresh, WSZ);
            if (sigsetjmp(out_of_it, 1)) { a_faulted++; continue; }
            ((void (*)(void *))code)(sa_state);
            memcpy(left, win, WSZ);
            // What it was rewritten to: the kept registers' values are in the thread's block.
            memcpy(sb_state, init, STATE);
            uint64_t *gb = (uint64_t *)(sb_state + G0);
            for (int k = 0; k < KEPT; k++) block[home_of(kept[k]) / 8] = gb[kept[k]];
            gb[25] = (uint64_t)ctx; gb[27] = base; gb[28] = base;
#ifdef TMP_REGISTER
            // The translator's own register holds nothing the rewritten instruction may count on.
            gb[TMP_REGISTER] = rnd();
#endif
            memcpy(win, fresh, WSZ);
            if (sigsetjmp(out_of_it, 1)) {
                b_faulted++;
                if (shown++ < 25) { char t[128]; da64_format(&d, t); printf("  faulted when rewritten: %08x %s\n", w, t); }
                continue;
            }
            ((void (*)(void *))code_b)(sb_state);
            for (int k = 0; k < KEPT; k++) gb[kept[k]] = block[home_of(kept[k]) / 8];
            uint64_t *ga = (uint64_t *)(sa_state + G0);
            uint64_t spa = *(uint64_t *)(sa_state + G_SP), spb = *(uint64_t *)(sb_state + G_SP), sp0 = *(uint64_t *)(init + G_SP);
            if (reads_stack && spb == base + (spa & 0xffffffffu)) spa = spb;
            const char *what = 0;
            bool lr_addr = false, sp_addr = false;
            for (int r = 0; r < 31 && !what; r++) {
                if (r == 17 || r == 18 || ga[r] == gb[r]) continue;
                if (r == 30 && gb[r] == base + (ga[r] & 0xffffffff)) { lr_addr = true; continue; }
                what = "a register";
            }
            if (!what && spa != spb) { if (spb == base + (spa & 0xffffffff)) sp_addr = true; else what = "the stack pointer"; }
            if (!what && *(uint64_t *)(sa_state + G_NZCV) != *(uint64_t *)(sb_state + G_NZCV)) what = "the flags";
            if (!what && memcmp(sa_state + G_V, sb_state + G_V, 512)) what = "a vector register";
            if (!what && !sp_addr) {
                // Below the stack pointer nothing is kept; a rewritten change of the stack pointer also writes what it passes.
                uint64_t low = (spa < sp0 ? spa : sp0) - 64, high = writes_sp && !memory ? (spa > sp0 ? spa : sp0) : (spa < sp0 ? spa : sp0);
                for (uint64_t at = 0; at < WSZ && !what; at++) {
                    uint64_t addr = (uint64_t)win + at;
                    if (addr >= low && addr < high) continue;
                    if (win[at] != left[at]) what = "memory";
                }
            }
            if (what) {
                differ++;
                if (shown++ < 25) {
                    char t[128];
                    da64_format(&d, t);
                    printf("  differs in %s: %08x %s  ->", what, w, t);
                    for (int q = 0; q < len && q < 14; q++) { struct Da64Inst e; da64_decode(seq[q], &e); da64_format(&e, t); printf(" [%s]", t); }
                    printf("\n");
                }
            } else if (lr_addr) link_as_address++;
            else if (sp_addr) sp_as_address++;
            else same++;
        }
    }
    printf("different instruction words: %zu; left as they are %llu; rewritten and run %llu; not run here (branches, system instructions, pc-relative, x17 or x18) %llu\n", uniq, (unsigned long long)unchanged, (unsigned long long)tested, (unsigned long long)skipped);
    printf("runs %llu: the same %llu; the same but for x30 made an address %llu; the same but for the stack pointer made an address %llu; the instruction itself faulted %llu\n", (unsigned long long)runs, (unsigned long long)same, (unsigned long long)link_as_address, (unsigned long long)sp_as_address, (unsigned long long)a_faulted);
    printf("differ %llu; faulted only when rewritten %llu\n", (unsigned long long)differ, (unsigned long long)b_faulted);
    return differ || b_faulted ? 1 : 0;
}
