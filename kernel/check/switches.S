// SPDX-License-Identifier: Apache-2.0
.equ SWITCHES, 256

.macro seen who, count
  ldr w1, [x21]
  cmp w1, #\who
  b.eq 8f
  mov w1, #\who
  str w1, [x21]
  ldr x2, [x22]
  add x3, x23, x2, lsl #4
  mov x4, #\who
  stp x4, \count, [x3]
  add x2, x2, #1
  str x2, [x22]
  cmp x2, #SWITCHES
  b.ge finish
8:
.endm

.text
.global _start
_start:
  adrp x21, owner
  add x21, x21, :lo12:owner
  adrp x22, logged
  add x22, x22, :lo12:logged
  adrp x23, log
  add x23, x23, :lo12:log
  mov x10, #0
  mov x12, #0
  movz x0, #0x0f00
  movk x0, #0x5, lsl #16
  adrp x1, stack_top
  add x1, x1, :lo12:stack_top
  mov x2, #0
  mov x3, #0
  mov x4, #0
  mov x8, #220
  svc #0
  cmp x0, #0
  b.lt failed
  cbz x0, second

first:
#ifdef WIDE
.rept 256
  mov x13, #2000
7:
  add x10, x10, #1
  seen 1, x10
  subs x13, x13, #1
  b.ne 7b
.endr
  b first
#else
  add x10, x10, #1
  seen 1, x10
  b first
#endif

second:
  add x12, x12, #1
.rept 400
  add x14, x14, x12
.endr
  seen 2, x12
  b second

finish:
  mov x0, #1
  mov x1, x23
  mov x2, #(SWITCHES * 16)
  mov x8, #64
  svc #0
  mov x0, #0
  mov x8, #94
  svc #0
failed:
  mov x0, #1
  mov x8, #94
  svc #0

.bss
.balign 16
owner:
  .skip 8
logged:
  .skip 8
.balign 16
log:
  .skip SWITCHES * 16 + 64
.balign 16
stack:
  .skip 65536
stack_top:
