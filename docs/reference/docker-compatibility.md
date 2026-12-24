# Docker compatibility

Where Docker has a word for a thing, nautra's word for it is Docker's, with
Docker's meaning ([ADR-0008](../adr/0008-dockers-words.md)). A line written
for Docker that names a WebAssembly workload does the same thing here, or is
refused with the reason. This page is what that covers in 0.5.0.

Docker is a trademark of Docker, Inc. Nautra is not affiliated with it.

## Commands

| | |
|---|---|
| Works as in Docker | `run`, `build`, `images`, `image ls`, `inspect`, `tag`, `rmi`, `pull`, `push`, `login`, `logout`, `ps`, `container ls`, `port`, `rename`, `logs`, `stop`, `kill`, `start`, `restart`, `wait`, `rm`, `system prune`, `container prune`, `image prune`, `builder prune`, `system df`, `info`, `version` |
| Refused, with what there is instead | `exec`, `attach`, `cp`, `commit`, `save`, `load`, `export`, `import`, `search`, `network`, `volume`, `top`, `stats`, `pause`, `unpause` |
| The word is Docker's, for something near it | `diff`: what a run changed in its [staged directories](../manuals/storage.md#a-directory-whose-changes-wait) |
| Not yet | `compose`, `create`, `update`, `events`, `history`, `manifest`, `context` |

## `run`

| | |
|---|---|
| Works as in Docker | `-d`, `-i`, `-t`, `-it`, `--rm`, `--name`, `-e`, `--env-file`, `-v HOST_DIR:DIR[:ro]`, `--mount type=bind,…`, `-p [ADDRESS:]PORT:PORT`, `-m`, `--pull`, `-q`, `--cidfile`, `-w` (a directory under a mount: [run](cli/run.md#description)) |
| Accepted; every run already is what they ask for | `--read-only`, `--cap-drop`, `--security-opt no-new-privileges`, `--network none`, `--init`, `--user`, `--hostname`, `--pids-limit`, `--expose`, `--platform wasi/wasm`, `--runtime io.containerd.wasmtime.v1`, `--restart no` |
| Refused, with the reason | `--privileged`, `--cap-add`, `--device`, `--gpus`, `--network host`, `--cpus`, `--memory-swap`, `--ulimit`, `--entrypoint`, `--tmpfs`, `-v NAME:DIR` (a named volume) |
| Not yet | `--restart always`, `-l`, `--health-cmd`, `--log-driver` |

## Listings and formats

`ps` and `images` print Docker's columns. `--format` takes `json`, or a Go
template over Docker's field names (`{{.Names}}`, `{{.Ports}}`, `table
{{.Repository}}\t{{.Tag}}`), and `--filter` takes Docker's keys
(`name`, `status`, `ancestor`, `exited`; `reference`). `images -q` prints
ids, and an id does wherever a name does. `inspect` takes `--format json`;
its other templates are not read yet.

## What differs on purpose

Each on the closed side:

- **A port is published on this machine only** unless an address is
  written: `-p 8080:80` is `127.0.0.1:8080`, `-p 0.0.0.0:8080:80` is every
  interface. Docker's default is every interface.
- **`-p PORT` alone is refused.** Docker picks a port of the machine for
  it; nautra picks none.
- **A name without a registry is local**, and is never sent anywhere.
  Docker's default registry is Docker Hub.
- **A password is not taken from the command line**: `login -p` is
  refused; `--password-stdin` is the way.

## What is nautra's own

Words Docker has no word for: `--allow-net`, `--secret`, `--auth`, `--only`,
`--audit`, `--record`, `replay`, `--resume`, `--fuel`, `--timeout`,
`--declared-only`, and `run -f nautra.toml`.

## What a container does that a workload here cannot

A WebAssembly workload is not a Linux program: there is no shell to enter,
no second process or thread, and no UDP yet. An existing Linux image runs
with `--linux` ([Linux images](../manuals/linux-images.md)). [Coming from Docker](../guides/coming-from-docker.md)
says what goes away and what is there instead.
