# ADR-0008: Docker's words

Status: proposed, 2026-12-10

Nautra's command line grew beside Docker's. The commands had Docker's names
and most of `run`'s options had Docker's letters, but each was decided on
its own, and where a Wasm workload differed from a container the option was
given a shape of nautra's: `-p PORT` took one port where Docker's takes two,
`-it` was refused with an explanation, and a workload that listens was to
get an option of its own beside `-p`.

A person who knows Docker then meets three kinds of surprise: a word they
know that is refused, a word they know that means something else, and two
words for what they think of as one thing. The second is the worst, and the
third makes a line something that can be written several ways.

## 1. Where Docker has a word, it is the word

Where Docker has a word for a thing nautra has, that word with Docker's
meaning is nautra's only word for it. Nautra adds words only for what
Docker cannot say: `--allow-net`, `--secret`, `--auth`, `--audit`,
`--record`, `--fuel`, `--timeout`, `--declared-only`, and `-f` for a
`nautra.toml`.

So there is one way to write a thing, and it is the one most people already
know. Docker's own alternative spellings come with its vocabulary and are
read as Docker reads them: one-letter options written together (`-dit`), a
switch that says `=true` or `=false`, and `--mount type=bind,…` for `-v`.

This holds for the commands as for the `run` line: their names, their
options, and what they print, down to the column headers and the field
names a `--format` template reads. A run is what Docker calls a container,
and is shown as one. Nautra's own spellings where Docker has one are gone
(`prune` for `system prune`, `--json` for `--format json`, names from
`images -q` where Docker prints ids). The files (`Dockerfile`, a Compose
file) are not part of this record yet.

## 2. A word is one of three things

Every option of `docker run` is one of these here, and nothing else:

- **It means what it means in Docker.** `-v`, `-e`, `--env-file`, `-p`,
  `-i`, `-d`, `--rm`, `--name`, `-m`, `--pull`, `--cidfile`, `-q`, `-w`.
- **It asks for what every run here already is, so it is accepted and
  changes nothing.** `-t`, `--init`, `--read-only`, `--cap-drop`,
  `--security-opt no-new-privileges`, `--pids-limit`, `--user`,
  `--hostname`, `--expose`, `--network none`, `--ipc none`, `--platform
  wasi/wasm`, `--runtime io.containerd.wasmtime.v1`, `--restart no`. The
  test is that the run that results is never more open than the one the
  line asked for, and that what the option says is true of it.
- **It asks for more than a workload can be given, or for a limit nautra
  would not hold, so it is refused with the reason.** `--privileged`,
  `--cap-add`, `--device`, `--network host`, `--cpus`, `--memory-swap`,
  `--ulimit`, `--entrypoint`. A limit that would not be held is
  refused and not passed over: a person who wrote `--cpus 1` believes there
  is a ceiling.

What nautra does not have yet is refused in the same way: `--restart
always`, labels, health checks, volumes that nautra would keep (`-v
NAME:/data`, `--tmpfs`).

A word never means something else here than it does in Docker. Where
nautra cannot give Docker's meaning, the word is refused.

## 3. A port has two sides

`-p [ADDRESS:]PORT:PORT` is the port of this machine and then the
workload's own, as in Docker. This replaces `-p [ADDRESS:]PORT`
(ADR-0001 §7) and the separate option of ADR-0007.

- For an **HTTP service** the workload's own port is 80, the port of HTTP.
  A component exports a handler and holds no socket, so it has no port it
  could choose; one is written so that a published port reads the same way
  for every workload. Any other number is refused, so that there is one way
  to write it.
- For a **workload that listens itself** the second port is the one it
  binds, on whatever address it binds it; nautra places the socket at the
  address and port of this machine the line names (ADR-0007 §2).

`-p PORT`, one port alone, is refused, with the line to write. In Docker it
is the workload's port published on a port of the machine that Docker
picks. Nautra picks none, and the meaning the word had here until now, the
port of this machine, is the one a person coming from Docker would not
expect.

## 4. What differs on purpose

Three things, each on the closed side, and each a setting of Docker's
rather than a meaning of a word:

- **A port is published on this machine only** unless an address is
  written. Docker's default is every interface, and its daemon can be told
  otherwise; nautra's default is `127.0.0.1`.
- **A name without a registry is local.** Docker's default registry is
  Docker Hub; nautra has none, and a name is never sent anywhere it does
  not say (ADR-0001).
- **A password is not taken from the command line.** `login -p` is
  refused; `--password-stdin` is Docker's own word for the safe way.

## 5. Where the words live

`src/grants.almd` has the options that give a workload something, which
are Docker's where Docker has them. `src/docker.almd` has every other
option of `docker run`: the ones a run already holds to, the ones whose
value decides, and the ones refused, each with its reason. It rewrites a
line into the options that carry a meaning before the grants are read, and
nothing after it knows which spelling was used. Which options take a value
is said once, in those two files.

## 6. Names

"Docker" is a trademark of Docker, Inc. Nautra says that its command line
is compatible with Docker's, which is a statement about Docker and is what
the mark is for. It is not put in the name of the product, of a package, of
a domain or of a command, and nautra ships nothing named `docker`. Whether
nautra should answer when a person has named it `docker` themselves is not
decided, and nothing here depends on it.

Amended 2026-12-19: `-w` was refused, since a workload has no directory of
its own. It now has Docker's meaning, the directory the workload starts in,
for a directory under a mount (one elsewhere is refused, as a workload sees
nothing else), told to the guest as `initial-cwd` and `PWD`.

## Not decided yet

- `inspect` laid out as Docker lays it out, so that its templates
  (`{{.State.Status}}`) can be read.
- Times in a run's log, for `logs -t`, `--since` and `--until`.
- `-p PORT` alone with Docker's meaning: a port the system picks, and
  `nautra port` to learn it.
- Images built by Docker for `wasi/wasm`, a `Dockerfile` that copies a
  `.wasm` file, and a Compose file.
- `--restart`, labels, health checks, named volumes.
