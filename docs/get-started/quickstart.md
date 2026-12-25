# Quick start

Ten minutes: run a workload, grant it things one at a time, package it as an
image, run a service in the background, and publish an image.

## The first line

Once [nautra is installed](install.md), one line runs a workload published
with each release:

```text
$ nautra run ghcr.io/nautrahq/hello tide
pulling ghcr.io/nautrahq/hello:latest
hello, tide
```

It is pulled once, checked against its digest, and kept: the next run does
not fetch it again. The same image as `docker run` would take it; nothing
about the line is nautra's own.

## Before you go on

The rest of this guide uses the example guests in the repository:

```bash
git clone https://github.com/nautrahq/nautra && cd nautra
bash scripts/install-almide.sh        # the compiler the examples are written for
bash scripts/build-examples.sh        # builds them to target/wasm
cd target/wasm
```

Any other `.wasm` file works the same way. To build one from Go or Rust, see
[Building a workload](../guides/workloads.md).

## 1. Run a workload

```text
$ nautra run hello.wasm tide
hello, tide
```

Options for nautra come before the file. Everything after it belongs to the
workload: here, the argument `tide`. The workload's exit code is nautra's.

## 2. See that it starts with nothing

```text
$ nautra run env.wasm
(no environment)

$ nautra run files.wasm /data/in.txt /data/out.txt
Error: fs.read_text("/data/in.txt"): Bad file descriptor (os error 9)

$ nautra run fetch.wasm https://example.com/
Error: http request to "https://example.com/" failed (HTTP-request-denied)
```

No variable of yours is in its environment. There is no `/data`, and no
other directory either. No request leaves the machine. None of this was
switched off: it was never there.

## 3. Grant it things

Each option opens one thing.

An environment variable, set or copied from yours:

```text
$ nautra run -e GREETING=hi -e HOME env.wasm
GREETING=hi
HOME=/Users/you
```

A directory, where the workload is to see it:

```text
$ mkdir data && echo tide > data/in.txt
$ nautra run -v ./data:/data files.wasm /data/in.txt /data/out.txt
copied 5 characters from /data/in.txt to /data/out.txt

$ cat data/out.txt
TIDE
```

The same directory, for reading only:

```text
$ nautra run -v ./data:/data:ro files.wasm /data/in.txt /data/out.txt
Error: fs.write_text("/data/out.txt"): Operation not permitted (os error 1)
```

One network destination:

```text
$ nautra run --allow-net example.com:443 fetch.wasm https://example.com/
200 577 characters
```

The whole list is in [Grants](../manuals/grants.md).

## 4. Package it as an image

An image is a `.wasm` binary and a description. Write the description in a
file named `Nautrafile`:

```toml
wasm = "files.wasm"
description = "Uppercases /data/in.txt into /data/out.txt"

[run]
args = ["/data/in.txt", "/data/out.txt"]

[wants]
mounts = ["/data"]
```

```text
$ nautra build -t upper:v1 .
upper:v1  sha256:1c3ac94c0743ccd08b2be77d3bf610cab3e1c9abc8a4eca0729e45db3941557e

$ nautra images
NAME      DIGEST        KIND    SIZE     CREATED
upper:v1  1c3ac94c0743  module  20.6 kB  2026-12-09T09:41:38Z
```

`[wants]` is what the image's author says a run needs. Nautra shows it and
never applies it:

```text
$ nautra run upper:v1
nautra: this image asks for grants this run does not give: -v <dir>:/data
Error: fs.read_text("/data/in.txt"): Bad file descriptor (os error 9)

$ nautra run -v ./data:/data upper:v1
copied 5 characters from /data/in.txt to /data/out.txt
```

`nautra inspect upper:v1` says what an image is and what it can reach,
without running it. More in [Images](../manuals/images.md).

## 5. Run a service in the background

A component that exports an HTTP handler is a service. `-p` says where it
listens, and `-d` runs it in the background:

```text
$ nautra run -d --name web -p 8080:80 web.wasm
5398289e5ec8

$ curl http://127.0.0.1:8080/tide/pool
GET /tide/pool from a wasm component

$ nautra ps
ID            NAME  IMAGE     STATUS   PORT            STARTED
5398289e5ec8  web   web.wasm  running  127.0.0.1:8080  2026-12-09T09:41:38Z

$ nautra logs web
nautra: serving on http://127.0.0.1:8080

$ nautra stop web
web

$ nautra rm web
web
```

`-p 8080:80` is port 8080 of this machine, and this machine only; 80 is the
service's own port, the port of HTTP. `-p 0.0.0.0:8080:80` is how a service
is reached from elsewhere. More in [Services](../manuals/services.md) and
[Background runs](../manuals/background-runs.md).

## 6. Publish it

An image is published under a name that starts with its registry:

```text
$ nautra tag upper:v1 ghcr.io/you/upper:v1
$ echo "$GITHUB_TOKEN" | nautra login -u you --password-stdin ghcr.io
Login Succeeded

$ nautra push ghcr.io/you/upper:v1
```

Anyone who may read it runs it by that name, and it is pulled on first use:

```text
$ nautra run -v ./data:/data ghcr.io/you/upper:v1
```

A name without a registry, such as `upper:v1`, is local and is never sent
anywhere. More in [Registries](../manuals/registries.md).

## Next

- [Coming from Docker](../guides/coming-from-docker.md)
- [Building a workload](../guides/workloads.md) in your own language
- The [command line reference](../reference/cli/README.md)
