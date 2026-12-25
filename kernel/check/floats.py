#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Instructions on floating-point numbers that translate.almd has, with registers for
kernel/check/translated.sh: python3 kernel/check/floats.py HOW_MANY SEED

Half the numbers are small and exact, or near one another, as sums that cancel and
ties need; the others lie where fpwasm.almd gives up, or anywhere."""
import random, struct, sys

r = random.Random(int(sys.argv[2]))


def double(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def single(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def small():
    return r.choice([-1, 1]) * r.randrange(1, 64) / r.choice([1, 2, 4, 8, 3])


def a_double():
    k, sign = r.random(), r.getrandbits(1) << 63
    if k < 0.08:
        return sign
    if k < 0.12:
        return r.choice([0x7FF << 52, 0xFFF << 52, 0x7FF8 << 48, 0xFFF8 << 48 | 5, 0x7FF << 52 | 1, (1 << 52) - 1, 1])
    if k < 0.45:
        return double(small())
    if k < 0.75:
        return sign | (1023 + r.randrange(-60, 60)) << 52 | (r.getrandbits(52) if r.random() < 0.6 else r.getrandbits(4) << r.randrange(0, 49))
    if k < 0.9:
        return sign | (1023 + r.choice([-450, 450, -900, 900, -500, 500]) + r.randrange(-3, 4)) << 52 | r.getrandbits(52)
    return r.getrandbits(64)


def a_single():
    k, sign = r.random(), r.getrandbits(1) << 31
    if k < 0.08:
        return sign
    if k < 0.12:
        return r.choice([0xFF << 23, 0x1FF << 23, 0x7FC00000, 0x7F800001, 0x007FFFFF, 1])
    if k < 0.45:
        return single(small())
    if k < 0.8:
        return sign | (127 + r.randrange(-30, 30)) << 23 | (r.getrandbits(23) if r.random() < 0.6 else r.getrandbits(3) << r.randrange(0, 20))
    return r.getrandbits(32)


def reg():
    return r.randrange(32)


# As (U, bit 23, opcode): FADD, FSUB, FMUL, FDIV, FMAX, FMIN, FMAXNM, FMINNM, FABD, FMLA, FMLS, FCMEQ, FCMGE, FCMGT.
SAME = [(0, 0, 26), (0, 1, 26), (1, 0, 27), (1, 0, 31), (0, 0, 30), (0, 1, 30), (0, 0, 24), (0, 1, 24), (1, 1, 26), (0, 0, 25), (0, 1, 25), (0, 0, 28), (1, 0, 28), (1, 1, 28)]
# FRINTN, FRINTP, FRINTM, FRINTZ, FRINTA, FSQRT, SCVTF, UCVTF, FCVTZS, FCVTZU.
MISC = [(0, 0, 24), (0, 1, 24), (0, 0, 25), (0, 1, 25), (1, 0, 24), (1, 1, 31), (0, 0, 29), (1, 0, 29), (0, 1, 27), (1, 1, 27)]


def word():
    """An instruction, and whether the numbers it takes are doubles."""
    k, wide, q, rest = r.randrange(14), r.getrandbits(1), r.getrandbits(1), reg() << 5 | reg()
    if k < 3:  # FMADD, FMSUB, FNMADD, FNMSUB
        return 0x1F000000 | wide << 22 | r.getrandbits(1) << 21 | reg() << 16 | r.getrandbits(1) << 15 | reg() << 10 | rest, wide
    if k == 3:  # FABD
        return 0x7EA0D400 | wide << 22 | reg() << 16 | rest, wide
    if k == 4:  # FMUL to FNMUL
        return 0x1E200800 | wide << 22 | reg() << 16 | r.randrange(9) << 12 | rest, wide
    if k == 5:  # FRINTA
        return 0x1E264000 | wide << 22 | rest, wide
    if k == 6:  # FCVTAS, FCVTAU; x18 and up are left alone
        return 0x1E240000 | r.getrandbits(1) << 31 | wide << 22 | r.getrandbits(1) << 16 | reg() << 5 | r.randrange(18), wide
    if k == 7:  # FCVTN, FCVTL
        return 0x0E616800 | q << 30 | wide << 12 | rest, not wide
    q |= wide
    if k < 11:
        u, a, op = r.choice(SAME)
        return 0x0E200400 | q << 30 | u << 29 | a << 23 | wide << 22 | reg() << 16 | op << 11 | rest, wide
    if k < 13:
        u, a, op = r.choice(MISC)
        return 0x0E200800 | q << 30 | u << 29 | a << 23 | wide << 22 | 1 << 21 | op << 12 | rest, wide
    # FMLA, FMLS and FMUL by one lane.
    return 0x0F800000 | q << 30 | wide << 22 | (0 if wide else r.getrandbits(1)) << 21 | reg() << 16 | r.choice([1, 5, 9]) << 12 | r.getrandbits(1) << 11 | rest, wide


def signed(v):
    return v - (1 << 64) if v >> 63 else v


for _ in range(int(sys.argv[1])):
    code, wide = word()
    vectors = [a_double() if wide or r.random() < 0.1 else a_single() | a_single() << 32 for _ in range(64)]
    print(code, *[signed(r.getrandbits(64)) for _ in range(31)], r.getrandbits(4), *map(signed, vectors), 81920)
