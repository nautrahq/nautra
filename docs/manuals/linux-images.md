# Linux images

Most software is built for Linux and has no WebAssembly build. `--linux`
runs an ordinary Linux image under the same grants as a Wasm workload, with
no hypervisor, no root and no daemon:

```bash
nautra run --linux docker.io/library/python:3.13-alpine python3 -c 'print(6 * 7)'
```

The image runs on nautra's own kernel ([ADR-0013](../adr/0013-nautra-is-the-kernel.md)),
a WebAssembly module carried in the nautra binary. It answers the program's
system calls itself, and translates the program's arm64 code to WebAssembly
as it runs. It is for what exists only for Linux: where there is a Wasm
build, run that.

## The first run

Nothing is fetched besides the image. Its layers are unpacked once and kept
by their digests, and the code a run translates is kept for the runs after
it. `nautra builder prune` removes both.

When an image is pulled, nautra runs the image's own command twice, with no
grants, no network and stdin closed, for at most 30 seconds, and keeps the
code those runs translated beside the image in the store. A run with no
translated code of its own starts from that, so the first run of an image is
about as quick as the ones after. `nautra rmi` removes it with the image;
`NAUTRA_TRANSLATE_AHEAD=0` or `NAUTRA_NO_CACHE=1` skips it.

A program that is not the image's own command is translated when it is first
run. [`nautra translate`](../reference/cli/translate.md) makes an image that
carries the code of a program you name, so that it is not translated where the
image is pulled.

Nautra runs the `linux/arm64` image on every machine. The machine itself is
Linux on x86-64 or arm64, or a Mac with Apple silicon.

## Grants

They are the ones a Wasm workload has.

```bash
nautra run --linux \
  --secret API_KEY@api.example.com \
  --only 'POST api.example.com/v1/messages max=20' \
  -v ./work:/work \
  docker.io/library/python:3.13-alpine python3 /work/agent.py
```

- **The network.** The guest has no network device. A connection leaves as a
  name, a port and bytes, and nautra sends each HTTP or HTTPS request the
  grants let out. Programs need no proxy setting.
- **Secrets.** The program holds a placeholder, and the key is put on the
  request outside the guest ([Secrets](secrets.md)). For HTTPS nautra answers
  with a certificate made for this run, whose authority it adds to the
  image's trust store. `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE` and
  `REQUESTS_CA_BUNDLE` name that store for programs that carry a list of
  their own, unless the line or the image sets them.
- **Ports.** `-p 8080:80` listens on this machine and hands each connection to
  the program that listens on port 80 in the guest. `-d` leaves it running.
- **Files.** What a run writes to the image is gone when it ends. A
  directory given with `-v` is read when the run starts, and each change the
  program makes under it is written back to this machine: when it closes the
  file, asks for it (`fsync`) or ends, and about once a second while it keeps
  the file open. Only the parts that changed are written, where they are, so a
  run that is killed at any moment leaves the rest of a file as it was, and
  what a program had asked for with `fsync` is there: a database opens again
  with all it had committed. A disk that is full is said at `fsync`, not at
  the write. `:ro` and `:staged`
  mean what they do for a Wasm workload. A change made on this machine while
  the program runs is not seen by it.
  `/etc/hosts`, `/etc/hostname` and `/etc/resolv.conf` are nautra's, as a
  container engine's are.
- **The image's own settings**: its entry point, command, user, working
  directory and environment are used.
- **Memory.** A guest starts small and is given more as it asks, up to 1 GiB
  in all, or what `-m` says. A program that asks for more than that is told
  there is none, as Linux tells it. Memory a program reserves and never
  touches costs nothing, and memory it gives back is used again.
- **Signals.** Control-C and `nautra stop` reach the program's first process
  as they would under any container engine.

## As an agent's tool

A tool or a check in a [`nautra.toml`](../reference/nautra-toml.md) may be a
Linux image, and so may the agent. This gives an agent a Python to run what
the model writes:

```toml
[agent]
image = "ghcr.io/you/agent:v1"
secrets = ["MODEL_KEY@api.example.com"]

[tools.python]
image = "docker.io/library/python:3.13-alpine"
linux = true
args = ["python3", "-c", "import json, sys; exec(json.load(sys.stdin)['code'])"]
description = "Runs a Python program and returns what it prints."
input = { type = "object", properties = { code = { type = "string" } }, required = ["code"] }
timeout = "30s"
```

Each call is a guest of its own, started fresh and gone when it ends. It has
the grants written under it and nothing of the agent's: this one reaches no
host, sees no directory, and has neither the agent's key nor its
placeholder. The image is pulled and unpacked before the agent starts. Each
call takes the memory of a guest, up to 1 GiB unless `memory` says otherwise.

## A program that is started beforehand

A Python that a model calls twenty times starts twenty times, and starting is
most of what such a call takes. `warm = true`, or `--warm` on a line, starts
the program once, before there is a run, and keeps the guest as it is when the
program waits for its standard input. Each run goes on from there:

```toml
[tools.python]
image = "docker.io/library/python:3.13-alpine"
linux = true
warm = true
args = ["python3", "-c", "import json, sys; exec(json.load(sys.stdin)['code'])"]
```

Nothing is kept from one run to the next: each goes on from the same guest.
It is for any program that reads its input when it is ready for work. One that
does not is run as it would be without `warm`, and nautra says so.

- The program's arguments and the variables named by `env` are in the kept
  guest, a file only you can read. A program that holds a secret is refused.
- It is started before the run's directories are there, so it can open what is
  in them only after it has read its input.
- What it drew at random before it waited is the same in each run. Python's
  `random`, and numpy's, are seeded again for each; another generator that is
  made before the input is read is not. What is drawn afterwards is new.

## What is checked

Each change to nautra runs these on an arm64 machine, once under nautra and
once on that machine's own Linux, and the exit codes and the output have to be
the same (`scripts/real_use.py`):

- `apt-get install` in `debian`, and the command it installed
- `pip install` in `python:3.13-slim` of packages with C extensions, numpy
  among them
- `npm install` in `node:22-slim`, and the package in use
- `redis` with its port published, read and written from this machine
- a web server in Go with its port published
- Python threads and child processes at the same time
- signals, faults and stops

`scripts/compat.py` does the same for some eighty shorter commands on busybox,
Alpine, Debian, Ubuntu, Python, Ruby, Node.js, redis, Go and Caddy images,
with nothing but the default settings. `scripts/soak.py` keeps redis and a
Python server under load for an hour each, and they have to answer every
request rightly without growing. It runs each day.

[What a Linux guest is held to](../reference/what-is-tested.md) has the whole
list, with what does not work and what is not tested.

`scripts/rails.py` installs Rails in `ruby:3.4-alpine`, building its C
extensions, makes an application with a scaffold, migrates its database and
asks the server to list, make and show a record, on nautra and on Linux. It
takes about an hour, so it runs each week and when it changes.

## Measured

From start to end on GitHub's four-core arm64 machine, 2026-12-14, with nautra
built as a release is, the first time each was run there; the Linux column is
the same command on the machine itself. These machines are not all alike: on
another one the same commands took up to twice as long on nautra.

| | Linux | nautra |
| --- | --- | --- |
| `apt-get install` in `debian`, and the command used | 2.8 s | 54 s |
| `pip install` with a C extension, and the package used | 1.6 s | 33 s |
| `pip install numpy`, and linear algebra with it | 3.7 s | 51 s |
| `npm install`, and the package used | 1.1 s | 61 s |
| a loop of JavaScript | 0.4 s | 2.2 s |
| Python threads and child processes at once | 0.5 s | 4.8 s |
| redis with its port published, written and read | 1.8 s | 6.4 s |
| a web server in Go with its port published | 0.8 s | 1.9 s |

An hour of load from six clients, every answer checked, and the memory nautra
held at its most:

| | x86-64 | arm64 |
| --- | --- | --- |
| redis | 18,897,640 answers, 227 MiB | 23,389,028 answers, 219 MiB |
| a Python web server that starts a process every hundredth request | 702,720 answers, 385 MiB | 531,035 answers, 389 MiB |

None was wrong. In the last half hour the most one of them grew was 5.2 MiB:
redis on x86-64, which was mostly between 162 and 167 MiB through the
hour.

## An application of your own

Build the image where you build images now, with its packages installed and
their C code compiled, and let nautra only run it. Installing them under
nautra works and is slow.

A language that compiles while it runs can be slower with its compiler than
without: what it writes is arm64 code, which nautra translates again. For
Ruby that is YJIT, which Rails turns on in production; `config.yjit = false`
turns it off. [`examples/rails`](../../examples/rails/README.md) is an
application made this way.

## What it does not do

- Only HTTP/1.1 and HTTPS leave the guest: no WebSocket, no other protocol,
  no address in place of a name. Between the guest's own programs, and to a
  published port, any protocol goes.
- A program that pins a certificate, or has a trust store built into it and
  reads none of the variables above, cannot connect.
- One processor. Threads take turns on it, so work spread over threads is
  right but no faster.
- Memory shared between processes (`MAP_SHARED`) is at most 2 GiB for each
  mapping. A guest otherwise has what `-m` says, 1 GiB when it is not given;
  past 2 GiB it runs a few percent slower.
- Work that starts many large programs at once can need more than 1 GiB:
  `go run`, which starts a compiler and a linker, does. Give it `-m 2g`.
- x86-64 images, systemd, and anything that mounts, loads a module or makes a
  namespace.
- A Java virtual machine has not been made to work.
- `--record` and `--fuel` are refused.
- `nautra inspect` cannot say what a Linux image may reach. The grants are
  the only bound.

## See also

- [ADR-0013](../adr/0013-nautra-is-the-kernel.md): how it works, and why this way
- [Secrets](secrets.md), [Networking](networking.md)

## In a browser

[`nautra web`](../reference/cli/web.md) writes a site of static files that runs
an image in the browser of whoever opens it, on the same kernel:

```bash
nautra web -o site docker.io/library/redmine:6-alpine
```
