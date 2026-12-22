// SPDX-License-Identifier: Apache-2.0
// The blocks the prototype's C (core.c of probe/native-arm64) makes, over a program's
// memory given to it, laid out as the prototype's library lays its sandbox out.
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
// What runs on Linux is what is compared, wherever this is built.
#undef __APPLE__
#define LAYOUT_GIVEN
#define IN_TEXT_GIVEN
#define CACHE_VIEWS_GIVEN
#define SLOT_GIVEN
#define GIVES_UP
#define UPPER_HALF_IS_NOT_CODE
#define GUEST_HI 0x40000000u
#define SHADOW 0x40000000u
#define SHADOW_DATA 0x80000000u
#define CACHE_AT 0xC0000000u
#define CACHE_SIZE 0x10000000u
#define EOR_SHADOW 0x52020000u
#define EOR_SHADOW_DATA 0x52010000u
#define STUBS_MOST (1u << 23)
#define SWAP_REGISTERS
#define TMP_REGISTER 13
static uint32_t *tables, nothing_there, *origin, *lent_at, low, high;
static uint32_t *slot_in(uint32_t g, int mode) {
    if (g >= GUEST_HI) { nothing_there = 0; return &nothing_there; }
    return &tables[g / 4 + (mode ? GUEST_HI / 4 : 0)];
}
static bool in_text(uint32_t g) { return !(g & 3) && g >= low && g < high; }
#define NOTE_ORIGIN(word, g) (origin[word] = (g) | (uint32_t)mode)
#define NOTE_LENT(word, which) (lent_at[word] = (which))
#define NOTE_WAY_OUT(word, from) (origin[word] = (from), lent_at[word] = 0)
#define NOTE_NOTHING(word) (origin[word] = 0, lent_at[word] = 0)
static void writable(void) {}
static void executable(void) {}
struct ctx;
struct lending;
static uint32_t given_lendings;
#define LENDING_KEPT(l) ((void)(l), ++given_lendings)
#include "core.c"

static void *room(size_t n) { return mmap(0, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0); }
void c_open(const uint8_t *memory, uint32_t lo, uint32_t hi) {
    base = (uint64_t)memory;
    low = lo; high = hi;
    if (!tables) {
        tables = room(2 * (size_t)GUEST_HI); cache = room(CACHE_SIZE); origin = room(CACHE_SIZE); lent_at = room(CACHE_SIZE);
        stub_at = room(CACHE_SIZE); stubs = room((size_t)STUBS_MOST * sizeof *stubs);
    }
    used = 16;
}
// Everything made is forgotten; the instructions of it were between lo and hi.
void c_reset(uint32_t lo, uint32_t hi) {
    for (uint32_t k = 16; k <= used; k++) origin[k] = lent_at[k] = stub_at[k] = 0;
    memset(tables + lo / 4, 0, hi - lo);
    memset(tables + GUEST_HI / 4 + lo / 4, 0, hi - lo);
    used = 16; nstubs = 0; given_lendings = 0;
}
uint32_t c_translate(uint32_t g, int mode) { return translate(g, mode); }
uint32_t c_used(void) { return used; }
const uint32_t *c_cache(void) { return cache; }
uint32_t c_origin(uint32_t word) { return origin[word]; }
int c_lent(uint32_t word) { return lent_at[word] != 0; }
// Of the way out whose call returns to a word: 0 when there is none.
int c_way(uint32_t word, uint32_t out[7]) {
    if (!stub_at[word]) return 0;
    struct stub *s = &stubs[stub_at[word] - 1];
    uint32_t all[7] = {s->kind, s->mode, s->call, s->reg, s->target, s->site, s->cont};
    memcpy(out, all, sizeof all);
    return 1;
}
