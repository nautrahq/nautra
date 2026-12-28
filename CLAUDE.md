# Nautra

A container engine for WebAssembly: build, ship and run `.wasm` workloads with
exactly the grants the `run` line names. Almide 0.72 (0.72.0-rc6, dialect epoch
21) for everything that decides, and for a Wasm run that ends, which
Almide's `wasmhost` package runs; Rust (wasmtime) for a run that serves and a
Linux image's run, until ADR-0006 moves them.
Design decisions: [docs/adr/](docs/adr/) — read them before proposing a
change in direction.
ADR-0001 is the foundation; ADR-0002 is how agents run here and the order
that work is done in; ADR-0003 is hosted agent platforms and publishing
tools over MCP; ADR-0004 is requests the host authenticates (`--auth`) and
what a scheme is; ADR-0005 is the permissions an Almide artifact declares,
and how a run is compared with them; ADR-0006 is what stays Rust (execution
only: wasmtime, the Linux kernel guest, network plumbing, the OS) and the
steps that move every judgment out of `native/` into Almide; ADR-0007 is
a workload that listens itself; ADR-0009 is a guest's compiled code kept
between runs; ADR-0008 is the command line: where Docker
has a word for a thing, that word with Docker's meaning is Nautra's only
word for it.

## Layout

| | |
|---|---|
| `src/main.almd`, `help.almd` | command dispatch, one function per command |
| `src/grants.almd` | the `run` options: what a workload is given |
| `src/docker.almd` | the words of `docker run` that are not grants: the ones every run already holds to, which change nothing, and the ones refused, each with its reason |
| `src/reference.almd` | image names `[registry/]name[:tag][@digest]` |
| `src/oci.almd` | OCI wire types, with their wire names |
| `src/store.almd` | the local store, an OCI image layout |
| `src/saved.almd` | `nautra load`: the archive `docker save` writes, read once from a pipe into the store |
| `src/image.almd` | Nautrafile, building an image, what an image asks for |
| `src/registry.almd` | OCI Distribution: pull, push, authentication |
| `src/credentials.almd` | registry logins: `auth.json`, one login to a registry, written readable by its owner alone |
| `src/compose.almd` | `nautra.toml`: a workload and its tools, read into `run` options; or, with `[mcp]`, tools published with no workload; `[invoke]`, a workload run once per request, as CGI with `cgi = true` |
| `src/native.almd` | a native tool or check: nautra's grants turned into one request to Porta's sandbox (`porta_sandbox`, a dependency), and the hidden `__native` entry that applies it |
| `src/auth.almd` | `--auth`: what a scheme is — the question it is asked about a request and the answer it gives |
| `src/authenticator.almd` | the schemes there are, a grant resolved by its scheme, the answer a run that ends asks for directly, and the hidden `__auth` entry that answers the native engine |
| `src/auth_sigv4.almd` | the `sigv4` scheme: its words, the host's credentials, what is signed (the signing is the `sigv4` library, a dependency). The only file that knows AWS |
| `src/declaration.almd` | the permissions an Almide artifact declares (`almide.permissions`, ADR-0005): read, checked against the binary's imports, shown, and compared with a run's grants |
| `src/jsonschema.almd` | JSON Schema (draft 2020-12): a tool's input schema checked, and a call's arguments, every error with its JSON Pointer. Nautra's own, not the standard library's |
| `src/audit.almd` | the `--audit` record as a contract: the version every line carries, and the test that holds lines to `schemas/audit.v1.json` |
| `schemas/` | the published formats: `audit.v1.json`, the JSON Schema of an `--audit` line |
| `src/runs.almd` | background runs: the record (with the line a run is started again with), the log, signals, stop and remove |
| `src/engine.almd` | every `@extern` into the native side, and where a finished request is applied: a Wasm run that ends by `src/host.almd`; a run that serves, a Linux image's run, and a module that imports `nautra_kernel` by the native engine (`host.native_only`) |
| `src/host.almd` | a Wasm run that ends, on the `wasmhost` package (a dependency, ADR-0006 step 3): the guest's settings read from the request, and what wasmhost asks about each socket, name lookup and outgoing request — grants, published ports, secrets, `--auth`, `--only`, the tools endpoint at `tools.nautra`, call budgets, checks, the audit |
| `src/reach.almd` | where a run may connect and where a granted name may lead: address ranges, the refused ranges, what a refusal says; the `NAUTRA_TEST_RESOLVE` test hook |
| `src/journal.almd` | `--record` of a Wasm run that ends: the exchanges, replayed or resumed |
| `src/jsontext.almd` | JSON written as the records always were: keys sorted, serde_json's escapes |
| `native/engine.rs` | a run that serves, and a Linux image's run, applied to wasmtime; the guest's view of the host, built from the request |
| `native/engine/outbound.rs` | outbound `wasi:http` of a run the native engine applies: destinations, secrets, requests authenticated as the host, the audit record |
| `native/engine/resolve.rs` | the checks of `src/reach.almd` for a run the native engine applies, and the connection made to a checked address |
| `native/engine/auth.rs` | for a run the native engine applies: starts nautra once more to say how a request is authenticated, and asks it over a pipe |
| `native/engine/journal.rs` | `--record` of a Linux image's run: the exchanges, replayed or resumed |
| `native/engine/native.rs` | starts nautra once more for a native tool or check and collects its output |
| `native/engine/tools.rs` | the MCP endpoint at `tools.nautra` of a run the native engine applies; a tool call is a captured run |
| `native/engine/pack.rs` | the translated code an image carries (ADR-0016), as one file: written, and read with every name, digest and index line checked |
| `native/engine/invoke.rs` | `[invoke]` with a core module or a command component: the guest compiled and linked once at start, a fresh instance from wasmtime's pooling allocator for each request; the threads for runs with no deadline |
| `native/engine/serve.rs` | an HTTP component served on a published address (`-p`); a composition's tools served as MCP (`[mcp]`); a workload run once per request (`[invoke]`) |
| `native/engine/init.rs` | nautra as process 1 (a virtual machine's kernel starts it): waits for children, passes signals on, mounts what is missing, brings up the network, powers off at the end |
| `examples/` | guest programs in Almide, built to `target/wasm`: what the integration suite runs |
| `examples/go/`, `examples/rust/` | examples in those languages, one directory each with a README and a Nautrafile, built by `scripts/build-examples.sh go rust` to `target/wasm/<language>`; `scripts/integration.py` holds each to what its README shows. `examples/rust/sqlite` and `examples/rust/duckdb` compile C and C++ (`wasi-sdk = true` in their `Cargo.toml`): they are built only when `WASI_SDK_PATH` names a wasi-sdk, and their checks are skipped when they were not built |
| `docs/` | the documentation: `get-started/`, `guides/`, `manuals/`, `reference/` (one page per command in `reference/cli/`), and the ADRs |
| `site/` | the documentation as a site (Astro Starlight, as Almide's is), published to <https://nautra.dev/> by `.github/workflows/docs.yml`. It holds no page but the front page: `site/scripts/sync-docs.mjs` copies the pages from `docs/` at build time, turning each first line into a title and each link between `.md` files into a route |
| `scripts/install.sh` | installs a release: the archive for this machine, checked against the release's checksum list |
| `CHANGELOG.md` | what a person using nautra would notice, newest first |

## Build and verify

Native builds need rustc 1.97 or newer on PATH.

```bash
bash scripts/install-almide.sh                          # pinned compiler -> .tools/almide
.tools/almide/almide check src/main.almd
.tools/almide/almide test                               # unit tests, under a second
.tools/almide/almide build src/main.almd -o target/nautra
bash scripts/build-examples.sh
python3 scripts/integration.py target/nautra
```

The documentation site needs Node 22.23.4 or newer, and is built from
`docs/`:

```bash
cd site && npm ci && npm run build        # -> site/dist; `npm run dev` to read it while writing
```

A page is written in `docs/`, never in `site/src/content/docs/`, which the
build overwrites. It starts with a `# Title` line and links to other pages
by their `.md` files, so that it reads on GitHub as it is. A new page is
also given a place in the sidebar of `site/astro.config.mjs`.

Push and pull are checked only when a scratch registry is named:

```bash
docker run -d --name nautra-test-registry -p 127.0.0.1:5057:5000 registry:2
NAUTRA_TEST_REGISTRY=localhost:5057 python3 scripts/integration.py target/nautra
```

## Releasing

```bash
# src/help.almd VERSION and almide.toml version say X.Y.Z, on main
git tag vX.Y.Z && git push origin vX.Y.Z
```

`.github/workflows/release.yml` builds on Linux x86-64, Linux arm64 and macOS
arm64, runs the integration suite against each binary on the machine that
built it, and publishes the three archives with their checksums as a
prerelease, plus `ghcr.io/nautrahq/nautra:X.Y.Z` for linux/amd64 and
linux/arm64 (`Dockerfile`, made from the tested binaries, each run before the
push). A pull request that touches the workflow or the Dockerfile runs all of
it and publishes nothing. The released binaries are built with `--release
--target-cpu portable`, and the Linux ones with `--target linux-musl` besides:
they are linked statically, need nothing of the system, and allocate with
mimalloc (`native/engine.rs`), without which a static build runs a guest
about twice as slowly. CI builds the same way.

## Invariants

- A workload starts with nothing. A new capability is a new grant on `run`,
  never a default.
- Nothing an image says about itself opens anything. `[wants]` is displayed.
- A workload takes a connection only at an address a `-p` names, held
  exactly (a port published on every address admits any one of that
  family). A network grant never opens listening, and a published port
  never opens a way out. For an HTTP component nautra listens; any other
  workload holds the socket itself (ADR-0007).
- Where Docker has a word for a thing, that word with Docker's meaning is
  nautra's only word for it, and nautra adds words only for what Docker
  cannot say. A word never means something else here than it does there:
  it is given Docker's meaning, accepted because what it asks for holds of
  every run, or refused with the reason. Every such word that is not a
  grant lives in `src/docker.almd` (ADR-0008).
- No word reaches this machine, the networks around it or cloud metadata
  (`grants.NOT_PUBLIC`): not a granted name, not `*`, not `public`. Those
  addresses are reached only by a grant that writes them out, an address or
  a range (`0.0.0.0/0` and `::/0` included), and a refusal says which one.
  A host HTTP is opened to by `--secret` or `--auth` is a name like any
  other, with or without `--allow-net` beside it.
- A blob is checked against its digest wherever it is used: pulled, read,
  pushed, run, inspected. A blob is named by a sha256 digest and by nothing
  else (`oci.is_blob_name`); a manifest or an index that names one otherwise
  is refused. A guest's compiled code, kept between runs, is loaded only
  from a directory and a file the user alone can write, and only as
  wasmtime's own for this engine (ADR-0009, `native/engine/compiled.rs`).
- Translated code an image carries is used by runs of that image alone, and
  their kernel is given that image's layers and no other's (ADR-0016). It never
  goes into the cache images share.
- What is named is what is used: a name pinned to a digest is never a file
  (`is_file_word`), and a run's record is the record of the directory it is
  in (`runs.load`).
- Text that came from an image, a registry or a record is stripped of
  control characters and direction overrides before it is printed
  (`oci.printable`), in a refusal as well.
- An option's value is its value, whatever it is spelled like. Whatever
  takes options out of a `run` line or adds to them walks the line through
  `grants.option_groups`, never word by word.
- Nautra's own code confines Wasm only. A native command is confined by
  Porta's sandbox, which is a dependency and is changed in Porta, never
  copied here; an entry the sandbox cannot hold to its words is refused,
  never run more openly. Nothing Wasm may come to need it.
- A name without a registry is never sent anywhere.
- A stored registry login is offered to the registry it was stored for and
  to no other, is stored only after that registry took it, and is in a file
  only its owner reads. A password is never read from the command line. A
  login or a token goes to the registry and to the token service it names
  (https, or this machine), and never with a redirect or an upload that
  leaves the registry's origin (`registry.fetch`, `registry.push_blob`).
- The store's lock is moved away only by whoever first renamed the file in
  it that says whose it is (`store.clear_if_left`, `store.unlock`): looking
  at a lock and then moving it are two steps, and the lock may be another's
  by the second.
- A background run's process is told by when it began in a way that does not
  change with the reader's TZ or locale (`runs.born`).
- The store's index is changed by one nautra at a time (`store.lock`), and a
  name is given only to an image whose blobs are all there.
- A word that looks like an option and is not one is refused, never passed
  over; an option or a command of the container tools that has nothing to
  stand for here is answered with what there is instead (`grants.elsewhere`,
  `help.elsewhere`).
- The documentation says what the binary says. Each page of
  `docs/reference/cli/` opens with the usage `nautra help COMMAND` prints,
  and `scripts/integration.py` holds it to that; a change to a command
  changes its usage in `src/help.almd`, its page, and `CHANGELOG.md`.
- Tools and agents are never published beyond loopback without the file
  saying who may call: a token, or `open = true`. With neither, they are for
  callers on this machine, and a request a web page of another site had a
  browser send, or one to another name for this machine, is refused
  (`from_elsewhere` in `native/engine/serve.rs`).
- An exchange a record shows as begun and not ended is never repeated.
- A secret's real value exists only in the host process: the guest holds a
  placeholder, and no record, log or run file holds the value.
- A request to a destination granted with `--auth` is never sent
  unauthenticated. The credentials are read and used only by nautra's
  answering copy: they are not in a run's request document, and the guest
  holds nothing for them.
- No provider's word is in the engine or in the `--auth` parser. A scheme's
  meaning lives in its own file (`src/auth_*.almd`); adding one changes that
  file and the list in `authenticator.almd`, nothing else.
- Policy stays in Almide. The native side applies a finished request. A
  tool's whole run request is prepared before the workload starts; the
  engine only looks it up by name when the tool is called.
- An `--audit` line is a contract (`schemas/audit.vN.json`): within a version
  a field or a kind is only added. Taking one away or changing what it means
  raises `audit.VERSION` and adds a schema file.
- Every source file carries the header `SPDX-License-Identifier: Apache-2.0`.

## Almide notes

- A local binding named after a module (`option`, `list`, `string`) shadows
  it silently; do not name one that way.
- The command of a `process.ProcessCommand` has to be a string literal where
  it is written, or `[permissions] proc` cannot check it and the build
  stops. `proc` lists `ps` and `kill` and should stay that short: `env` or
  `sh` there would be any command.
- `[permissions]` in `almide.toml` lists exactly what the program reaches:
  Almide refuses a kind nothing uses, a group name (`IO`, `Net`) in place of
  the kinds it holds, a kind with places but no list, and a
  dependency that reaches anything without `[permissions.of.<package>]`.
  After a change that reaches something new (or stops reaching it), run
  `almide grant --dry-run` and write what it proposes; every place stays
  `"*"`.
- Every `almide.lock` entry has a `sum`; Almide refuses one without. After
  `almide update` adds or moves a dependency, `almide update --sums` writes
  any sum that is missing.
