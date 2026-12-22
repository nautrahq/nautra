// SPDX-License-Identifier: Apache-2.0
#ifdef __APPLE__
#define SYM(x) _##x
#else
#define SYM(x) x
#endif
// Enters code in the sandbox with its registers set as the verifier assumes, and
// takes the runtime call that ends it.
    .text
    .p2align 2
    .globl SYM(lfi_enter), SYM(lfi_leave)
// uint64_t lfi_enter(void *code, uint64_t base, void *ctx, uint64_t a0, uint64_t a1, uint64_t stack)
SYM(lfi_enter):
    stp x29, x30, [sp, #-96]!
    stp x19, x20, [sp, #16]
    stp x21, x22, [sp, #32]
    stp x23, x24, [sp, #48]
    stp x25, x26, [sp, #64]
    stp x27, x28, [sp, #80]
#ifdef __APPLE__
    adrp x9, _host_sp@PAGE
    mov x10, sp
    str x10, [x9, _host_sp@PAGEOFF]
#else
    adrp x9, host_sp
    mov x10, sp
    str x10, [x9, :lo12:host_sp]
#endif
    mov x9, x0
    mov x27, x1
    mov x25, x2
    mov x28, x1
    mov x0, x3
    mov x1, x4
    mov sp, x5
    mov x30, x9
    br x9
SYM(lfi_leave):
#ifdef __APPLE__
    adrp x9, _host_sp@PAGE
    ldr x10, [x9, _host_sp@PAGEOFF]
#else
    adrp x9, host_sp
    ldr x10, [x9, :lo12:host_sp]
#endif
    mov sp, x10
    ldp x19, x20, [sp, #16]
    ldp x21, x22, [sp, #32]
    ldp x23, x24, [sp, #48]
    ldp x25, x26, [sp, #64]
    ldp x27, x28, [sp, #80]
    ldp x29, x30, [sp], #96
    ret
