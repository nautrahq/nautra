# Changelog

What a person using nautra would notice, newest first. A change that breaks
a command line, a file's format or the store on disk is marked **Breaking**.
Releases before this file was started are described on the
[releases page](https://github.com/nautrahq/nautra/releases).

## 0.10.0 — 2026-12-28

### Added

- [`nautra web -o DIR IMAGE`](docs/reference/cli/web.md) writes a site of static
  files that runs a Linux image in the browser of whoever opens it, with no
  server: `nautra web -o site docker.io/library/redmine:6-alpine`.
  The image is kept in the browser's storage and read from there in parts, so
  that it is downloaded once and takes no memory of its own. `--name` says what
  the page calls the application.

- [`nautra load`](docs/reference/cli/load.md) takes in what `docker save` writes, so
  an image built on this machine runs here, or goes into a site, without a
  registry: `docker save my-app | nautra load`.

- [`nautra translate`](docs/reference/cli/translate.md) makes a Linux image that
  carries its translated code: `nautra translate -t agent:ahead agent python3 -c
  'import pandas'`. Where it is pulled no run translates that code again, with
  `--timeout` or without.

### Changed

- An image for another processor is refused with the line that builds one for this
  kernel: `docker build --platform linux/arm64`.
- A Linux guest in the browser takes less memory: translated code that has not
  been used for a while is given up, and less of it is made. A Rails application
  took about 510 MB in Chrome where it took 650.
- A Linux guest calls functions faster: goroutines that take turns do so in a
  fifth less time, small allocations in Go too, and regular expressions and
  SQLite in Python take about a tenth less or better.
- Two processes in a Linux guest that answer each other through pipes, a byte at a
  time, take more processor time than in 0.9.1: about 1.15 times on an Apple M4,
  and up to 1.26 on the arm64 machines of CI. The kernel does more at each step to
  answer as Linux does.

### Fixed

- **A database under `-v` could lose what it had committed** when nautra was
  killed. A file that was changed anywhere but at its end was emptied and
  written again whole, at each `fsync`, and a kill in the middle left it short:
  SQLite in WAL mode went back hundreds of transactions. Only the parts that
  changed are written now, where they are. SQLite commits about seven times as
  fast for it. `fsync` also waits for this machine's own, and says so when the
  disk is full or refuses.
- A Linux guest could crash, or never end, when a file of the translated code
  nautra keeps had been damaged on the disk, and so could each run after it.
  What is damaged is now passed over and made again.
- The first run of a Linux image with `--timeout` took nearly 2 GB, whatever it
  ran, and was killed in a smaller container: nautra compiled its kernel for runs
  with a deadline then. It is compiled in the release now, as the one for runs
  with none was.
- **Linux guests start in Firefox every time.** Some starts of a large
  application failed there, at a different place each time. An application is
  also told that it is Firefox that asks: the editor of WordPress goes by it.
- A page made by `nautra web` could stay in the language before when another was
  chosen while a page was on its way. It is loaded again.
- **Writes could be lost** in a Linux guest: a file under `-v` that a program
  still had open was left empty on this machine when the run ended, unless it
  had asked for it with `fsync`. So was one it wrote through a mapping, or gave
  another name while it was open. What was written now goes to this machine
  however the run ends, and about once a second while the file stays open.
- Two files under `-v` that a Linux guest swapped (`RENAME_EXCHANGE`) were not
  swapped on this machine.
- A Linux guest in the browser that closed a port and listened on it again got
  no more connections there.
- A value in an `--env-file` lost the spaces at its end. It is the rest of its
  line, as the documentation says.

## 0.9.1 — 2026-12-25

### Added

- [`examples/rails`](examples/rails/), a Rails application in a Linux image:
  `nautra run --linux -p 3000:3000 ghcr.io/nautrahq/rails-example`.

### Fixed

- A Linux guest in the browser (`playground/nautra.mjs`) could wait for ever
  for an answer that had already come, when it came at the moment the kernel
  was busy with something else.
- **Writes could be lost** in a Linux guest when a process mapped a file it
  already had mapped shared. Each mapping had a copy, and one wrote old bytes
  over the other's. SQLite in WAL mode, which Rails uses, lost committed
  transactions without an error when several processes wrote and the one that
  started them held the database open. Shared memory is now one memory, and
  Python's `multiprocessing` no longer stops for good with `spawn` or
  `forkserver`. Anyone on 0.9.0 should update.
- Memory in a Linux guest has the rights the program asked for, to 4 KiB: an
  access that is not allowed is `SIGSEGV`, or `EFAULT` from a system call.
- An instruction that was refused left its registers changed, so a program
  that repaired the page and tried again could go on with a wrong value.
- Many more answers to system calls are now Linux's: file locks and leases,
  capabilities, resource limits, sockets, `/proc`. Of the Linux Test Project's
  system call tests that pass in a container on arm64 Linux, 941 of 954 pass
  here, and CPython's own tests pass but for seven files, five of which fail
  on Linux too. CI holds nautra to both.

### Changed

- `fork` in a Linux guest shares memory until one side writes: a process
  holding 30 MB forks in 0.18 ms, where it took 0.87 ms.
- What a Linux image's runs translate is kept for the version of nautra that
  made it, so the first run of an image after an update translates it again.

## 0.9.0 — 2026-12-25

### Added

- Every line of an `--audit` file carries `v`, the version of its format,
  now `1`. The format is published as a JSON Schema,
  [`schemas/audit.v1.json`](schemas/audit.v1.json), and every line the
  integration suite's runs write is checked against it. Within a version
  fields and kinds of line are only added; a field taken away or given
  another meaning is the next version
  ([the audit record](docs/reference/audit-record.md#a-fixed-format)).
- A run with `--audit` ends its record with a line of kind `run`: its exit
  code and, when the guest started, the CPU time of the thread that ran it
  (`cpu_us`), the time since the run began (`wall_us`), the most linear
  memory it held (`memory_peak_bytes`), and whether `--timeout` or `-m` was
  reached (`timeout_hit`, `memory_limit_hit`). It is added to
  `schemas/audit.v1.json`; the version stays 1
  ([the audit record](docs/reference/audit-record.md#run)).
- `-w DIR` (`--workdir`) has Docker's meaning: the directory the workload
  starts in, where a relative path it opens is found. It has to be a
  directory under a `-v` mount; one that is not, that does not exist, or that
  leads out of its mount by a link refuses the run with the reason, and with
  `--audit` the refusal is a `workdir` line. The guest is told it as
  `initial-cwd` (a component) and `PWD`, which Go and Almide programs read; a
  program built on wasi-libc reads neither yet. `workdir` in a `nautra.toml`
  and `[run] workdir` in a Nautrafile say the same; with `--linux`, `-w` may
  name any directory of the image. Before, `-w` was refused.
- A Linux guest may use the instructions Arm added to A64 up to version 8.6
  that work without a feature of the kernel: CRC32, SHA-1, SHA-512, SHA-3,
  SM3, SM4, numbers of 16 bits (FP16, FHM, BF16), dot products and matrix
  products of bytes, rounding multiply-add (RDM), complex numbers, FJCVTZS,
  FRINT32 and FRINT64, the flag instructions, ordered loads and stores at an
  offset, and pointer authentication, which here leaves a pointer as it is;
  and, of version 8.9, the minimum, maximum and bit counts of the general
  registers. A program built for such a processor that does not ask first
  stopped with an illegal instruction before. A guest is still told of the
  first version only, so one that asks takes the way it did.
- A Linux guest may read and write another process's memory
  (`process_vm_readv`, `process_vm_writev`), move bytes between a pipe and a
  file, a socket or another pipe (`splice`, `tee`, `vmsplice`), and make timers
  that tell it by a signal (`timer_create` and its calls). Before, these said
  they were not implemented.
- `strace` and `gdb` work in a Linux guest (`ptrace`): following children and
  threads, attaching to what runs, breakpoints, steps, watched variables and
  where a program crashed. `/proc/PID/auxv` is there, which `gdb` needs to find
  a program in memory.
- Every system call arm64 Linux had up to number 456 is answered to a Linux
  guest. New ones that do their work: System V shared memory, semaphores and
  message queues; POSIX message queues; processes as descriptors (`pidfd_open`,
  `pidfd_send_signal`, `waitid` on one); filters on a program's own calls
  (`seccomp`); extended attributes; `chroot`; `openat2` with its limits on
  where a path may lead; `io_submit` and its kin; `rseq`; locks with owners and
  locks whose owner died (`FUTEX_LOCK_PI`, `set_robust_list`); waits at several
  words (`futex_waitv`); scheduling policies, nice values and resource limits,
  which are now kept and told back. What Docker's default settings refuse a
  container (mounting, `bpf`, `io_uring`, `userfaultfd`, setting the clock) is
  refused with the same error, and Landlock says it is switched off. `kernel/check/posix.py` compares
  what the calls do with Linux in CI.

- The browser's host of a Linux guest (`playground/nautra.mjs`) can serve a
  page or an app that is no terminal: `shelf` is a directory of the guest's
  that outlives the run, `output` and `input` pass bytes as they are, with
  the output and the errors apart, and a layer given as `{ size, read }` is
  read where it is, in the parts the kernel comes to.

### Changed

- Memory that processes of a Linux guest share (`MAP_SHARED`, System V
  segments, a file mapped by more than one) is the same memory for all of
  them. Before, it was copied each time another process ran: with 64 MiB
  shared, a round trip between two processes took 8 ms and takes 0.15.
- In a Linux guest `fork` no longer copies a process's memory: the two share
  it until one writes. A Python process of 30 MB forks in 0.2 ms rather than
  0.9, and 200 such processes at once take 470 MiB, where they did not fit in
  2 GiB. What the kernel keeps for each process went from some 3 MB to 0.2.
- **Breaking.** The container image and the example image are published as
  `ghcr.io/nautrahq/nautra` and `ghcr.io/nautrahq/hello` from this version on,
  and `nautra build --platform` starts from the first. Versions up to 0.8.0
  stay under `ghcr.io/aid-on`.
- Linux programs run faster: making and serving a Rails application takes
  about a fifth less time, and compiling one large C file with GCC a quarter
  less. A guest's function call is now a call in the translated code too, and
  its return a return
  ([ADR-0015](docs/adr/0015-translated-code-enters-rarely.md)). Translations
  kept by an earlier version are not used, so the first run of an image after
  the upgrade translates it again.
- A Linux guest's memory is a table of 64 KiB pages for each process, as
  Linux keeps it ([ADR-0013](docs/adr/0013-nautra-is-the-kernel.md) §3): a
  program may map anywhere below 2^47, a page holds memory only once it is
  touched, and one given back with `munmap` is used again. A program that
  reserves much and uses little, as V8 and a Java heap do, costs what it
  uses. `gem install rails`, which ran out of memory, now goes through, and a
  Rails application made with a scaffold is served
  ([`scripts/rails.py`](scripts/rails.py)).
- A Linux guest can have more than 4 GiB of memory: `-m 8g` gives it 8. The
  pages its processes touch are in a Wasm memory of their own, with
  64-bit addresses, when `-m` is more than 2 GiB. Before, one process could
  hold 1.5 GiB, and two of 900 MiB stopped the run. A program that asks for
  more memory than there is gets `ENOMEM`, as on Linux; before, the run
  stopped with `out of memory`. Memory shared between processes
  (`MAP_SHARED`) is at most 2 GiB for each mapping.

- A Wasm run that ends is applied by Almide's `wasmhost` package instead of
  nautra's own Rust engine (ADR-0006, step 3), with `--audit` and `-w` as
  well. Its grants, its audit lines and its records are the same, except
  that a response to a run that holds a secret no longer carries
  `content-length`: putting a secret's value back as its placeholder may
  change the body's length. A workload on WASI 0.3 that listens itself now
  has its bind to a published port placed as one on WASI 0.2 always was. A
  service (`-p` for an HTTP component, `[mcp]`, `[invoke]`), a Linux image's
  run, and a module that imports `nautra_kernel` are applied as before.

### Fixed

- A Linux guest is held to CPython's own tests in CI, some 43,000 cases
  ([`scripts/cpython.py`](scripts/cpython.py)). What they found:
  - Two processes that map one file could each miss what the other wrote:
    Python's `multiprocessing` stopped for good with `spawn` and `forkserver`.
  - A file's name that is not UTF-8 was changed, and two such names could
    become one.
  - A file under `-v` had no date, so it was as old as 1970. It has its date
    on the host, which `make` and archivers go by.
  - A socket gives what goes with a message besides its bytes: hops, class and
    destination of a datagram, the sender's numbers, times, and every file
    descriptor of several lists. UDP-Lite, names given to unix sockets that ask
    for none, `SO_LINGER`, and connections that are broken off are as on Linux.
  - `epoll` with `EPOLLET` says all that is ready, not only what is new.
  - A terminal's output can be stopped, let go on and forgotten (`tcflow`,
    `tcflush`, Ctrl-S and Ctrl-Q), and `ttyname` finds its name.
  - Opening a FIFO could wait for ever when the other end was opened and closed
    at once, and a fused multiply-add at the edge of infinity could round wrong.
- What nautra translated of a Linux image's code is used again only by the
  very version of nautra's kernel that made it. Before, a number written by
  hand told the versions apart, and one that was not raised in time let a
  guest end at once with `trapped: error while executing`. Translations nobody
  used for 30 days are removed.
- Memory in a Linux guest has the rights it was given, 4 KiB at a time. Before,
  a page that was read-only or not to be touched (`PROT_READ`, `PROT_NONE`)
  could be written, and a small hole could be read. `/proc/PID/maps` shows what
  is mapped, with files by name.
- An instruction that touched memory it may not left its registers changed, so
  a program that handles `SIGSEGV` and tries again, as some garbage collectors
  do, could go on with a wrong value.
- File locks find deadlocks and end with who held them, and there are leases,
  pipe sizes, file seals, `dnotify` and `O_ASYNC`.
- The root of a Linux guest has the capabilities Docker gives one, each kept
  and dropped by itself. Resource limits are held to.
- Sleeps and time limits in a Linux guest end within a fraction of a
  millisecond of their time; they were up to two late.
- `/proc` in a Linux guest says what it says in a container on Linux: what is
  written to `oom_score_adj` is kept (it was taken and forgotten), and there
  are `config.gz`, `fdinfo`, `sysvipc` and the settings a program looks up,
  such as `kernel/shmmax` and `fs/inotify`. What is under `/proc/sys` is
  read-only (`EROFS`); before, a write there seemed to be done.
- The standard streams of a Linux run are pipes, as they are under Docker
  without `-t`, and without `-i` the input is `/dev/null`; before, they were
  character devices that no program knows. Input that arrives is told to a
  program that waits for a change with `EPOLLET`, once for each arrival.
  `epoll_ctl` refuses `/dev/null`, `/dev/zero` and `/dev/full` with `EPERM`,
  and `/proc/sys/vm/mmap_min_addr` says 65536.
- Claude Code, a program compiled with Bun, starts in a Linux
  guest. It asks that nothing be mapped at the lowest addresses, and nautra
  kept two instructions of its own there and said yes to `madvise` and `msync`
  where nothing is.
- What a Linux guest wrote through one of two shared mappings of the same file
  in a process could be lost. Python's `multiprocessing.shared_memory` met it: a
  child that opened by name what its parent had made wrote to it in vain.
- `FMOV` of a constant to lanes of 16 bits put the constant of 32 bits there,
  and `SQDMULL`, `SQDMLAL` and `SQDMLSL` of two lanes of -32768 gave a result
  one too large.
- `write` and `send` on a socket of a Linux guest sent the bytes the guest
  gave, and not other bytes, also when they are a buffer of the kernel's own
  (`write`, and `sendmsg` with more than one vector).
- A Linux image published with `[invoke]` is given each request's body as its
  input, and reaches the hosts and the tools it is granted. Before, its input
  was empty, and one that used the network ended with a trap.

## 0.8.0 — 2026-12-16

### Added

- Pulling a Linux image runs the image's own command twice ahead, with no
  grants, no network and stdin closed, for at most 30 seconds, and keeps the
  code those runs translated. The first run of the image starts from it
  instead of translating everything again. `NAUTRA_TRANSLATE_AHEAD=0` turns
  this off.
- Under `--linux`, what the kernel or the host refuses before a connection
  is made is now in the `--audit` file, as
  [the audit record](docs/reference/audit-record.md) says every decision at a
  run's boundary is: a name no grant answers (`lookup`, `deny`), a TCP
  connection or a UDP datagram to an address no granted name stands for
  (`socket`, `deny`, the address), and a granted name on a port no grant
  names, or any connection of a run with no network grant (`socket`, `deny`,
  the `name` and port). Before, these left no line (#92).

### Changed

- `--warm` keeps a guest that has a file mapped shared for reading alone.
  glibc maps `gconv-modules.cache` that way once Python reads text, so on a
  Debian-based image such as `python:3.13-slim` `--warm` kept no Python at
  all and ran the program twice. Only a shared mapping that can be written to
  still stops a guest from being kept.
- Translated code runs a call and its return inside one region: a region
  carries up to eight far blocks, and follows a far call to its return before
  other far calls. Loops that call small library functions for every byte
  leave their region far less often.
- Translated code is kept without waiting for the disk: each kept region
  ends with the SHA-256 of its contents and is used only when they agree, and
  the index is written once when the run ends. On macOS a first run waited
  about half its time on flushes.
- Built with Almide 0.72.0-rc1. The Nautrafile, `nautra.toml` and `.wasm`
  files are read in Almide, and `run -d`, the audit, the record, a run's log
  and `run.json` are started and written through Almide's standard library
  (ADR-0006 stages 1 and 2, in part). Nothing a person uses changes.

## 0.7.2 — 2026-12-15

### Fixed

- `nautra push` to Google Artifact Registry, all the way. Built with Almide
  0.71.3, whose HTTP client reads the registry's answer to `HEAD` whole and
  sends `Content-Length: 0` on the empty `POST` that starts an upload; Google
  refused that `POST` with 411. The 0.7.1 workaround, uploading a blob
  whenever the `HEAD` could not be read, is gone: a `HEAD` that fails stops
  the push again, with its reason.
- Answers from registries and other servers are framed as Go frames them: a
  `Transfer-Encoding` other than `chunked`, or `Content-Length` values that
  disagree, are refused instead of read as a body, and an answer ends when it
  is whole without waiting for the server to close.

## 0.7.1 — 2026-12-15

### Fixed

- `nautra push` to Google Artifact Registry. A registry answers the check for
  a blob that is already there (`HEAD`) with the size of the blob and no body,
  and Google's servers then end the connection without the TLS closing
  message; nautra took that answer for a broken one and stopped. A check that
  cannot be read now counts as "not there", and the blob is uploaded.

## 0.7.0 — 2026-12-15

### Added

- `nautra build --platform linux/amd64 nautra.toml` makes the Linux image
  that runs the file on a platform that takes containers (Cloud Run,
  Cloudflare Containers, ECS), with no Dockerfile and no Docker: the nautra
  image with the file and the `.wasm` files beside it under `/app`, started
  as `run -f`. `nautra push` sends it with the stored login. `[build] from`
  in the file names another base. See ADR-0014.

## 0.6.2 — 2026-12-14

### Fixed

- An empty request a Linux image sends out, such as a `POST` that starts an
  upload, keeps its `Content-Length: 0`. Without it, Google's servers refused
  the request with 411: `crane` could not push to Artifact Registry from
  `nautra run --linux`.
- A run of a Linux image reads a layer's files when the program reads them,
  instead of reading every layer whole before it starts.
  On one x86-64 machine, `/bin/echo` in `python:3.13-alpine` ends in 0.20 s
  instead of 0.27 s and holds 287 MB instead of 338 MB.
- A layer's file is opened through its read-only mount, so that no link
  swapped in on the way can lead out of the mount.

## 0.6.1 — 2026-12-14

### Fixed

- A released nautra on Linux holds less memory while a Linux image's code is
  translated: what the translation used is given back once no more of it is
  waiting. The same runs that held up to 485 MiB hold up to 437 MiB.

## 0.6.0 — 2026-12-14

### Added

- `nautra run --linux IMAGE` runs an ordinary `linux/arm64` image under the
  same grants as a Wasm workload, with no hypervisor, no root and no daemon,
  on Linux (x86-64 or arm64) and on a Mac with Apple silicon. It runs on
  nautra's own kernel, a WebAssembly module carried in the nautra binary,
  which answers the program's system calls and translates its arm64 code to
  WebAssembly as it runs; the code it translates is kept for the runs after
  ([ADR-0013](docs/adr/0013-nautra-is-the-kernel.md),
  [Linux images](docs/manuals/linux-images.md)). The image's entry point,
  command, user, working directory and environment are used, and layers in
  gzip or zstd are read. A tool, a check or the agent in a `nautra.toml` may
  be a Linux image too, and `warm = true` starts its program once, before
  there is a run.
- `-p` and `-d` work with `--linux`: a server in the guest is reached from a
  port on this machine, and is left running in the background.
- A guest's memory starts small and grows as the program asks, up to 1 GiB
  or what `-m` says, and what it gives back is returned to the system.
- Control-C and `nautra stop` reach a Linux guest's first process.
- `--only 'METHOD HOST/PATH [max=N]'` narrows the HTTP requests to a host
  that `--secret`, `--auth` or `--allow-net` names, for Wasm and Linux
  workloads alike. A path that servers read in more than one way is refused
  ([ADR-0011](docs/adr/0011-what-a-key-may-be-used-for.md)).
- `-v DIR:/work:staged` gives a workload a copy of a directory. `nautra
  diff` shows what it changed, `nautra apply` writes that to the directory
  and `nautra discard` drops it
  ([ADR-0012](docs/adr/0012-changes-that-wait.md)).
- A secret can be used inside `Authorization: Basic`, and an answer that
  quotes the encoded header back has the key taken out.

### Changed

- A Linux guest has no network device. Only HTTP and HTTPS leave it, as
  requests the grants let out, and a name no grant opens is not found. For
  HTTPS nautra answers with a certificate made for the run, and sets
  `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` to the
  image's trust store unless the line or the image sets them.
  `/etc/hosts`, `/etc/hostname` and `/etc/resolv.conf` are written by
  nautra.
- `--linux` no longer uses the helper and the separate guest of the
  builds between releases: `nautra __linux` and the `linux-guest-N`
  downloads are gone, and nothing is fetched besides the image.

### Checked

- Each change runs `apt-get install`, `pip install` of packages with C
  extensions and numpy, `npm install`, redis and a Go web server with their
  ports published, and Python threads with child processes, once under
  nautra and once on an arm64 machine's own Linux, and the exit codes and
  output have to be the same. The compatibility check gives the same answer
  as that Linux for all 99 of its commands on busybox, Alpine, Debian,
  Ubuntu, Python, Ruby, Node.js, redis, Go and Caddy images.
- An hour of load from six clients on redis (21,721,642 answers on x86-64,
  11,942,031 on arm64) and on a Python web server (684,164 and 546,651)
  had no wrong answer.

### Known limits

- One processor: threads take turns, so work spread over threads is right
  but no faster. A first run is much slower than the runs after it, and
  heavy work is slower than on the machine's own Linux
  ([the measurements](docs/manuals/linux-images.md#measured)).
- Work that starts many large programs at once, such as `go run`, can need
  `-m 3g`.
- No x86-64 images, no Java virtual machine yet, and `--record` and
  `--fuel` are refused with `--linux`.

### Fixed

- An image that takes over 30 seconds to unpack can be run.
- A write to a process that has ended fails instead of waiting.

## 0.5.0 — 2026-12-10

### Added

- A guest's compiled code is kept between runs, in
  `$NAUTRA_HOME/cache/compiled`, so a guest starts at once from its second
  run: DuckDB's first query went from about 6 s to 0.21 s. It is loaded
  only from a directory and a file that are the user's alone, and only when
  wasmtime agrees it made it for this engine; anything else is compiled
  again ([ADR-0009](docs/adr/0009-compiled-code-kept.md)). `system df`
  counts it as the build cache, `builder prune` and `system prune` empty
  it, and `NAUTRA_NO_CACHE=1` turns it off.
- `nautra run ghcr.io/aid-on/hello` works once nautra is installed: each
  release publishes it.

- The permissions an Almide artifact declares are shown by `nautra inspect`
  and compared with the grants of each run: nautra says on stderr which
  grants are wider than the declaration and which declared places the run
  leaves closed, and records the comparison in the audit. `nautra run
  --declared-only` refuses a run that is wider, or an image that declares
  nothing. The declaration grants nothing
  ([ADR-0005](docs/adr/0005-declared-permissions.md)).
- `nautra login REGISTRY` and `nautra logout REGISTRY`. A login is stored
  for one registry, after that registry has taken it, in
  `$NAUTRA_HOME/auth.json`, readable by its owner alone, and is offered to
  that registry only. A registry that asks nobody for a login cannot be
  asked about one, and nautra says then that it was not checked. The
  password is read from stdin (`--password-stdin`)
  or from `NAUTRA_PASSWORD`, never from the command line.
  `NAUTRA_USERNAME` and `NAUTRA_PASSWORD`, when both are set, are still used
  for one command, in place of a stored login.
- `nautra kill [-s SIGNAL] RUN…`, `nautra wait RUN…`, `nautra start RUN…`
  and `nautra restart [-t DURATION] RUN…` for background runs. A run is
  started again with the line it was first started with, from the directory
  it was started in.
- `nautra prune [-f]`: forgets every ended run and removes every blob no
  image uses. Without `-f` it says what would go.
- `nautra inspect RUN` shows a background run, and `nautra inspect --json`
  gives an image, a file, a record or a run as one JSON object.
- `nautra ps -q` and `nautra images -q` print ids and names alone; `--json`
  (or `--format json`) prints one JSON object to a line.
- `nautra logs -n LINES` (or `--tail LINES`).
- A workload may listen itself, over TCP, on a port the run publishes:
  `nautra run -p 6379:6379 IMAGE`. It is for a server that is not an HTTP
  handler, one that speaks a protocol of its own or keeps a connection
  open; until now a workload could take no connection at all. The workload
  binds its own port on any address, and nautra places the socket at the
  port of this machine the line names (`-p 16379:6379`), on this machine
  only unless an address is named; nothing else is opened by it. In a composition file it is `[agent] publish`, and an image asks
  for it with `[wants] ports`
  ([ADR-0007](docs/adr/0007-a-workload-that-listens.md)).
  [`examples/rust/kv-server`](examples/rust/kv-server/README.md) is a
  key-value server that speaks the Redis protocol.
- The `run` line is Docker's, where Docker has the word
  ([ADR-0008](docs/adr/0008-dockers-words.md)). One-letter options go
  together (`-it`, `-dit`), a switch may say `=true` or `=false`, and
  `--mount type=bind,source=HOST,target=GUEST[,readonly]` is `-v`. An
  option that asks for what every run already is changes nothing and is
  accepted: `-t`, `--init`, `--read-only`, `--cap-drop`, `--user`,
  `--hostname`, `--network none`, `--security-opt no-new-privileges`,
  `--platform wasi/wasm`, `--runtime io.containerd.wasmtime.v1`,
  `--restart no`. One that asks for more, or for a limit nautra would not
  hold, is refused with its reason.
- `nautra run --pull always|missing|never`, `-q` and `--cidfile FILE`, and
  `--name` on a foreground run that has `--rm`.
- `nautra run --env-file FILE`: one `-e` for each line of the file.
- `nautra help COMMAND`, and a usage of its own for every command.
- `scripts/install.sh`: installs a release for this machine after checking
  it against the release's checksum list.
- Examples in Go and Rust under [`examples/`](examples/README.md): a filter,
  a file converter, an embedded key-value database, SQL over CSV files, an
  HTTP service that keeps its state in one directory, and three tools
  published over MCP. Each has a README with the run line it needs, and the
  integration suite runs every one. `bash scripts/build-examples.sh go rust`
  builds them.
- Examples of SQLite and DuckDB themselves, compiled for WASI from their C
  and C++ source ([sqlite](examples/rust/sqlite/README.md),
  [duckdb](examples/rust/duckdb/README.md)): a database file, SQL straight
  over CSV, Parquet and JSON files, and what it takes to build each. They
  need [wasi-sdk](https://github.com/WebAssembly/wasi-sdk/releases), named
  by `WASI_SDK_PATH`, and are left out of the build without it. The guide on
  [building a workload](docs/guides/workloads.md) has a section on C and
  C++.
- Documentation, in [docs/](docs/README.md).

### Changed

- **Breaking.** Every command is Docker's, with Docker's options and
  Docker's output ([ADR-0008](docs/adr/0008-dockers-words.md)):
  - `nautra prune` is `nautra system prune`; `container prune` and `image
    prune` do half each. Without `-f` it asks, as Docker does, where it only
    said what would go.
  - `ps` and `images` print Docker's columns. `--format` takes `json` or a
    template over Docker's field names (`{{.Names}}`, `table {{.ID}}\t…`),
    and `--json` is gone. `ps` takes `-n`, `-l`, `--no-trunc` and
    `--filter`, and a run that was stopped from outside is `Exited`.
  - `images -q` prints ids, one for each image, where it printed names. An
    image's id does wherever its name does: `run`, `rmi`, `tag`, `inspect`.
    `images REPOSITORY` lists one repository, `--digests` and `--filter
    reference=PATTERN` are new.
  - `tag` says nothing; `rmi` says `Untagged:` and `Deleted:`; `pull` says
    `Digest:` and `Status:`; `push` says where and the digest; `login` says
    `Login Succeeded`. `inspect --json` is `inspect --format json`.
  - New: `port`, `rename`, `info`, `system df`, `-v` for the version, `build
    -q`, `pull -q`, `push -q`, `rmi -f`, `logs --tail all`. One-letter
    options go together everywhere (`ps -aq`).
- **Breaking.** `-p` names both sides of a port, as Docker writes it:
  `-p [ADDRESS:]PORT:PORT`, the port of this machine and then the
  workload's own. An HTTP service's own port is 80, so `nautra run -p 8080
  web.wasm` is now `nautra run -p 8080:80 web.wasm`, and `publish = "8080"`
  in a `nautra.toml` is `publish = "8080:80"`. One port alone is refused,
  with the line to write: in Docker it is the workload's port on a port
  Docker picks, and nautra gives the word no other meaning. `-p 8080:80`
  was refused before. `[mcp]` and `[invoke]` keep `listen = "PORT"`: nautra
  listens there itself, and there is one port.
- **Breaking.** `-v data:/data` is refused: as in Docker, a host side that
  is not written as a path names a volume, and nautra keeps none. A
  directory is written as a path, `-v ./data:/data`.
- **Breaking.** `--record` with a published port says that a record cannot
  replay requests from outside, in one message for both kinds of workload.
- `nautra COMMAND --help` prints that command's usage, where it printed the
  overview.
- **Breaking.** `nautra images` refuses a word it does not know, where it
  ignored whatever followed it: `nautra images app` listed every image, and
  now says that `images` takes no name. Every command that takes options
  refuses one that is not its own.
- An option or a command of the container tools that has nothing to stand
  for here (`-it`, `--privileged`, `exec`, `compose` and others) is refused
  with what there is instead.
- An image named `docker.io/NAME` is asked for at Docker Hub's registry
  host, and a one-word name there under `library/`. Before, the name was
  sent to `docker.io` itself, which is not a registry.
- A refusal by a registry names `nautra login REGISTRY`.
- `nautra images` shows when an image built by another tool was created,
  from its config.
- `nautra ps` shows where a background run with `[invoke]` listens.
- A background run's record (`runs/ID/run.json`) also holds `line` and
  `cwd`. A record without them is still read; such a run cannot be started
  again.

### Security

- A host a secret is bound to that echoes what it was sent no longer hands
  the secret's value back to the workload. Every answer to an outbound
  request is read on its way in, and each secret's value in a header or
  anywhere in the body is put back as its placeholder; a record of the run
  holds the placeholder too.
- **Breaking.** A word on a `run` line is a file only when it is written as
  a path (`./`, `../`, `/`) or ends in `.wasm`, as in Docker; any other word
  is an image's name. A file in the working directory spelled like
  `ghcr.io/acme/tool:v1`, or like `tool`, no longer runs in the image's
  place. `nautra run ./tool` runs the file.
- The audit record, a run's record, a background run's `run.json` (which
  holds the variables its line set) and its log are made readable by the
  user alone, and none of them is written through a symbolic link.

Found by a review of the network boundary and of the store, each with a
check in the integration suite that fails on the version before.

- A host that was only bound to a secret (`--secret KEY@HOST`) or only named
  to authenticate to (`--auth`) could lead to this machine or a private
  network, when whoever answered for the name said so. With `--allow-net`
  on the same line it could not. It now cannot either way: such a host is
  held to what any granted name is held to. An address written in the grant
  itself (`--secret KEY@127.0.0.1:8080`) is reached as before, and now also
  beside another grant, where it was refused.
- A line of an `--env-file` spelled like an option (`--file=other.toml`) was
  read as that option, and could name a composition file that added grants
  or replaced the image. So could the value of any option: `-e -d` lost its
  `-d` in a background run, which then ran the first argument as the image.
  An option's value is now always read as its value. **Breaking:** a line
  of an env file that starts with `-` is refused.
- **Breaking.** Tools (`[mcp]`) and a workload (`[invoke]`) published with
  no token answered a request from any origin, so a web page of another
  site could make a browser call them on this machine. A file that names no
  token and does not say `open = true` is now for callers on this machine:
  a request whose `Origin` is another site, whose `Sec-Fetch-Site` is
  `cross-site`, or whose `Host` is not this machine is answered 403. Behind
  a proxy that passes on the public `Host`, say `open = true` or name a
  token.
- A file in the working directory spelled like an image pinned to a digest
  (`NAME@sha256:…`) ran in the image's place. A name with a digest is now
  never a file; write `./NAME@sha256:…` for the file.
- An index that named its WebAssembly entry by anything but a sha256 digest
  had that entry fetched and run unchecked, and a manifest could name a blob
  by a path. Both are refused. `nautra inspect` of an image now checks the
  binary against its digest before describing it.
- Text from a registry, an image or a record could carry characters that
  steer a terminal: escape sequences in an index's platform names, and C1
  controls, DEL and direction overrides everywhere. All are removed before
  anything is printed, a refusal included.
- A background run's record that named another directory as its own had
  that directory's log shown and, on `rm` and `prune -f`, removed. A record
  is now the record of the directory it is in.
- `nautra push` sent the registry's login, or the token it had been given,
  to whatever host the registry named as the place for an upload. It now
  goes with an upload only when the upload stays with the registry; another
  host gets the blob and nothing else, and if it asks for a login the push
  stops.
- A registry could name a token service in plain http on another machine,
  and the login was sent to it in the clear. A token is now asked for over
  https only, or on this machine.

### Fixed

- Names given to images by several nautras at the same moment were lost:
  each read the store's index, changed it and wrote it back, and the last
  one's index was the one that stayed. One nautra now changes the index at
  a time: it holds `store/lock`. A lock left by a nautra that was killed is
  moved away by the next one, and by one only, however many find it at the
  same moment.
- A background run was taken for ended by a nautra started with another
  `TZ` or locale than the one that started it: `ps` did not list it, `stop`
  did not stop it, and `prune -f` forgot it while it ran. A run's process is
  now told by when it began in a way that does not change with the reader,
  and on Linux without the `ps` program, which the container image does not
  have.
- `rmi` in one nautra could remove a blob another was in the middle of
  writing, or the blobs of an image whose name was about to be given,
  leaving a name that pointed at nothing. A blob that is being written is
  left alone, and a name is given only to an image that is all there.
