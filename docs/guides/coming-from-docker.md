# Coming from Docker

If you use Docker, or Podman, what your hands know carries over. Where
Docker has a word for a thing, that word is nautra's, with Docker's meaning:
`run`, `build`, `images`, `ps`, `logs`, `stop`, `rm`, `pull`, `push` and
`login`, and on a `run` line `-v`, `-e`, `-p`, `-d`, `-it`, `--rm`,
`--name`, `--mount`. Nautra has words of its own only for what Docker cannot
say: `--allow-net`, `--secret`, `--auth`, `--audit`, `--record`. This page
says what each word does here, and where the two differ.

Nautra does not replace a container engine. Its workloads are WebAssembly,
and much of what a container does, a Wasm workload cannot. [The last section](#what-a-container-does-that-a-workload-here-cannot)
lists that.

## How it differs

**A workload is Wasm; a Linux image takes `--linux`.** A workload is a
program compiled to WebAssembly. An ordinary `linux/arm64` image runs with
`--linux`, on nautra's own kernel, under the same grants and slower
([Linux images](../manuals/linux-images.md)). Without it a
container image is refused: `nautra pull docker.io/alpine` says the image is
not published for WebAssembly.

**A workload starts with nothing.** A container starts with a filesystem, a
network and whatever its image set up, and options restrict it. A Wasm
workload starts with no directory, no network, no environment and a closed
stdin, and options open things. `--network none`, `--read-only` and
`--cap-drop ALL` are accepted and change nothing, because that is where a
workload starts.

**An image opens nothing.** `EXPOSE`, `VOLUME`, `USER` and `ENV` in a
Dockerfile describe a container and also change how it runs. A
[Nautrafile](../reference/nautrafile.md) can say what a workload needs
(`[wants]`), and nautra shows that and applies none of it. The `run` line is
the whole policy.

**An image is one binary.** There is no base image, no layers, no shell, no
package manager and no operating system inside. `build` packages a `.wasm`
file you already compiled; it does not run build steps.

**There is no daemon.** `nautra run` is the process that runs the workload,
and `run -d` starts one more such process without a terminal.

**There is no default registry.** `nautra pull alpine` contacts nobody. A
name without a registry is local; a registry is always written out
(`ghcr.io/you/app:v1`, `docker.io/you/app:v1`).

## Commands

Every command below is spelled as in Docker and takes Docker's options,
one-letter ones together (`ps -aq`). A run is what Docker calls a container,
and is listed under Docker's headers. An image is named by its name or by
its id.

| Command | |
|---|---|
| `run` | also runs a `.wasm` file directly |
| `build -t app:v1 .` | reads a `Nautrafile`; packages, does not compile |
| `images`, `image ls` | `-q` ids, `--digests`, `--filter reference=…`, `--format` |
| `inspect X` | an image, a `.wasm` file, a record or a run; `--format json` is the whole of it, and other templates are not read yet |
| `tag`, `rmi` | `Untagged:` and `Deleted:` as in Docker |
| `pull`, `push` | the registry is always named |
| `login`, `logout` | the password comes from stdin, never from the command line |
| `ps`, `container ls` | `-a`, `-q`, `-n`, `-l`, `--filter`, `--format` with Docker's field names |
| `port`, `rename` | |
| `logs -f --tail 20` | a log has no times in it yet: `-t` and `--since` are refused |
| `stop -t 5`, `kill -s HUP`, `start`, `restart`, `wait`, `rm -f` | |
| `system prune`, `container prune`, `image prune` | ended runs and unused blobs; without `-f` it asks |
| `system df`, `info`, `version` | |
| `docker compose up` | `nautra run -f nautra.toml` | one workload and its tools; see below |

These have nothing to stand for, and nautra says so when you type them:

| Docker | Why not | Instead |
|---|---|---|
| `docker exec`, `attach` | a workload is one Wasm instance, with no shell and no second process | `nautra logs -f RUN` |
| `docker cp` | a workload has no filesystem of its own | the directories it was given with `-v` |
| `docker network`, `volume` | there is nothing to create | `--allow-net`, `-v` |
| `docker search` | there is no default registry | name the registry |
| `docker commit` | an image is one binary and never changes | `nautra build` |
| `docker save`, `load` | an image moves through a registry | `nautra push`, `nautra pull`; the store at `~/.nautra/store` is a standard OCI image layout |
| `docker stats`, `top` | | `nautra ps`, `nautra inspect RUN` |

## Options of `run`

The line is Docker's. Each of Docker's options is one of three things here
([ADR-0008](../adr/0008-dockers-words.md)).

**It means what it means in Docker.**

| | |
|---|---|
| `-v HOST:GUEST[:ro]` | a directory of this machine; never a single file or a named volume |
| `--mount type=bind,source=HOST,target=GUEST[,readonly]` | the same, in Docker's long form |
| `-e NAME=VALUE`, `-e NAME`, `--env-file FILE` | |
| `-p 8080:80`, `-p 0.0.0.0:8080:80` | a port of this machine, then the workload's own: see [Publishing a port](../manuals/services.md#publishing-a-port) |
| `-i`, `-d`, `--rm`, `--name NAME` | a foreground run is named only with `--rm`: it leaves nothing behind for a name to find |
| `-m 64m` | a ceiling on the workload's linear memory |
| `-w /workspace` | the directory the workload starts in, which has to be under a mount: a workload sees nothing else. See [run](../reference/cli/run.md#description) for which programs read it |
| `--pull always\|missing\|never`, `-q`, `--cidfile FILE` | |
| `-it`, `-dit`, `-eNAME=VALUE`, `--rm=true` | one-letter options go together, and a switch may say true or false |

**It asks for what every run here already is, so it is accepted and changes
nothing.** A line written for Docker runs as it is, and the run is never
more open than the line asked for.

| | |
|---|---|
| `-t` | a workload writes to your terminal as it is |
| `--read-only`, `--cap-drop`, `--security-opt no-new-privileges`, `--pids-limit` | there is nothing to write to, to drop or to fork |
| `--network none`, `--ipc none`, `--pid private` | a workload shares nothing of the machine's |
| `-u USER`, `-h NAME`, `--init`, `--expose` | there is no user, no host name and no second process inside |
| `--platform wasi/wasm`, `--runtime io.containerd.wasmtime.v1` | that is what runs here |
| `--restart no` | nothing restarts a run |

**It asks for more than a workload can be given, or for a limit nautra
would not hold, so it is refused with the reason.**

| | |
|---|---|
| `--privileged`, `--cap-add`, `--device`, `--gpus` | a workload has only what the run grants |
| `--network host`, `bridge`, `--add-host`, `--dns` | name each destination with `--allow-net HOST:PORT`; `*` is the public internet |
| `--cpus`, `--memory-swap`, `--ulimit` | `--fuel N` is a ceiling on instructions, `--timeout` a deadline, `-m` the memory ceiling |
| `--entrypoint` | an image is one binary, which is its own entry point |
| `--tmpfs`, `--mount type=volume`, `-v NAME:/data` | nautra keeps no volumes: a directory of this machine is mounted |
| `--restart always` | not yet: `nautra restart RUN`, or the host's supervisor, see [Running an HTTP service](http-service.md) |
| `-l`, `--health-cmd`, `--log-driver` | not yet |

Three things differ on purpose, each on the closed side:

- **`-p 8080:80` is this machine only.** Docker's is every interface unless
  the daemon is told otherwise. Beyond this machine is written out:
  `-p 0.0.0.0:8080:80`.
- **`-p 8080` alone is refused.** In Docker it is the workload's port on a
  port Docker picks. Nautra picks none and gives the word no other meaning.
- **A name without a registry is local.** `nautra run alpine` contacts
  nobody.

And these have no counterpart in Docker:

| | |
|---|---|
| `--secret NAME@HOST` | a key the workload uses on requests to `HOST` and never holds: see [Secrets](../manuals/secrets.md) |
| `--auth SCHEME@HOST` | requests to `HOST` signed by nautra as the host |
| `--audit FILE` | every network decision of the run, one line of JSON each |
| `--record FILE`, `replay`, `--resume` | a run's exchanges written down and followed again |
| `--fuel N` | a ceiling on executed instructions |

## Dockerfile and Nautrafile

A Dockerfile is a build script. A Nautrafile is a description of a binary
that already exists.

```dockerfile
FROM golang:1.24 AS build
WORKDIR /src
COPY . .
RUN CGO_ENABLED=0 go build -o /app .

FROM scratch
COPY --from=build /app /app
ENV LOG_LEVEL=info
EXPOSE 8080
VOLUME /data
ENTRYPOINT ["/app"]
CMD ["serve"]
```

```bash
GOOS=wasip1 GOARCH=wasm go build -o app.wasm .
```

```toml
# Nautrafile
wasm = "app.wasm"
description = "What it does, for whoever inspects it"

[run]
args = ["serve"]            # CMD: used when the run line gives none

[run.env]
LOG_LEVEL = "info"          # ENV

[wants]                     # shown to whoever runs it; never applied
mounts = ["/data"]          # VOLUME, as a request
net = ["api.example.com:443"]
env = ["API_TOKEN"]
```

There is no `FROM`, no `RUN` and no `COPY`. Files a workload needs at run
time are in a directory given with `-v`, or compiled into the binary.

## Compose

`nautra.toml` is not a Compose file. It describes one workload and the tools
it may call, each a separate image started fresh for every call, with grants
of its own: see [Agents and tools](../manuals/agents.md).

Several long-running services side by side are each their own
`nautra run -d`. They reach each other the way they would reach anything
else, through a granted destination:

```bash
nautra run -d --name api -p 9000:80 api.wasm
nautra run -d --name web -p 8080:80 --allow-net 127.0.0.1:9000 -e API=http://127.0.0.1:9000 web.wasm
```

There are no service names to resolve and no network between runs to join.
A file that starts several services together is not there yet.

## What goes away

Some of what running containers asks of you has nothing to stand for here.

- **The hardening flags.** A workload starts where `--network none
  --read-only --cap-drop ALL` would leave a container, and a grant is the
  only way anything is opened.
- **A base image to keep patched.** There is none: an image is the one
  binary.
- **An image for each processor.** The same binary runs on all of them.
- **A daemon, and a group that may talk to it.** `nautra run` is an
  ordinary process of an ordinary user.

## What a container does that a workload here cannot

A container runs any Linux program as it is. A Wasm workload is narrower,
and for many programs a container is the right tool.

- **Existing programs and images.** What is not compiled to WebAssembly does
  not run as a Wasm workload; `--linux` runs a `linux/arm64` image, within
  the limits [Linux images](../manuals/linux-images.md) lists. That leaves out
  database servers, most other servers, anything that needs a
  part of Linux that WASI does not have. There is no catalogue of ready-made
  images to pull. A database that is a library does run, in the program that
  uses it: the [examples](examples.md) have SQLite and DuckDB, compiled for
  WASI from their own source.
- **A shell inside.** There is no `exec`, no package manager, and no way to
  look around inside a running workload.
- **Processes and threads.** A workload is one instance. It cannot start
  another program, fork, or start a thread.
- **Any port, mapped anywhere.** An HTTP service exports a handler and
  nautra listens for it. A workload that speaks another protocol listens
  itself, over TCP, on the port `-p` publishes; there is no mapping of one
  port to another yet, and no UDP.
- **Several services from one file.** Nothing starts a set of services
  together or lets them find each other by name.
- **Restarting.** Nothing restarts a run, or starts it after a reboot. That
  is left to the host's supervisor.

What a workload gets in exchange is in
[What Nautra is](../get-started/overview.md).

Docker is a trademark of Docker, Inc. Nautra is not affiliated with it.
