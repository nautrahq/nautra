# ADR-0015: Translated code enters a region rarely

- **Status**: Proposed, 2026-12-19. Steps 1 (#203) and 4 (#193) are built, and part of step 6 (#197); the rest is not.
- **Scope**: how `kernel/src/translate.almd` groups guest code into Wasm functions, and how one translated function passes control to another.
- **Related**: ADR-0013 (Nautra is the guest's kernel), §2 and §10.

## Context

On a Linux arm64 host, a guest runs 20 to 40 times slower than the same program on the host itself. Measured on a GCE pd-arm (Neoverse-V2, 8 vCPU, Linux 7.0), nautra main at cb4d80d, `nautra run --linux python:3.13-alpine`, later runs, median in ms, every output compared with the program run natively in a chroot of the same image:

| Work | native | nautra |
| --- | --- | --- |
| `echo x` | 1 | 17 |
| `python3 -c pass` | 11 | 396 |
| JSON round trips | 127 | 4,691 |
| a loop of 1,000,000 | 101 | 2,720 |
| SHA-256 of 64 MB | 53 | 1,159 |

The loop executes about the same guest instructions in both: 1.41 billion natively (valgrind) and 1.50 billion in translated code (`NAUTRA_KERNEL_STATS`, `ran`), of which 0.9 million were interpreted. Each guest instruction costs about 27 times what it costs natively.

### Where the time goes

A profile of the loop (`perf`, `NAUTRA_PERFMAP=1`) puts 90% of the time in translated code, 1.3% in the interpreter and 1% in the kernel's services. Within translated code, 37% of the samples fall between a region function's first instruction and its entry dispatch (`br` on the jump table): saving callee-saved registers, the stack check, three dependent loads to reach the guest state, loading the pc from memory, and one shared jump table to pick the block.

Counters added to a copy of the translator (state words 448 to 480) show why that part is hot:

| Loop, 1.47 billion guest instructions | count |
| --- | --- |
| region entries | 89 to 103 million |
| of them from another region | all but 8,000 |
| of them returns (`pc == x30`) | 28.5 million |
| passes through a region's own dispatcher | 190 to 222 million |

A region is entered once every 14 to 17 guest instructions. Each entry pays the prologue, the pc through memory, the jump table, and a flush of the registers the block wrote on the way out.

### What was tried

Each was built as a kernel `.wasm` from main's `kernel/`, run with `NAUTRA_KERNEL_WASM` against the unmodified kernel built the same way, each in a fresh `NAUTRA_HOME`, outputs checked. Later runs, change in the median:

| Change | loop | JSON | `python3 -c pass` | SHA-256 |
| --- | --- | --- | --- | --- |
| Flags kept as operands, packed only when read elsewhere | −2% | +6% | +2% | +1% |
| Larger regions (256 blocks, 32 KB reach, 32 far, 16 places) | −9% | +3% | +3% | +2% |
| Larger regions that may repeat blocks other regions hold | −10% | +22% | ×2 | +17% |
| A region's registers kept in locals across its blocks | +6% | +8% | +5% | −3% |
| One block per region | ×2.2 | ×2.4 | ×1.9 | ×1.7 |
| A guest call to another region as a Wasm call, its return as a Wasm return (12.4 million paired) | ±0 | | | |

Repeating blocks cut entries by 42% (103 to 60 million) and gained 10%. Pairing calls with returns changed which instruction enters a region, not the cost of entering. Every change that adds work at entry or exit, such as loading and flushing more registers, lost. One block per region, which multiplies entries, doubled the time.

The cost is in entering a region, and regions are entered too often. Neither can be fixed by a parameter.

### What the present design still gave

PR #189 kept the design and changed two things: a memory check sets the pc and count only on its way out, against one limit for the region; and a register written before the block can leave is not loaded when it starts. Against main's kernel: loop 2,794 → 2,725 ms, JSON 4,851 → 4,539, `python3 -c pass` 396 → 379, SHA-256 1,150 → 1,072, with jitcheck `differ 0`.

Measured side by side after #189, #193 and #195, three times with fresh homes, main against the first kernel: JSON −10 to −13%, SHA-256 −9%, `python3 -c pass` −7 to −8%, and the loop +1.5%, +0.7% and −8.6%. The loop spreads over about ±5% from one run to the next in the same home (2,600 to 2,800 ms with main's kernel, before and after background compilation alike), so a median of 5 to 7 runs does not tell a few percent apart: over the three, main is about 3% faster than the first kernel on it. Every loop figure on this page from a single set of runs has that spread in it, including the −10% reported for #195.

Counters on the loop then showed 86 million region switches against 12 million backward branches inside a region, and only 0.3 million blocks that branch to themselves. A block that loops on itself, kept in a Wasm `loop` with its registers in locals, changed nothing measurable.

Repeating blocks on top of these, measured after the background compilation of what was translated had finished (the first measurements were taken before it had, and showed the runs translating again each time): loop −4%, JSON +13%, `python3 -c pass` +35%, SHA-256 +14%, and the kept translations of the home grew from 422 MB to 1.6 GB. Larger regions without repeating blocks (256 blocks, 32 KB), after background compilation: loop 2,418 → 2,185 ms, the other three within 1%, but the first `python3 -c pass` 2,308 → 3,222 ms, almost all of it in Cranelift (register allocation alone about a fifth). Larger still (1,024 blocks, 128 KB) was slower everywhere, its first run 6,157 ms. Taking into a region only blocks the interpreter has run made every later run 40–60% slower: smaller regions, more of them, more switches.

Branching back to a loop's head inside a region through a Wasm `loop` (each loop in the region's blocks nested as structured control, entries into the middle of a loop sorted out at its head) made every later run slower: loop +16%, JSON +17%, `python3 -c pass` +11%, SHA-256 +5%, with jitcheck `differ 0`. In the first version, which sorted entries at each loop's head with a jump table, the machine code of the kept translations grew by 48% (3.5 to 5.2 million instructions in 400 modules) and its loads and stores to the stack by 26%; the numbers above are from the second, which sorts them with a chain of comparisons and was no faster. Structured loops inside today's region functions give Cranelift more to hoist and more to spill; a unit of the redesign has to keep its control flow simple enough for Cranelift, or bring its own register allocation of guest registers.

Flags were also taken out of the way, in an experiment: an `adds`/`subs` keeps its operands instead of packing NZCV, a condition in the same block is worked out from them directly, and a block whose successors all set the flags before reading them (scanned up to 12 instructions, unknown counts as read) does not store them at all. jitcheck `differ 0`, and every run within 1.3% of main's: loop 2,728 → 2,709 ms, JSON 4,475 → 4,444, `python3 -c pass` 372 → 367, SHA-256 1,043 → 1,039. Packing flags looks long in the machine code, but the processor does it alongside the rest; it is not where the time goes.

After #193 and #195 (a block that leaves for a pc outside its region goes straight to the exit), entry and dispatch fell to 18% of the samples in translated code and block bodies rose to 79%. Of those, the largest share (27%) landed on loads from the state block: each block loads the guest registers it uses again, even when the block before has just stored them. Keeping them in locals across a region's blocks, with a run-time mask of which ones are loaded (an experiment), made every run slower (loop +16%, JSON +39%, `python3 -c pass` +25%, SHA-256 +28%) and the translated code 36% larger: a test and branch at each first use costs more than the load it saves, once Cranelift has to carry the mask and the locals through the region's dispatch loop.

Copying a region's exit to each block that leaves (about −10% on the loop) made a JSON run's translated code 16% larger and pushed nautra over the 456 MiB ceiling of `linux-guest` (474 MiB); PR #189 shipped without it.

#197 carries eight guest registers, x0 to x3, x19 to x21 and sp, from region to region as arguments. These are the ones libpython's code names most often. A block never loads or stores them, and a region writes them to the state block only when it returns. The loop was 5 to 12% faster in each of three fresh homes, the other work within 1.5%, and the translated code 8% smaller. Eleven registers (adding x4, x5 and x22) gave nothing more: the loop −1%, JSON +3.7%.

### How far Wasm itself allows

CPython built for WASI (brettcannon/cpython-wasi-build v3.13.17, clang from wasi-sdk 24), run by the same nautra and wasmtime, against CPython on the processor and nautra's Linux kernel with #197. Later runs, median of 7, ms; every output was the same:

| Work | the processor | CPython built for Wasm | nautra, Linux |
| --- | --- | --- | --- |
| a loop of 1,000,000 | 101 | 345 | 2,606 |
| JSON round trips | 127 | 455 | 4,143 |
| SHA-256 of 64 MB | 52 | 441 | 1,015 |
| `python3 -c pass` | 10 | 144 | 341 |

Wasm runs CPython's loop and JSON at 3.4 to 3.6 times the processor's time; translated code takes about 7 to 9 times longer again. SHA-256 is the exception: the processor has instructions for it, and both Wasm runs compute it with ordinary ones.

Samples of translated code, attributed through each region's first head to libpython's exported symbols (libpython is loaded at 0x2d03000 in the guest, and its other symbols are stripped), fall in the same parts of libpython as on the processor: frame creation, dict lookups and stores, int allocation and freeing. No part stands out. The gap is spread over all translated code, which points at the shape of the translation (a dispatch every few instructions, guest state through memory at block edges, memory checks) rather than at any instruction.

More code per region costs more to load than it saves, so units have to grow without repeating code: step 1 below has to keep each guest block in one unit, or keep repeated code small.

## Decision (proposed)

Translate so that control stays inside one Wasm function for long stretches, make entering one cheap, and keep the code Cranelift is given no larger and no more tangled than today's.

1. **A unit is a guest function, and each guest block is in one unit only.** From a hot head, follow direct branches to their targets wherever they lie, within a budget of guest instructions, and stop at a block another unit already holds. Repeating blocks was measured above: the code it adds costs more to load than the switches it saves.
2. **Control inside a unit stays a single dispatch loop**, as today. Nesting a unit's loops as Wasm `loop`s made Cranelift spill more and every run slower.
3. **Leaving a unit is predicted at each place it leaves from, without copying the exit.** The lookup in the space's cache moves to one small Wasm function that every unit imports; each place that leaves calls it and then makes its own `return_call_indirect`. This was built as an experiment (a host-made `look` function imported as `env.look`, with a new import layout) and measured against main built the same way: loop −6%, JSON +5%, `python3 -c pass` +5%, SHA-256 +2%, and the translated code of a first JSON run still 10% larger (16.2 → 17.7 MB). It is not worth it inside today's regions. Built again on top of step 1 (branch `exit-prediction`): each exit to a known pc calls a small function in the module (the space's cache, then `env.find`) and makes its own `return_call_indirect`, with imports unchanged. Against main with step 1 on pd-arm, median of 7 later runs: `python3 -c pass` 413 → 678 ms, JSON 14,183 → 16,912, loop 3,460 → 3,706, SHA-256 within 1%. Larger units did not change the answer: the code at each exit costs more than predicting each exit saves.
4. **Entering takes its pc as an argument** instead of loading it through the state block. Done in #193.
5. **The first run is compiled cheaply and the later ones well.** Almost all of a first run's cost is Cranelift. A first tier compiled quickly, replaced by Cranelift's code in the background, would let units grow without the first run paying for it. Winch is not that tier today: with `NAUTRA_WINCH=1`, wasmtime 49 refuses to set up the engine ("the wasm_tail_call feature is not supported on this compiler configuration"), and translated code leaves every region by `return_call_indirect`. Winch's tail calls are still an open issue in wasmtime (bytecodealliance/wasmtime#9732, open, for x64; nothing found for arm64). Cranelift's single-pass register allocator (`NAUTRA_REGALLOC=single`) is not that tier either: its code made later runs about three times slower (JSON 4,481 → 13,292 ms, loop 2,868 → 8,345 ms), and first runs slower too. Leaving a region without a tail call already exists for WebKit (#174: `find` answers no next region and `enter` starts it), but that is not enough. The kernel itself uses tail calls: wasmtime 49 with the `winch` feature and tail calls off refuses the kernel at its function 97 ("tail calls support is not enabled (at offset 0x6820)"), and translated code is compiled by the kernel's engine because it shares the kernel's memory and table. A Winch tier needs either Winch's tail calls upstream or a kernel built without tail calls; neither exists today.
6. **Guest registers in Wasm locals across a unit, written back only on the ways out**, comes last. It lost when entries came every 14 instructions; it is to be measured again once 1 to 4 have made them rarer, with the hottest guest registers given to a fixed set of locals so that Cranelift's register allocation has less to do. Measured again on top of step 1 and not kept: see "What step 6 gave" below.

Each step is measured on its own against main, on later runs and on the first run, and kept only if neither gets worse.

### What step 1 gave (#203)

A unit counts guest instructions against a budget (512) instead of near and far blocks against 64, 8 and 6 places; a block another unit holds is refused wherever it lies (far blocks were admitted again before, the one place blocks repeated); every block of a unit is one of its starts; and a callee is taken in only when its heat is at least half the start's.

On pd-arm (nautra main 7809984 built `--release`, kernels from `kernel/` with Almide 0.72.0-rc5 passed by `NAUTRA_KERNEL_WASM`, runs alternated in fresh homes, outputs equal), median of 7 later runs, ms, first run in brackets:

| Work | main | step 1 |
| --- | --- | --- |
| `python3 -c pass` | 469 (498) | 409 (432) |
| JSON round trips | 16,694 (18,334) | 13,958 (16,508) |
| a loop of 1,000,000 | 3,741 (3,745) | 3,504 (3,418) |
| SHA-256 of 64 MB | 4,580 (4,588) | 4,598 (4,683) |

On Apple silicon (nautra main c321ecd, the kernel swapped the same way, median of 5 later runs, instructions retired from `/usr/bin/time -l`): loop 1,734 → 1,481 ms (−15%) and 36.57 → 34.35 G instructions (−6%); JSON 5,859 → 5,473 ms (−7%), 115.49 → 113.25 G (−2%); `python3 -c pass` 204 → 192 ms (−6%), 3.28 → 3.20 G (−2%); SHA-256 2,330 → 2,318 ms, 70.64 → 70.16 G. Time fell more than instructions did: fewer switches between units, and branches that predict better.

The callee rule was settled by measuring the others on pd-arm, later runs against main: taking in every callee kept SHA-256 (+1%) but gave JSON only −6%; taking in none gave JSON −18% and `python3 -c pass` −16% but SHA-256 ×1.8; taking in only leaf callees (no call, a `ret` within 256 instructions) left SHA-256 at ×1.7; repeating far blocks as before, on top of taking in none, left it at ×1.8 and gave back half of the rest. The VM's `perf` has no instruction counter, so the pd-arm figures are times only.

### What step 6 gave

Since #197 eight guest registers (x0 to x3, x19 to x21, sp) are passed from unit to unit as parameters. On top of that, a fixed set of further registers was kept in locals: loaded from the state block when a unit starts, never loaded or stored by a block, and stored on every way out and before every switch to another unit (branch `step6-locals`, 267dc25). There is no run-time mask, which is what the earlier experiment lost to.

On pd-arm, against main at 6c8cfb1, fresh homes, kernels built with Almide 0.72.0-rc5, median of 7 later runs, ms, first run in brackets:

| Work | main | x22–x28 | x4–x17 | x4–x17, x22–x30 |
| --- | --- | --- | --- | --- |
| `python3 -c pass` | 391 (427) | 402 (427) | 423 (459) | 449 (498) |
| JSON round trips | 14,191 (15,928) | 14,317 (16,401) | 15,431 (17,241) | 17,305 (20,018) |
| a loop of 1,000,000 | 3,533 (3,527) | 3,458 (3,495) | 3,622 (3,471) | 3,925 (3,893) |
| SHA-256 of 64 MB | 4,609 (4,685) | 4,644 (4,748) | 4,740 (4,743) | 4,710 (4,754) |

The two larger sets made every later run slower. x22–x28 was within 3% of main either way. It is not kept: `python3 -c pass` got 3% slower and the first JSON run 3% slower. The cause was not separated; the loads and stores at each switch and the added register pressure are the candidates. It was not measured on Rails, and the branch was not run through jitcheck or the kernel checks.

Kept translations are found by the guest's code alone, not by the kernel that made them. A kernel with a different translator therefore has to start from a fresh `NAUTRA_HOME`; in a home another kernel has filled it runs that kernel's translations. One attempt to measure x22–x28 on Rails was lost that way.

### Where the time of Rails goes

Timers around the calls into translated code and around each system call (measurement builds, not merged) split a warm run of `scripts/rails.py` on pd-arm. Before #209, `mmap` alone took 936 s of 2,548 s, because counting the bytes in use grew with the square of the number of ranges. After #209 the first answer came after 1,527 s, and 1,125 s of it (74%) was inside translated code; the loop in the host that enters it took 50 s, and the rest of the time between system calls, the interpreter included, 189 s. With 107 million entries from the host, entering less often can save at most those 50 s (3%); the code inside units is what is left to make faster.

### Measured on a large C file, on macOS

The work so far was held to Python programs. Most of making a Rails application is `cc1` on C files that take 10 to 40 s each, so one of them (`missing.c` of bigdecimal, preprocessed) became the measure: 6.7 billion guest instructions, 310 million switches from unit to unit, 355 million ways back through a unit's dispatch and 2.2 billion accesses, at 22.5 machine instructions for each of the guest's. 29% of the samples fell on a unit's way in and way out.

Each step on top of the one before, a Mac M4 Pro, whole process, billions:

| Step | instructions | cycles |
| --- | --- | --- |
| Before | 156 | 45 to 49 |
| Carried registers go as f64s, the way out is written where it is taken, a unit that never goes back is no loop | 151 | 44.5 to 45 |
| Rare branches are said to be rare (`metadata.code.branch_hint`) | 151 | 42.6 to 44 |
| Flags nothing reads are not made | 145 | 41 to 42 |
| A guest's call is a Wasm call, its return a Wasm return | 125 | 37 to 41 |
| A page in reach costs no jump, a branch on a condition is one | 125 | 34 to 36 |
| A block goes on past a forward branch | 120 | 33 |

Calls as Wasm calls gave nothing when tried alone, above. They do here because the caller goes on in the block after the call, without the cache, the way in and the dispatch, and because the eight registers come back in registers (no longer so, see below).

What the compiler does with a unit that is one loop: everything that does not change in it is worked out on the way in, for whichever block then runs, constants handed to an exit included. Stopping that everywhere made real loops slower (153 to 157), so only a unit that never goes back is no longer a loop.

Leaving flags out was tried above and gave little. Of 408,785 states of one instruction none can show whether it is right, so `kernel/check/programs.py` makes short programs that `runcheck` runs both ways.

Rails (`scripts/rails.py`), three pairs run at the same time on a busy machine, seconds to the first answer: 761 and 626 with nothing translated before, 741 and 541, 787 and 621 with what was kept.

### Measured on goroutines that take turns, on macOS

Two goroutines handing a number back and forth stay in translated code (5.5 billion instructions, 0.2 million of them stepped) and yet took 2,260 ns a turn, where Linux on one CPU takes about 200. The guest's part is about 2,750 instructions, the host's was 54,500. Of samples of the host's code, 26 % were in the way into a unit and 30 % in what is around calls and returns.

| Step, each on the one before | host instructions a turn | ns |
| --- | --- | --- |
| Before | 54,500 | 2,260 |
| A block keeps the page a base register led to last, a unit the stack pointer's | 53,500 | 2,300 |
| A unit has the small functions it calls as its own | 46,700 | 1,920 |
| No registers are carried from unit to unit | 42,400 | 1,810 |

- A function is part of the unit that calls it when it is small (48 instructions, with what it calls) and every way it has been seen to go ends in its return. The call is then a branch and the return a comparison. A way it was not seen to go leaves the unit, and the return there passes the unit that waits: right, but slower.
- Such a copy has a budget apart from the unit's own blocks, and nothing outside enters the unit by it. Without the first the caller itself was cut in pieces, and without the second the function never got a unit of its own; either made small allocations a fifth slower than before.
- Such copies come to 128 instructions a unit at most. With 160 a function and 512 a unit the switch took 1 % fewer instructions and no less time, and a first run of Python with HTTP and TLS held 582 MiB at most where it held 561 before and holds 536 now (macOS, median of three).
- That was not enough on Linux, where `linux_guest` still saw 492 to 514 MiB for the 472 to 479 before (512 are allowed). What Cranelift holds goes by the size of what it compiles, and several large units could be compiled together. Now 48 KB of Wasm are compiled at once for each thread there is, or one unit if it is larger: the first run above holds 515 to 533 MiB (resident, three threads) where it held 558 to 584, and takes 10.1 s where it took 9.8.
- Only where the unit comes at least a quarter as often as at its start: copies everywhere made the first `python3 -c 'print(1)'` 1.6 → 2.1 s, and this leaves it where it was.
- Carrying the eight registers (above) paid while every call was a Wasm call. With the short ones gone it cost more than it saved: they were what the compiler kept writing to its stack and reading back. `cc1` on one file takes 9 % fewer instructions than before and the same time.
- Keeping pages gave nothing by itself, since the processor does the two loads beside the rest, and 2 to 5 % once calls were out of the way.
- Tried and dropped: no code motion out of loops for the whole engine (59,000 instructions), naming constants to the compiler ahead of their use, units of 1,024 instructions.

`runcheck` could not see any of this: it had no record of what had run, so no function was ever taken in. It now has one in every other group, and its programs call from a function and go over the end of a page. Three planted mistakes (a return to the wrong place, an unchecked page, a pair over a page's end) are each found in 8,000 programs.

## What is kept

- The interpreter stays the reference: every step is held to `kernel/check/translated.sh` (jitcheck, `differ 0`) on the `cpu.py` and `memory.py` lines, and to the CI jobs `kernel` and `kernel-cpu`.
- The state block stays the guest's state between units and at every exit to the kernel; only what happens inside a unit changes.
- Kept translations are for the very kernel that made them: they are kept under a directory named for its digest (`translated-` and 16 digits of it). A kernel lays out what translated code reads, and a layout that changed without the directory's name used to give a guest that failed at its first page. A kernel that starts to keep what it translates removes what others kept and have added nothing to for 30 days.

## What it costs

- Larger units take longer to compile, which falls on the first run: 256-block regions made the first `python3 -c pass` 2,308 → 3,222 ms. Step 1 needs a budget that keeps the translation at pull (#156) within its 30 s, and step 5 is what would let it grow further.
- Memory: `linux-guest` holds nautra under 456 MiB, and main is at 390–412 MiB there. Every step that adds translated code has to be measured against it.

## Not measured

- The macOS host. Every number above is from Linux arm64.
- What each step gains. The measurements above are of what was tried; the gains of steps 1 to 6 are estimates until each is built.
