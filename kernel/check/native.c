// SPDX-License-Identifier: Apache-2.0
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#ifdef __APPLE__
#include <libkern/OSCacheControl.h>
#include <pthread.h>
#endif

struct state {
  uint64_t x[31];
  uint64_t nzcv;
  uint64_t back;
  uint64_t pad;
  uint64_t v[64];
};

__attribute__((naked)) static void enter(struct state *s, void *code) {
  __asm__ volatile(
      "stp x19, x20, [sp, #-176]!\n"
      "stp x21, x22, [sp, #16]\n"
      "stp x23, x24, [sp, #32]\n"
      "stp x25, x26, [sp, #48]\n"
      "stp x27, x28, [sp, #64]\n"
      "stp x29, x30, [sp, #80]\n"
      "stp d8, d9, [sp, #96]\n"
      "stp d10, d11, [sp, #112]\n"
      "stp d12, d13, [sp, #128]\n"
      "stp d14, d15, [sp, #144]\n"
      "blr x1\n"
      "ldp d14, d15, [sp, #144]\n"
      "ldp d12, d13, [sp, #128]\n"
      "ldp d10, d11, [sp, #112]\n"
      "ldp d8, d9, [sp, #96]\n"
      "ldp x29, x30, [sp, #80]\n"
      "ldp x27, x28, [sp, #64]\n"
      "ldp x25, x26, [sp, #48]\n"
      "ldp x23, x24, [sp, #32]\n"
      "ldp x21, x22, [sp, #16]\n"
      "ldp x19, x20, [sp], #176\n"
      "ret\n");
}

static uint32_t *code;
static int at;

static void emit(uint32_t w) { code[at++] = w; }
static uint32_t ldr_x(int t, int n, int off) { return 0xF9400000u | (uint32_t)(off / 8) << 10 | (uint32_t)n << 5 | (uint32_t)t; }
static uint32_t str_x(int t, int n, int off) { return 0xF9000000u | (uint32_t)(off / 8) << 10 | (uint32_t)n << 5 | (uint32_t)t; }
static uint32_t ldr_q(int t, int n, int off) { return 0x3DC00000u | (uint32_t)(off / 16) << 10 | (uint32_t)n << 5 | (uint32_t)t; }
static uint32_t str_q(int t, int n, int off) { return 0x3D800000u | (uint32_t)(off / 16) << 10 | (uint32_t)n << 5 | (uint32_t)t; }

static void build(uint32_t word) {
  at = 0;
  emit(0xD10083FF);
  emit(0xF90003E0);
  emit(str_x(30, 0, 256));
  emit(ldr_x(1, 0, 248));
  emit(0xD51B4201);
  for (int k = 0; k < 32; k++) emit(ldr_q(k, 0, 272 + k * 16));
  for (int k = 30; k >= 1; k--)
    if (k != 18) emit(ldr_x(k, 0, k * 8));
  emit(ldr_x(0, 0, 0));
  emit(word);
  emit(0xF90007E1);
  emit(0xF94003E1);
  emit(str_x(0, 1, 0));
  for (int k = 2; k <= 30; k++) emit(str_x(k, 1, k * 8));
  for (int k = 0; k < 32; k++) emit(str_q(k, 1, 272 + k * 16));
  emit(0xD53B4202);
  emit(str_x(2, 1, 248));
  emit(0xF94007E2);
  emit(str_x(2, 1, 8));
  emit(ldr_x(30, 1, 256));
  emit(0x910083FF);
  emit(0xD65F03C0);
}

// An instruction this processor lacks: the line says so and the next goes on.
static sigjmp_buf lacking;
static void illegal(int signal) {
  (void)signal;
  siglongjmp(lacking, 1);
}

int main(void) {
  signal(SIGILL, illegal);
#ifdef __APPLE__
  code = mmap(NULL, 1 << 16, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0);
#else
  code = mmap(NULL, 1 << 16, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
#endif
  if (code == MAP_FAILED) return 2;
  char line[8192];
  while (fgets(line, sizeof line, stdin)) {
    struct state s;
    memset(&s, 0, sizeof s);
    char *p = line;
    uint32_t word = (uint32_t)strtoull(p, &p, 10);
    for (int k = 0; k < 31; k++) s.x[k] = strtoull(p, &p, 10);
    s.nzcv = strtoull(p, &p, 10) << 28;
    for (int k = 0; k < 64; k++) s.v[k] = strtoull(p, &p, 10);
#ifdef __APPLE__
    pthread_jit_write_protect_np(0);
#endif
    build(word);
#ifdef __APPLE__
    pthread_jit_write_protect_np(1);
    sys_icache_invalidate(code, (size_t)at * 4);
#else
    __builtin___clear_cache((char *)code, (char *)(code + at));
#endif
    if (sigsetjmp(lacking, 1)) {
      printf("%u illegal\n", word);
      continue;
    }
    enter(&s, code);
    printf("%u", word);
    for (int k = 0; k < 31; k++) printf(" %llu", (unsigned long long)s.x[k]);
    printf(" %llu", (unsigned long long)(s.nzcv >> 28));
    for (int k = 0; k < 64; k++) printf(" %llu", (unsigned long long)s.v[k]);
    printf("\n");
    fflush(stdout);
  }
  return 0;
}
