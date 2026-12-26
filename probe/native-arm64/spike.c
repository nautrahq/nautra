// SPDX-License-Identifier: Apache-2.0
// Verifies machine code with the LFI verifier, places it in a 4 GiB sandbox on this
// machine at run time, runs it, and times it against the same loop unguarded.
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include "lfiv.h"

uint64_t host_sp;
uint64_t lfi_enter(void *code, uint64_t base, void *ctx, uint64_t a0, uint64_t a1, uint64_t stack);
void lfi_leave(void);
extern char guest_lfi[], guest_lfi_end[], guest_lfi2[], guest_lfi2_end[], guest_plain[], guest_plain_end[], guest_plain2[], guest_plain2_end[];
extern char c_tls[], c_svc[], c_subsp[], c_subsp_lfi[], c_push[], c_spload[], c_ret[], c_ret_bad[], c_br[], c_br_lfi[], c_blr_lfi[], c_x27[], c_x25[], c_x28[], c_atomic[], c_simd[], c_tls_lfi[], c_x18[], c_end[];

static char last[160];
static void said(char *msg, size_t n) { snprintf(last, sizeof last, "%s", msg); }
static struct LFIVOptions opts = {.box = LFI_BOX_FULL, .err = said};
static bool passes(char *from, char *to) {
    last[0] = 0;
    return lfiv_verify_arm64(from, (size_t)(to - from), 0x2000000, &opts);
}
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

int main(void) {
    const uint64_t G = 1ull << 32;
    char *all = mmap(NULL, 4 * G, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (all == MAP_FAILED) { perror("reserve"); return 1; }
    uint64_t base = ((uint64_t)all + 2 * G - 1) & ~(G - 1);
    printf("sandbox: 4 GiB at %#llx, 4 GiB unmapped on each side\n", (unsigned long long)base);

    // The page at the base holds where runtime calls go; the sandbox can only read it.
    uint64_t *table = mmap((void *)base, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    if (table == MAP_FAILED) { perror("table"); return 1; }
    table[0] = (uint64_t)lfi_leave;
    mprotect(table, 0x10000, PROT_READ);

    const uint64_t n = 1 << 20, data_at = 0x1000000, code_at = 0x2000000, stack_at = 0x3000000;
    uint64_t *data = mmap((void *)(base + data_at), n * 8, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    char *stack = mmap((void *)(base + stack_at), 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    if (data == MAP_FAILED || stack == MAP_FAILED) { perror("data"); return 1; }

    struct { char *name, *from, *to; bool guarded; } loops[] = {
        {"loop, one load, guest's own code", guest_plain, guest_plain_end, false},
        {"loop, one load, LFI form", guest_lfi, guest_lfi_end, true},
        {"loop, two loads and a store, guest's own code", guest_plain2, guest_plain2_end, false},
        {"loop, two loads and a store, LFI form", guest_lfi2, guest_lfi2_end, true},
    };
    char *code = mmap((void *)(base + code_at), 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    if (code == MAP_FAILED) { perror("code"); return 1; }
    size_t at = 0;
    char *placed[4];
    for (int i = 0; i < 4; i++) {
        size_t len = (size_t)(loops[i].to - loops[i].from);
        bool ok = passes(loops[i].from, loops[i].to);
        printf("verify %-48s %s%s%s\n", loops[i].name, ok ? "accepted" : "rejected", ok ? "" : ": ", ok ? "" : last);
        memcpy(code + at, loops[i].from, len);
        placed[i] = code + at;
        at += len;
    }
    if (mprotect(code, 0x10000, PROT_READ | PROT_EXEC) != 0) {
        printf("making the code executable failed: %s\n", strerror(errno));
        return 1;
    }
    __builtin___clear_cache(code, code + 0x10000);
    printf("code placed at run time and made executable: ok\n");

    for (int i = 0; i < 4; i++) {
        double best = 1e9;
        uint64_t got = 0;
        for (int round = 0; round < 7; round++) {
            for (uint64_t k = 0; k < n; k++) data[k] = k;
            double began = now();
            for (int rep = 0; rep < 100; rep++) {
                uint64_t a0 = loops[i].guarded ? data_at : base + data_at;
                got = lfi_enter(placed[i], base, &host_sp, a0, n, base + stack_at + 0x8000);
            }
            double took = now() - began;
            if (took < best) best = took;
        }
        printf("run    %-48s %.3f ns a turn (sum %llu)\n", loops[i].name, best * 1e9 / (100.0 * n), (unsigned long long)got);
    }

    struct { char *name, *from, *to; } cases[] = {
        {"mrs x0, tpidr_el0 (thread pointer)", c_tls, c_svc},
        {"ldr x0, [x25, #16] (thread pointer, LFI form)", c_tls_lfi, c_x18},
        {"svc #0 (system call)", c_svc, c_subsp},
        {"sub sp, sp, #32", c_subsp, c_subsp_lfi},
        {"sub x9, sp, #32; add sp, x27, w9, uxtw", c_subsp_lfi, c_push},
        {"stp x29, x30, [sp, #-16]!; guard x30", c_push, c_spload},
        {"ldr x0, [sp, #8]", c_spload, c_ret},
        {"ret", c_ret, c_ret_bad},
        {"mov x30, x1; ret", c_ret_bad, c_br},
        {"br x5", c_br, c_br_lfi},
        {"add x28, x27, w5, uxtw; br x28", c_br_lfi, c_blr_lfi},
        {"add x28, x27, w5, uxtw; blr x28", c_blr_lfi, c_x27},
        {"mov x27, x0", c_x27, c_x25},
        {"add x25, x25, #8", c_x25, c_x28},
        {"mov x28, x0", c_x28, c_atomic},
        {"ldxr, stxr, ldaddal through x28", c_atomic, c_simd},
        {"ldr q0 and ld1 through x28", c_simd, c_tls_lfi},
        {"mov x18, x0; ldr x1, [x27, w18, uxtw]", c_x18, c_end},
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        bool ok = passes(cases[i].from, cases[i].to);
        printf("case   %-48s %s%s%s\n", cases[i].name, ok ? "accepted" : "rejected", ok ? "" : ": ", ok ? "" : last);
    }
    return 0;
}
