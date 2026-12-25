# nautra.toml reference

A `nautra.toml` is a `run` line written as a file, for a workload that has
tools. It is [TOML](https://toml.io), and `nautra run -f FILE` reads it.

```toml
[agent]
image = "ghcr.io/you/agent:v1"
secrets = ["MODEL_KEY@api.example.com"]
timeout = "2m"
max_tool_calls = 16

[tools.read_file]
image = "ghcr.io/you/fs-tools:v1"
description = "Read a file from the workspace."
input = { type = "object", properties = { path = { type = "string" } }, required = ["path"] }
mounts = ["./workspace:/work:ro"]

[checks.has_summary]
image = "checks/has-summary:v1"
finish = true
mounts = ["./workspace:/work:ro"]
```

The file says nothing a `run` line could not: each entry's grants are read
into the same options `run` takes, by the same parser. A key nautra does not
know is an error.

A file has one of two shapes:

| | Tables |
|---|---|
| a workload with its tools | `[agent]`, and optionally `[tools.*]`, `[checks.*]`, `[invoke]` |
| tools published with no workload | `[mcp]`, `[tools.*]`, and optionally `[checks.*]` |

## Paths and images

A path in the file is relative to the file, not to where nautra was run.

An `image` that ends in `.wasm`, or starts with `./`, `../` or `/`, is a
`.wasm` file. Anything else is an image name, pulled on first use when it
names a registry.

## Grants

These keys are the same in `[agent]`, in a tool and in a check that names an
`image`. Each is the `run` option beside it.

| Key | Type | Option |
|---|---|---|
| `mounts` | list of `"HOST:GUEST[:ro]"` | `-v` |
| `net` | list of `"HOST:PORT"` | `--allow-net` |
| `env` | list of `"NAME=VALUE"` or `"NAME"` | `-e` |
| `secrets` | list of `"NAME@HOST"` | `--secret` |
| `auth` | list of `"SCHEME@HOST[,KEY=VALUE]"` | `--auth` |
| `only` | list of `"METHOD HOST/PATH [max=N]"` | `--only` |
| `timeout` | string, such as `"30s"` | `--timeout` |
| `memory` | string, such as `"64m"` | `-m` |
| `fuel` | whole number above zero | `--fuel` |
| `linux` | `true` or `false` | `--linux`: `image` is a [Linux image](../manuals/linux-images.md) |
| `warm` | `true` or `false` | `--warm`, with `linux`: the program is [started beforehand](../manuals/linux-images.md#a-program-that-is-started-beforehand) |
| `workdir` | string, such as `"/workspace"` | `-w`: the directory it starts in, under one of its `mounts` |

An entry has only its own grants. A tool gets nothing of the agent's, and
the agent nothing of a tool's.

## `[agent]`

The workload.

| Key | | |
|---|---|---|
| `image` | required | the workload: an image name or a `.wasm` file |
| `args` | list of strings | its arguments, when the `run` line gives none |
| `publish` | string or list of strings, each `"PORT:PORT"` or `"ADDRESS:PORT:PORT"` | `-p`: the port an HTTP service is served on (`"8080:80"`), or the ports a workload that holds its own socket may listen on (`"6379:6379"`). Not with `[invoke]`, and a tool has no such key |
| `audit` | string, a file | `--audit` |
| `max_tool_calls` | whole number above zero | a ceiling on all tool calls of the run |
| the grants | | above |

Options on the `run` line come after the file's, so they add to this entry.
Arguments on the `run` line replace `args`.

```bash
nautra run -f nautra.toml --audit run.jsonl "What does the note say?"
```

## `[tools.NAME]`

A tool the workload may call. `NAME` is letters, digits, `_` and `-`, at
most 64 characters. A tool is exactly one of three things.

**An image**, started fresh for each call. The arguments are JSON on its
stdin, and its stdout is the result.

| Key | | |
|---|---|---|
| `image` | required | |
| `args` | list of strings | its arguments; for a Linux image, the command to run |
| `description` | string | what the model is told the tool does |
| `input` | a JSON Schema object | what the arguments must look like; any object when absent |
| `max_calls` | whole number above zero | a ceiling on calls to this tool |
| the grants | | above |

**Another agent**: a whole composition file. It takes one argument, `task`.

| Key | | |
|---|---|---|
| `agent` | required | the path of another `nautra.toml` |
| `description` | string | |
| `max_calls` | whole number above zero | |

Its grants and its input are its own file's business, so it takes no other
key. Agents hand work on at most four deep.

**A native command**, confined by the host kernel.

| Key | | |
|---|---|---|
| `command` | required, list of strings | the program and its arguments |
| `description`, `input`, `max_calls` | | as for an image |
| `mounts` | list of `"DIR"` or `"DIR:ro"` | host directories, seen where they are |
| `net` | list | host names (over HTTPS), or ports as every address: `"0.0.0.0/0:8080"`, `"::/0:8080"` |
| `env`, `secrets`, `timeout` | | as above |
| `reads` | `"strict"` or `"open"` | whether it may read outside its mounts and the system directories; `"strict"` unless said |
| `porta` | list of strings | options only the sandbox has: `--max-cpu`, `--max-procs`, `--max-file-size`, `--max-memory-mb`, `--allow-bind`, `--allow-unix`, `--deny-unix`, `--deny-read`, `--protect`, `--preset`, `--allow-root` |

`memory`, `fuel` and `auth` do not apply to a native command. See
[Native commands](../manuals/agents.md#native-commands).

## `[checks.NAME]`

An image, or a native command, that must agree. It is told what it is asked
about as JSON on stdin. Exit code 0 is agreement; anything else is a refusal
whose output is the reason.

| Key | | |
|---|---|---|
| `image` or `command` | exactly one | |
| `args` | list of strings | an image's arguments, as for a tool |
| `before` | list of tool names, or `["*"]` | consulted before each call to these tools |
| `finish` | `true` or `false` | must accept the work when the workload ends with exit code 0 |
| the grants, or a native command's keys | | above |

A check says `before`, `finish`, or both; one that says neither would never
run and is refused. A name in `before` must be one of the file's tools.

A `before` check is given `{"event": "tool", "tool": NAME, "arguments": {…}}`.
A `finish` check is given `{"event": "finish"}`. When a finish check
refuses, the run ends with exit code 4.

## `[invoke]`

Publishes the `[agent]` workload: each POST is one whole run of it, the
request body on its stdin and its stdout the response.

| Key | | |
|---|---|---|
| `listen` | required, `"PORT"` or `"ADDRESS:PORT"` | where requests are taken; a port alone is this machine only |
| `token` | string | the **name** of the host variable holding the bearer token callers must present |
| `open` | `true` or `false` | take requests from anyone who reaches the address |
| `cgi` | `true` or `false` | pass the request as CGI variables, and read a CGI header block from the answer |

Beyond this machine, the file must say one of `token` and `open = true`, and
never both. `[invoke]` and `[agent] publish` are not used together.

With neither, the address is this machine's and is for callers on this
machine. A request that a browser was made to send from a page of another
site (its `Origin` is not this machine, or its `Sec-Fetch-Site` is
`cross-site`), and one sent to another name for this machine (its `Host` is
not `localhost` or a loopback address), is answered 403 and runs nothing.
Behind a proxy on the same machine that passes on the public `Host`, say
`open = true`, or name a `token`. The same holds for `[mcp]`.

## `[mcp]`

In place of `[agent]`: runs no workload and publishes the file's tools as an
MCP server at `/mcp`.

| Key | | |
|---|---|---|
| `listen` | required, `"PORT"` or `"ADDRESS:PORT"` | |
| `token` | string | the name of the host variable holding the callers' bearer token |
| `open` | `true` or `false` | |
| `audit` | string, a file | every call is appended to it |

The file needs at least one tool. A check in it is set `before` a tool;
there is no run to finish. Such a file is the whole `run` line: it takes no
other option and no argument.

## `[build]`

Read by `nautra build --platform linux/ARCH`, which makes the Linux image
that runs this file ([`build`](cli/build.md)); `run` ignores it.

| Key | | |
|---|---|---|
| `from` | string, an image | the base, in place of `ghcr.io/nautrahq/nautra` of the version that builds |

## See also

- [Agents and tools](../manuals/agents.md)
- [Services](../manuals/services.md)
- [`nautra run`](cli/run.md)
