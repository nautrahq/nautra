# Nautra against containers and wasmtime, each request in a fresh isolated run

How many requests a second, how fast, and how much memory, when every request runs in a sandbox of its own: Nautra's `[invoke]` (a fresh wasm instance per request) against `wasmtime serve` (the same engine, a fresh instance per request), `crun` and `runc` called directly (a fresh container per request, no daemon), `docker run --rm`, and `docker exec` into one warm container. Every runner runs a program built from the same Almide source. [日本語](README.ja.md)

## Results

Measured on 2026-12-08 on two Google Cloud VMs: t2a-standard-8 (Ampere Altra, 8 Arm cores) and n2-standard-8 (Xeon 2.8 GHz, 8 vCPUs), both with 32 GB, Ubuntu 24.04 and kernel 7.0. Nautra is main at f9c050c, which runs `[invoke]` core modules from a guest prepared once, in a pooled instance (#27); it is built as the release is, static against musl, with Almide 0.70.0-rc1. The guests are built with Almide 0.71.0-rc1, which has the wasm compute fix (almide #5069). wasmtime 49.0.4 is the release that Nautra embeds; crun 1.14.1, runc 1.3.4 and Docker 29.1.3 are Ubuntu's packages.

Every value is the median of 5 repetitions, with the lowest and highest in brackets. Throughput was measured at 1, 2, 4, 8, 16 and 32 requests at a time; the table gives each runner's best concurrency.

The numbers measured before #27, with the guests built by Almide 0.70.0, are in `results-gce-*-baselines-e5eff77/`. They no longer describe Nautra: there, `wasmtime serve` served 3.0 to 3.7 times as many echo requests as Nautra.

### Requests a second, each request a fresh isolated run

`echo` answers a 3-byte body with one line. `hash` returns the SHA-256 of a 64 KiB body, computed in the guest.

| Runner | Arm, echo | Arm, hash | Intel, echo | Intel, hash |
| --- | --- | --- | --- | --- |
| Nautra `[invoke]`, 25 s deadline | **44,801** (44,563..45,645), c=32 | **4,371** (4,338..4,374), c=32 | **69,742** (65,958..70,376), c=32 | **2,920** (2,910..2,958), c=16 |
| Nautra `[invoke]`, no deadline | 35,365 (34,839..35,421), c=32 | 4,064 (3,978..4,100), c=8 | 53,424 (51,192..55,134), c=32 | 3,279 (3,207..3,371), c=8 |
| `wasmtime serve`, a fresh instance per request, no deadline | 12,735 (12,381..12,870), c=16 | 4,329 (4,293..4,363), c=32 | 20,840 (18,893..21,391), c=32 | 3,338 (3,307..3,381), c=8 |
| `crun run`, a fresh container per request | 627 (618..652), c=16 | 573 (558..586), c=16 | 738 (718..758), c=16 | 671 (637..710), c=32 |
| `runc run`, a fresh container per request | 228 (219..243), c=16 | 221 (216..226), c=16 | 256 (245..261), c=16 | 251 (248..269), c=16 |
| `docker run --rm -i --network none` | 4 (3..4), c=2 | 4 (3..4), c=2 | 4 (4..5), c=2 | 3 (3..4), c=2 |
| `docker exec` into one warm container (not isolated per request) | 121 (119..127), c=32 | 118 (107..121), c=32 | 103 (98..105), c=32 | 103 (103..110), c=32 |

### Latency of one request at a time (p50 / p99, ms)

| Runner | Arm, echo | Arm, hash | Intel, echo | Intel, hash |
| --- | --- | --- | --- | --- |
| Nautra `[invoke]`, 25 s deadline | 0.13 (0.13..0.14) / 0.19 (0.18..0.20) | 1.64 (1.62..1.65) / 1.78 (1.77..6.37) | 0.07 (0.07..0.09) / 0.16 (0.16..0.18) | 1.30 (1.29..1.30) / 1.50 (1.46..1.55) |
| Nautra `[invoke]`, no deadline | 0.12 (0.11..0.12) / 0.16 (0.16..0.17) | 1.30 (1.29..1.33) / 1.43 (1.41..1.50) | 0.09 (0.08..0.10) / 0.21 (0.17..0.36) | 1.06 (1.06..1.10) / 1.28 (1.27..1.37) |
| `wasmtime serve`, fresh | 0.34 (0.34..0.35) / 0.42 (0.41..0.44) | 1.49 (1.43..1.54) / 1.65 (1.63..1.75) | 0.24 (0.21..0.25) / 0.36 (0.35..0.38) | 1.30 (1.29..1.32) / 1.53 (1.46..1.55) |
| `crun run` | 7.4 (7.1..7.6) / 8.4 (7.6..16.5) | 8.1 (8.0..8.6) / 9.0 (8.7..9.9) | 6.3 (5.9..6.9) / 7.2 (6.4..8.6) | 6.7 (6.0..6.8) / 7.2 (7.1..7.4) |
| `runc run` | 25.8 (25.0..26.2) / 34.4 (32.4..35.7) | 27.0 (25.6..27.9) / 36.8 (32.4..38.4) | 20.0 (19.1..20.9) / 24.7 (21.6..27.1) | 20.2 (19.1..20.3) / 24.1 (23.2..28.0) |
| `docker run` | 274 (248..279) / 330 (290..343) | 282 (274..293) / 368 (354..400) | 268 (263..285) / 355 (342..411) | 296 (289..305) / 409 (394..436) |
| `docker exec` (not isolated) | 47.0 (46.2..47.9) / 58.5 (53.8..60.1) | 47.9 (46.9..48.8) / 59.0 (53.6..63.0) | 51.2 (50.9..52.6) / 57.6 (55.5..58.9) | 51.4 (50.4..51.9) / 58.2 (56.3..60.3) |

The latency at each runner's best concurrency, and the requests a second at every concurrency, are in `summary.md` in each results folder.

### Start, memory and compute

| | Arm | Intel |
| --- | --- | --- |
| **Start, print one line, exit (ms)** | | |
| Nautra `run` | 12.9 (12.8..14.0) | 5.7 (5.6..5.8) |
| `wasmtime run` | 15.0 (13.4..17.0) | 4.7 (4.6..4.9) |
| `wasmtime run`, precompiled `.cwasm` | 13.1 (12.7..13.9) | 4.2 (4.2..4.3) |
| `crun run` | 7.1 (7.0..7.4) | 6.0 (5.9..6.3) |
| `runc run` | 25.5 (25.3..26.1) | 19.9 (19.7..20.2) |
| `docker run --rm --network none` | 275 (270..279) | 252 (247..257) |
| native binary, no sandbox | 0.4 (0.3..0.4) | 0.2 (0.2..0.2) |
| **50 idle instances held open at once: VM memory used (MiB)** | | |
| Nautra `run -i` | +178 (+146..+240) | +204 (+182..+263) |
| `wasmtime run` | +111 (+73..+127) | +103 (+85..+114) |
| `crun run` | +11 (+6..+16) | +1 (+0..+7) |
| `runc run` | +161 (+154..+189) | +147 (+122..+176) |
| `docker run -d` | +226 (+186..+263) | +153 (+146..+199) |
| **Server memory, idle / peak after the whole sweep (MiB)** | | |
| Nautra `[invoke]`, 25 s deadline, echo / hash | 17 / 21, 18 / 36 | 21 / 25, 23 / 41 |
| Nautra `[invoke]`, no deadline, echo / hash | 16 / 31, 17 / 98 | 21 / 42, 22 / 102 |
| `wasmtime serve`, fresh, echo / hash | 30 / 34, 31 / 51 | 34 / 37, 34 / 56 |
| **Cores the server used at 32 requests at a time, echo / hash** | | |
| Nautra `[invoke]`, 25 s deadline | 6.8 / 7.5 | 6.9 / 7.8 |
| Nautra `[invoke]`, no deadline | 6.1 / 5.9 | 6.4 / 6.5 |
| `wasmtime serve`, fresh | 6.9 / 7.7 | 7.4 / 7.8 |
| **xorshift64, 300 million rounds (s)** | | |
| Nautra `run` | 0.42 (0.42..0.43) | 0.60 (0.60..0.60) |
| `wasmtime run` | 0.42 (0.42..0.42) | 0.60 (0.60..0.60) |
| native binary | 0.30 (0.30..0.30) | 0.59 (0.59..0.59) |

### What the numbers say

- **Against containers, Nautra holds, by more than before.** With a fresh sandbox per request, Nautra serves 71 times as many echo requests a second as `crun` on Arm (44,801 against 627) and 95 times on Intel (69,742 against 738). With the 64 KiB hash it is 7.6 times on Arm (4,371 against 573) and 4.4 times on Intel (2,920 against 671). One request at a time answers in 0.13 ms on Arm and 0.07 ms on Intel, against crun's 7.4 and 6.3 ms. `docker run` manages 4 requests a second at any concurrency, more than 10,000 times fewer than Nautra.
- **Against wasmtime serve, Nautra now serves more small requests, and is level when the guest computes.** With a fresh instance per request, Nautra serves 3.5 times as many echo requests as `wasmtime serve` on Arm (44,801 against 12,735) and 3.3 times on Intel (69,742 against 20,840); comparing Nautra's lowest repetition with wasmtime's highest, 3.5 and 3.1 times. One request at a time it answers in 0.13 ms against 0.34 ms on Arm, 0.07 ms against 0.24 ms on Intel. With the 64 KiB hash, where the guest's SHA-256 takes most of the time, the two are level on Arm (4,371 against 4,329) and Nautra is 13% behind on Intel (2,920 against 3,338). At 32 requests at a time both use about 7 of the 8 cores.
- **The guests are not the same kind, so the echo lead is not all Nautra's.** `[invoke]` runs a WASI 0.1 core module (3.7 KB for echo) that reads the body on stdin; `wasmtime serve` takes only HTTP components, so it runs the same Almide program built as a WASI 0.3 `wasi:http` component (54 KB). Instantiating a component and passing the request through `wasi:http` costs more per request than a core module and a pipe, and echo does almost nothing else, so part of the 3.3 to 3.5 times comes from the lighter kind of guest that `[invoke]` runs. The two cannot be given the same guest: `wasmtime serve` does not run core modules, and `[invoke]` does not run HTTP components. The hash results, where the guest's own work dominates, are the closer comparison of the work done per request.
- **The deadline does not explain the lead.** With no deadline, as `wasmtime serve` runs, Nautra serves 35,365 echo requests a second on Arm and 53,424 on Intel, still 2.8 and 2.6 times `wasmtime serve`; with hash it is 6% behind on Arm (4,064 against 4,329) and level on Intel (3,279 against 3,338). One request at a time, no deadline is faster: hash takes 1.30 ms instead of 1.64 ms on Arm, since no epoch checks are compiled into the guest. At many requests at a time it is slower, because a run with no deadline is given a thread of the blocking pool, so that it cannot hold up other requests, and that hand-over costs more than the checks; it also used fewer cores (6.1 against 6.8 on Arm for echo).
- **Start is not a win over a direct container runtime.** `crun` starts a container in 7.1 ms on Arm, against Nautra's 12.9 ms. On Intel, Nautra (5.7 ms) is a little ahead of crun (6.0 ms) and behind `wasmtime run` (4.7 ms). Nautra starts 20 to 45 times faster than `docker run`, but that comparison is against the slowest way to start a container.
- **Memory per idle instance is not a win either.** 50 waiting Nautra processes take +178 MiB on Arm and +204 MiB on Intel; 50 crun containers take +11 and +1 MiB, within the noise of the measurement. Nautra also takes more than `wasmtime run` (+111 and +103 MiB). It is level with `runc` and `docker run`, whose Go processes are what cost memory. As a server, `[invoke]` with a deadline stays small: 17 to 23 MiB idle and at most 41 MiB after the whole sweep, less than `wasmtime serve`.
- **Compute is the engine's, and with Almide 0.71.0-rc1 close to native.** Nautra and `wasmtime run` take the same time for xorshift64: 0.42 s on Arm, 1.4 times the native binary's 0.30 s, and 0.60 s on Intel, level with the native 0.59 s. With the guests built by Almide 0.70.0 the same program took 1.37 s and 1.63 s (`results-gce-*-baselines-e5eff77/`). The native binary on Intel took 0.54 s then and 0.59 s now.

### Instances kept for more than one request

`wasmtime serve` keeps an instance of a WASI 0.3 component for up to 128 requests by default, and Nautra's `run -p` keeps one instance for every request. These do not give each request a fresh instance, so they are a different comparison. Both run the same component:

| Runner | Arm, echo | Arm, hash | Intel, echo | Intel, hash |
| --- | --- | --- | --- | --- |
| Nautra `run -p` | 61,324 (59,777..63,536), c=32 | 7,014 (6,918..7,146), c=16 | 87,839 (82,730..89,463), c=32 | 4,086 (4,037..4,176), c=16 |
| `wasmtime serve`, default reuse | 45,955 (45,412..46,900), c=32 | 6,890 (6,833..6,916), c=32 | 67,313 (66,501..68,150), c=32 | 4,100 (4,085..4,138), c=32 |

Nautra's `[invoke]`, with a fresh instance per request, serves about as many echo requests as `wasmtime serve` keeping its instances (44,801 against 45,955 on Arm, 69,742 against 67,313 on Intel).

### Before judgment moves from Rust into Almide (a415158)

The point that later changes under ADR-0006 are compared against. Measured on 2026-12-20 on the same two VMs with main at a415158 (nautra 0.8.0), built on each VM as the release is (static, musl, `--release --target-cpu portable`) with the Almide it pins, 0.72.0-rc3, which also built every guest. All four parts of `baselines.sh`, 5 repetitions. Results: `results-gce-arm-a415158/`, `results-gce-intel-a415158/`.

| Runner | Arm, hash | Arm, echo | Intel, hash | Intel, echo |
| --- | --- | --- | --- | --- |
| Nautra `[invoke]`, 25 s deadline | 5,011 (4,847..5,058), c=16 | 73,759 (68,098..75,456), c=32 | 2,999 (2,969..3,016), c=16 | 84,245 (82,990..84,814), c=32 |
| `wasmtime serve`, fresh, 25 s deadline | 3,513 (3,454..3,534), c=32 | 13,042 (10,406..13,166), c=16 | 2,209 (2,204..2,215), c=8 | 15,166 (15,047..15,309), c=16 |
| `wasmtime serve`, fresh, 25 s deadline, Nautra's pool settings | 4,315 (4,171..4,364), c=32 | 22,913 (18,157..24,070), c=16 | 2,507 (2,496..2,517), c=16 | 22,013 (21,832..22,163), c=32 |
| Nautra `[invoke]`, no deadline | 5,876 (5,807..5,910), c=32 | 63,253 (60,889..68,138), c=32 | 4,078 (4,067..4,097), c=16 | 88,031 (86,389..88,567), c=32 |
| `wasmtime serve`, fresh, no deadline | 4,017 (3,997..4,042), c=32 | 12,568 (10,767..13,347), c=16 | 2,913 (2,887..2,932), c=32 | 15,463 (15,327..15,596), c=16 |
| `wasmtime serve`, fresh, no deadline, Nautra's pool settings | 5,074 (4,861..5,125), c=32 | 24,408 (20,018..24,711), c=16 | 3,412 (3,335..3,436), c=32 | 22,735 (22,527..22,861), c=32 |

One request at a time, hash, p50 / p99 (ms): Nautra `[invoke]` with the deadline 1.48 / 1.62 on Arm and 1.50 / 1.67 on Intel, `wasmtime serve` with it 1.87 / 2.04 and 2.12 / 2.34. The start, compute, memory, component and container numbers are in each folder's `summary.md`. On Arm, echo varied more than usual between repetitions (up to 26% between the lowest and the highest for `wasmtime serve`, 12% for Nautra): compare a later Arm echo number against the range, not the median alone.

`baselines.sh` now publishes `nautra run -p` as `-p 8081:80`: since c0e3e5a the run line takes this machine's port and then the workload's own, as Docker's does, and the old `-p 127.0.0.1:8081` is refused.

### Against wasmtime serve, like for like (e479721)

The tables above are main at f9c050c. Measured again on the same two VMs on 2026-12-08 with e479721, which keeps the pool's memory resident between runs and runs a request with no deadline on one of a set of threads, one per core (see below). `wasmtime serve` (49.0.4) was run four ways: as before; with `-W timeout=25s`, the deadline `invoke.toml` gives Nautra, which compiles the same epoch checks into the guest and arms the deadline for each request; and both of those again with the pool settings Nautra now uses (`-O pooling-memory-keep-resident=1048576 -O pooling-table-keep-resident=65536 -O pooling-pagemap-scan=auto`). Only the HTTP runners were measured (`SECTIONS=3 CONTAINERS=0`). Results: `results-gce-arm-e479721/`, `results-gce-intel-e479721/`.

| Runner | Arm, hash | Arm, echo | Intel, hash | Intel, echo |
| --- | --- | --- | --- | --- |
| Nautra `[invoke]`, 25 s deadline | **4,981** (4,918..5,015), c=16 | **81,190** (79,574..82,036), c=32 | **3,013** (3,010..3,028), c=16 | 93,962 (92,241..94,384), c=32 |
| `wasmtime serve`, fresh, 25 s deadline | 3,820 (3,808..3,844), c=32 | 12,844 (12,781..13,094), c=16 | 2,397 (2,387..2,440), c=16 | 16,276 (15,882..16,637), c=32 |
| `wasmtime serve`, fresh, 25 s deadline, Nautra's pool settings | 4,508 (4,406..4,554), c=32 | 22,071 (21,312..22,282), c=16 | 2,732 (2,667..2,747), c=8 | 23,721 (23,290..23,788), c=32 |
| Nautra `[invoke]`, no deadline | **5,930** (5,846..6,014), c=32 | 68,961 (68,464..70,132), c=32 | **4,134** (4,118..4,144), c=16 | **95,770** (93,968..95,874), c=32 |
| `wasmtime serve`, fresh, no deadline | 4,384 (4,364..4,410), c=16 | 12,773 (12,523..13,043), c=32 | 3,141 (3,119..3,171), c=16 | 16,838 (16,201..16,911), c=32 |
| `wasmtime serve`, fresh, no deadline, Nautra's pool settings | 5,274 (5,182..5,354), c=32 | 22,773 (22,465..23,921), c=16 | 3,681 (3,572..3,766), c=32 | 24,548 (23,252..24,755), c=32 |

One request at a time, hash, p50 / p99 (ms):

| Runner | Arm | Intel |
| --- | --- | --- |
| Nautra `[invoke]`, 25 s deadline | 1.50 (1.49..1.51) / 1.63 (1.62..1.64) | 1.48 (1.46..1.50) / 1.66 (1.63..1.69) |
| `wasmtime serve`, fresh, 25 s deadline | 1.74 (1.72..1.78) / 1.91 (1.88..1.94) | 1.93 (1.91..1.99) / 2.11 (2.10..2.22) |
| Nautra `[invoke]`, no deadline | 1.17 (1.17..1.18) / 1.29 (1.29..1.30) | 1.11 (1.07..1.14) / 1.26 (1.17..1.27) |
| `wasmtime serve`, fresh, no deadline | 1.45 (1.44..1.46) / 1.62 (1.59..1.63) | 1.46 (1.45..1.49) / 1.63 (1.61..1.65) |

- **hash, with the same deadline on both:** Nautra serves 30% more requests a second than `wasmtime serve` on Arm (4,981 against 3,820) and 26% more on Intel (3,013 against 2,397). Against `wasmtime serve` given the same pool settings, 10% more on both (4,981 against 4,508; 3,013 against 2,732). No range overlaps.
- **hash, with no deadline on either:** 35% more on Arm (5,930 against 4,384) and 32% more on Intel (4,134 against 3,141); 12% more than `wasmtime serve` with the same pool settings (5,930 against 5,274; 4,134 against 3,681). No range overlaps.
- **The deadline costs the guest a lot, on both runtimes.** The epoch checks a deadline compiles in cost this SHA-256 guest 13 to 26% of its throughput under `wasmtime serve` and 16 to 27% under Nautra; at one request at a time, 0.3 to 0.5 ms of 1.1 to 1.5 ms. Earlier profiles of Nautra with a deadline against `wasmtime serve` without one (81% against 69% of the samples in guest code) measured this, not a difference between the two builds of the guest: with no deadline on either, Nautra's guest code took 0.90 ms of CPU a request on Arm and `wasmtime serve`'s 0.90 ms (both with these pool settings), and on Intel 1.57 ms against 1.80 ms (both with wasmtime's default pool). These are perf profiles at 32 at a time, with perf maps of the JIT code, taken while this change was made.
- **echo, with no deadline, is slower than with one on Arm** (68,961 against 81,190): a run with no deadline is handed to another thread and its answer handed back, which costs more than a 3-byte request takes to run. On Intel the two are level.
- **Memory.** A slot that has been used keeps up to 1 MiB of its memory resident. After the hash sweep, Nautra with no deadline held 61 MiB on Arm and 52 MiB on Intel (34 and 38 for `wasmtime serve` as it comes, 60 and 70 with the same settings); with a deadline, 39 and 44.

What changed in Nautra, and why:

- **The pool keeps memory resident.** wasmtime's default hands every page a run touched back to the kernel when the instance ends (`madvise`). The next run faults each page in again, and handing pages back makes the kernel flush the TLB of every core the process runs on. Under `wasmtime serve` at 32 at a time on Intel that was about 96 page faults a request (887,000 in 3 s), and the IPIs and page faults were most of the kernel's 16% of the samples. With up to 1 MiB of each memory kept and reset in place (`PAGEMAP_SCAN` finds the pages a run touched), the same load took 5 faults in 3 s and the kernel's share fell to 6%.
- **A run with no deadline goes to a thread for such runs, one per core.** Before, each went to tokio's blocking pool, which starts a thread whenever none is idle: at 32 at a time, Nautra used 5.9 of 8 cores on Arm and 6.5 on Intel, and lost to `wasmtime serve`. Now there are as many such threads as cores, the most recently idle one takes the next run, and a run that waits 10 ms with every thread busy gets a thread of its own, so a long run with no deadline still holds up no other request (`scripts/integration.py` checks this).
- Running runs with no deadline on the service's threads with epoch yields instead was measured and not taken: the epoch checks cost more than the threads save (Intel, 32 at a time: 2,725 against 2,993 with the blocking pool).

### Components against components (dc6d6b6)

dc6d6b6 is this change before it was rebased onto the move to Almide 0.70.2 (#30); Nautra was built with Almide 0.70.0, as for e479721.

`[invoke]` now prepares a WASI 0.2 or 0.3 command component once, as it does a module, and gives each request a fresh instance from the same pool. The same `echo.almd` and `hash.almd` were built as command components by Almide 0.71.0-rc1 (`--component` for WASI 0.2; `ALMIDE_COMPONENT_P3=1 … --component --allow-switch ALMIDE_COMPONENT_P3` for WASI 0.3, see `build.sh`), with the body on stdin and the answer on stdout, and run under `[invoke]` beside the module and `wasmtime serve` with its `wasi:http` component. Measured on 2026-12-08 on the same VMs, the HTTP runners only; results in `results-gce-arm-dc6d6b6/` and `results-gce-intel-dc6d6b6/`.

| Runner | Arm, hash | Arm, echo | Intel, hash | Intel, echo |
| --- | --- | --- | --- | --- |
| Nautra `[invoke]`, WASI 0.3 component, 25 s deadline | **4,929** (4,877..4,979), c=16 | **54,190** (52,858..56,162), c=32 | **2,975** (2,887..2,987), c=16 | **70,650** (69,843..71,356), c=32 |
| Nautra `[invoke]`, WASI 0.2 component, 25 s deadline | 4,863 (4,834..4,876), c=32 | 61,032 (60,030..61,226), c=32 | 2,909 (2,846..2,934), c=16 | 75,692 (74,624..76,192), c=32 |
| Nautra `[invoke]`, WASI 0.1 module, 25 s deadline | 5,042 (4,971..5,069), c=16 | 81,919 (79,507..83,352), c=32 | 3,022 (2,951..3,028), c=16 | 93,563 (92,305..93,867), c=32 |
| `wasmtime serve`, fresh, 25 s deadline | 3,843 (3,824..3,859), c=16 | 12,940 (12,707..13,048), c=16 | 2,425 (2,259..2,440), c=16 | 15,905 (15,783..16,052), c=16 |
| `wasmtime serve`, fresh, 25 s deadline, Nautra's pool settings | 4,599 (4,548..4,641), c=32 | 22,641 (21,867..24,550), c=16 | 2,755 (2,702..2,794), c=16 | 23,251 (22,906..23,362), c=32 |
| Nautra `[invoke]`, WASI 0.3 component, no deadline | **5,690** (5,641..5,734), c=32 | **54,348** (53,832..55,607), c=32 | **4,057** (4,015..4,081), c=16 | **71,047** (69,752..71,426), c=32 |
| Nautra `[invoke]`, WASI 0.2 component, no deadline | 5,650 (5,625..5,727), c=32 | 56,583 (55,804..59,040), c=32 | 3,957 (3,394..3,970), c=16 | 75,794 (74,441..77,046), c=32 |
| Nautra `[invoke]`, WASI 0.1 module, no deadline | 5,940 (5,892..5,989), c=32 | 69,121 (68,604..72,249), c=32 | 4,129 (4,061..4,145), c=16 | 94,979 (94,112..95,409), c=32 |
| `wasmtime serve`, fresh, no deadline | 4,403 (4,397..4,428), c=32 | 12,812 (12,592..13,222), c=16 | 3,156 (3,126..3,181), c=32 | 16,125 (15,958..16,196), c=16 |
| `wasmtime serve`, fresh, no deadline, Nautra's pool settings | 5,337 (5,271..5,379), c=32 | 23,055 (22,491..23,925), c=16 | 3,752 (3,700..3,764), c=16 | 23,778 (23,373..24,060), c=32 |

One request at a time, p50 (ms): hash, WASI 0.3 component 1.50 (Arm) and 1.51 (Intel) with the deadline, 1.21 and 1.16 without; `wasmtime serve` 1.72 and 1.93 with it, 1.42 and 1.46 without. echo, WASI 0.3 component 0.14 and 0.12 with it, 0.12 and 0.11 without; `wasmtime serve` 0.33 and 0.30, 0.32 and 0.28.

- **A component under Nautra serves more than `wasmtime serve` on both workloads and both machines.** hash, WASI 0.3, with the deadline: 28% more on Arm (4,929 against 3,843) and 23% more on Intel (2,975 against 2,425); without: 29% more on both (5,690 against 4,403; 4,057 against 3,156). echo: 4.2 times on Arm (54,190 against 12,940) and 4.4 times on Intel (70,650 against 15,905). No range overlaps.
- **Against `wasmtime serve` with Nautra's pool settings** the lead on hash is 7 to 8% (4,929 against 4,599 and 2,975 against 2,755 with the deadline; 5,690 against 5,337 and 4,057 against 3,752 without), with no overlap; the WASI 0.2 component with no deadline on Intel overlaps it (3,394..3,970 against 3,700..3,764).
- **The component is a little slower than the module**: on hash 1 to 4%, on echo 21 to 34% (Arm, 54,190 against 81,919 with the deadline). Instantiating a component (three core modules, its resource table and the WASI 0.3 task machinery) costs more than one module, and that shows where the run itself is short.
- **Memory** after the hash sweep: WASI 0.3 component 39 MiB (Arm) and 46 (Intel) with the deadline, 61 and 57 without, as for the module.

## What is compared

- **The same source.** Each program in `src/` is built as wasm for Nautra and `wasmtime run`, and as a static Linux binary (musl) in a `FROM scratch` image for the containers, all with Almide 0.71.0-rc1. `web_echo.almd` and `web_hash.almd` are the same two programs as `wasi:http` handlers (WASI 0.3 components), because `wasmtime serve` takes only HTTP components. `hash` computes SHA-256 with Almide's `hash` module, compiled into the guest.
- **The containers.** crun and runc are called directly on an OCI bundle unpacked from the same `FROM scratch` image that `docker run` uses, with a read-only root and the default namespaces of `crun spec` (its own network namespace with no network, as `--network none`). Each request is `crun run` or `runc run` with a new name, the body on stdin. `docker run` is given `--network none` as well, its faster setting. `docker exec` shares one container across every request: it is the floor for Docker when isolation between requests is given up, not the same thing.
- **Nautra.** `[invoke]` (`invoke.toml`) runs `echo.wasm` or `hash.wasm` once per POST, with the body on stdin and a 32 MiB memory limit, once with a 25 s deadline and once with none. `wasmtime serve` runs with no limits.
- **Load.** HTTP runners are driven by wrk with keep-alive connections, one connection per request in flight, 5 s per point. A Python client tops out below what these servers can do, so it would measure itself. Container runners are driven by Python, which starts one process per request from a pool of threads, as a server that starts a container per request would; at least 30 requests per point, and 8 per thread for crun and runc. The load generator runs on the same 8 cores as the runner.
- **Cores used** are the CPU time of the server process over 4 s in the middle of an 8 s wrk run at 32 connections, 3 rounds; 1 is one core.
- **Repetitions.** Every throughput point, start time, compute time and density round was run 5 times; the repetitions of one point are spread across the whole run, not taken back to back.
- **Run on the VM itself, as root**, so that crun and runc can be called without a daemon.

## What it does not say

- **The isolation differs.** The containers share the Linux kernel and are separated with namespaces and cgroups; Nautra is a wasm sandbox that reaches nothing it was not granted. A container runs anything; Nautra runs only wasm.
- **The guest kinds differ between Nautra and `wasmtime serve`**, as above: a core module over stdin against an HTTP component.
- **wrk ended some connections with a request in flight** at the end of a 5 s run; wasmtime serve logged these (up to 104 in the 30 runs of one sweep). wrk counted no errors and no responses other than 200.
- **The Intel build of Nautra was cross-compiled** on Arm, with clang for its C parts, not built the way the release is.
- **Not measured on a hosted platform.**

## Running it

```
$ rustup target add aarch64-unknown-linux-musl
$ PROBE=<pqc-litmus>/api/src/main.almd ./build.sh   # PROBE is optional
$ ./run.sh results                                  # the earlier comparison with Docker
```

For the comparison with every runner, on the VM: install `crun runc hyperfine wrk` from Ubuntu and wasmtime from its release, put `out/` at `/w` and `nautra` and `wasmtime` on PATH, load the `nb-*:native` images, then run `sudo bash /w/baselines.sh results` (`REPS`, `SECS` and `CS` change the repetitions, the seconds per point and the concurrencies). `python3 summarize.py results` prints the tables. On x86-64, set `TARGET=x86_64-unknown-linux-musl` for `build.sh`. To measure a build of a branch, give its Linux binary as `NAUTRA_BINARY=path/to/nautra`.

## The recorded runs

| Folder | Machine | Nautra |
| --- | --- | --- |
| `results-gce-arm-a415158/` | GCE t2a-standard-8 | a415158 with Almide 0.72.0-rc3, before judgment moves into Almide (ADR-0006): all four parts |
| `results-gce-intel-a415158/` | GCE n2-standard-8 | a415158 with Almide 0.72.0-rc3, before judgment moves into Almide (ADR-0006): all four parts |
| `results-gce-arm-dc6d6b6/` | GCE t2a-standard-8 | dc6d6b6, echo and hash also as WASI 0.2 and 0.3 command components under `[invoke]` |
| `results-gce-intel-dc6d6b6/` | GCE n2-standard-8 | dc6d6b6, echo and hash also as WASI 0.2 and 0.3 command components under `[invoke]` |
| `results-gce-arm-e479721/` | GCE t2a-standard-8 | e479721, the HTTP runners only, with `wasmtime serve` given the same deadline and the same pool settings |
| `results-gce-intel-e479721/` | GCE n2-standard-8 | e479721, the HTTP runners only, with `wasmtime serve` given the same deadline and the same pool settings |
| `results-gce-arm-baselines/` | GCE t2a-standard-8 | main at f9c050c, guests by Almide 0.71.0-rc1, against wasmtime, crun, runc and Docker (the numbers above) |
| `results-gce-intel-baselines/` | GCE n2-standard-8 | main at f9c050c, guests by Almide 0.71.0-rc1, against wasmtime, crun, runc and Docker (the numbers above) |
| `results-gce-arm-baselines-e5eff77/` | GCE t2a-standard-8 | before #27: main at e5eff77, guests by Almide 0.70.0 |
| `results-gce-intel-baselines-e5eff77/` | GCE n2-standard-8 | before #27: main at e5eff77, guests by Almide 0.70.0 |
| `results-gce-arm-pr21-pr22/` | GCE t2a-standard-8 | main with #21 and #22, against Docker |
| `results-gce-arm-0.3.0/` | GCE t2a-standard-8 | 0.3.0, against Docker |
| `results-gce-intel-0.3.0/` | GCE n2-standard-8 | 0.3.0, against Docker |
| `results-gce-arm-thp/` | GCE t2a-standard-8 | main against #22, and the settings tried for #22 |
| `results-mac-0.3.0/` | Docker Desktop, M4 Pro | 0.3.0, and #21 before and after (`beforeafter.txt`) |

## Earlier: Nautra against Docker only

On t2a-standard-8, 2026-12-07, measured inside a container with the Docker socket mounted and a Python client, one run per point. "Nautra now" is main with #21 (the engine and compiled guest kept for the life of the process) and #22 (transparent huge pages off).

| | Nautra 0.3.0 | Nautra now | Docker |
| --- | --- | --- | --- |
| Start, print one line, exit | 15.0 ms | 14.3 ms | 317 ms |
| Start the pqc-litmus probe (129 KB wasm) | 43.6 ms | 48.0 ms | |
| One request, one fresh isolated run | 7.0 ms | 4.4 ms | 339 ms (`--network none`: 310 ms) |
| Requests a second, 14 at a time | 531 | 2,103 | 2.0 (p50 7.1 s) |
| `[invoke]` server memory, idle / peak at 28 at a time | 99 / 366 MiB | 17 / 21 MiB | |
| 50 instances waiting at once, memory used on the VM | +1,857 MiB | +227 MiB | +246 MiB |

The start of a large guest got 4 ms slower with #22: compiling it touches more memory, now in 4 KiB pages. Fewer compiling threads would save more memory (+86 MiB for 50) but the probe would take 171 ms to start (`results-gce-arm-thp/`).
