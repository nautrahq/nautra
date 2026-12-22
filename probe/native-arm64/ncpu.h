// SPDX-License-Identifier: Apache-2.0
// A guest's arm64 code run on the processor itself, inside a 4 GiB sandbox, every block
// of it translated into the form the LFI verifier takes and verified before it runs.
// One address space is one ncpu. Its memory is whoever owns the guest's: a file
// descriptor that holds the guest's pages, and a function that says where in it a page
// is. System calls, and whatever cannot be translated, are handed back to the caller.
// Linux arm64 only. One thread at a time may be inside ncpu_run.
#ifndef NCPU_H
#define NCPU_H
#include <stdint.h>

struct ncpu;

// Where the guest's 64 KiB page that starts at `page` is in the memory file: 1 with
// *offset set, 0 when the page has nothing behind it. It is called from a signal's
// handler too: it may read memory and nothing else.
typedef int (*ncpu_where)(void *arg, uint32_t page, uint64_t *offset);

// Registers as nautra's kernel keeps them: 128 words. x0..x30 at 0..30, the stack
// pointer at 31, pc at 32, the flags at 33 (N 8, Z 4, C 2, V 1), the thread pointer at
// 34, why it stopped at 35 and what about at 36, fpcr at 38, fpsr at 39, v0..v31 from 64.
enum { NCPU_PC = 32, NCPU_FLAGS = 33, NCPU_TLS = 34, NCPU_STOP = 35, NCPU_DETAIL = 36, NCPU_FPCR = 38, NCPU_FPSR = 39, NCPU_V = 64, NCPU_SYSTEM_CALL = 3 };

// 1 where this can run at all.
int ncpu_available(void);
// An address space whose pages are in memory_fd. 0 when it cannot be made.
struct ncpu *ncpu_open(int memory_fd, ncpu_where where, void *arg);
void ncpu_close(struct ncpu *cpu);
// Runs from the registers until the guest makes a system call (the registers then say
// so, with pc after it) or reaches something it cannot run. Returns how long it ran, as
// a count of instructions that is an estimate; 0 when it ran nothing: the instruction at
// pc is the caller's to run, by other means.
int64_t ncpu_run(struct ncpu *cpu, uint64_t *registers, int64_t budget);
// The guest's address that an instruction could not read or write when the last run
// ended at that instruction, or -1 when it ended for another reason.
int64_t ncpu_stopped_at(struct ncpu *cpu);
// The guest's pages from `guest` on are no longer where they were, or are gone.
void ncpu_pages_changed(struct ncpu *cpu, uint32_t guest, uint64_t length);
// The guest's code from `guest` on may have changed.
void ncpu_code_changed(struct ncpu *cpu, uint32_t guest, uint64_t length);
// What has been translated, for a line of statistics.
void ncpu_counts(struct ncpu *cpu, uint64_t counts[8]);
#endif
