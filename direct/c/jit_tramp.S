// SPDX-License-Identifier: Apache-2.0
// Into translated code and out of it. x25 holds the context throughout: the guest's
// registers when it is not running, and the host's while it is.
#ifdef __APPLE__
#define SYM(x) _##x
#else
#define SYM(x) x
#endif
#define G 32
#define GSP 280
#define NZCV 288
#define V 304
#define HOST 816
#define RESUME 920
#define REASON 928
#define LINK 936
#define BASE 1008
    .text
    .p2align 2
    .globl SYM(jit_enter), SYM(rt_direct), SYM(rt_indirect), SYM(rt_svc), SYM(rt_exit), SYM(rt_signal)
// uint64_t jit_enter(struct ctx *c): runs the guest from c->resume until it leaves through rt_exit.
SYM(jit_enter):
    add x9, x0, #HOST
    stp x19, x20, [x9]
    stp x21, x22, [x9, #16]
    stp x23, x24, [x9, #32]
    stp x25, x26, [x9, #48]
    stp x27, x28, [x9, #64]
    stp x29, x30, [x9, #80]
    mov x10, sp
    str x10, [x9, #96]
    stp d8, d9, [x9, #128]
    stp d10, d11, [x9, #144]
    stp d12, d13, [x9, #160]
    stp d14, d15, [x9, #176]
    mov x25, x0
    ldr x27, [x25, #BASE]
resume:
    add x9, x25, #V
    ldp q0, q1, [x9]
    ldp q2, q3, [x9, #32]
    ldp q4, q5, [x9, #64]
    ldp q6, q7, [x9, #96]
    ldp q8, q9, [x9, #128]
    ldp q10, q11, [x9, #160]
    ldp q12, q13, [x9, #192]
    ldp q14, q15, [x9, #224]
    ldp q16, q17, [x9, #256]
    ldp q18, q19, [x9, #288]
    ldp q20, q21, [x9, #320]
    ldp q22, q23, [x9, #352]
    ldp q24, q25, [x9, #384]
    ldp q26, q27, [x9, #416]
    ldp q28, q29, [x9, #448]
    ldp q30, q31, [x9, #480]
    ldr x9, [x25, #NZCV]
    msr nzcv, x9
    ldr x9, [x25, #GSP]
    mov sp, x9
    ldr x28, [x25, #RESUME]
    ldp x0, x1, [x25, #G]
    ldp x2, x3, [x25, #G+16]
    ldp x4, x5, [x25, #G+32]
    ldp x6, x7, [x25, #G+48]
    ldp x8, x9, [x25, #G+64]
    ldp x10, x11, [x25, #G+80]
    ldp x12, x13, [x25, #G+96]
    ldp x14, x15, [x25, #G+112]
    ldp x16, x17, [x25, #G+128]
#ifndef __APPLE__
    ldr x18, [x25, #G+144]
#endif
    ldr x19, [x25, #G+152]
    ldp x20, x21, [x25, #G+160]
    ldp x22, x23, [x25, #G+176]
    ldr x24, [x25, #G+192]
    ldr x26, [x25, #G+208]
    ldr x29, [x25, #G+232]
    ldr x30, [x25, #G+240]
    br x28

SYM(rt_direct):
    str x0, [x25, #G]
    mov x0, #0
    b leave
SYM(rt_indirect):
    str x0, [x25, #G]
    mov x0, #1
    b leave
SYM(rt_svc):
    str x0, [x25, #G]
    mov x0, #2
    b leave
SYM(rt_exit):
    str x0, [x25, #G]
    mov x0, #3
leave:
    str x0, [x25, #REASON]
    str x30, [x25, #LINK]
common:
    str x1, [x25, #G+8]
    stp x2, x3, [x25, #G+16]
    stp x4, x5, [x25, #G+32]
    stp x6, x7, [x25, #G+48]
    stp x8, x9, [x25, #G+64]
    stp x10, x11, [x25, #G+80]
    stp x12, x13, [x25, #G+96]
    stp x14, x15, [x25, #G+112]
    stp x16, x17, [x25, #G+128]
#ifndef __APPLE__
    str x18, [x25, #G+144]
#endif
    str x19, [x25, #G+152]
    stp x20, x21, [x25, #G+160]
    stp x22, x23, [x25, #G+176]
    str x24, [x25, #G+192]
    str x26, [x25, #G+208]
    str x29, [x25, #G+232]
    // A way out saved the guest's x30 on the stack before it called; a signal's did not.
    ldr x9, [x25, #LINK]
    cbz x9, 1f
    ldr x9, [sp], #16
    str x9, [x25, #G+240]
1:
    mov x9, sp
    str x9, [x25, #GSP]
    mrs x9, nzcv
    str x9, [x25, #NZCV]
    add x9, x25, #V
    stp q0, q1, [x9]
    stp q2, q3, [x9, #32]
    stp q4, q5, [x9, #64]
    stp q6, q7, [x9, #96]
    stp q8, q9, [x9, #128]
    stp q10, q11, [x9, #160]
    stp q12, q13, [x9, #192]
    stp q14, q15, [x9, #224]
    stp q16, q17, [x9, #256]
    stp q18, q19, [x9, #288]
    stp q20, q21, [x9, #320]
    stp q22, q23, [x9, #352]
    stp q24, q25, [x9, #384]
    stp q26, q27, [x9, #416]
    stp q28, q29, [x9, #448]
    stp q30, q31, [x9, #480]
    add x9, x25, #HOST
    ldr x10, [x9, #96]
    mov sp, x10
    mov x19, x25
    mov x0, x25
    bl SYM(jit_runtime)
    mov x25, x19
    ldr x27, [x25, #BASE]
    cbnz x0, resume
    ldr x0, [x25, #G]
    add x9, x25, #HOST
    ldr x10, [x9, #96]
    mov sp, x10
    ldp d8, d9, [x9, #128]
    ldp d10, d11, [x9, #144]
    ldp d12, d13, [x9, #160]
    ldp d14, d15, [x9, #176]
    ldp x19, x20, [x9]
    ldp x21, x22, [x9, #16]
    ldp x23, x24, [x9, #32]
    ldp x27, x28, [x9, #64]
    ldp x29, x30, [x9, #80]
    ldp x25, x26, [x9, #48]
    ret

// Where a signal's handler sends translated code that cannot go on: out to the runtime
// with every register as the guest left it, and no way out's address.
SYM(rt_signal):
    str x0, [x25, #G]
    mov x0, #4
    str x0, [x25, #REASON]
    str x30, [x25, #G+240]
    str xzr, [x25, #LINK]
    b common
