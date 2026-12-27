# nautra build

Package a `.wasm` file as an image.

## Usage

```text
Usage: nautra build [-q] [-t NAME]… [-f Nautrafile] [PATH]
       nautra build --platform linux/ARCH [-q] [-t NAME]… [nautra.toml]

Packages one .wasm file as an image in the local store, and prints each
name with the image's digest.

  PATH                a directory holding a Nautrafile (default: .), or a .wasm file
  -t, --tag NAME      a name for the image, [REGISTRY/]NAME[:TAG]; may be given again
  -f, --file FILE     the Nautrafile, when it is not PATH/Nautrafile
  -q, --quiet         print the image's digest and nothing else
  --platform linux/ARCH
                      build the Linux image that runs a nautra.toml where only
                      containers are taken: the nautra image of this version
                      (or [build] from) with the file and the .wasm files
                      beside it under /app, started as `run -f`

--no-cache, --pull, --rm and --platform wasi/wasm are accepted and change
nothing: there is no cache, no base image, and one platform.

A Nautrafile is TOML: wasm = "app.wasm", description = "…", [run] args and
[run.env], and [wants] mounts, net, env: what a run needs to be granted,
which is shown and never applied. With SOURCE_DATE_EPOCH set, the same
inputs build the same digest.
```

## Description

`build` packages a binary that already exists. It compiles nothing and runs
no steps. The image goes into the local store under each `-t` name; without
one it is stored with no name and only its digest is printed.

## Examples

From a directory with a [Nautrafile](../nautrafile.md):

```text
$ nautra build -t upper:v1 .
upper:v1  sha256:1c3ac94c0743ccd08b2be77d3bf610cab3e1c9abc8a4eca0729e45db3941557e
```

Straight from a file, under two names:

```bash
nautra build -t hello:v1 -t ghcr.io/you/hello:v1 hello.wasm
```

The same digest every time:

```bash
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) nautra build -t app:v1 .
```

## An image for a platform that takes containers

Cloud Run, Cloudflare Containers and other platforms that take a Linux
container image run nautra as the container's one process. With
`--platform linux/amd64` or `linux/arm64`, `build` makes that image from a
[`nautra.toml`](../nautra-toml.md), with no Dockerfile and no Docker
([ADR-0014](../../adr/0014-an-image-for-a-platform.md)):

```text
$ nautra build --platform linux/amd64 -t registry.example.com/app:v1 nautra.toml
pulling ghcr.io/nautrahq/nautra:0.10.0
registry.example.com/app:v1  sha256:…
$ nautra push registry.example.com/app:v1
```

The image is the nautra image of the version that builds it, for that
architecture, with one layer added: the `nautra.toml` and every `.wasm` file
it names, under `/app`, as they are laid out beside it. Its command is
`run -f /app/nautra.toml`; its entry point, user and environment are the
nautra image's. `[build] from` in the `nautra.toml` names another base, such
as one pinned by digest.

The grants are the `nautra.toml`'s and nothing else. A file that names what
only the machine running it has is refused: a mount, an audit record, a tool
that is a native command or another composition, or an image named by its
registry. The files are owned by root, readable by all, and dated
`SOURCE_DATE_EPOCH` or the Unix epoch, so the same inputs build the same
digest.

The registry's login is the one `nautra login` stored, used by `nautra push`.

## See also

[Images](../../manuals/images.md) · [Nautrafile](../nautrafile.md)
