# Grants

A workload starts with nothing: no directory, no network, no environment
variable, a closed stdin. A grant is an option on the `run` line that opens
one thing. There is no other way to give a workload anything: not an image's
own settings, not a configuration file somewhere else, not a default.

```text
nautra run [grants] IMAGE|FILE.wasm [args…]
```

Grants come before the image. Everything after the image belongs to the
workload, so `nautra run app.wasm -v ./x:/x` passes `-v` to the program and
mounts nothing.

## The grants

| Option | Opens | More |
|---|---|---|
| `-v HOST:GUEST[:ro]` | one directory, where the guest sees it | [Storage](storage.md) |
| `-e NAME=VALUE`, `-e NAME` | one variable | below |
| `--env-file FILE` | a variable for each line of a file | below |
| `--allow-net HOST:PORT` | one destination | [Networking](networking.md) |
| `--secret NAME@HOST` | a host variable, used on requests to `HOST` and never held | [Secrets](secrets.md) |
| `--auth SCHEME@HOST` | requests to `HOST`, authenticated by nautra as the host | [Secrets](secrets.md) |
| `-p [ADDRESS:]PORT:PORT` | a port of this machine, then the workload's own: where an HTTP service is served, or where a workload listens itself | [Services](services.md#publishing-a-port) |
| `-i` | this terminal's stdin | below |

`--only 'METHOD HOST/PATH [max=N]'` opens nothing: it narrows the HTTP
requests to a host one of these names. See [Secrets](secrets.md#what-a-key-may-be-used-for).

And three ceilings, which open nothing and bound what the workload may use:

| Option | Bounds | When it is reached |
|---|---|---|
| `-m SIZE` | memory | the workload's allocation fails |
| `--timeout DURATION` | time | the run is stopped, exit code 124 |
| `--fuel N` | executed instructions | the run is stopped, exit code 137 |

`--audit FILE` opens nothing either: it writes down every network decision
of the run. See [Networking](networking.md#the-audit-record).

A long option takes its value after a space or an `=`: `--timeout 30s` and
`--timeout=30s` are the same.

## Environment

The workload's environment is empty. `-e NAME=VALUE` sets a variable, and a
bare `-e NAME` copies the host's value of that name. If the host has no such
variable, a bare name sets nothing.

```text
$ nautra run env.wasm
(no environment)

$ nautra run -e GREETING=hi -e HOME env.wasm
GREETING=hi
HOME=/Users/you
```

`--env-file FILE` is one `-e` for each line of the file. A line is
`NAME=VALUE` or a bare `NAME`; an empty line and a line that starts with `#`
say nothing. Nothing is unquoted or expanded: what follows the `=` is the
value, up to the end of the line, spaces included. A line that starts with `-` is refused: a file of variables gives
variables, and no other option.

```text
# app.env
LOG_LEVEL=info
REGION=eu-west-1
API_BASE
```

```bash
nautra run --env-file app.env app.wasm
```

An image may set variables of its own (`[run.env]` in its Nautrafile). The
run's come after them, and one of the same name replaces the image's.

A variable is visible to the workload, which can send it anywhere it can
reach. A key belongs in `--secret`, not in `-e`: see [Secrets](secrets.md).

## Standard input

Stdin is closed unless the run has `-i`:

```text
$ echo '{"text": "tide"}' | nautra run -i upper.wasm
TIDE
```

Stdout and stderr are always the terminal's, or wherever nautra's own are
sent. There is no `-t`: a workload writes to the terminal as it is.

## Memory

`-m` is a ceiling on the workload's memory: `64m`, `1g`, `512k`, or a number
of bytes. A workload that asks for more than its ceiling is told there is no
more, as it would be on a machine with that much memory.

```text
$ nautra run -m 1m grow.wasm
Error: out of memory
```

## Time

`--timeout` is a deadline: `500ms`, `30s`, `2m`, `1h`. A plain number is
seconds. It holds whether the workload is computing or waiting for a
connection that never answers. Past it the run is stopped with exit code
124.

```text
$ nautra run --timeout 1s spin.wasm
nautra: stopped: the run passed its 1000 ms deadline
```

For a service (`-p`), the deadline is for each request.

## Instructions

`--fuel N` is a ceiling on the number of instructions the workload executes.
Unlike a deadline it does not depend on how fast the machine is, so the same
workload with the same input stops at the same point everywhere. Past it the
run is stopped with exit code 137.

```text
$ nautra run --fuel 1000 spin.wasm
nautra: stopped: the run used up its fuel (1000)
```

## What an image asks for

An image may say what it needs. Nautra shows it and grants none of it:

```text
$ nautra run upper:v1
nautra: this image asks for grants this run does not give: -v <dir>:/data  --allow-net api.example.com:443  -e API_TOKEN
```

The line is a hint, written as the options that would satisfy it. The run
goes ahead without them, and the workload finds out what it lacks.

## What an Almide artifact declares

A program written in [Almide](https://github.com/almide/almide) says in its
manifest which permissions it uses. Its compiler checks the program against
them and writes them into the binary. Nautra reads that declaration, shows
it on `nautra inspect`, and before each run says where the run's grants
differ from it.

The declaration grants nothing. Like `[wants]`, it is read and compared, and
everything the workload gets is still what the run line names.

```text
$ nautra run declared.wasm
nautra: the image declares what this run does not grant: -v <dir>:/data:ro  -e GREETING
Error: fs.read_text("/data/in.txt"): Bad file descriptor (os error 9)

$ nautra run -v ./data:/data:ro -e GREETING=hi declared.wasm
hi, tide

$ nautra run -v ./data:/data -e GREETING=hi --allow-net example.com:443 declared.wasm
nautra: this run grants more than the image declares: -v ./data:/data  --allow-net example.com:443
hi, tide
```

`--declared-only` makes the second of those a refusal. A run that grants
more than its image declares does not start, and neither does one whose
image declares nothing to hold it to; both end with exit code 125.

```text
$ nautra run --declared-only -v ./data:/data -e GREETING=hi --allow-net example.com:443 declared.wasm
nautra: this run grants more than the image declares: -v ./data:/data  --allow-net example.com:443
nautra: --declared-only: this run grants more than the image declares: -v ./data:/data  --allow-net example.com:443
```

A binary from another toolchain carries no declaration, and its runs are
compared with nothing. With `--audit`, each comparison is one line of the
[audit record](../reference/audit-record.md#declaration). What is compared
with what, kind by kind, is in
[ADR-0005](../adr/0005-declared-permissions.md).

## The same grants, in a file

A `nautra.toml` holds a run's grants under the same names, read by the same
parser, for a workload that has tools: see
[Agents and tools](agents.md) and the [reference](../reference/nautra-toml.md).

## See also

- [`nautra run`](../reference/cli/run.md)
- [Exit codes](../reference/exit-codes.md)
