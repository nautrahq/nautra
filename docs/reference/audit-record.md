# Audit record reference

`--audit FILE` (or `audit = "FILE"` in a `nautra.toml`) appends one line of
JSON to `FILE` for every decision at a run's boundary: a socket, a name
lookup, an HTTP request, a tool call. Refusals are recorded like admissions,
also when the run has no network grant at all. A run of an image that
declares its permissions adds one line for how the run compares with them,
and a run that ends adds one last line for how it ended and what it used.

The file is appended to, never rewritten, so several runs may share one.
Each line stands alone ([JSON Lines](https://jsonlines.org)).

It never holds a header value, a query string, a request or response body,
or a secret.

## A fixed format

The lines are a contract a host can build on. Each one says which version of
the format it is written in (`v`), and the format of each version is
[`schemas/audit.v1.json`](https://github.com/nautrahq/nautra/blob/main/schemas/audit.v1.json), a JSON Schema
(draft 2020-12). Every line nautra writes in its integration suite is checked
against it, with nautra's own validator.

Within a version, the format only grows:

- A field may be added to a kind, and a kind may be added. A reader ignores a
  field and skips a kind it does not know.
- A field is not taken away, and does not come to mean something else. A
  change of that sort is the next version, `v` 2 and `schemas/audit.v2.json`,
  and the change log marks it **Breaking**.

A reader that wants to be sure checks `v` and stops at a version it was not
written for.

## Every line

| Field | |
|---|---|
| `v` | the version of the format: `1` |
| `time` | when, in UTC: `2026-12-09T09:40:03Z` |
| `kind` | `socket`, `lookup`, `http`, `tool`, `declaration`, `run` or `workdir` |
| `decision` | `allow` or `deny`; for a `declaration`, `match`, `differs` or `unused`. A refusal of any kind is `deny` |

## `socket`

A socket operation on an address.

```json
{"v":1,"address":"127.0.0.1","decision":"deny","kind":"socket","port":8080,"time":"2026-12-09T09:40:03Z","use":"TcpConnect"}
```

| Field | |
|---|---|
| `address`, `port` | where; for `TcpAccept`, where the connection came from |
| `name` | in place of `address`, for a connection a `--linux` program made to a name that was refused before it was opened: there, the guest's kernel connects by name |
| `use` | what for: `TcpConnect`, `UdpSend`, `UdpReceive`, `TcpBind`, `UdpBind`, and for a workload that listens on a published port `TcpListen` and one `TcpAccept` for each connection it takes |
| `reason` | on a refusal that a grant written out would turn around: the range the address is in, and the grant that would reach it; under `--linux`, why the connection was refused |

Under `--linux` the program's own kernel is nautra's, and it refuses some
things before the host is asked: a name no grant answers (a `lookup` line),
and a connection or a datagram to an address that no granted name stands for
(a `socket` line with that address). A connection to a granted name on a port
no grant names, and every connection of a run with no network grant, are
refused by the host and recorded with the `name` and `port` asked for.

## `lookup`

A name the workload asked to have looked up, or an address a granted name
resolved to that was left out.

```json
{"v":1,"address":"127.0.0.1","decision":"deny","kind":"lookup","name":"localhost","reason":"localhost resolves to 127.0.0.1, in 127.0.0.0/8, which a name, * and public do not reach: grant the address itself, --allow-net 127.0.0.1:PORT, or a range that holds it, such as --allow-net 127.0.0.0/8:PORT","time":"2026-12-09T09:40:03Z"}
```

| Field | |
|---|---|
| `name` | the name, as the workload wrote it, up to 255 characters |
| `address` | on a line about one address that was left out |
| `reason` | why it was left out |

## `http`

One outbound HTTP request.

```json
{"v":1,"address":"127.0.0.1","addresses":["127.0.0.1"],"decision":"allow","host":"127.0.0.1","kind":"http","method":"GET","path":"/index.html","port":8080,"scheme":"http","secrets":[],"status":200,"time":"2026-12-09T09:40:03Z"}
```

```json
{"v":1,"decision":"deny","host":"127.0.0.1","kind":"http","method":"GET","path":"/","port":8080,"reason":"the destination is not granted","scheme":"http","secrets":[],"time":"2026-12-09T09:40:03Z"}
```

| Field | |
|---|---|
| `method`, `scheme`, `host`, `port`, `path` | the request, without its query string |
| `secrets` | the names of the secrets it carried |
| `auth` | the scheme it was authenticated with, when the destination was granted with `--auth` |
| `addresses` | what the host resolved to and was admitted, or on a refusal what was left out |
| `address` | the address that was connected to |
| `status` | the response's status, when one came |
| `reason` | on a refusal, why |
| `error` | when the request was admitted and failed: the name did not resolve, the connection broke |

## `tool`

One call to a tool, or one finish check.

```json
{"v":1,"decision":"allow","exit_code":0,"kind":"tool","name":"read_file","time":"2026-12-09T09:40:03Z"}
```

| Field | |
|---|---|
| `name` | the tool, or the check |
| `exit_code` | how the tool's run ended, when it was run |
| `reason` | on a refusal: `no such tool`, `invalid arguments`, `the run's tool calls are used up`, `the tool's calls are used up`, `refused by check NAME` |
| `check` | `finish` on the line of a finish check, whose `decision` says whether it accepted the work |

A tool's own network decisions are written to the same file as the
workload's.

## `declaration`

How a run's grants compare with the permissions its image declares, written
before the run starts. An image that declares nothing has no such line.

```json
{"v":1,"kind":"declaration","image":"declared.wasm","decision":"match","trusted":true,"almide":"0.71.0","manifest":"sha256:e5cb6b77502702db19e2d2977efdb13a664a4978becd477d5a62c8396050d9a7","wider":[],"ungranted":[],"time":"2026-12-09T11:05:32Z"}
```

| Field | |
|---|---|
| `image` | the image or file, as the run line names it |
| `decision` | `match`: the grants are what is declared. `differs`: some are wider, or something declared is not granted. `unused`: the declaration could not be used |
| `trusted` | whether the declaration was used for the comparison |
| `almide`, `manifest` | the compiler's version, and the digest of the manifest it checked the program against |
| `wider` | the grants of the run that go beyond the declaration, as the options that gave them |
| `ungranted` | what is declared and not granted, as the options that would grant it |
| `reason` | when `decision` is `unused`, why |

See [Grants](../manuals/grants.md#what-an-almide-artifact-declares).

## `run`

How a run of `nautra run` ended, and what its guest used, written when it
ends. A service (`-p`, `[invoke]`, `[mcp]`) answers many requests and has no
such line; nor has a tool's run, which is a `tool` line.

```json
{"cpu_us":471945,"decision":"allow","exit_code":124,"error":"stopped: the run passed its 500 ms deadline","image":"spin.wasm","kind":"run","memory_limit_hit":false,"memory_peak_bytes":458752,"time":"2026-12-19T05:34:30Z","timeout_hit":true,"v":1,"wall_us":510511}
```

| Field | |
|---|---|
| `decision` | `allow` when the guest started, `deny` when the engine refused to start it |
| `image` | the image or file, as the run line names it |
| `exit_code` | the code `nautra run` ends with: the guest's own, or 124 (the deadline), 125 (refused, or could not start), 134 (trapped), 137 (out of fuel); see [Exit codes](exit-codes.md) |
| `error` | why the run ended, when the guest did not choose it |
| `cpu_us` | CPU time of the thread that ran the guest, in microseconds, from when it was instantiated to its end: the guest's own code and the host functions it called on that thread. Compiling the guest is not counted, and neither is work done for it on other threads, such as file I/O handed to a pool or an outbound request in flight |
| `wall_us` | microseconds from when the engine took the run, before it compiled or loaded the guest, to the end. This is the time `--timeout` counts |
| `memory_peak_bytes` | the most linear memory the guest's memories held at once. Wasm memory does not shrink while a guest runs, so this is also what it held at the end. Tables, stacks and nautra's own memory are not in it |
| `timeout_hit` | `true` when `--timeout` stopped the run (`exit_code` 124) |
| `memory_limit_hit` | `true` when `-m` refused the guest memory it asked for. Growing memory fails for the guest, which may then stop (most do, with an error of their own) or go on with what it has |

The last five are there only when the guest started. A run refused before
that, such as a guest whose memory at the start is already over `-m`, has
`decision` `deny`, `exit_code` 125 and `error`, and no measures.

## `workdir`

A working directory refused: `-w`, or the image's own, that is not under a
mount, is not a directory there, or leads out of its mount by a link. The run
does not start, and has no `run` line.

```json
{"decision":"deny","kind":"workdir","path":"/etc","reason":"-w /etc: /etc is not under a directory the run mounts (/workspace, /tools), and a workload sees nothing else: mount one there with -v HOST_DIR:/etc, or name a directory under a mount","time":"2026-12-19T05:43:27Z","v":1}
```

| Field | |
|---|---|
| `decision` | `deny` |
| `path` | the directory, as it was asked for |
| `reason` | why, and what to write instead |

## Reading it

```bash
jq -c 'select(.v == 1 and .decision == "deny")' run.jsonl       # everything refused
jq -r 'select(.kind == "http") | "\(.status // "-") \(.method) \(.host)\(.path)"' run.jsonl
jq -r 'select(.kind == "http") | .host' run.jsonl | sort | uniq -c   # hosts, by how often
```

## See also

- [Networking](../manuals/networking.md#the-audit-record)
- [Security model](../manuals/security.md)
