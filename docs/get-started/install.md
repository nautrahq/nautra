# Install

Nautra is one binary. There is no daemon to start, no service to enable and
nothing to run as root.

| Platform | Released as |
|---|---|
| Linux x86-64 | `nautra-linux-x86_64.tar.gz`, linked statically |
| Linux arm64 | `nautra-linux-aarch64.tar.gz`, linked statically |
| macOS arm64 (Apple silicon) | `nautra-macos-aarch64.tar.gz` |
| any of the above, in a container | `ghcr.io/nautrahq/nautra:X.Y.Z` (linux/amd64, linux/arm64) |

macOS on Intel and Windows have no release. On macOS on Intel, build from
source.

## With the install script

```bash
curl -fsSL https://raw.githubusercontent.com/nautrahq/nautra/main/scripts/install.sh | sh -s -- 0.10.0
```

The script downloads the archive for this machine from the
[release](https://github.com/nautrahq/nautra/releases) that is named, checks it
against the release's checksum list, and puts `nautra` in `~/.local/bin`.
Set `NAUTRA_INSTALL_DIR` to put it somewhere else:

```bash
curl -fsSL https://raw.githubusercontent.com/nautrahq/nautra/main/scripts/install.sh | sudo NAUTRA_INSTALL_DIR=/usr/local/bin sh -s -- 0.10.0
```

Without a version the script installs the release marked *latest*. Releases
are published as prereleases and one is marked latest by hand, so until that
has happened the script says so and asks for a version.

## By hand

Download the archive for your platform and `nautra-checksums.sha256` from the
[releases page](https://github.com/nautrahq/nautra/releases), then:

```bash
sha256sum -c --ignore-missing nautra-checksums.sha256   # on macOS: shasum -a 256 -c --ignore-missing nautra-checksums.sha256
tar -xzf nautra-linux-x86_64.tar.gz
install nautra-linux-x86_64/nautra ~/.local/bin/nautra
nautra version
```

The Linux binaries are linked statically and need nothing of the system they
run on: no libc, no root, no capabilities, no KVM.

## As a container image

The same binary is in an image, for a platform that wants a container:

```bash
docker run --rm -v "$PWD:/w:ro" ghcr.io/nautrahq/nautra:0.10.0 run /w/hello.wasm
```

The image holds the binary and certificates. There is no shell in it, so a
Dockerfile that starts from it adds files with `COPY`; one that needs more
starts from its own base and copies the binary out:

```dockerfile
COPY --from=ghcr.io/nautrahq/nautra:0.10.0 /usr/local/bin/nautra /usr/local/bin/nautra
```

There is no `latest` tag: name the version you mean.

## From source

You need Rust 1.97 or newer and Python 3.

```bash
git clone https://github.com/nautrahq/nautra && cd nautra
bash scripts/install-almide.sh                       # the pinned Almide compiler
.tools/almide/almide build src/main.almd -o target/nautra
bash scripts/build-examples.sh                       # example guests, to target/wasm
target/nautra run target/wasm/hello.wasm tide        # hello, tide
```

## What nautra keeps, and where

Everything nautra stores is under one directory, `~/.nautra` unless
`NAUTRA_HOME` names another:

| | |
|---|---|
| `store/` | images, as an OCI image layout |
| `runs/` | one directory per background run: what was started, its log |
| `auth.json` | registry logins, readable by you alone |

See [Environment variables and files](../reference/environment.md).

## Uninstall

Remove the binary and, if you want the images and logs gone too, the
directory:

```bash
rm ~/.local/bin/nautra
rm -r ~/.nautra
```

## Next

[Quick start](quickstart.md)
