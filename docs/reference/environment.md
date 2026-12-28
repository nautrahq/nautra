# Environment variables and files

What nautra itself reads from its environment, and what it keeps on disk.
None of it reaches a workload: a workload's environment is what its run
grants, and nothing else.

## Variables

| Variable | |
|---|---|
| `NAUTRA_HOME` | where nautra keeps everything: images, background runs, logins. `~/.nautra` unless set |
| `NAUTRA_USERNAME`, `NAUTRA_PASSWORD` | a registry login for this one command. When both are set they are used in place of a login `nautra login` stored. `nautra login` also reads them, in place of `-u` and `--password-stdin` |
| `NAUTRA_NO_CACHE` | `1` keeps no guest's compiled code and loads none: every run compiles its guest ([ADR-0009](../adr/0009-compiled-code-kept.md)) |
| `NAUTRA_TRANSLATE_AHEAD` | `0` skips the run of a Linux image's own command at pull, whose translated code its first run starts from ([Linux images](../manuals/linux-images.md)) |
| `SOURCE_DATE_EPOCH` | for `nautra build`: the moment recorded in the image, in seconds, in place of now, so that the same inputs build the same digest |
| `HOME` | where `~/.nautra` is, when `NAUTRA_HOME` is not set |

Variables a run line names are read when the run starts:

| On the line | Reads |
|---|---|
| `-e NAME` | the host's `NAME`, copied into the workload |
| `--env-file FILE` | each bare `NAME` in the file, the same way |
| `--secret NAME@HOST` | the host's `NAME`: the value put on requests to `HOST`, never given to the workload |
| `--auth sigv4@HOST` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and, when set, `AWS_SESSION_TOKEN`; with `env=PREFIX`, the same names under another prefix |
| `token = "NAME"` in `[invoke]` or `[mcp]` | the host's `NAME`: the bearer token callers must present |

For nautra's own tests and measurements, and not settings:

| Variable | |
|---|---|
| `NAUTRA_TEST_RESOLVE` | answers for names in place of the system's resolver. What it answers is checked like any other answer, so it opens nothing a real answer could not |
| `NAUTRA_INIT` | `1` makes nautra act as the first process of a system when it is not process 1 |
| `NAUTRA_INIT_REPORT` | `N` prints nautra's and the system's memory every `N` seconds, as the first process |

## Files

Everything is under `NAUTRA_HOME`.

```text
~/.nautra/
├── store/                       images, as an OCI image layout
│   ├── oci-layout
│   ├── index.json               one entry per stored name
│   ├── blobs/sha256/<hex>       manifests, configs and Wasm binaries
│   └── translated/<hex>/        code a Linux image's own command translated when it was pulled, or the code the image carries
├── runs/
│   └── <id>/                    one background run
│       ├── run.json             what was started, and as which process
│       ├── log                  its stdout and stderr
│       └── exit                 its exit code, once it has ended by itself
├── cache/compiled/              guests' compiled code, yours alone (0700)
├── cache/linux/                 the unpacked layers of each Linux image run with --linux, nautra's kernel, and the guests --warm keeps (kept/, yours alone)
└── auth.json                    registry logins, readable by you alone
```

### `cache/compiled/`

What each guest compiled to, kept so that its next run does not compile it
again: one file for each guest and engine, named for the SHA-256 of the
guest's bytes. It is native code, so it is loaded only from a directory and
a file that are yours and that no other user can write, and only when
wasmtime agrees it made it; anything else is compiled again and replaced.
`nautra system df` counts it as the build cache, and `nautra builder prune`
empties it ([ADR-0009](../adr/0009-compiled-code-kept.md)).

### `store/`

A standard [OCI image layout](https://github.com/opencontainers/image-spec/blob/main/image-layout.md).
A blob is named by its own SHA-256 digest and is checked against that name
every time it is read. A `lock` directory appears there for the moment one
nautra changes `index.json`; the file in it is named for the process that
holds it. A lock left by a nautra that was killed is moved away by the next
one that needs it. One that nautra cannot tell the holder of is waited on
for ten seconds, and then the command says which directory to remove.

### `runs/<id>/run.json`

```json
{
  "id": "5398289e5ec8",
  "name": "web",
  "image": "web.wasm",
  "pid": 26250,
  "born": "at:1796809298",
  "started": "2026-12-09T09:41:38Z",
  "publish": "127.0.0.1:8080",
  "args": [],
  "line": ["-p", "8080", "web.wasm"],
  "cwd": "/home/you/project"
}
```

A process id is a number the system hands out again, so a run is its `pid`
together with `born`, the moment that process started: `proc:` and the
kernel's count for it on Linux, `at:` and the second elsewhere. Neither
changes with the time zone or the language of whoever asks. A record
written by an earlier nautra has the date `ps` printed instead, and is
still read:
under another `TZ` or locale than the one it was started in, such a run
looks ended. `line` and `cwd` are
what `start` and `restart` start it again with. No secret's value is in the
file: the line names variables, and their values are read again each time.

### `auth.json`

```json
{
  "auths": {
    "ghcr.io": { "auth": "<base64 of USER:PASSWORD>" }
  }
}
```

The shape Docker's `config.json` keeps logins in. The file is created
readable and writable by its owner alone. The logins are encoded, not
encrypted.

## A workload's side

A workload sees none of the above. It is given:

- the arguments after the image on the `run` line, or the image's `[run]
  args`, with its own name first;
- the variables of the image's `[run.env]` and the run's `-e`;
- the directories of the run's `-v`, at their guest paths;
- stdout and stderr, and stdin with `-i`.

## See also

- [Storage](../manuals/storage.md)
- [Registries](../manuals/registries.md#logins)
