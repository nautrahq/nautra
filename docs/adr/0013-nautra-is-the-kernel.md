# ADR-0013: Nautra is the guest's kernel

Status: accepted, 2026-12-12; steps 1 to 4 are done, and 6 but for Java. Follows ADR-0010.

ADR-0010 runs a Linux image on a Linux kernel compiled to Wasm, unkernel's.
Every program of the guest then asks that kernel for what it does, and the
kernel asks nautra only for bytes on a pipe. What nautra promises is decided
at the far end of a long path whose middle is someone else's: a whole Linux
kernel, a processor emulated inside it, and a helper in Go that carries each
connection out over a pipe.

Nautra will be the kernel instead. A program of the guest is an ordinary
arm64 Linux program; each system call it makes is answered by nautra, in
Almide. There is no Linux kernel, no unkernel and no helper. A `connect` is a
request to `Outbound`; an `open` is a question to the run's files; a call
nautra does not answer is refused and recorded.

```text
nautra run --linux --secret API_KEY@api.example.com docker.io/library/python:3.13-alpine python3 script.py
```

The command does not change.

## 1. The system call is the boundary

A Linux program reaches nothing but through a system call. Answered by
nautra, each one is a decision made where the grants are read, with the
caller's own arguments: the path it opened, the name it looked up, the
address it connected to. There is no second policy in a kernel to keep in
agreement with the first, and nothing between the program and the decision
that the program could take over.

Calls are answered from the Linux manual pages and the arm64 ABI as they are
documented. No code of Linux, of unkernel or of kwemu is read to write them
or copied into them, so nothing in nautra is under the GPL.

A call that is not answered yet returns `ENOSYS`, and the run's record says
which call and how many times. Nothing is answered by pretending.

## 2. The processor is translated, not emulated in a kernel

A program's code is arm64. Nautra reads it a block at a time and writes each
block as a Wasm function, which the engine that runs every Wasm workload
compiles: wasmtime natively, the browser's own engine in a page. One
translator, in Almide, serves both.

An interpreter of the same instructions is written first. It is the
reference the translator is held to, instruction by instruction, and what
runs a block that has not been translated.

Only what a program may run is translated: user mode (EL0), the base
instruction set, the floating point and SIMD instructions, and the
cryptographic extensions OpenSSL uses. A system register or an instruction
of a higher level is an illegal instruction, as on hardware.

Some programs write code and run it: V8, a JVM, .NET, LuaJIT. A translation
belongs to the page it was read from, and it is dropped when that page is
written, unmapped or made executable again, and when the program says it
changed code (`ic ivau`). What runs is always what is in memory.

## 3. A process is an address space of its own

A process has the address space a Linux program expects, 48 bits wide, and
it is a table of pages, as Linux keeps it. Reserving room costs nothing; a
page has memory only once it is touched, and only a page that is mapped can
be reached. A V8 that reserves a 4 GiB cage, or a JVM that reserves its
heap, gets the room it asks for, and the run's memory is what it uses.

An access is checked against the table: the page must be mapped, and
readable, writable or executable as the access needs. A translated block
looks a page up once and keeps it while it stays on it, and it runs on Wasm
memory64, so an address is never cut to 32 bits.

Steps 1 to 3 run on a first form of this: one flat memory, every address
below 4 GiB, chosen by nautra. It is replaced by the table before step 6,
and nothing outside the memory module knows which one it is.

`fork` copies an address space, page by page, when a page is first written;
`execve` replaces it. Threads share one, and what `MAP_SHARED` maps is the same
pages in every space that maps it. Files, pipes, signals and waiting are
nautra's own tables, per run, and nothing in them is a resource of this
machine but what a grant names.

## 4. Files are the image's layers

The image's layers are read where they are kept, without unpacking them into
a disk: a path is looked up through the layers from the top, and a run's
writes go to a layer in memory that is dropped. A directory shared with `-v`
is a mount of nautra's own, read under the rules every Wasm workload's are.
`/proc`, `/dev` and `/etc/resolv.conf` are written by nautra, with only what
a program needs to see.

Owners and modes are what the image says; nothing has to be made with them
on this machine.

## 5. The network is `Outbound`

A name is looked up by asking nautra's own resolver, at the address
`/etc/resolv.conf` gives. A name a grant allows is given an address of its
own; any other is not found. A `connect` to such an address is a connection
to that name, and its bytes go to `Outbound`, with HTTP and HTTPS read as
they are today. No guest program, no proxy and no pipe stands in between.

## 6. Done a part at a time, held to the kernel it replaces

Until it is done, ADR-0010's path stays, and it is the oracle: the same
command on the same image, on both, must give the same output, exit code and
files. A step is done when its suite agrees on every case, and that suite
runs in CI from then on.

1. A static busybox: `echo`, `cat`, `ls`, `env`, on the interpreter.
2. `alpine`'s shell: `fork`, `execve`, `wait`, pipes, signals, a terminal.
3. Dynamic musl: `python:3.13-alpine` runs `python3 -c`.
4. The network: `wget` and `curl` reach a granted name, with a secret
   replaced, and an ungranted one is not found.
5. The translator: every benchmark of the current path runs at least as fast,
   and against go-linux as it is measured today.
6. glibc, threads, the address space as a table, and code written at run
   time: `python:3.13-slim`, `node`, `eclipse-temurin` running `java`, and a
   Go program.
7. The page: the playground boots no kernel and fetches nothing from
   unkernel.

When an image class passes, `--linux` runs it on nautra. When all of them
pass, ADR-0010's kernel, `nautra __linux` and `nautra-guest` are removed.

## 7. What it costs

- Linux's behaviour is what a program relies on, down to its edge cases, and
  here every one is written again. A program that uses a call nautra does
  not answer fails where it would have run.
- Some images will not run for a long time: systemd, anything that mounts,
  loads a module or makes a namespace.
- The translator has to reach the speed of a kernel with a JIT before it
  replaces it.
- A language whose runtime writes code is translated twice, by its own JIT
  and by nautra's. Until step 5 such a program runs on the interpreter, far
  slower than it should.

## 8. Where it stands (2026-12-14)

Steps 1 to 4 are done, and step 6 for glibc, threads, Node.js and Go; a Java
virtual machine has not been tried to the end. The address space is the
table of pages of §3 (2026-12-19); the pages every process of a run has
touched are in one block of just under 2 GiB (2026-12-21), in the kernel's one
Wasm memory. For a guest given more than 2 GiB the block is in a Wasm memory
of its own with 64-bit addresses, which costs a few percent; a browser has
only the first form.
`--linux` runs every image on nautra's kernel,
network and secrets included. ADR-0010's path, its helper and the
`nautra_linux` dependency are removed, so a nautra binary carries no code of
another kernel. What that path answered for the compared commands is kept in
`kernel/check/*-expected.json`, and the comparisons now read it. The kernel takes the image's user and working directory and holds a
user other than root to the file modes. A directory given with `-v` is read
into the kernel's files when the run starts, and each change the program makes
under it is written back through the engine's own mount, so `:ro` and
`:staged` mean what they mean for any workload; a change made on this machine
while the program runs is not seen by it. With `--warm` the kernel keeps its
whole state, the guest's memory, its processes and its files, the first time
the program reads its standard input, and each run goes on from that state
with the run's own directories, names and certificates placed on top. The kernel is built to
Wasm from `kernel/` and carried in the binary; CI refuses a binary whose
kernel is not the one its source builds. An image's layers are unpacked once
and kept by their digests.

What is compared is arm64 Linux itself, no longer the kernel that was
replaced: CI runs the same commands on an arm64 machine's own Linux, as root
in the image's files, and takes its answers as the right ones. The same runs
are repeated for what people do with an image (`scripts/real_use.py`), and
each instruction of the base instruction set is compared with the processor,
bit for bit, floating point included (`kernel/check/cpu.py`).

Measured on a GCE n2-standard-8 (x86-64), `nautra run --linux
python:3.13-alpine …` from start to end against go-linux v0.1.1 called as a
library, the faster of its JIT on and off, in ms: the median of 5 later runs,
and of 3 first runs, each after the kept code and the compiled kernel were
removed.

| Work | nautra, later runs | nautra, first run | go-linux |
| --- | --- | --- | --- |
| `echo x` | 156 | 744 | 171 |
| `python3 -c pass` | 729 | 4960 | 1105 |
| JSON round trips | 4025 | 11398 | 8077 |
| a loop of 1,000,000 | 5540 | 10006 | 19701 |
| SHA-256 of 64 MB | 10387 | 11504 | 40495 |

A later run finds the translated code kept from the runs before it. The
first run has none, and loses three of the five: its interpreter takes about
270 ns an instruction, and building, loading and compiling the translation
of the code it finds hot costs more than the work itself. Two pieces of work
close that gap, and neither is done: an interpreter several times faster,
which needs Almide's Wasm to pass a `mut` buffer without reference counting
and to inline small functions (almide/almide#5292), and a first tier of
translation that is cheap to build and to compile.

## 9. Where it stands (2026-12-16)

Measured on an Apple M4 Pro with a CI-built binary of main (c3aafec, Almide
0.72.0-rc1), `nautra run --linux python:3.13-alpine …` from start to end,
alternating with each of the others: the median of 21 later runs in ms, every
output checked. unkernel is nautra 0.5.0 with nautra-linux 0.13.0; go-linux is
v0.1.1 called as a library, with and without its JIT.

| Work | nautra | unkernel | go-linux | go-linux, JIT |
| --- | --- | --- | --- | --- |
| `echo x` | 52 | 63 | 96 | 102 |
| `python3 -c pass` | 337 | 632 | 665 | 756 |
| JSON round trips | 1493 | 3418 | 4073 | 4194 |
| a loop of 1,000,000 | 3408 | 5845 | 9005 | 7030 |
| SHA-256 of 64 MB | 3212 | 4433 | 18374 | 3741 |

Two changes since §8 made the difference. SHA-256 was slow not in SHA-256 but
in `head -c`, which calls `getc_unlocked` and `putchar_unlocked` in musl
through the PLT for every byte, crossing about six region boundaries a byte
(#123). A region now carries up to eight far blocks: the callee of a call that
ran about as often as the region's head, the target of a jump through the GOT,
and what follows each to its return (#132, #140). The fixed cost of a run was
mostly filling 256 MiB of guest memory with zeros; Almide 0.72.0-rc1 no longer
writes the zeros a fresh memory already holds, and `echo x` went from 44 to
34 ms on the same machine.

The first run still loses all but SHA-256 (median of 3, ms):

| Work | nautra, first run | go-linux, faster |
| --- | --- | --- |
| `echo x` | 73 | 63 |
| `python3 -c pass` | 2775 | 383 |
| JSON round trips | 5421 | 2704 |
| a loop of 1,000,000 | 4784 | 4282 |
| SHA-256 of 64 MB | 2144 | 2436 |

With translation turned off, `python3 -c pass` takes 6206 ms for 81.7 million
instructions, about 76 ns an instruction; go-linux runs the whole start in
383 ms. Closing that needs the interpreter several times faster (#120);
shipping translations with an image (#121) alone does not reach it.

## 10. Where it stands (2026-12-17)

Measured on an Apple M4 Pro with a CI-built binary of main (5bd3c4b, Almide
0.72.0-rc3), `nautra run --linux python:3.13-alpine …` from start to end,
alternating with each of the others, 21 times each: the median in ms, every
output checked against go-linux's. A first run is one with no translated code
in the cache, which is emptied before each; later runs keep theirs. The image
was pulled once beforehand, as any run pulls it. unkernel is nautra 0.5.0 with
nautra-linux 0.13.0 and its own cache kept; go-linux is v0.1.1 called as a
library, with and without its JIT.

| Work | nautra, first run | nautra, later runs | unkernel | go-linux | go-linux, JIT |
| --- | --- | --- | --- | --- | --- |
| `echo x` | 26 | 19 | 40 | 58 | 64 |
| `python3 -c pass` | 306 | 208 | 341 | 368 | 435 |
| JSON round trips | 1527 | 941 | 1990 | 2623 | 2696 |
| a loop of 1,000,000 | 2099 | 1936 | 3449 | 5507 | 4251 |
| SHA-256 of 64 MB | 2009 | 1944 | 2724 | 11639 | 2349 |

nautra is faster than each of the others in all five, on its first run as on
later ones. The translator and the interpreter agree on all 325,443 lines of
`lines.txt` and 739,434 of `mlines.txt` (jitcheck, differ 0), and the CI jobs
`kernel` and `kernel-cpu` pass on the same commit.

What closed the first run, in order of what it gave:

- **Translating ahead at pull (#156).** When a Linux image is pulled, nautra
  runs the image's own command twice, with no grants, no network and stdin
  closed, for at most 30 seconds; the kernel ends the run when no thread can
  run (`--until-idle`). The code those runs translated, compiled and bundled,
  is kept beside the image in the store, and a run whose cache has none starts
  from it: on macOS the tree is cloned in one `clonefile` call, on a thread the
  run waits for only where kept code is first used. A first `run` that pulls
  the image, translates ahead and runs took 10 to 16 s in all on the same
  machine, once. `NAUTRA_TRANSLATE_AHEAD=0` skips it.
- **Kept code sealed instead of synced (#152).** Each kept file carries its
  SHA-256 and is checked when it is loaded, so it is written without
  `F_FULLFSYNC`, which held the first run on macOS for about a second.
- **A faster interpreter (Almide 0.72.0-rc3, almide/almide#5461, #163).** A
  `mut` buffer handed down a chain of calls is no longer copy-checked at each
  hand-off when every caller hands it over privately. The kernel's
  interpreter hands its register file through four or five calls per
  instruction; 30 million arm64 instructions went from 2.02 s to 1.13 s.
- **Less fixed cost per run (#175).** On macOS the host gave vacated guest
  memory back by writing zeros over it, which touched 256 MiB for `echo x`;
  it now maps fresh pages over it, and `echo x` holds 29 MB instead of
  296 MB. The end of a run no longer waits for compiles that are still
  running: their Wasm is kept, and the bundling child compiles it. A block is
  translated after 150 runs on an ordinary run and after 50 on the run at
  pull, whose code every first run starts from.

Tried and left out, because measured they did not help: placing the
interpreter (and so musl) at one address in every program so its translations
are shared, loading a shard's bundle only after a few of its heads are asked
for, and translating ahead at a lower threshold (more code to load made the
first `python3 -c pass` slower, 307 → 472 ms).

What a first run still pays is the code the image's own command never ran:
`python3 -c pass` translates the compiler's path that the command's empty
input does not reach. Translations keyed by a file's contents and offset
rather than by address would let one translation of a library serve every
program and every image that loads it.
