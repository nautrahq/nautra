#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import collections, pathlib, random, re, subprocess, sys

only_lines = sys.argv[1] == "--lines"
native, ours = (None, None) if only_lines else (sys.argv[1], sys.argv[2])
binaries = sys.argv[2:] if only_lines else sys.argv[3:]
skip_names = re.compile(r"^(b|bl|br|blr|ret|cbz|cbnz|tbz|tbnz|b\..*|ld.*|st.*|prfm.*|cas.*|swp.*|mrs|msr|svc|hint|nop|dmb|dsb|isb|dc|ic|brk|hlt|udf|yield|bti|pac.*|aut.*|xpac.*|adr|adrp|sys|sysl|tlbi|at|clrex|sev.*|wf.*|esb|csdb|ssbb|pssbb|sb|retaa|retab|eret.*)$")
skip_operands = re.compile(r"\b(sp|wsp|x18|w18)\b")

sealed_forms = [(0xFFFFCC00, 0x4E284800), (0xBFE0FC00, 0x0EE0E000), (0xFFE0CC00, 0x5E004000), (0xFFE0FC00, 0x5E006000), (0xFFFFFC00, 0x5E282800)]


def sealed(word):
    return any(word & mask == value for mask, value in sealed_forms)


words = {}
for b in binaries:
    out = subprocess.run(["objdump", "-d", b], capture_output=True, text=True).stdout
    for line in out.splitlines():
        m = re.match(r"\s*[0-9a-f]+:\s+([0-9a-f]{8})\s+(\S+)\s*(.*)", line)
        if not m:
            continue
        word, name, operands = int(m.group(1), 16), m.group(2), m.group(3)
        if (skip_names.match(name) or skip_operands.search(operands) or name.startswith(".")) and not sealed(word):
            continue
        words.setdefault(word, f"{name} {operands}".strip())


def three_different():
    pick = random.Random(20261214)
    for u in (0, 1):
        for opcode in range(15):
            for size in range(4):
                if size == 3 and not (u == 0 and opcode == 14):
                    continue
                if opcode in (9, 11, 13) and not (u == 0 and size in (1, 2)):
                    continue
                if opcode == 14 and not (u == 0 and size in (0, 3)):
                    continue
                for q in (0, 1):
                    for _ in range(2):
                        d, n, m = pick.randrange(32), pick.randrange(32), pick.randrange(32)
                        yield (q << 30) | (u << 29) | (0b01110 << 24) | (size << 22) | (1 << 21) | (m << 16) | (opcode << 12) | (n << 5) | d, f"different u{u} opcode{opcode} size{size} q{q}"


def three_same():
    pick = random.Random(20261215)
    for u in (0, 1):
        for opcode in range(24):
            for size in range(4):
                if opcode == 19 and u == 1 and size != 0:
                    continue
                if opcode == 22 and size not in (1, 2):
                    continue
                if opcode == 23 and u == 1:
                    continue
                if size == 3 and opcode not in (1, 3, 5, 6, 7, 8, 9, 10, 11, 16, 17, 23):
                    continue
                for q in (0, 1):
                    if size == 3 and q == 0 and opcode != 3:
                        continue
                    for _ in range(2):
                        d, n, m = pick.randrange(32), pick.randrange(32), pick.randrange(32)
                        yield (q << 30) | (u << 29) | (0b01110 << 24) | (size << 22) | (1 << 21) | (m << 16) | (opcode << 11) | (1 << 10) | (n << 5) | d, f"same u{u} opcode{opcode} size{size} q{q}"


def shift_immediate():
    pick = random.Random(20261216)
    both = (0, 1)
    forms = [(u, op) for op in (0, 2, 4, 6, 14, 18, 19, 20, 28, 31) for u in both] + [(1, 8), (0, 10), (1, 10), (1, 12), (0, 16), (1, 16), (0, 17), (1, 17)]
    for u, opcode in forms:
        for immh in range(1, 16):
            if opcode in (16, 17, 18, 19, 20) and immh >= 8:
                continue
            if opcode in (28, 31) and immh < 4:
                continue
            for q in (0, 1):
                if immh >= 8 and q == 0 and opcode not in (16, 17, 18, 19, 20):
                    continue
                for _ in range(2):
                    immb, d, n = pick.randrange(8), pick.randrange(32), pick.randrange(32)
                    yield (q << 30) | (u << 29) | (0b011110 << 23) | (immh << 19) | (immb << 16) | (opcode << 11) | (1 << 10) | (n << 5) | d, f"shift u{u} opcode{opcode} immh{immh} q{q}"


def by_element():
    pick = random.Random(20261217)
    integer = [(0, 8), (1, 0), (1, 4), (0, 12), (0, 13), (1, 13), (1, 15), (0, 2), (1, 2), (0, 3), (0, 6), (1, 6), (0, 7), (0, 10), (1, 10), (0, 11)]
    forms = [(u, op, size) for u, op in integer for size in (1, 2)] + [(0, 14, 2), (1, 14, 2)] + [(u, op, size) for u, op in ((0, 1), (0, 5), (0, 9), (1, 9)) for size in (2, 3)]
    for u, opcode, size in forms:
        for q in (0, 1):
            if size == 3 and q == 0:
                continue
            for _ in range(4):
                l = 0 if size == 3 else pick.randrange(2)
                m4, rm, h, d, n = pick.randrange(2), pick.randrange(16), pick.randrange(2), pick.randrange(32), pick.randrange(32)
                yield (q << 30) | (u << 29) | (0b01111 << 24) | (size << 22) | (l << 21) | (m4 << 20) | (rm << 16) | (opcode << 12) | (h << 11) | (n << 5) | d, f"element u{u} opcode{opcode} size{size} q{q}"


def two_register_misc():
    pick = random.Random(20261218)
    s012, s0123 = (0, 1, 2), (0, 1, 2, 3)
    integer = [(0, 0, s012), (1, 0, (0, 1)), (0, 1, (0,)), (0, 2, s012), (1, 2, s012), (0, 3, s0123), (1, 3, s0123), (0, 4, s012), (1, 4, s012), (0, 5, (0,)), (1, 5, (0, 1)),
               (0, 6, s012), (1, 6, s012), (0, 7, s0123), (1, 7, s0123), (0, 8, s0123), (1, 8, s0123), (0, 9, s0123), (1, 9, s0123), (0, 10, s0123), (0, 11, s0123), (1, 11, s0123),
               (0, 18, s012), (1, 18, s012), (1, 19, s012), (0, 20, s012), (1, 20, s012)]
    fp = [(0, 26, 0), (0, 27, 0), (0, 28, 0), (0, 29, 0), (0, 26, 1), (0, 27, 1), (1, 26, 0), (1, 27, 0), (1, 28, 0), (1, 29, 0), (1, 26, 1), (1, 27, 1),
          (0, 24, 0), (0, 25, 0), (0, 24, 1), (0, 25, 1), (1, 24, 0), (1, 25, 0), (1, 25, 1), (1, 31, 1), (0, 12, 1), (0, 13, 1), (0, 14, 1), (1, 12, 1), (1, 13, 1), (0, 15, 1), (1, 15, 1)]
    forms = [(u, op, size, False) for u, op, sizes in integer for size in sizes] + [(u, op, a * 2 + sz, True) for u, op, a in fp for sz in (0, 1)] + [(0, 22, 1, False), (1, 22, 1, False), (0, 23, 1, False)]
    for u, opcode, size, floating in forms:
        for q in (0, 1):
            if size == 3 and q == 0 and opcode not in (18, 19, 20, 22, 23):
                continue
            if floating and size & 1 and q == 0:
                continue
            if opcode in (22, 23) or (u, opcode) in ((0, 18), (1, 18), (1, 19), (0, 20), (1, 20)):
                if size == 3:
                    continue
            for _ in range(3):
                d, n = pick.randrange(32), pick.randrange(32)
                yield (q << 30) | (u << 29) | (0b01110 << 24) | (size << 22) | (0b10000 << 17) | (opcode << 12) | (0b10 << 10) | (n << 5) | d, f"misc u{u} opcode{opcode} size{size} q{q}"


def across_lanes():
    pick = random.Random(20261219)
    forms = [(u, op, size) for u, op in ((0, 3), (1, 3), (0, 10), (1, 10), (0, 26), (1, 26), (0, 27)) for size in (0, 1, 2)] + [(1, op, size) for op in (12, 15) for size in (0, 2)]
    for u, opcode, size in forms:
        for q in (0, 1):
            if (size == 2 or opcode in (12, 15)) and q == 0:
                continue
            for _ in range(3):
                d, n = pick.randrange(32), pick.randrange(32)
                yield (q << 30) | (u << 29) | (0b01110 << 24) | (size << 22) | (0b11000 << 17) | (opcode << 12) | (0b10 << 10) | (n << 5) | d, f"across u{u} opcode{opcode} size{size} q{q}"


def scalar_floating():
    pick = random.Random(20261220)
    gpr = [r for r in range(32) if r != 18]
    def regs():
        return pick.randrange(32), pick.randrange(32), pick.randrange(32)
    for t in (0, 1):
        base = (0b11110 << 24) | (t << 22) | (1 << 21)
        for op in [0, 1, 2, 3, 8, 9, 10, 11, 12, 14, 15, 7] + ([4] if t == 1 else [5]):
            for _ in range(3):
                d, n, _m = regs()
                yield base | (op << 15) | (0b10000 << 10) | (n << 5) | d, f"fp1 t{t} op{op}"
        for op in range(9):
            for _ in range(3):
                d, n, m = regs()
                yield base | (m << 16) | (op << 12) | (0b10 << 10) | (n << 5) | d, f"fp2 t{t} op{op}"
        for opc2 in (0, 8, 16, 24):
            for _ in range(3):
                _d, n, m = regs()
                yield base | ((0 if opc2 & 8 else m) << 16) | (0b1000 << 10) | (n << 5) | opc2, f"fcmp t{t} {opc2}"
        for c in range(16):
            d, n, m = regs()
            yield base | (m << 16) | (c << 12) | (0b11 << 10) | (n << 5) | d, f"fcsel t{t} c{c}"
        for _ in range(4):
            d, _n, _m = regs()
            yield base | (pick.randrange(256) << 13) | (0b100 << 10) | d, f"fmov t{t} imm"
        for sf in (0, 1):
            for rmode, opcode in [(0, 2), (0, 3), (0, 4), (0, 5)] + [(r, o) for r in range(4) for o in (0, 1)] + ([(0, 6), (0, 7)] if sf == t else []):
                for _ in range(3):
                    d, n = pick.choice(gpr), pick.choice(gpr)
                    yield (sf << 31) | base | (rmode << 19) | (opcode << 16) | (n << 5) | d, f"fcvt sf{sf} t{t} {rmode} {opcode}"
        for o1 in (0, 1):
            for o0 in (0, 1):
                for _ in range(3):
                    d, n, m = regs()
                    yield (0b11111 << 24) | (t << 22) | (o1 << 21) | (m << 16) | (o0 << 15) | (pick.randrange(32) << 10) | (n << 5) | d, f"fmadd t{t} {o1}{o0}"
    for sf in (0, 1):
        for t in (0, 1):
            for rmode, opcode in ((3, 0), (3, 1), (0, 2), (0, 3)):
                for scale in (0, 1, 31, 32, 63) if sf else (32, 33, 63):
                    yield (sf << 31) | (0b11110 << 24) | (t << 22) | (rmode << 19) | (opcode << 16) | (scale << 10) | (pick.choice(gpr[:-1]) << 5) | pick.choice(gpr[:-1]), f"fixed sf{sf} t{t} {rmode} {opcode} {scale}"
    for u in (0, 1):
        for _ in range(3):
            d, n, m = regs()
            yield (1 << 30) | (u << 29) | (0b11110 << 24) | (3 << 22) | (1 << 21) | (m << 16) | (16 << 11) | (1 << 10) | (n << 5) | d, f"scalar add u{u}"
        for sz in (0, 1):
            for size, opcode in ((sz, 29), (2 | sz, 27)):
                for _ in range(3):
                    d, n, _m = regs()
                    yield (1 << 30) | (u << 29) | (0b11110 << 24) | (size << 22) | (0b10000 << 17) | (opcode << 12) | (0b10 << 10) | (n << 5) | d, f"scalar convert u{u} size{size} op{opcode}"


def vector_floating():
    pick = random.Random(20261221)
    def regs():
        return pick.randrange(32), pick.randrange(32), pick.randrange(32)
    same = {(0, 0): (24, 25, 26, 27, 28, 30, 31), (0, 1): (24, 25, 26, 30, 31), (1, 0): (24, 26, 27, 28, 29, 30, 31), (1, 1): (24, 26, 28, 29, 30)}
    alone = {(0, 0): (27, 28, 31), (0, 1): (31,), (1, 0): (28, 29), (1, 1): (26, 28, 29)}
    for (u, a), opcodes in same.items():
        for opcode in opcodes:
            for sz in (0, 1):
                for q in (0, 1):
                    if sz == 1 and q == 0:
                        continue
                    for _ in range(3):
                        d, n, m = regs()
                        yield (q << 30) | (u << 29) | (0b01110 << 24) | (a << 23) | (sz << 22) | (1 << 21) | (m << 16) | (opcode << 11) | (1 << 10) | (n << 5) | d, f"vfp u{u} a{a} opcode{opcode} sz{sz} q{q}"
    for (u, a), opcodes in alone.items():
        for opcode in opcodes:
            for sz in (0, 1):
                for _ in range(3):
                    d, n, m = regs()
                    yield (1 << 30) | (u << 29) | (0b11110 << 24) | (a << 23) | (sz << 22) | (1 << 21) | (m << 16) | (opcode << 11) | (1 << 10) | (n << 5) | d, f"sfp u{u} a{a} opcode{opcode} sz{sz}"
    for a, opcode in ((0, 12), (1, 12), (0, 13), (0, 15), (1, 15)):
        for sz in (0, 1):
            for _ in range(3):
                d, n, _m = regs()
                yield (3 << 29) | (0b11110 << 24) | (a << 23) | (sz << 22) | (0b11000 << 17) | (opcode << 12) | (2 << 10) | (n << 5) | d, f"pair a{a} opcode{opcode} sz{sz}"
    for u, opcode, sizes in ((0, 28, (2,)), (1, 28, (2,)), (0, 29, (2, 3)), (1, 29, (2, 3))):
        for size in sizes:
            for q in (0, 1):
                if size == 3 and q == 0:
                    continue
                for _ in range(8):
                    d, n, _m = regs()
                    yield (q << 30) | (u << 29) | (0b01110 << 24) | (size << 22) | (0b10000 << 17) | (opcode << 12) | (2 << 10) | (n << 5) | d, f"estimate u{u} opcode{opcode} size{size} q{q}"


def halves():
    pick = random.Random(20261223)
    for op in (4, 5):
        for _ in range(8):
            yield (0b11110 << 24) | (3 << 22) | (1 << 21) | (op << 15) | (0b10000 << 10) | (pick.randrange(32) << 5) | pick.randrange(32), f"half op{op}"
    for opcode in (22, 23):
        for q in (0, 1):
            for _ in range(8):
                yield (q << 30) | (0b01110 << 24) | (0b10000 << 17) | (opcode << 12) | (2 << 10) | (pick.randrange(32) << 5) | pick.randrange(32), f"halves opcode{opcode} q{q}"


def scalar_rest():
    pick = random.Random(20261222)
    def regs():
        return pick.randrange(32), pick.randrange(32), pick.randrange(32)
    for u in (0, 1):
        for opcode in (1, 5, 6, 7, 8, 9, 10, 11, 16, 17, 22):
            for size in range(4):
                if (opcode in (6, 7, 8, 10, 16, 17) and size != 3) or (opcode == 22 and size not in (1, 2)):
                    continue
                for _ in range(3):
                    d, n, m = regs()
                    yield (1 << 30) | (u << 29) | (0b11110 << 24) | (size << 22) | (1 << 21) | (m << 16) | (opcode << 11) | (1 << 10) | (n << 5) | d, f"salone u{u} opcode{opcode} size{size}"
    for opcode in (9, 11, 13):
        for size in (1, 2):
            for _ in range(3):
                d, n, m = regs()
                yield (1 << 30) | (0b11110 << 24) | (size << 22) | (1 << 21) | (m << 16) | (opcode << 12) | (n << 5) | d, f"slong opcode{opcode} size{size}"
    elements = [(u, op, size) for u, op in ((0, 12), (0, 13), (1, 13), (1, 15), (0, 3), (0, 7), (0, 11)) for size in (1, 2)] + [(u, op, size) for u, op in ((0, 1), (0, 5), (0, 9), (1, 9)) for size in (2, 3)]
    for u, opcode, size in elements:
        for _ in range(4):
            d, n, m = regs()
            yield (1 << 30) | (u << 29) | (0b11111 << 24) | (size << 22) | ((0 if size == 3 else pick.randrange(2)) << 21) | (m << 16) | (opcode << 12) | (pick.randrange(2) << 11) | (n << 5) | d, f"selement u{u} opcode{opcode} size{size}"
    misc = [(u, op, size) for u in (0, 1) for op in (3, 7) for size in range(4)] + [(u, op, 3) for u, op in ((0, 8), (1, 8), (0, 9), (1, 9), (0, 10), (0, 11), (1, 11))]
    misc += [(u, op, size) for u, op in ((0, 20), (1, 20), (1, 18)) for size in range(3)] + [(1, 22, 1)]
    misc += [(u, op, size) for u in (0, 1) for op, sizes in ((26, range(4)), (27, range(4)), (28, (0, 1)), (29, range(4)), (12, (2, 3)), (13, (2, 3))) for size in sizes] + [(0, 14, 2), (0, 14, 3), (0, 31, 2), (0, 31, 3)]
    for u, opcode, size in misc:
        for _ in range(4):
            d, n, _m = regs()
            yield (1 << 30) | (u << 29) | (0b11110 << 24) | (size << 22) | (0b10000 << 17) | (opcode << 12) | (2 << 10) | (n << 5) | d, f"smisc u{u} opcode{opcode} size{size}"


def lanes_moved():
    pick = random.Random(20261224)
    gpr = [r for r in range(32) if r != 18]
    for size in range(4):
        for index in range(16 >> size):
            imm5 = (index << (size + 1)) | (1 << size)
            for _ in range(2):
                yield 0x4E001C00 | (imm5 << 16) | (pick.choice(gpr) << 5) | pick.randrange(32), f"insert x size{size} lane{index}"
                yield 0x5E000400 | (imm5 << 16) | (pick.randrange(32) << 5) | pick.randrange(32), f"take size{size} lane{index}"
            for source in range(16 >> size):
                yield 0x6E000400 | (imm5 << 16) | (source << size << 11) | (pick.randrange(32) << 5) | pick.randrange(32), f"insert lane size{size} lane{index} from{source}"
            same = pick.randrange(32)
            yield 0x6E000400 | (imm5 << 16) | (pick.randrange(16 >> size) << size << 11) | (same << 5) | same, f"insert lane size{size} lane{index} same"
    for q in (0, 1):
        for size in range(3):
            for same in (False, True):
                n = pick.randrange(32)
                d = n if same else pick.randrange(32)
                if size < 2 or q == 1:
                    yield (q << 30) | 0x0E31B800 | (size << 22) | (n << 5) | d, f"add across size{size} q{q}"
                yield (q << 30) | 0x0E212800 | (size << 22) | (n << 5) | d, f"narrow size{size} q{q}"
                yield (q << 30) | 0x2E201C00 | (size + 1 << 22) | (pick.randrange(32) << 16) | (n << 5) | d, f"choose size{size + 1} q{q}"
                yield (q << 30) | 0x2E201C00 | (size + 1 << 22) | (d << 16) | (n << 5) | d, f"choose size{size + 1} q{q} same"
    for _ in range(6):
        yield 0x5EF1B800 | (pick.randrange(32) << 5) | pick.randrange(32), "pair add"
    for amount in (0, 1, 7, 8, 31, 32, 33, 63):
        yield 0x5F400400 | (amount << 16) | (10 << 11) | (pick.randrange(32) << 5) | pick.randrange(32), f"left {amount}"
        yield 0x7F400400 | (amount << 16) | (pick.randrange(32) << 5) | pick.randrange(32), f"right {64 - amount}"
    for word in (0x5EF1BBFE, 0x7EE08BFF, 0x7EE08BDE, 0x2EA0BBFF, 0x2EA0BBFD, 0x6E202BFF, 0x4E181C1F, 0x4E181CBE, 0x4E181CBF, 0x4E0C1D3C, 0x4E0C1D5F, 0x4E0C1C3F,
                 0x0E205BFF, 0x0E205BFE, 0x0E205BDF, 0x6E0307DF, 0x5E1807DD, 0x0EBEBFDF, 0x6EE347E3, 0x0F2157FE, 0x2F3F07FF, 0x2F3F07FE, 0x4E71BBFF, 0x0E31BBFF, 0x0E31BBDE, 0x6EBD1FDF, 0x0EA12821):
        yield word, "in Ruby on Rails"


generated = set()
for word, text in list(vector_floating()) + list(scalar_rest()) + list(scalar_floating()) + list(halves()) + list(lanes_moved()):
    generated.add(word)
    words.setdefault(word, text)
for word, text in list(three_different()) + list(three_same()) + list(shift_immediate()) + list(by_element()) + list(two_register_misc()) + list(across_lanes()):
    words.setdefault(word, text)

rng = random.Random(20261212)
edges = [0, 1, 2, 31, 32, 63, 64, 255, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0x7FFFFFFFFFFFFFFF, 0x8000000000000000, 0xFFFFFFFFFFFFFFFF]
floats = [0x3FF0000000000000, 0xBFF8000000000000, 0x7FF0000000000000, 0x0000000000000001, 0x4045000000000000, 0x3F800000, 0x40490FDB, 0xC0000000BF800000]

def value(kind):
    r = rng.random()
    if kind == "v" and r < 0.3:
        return rng.choice(floats)
    if r < 0.35:
        return rng.choice(edges)
    if r < 0.6:
        return rng.getrandbits(8)
    return rng.getrandbits(64)

doubles = [0, 1 << 63, 0x3FF0000000000000, 0xBFF0000000000000, 0x7FF0000000000000, 0xFFF0000000000000, 0x7FF8000000000000, 0xFFF8000000000123, 0x7FF0000000000001, 0xFFF4000000000000, 1, 0x000FFFFFFFFFFFFF, 0x8010000000000000, 0x7FEFFFFFFFFFFFFF, 0x4008000000000000]
singles = [0, 1 << 31, 0x3F800000, 0xBF800000, 0x7F800000, 0xFF800000, 0x7FC00000, 0xFFC00123, 0x7F800001, 0xFFA00000, 1, 0x007FFFFF, 0x80800000, 0x7F7FFFFF, 0x40400000]

def floating_value():
    r = rng.random()
    if r < 0.25:
        return rng.choice(doubles)
    if r < 0.5:
        return rng.choice(singles) | (rng.choice(singles) << 32)
    if r < 0.65:
        return (rng.getrandbits(1) << 63) | (rng.randrange(1010, 1036) << 52) | rng.getrandbits(52)
    if r < 0.85:
        return sum(((rng.getrandbits(1) << 31) | (rng.randrange(117, 139) << 23) | rng.getrandbits(23)) << s for s in (0, 32))
    return rng.getrandbits(64)

lines = []
for word in sorted(words):
    rng.seed(word * 2654435761 + 20261212)
    fused = words[word].split()[0] in ("fmadd", "fmsub", "fnmadd", "fnmsub")
    for turn in range(200 if fused else 40 if word in generated else 3):
        state = [value("x") for _ in range(31)] + [rng.getrandbits(4)] + [floating_value() if fused and turn % 2 or word in generated else value("v") for _ in range(64)]
        lines.append(" ".join(str(n - (1 << 64) if n >= (1 << 63) else n) for n in [word] + state))
text = "\n".join(lines) + "\n"
if only_lines:
    sys.stdout.write(text)
    sys.exit(0)
hw = subprocess.run([native], input=text, capture_output=True, text=True).stdout.splitlines()
mine = subprocess.run([ours], input=text, capture_output=True, text=True).stdout.splitlines()

def norm(line):
    p = line.split()
    if len(p) > 2 and p[1] == "stop":
        return p
    return [str(int(n) % (1 << 64)) for n in p]

bad = collections.OrderedDict()
names = ["x%d" % k for k in range(31)] + ["nzcv"] + ["v%d.%s" % (k // 2, "lo" if k % 2 == 0 else "hi") for k in range(64)]
for given, a, b in zip(lines, hw, mine):
    a, b = norm(a), norm(b)
    if a == b:
        continue
    if len(b) == 3 and b[1] == "stop":
        diff = f"stopped ({b[2]})"
    else:
        diffs = [f"{names[k]}: cpu {a[k + 1]} ours {b[k + 1]}" for k in range(len(names)) if k != 18 and a[k + 1] != b[k + 1]]
        if not diffs:
            continue
        diff = "; ".join(diffs[:3])
    word = int(given.split()[0])
    bad.setdefault(word, (words[word], diff))
known = {}
for line in (pathlib.Path(__file__).parent / "known.txt").read_text().splitlines():
    if line.strip():
        word, reason = line.split(" ", 1)
        known[int(word, 16)] = reason
stale = [w for w in known if w in words and w not in bad]
for w in stale:
    print(f"{w:08x} agrees now: remove it from known.txt")
bad = collections.OrderedDict((w, v) for w, v in bad.items() if w not in known)
by_name = collections.Counter(text.split()[0] for text, _ in bad.values())
for word, (asm, diff) in list(bad.items())[:80]:
    print(f"{word:08x} {asm:40} {diff}")
print(f"{len(words) - len(bad)} of {len(words)} instruction words agree with the processor, or are known")
print("disagreeing by name:", ", ".join(f"{n} {c}" for n, c in by_name.most_common(40)))
print(f"{len([w for w in known if w in words])} known differences, listed in known.txt")
sys.exit(1 if bad or stale else 0)
