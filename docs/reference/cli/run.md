# nautra run

Run a workload with exactly what you grant it.

## Usage

```text
Usage: nautra run [grants] IMAGE|FILE.wasm [args…]
       nautra run [grants] -f nautra.toml [args…]
       nautra run --resume FILE

Runs a workload: a .wasm file as it is, or an image from the store, pulled
first when it names a registry and is not stored yet. The workload starts
with nothing, and each grant opens one thing:

  -v, --volume HOST:GUEST[:ro|:staged]
                                 a directory, where the guest sees it. ro: to read only;
                                 staged: a copy, whose changes wait for nautra apply
  -e, --env NAME=VALUE | NAME    a variable; a bare NAME copies the host's
      --env-file FILE            a variable for each line of FILE: NAME=VALUE or NAME
      --allow-net HOST:PORT      one destination; HOST alone is any port. *:PORT
                                 (or public:PORT; * alone, every port) is any
                                 address on the public internet. Neither a name
                                 nor * leads to this machine, a private or
                                 link-local network or cloud metadata: grant such
                                 an address as itself, 127.0.0.1:PORT, or a range
                                 such as 10.0.0.0/8:PORT; 0.0.0.0/0:PORT and
                                 ::/0:PORT are every address
      --secret NAME@HOST         a host variable, put on HTTP requests to HOST only; the
                                 workload holds a placeholder, never the value
      --auth SCHEME@HOST[,KEY=VALUE]
                                 HTTP requests to HOST are authenticated by nautra as the
                                 host; the workload holds nothing. Schemes: sigv4 (AWS and
                                 S3-compatible; region= and service= where HOST does not
                                 say them, env= for the variables' prefix)
      --only 'METHOD HOST/PATH [max=N]'
                                 HTTP requests to HOST are these and no others: GET,HEAD
                                 for two methods, * for any, /files/* for all under a
                                 path, max= for how many in the whole run. Opens nothing
      --audit FILE               append every network decision of the run to FILE
  -p, --publish [ADDRESS:]PORT:PORT
                                 a port of this machine (this machine only unless an
                                 address is named), then the workload's own: 80 for an
                                 HTTP service, the port it binds for one that listens itself
      --linux                    IMAGE is a Linux image (linux/arm64), run on nautra's
                                 kernel in Wasm under the same grants; slower, and
                                 without --record and --fuel
  -i, --interactive              this terminal's stdin
  -m, --memory SIZE              a memory ceiling (64m, 1g)
      --timeout DURATION         a deadline (500ms, 30s, 2m)
      --fuel N                   a ceiling on executed instructions
  -w, --workdir DIR              the directory it starts in, under a -v mount (with
                                 --linux, any directory of the image)

An Almide artifact declares the permissions its compiler checked; the run
says which grants are wider and which declared places it leaves closed.
      --declared-only            refuse to run wider than the declaration, or
                                 an image that declares nothing usable

About the run itself:

  -f, --file nautra.toml         the workload, its grants and its tools, from a file
  -d, --detach                   run in the background and print the run's id
      --name NAME                a background run's name
      --rm                       forget a background run when it ends
      --cidfile FILE             write a background run's id to FILE
      --pull always|missing|never
                                 when an image that names a registry is fetched
                                 (missing: when it is not stored, as without this)
  -q, --quiet                    do not say that an image is being pulled
      --record FILE              also write the run's exchanges to FILE
      --resume FILE              continue a recorded run that stopped

The line is Docker's, where Docker has the word. One-letter options go
together (-dit), and --mount type=bind,source=HOST,target=GUEST[,readonly]
is -v. An option that asks for what every run here already is changes
nothing and is accepted: -t, --init, --read-only, --cap-drop, --user,
--hostname, --network none, --platform wasi/wasm, --restart no and their
like. One that asks for more than a workload can be given, or for a limit
nautra would not hold, is refused with the reason: --privileged, --cpus,
--network host.

Grants come before the image; everything after it is the workload's own.
The workload's exit code is nautra's. 124: the deadline passed. 137: the
fuel ran out. 125: nautra refused the run or could not start it. 3: a
replay left its record. 4: a finish check did not accept the work.
```

## Description

Runs one workload to its end and exits with its exit code. The workload is a
`.wasm` file as it is, or an image from the store; an image that names a
registry and is not stored yet is pulled first.

The workload starts with nothing. Each grant opens one thing, and is
described in [Grants](../../manuals/grants.md),
[Networking](../../manuals/networking.md), [Storage](../../manuals/storage.md)
and [Secrets](../../manuals/secrets.md).

`-w DIR` is the directory the workload starts in, as in Docker: a relative
path it opens is found there. A workload sees nothing that is not mounted,
so `DIR` has to be a directory under a `-v` mount; one that is not, that
does not exist (nautra does not make it, as Docker would), or that leads out
of its mount by a link refuses the run, and the refusal is a `workdir` line
in the [audit record](../audit-record.md#workdir). Without `-w`, an image's
own working directory is used (a Nautrafile's `[run] workdir`), held to the
same. With `--linux` the image is the whole of the program's files, and `-w`
may name any directory of it.

A working directory is the convention a guest's own runtime reads, since
WebAssembly has no process to hold one: nautra tells it as `wasi:cli`'s
`initial-cwd` (a component) and as `PWD` in the environment. Go and Almide
programs read `PWD`; a C, C++ or Rust program built on wasi-libc reads
neither yet and starts at `/` whatever `-w` says, so give it absolute paths.

Options come before the image. Everything after the image is the workload's
own, `--help` included. A long option takes its value after a space or an
`=`.

An option of the container tools that has nothing to stand for here is
refused with what there is instead:

```text
$ nautra run -it app.wasm
nautra: unknown option '-it': a workload writes to this terminal as it is, so there is nothing to allocate; -i gives it this terminal's stdin
```

## Examples

A file, with an argument of its own:

```text
$ nautra run hello.wasm tide
hello, tide
```

A directory, read-only, and one variable:

```bash
nautra run -v ./config:/etc/app:ro -e LOG_LEVEL=debug app:v1
```

One destination, with a key the workload never holds:

```bash
nautra run --allow-net api.example.com:443 --secret API_TOKEN@api.example.com app:v1
```

A service, in the background:

```bash
nautra run -d --name web -p 8080:80 ghcr.io/you/web:v1
```

A program that exists only for Linux ([Linux images](../../manuals/linux-images.md)):

```bash
nautra run --linux docker.io/library/python:3.13-alpine python3 -c 'print(6 * 7)'
```

A per-thread workspace, where relative paths start, with tools read-only,
no network, no environment and a deadline:

```bash
nautra run -v ./threads/T1:/workspace -v ./tools:/tools:ro -w /workspace \
  --timeout 30s --audit audit.jsonl job.wasm
```

Bounded in memory, time and instructions:

```bash
nautra run -m 64m --timeout 30s --fuel 1000000000 job.wasm
```

Input on stdin:

```text
$ echo '{"text": "tide"}' | nautra run -i upper.wasm
TIDE
```

A workload and its tools, from a file:

```bash
nautra run -f nautra.toml "What does the note say?"
```

## See also

[Exit codes](../exit-codes.md) · [nautra.toml](../nautra-toml.md) ·
[Background runs](../../manuals/background-runs.md) ·
[Record, replay, resume](../../manuals/record-replay.md)
