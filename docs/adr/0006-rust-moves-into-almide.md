# ADR-0006: Every judgment is Almide; Rust only executes

Status: accepted, 2026-12-09; rewritten 2026-12-19 for the goal below, which
replaces "Nautra's own code is Almide alone".

Nautra decides what a run may do, and something has to carry the decision
out: run a guest on wasmtime, answer a Linux program's system calls, move
bytes over TLS, call the operating system. The first is judgment and belongs
in Almide, where the grants are read and tested. The second is execution, and
Rust is the right language for it: it is wasmtime's own, and none of it has a
reason to change when a rule changes.

So the goal is not that `native/` is empty. It is that **every judgment in
Nautra lives in Almide, and Rust only executes**. It is reached when:

1. `only.rs`, `basic.rs`, `journal.rs`, `tools.rs`, `outbound.rs`,
   `resolve.rs`, `lookup.rs`, `auth.rs` and `scrub.rs` are gone from
   `native/`, and so is the dead code (`window.rs`, `nt_file_sha256`).
2. No Rust handles the content of an audit record, a grant or address
   decision, a secret or `--only`, MCP, `--record` and replay, or what CGI
   means. §5 gives the words a check looks for.
3. Rust builds no wording a person reads. §5 gives the check.
4. Every Rust file left says on its second line which class below it is, and
   this ADR lists them in those classes.
5. The integration suite, `scripts/host-check.py` and
   `bench/docker-comparison/` are no worse than before.

## 1. What is judgment, and what is execution

Judgment is anything that reads a grant, a rule or a request and decides
what happens: whether a destination, a name or an address is reached; what a
header becomes; whether a call is within its budget; what a record or an
audit line says; what a tool call means; what a CGI answer means; and every
sentence a person reads, a refusal included. It is Almide's.

Execution is one of four classes, and only these stay Rust:

| Class | What it is | Why it is Rust |
|---|---|---|
| **A** wasmtime/WASI plumbing | engines, linkers, stores, limits, compiled code kept on disk, the guest's view of the host built from a request already decided | it is wasmtime's API |
| **B** the Linux kernel guest | the host side of nautra's kernel (ADR-0013): the `nautra_kernel` imports, translated code compiled and linked, the guest's memory, files, input, signals and connections as bytes | it runs inside a guest's run, per instruction block and per byte |
| **C** network, TLS and HTTP plumbing | TLS on a connection, HTTP/1.1 framed and parsed, a listener, bytes sent to an address already chosen | protocol mechanics, decided nowhere in them |
| **D** OS plumbing | process 1, files opened without following links, directories copied, pipes | system calls Almide's standard library does not make |

A class file may hold no judgment: it is handed a decision as data and
applies it. A decision it needs while a guest runs is asked of Almide (§4).

## 2. Every Rust file, by class

Lines are `main` at fc23b08, 8,611 in all. A "mixed" file is listed under its
main class, with the judgment still in it and the step (§6) that takes it out.

| File | Lines | Class | Judgment still in it, and where it goes | Step |
|---|---|---|---|---|
| `engine.rs` | 1,038 | A | `NetRule`, `Range`, `net_rules`, `open_network`, the listen and UDP notices: `src/reach.almd` and the `socket` policy; refusal and ending wording: `src/host.almd`. `nt_run` itself goes at 6a; the kernel's externs stay | 6a, 6b, 7 |
| `compiled.rs` | 304 | A | one error's wording | 7 |
| `ports.rs` | 254 | A | none; replaced by wasmhost's `BindAt` | 6b |
| `invoke.rs` | 455 | A | a tool's run, the finish checks, wording: `src/host.almd` | 4 |
| `usage.rs` | 93 | A | none; wasmhost measures the same (`GuestUsage`) | 6a |
| `translated.rs` | 1,222 | B | a debugging print, two errors' wording | 7 |
| `kernel_net.rs` | 490 | B | whether a name may be opened, the audit of what the kernel refused and why: asked of Almide (§4) | 6b |
| `sealed.rs` | 229 | B | none (the AES instructions of the guest's processor) | |
| `kernel_layers.rs` | 95 | B | none | |
| `beneath.rs` | 73 | B | none | |
| `kernel_memory.rs` | 68 | B | none | |
| `kernel_input.rs` | 63 | B | none | |
| `kernel_signals.rs` | 50 | B | none | |
| `gate.rs` | 175 | C | the `Host` check, the refusals and their wording, the certificate's name, the request handed to `Outbound`: the `request` policy (§4) | 6b |
| `serve.rs` | 537 | C | a caller from elsewhere, the token, `/mcp` and `/invocations`, CGI's variables and reply, their wording: `src/serve.almd` on `http.serve_keep_alive` | 4, 5 |
| `init.rs` | 374 | D | the console lines it words: templates nt_init is handed | 7 |
| `trees.rs` | 338 | D | one error's wording | 7 |
| `pipes.rs` | 78 | D | none; its callers (`auth.rs`, `native.rs`) go | 6b |
| `native.rs` | 68 | D | none but wording; a native tool is started from Almide with `process.output_bytes` | 6b |
| `files.rs` | 47 | D | none; its callers go, and `fs.append_text_synced` and the private writes of `fs` replace it | 6b |
| `outbound.rs` | 695 | J | destinations, secrets, `--auth`, the audit: the `request` and `sent` policy in `src/host.almd` | 6b |
| `resolve.rs` | 369 | J | refused ranges and their wording: `src/reach.almd` (`net.parse_range`, `net.range_holds`, `net.canonical`, `net.lookup_host`); the send to a checked address is wasmhost's `Forward` | 6b |
| `tools.rs` | 358 | J | `tools.nautra`, budgets, checks, a tool's run: the `request` policy answers with `Answer`, a tool runs under `wasmhost.run_with`, arguments are checked by `src/jsonschema.almd` | 6b |
| `only.rs` | 226 | J | `--only`: the `request` policy | 6b |
| `lookup.rs` | 217 | J | which names are looked up, which addresses are kept: the `lookup` policy | 6b |
| `journal.rs` | 207 | J | `--record`, replay, resume: `src/journal.almd` | 6b |
| `scrub.rs` | 166 | J | a secret's value put back as its placeholder: `Forward.replace`, the values chosen in Almide | 6b |
| `auth.rs` | 109 | J | asking `nautra __auth`: the `request` policy calls `authenticator.answer` directly, and the `__auth` copy goes | 6b |
| `basic.rs` | 79 | J | a placeholder inside `Authorization: Basic`: the `request` policy, with `base64` | 6b |
| `window.rs` | 134 | dead | ADR-0010's pipe, gone with that path | 1 |

By class, before the steps: A 2,144, B 2,290, C 712, D 905, J 2,426, dead
134. About 1,900 of the J lines can move with what exists now: wasmhost
v0.1.1 (`run_with`, its `GuestPolicy` of `socket`, `lookup`, `request` and
`sent`, `Forward { addresses, headers, keep, replace }`, `Answer`,
`ReadBody`, `compiled_dir`, usage, `workdir`) and the standard library
(`net`, `base64`, `hash`, `json`, `datetime`, `fs.append_text_synced`,
the private writes of `fs`, `process.output_bytes`). The rest waits for the
kernel's path (§4).

When the steps are done, `native/` is `engine.rs` (the kernel's externs and
the imports it registers), `compiled.rs`, the B files, `gate.rs`, `init.rs`
and `trees.rs`: a little over 4,000 lines, none of them judgment.

## 3. A tool call's arguments, until step 6b

The arguments of a tool call arrive inside the engine, in the guest's HTTP
request to `tools.nautra`, and the engine cannot call Almide. They are
checked in Almide all the same: the schema when the run is prepared, and each
call's arguments by the copy of nautra that already answers how a request is
authenticated (ADR-0004 §4). That copy is started at the first call that
needs it and kept, so a call costs one exchange over a pipe, next to the run
of the tool's image that the call starts anyway.

A run on wasmhost (step 3 on) checks the arguments in its `request` policy,
with no copy. The copy goes when the last path that uses it, the kernel's,
moves at step 6b.

## 4. How judgment leaves a running guest

Some decisions are needed while a guest runs: a Linux program connects, an
HTTP request leaves a served component, a tool is called. ADR-0004 §4 found
that the engine cannot call Almide in the middle of a run, and answered with
a second copy of nautra on a pipe. Two ways remove that limit without
calling Almide from Rust.

### (a) Almide asks for the questions: start, then step

This is how `wasmhost.run_with` already works. The guest runs on threads of
its own. Each decision it needs is a question put on a channel, and the
guest's task waits. The Almide program, on its own thread, takes the next
question with `step`, answers it with its policy's functions, and gives the
answer with the next `step`. Rust never calls Almide; Almide calls Rust in a
loop. A question is asked where a decision is needed and nowhere else: at a
socket use, a name lookup, the start of a request, the end of a response,
never for each byte. The bytes stay in Rust, and the answer says what to do
with them (`Forward { addresses, headers, replace }`).

Extended to everything Nautra runs:

- **The kernel** runs on wasmhost, with its `nautra_kernel` imports. Its
  host functions stay Nautra's own Rust (class B), registered with wasmhost
  as a set of imports. `net_open` asks Almide whether the name and port may
  be opened; `net_refused` tells Almide what the kernel refused, and Almide
  writes the audit. `gate.rs` still ends TLS with a certificate made for the
  connection's name and reads HTTP/1.1, and hands each request to wasmhost's
  outgoing path, so it is asked of the same `request` policy as a
  component's `wasi:http` request: grants, `--only`, secrets, `--auth`,
  tools, the record and the audit are one Almide function for both. The
  `Host` check and every refusal's status and words are that function's
  answer.
- **Serving** is Almide's `http.serve_keep_alive`, whose handlers run on up
  to 64 threads at once. A handler builds CGI's variables or reads `/mcp`,
  calls wasmhost (`invoke_with` for `[invoke]`, `handle` for a `wasi:http`
  component), and answers the questions of that request's guest on its own
  thread. Who may call, the token and CGI's reply are Almide around that call.

wasmhost, which is almide/wasmhost and ours to extend, gains:

- **W1 `invoke_with(guest, call, policy)`**: a prepared guest's run, from
  the pooling allocator, with the network its policy decides.
- **W2 a served `wasi:http` handler**: `prepare_handler(wasm, command,
  slots)` and `handle(handler, request, policy) -> GuestResponse`, an
  instance per request for 0.2 and a shared one for 0.3, the deadline per
  request, a stop that lets requests in flight end.
- **W3 imports from the program's native code**: a set of host functions a
  program's own Rust registers by name, with the engine settings it needs
  (memory64, the kernel's precompiled code), state kept in the store, and
  two calls for that Rust to make during a run: `ask(kind, bytes)`, a
  question the policy answers (a new `other` function of `GuestPolicy`), and
  `send(request)`, the outgoing path `wasi:http` takes. `GuestCommand`
  names the set a guest is linked with.

### (b) Almide decides everything before the run, and Rust applies a table

Before the guest starts, Almide would compute a finished table: the
destinations allowed and their addresses, already resolved; header rewrites
as byte substitutions; budgets as counters; audit lines as templates with
holes. Rust would apply it and never ask.

Its appeal is speed: nothing crosses a thread while the guest runs. It fails
the goal for four reasons:

- **Some answers depend on the request.** `--auth` signs each request over
  its own date, path and body (ADR-0004 §2); a tool call runs another image
  and checks its arguments; a record writes each exchange and a replay
  answers from it. None of these is a table. They would need (a) anyway, and
  then there are two mechanisms.
- **A table needs an interpreter.** `--only`'s paths and methods, a
  placeholder inside `Authorization: Basic`, a budget per tool: applying
  them as data is matching rules in Rust, which is the judgment the goal
  takes out, written a second time.
- **Names cannot all be resolved first.** `*` and `public` admit names no
  one knows before the run, and resolving every granted name before the
  start costs a lookup each, for names the run may never use, with answers
  that may have changed by the time they are used.
- **Wording.** An audit line or a refusal filled in by Rust from a template
  is still built by Rust.

### The choice: (a), on wasmhost, with one wasmtime

(a) is chosen. It is one mechanism for every path; it already runs Nautra's
Wasm runs in #188, where the integration suite and the 107 audit snapshots
came out the same; and its answers are data, as (b) wants, decided at the
moment the data exists.

What it costs:

- **A question is a thread hop each way**: a channel send, a wake of the
  Almide thread, the policy, a send back. It is paid once for each socket
  use, lookup, request and response, which today already cross a lock, a
  hook or a pipe (`--auth` and tool arguments cost an exchange with the
  `__auth` copy). It is not measured on its own yet: step 3 measures it with
  requests to a loopback server, and step 6b with the kernel's `wget` and
  `curl` runs, against `main`.
- **Start**: #188 measured hello 0.3 ms later on macOS arm64: 0.2 ms the
  larger binary starting, before any guest runs (`nautra version` shows it
  too), and 0.1 ms the run path. Two wasmtimes are linked then, Nautra's 49
  and wasmhost's 51. Step 2 moves Nautra to 51, so only one is linked; #188
  found the 0.2 ms stays with one wasmtime, so it is the code beside it,
  Nautra's own engine and its servers, that costs. That code is removed at
  steps 4 to 6a. The end state is held to `main`'s hello start; until then
  each step says what it adds.
- **Serving** goes through Almide's server. It is held to
  `bench/docker-comparison/` (§7). If Almide's server cannot keep up, the
  server is made faster in Almide or wasmhost serves the socket and hands
  each request to an Almide handler thread; Nautra does not keep its own.
- **W3 asks something of Almide's build**: Nautra's Rust and wasmhost's are
  compiled into one generated crate, and Nautra's has to name wasmhost's
  types. If Almide refuses one package's native code naming another's, the
  fallback is a `start`/`step` of Nautra's own for the kernel, the frames
  wasmhost uses, on the same wasmtime: about 200 lines of class A.

## 5. The checks

Each runs over every `.rs` file under `native/` and passes when it prints
nothing. `-a` is needed because `engine.rs` holds a NUL byte (the Wasm magic
number in a byte string), which makes `grep` take it for a binary file. They have no list of exceptions: a match is fixed
by moving the judgment or by rewording a comment.

**Condition 2, judgment** (case-insensitive, comments included):

```bash
grep -rniaE --include='*.rs' '\baudit|\bgrant|\bsecrets\b|placeholder|\bscrub|\bjournal|\breplay|\bresume|\bmcp\b|jsonrpc|tools\.nautra|\bcgi\b|invocations|__auth|authenticat|sigv4|"only"|only::|netrule|refused_name|refused_address|how_to_reach|not_public|from_elsewhere|bearer' native/
```

| Words | What they stand for |
|---|---|
| `audit` | the content of an `--audit` line |
| `grant`, `netrule`, `refused_name`, `refused_address`, `how_to_reach`, `not_public` | a grant or an address decided |
| `secrets`, `placeholder`, `scrub`, `"only"`, `only::` | secrets and `--only` |
| `mcp`, `jsonrpc`, `tools.nautra` | MCP |
| `journal`, `replay`, `resume` | `--record` and its replay |
| `cgi`, `invocations` | what CGI means |
| `__auth`, `authenticat`, `sigv4`, `bearer`, `from_elsewhere` | who a request is, and who may call |

On `main` it matches 17 files: the nine J files, and `engine.rs`,
`files.rs`, `gate.rs`, `invoke.rs`, `kernel_net.rs`, `ports.rs`, `serve.rs`
and `usage.rs`. It matches none of the files that stay as they are.

**Condition 3, wording**: no string literal outside a comment holds two
words.

```bash
grep -rnaE --include='*.rs' '"[^"]*[A-Za-z]{2,} [A-Za-z]{2,}[^"]*"' native/ | grep -vaE '^[^:]+:[0-9]+:\s*//'
```

On `main` it matches 178 lines in 18 files. What Rust reports
instead is a code and the error it was given (an OS or wasmtime error's own
text is data, not Nautra's wording), and Almide says it. Process 1's console
lines, written after Almide has handed over, are templates `nt_init` is
given; the certificate's name is given with the run.

**Condition 4, classes**:

```bash
for f in $(find native -name '*.rs'); do sed -n 2p "$f" | grep -qE '^//! class: [ABCD] — ' || echo "$f"; done
```

A file that still holds judgment says so on the same line, after its class:
`Judgment still here: …, (step N)`. A J file's line is
`//! class: J — judgment, moving to Almide at step N of ADR-0006`. When the
goal is reached, no line says `J` or `Judgment still here`.

## 6. Steps, one pull request each

Each keeps the integration suite and `scripts/host-check.py` passing, and
each that touches a measured path is held to §7. A Nautra step uses only a
released Almide and a tagged wasmhost; a wasmhost feature is its own pull
request in almide/wasmhost first.

| Step | What | Needs | Removes from `native/` |
|---|---|---|---|
| 0 | This ADR | | |
| 1 | Each file's class on its second line; dead code out | | `window.rs`, `nt_file_sha256` |
| 2 | Nautra's engine on wasmtime 51.0.1, the version wasmhost links, so one wasmtime is in the binary; the kernel's host code moved to 51's API. Hello start, the kernel's `echo x` and a compute guest measured before and after | the open pull requests on `engine.rs`, `translated.rs` and `compiled.rs` merged or closed | none (the second wasmtime) |
| 3 | Every Wasm run that ends but a kernel run, on wasmhost: #188 and its `--audit` and `-w` routing (branch `run-on-wasmhost-audit-wip`). `nt_run` then serves only the kernel, `nautra_kernel` modules, and the servers | wasmhost v0.2.0 (a run that ends driven on a runtime of its own, almide/wasmhost#8); an Almide release with almide/almide#5557, for the documentation's playground build | none |
| 4 | `[invoke]` on `http.serve_keep_alive` and `wasmhost.invoke_with`; CGI's variables and reply, the token and the checks in `src/serve.almd`. A run's questions are taken in a loop of `src/host.almd`'s own (`wasmhost.step`), since a handler may reach no `var` a policy's closures keep (Almide's E008). A Linux image behind `[invoke]` is run captured by `nt_run_captured` until 6a | W1; a run stepped by the program (almide/wasmhost#9) and one run per core (almide/wasmhost#10), in a tag after v0.2.0 | `invoke.rs`; `/invocations` out of `serve.rs` |
| 5 | A `wasi:http` component served with `-p` on wasmhost's own server (`serve_handler`), each question of its network answered by the program; tools published as `/mcp` on the same server as `[invoke]`; a caller from elsewhere decided in Almide | W2, and wasmhost serving the socket (almide/wasmhost#15), in v0.3.0 | `serve.rs`. `ports.rs`, `lookup.rs` and `engine.rs`'s component linker and `wasi:sockets` setup stay: a tool that a Linux image's run calls is a component the native engine runs (`tools.rs`), until 6b |
| 6a | A Linux image's run, and a module that imports `nautra_kernel`, on wasmhost with the kernel's imports registered; `gate.rs` still hands requests to `Outbound` | W3 | `nt_run`, `nt_run_captured` and the run core of `engine.rs` (`NetRule` and `Range` stay for `Outbound` until 6b), `usage.rs` |
| 6b | The kernel's network asks Almide: `net_open` and `net_refused` are questions, `gate.rs` sends each request through wasmhost's outgoing path to the `request` policy. `nautra __auth` and its pipe go from `src/` | W3's `ask` and `send` | `outbound.rs`, `only.rs`, `basic.rs`, `scrub.rs`, `resolve.rs`, `journal.rs`, `tools.rs`, `auth.rs`, `native.rs`, `pipes.rs`, `files.rs`, `ports.rs`, `lookup.rs`; `NetRule` and `Range` from `engine.rs`, and its component linker and `wasi:sockets` setup (`open_network`, the listen and UDP notices) |
| 7 | Wording out of Rust: codes in place of sentences, process 1's lines as templates, the debugging print in `translated.rs` gone. The three checks of §5 print nothing, no header says `Judgment still here`, and this ADR's status says done | | none |

Steps 4 and 5 may be taken in either order, and so may 6a and the pair 4–5.
Each removal happens in the step where its last caller goes, never before.

## 7. Speed is kept, and measured at each step

A step whose numbers are worse is not merged. Its Almide or wasmhost side is
improved until they are not.

- **Step 2 and 3**: a run's start (hello, `nautra version`) and a guest's
  computing speed, against `main`, on the same machine; for step 3 also a
  request to a loopback server through the `request` policy.
- **Steps 4 and 5**: `bench/docker-comparison/`, echo and the 64 KiB hash,
  with and without a deadline, on the same machines as its results. Requests
  a second and p50/p99 latency are no worse.
- **Steps 6a and 6b**: ADR-0013 §10's five commands on `python:3.13-alpine`,
  first and later runs, and the network commands of `kernel/check/`.
- **All**: `scripts/host-check.py`'s walls hold for both binaries.

## 8. What does not change

- What a run may do is decided by the same rules, and written by the same
  audit (`schemas/audit.v1.json`). This moves where the rules are written,
  not what they say; the integration suite is the same before and after
  each step.
- Porta's sandbox is a dependency with its own native code, and stays one.
- Rust stays Rust where it executes. Nothing in classes A to D is moved into
  Almide for its own sake; the standard library or wasmhost takes a piece
  only when that removes a copy (`usage.rs`, `ports.rs`, the send in
  `resolve.rs`).

## Not decided yet

- A 0.3 component's shared instance serves requests from several handler
  threads at once, and its questions are not one request's. They may be
  answered by one Almide thread kept for that instance, or by whichever
  handler is waiting; `--only`'s counts are per service either way.
- ADR-0015's record of a Linux run (open in #158 and #160), if it lands with
  Rust that writes the record, falls under §5's check: its bytes may stay
  Rust, its meaning moves.
- Whether `init.rs` (class D) moves into a Linux module of Almide's standard
  library is Almide's to decide; it is not needed for this goal.
