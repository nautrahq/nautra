# Nautrafile reference

A Nautrafile describes one image: which `.wasm` binary to package, and what
to say about it. It is [TOML](https://toml.io). `nautra build` reads it.

```toml
wasm = "app.wasm"
description = "Uppercases /data/in.txt into /data/out.txt"

[run]
args = ["/data/in.txt", "/data/out.txt"]

[run.env]
LOG_LEVEL = "info"

[wants]
mounts = ["/data"]
net = ["api.example.com:443"]
env = ["API_TOKEN"]
```

A Nautrafile is not a build script. It has no steps, no base image and no
instructions that run: the binary is compiled before `nautra build` is
called.

A key nautra does not know is an error, at every level, so a typo cannot
silently drop a setting.

## Where it is found

| | |
|---|---|
| `nautra build .` | `./Nautrafile` |
| `nautra build DIR` | `DIR/Nautrafile` |
| `nautra build -f FILE` | `FILE` |
| `nautra build app.wasm` | none: the file is packaged with no description |

## Top level

### `wasm`

Required. The path of the binary, relative to the Nautrafile unless it is
absolute. A core module (WASI preview 1) or a component (WASI 0.2 or 0.3).

```toml
wasm = "target/wasm32-wasip2/release/app.wasm"
```

### `description`

Optional. One line for whoever inspects the image. It is stored as the
standard annotation `org.opencontainers.image.description` and shown as
`about` by `nautra inspect`.

## `[run]`

How the workload is started when the `run` line does not say.

### `args`

A list of strings: the workload's arguments when the `run` line gives none.
Arguments on the `run` line replace all of them.

```toml
[run]
args = ["serve", "--verbose"]
```

```bash
nautra run app:v1                # serve --verbose
nautra run app:v1 check          # check
```

### `[run.env]`

A table of strings: variables the workload starts with. A `-e` of the same
name on the `run` line replaces one.

```toml
[run.env]
LOG_LEVEL = "info"
TZ = "UTC"
```

These are in the image for anyone who pulls it to read. Do not put a key
here.

### `workdir`

The directory the workload starts in when the `run` line has no `-w`, an
absolute path in the workload. It opens nothing: the run still has to mount
a directory it is under, and is refused if it does not. `-w` on the `run`
line is used before it.

```toml
[run]
workdir = "/workspace"
```

```bash
nautra run -v ./ws:/workspace app:v1                # starts in /workspace
nautra run -v ./ws:/workspace -w /workspace/sub app:v1
```

## `[wants]`

What the image's author says a run needs to be granted. It is a statement,
not a permission: nautra shows it on `inspect`, and on a `run` that does not
grant it, and never opens anything because an image asked.

### `mounts`

A list of absolute guest paths the workload expects to find.

```toml
mounts = ["/data", "/etc/app"]
```

Shown as `-v <dir>:/data`.

### `net`

A list of destinations, written as `--allow-net` takes them.

```toml
net = ["api.example.com:443", "*:53"]
```

Shown as `--allow-net api.example.com:443`.

### `env`

A list of variable names the workload expects.

```toml
env = ["API_TOKEN", "REGION"]
```

Shown as `-e API_TOKEN`. A name the image itself sets in `[run.env]` is not
asked for.

### `ports`

A list of the ports the workload has, each a number: the ports it listens
on itself. Where on a machine one is published is the run's to say.

```toml
ports = ["6379"]
```

Shown as `-p 6379:6379`. An HTTP service needs none written: its port is 80,
and nautra says so when it is run without a `-p`.

## What the image holds

The build writes an OCI image manifest with one layer, the binary
(`application/wasm`), and a config (`application/vnd.wasm.config.v0+json`)
that says whether it is a module or a component. `[run]` and `[wants]`
travel in one manifest annotation, `dev.nautra.config`.

With `SOURCE_DATE_EPOCH` set to a number of seconds, that moment is recorded
as the image's creation time in place of now, and the same inputs build the
same digest.

## See also

- [Images](../manuals/images.md)
- [`nautra build`](cli/build.md)
