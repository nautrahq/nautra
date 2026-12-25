<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/brand/nautra-cover-dark.png">
    <img src="./docs/assets/brand/nautra-cover.png" alt="Nautra" width="720">
  </picture>
</p>

<p align="center"><strong>Build, ship and run WebAssembly workloads — with exactly what you grant them.</strong></p>

<p align="center">
  <a href="https://github.com/nautrahq/nautra/actions/workflows/ci.yml"><img src="https://github.com/nautrahq/nautra/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-6447f0.svg" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/status-pre--release-c679fc.svg" alt="Status: pre-release">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#grants">Grants</a> ·
  <a href="#services">Services</a> ·
  <a href="#agents-and-tools">Agents</a> ·
  <a href="#background-runs">Background</a> ·
  <a href="#images">Images</a> ·
  <a href="#registries">Registries</a> ·
  <a href="#project-status">Status</a> ·
  <a href="https://nautrahq.github.io/nautra/">Docs</a> ·
  <a href="./docs/adr/">Design</a> ·
  <a href="./LICENSE">Licence</a>
</p>

<p align="center">
  <a href="README.md"><img alt="English" src="https://img.shields.io/badge/English-24292f?style=flat-square"></a>
  <a href="README.ja.md"><img alt="日本語" src="https://img.shields.io/badge/%E6%97%A5%E6%9C%AC%E8%AA%9E-d0d7de?style=flat-square"></a>
</p>

```text
$ nautra build -t upper:v1 .
upper:v1  sha256:802fb65f45b0acc4f189fca1e7d3deb22aadf4f363c035a0bbdbdcc1969c04b5

$ nautra run upper:v1
nautra: this image asks for grants this run does not give: -v <dir>:/data  --allow-net api.example.com:443  -e API_TOKEN
Error: fs.read_text("/data/in.txt"): Bad file descriptor (os error 9)

$ nautra run -v ./data:/data upper:v1
copied 5 characters from /data/in.txt to /data/out.txt
```

Nautra is to WebAssembly what a container engine is to Linux containers: it
packages a `.wasm` binary as an image, moves it through any OCI registry, and
runs it. The difference is the starting point. A container starts with a
whole filesystem and a network and is then restricted; a Wasm workload starts
with **nothing** — no directory, no network, no environment, a closed stdin —
and gets only what the `run` line names. There is no daemon, no guest kernel
and no root.

Nautra is developed by [Aid-On](https://github.com/Aid-On) and written in
[Almide](https://github.com/almide/almide), on [wasmtime](https://wasmtime.dev).
It grew out of [Porta](https://github.com/almide/porta), which confines native
processes with the host kernel; Nautra's unit is the Wasm binary.

This page is the short version. The documentation, at
**<https://nautrahq.github.io/nautra/>** and in [docs/](docs/README.md), has the
rest: a [quick start](docs/get-started/quickstart.md), a page for people
[coming from Docker](docs/guides/coming-from-docker.md), how to
[build a workload](docs/guides/workloads.md) in Go or Rust, and a
[reference](docs/reference/cli/README.md) for every command and file.
[examples/](examples/README.md) has programs in Go and Rust to run and
read: a filter, a file converter, embedded databases (SQLite and DuckDB
among them, compiled for WASI), an HTTP service, and tools for an agent.

## Quick start

Take a release, or build from source.

**A release.** [Releases](https://github.com/nautrahq/nautra/releases) carry
`nautra-linux-x86_64`, `nautra-linux-aarch64` and `nautra-macos-aarch64`
archives with a checksum list; the binary inside is the whole install. The
script downloads the one for this machine, checks it against the list, and
puts `nautra` in `~/.local/bin`:

```bash
curl -fsSL https://raw.githubusercontent.com/nautrahq/nautra/main/scripts/install.sh | sh -s -- 0.9.0
```

The Linux binaries are linked statically and need nothing of the system they
run on. The same binary is in a container image for linux/amd64 and
linux/arm64:

```bash
docker run --rm -v "$PWD:/w:ro" ghcr.io/nautrahq/nautra:0.9.0 run /w/hello.wasm
```

The image holds the binary and certificates. There is no shell in it, so a
Dockerfile that starts from it adds files with `COPY`; one that needs more
starts from its own base and copies `/usr/local/bin/nautra` out of this
image.

Releases are prereleases for now: each was built and run through the
integration suite on its own platform, and nothing more is claimed.

**From source.** You need Rust 1.97 or newer.

```bash
git clone https://github.com/nautrahq/nautra && cd nautra
bash scripts/install-almide.sh                       # the pinned Almide compiler
.tools/almide/almide build src/main.almd -o target/nautra
bash scripts/build-examples.sh                       # example guests, to target/wasm
```

Run a `.wasm` file directly, or package it and run the image:

```bash
target/nautra run target/wasm/hello.wasm tide        # hello, tide
target/nautra build -t hello:v1 target/wasm/hello.wasm
target/nautra run hello:v1 tide
target/nautra images
```

Core modules (WASI preview 1) and components (WASI 0.2 and 0.3) all run; the
binary's header decides which.

## Grants

Each option opens one thing. Options come before the image; everything after
it belongs to the workload.

| Option | Opens |
|---|---|
| `-v HOST:GUEST[:ro\|:staged]` | one directory, where the guest sees it; `:ro` for reads only, `:staged` for a copy whose changes wait until you [apply them](docs/manuals/storage.md#a-directory-whose-changes-wait) |
| `-e NAME=VALUE`, `-e NAME` | one variable; a bare name copies the host's value |
| `--allow-net HOST:PORT` | one destination; also `HOST` (any port), an address, or a range of addresses such as `10.0.0.0/8:PORT` |
| `--allow-net *:443` | any address on the public internet on that port, and no other: not this machine, not a private network. `*` alone is every port; `public` means the same as `*` |
| `--secret NAME@HOST` | a host variable for HTTP requests to `HOST`; the workload holds a placeholder, never the value |
| `--auth SCHEME@HOST` | HTTP requests to `HOST`, each authenticated by nautra as the host; the workload holds nothing |
| `--audit FILE` | nothing — it appends every network decision of the run to `FILE` |
| `-p [ADDRESS:]PORT:PORT` | a port of this machine, then the workload's own, as Docker writes it: 80 for an HTTP service, which nautra listens for; the port it binds for a server that listens itself, over TCP. This machine only unless an address is named |
| `-i` | this terminal's stdin |
| `-m 64m` | a memory ceiling |
| `--timeout 30s` | a deadline, for a run that is computing and one that is waiting alike (exit 124) |
| `--fuel N` | a ceiling on executed instructions (exit 137) |
| `-w DIR` | nothing — the directory the workload starts in, which has to be under a `-v` mount; told to the guest as `initial-cwd` and `PWD` ([run](docs/reference/cli/run.md#description)) |

```text
$ nautra run target/wasm/dial.wasm 127.0.0.1 8080
Error: tcp_connect(127.0.0.1:8080): permission denied

$ nautra run --allow-net 127.0.0.1:8080 target/wasm/dial.wasm 127.0.0.1 8080
connected to 127.0.0.1:8080
```

A network grant covers sockets and outbound HTTP (`wasi:http`) alike. For
sockets, a host name is resolved once, before the workload starts, so the
workload cannot steer where a granted name points. For HTTP, the host named in
the URL is matched against the grant, and a request anywhere else is refused
before a connection is made. A mount cannot be climbed out of with `..` or a
symlink.

A name granted on its own never leads inward. Every address it resolves to
is checked against the ranges `public` leaves out: this machine
(`127.0.0.0/8`, `::1`), private networks (`10.0.0.0/8`, `172.16.0.0/12`,
`192.168.0.0/16`, `fc00::/7`), link-local networks and cloud metadata
(`169.254.0.0/16`, `fe80::/10`, `fd00:ec2::254`), the unspecified addresses
(`0.0.0.0`, `::`) and every other reserved range. An IPv4 address written as
IPv6 (`::ffff:127.0.0.1`) is judged as the IPv4 address it is. An address in
those ranges is left out: the workload is not told of it, and nothing is
connected to it. Sockets and HTTP alike then connect to an address that was
checked, never to the name again, so a name whose answer changes between
lookups (DNS rebinding) reaches nothing that was not checked. Each address
left out, and each request refused for it, is in the `--audit` record.

To reach such an address, grant it as itself, by address or by range:

```text
$ nautra run --allow-net 127.0.0.1:8080 app.wasm                            # this machine, port 8080
$ nautra run --allow-net 10.0.0.0/8:5432 app.wasm                           # a private network, port 5432
$ nautra run --allow-net db.internal:5432 --allow-net 10.0.0.7:5432 app.wasm  # a name, and the address it leads to
```

`*` (or `public`, the same grant) is the public internet: every address but
those same ranges, for sockets and outbound HTTP alike. It is checked against
the address of each connection, so a name that resolves inward is refused
like the address itself. A refusal of this kind is in the `--audit` record
with the grant that would reach the address, and nautra says it once on
stderr:

```text
$ nautra run --allow-net '*' target/wasm/dial.wasm 127.0.0.1 8080
nautra: 127.0.0.1:8080 is in 127.0.0.0/8, not on the public internet, and * and public reach only the public internet: to reach it, grant the address itself, --allow-net 127.0.0.1:8080, or a range that holds it, such as --allow-net 127.0.0.0/8:8080
Error: tcp_connect(127.0.0.1:8080): permission denied
```

Every address there is, inward ones included, is written out as ranges:
`0.0.0.0/0:PORT` for IPv4 and `::/0:PORT` for IPv6 (or without a port, every
port).

In 0.4.0 and earlier, `*` reached every address, this machine and private networks
included, and `public` opened sockets only. A run that relied on `*` to reach
this machine now grants it: `--allow-net 127.0.0.1:8080`, or
`--allow-net 0.0.0.0/0:8080` for the old meaning on one port.

A name is looked up only if it was granted: a lookup is itself a message to
the outside. A grant that reaches hosts it does not name (`*`, `public`,
`0.0.0.0/0`, `::/0`) lets any name be looked up, and an HTTP request to any
host go out, held to the addresses the host resolves to.

### Secrets

A workload that calls an API needs a key, and a workload that holds a key can
send it anywhere it can reach. `--secret` separates the two:

```text
$ export API_TOKEN=real-token
$ nautra run --secret API_TOKEN@api.example.com app.wasm
```

Inside, `API_TOKEN` is a placeholder such as `nautra-secret-3f9a…`. The
workload sends it in whatever header its client uses; on a request to
`api.example.com` nautra replaces it with the real value, and a request that
carries it anywhere else is refused. The grant also opens HTTPS to that host,
and nothing more. A host the secret is bound to is trusted with it.

Some services take no key on the request: they want each request signed
with one, or a token made from one. For those, `--auth` names the
destination and the scheme, and nautra authenticates every request to it on
the way out, as the host:

```text
$ export AWS_ACCESS_KEY_ID=… AWS_SECRET_ACCESS_KEY=…
$ nautra run --auth sigv4@bedrock-runtime.us-east-1.amazonaws.com agent.wasm
```

The workload sends the request it would send to an open endpoint and holds
nothing at all, not even a placeholder; an `Authorization` header of its own
is replaced. The same workload runs against another provider by changing
this line, not the program.

`sigv4` is the one scheme so far: AWS Signature Version 4, which
S3-compatible stores ask for too. The region and the service are read off an
AWS host name; for any other host they are written, and `env` names the
prefix of the host variables that hold the keys (`AWS` unless said):

```text
$ nautra run --auth sigv4@objects.example.com,region=auto,service=s3,env=STORE app.wasm
```

The credentials are not copied into the workload's environment. A signature
covers the whole body, so a request over 32 MiB is refused. A scheme is one
file; see [ADR-0004](docs/adr/0004-signed-requests.md) for what one is.

`--audit FILE` appends one line of JSON per network decision — each HTTP
request with its destination, path, status, the names of the secrets it
carried and the scheme it was authenticated with, each refusal with its reason, each socket connection, each name lookup. It never
records a header value, a query string or a secret.

The lines are a fixed format that a host can read into its own records.
Each carries `v`, the version of the format, and version 1 is
[`schemas/audit.v1.json`](schemas/audit.v1.json), a JSON Schema that CI holds
every line of the integration suite to. Within a version fields and kinds of
line are only added, and a reader ignores what it does not know. Taking a
field away or changing what one means makes the next version, with a schema
of its own ([the audit record](docs/reference/audit-record.md#a-fixed-format)).

The workload's own exit code is passed through. `125` means nautra refused
or could not start the run.

## Services

A component that exports an HTTP handler (`wasi:http`, 0.2 or 0.3) is a
service. It exports a function, and the host decides where requests come
from. Its port is published as Docker writes one, the port of this machine
and then the service's own, which is 80, the port of HTTP:

```text
$ nautra run -p 8080:80 target/wasm/web.wasm
nautra: serving on http://127.0.0.1:8080

$ curl http://127.0.0.1:8080/tide/pool
GET /tide/pool from a wasm component
```

`-p 8080:80` is port 8080 of this machine, and this machine only; 80 is the
service's own port, the port of HTTP. `-p 0.0.0.0:8080:80` is the explicit way
to accept connections from elsewhere. Requests are handled side by side,
`--timeout` is a deadline per request, and the service is given the same
grants as any run: nothing by default. It stops on Ctrl-C or SIGTERM.

## Linux images

Most software is built for Linux and has no WebAssembly build. `--linux` runs
an ordinary `linux/arm64` image under the same grants, with no hypervisor and
no Linux kernel: its system calls are answered by a kernel of nautra's own,
itself a Wasm workload.

```bash
nautra run --linux docker.io/library/debian:bookworm-slim sh -c 'echo $((6 * 7))'
nautra run --linux -d -p 6379:6379 docker.io/library/redis:7-alpine
nautra run --linux -p 3000:3000 ghcr.io/nautrahq/rails-example    # Rails, on http://localhost:3000
```

What it runs is held to what the same commands do on an arm64 machine's own
Linux, in CI: `apt-get install`, `pip install` with C extensions, `npm
install`, redis and Go servers on published ports, threads and child
processes. It is slower than the machine, uses one processor, and runs no Java
and no x86-64 image yet.
[Linux images](docs/manuals/linux-images.md) has what it does and does not do,
and [examples/rails](examples/rails/) is how the Rails image is made.

## Agents and tools

An agent here is an ordinary component whose every dealing with the world is
an HTTP request, and nautra decides what each URL means. A model is a granted
host with a bound secret. Tools are one [MCP](https://modelcontextprotocol.io)
server at `http://tools.nautra/` — a name that never leaves nautra — and each
tool behind it is another image, started fresh for every call with grants of
its own.

Which tools a workload has is written in a file:

```toml
# nautra.toml
[agent]
image = "ghcr.io/you/agent:v1"
env = ["MODEL_URL=https://api.example.com/v1/chat/completions"]
secrets = ["MODEL_KEY@api.example.com"]     # the agent holds a placeholder
timeout = "2m"
max_tool_calls = 16

[tools.read_file]
image = "ghcr.io/you/fs-tools@sha256:…"     # pinned by naming its digest
description = "Read a file from the workspace."
input = { type = "object", properties = { path = { type = "string" } }, required = ["path"] }
mounts = ["./workspace:/work:ro"]           # this tool's, not the agent's

[tools.upper]
image = "upper:v1"                           # no grants: it can only compute
```

```text
$ nautra run -f nautra.toml "What does the note say?"
The note says: THE TIDE IS IN
```

The file says nothing a `run` line could not: each entry's `mounts`, `net`,
`env`, `secrets`, `auth`, `timeout`, `memory` and `fuel` are the options of
the same names, read by the same parser. Paths in it are relative to the file. Options
on the command line add to the `[agent]` entry.

A tool is any command image: it gets the call's arguments as JSON on stdin
and its stdout is the result, so it can be tried by hand.

```text
$ echo '{"text": "tide"}' | nautra run -i upper:v1
TIDE
```

Arguments are checked against `input` on the host before the tool is started,
and a refusal says what was wrong, so a model can correct the call. `max_calls`
on a tool and `max_tool_calls` on the agent are ceilings; past them a call
returns an error result and nothing runs. With `--audit`, every tool call is
recorded beside the network decisions, the tools' own included.

[`examples/agent`](examples/agent) is a complete agent in Almide, about a
hundred lines, with two tools.

### Checks

A check is an image the operator requires to agree. It is run fresh, under
its own grants, and is told what it is being asked about as JSON on stdin;
exit 0 is agreement, anything else is a refusal whose output is the reason.

```toml
[checks.only_notes]
image = "checks/only-notes:v1"
before = ["write_file"]                  # consulted before these tools; "*" is every tool

[checks.has_summary]
image = "checks/has-summary:v1"
finish = true                            # must accept the work before the run is accepted
mounts = ["./workspace:/work:ro"]        # it looks for itself, not through the agent
```

A check set `before` a tool sees the tool's name and arguments. If it refuses,
the tool is not run and the caller gets the reason as an error result.

A `finish` check runs when the workload ends with exit code 0. If it refuses,
the run ends with exit code 4 and the reason: a workload saying it is done is
a claim, and the check is what accepts it. So that an agent can find out
while it can still act, the same checks are offered to it as a tool, `verify`,
which returns what they object to.

### Agents as tools

A tool can be another agent — a whole composition file, with a model and
tools of its own. It takes one argument, `task`.

```toml
[tools.reviewer]
agent = "reviewer.toml"
description = "Review a proposed change independently."
```

The agent behind it gets nothing of the caller's: not its conversation, its
secrets, its mounts or its tools. Handing work on is limited to four deep.

### Remote MCP servers

A remote MCP server is given to an agent as a tool image that calls it —
[`examples/tools/mcp_call.almd`](examples/tools/mcp_call.almd) is one, in
sixty lines — so the server is a granted host and a bound secret like any
other, and nautra itself knows nothing about it.

```toml
[tools.search]
image = "ghcr.io/you/mcp-call:v1"
description = "Search the knowledge base."
env = ["MCP_URL=https://mcp.example.com/mcp", "MCP_TOOL=search"]
secrets = ["MCP_TOKEN@mcp.example.com"]
```

### Publishing an agent

An agent is a workload that ends. A platform that hosts agents wants a
server. `[invoke]` beside `[agent]` publishes the agent without changing it:
each POST is one whole run, the request body on its stdin and what it writes
as the response.

```toml
[agent]
image = "agent.wasm"
secrets = ["MODEL_KEY@api.example.com"]

[invoke]
listen = "8080"            # PORT (this machine) or ADDRESS:PORT
token = "DOOR_TOKEN"       # or open = true, behind a platform that authenticates
```

```console
$ nautra run -f nautra.toml
nautra: each POST runs the workload: http://127.0.0.1:8080/invocations
$ curl -H "Authorization: Bearer $DOOR_TOKEN" -d '{"prompt": "What does the note say?"}' localhost:8080/invocations
The note says: THE TIDE IS IN
```

Nothing is kept between requests, any path is taken, and `GET /ping` answers
`{"status": "Healthy"}`. The workload is a WASI 0.1 module or a WASI 0.2 or
0.3 command component; either is compiled once when the service starts, and
each request gets a fresh instance with the grants, tools and deadline of any
run.

With `cgi = true`, the request reaches the run the way CGI (RFC 3875) passes
it on, and any method is taken: `REQUEST_METHOD`, `PATH_INFO`, `QUERY_STRING`,
`CONTENT_TYPE`, `CONTENT_LENGTH` and `HTTP_*` for the other headers
(`Authorization` is not passed on). The run then starts its answer with a
header block: header lines, an empty line, the body. `Status: 404 Not Found`
sets the status (200 when it is not given, 302 with `Location`); the other
headers are sent as written. An answer without a header block is a 502 that
says so. Without `cgi`, nothing changes.

```toml
[invoke]
listen = "8080"
cgi = true
```

This is the shape Amazon Bedrock AgentCore Runtime
asks of a container; [examples/platforms](examples/platforms/) has what goes
in one. See [ADR-0003](docs/adr/0003-platforms.md).

### Publishing tools to an agent that runs elsewhere

An agent does not have to be Wasm, or run under nautra, to use these tools. A
file with `[mcp]` in place of `[agent]` publishes its tools as an MCP server:

```toml
[mcp]
listen = "8000"            # PORT (this machine) or ADDRESS:PORT
token = "MCP_TOKEN"        # the host variable holding the callers' bearer token
audit = "calls.jsonl"

[tools.read_file]
image = "ghcr.io/you/read-file:v1"
mounts = ["./ws:/work:ro"]
```

```console
$ MCP_TOKEN=… nautra run -f tools.toml
nautra: tools published at http://127.0.0.1:8000/mcp
```

Each call is what it is inside a run: arguments checked against the schema,
`before` checks first, a fresh instance under the tool's own grants, the call
recorded. Whoever reaches the address can call the tools, so beyond this
machine the file must say who may: a `token`, or `open = true` where a
platform in front of nautra authenticates. Requests are JSON-RPC over
`POST /mcp`. See [ADR-0003](docs/adr/0003-platforms.md).

### Native commands

Nautra confines Wasm. When an agent needs a native program — git, a compiler,
a test runner — a tool or a check names it with `command` in place of
`image`, and nautra confines it with the host kernel, through the sandbox of
its sister, [Porta](https://github.com/almide/porta), which is built into
nautra. Nothing else has to be installed.

```toml
[tools.git_log]
command = ["git", "log", "--oneline", "-5"]
description = "The last five commits."
mounts = ["./repo:ro"]

[checks.tests_pass]
command = ["cargo", "test", "--offline"]
finish = true
mounts = ["./repo"]
reads = "open"                           # a toolchain reads outside its mounts
```

The grants are nautra's words, turned into one sandbox request, with nautra's
stance kept: no network unless named, and reads confined to the mounts and
the system directories unless `reads = "open"`. Four things differ from a
Wasm entry, because a native process is a different thing to confine:

- a mount is a host directory seen where it is (`DIR` or `DIR:ro`), with no
  guest path; the command starts in its first mount;
- every native command may write under `/tmp`, its scratch space, which is
  the host's own `/tmp`: a read-only mount there is refused, since it could
  not be kept, and nothing a command must not change belongs there;
- network is granted by host name (over HTTPS) or by port, not by address
  and not by both — an entry the sandbox could not hold to its words is
  refused, not run more openly. The sandbox holds a port on every address,
  so a port is granted as every address written out, both families together:
  `net = ["0.0.0.0/0:8080", "::/0:8080"]`. `*` and `public` are the public
  internet, which the sandbox cannot tell apart from the rest, so they are
  refused here;
- `memory` and `fuel` do not apply; `porta = ["--max-procs", "200"]` sets
  what only the sandbox has a word for: `--max-cpu`, `--max-procs`,
  `--max-file-size`, `--max-memory-mb`, `--allow-bind`, `--allow-unix`,
  `--deny-unix`, `--deny-read`, `--protect`, `--preset`, `--allow-root`.

The arguments still arrive as JSON on stdin and the result is stdout. The
command runs under a second copy of nautra, which applies the sandbox and
waits for it; on Linux the sandbox is Landlock, seccomp and namespaces, on
macOS `sandbox-exec`.

### Record, replay, resume

`--record FILE` writes down every exchange at a run's boundary, in order:
each outbound HTTP request with its response, each tool call with its result.

```text
$ nautra run --record run.record -f nautra.toml "What does the note say?"
The note says: THE TIDE IS IN

$ nautra inspect run.record
record    run.record
wasm      sha256:…
run       -f nautra.toml What does the note say?
exchanges 5 (3 http, 2 tool)
state     finished, exit code 0

$ nautra replay run.record
The note says: THE TIDE IS IN
nautra: the run matches its record: 5 exchange(s) replayed, nothing sent
```

A replay runs the workload again and answers every exchange from the record:
no model is called, no tool is started, no key is needed. If the workload asks
for anything other than what the record has next, the run has left its record
and ends with exit code 3 — so a replay is also a check that the same binary
still makes the same decisions.

A run that stopped part-way is continued with `nautra run --resume FILE`: the
recorded exchanges are replayed, and the run goes on for real from there,
appending to the record. Each exchange is written in two steps, the request
before it is sent and the answer after, so a run that stopped in between is
known to have stopped there. That exchange may or may not have taken effect;
it is not repeated, and the run is not resumed past it.

A record is tied to the exact binary it was made with and is replayed from
the directory it was made in. It holds what the workload received, so it is as
private as the run was; it never holds a secret, because request headers are
not recorded. Under `--record`, a streamed response reaches the workload all
at once. The clock and random numbers are not recorded, so a workload whose
requests depend on them will leave its record.

## Background runs

`-d` starts a run in the background and prints its id. There is no daemon
behind it: the run is one more nautra process with no terminal, and what
nautra knows about it is a directory under `~/.nautra/runs`.

```text
$ nautra run -d --name web -p 8080:80 target/wasm/web.wasm
5e834c6e4266

$ nautra ps
ID            NAME  IMAGE                 STATUS   PORT            STARTED
5e834c6e4266  web   target/wasm/web.wasm  running  127.0.0.1:8080  2026-11-15T07:27:31Z

$ nautra logs web
nautra: serving on http://127.0.0.1:8080

$ nautra stop web
web
```

| | |
|---|---|
| `nautra run -d [--name NAME] [--rm] …` | start in the background; `--rm` forgets the run when it ends |
| `nautra ps [-a] [-q] [--json]` | running runs; `-a` adds the ones that ended, with how |
| `nautra logs [-f] [-n LINES] RUN` | what it wrote to stdout and stderr; `-f` follows until it ends |
| `nautra inspect RUN` | which process it is, the line it was started with, where its log is |
| `nautra stop [-t 10s] RUN…` | SIGTERM, then SIGKILL after the wait |
| `nautra kill [-s SIGNAL] RUN…` | a signal, at once |
| `nautra wait RUN…` | wait for runs to end, and print their exit codes |
| `nautra start RUN…`, `nautra restart RUN…` | start an ended run again as it was; `restart` stops it first |
| `nautra rm [-f] RUN…` | forget an ended run and its log; `-f` stops it first |
| `nautra system prune [-f]` | forget every ended run, and remove every blob no image uses |

A `RUN` is a name, an id, or the start of an id. A run that fails at once —
a port already taken, a missing mount — is reported by `run -d` itself, with
its exit code, instead of being left to be found in `ps`. A background run
ends with the machine; nothing restarts it. A service that has to outlive a
crash or a reboot is given to the host's own supervisor: see
[Running an HTTP service](docs/guides/http-service.md#keeping-it-running).

## Images

An image is a `.wasm` binary plus a description. Describe it in a `Nautrafile`:

```toml
wasm = "app.wasm"
description = "Uppercases /data/in.txt into /data/out.txt"

[run]
args = ["/data/in.txt", "/data/out.txt"]

[run.env]
LOG_LEVEL = "info"

[wants]                     # what a run needs to be granted
mounts = ["/data"]
net = ["api.example.com:443"]
env = ["API_TOKEN"]
```

`[wants]` is a statement by the image's author, not a permission. Nautra
shows it — on `inspect`, and on a `run` that does not grant it — and never
opens anything because an image asked.

```text
$ nautra inspect upper:v1
name      upper:v1
digest    sha256:802fb65f45b0acc4f189fca1e7d3deb22aadf4f363c035a0bbdbdcc1969c04b5
wasm      sha256:e45630d64ca18182ead688724388cabc2a5958fb6fc1e835fd95ef2a8eb80d03
kind      module
size      19.3 kB
reach     files, environment
about     Uppercases /data/in.txt into /data/out.txt
args      /data/in.txt, /data/out.txt
env       LOG_LEVEL=info
asks for  -v <dir>:/data, --allow-net api.example.com:443, -e API_TOKEN
```

`reach` is read from the binary's imports: the outer bound of what it can
ever use. A binary that does not import sockets cannot reach the network,
whatever it is granted.

Images are stored as a standard [OCI image layout](https://github.com/opencontainers/image-spec/blob/main/image-layout.md)
in `~/.nautra/store` (`$NAUTRA_HOME` to move it), in the shape of the CNCF
[Wasm OCI Artifact](https://tag-runtime.cncf.io/wgs/wasm/deliverables/wasm-oci-artifact/)
layout. Every blob is checked against its digest each time it is read, so a
binary that changed on disk is refused, not run. With `SOURCE_DATE_EPOCH` set,
the same inputs build the same digest.

| | |
|---|---|
| `nautra build [-t NAME] [-f Nautrafile] [PATH]` | package; `PATH` is a directory with a Nautrafile, or a `.wasm` file |
| `nautra images [-q] [--json]` | list; `-q` prints only the names |
| `nautra inspect [--json] IMAGE\|FILE.wasm` | what it is, what it asks for, what it can reach |
| `nautra tag SOURCE NAME` | add a name |
| `nautra rmi IMAGE…` | remove names, and blobs nothing refers to any more |

## Registries

```bash
nautra build -t ghcr.io/you/app:v1 .
nautra push ghcr.io/you/app:v1
nautra run ghcr.io/you/app:v1          # pulled on first use
nautra pull ghcr.io/you/app@sha256:…   # pinned to a digest
```

Any registry that speaks the OCI Distribution API works. A name without a
registry (`app:v1`) is local only — nautra has no default registry, so it
never contacts one you did not name. Everything pulled is hashed and compared
with the digest that named it before it enters the store, and an image with
no Wasm layer is refused, unless `--linux` says it is a Linux image to run.

A registry that asks who you are is answered with the login stored for it:

```bash
echo "$TOKEN" | nautra login -u you --password-stdin ghcr.io
nautra logout ghcr.io
```

The registry is asked whether it takes the login before it is stored. A
login is offered to its own registry only, and is kept in
`~/.nautra/auth.json`, readable by you alone and not encrypted. For one
command, `NAUTRA_USERNAME` and `NAUTRA_PASSWORD` are used in its place when
both are set. A registry token works as the password. Docker Hub is named
`docker.io`.

## Requirements on Linux

The Linux binaries (x86-64 and arm64) are linked statically and need nothing
of the system: no root, no capabilities, no KVM, no daemon and no socket to
one. A host that runs `nautra run` once per execution can check that the
walls hold before it lets code run:

```bash
python3 scripts/host-check.py nautra --wasm DIR_WITH_EXAMPLE_GUESTS
```

It runs the example guests `dial`, `env`, `files` and `spin` the way such a
host does: a read-write `/workspace`, a read-only directory, no network
grant, no environment, a deadline and `--audit`. It checks that a
connection is refused and is in the audit record, that the workload sees no
environment, that no write lands outside `/workspace`, and that the deadline
ends a run. With `--unprivileged` it also checks that it runs as a user that
is not root and holds no capabilities, that `/dev/kvm` cannot be used, and,
under strace, that no run opens `/dev/kvm` or connects to a Unix socket, and
that nothing is left running.

CI runs it on `ubuntu-24.04` (x86-64) and `ubuntu-24.04-arm` (arm64), as a
fresh user that belongs to no other group, with `/dev/kvm` closed to
everyone but root (`scripts/host-check-unprivileged.sh`). Both
architectures must produce the same outcome, byte for byte. The release
workflow runs the same check against the static binaries it ships.

## Project status

**Pre-release.** What is above works and is covered by `scripts/integration.py`
on macOS and, in CI, on Linux x86-64 and arm64. The command line, the
Nautrafile, `nautra.toml` and the store on disk are what the next releases
build on; until 1.0 a release may still change one of them, and
[CHANGELOG.md](CHANGELOG.md) names each such change.

What has been tried, and how far:

- **Docker's command line.** The commands, their options and their output
  are Docker's where Docker has them, and the suite holds each to that:
  [Docker compatibility](docs/reference/docker-compatibility.md).
- **Workloads.** The integration suite runs guests written in Almide, Go and
  Rust, SQLite and DuckDB among them. Core
  modules from Go (`GOOS=wasip1`) and Rust (`wasm32-wasip1`), and components
  from Rust (`wasm32-wasip2`), were run by hand with files, environment,
  stdin, exit codes and, for the component, sockets.
- **Linux images.** `scripts/compat.py` compares 81 commands over twelve
  public images with arm64 Linux, and `scripts/real_use.py` compares what
  people do with them. Redis and a Python server have been put under load for
  an hour each, in runs started by hand; the daily schedule for it has not
  started a run yet.
- **Registries.** Push and pull are tested in CI against `registry:2`, and
  logins against a registry that asks for one, directly and through a token.
  By hand, a public Wasm image was pulled from `ghcr.io` without a login;
  against Docker Hub, Quay, Amazon ECR Public, `gcr.io`,
  `mcr.microsoft.com` and `registry.k8s.io` the token exchange and the
  manifest were tried, up to the refusal of a Linux image. Pushing to a
  public registry has not been tried yet.
- **WASI 0.3** and its `wasi:http` are still marked experimental in
  wasmtime, and services inherit that.

The agent work in [ADR-0002](docs/adr/0002-agents.md) is built. Running on
hosted agent platforms is [ADR-0003](docs/adr/0003-platforms.md): nautra's
side is tested on Linux x86-64 and arm64, and nothing has been run on the
platforms themselves yet.

Not there yet:

- restart policies and starting runs again after a reboot: a run is started
  again by hand (`nautra restart`) or by the host's supervisor
- TLS on a published port, and HTTP/2
- several workloads together (compose) and networking between them
- signing, provenance and policy on what may be pulled
- credential helpers: a stored login is a file only its owner reads
- releases for macOS on Intel and for Windows

## Licence

Nautra is licensed under the [Apache License 2.0](LICENSE). The name and logo
are covered by [TRADEMARKS.md](TRADEMARKS.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Contributions are accepted under the
same licence as the project. Report vulnerabilities privately, as described in
[SECURITY.md](SECURITY.md).

## The name

*Nautra* is a coined word built on *naut-*, from *nautilus* — the animal in
the logo, which lives in the outermost chamber of a shell it seals off behind
itself.
