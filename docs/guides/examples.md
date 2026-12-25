# Examples

Programs to run under nautra, in Go and Rust, each with the run line that
gives it what it needs and what happens when the line gives less. They are
in the repository under
[`examples/`](https://github.com/nautrahq/nautra/tree/main/examples), and the
integration suite runs them on each change. `rails` has a workflow of its
own, for when it changes.

| Example | Language | Shows |
|---|---|---|
| [reach](../../examples/rust/reach/README.md) | Rust | what a run can reach, one grant at a time, and the record of what was refused |
| [wordfreq](../../examples/go/wordfreq/README.md) | Go | a filter: stdin with `-i`, and nothing else |
| [thumbnail](../../examples/go/thumbnail/README.md) | Go | a file converter that sees one directory to read and one to write |
| [kv](../../examples/rust/kv/README.md) | Rust | an embedded database in one mounted directory, read-only for a run that only reads |
| [sql](../../examples/rust/sql/README.md) | Rust | SQL over the CSV files of one directory |
| [sqlite](../../examples/rust/sqlite/README.md) | Rust over C | SQLite itself: one database file, which the host's `sqlite3` reads too |
| [duckdb](../../examples/rust/duckdb/README.md) | Rust over C++ | DuckDB itself: SQL over files and a database, where a container would run a server |
| [notes-api](../../examples/rust/notes-api/README.md) | Rust | an HTTP service with `-p` that keeps its state in one directory |
| [kv-server](../../examples/rust/kv-server/README.md) | Rust | a server that listens itself on a port published with `-p`, and speaks the Redis protocol |
| [mcp-tools](../../examples/go/mcp-tools/README.md) | Go | three tools published as an MCP server, each with grants of its own |
| [agent](../../examples/agent/nautra.toml) | Almide | an agent whose model key it never holds, with two tools |
| [rails](../../examples/rails/README.md) | Ruby | a Rails application in an ordinary Linux image, run with `--linux` |
| [platforms](../../examples/platforms/README.md) | Dockerfile | what goes in a container for a platform that hosts agents |

## Try one

`reach` says what it can reach. With nothing granted, nothing is there:

```text
$ nautra run target/wasm/rust/reach.wasm
environment          empty
/                    refused (No such file or directory (os error 44))
/etc/passwd          refused (No such file or directory (os error 44))
example.com:80       refused (Permission denied (os error 2))
```

Each grant turns one line around, and only that one:

```text
$ nautra run -e GREETING=hello -v ./examples/rust/sql/data:/data:ro --allow-net example.com:80 \
    target/wasm/rust/reach.wasm /data /etc/passwd example.com:80 example.org:80
environment          GREETING
/data                a directory, read-only: tides.csv
/etc/passwd          refused (No such file or directory (os error 44))
example.com:80       connected to [2606:4700:10::ac42:93f3]:80: HTTP/1.1 200 OK
example.org:80       refused (Permission denied (os error 2))
```

## Building them

From a checkout of the repository:

```bash
bash scripts/build-examples.sh go rust     # to target/wasm/go and target/wasm/rust
```

| Language | Needs | Builds |
|---|---|---|
| Go | Go 1.21 or newer | WASI preview 1 modules |
| Rust | cargo, and `rustup target add wasm32-wasip2` | WASI 0.2 components |
| Rust over C or C++ (`sqlite`, `duckdb`) | besides, an unpacked [wasi-sdk](https://github.com/WebAssembly/wasi-sdk/releases) named by `WASI_SDK_PATH` | WASI 0.2 components |

Each example also builds on its own with the one command its README gives.
`export WASI_SDK_PATH="$(bash scripts/install-wasi-sdk.sh)"` fetches the
wasi-sdk release the two were built with; without `WASI_SDK_PATH` they are
left out.

## A database without a server

A database server as it ships is a Linux program, not a Wasm workload. A
database that is a library is a Wasm workload: it is part of the program, and
its data is a directory on the run line.

- [kv](../../examples/rust/kv/README.md) uses
  [redb](https://www.redb.org), a transactional key-value store.
- [sql](../../examples/rust/sql/README.md) uses
  [GlueSQL](https://gluesql.org) over CSV files.
- [sqlite](../../examples/rust/sqlite/README.md) is
  [SQLite](https://sqlite.org) itself. The file it writes is the one
  `sqlite3` opens on the host.
- [duckdb](../../examples/rust/duckdb/README.md) is
  [DuckDB](https://duckdb.org) itself: SQL straight over CSV, Parquet and
  JSON files, a database file, and answers written out as files.

The first two are Rust all the way down and build with cargo alone. SQLite
is C and DuckDB is C++: they build for WASI with
[wasi-sdk](https://github.com/WebAssembly/wasi-sdk/releases).

A run that only reads is given the directory read-only, and then it cannot
change the data whatever it is asked to do:

```text
$ nautra run -v ./my-data:/data:ro sqlite.wasm /data/tides.db 'DELETE FROM tides'
sqlite: attempt to write a readonly database

$ nautra run -v ./my-data:/data:ro duckdb.wasm /data/tides.duckdb 'DELETE FROM tides'
duckdb: Invalid Input Error: Cannot execute statement of type "EXECUTE" on database "tides" which is attached in read-only mode!
```

Two things are different from a database in a container, and each
example's README says how it deals with them:

- **WASI has no file locks.** SQLite built for WASI locks with a directory
  beside the database. DuckDB is given no lock at all, so its example takes
  one the same way itself. Runs take turns; a program on the host that locks
  the usual way is not kept out.
- **A binary is compiled the first time it starts.** DuckDB is 43 MB and
  its first query takes about 6 s, nearly all of it that compilation; nautra
  keeps the compiled code, and every query after that takes about 0.2 s.
  SQLite's take 0.13 s and then 0.01 s.

## See also

- [Building a workload](workloads.md): what to build, and what a program can
  expect once it runs
- [Grants](../manuals/grants.md): everything a run line can give
