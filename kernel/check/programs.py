#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# programs.py COUNT [SEED]: short programs for runcheck.almd. They make flags and
# read them in every way, near and far, branch forward, go round loops, call and
# return, and read and write memory, so that what a translated block takes for
# granted about the next one is put to the test. One of the two functions may call
# the other. x23 and x24 are on the two sides of where a page of the table ends,
# and move, so that a page an access went to last is not always the next one's.
import random, sys

count, seed = int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 1
pick = random.Random(seed)
# x26 counts a loop, x27 a second, x28 is where the memory is, x30 the way back, x25 keeps
# it over a call from a function, x18 is left alone.
regs = [0, 1, 2, 3, 4, 5, 8, 9, 19, 20, 21, 22]


def r():
    return pick.choice(regs)


def z():
    return pick.choice(regs + [31])


def making():
    sf, sub = pick.getrandbits(1) << 31, pick.getrandbits(1) << 30
    return pick.choice([
        lambda: 0x31000000 | sf | sub | pick.choice([0, 1, 5, 4095]) << 10 | r() << 5 | z(),
        lambda: 0x2B000000 | sf | sub | pick.randrange(3) << 22 | z() << 16 | pick.randrange(32) << 10 | z() << 5 | z(),
        lambda: 0x2B200000 | sf | sub | r() << 16 | pick.randrange(8) << 13 | pick.randrange(5) << 10 | r() << 5 | z(),
        lambda: 0x6A000000 | sf | pick.getrandbits(1) << 21 | z() << 16 | pick.randrange(32) << 10 | z() << 5 | z(),
        lambda: 0x72000000 | sf | pick.randrange(8) << 16 | pick.randrange(8) << 10 | r() << 5 | z(),
        lambda: 0x3A000000 | sf | sub | z() << 16 | z() << 5 | z(),
        lambda: 0x1E602000 | pick.randrange(32) << 16 | pick.randrange(32) << 5,
        lambda: 0xD51B4200 | r(),
    ])()


def reading():
    sf, op, cond = pick.getrandbits(1) << 31, pick.getrandbits(1) << 30, pick.randrange(16) << 12
    return pick.choice([
        lambda: 0x1A800000 | sf | op | cond | pick.getrandbits(1) << 10 | z() << 16 | z() << 5 | r(),
        lambda: 0x1A800000 | sf | op | cond | pick.getrandbits(1) << 10 | z() << 16 | z() << 5 | r(),
        lambda: 0x3A400000 | sf | op | cond | pick.getrandbits(1) << 11 | z() << 16 | z() << 5 | pick.randrange(16),
        lambda: 0x1A000000 | sf | op | z() << 16 | z() << 5 | r(),
        lambda: 0xD53B4200 | r(),
    ])()


def plain():
    sf = pick.getrandbits(1) << 31
    size = pick.randrange(4)
    return pick.choice([
        lambda: 0x0B000000 | sf | pick.getrandbits(1) << 30 | z() << 16 | z() << 5 | r(),
        lambda: 0x4A000000 | sf | z() << 16 | z() << 5 | r(),
        lambda: 0x52800000 | sf | pick.getrandbits(16) << 5 | r(),
        lambda: 0x53000000 | pick.randrange(32) << 16 | pick.randrange(32) << 10 | r() << 5 | r(),
        lambda: 0x39400000 | size << 30 | pick.randrange(200) << 10 | 28 << 5 | z(),
        lambda: 0x39000000 | size << 30 | pick.randrange(200) << 10 | 28 << 5 | z(),
        lambda: 0xA9400000 | pick.randrange(32) << 15 | 9 << 10 | 28 << 5 | 8,
        lambda: 0xA9000000 | pick.randrange(32) << 15 | z() << 10 | 28 << 5 | z(),
        lambda: 0x1AC00800 | sf | pick.getrandbits(1) << 10 | z() << 16 | z() << 5 | r(),
    ])()


def moving():
    size, base = pick.randrange(4), pick.choice([23, 23, 24, 24, 31])
    near = lambda: (pick.randrange(-64, 65) & 0x1FF) << 12
    step = (pick.choice([-32, -16, 16, 32]) & 0x1FF) << 12
    load = pick.getrandbits(1) << 22
    return pick.choice([
        lambda: 0x39000000 | size << 30 | load | pick.randrange(24) << 10 | base << 5 | r(),
        lambda: 0x38000000 | size << 30 | load | near() | base << 5 | r(),
        lambda: 0x38000400 | size << 30 | load | pick.getrandbits(1) << 11 | step | base << 5 | r(),
        lambda: 0xA9000000 | load | (pick.randrange(-6, 7) & 0x7F) << 15 | 9 << 10 | base << 5 | 8,
        lambda: 0xA8800000 | load | pick.getrandbits(1) << 24 | (pick.choice([-2, 2]) & 0x7F) << 15 | 9 << 10 | base << 5 | 8,
        lambda: 0x3C800000 | load | near() | base << 5 | pick.randrange(8),
        lambda: 0x91000000 | pick.getrandbits(1) << 30 | pick.choice([8, 16, 48]) << 10 | base << 5 | base,
    ])()


def body(n, leaf):
    """n words, whose branches go forward inside it; leaf says no call is in it."""
    out = []
    while len(out) < n:
        left = n - len(out)
        kind = pick.random()
        far = pick.randrange(1, min(left, 9) + 1)
        if kind < 0.28:
            out.append(making())
        elif kind < 0.5:
            out.append(reading())
        elif kind < 0.62:
            out.append(0x54000000 | far << 5 | pick.randrange(16))
        elif kind < 0.67:
            out.append(0x34000000 | pick.getrandbits(1) << 31 | pick.getrandbits(1) << 24 | far << 5 | z())
        elif kind < 0.71:
            out.append(0x36000000 | pick.getrandbits(1) << 31 | pick.getrandbits(1) << 24 | pick.randrange(32) << 19 | far << 5 | z())
        elif kind < 0.73:
            out.append(0x14000000 | far)
        elif kind < 0.78 and not leaf:
            out.append(("call", pick.randrange(2), pick.random() < 0.3))
        elif kind < 0.84 and left > 8:
            counter = 27 if leaf else 26
            inner = body(pick.randrange(2, 6), True) if leaf else [w for w in body(pick.randrange(2, 6), False)]
            out += [0xD2800000 | pick.randrange(1, 6) << 5 | counter] + inner
            back = -(len(inner) + 1)
            if pick.getrandbits(1):
                out += [0xF1000400 | counter << 5 | counter, 0x54000001 | (back & 0x7FFFF) << 5]
            else:
                out += [0xD1000400 | counter << 5 | counter, 0xB5000000 | (back & 0x7FFFF) << 5 | counter]
        else:
            out.append(moving() if pick.random() < 0.4 else plain())
    return out


for _ in range(count):
    main = body(pick.randrange(6, 40), False)
    # A branch may not land inside a loop's own words, so it lands at the end at most.
    subs = [body(pick.randrange(2, 14), True) + [0xD65F03C0] for _ in range(2)]
    if pick.random() < 0.5:
        subs[0] = [0xAA1E03F9] + subs[0][:-1] + [("call", 1, False), 0xAA1903FE, 0xD65F03C0]
    # The last word is no instruction. A branch before it goes round what is called.
    size = len(main) + 1 + sum(map(len, subs))
    words = main + [0x14000000 | (size - len(main))] + subs[0] + subs[1]
    at = [len(main) + 1, len(main) + 1 + len(subs[0])]
    for k, w in enumerate(words):
        if isinstance(w, tuple):
            _, which, through = w
            words[k] = 0x94000000 | (at[which] - k) & 0x3FFFFFF
    words.append(0)
    value = lambda: pick.choice([0, 1, 2, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 1 << 63, (1 << 63) - 1, (1 << 64) - 1]) if pick.random() < 0.5 else pick.getrandbits(pick.choice([4, 32, 64]))
    print(*[len(words)], *words, *[v - (1 << 64) if v >= 1 << 63 else v for v in (value() for _ in range(31))], pick.randrange(16))
