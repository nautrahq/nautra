// SPDX-License-Identifier: Apache-2.0
// Whether this system keeps x18 for a thread across system calls and being switched out.
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>

static volatile int stop;
static void *busy(void *arg) { volatile uint64_t x = 0; while (!stop) x++; return 0; }
static uint64_t get18(void) { uint64_t v; __asm__ volatile("mov %0, x18" : "=r"(v)); return v; }
static void set18(uint64_t v) { __asm__ volatile("mov x18, %0" : : "r"(v)); }

int main(void) {
    pthread_t others[16];
    for (int i = 0; i < 16; i++) pthread_create(&others[i], 0, busy, 0);
    uint64_t before = get18();
    uint64_t lost_spin = 0, lost_call = 0, turns = 0;
    time_t until = time(0) + 6;
    while (time(0) < until) {
        set18(0x1122334455667788ull);
        for (volatile int k = 0; k < 2000000; k++) {}
        if (get18() != 0x1122334455667788ull) lost_spin++;
        set18(0x1122334455667788ull);
        sched_yield();
        usleep(200);
        if (get18() != 0x1122334455667788ull) lost_call++;
        turns++;
    }
    stop = 1;
    printf("x18 at start %#llx; of %llu turns, lost while spinning beside 16 busy threads: %llu, lost across yield and sleep: %llu\n",
           (unsigned long long)before, (unsigned long long)turns, (unsigned long long)lost_spin, (unsigned long long)lost_call);
    return 0;
}
