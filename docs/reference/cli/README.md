# Command line reference

```text
nautra <command> [options]
```

| Command | |
|---|---|
| [`nautra run`](run.md) | Run a workload with exactly what you grant it. |
| [`nautra replay`](replay.md) | Run a recorded run again; nothing is sent. |
| [`nautra ps`](ps.md) | List background runs. |
| [`nautra port`](port.md) | Say where a background run's ports are published. |
| [`nautra rename`](rename.md) | Give a background run another name. |
| [`nautra logs`](logs.md) | Print what a background run has written. |
| [`nautra stop`](stop.md) | Ask background runs to end, then end them. |
| [`nautra kill`](kill.md) | Send background runs a signal. |
| [`nautra start`](start.md) | Start an ended background run again. |
| [`nautra restart`](restart.md) | Stop a background run and start it again. |
| [`nautra wait`](wait.md) | Wait for background runs to end. |
| [`nautra rm`](rm.md) | Forget background runs and their logs. |
| [`nautra diff`](diff.md) | Show the changes to staged directories that wait. |
| [`nautra apply`](apply.md) | Put a run's changes in the directories they are for. |
| [`nautra discard`](discard.md) | Drop a run's changes. |
| [`nautra build`](build.md) | Package a `.wasm` file as an image. |
| [`nautra images`](images.md) | List stored images. |
| [`nautra inspect`](inspect.md) | Say what an image, a `.wasm` file, a record or a background run is. |
| [`nautra tag`](tag.md) | Give a stored image another name. |
| [`nautra rmi`](rmi.md) | Remove stored images. |
| [`nautra system`](system.md) | `prune`: forget ended runs and remove blobs no image uses; `df`: what they take. |
| [`nautra info`](info.md) | Say what there is here. |
| [`nautra pull`](pull.md) | Fetch an image from an OCI registry. |
| [`nautra push`](push.md) | Publish an image to an OCI registry. |
| [`nautra load`](load.md) | Take in images that `docker save` wrote. |
| [`nautra translate`](translate.md) | Make a Linux image that carries the code nautra translated of it. |
| [`nautra web`](web.md) | Write a site that runs a Linux image in the browser. |
| [`nautra login`](login.md) | Store a login for a registry. |
| [`nautra logout`](logout.md) | Forget a registry's login. |
| [`nautra version`](version.md) | Print the version. |
| [`nautra help`](help.md) | Print the overview, or one command's usage. |

`nautra help COMMAND` and `nautra COMMAND --help` print a command's usage,
which is the block at the top of its page here.

## Conventions

- The commands and their options are Docker's, with Docker's meaning, where
  Docker has them ([ADR-0008](../../adr/0008-dockers-words.md)). An option
  of Docker's that nautra cannot honour is refused with the reason.
- `IMAGE` is `[REGISTRY/]NAME[:TAG][@DIGEST]`, or an image's id as `nautra
  images` shows it. A name without a registry is local.
- One-letter options go together: `ps -aq`, `run -dit`.
- `RUN` is a background run's name, its id, or the start of its id when that
  is enough to tell it apart.
- A `DURATION` is `500ms`, `30s`, `2m` or `1h`; a plain number is seconds.
  A `SIZE` is `512k`, `64m`, `1g`, or a number of bytes.
- A long option takes its value after a space or an `=`.
- A word that looks like an option and is not one is refused, never passed
  over.
- What a command reports is on stdout, one thing to a line. What nautra has
  to say about it is on stderr, and starts with `nautra:`.
- `image` and `container` may stand in front of a command, as in `nautra
  image ls` and `nautra container ls`.

See also [Exit codes](../exit-codes.md) and
[Environment variables and files](../environment.md).
