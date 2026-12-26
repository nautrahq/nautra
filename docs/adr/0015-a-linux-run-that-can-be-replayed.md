# ADR-0015: A Linux run that can be replayed

Status: proposed, 2026-12-16. Follows ADR-0013. Issue: [#66](https://github.com/Aid-On/nautra/issues/66), item 4.

`--record` and `nautra replay` refuse `--linux` today. #66 gives the reason: a
Linux guest is not deterministic. #98 says the opposite, that cooperative
threads keep runs deterministic. Measured, #66 is right about today, and
nothing in ADR-0013's design keeps it so: the kernel is nautra's own, and all
it learns of this machine comes through its imports.

```text
nautra run --linux --record run.record python:3.13-slim python3 job.py
nautra replay run.record
```

A run is recorded as it happens, at its usual speed, and the record is enough
to run it again.

## 1. What was measured

Apple M4 Pro, Nautra 0.7.2. `kernel/check/switches.sh` runs two threads that
read no clock and make no call between switches, and prints where each of 256
switches fell.

| 10 runs of each | Distinct results, same code throughout | Distinct results, new code arriving |
| --- | --- | --- |
| interpreter | 1 | 1 |
| first run | 1 | 4 |
| later run | 1 | 1 |

Both translated ways also differ from the interpreter, from the third or the
fifth switch on. Two things move a switch. Translated code looks at its budget only at the
head of a loop, so a slice of 200,000 instructions ends up to 475 late. And
translations are compiled on other threads of the host, so when one takes over
depends on how busy the machine is.

The other source is what a program is told: the clock and random bytes. Three
Python threads racing for a counter printed something else in each of five
runs. With switches made exact, the clock counting instructions and random
bytes taken from a seed, all 15 runs agreed, interpreted and translated, in
output and in the order of system calls. With either half alone they did not.

## 2. Recorded, not made the same

The other way is to make every run the same: exact slices, a clock that counts
instructions, random bytes from a seed. It needs no record. It cost 1.5 to 3.3
times the time of a later run in a first form, on a busy machine. And a program
that talks to the world needs the world's clock and bytes that nobody can
guess.

So a run is left as it is, and what differs is written down. Where a slice
ended is written like any other input. The cost of exact slices is then paid
by a replay and not by a run.

## 3. One place for inputs, three sources

| Source | Used by | Clock, random bytes, network | End of a slice |
| --- | --- | --- | --- |
| this machine | `run` | real | where it falls |
| a record | `replay` | from the record | where the record says |
| a seed | checks | counted and generated | exactly at the budget |

The kernel does not know which one it has. Going on from a record, as
`--resume` does for a Wasm workload, is the second source and then the first.
The seed is for nautra's own checks, and is not offered to users here.

## 4. The place is the kernel's imports

`kernel.wasm` has 43 imports. Each is put in one class:

| Class | Imports | On replay |
| --- | --- | --- |
| input | the clock, random bytes, `input`, `input_ready`, `signalled`, and what every `net_*` returns | answered from the record |
| start | arguments, environment, files of a shared directory | compared with the record by digest |
| image | `layer_*` | the same image, by digest |
| output | standard output and error, what `net_send` is given, changes to a shared directory, the exit code | compared with the record, and not sent or written |
| engine | `load`, `enter`, `clear`, `drop`, `vacate` | done again; must not change a result |

CI fails for an import that is in no class. A source of difference cannot then
be added without somebody deciding what it is.

The one input that is not an import's answer is the end of a slice. `enter`
does return how far it ran, but it is called far too often to write down, and
the interpreter does not call it. The scheduler writes it instead: how many
bursts ended some other way since the last one, and how many instructions this
one ran. A replay runs each burst to that count, with the last instructions
interpreted.

Every slice end is written, also when one thread runs alone, because the clock
and signals are looked at there too. That is one small entry per 200,000
instructions, about 400 for a start of Python. It also means that a replay of a
single thread pays for exact ends. Writing only the ends at which something
happened would remove that, and is left until the simple form works.

## 5. What is promised

The same kernel, given the same image and the same record, makes the same
system calls in the same order, and the same output and exit code, whether its
code is interpreted or translated.

- **The same kernel**, by digest. Another version refuses the record and says
  which version made it. What a fixed bug changes is not emulated.
- **The same kind of processor.** Wasm leaves the bits of a NaN open, nautra
  does not ask the engine to fix them, and x86-64 and arm64 have not been
  compared. The promise widens when they have.
- **Not the same speed**, and not the translator's own counts.

A replay that asks for something other than what the record has next ends with
exit code 3, as it does for a Wasm workload. It never goes on with an answer it
made up.

## 6. What a record holds

Everything the program was told: what it read from the network and standard
input, and the random bytes its keys came from. That is more than a Wasm
workload's record, which has no random bytes.

- A secret given with `--secret` is put on the request outside the guest, so it
  is not in the kernel's inputs. A check holds this: a run with a known secret,
  and a search of its record.
- Files of a shared directory are named by digest and their bytes are kept
  beside the record. The kernel already reads them once, when the run starts
  (ADR-0013 §8), so nothing has to be caught later.
- The record is encrypted where it is kept. Where its key lives is settled
  before step 2.

A receipt of a run names the image, the grants, the kernel, the record and the
output, each by digest, and contains none of them. Somebody with the record can
then check the receipt by running it, and not only check who signed it.

## 7. When it cannot be recorded

A run that cannot be recorded in full is refused before it starts: at first
`--warm` and `-p`. A record that could not be written to its end says so, and
`inspect` shows how far it goes. No run is called replayable that is not.

## 8. In this order

1. **Python's three threads, recorded and replayed**, with the clock, random
   bytes and slice ends only. Done when a record from each way of running
   (interpreter, first run, later run) replays the same on all three, 15 of 15,
   and recording adds no more than 5% to a later run.
2. **The rest of the inputs**: network, standard input, signals, shared
   directories; then `--record` and `replay` accept `--linux`.
3. **x86-64 against arm64**, one record on both.
4. **The receipt.**
5. **Going on from a record**, with `--warm` states as places to start.

## 9. What would change this

- Recording that costs more than 5%, or a record that grows faster than the
  run's own traffic by much. Step 1 measures both.
- A translated loop that overruns its budget by more than the interpreted tail.
  2,048 instructions were enough in every run so far, which is no proof. The
  replay has to notice an overrun and stop, and the translator should give a
  bound.
- A result that depends on the engine in some way besides slice ends. The
  measurements show none, over a shell pipeline, Python and Node.js.

## 10. What it does not do

- It does not repeat what a run did to the world. A replay sends nothing.
- It does not show that a program is right, only what it did.
- Threads still share one processor (#98). Running them in parallel would undo
  this, since the order of their writes to memory could not be written down at
  this price.
