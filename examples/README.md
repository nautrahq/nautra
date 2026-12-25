# Examples

Programs to run under nautra, in the languages people write them in. Each
has a README that says how to build it, the run line that gives it what it
needs, and what happens when the line gives less. Everything quoted in those
READMEs was run, and the integration suite runs each example again on every
change. `rails` has a workflow of its own, for when it changes.

## By what they show

| Example | Language | Shows |
|---|---|---|
| [reach](rust/reach/) | Rust | what a run can reach, one grant at a time, and the record of what was refused |
| [wordfreq](go/wordfreq/) | Go | a filter: stdin with `-i`, and nothing else |
| [thumbnail](go/thumbnail/) | Go | a file converter that sees one directory to read and one to write |
| [kv](rust/kv/) | Rust | an embedded database in one mounted directory, read-only for a run that only reads |
| [sql](rust/sql/) | Rust | SQL over the CSV files of one directory |
| [sqlite](rust/sqlite/) | Rust over C | SQLite itself: one database file, which the host's `sqlite3` reads too |
| [duckdb](rust/duckdb/) | Rust over C++ | DuckDB itself: SQL over files and a database, where a container would run a server |
| [notes-api](rust/notes-api/) | Rust | an HTTP service with `-p` that keeps its state in one directory |
| [kv-server](rust/kv-server/) | Rust | a server that listens itself on a port published with `-p`, and speaks the Redis protocol |
| [mcp-tools](go/mcp-tools/) | Go | three tools published as an MCP server, each with grants of its own |
| [agent](agent/) | Almide | an agent whose model key it never holds, with two tools |
| [rails](rails/) | Ruby | a Rails application in an ordinary Linux image, run with `--linux` |
| [platforms](platforms/) | Dockerfile | what goes in a container for a platform that hosts agents |

Start with `reach`: it is the whole idea in one screen.

## Building

```bash
bash scripts/build-examples.sh go rust     # to target/wasm/go and target/wasm/rust
```

| Language | Needs | Builds |
|---|---|---|
| Go | Go 1.21 or newer | WASI preview 1 modules (`GOOS=wasip1 GOARCH=wasm`) |
| Rust | cargo, and `rustup target add wasm32-wasip2` | WASI 0.2 components |
| Rust over C or C++ (`sqlite`, `duckdb`) | besides, an unpacked [wasi-sdk](https://github.com/WebAssembly/wasi-sdk/releases) named by `WASI_SDK_PATH` | WASI 0.2 components |

`export WASI_SDK_PATH="$(bash scripts/install-wasi-sdk.sh)"` fetches the
pinned release and names it. Without `WASI_SDK_PATH` the two examples that
need it are left out, and the script says so. `duckdb` is about 17 minutes
of CPU time the first time.

Each example also builds on its own, with the one command its README gives,
and has a `Nautrafile` to package it as an image:

```bash
nautra build -t reach examples/rust/reach
nautra run reach
```

## The guests the test suite runs

The other directories here (`hello`, `env`, `files`, `fetch`, `web`,
`tools` and the rest) are small guests written in
[Almide](https://github.com/almide/almide), each exercising one thing. The
[quickstart](../docs/get-started/quickstart.md) uses them, and so does
`scripts/integration.py`.

```bash
bash scripts/build-examples.sh             # to target/wasm
```

## Adding one

An example is a directory under its language with the source, a README and
a `Nautrafile`. `scripts/build-examples.sh` builds every directory under
`examples/go` that has a `go.mod` and every one under `examples/rust` that
has a `Cargo.toml`, and `scripts/integration.py` holds what each is expected
to print. A crate that compiles C or C++ says `wasi-sdk = true` under
`[package.metadata.example]` in its `Cargo.toml`, and is then built only
with a wasi-sdk.
