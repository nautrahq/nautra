# Nautra documentation

Nautra builds, ships and runs WebAssembly workloads. A workload starts with
nothing, and gets exactly what the `run` line grants it.

```text
$ nautra run ghcr.io/nautrahq/hello
hello, world
```

## Docker compatibility

The commands and their options are Docker's, with Docker's meaning. What
cannot be is refused with the reason.

| | |
|---|---|
| Commands | `run` `build` `images` `inspect` `tag` `rmi` `pull` `push` `login` `logout` `ps` `port` `rename` `logs` `stop` `kill` `start` `restart` `wait` `rm` `system prune` `system df` `info` `version`, and `image …` / `container …` |
| `run` | `-d` `-it` `--rm` `--name` `-e` `--env-file` `-v` `--mount type=bind` `-p [ADDRESS:]PORT:PORT` `-m` `--pull` `--cidfile`; `--read-only`, `--cap-drop`, `--network none` and their like are accepted, as every run already is that |
| Listings | Docker's columns; `--format json` or a template over Docker's field names; `--filter`; `-q` |
| On purpose, closer | a port is on this machine unless an address is written; a name without a registry is local; no password on the command line |
| A Wasm workload | no shell, no second process or thread, no UDP yet; a Linux image runs with `--linux` |

The whole list: [Docker compatibility](reference/docker-compatibility.md).

## Get started

- [What Nautra is](get-started/overview.md): the unit, the model, and how it
  differs from a container engine
- [Install](get-started/install.md): a release, the container image, or from
  source
- [Quick start](get-started/quickstart.md): run a workload, grant it things,
  package it, run it in the background, publish it

## Guides

- [Coming from Docker](guides/coming-from-docker.md): each command and option
  you know, what nautra has for it, and what a container does that a
  workload here cannot
- [Your application in a browser tab](guides/in-the-browser.md): from a Docker
  image to a link that runs it, with no server
- [Building a workload](guides/workloads.md): getting a `.wasm` file out of
  Go, Rust and other languages, and what such a program can and cannot do
- [Running an HTTP service](guides/http-service.md): publish a service, keep
  it running, put it behind the host's supervisor
- [Examples](guides/examples.md): programs in Go and Rust to run and read: a
  filter, a file converter, two embedded databases, an HTTP service, tools
  for an agent

## Manuals

Running

- [Grants](manuals/grants.md): the model, the environment, stdin, and the
  ceilings on memory, time and instructions
- [Networking](manuals/networking.md): destinations, ranges, the public
  internet, and what a name may lead to
- [Storage](manuals/storage.md): directories, read-only mounts, and where
  nautra keeps its own files
- [Linux images](manuals/linux-images.md): running what has no Wasm build,
  under the same grants
- [Secrets](manuals/secrets.md): keys a workload uses without holding, and
  requests nautra authenticates as the host
- [Services](manuals/services.md): HTTP components on a published port, and
  workloads run once per request
- [Background runs](manuals/background-runs.md): start, list, follow, stop,
  start again, remove

Images

- [Images](manuals/images.md): the Nautrafile, building, inspecting, the
  local store
- [Registries](manuals/registries.md): pull, push, logins, digests

Agents

- [Agents and tools](manuals/agents.md): a workload with tools, checks,
  agents as tools, tools published over MCP, native commands
- [Record, replay, resume](manuals/record-replay.md): a run's exchanges
  written down and followed again

Security

- [Security model](manuals/security.md): what is confined and by what, what
  nautra promises, and what it does not

## Reference

- [Command line](reference/cli/README.md): every command, one page each
- [Docker compatibility](reference/docker-compatibility.md): what of Docker's
  works here, what is refused, and what differs on purpose
- [What a Linux guest is held to](reference/what-is-tested.md): what is checked
  before a change goes in, what does not work, and what nobody has tested
- [Nautrafile](reference/nautrafile.md): the file an image is built from
- [nautra.toml](reference/nautra-toml.md): the file a workload and its tools
  are run from
- [Audit record](reference/audit-record.md): each line `--audit` writes
- [Exit codes](reference/exit-codes.md)
- [Environment variables and files](reference/environment.md)

## Design

The decisions behind all of this are the [ADRs](adr/): start with
[ADR-0001](adr/0001-foundations.md).
