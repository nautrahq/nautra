# nautra translate

Make a Linux image that carries the code nautra translated of it.

## Usage

```text
Usage: nautra translate -t NAME [-q] IMAGE [COMMAND [ARG...]]

Runs a program of a Linux image twice with nothing granted, and makes the
image that carries the code those runs translated, as one more layer. Where
that image is pulled, nautra compiles the code once, so that no run
translates it again. COMMAND is the image's own when none is written; the
code of a program that is not run is not carried.

  -t, --tag NAME      the name of the image it makes; may be given again
  -q, --quiet         print the image's digest and nothing else
```

## Examples

An image whose agent uses pandas, ready to run where it is pulled:

```bash
nautra translate -t registry.example.com/agent:v1-ahead registry.example.com/agent:v1 python3 -c 'import pandas'
nautra push registry.example.com/agent:v1-ahead
```

On the machine that runs it:

```bash
nautra pull --platform linux/arm64 registry.example.com/agent:v1-ahead
nautra run --linux --timeout 60s registry.example.com/agent:v1-ahead python3 /app/report.py
```

## Description

Nautra translates a Linux program's code to WebAssembly as it runs, and
compiles that. The first run of a large program is slow for it, and may take
more memory than the program does. `translate` does the first half once, on the
machine that makes the image.

**What is carried.** The translated WebAssembly and an index of which code each
part is for, never compiled code. It is the same for every machine, and is
compiled by the nautra that pulls the image, for runs with a `--timeout` and
for runs without. The layer is an ordinary one: registries and Docker keep it,
and the image's digest covers it.

**For which nautra.** The code is for the kernel of the nautra that made it.
Another version says so when it pulls the image, and translates the image's own
command itself, as it does for any image. Make the image again when nautra is
updated.

**What it can reach.** Whoever makes an image writes the code it carries. It runs
under the same grants as the image's program, and only in runs of that image
([ADR-0016](../../adr/0016-translations-go-with-an-image.md)).

The program runs with no network, no mounts and a closed stdin. When it ends
with an error no image is made. An image that already carries code keeps it, and
the new code is added.

## See also

[Linux images](../../manuals/linux-images.md) · [`nautra pull`](pull.md) · [`nautra push`](push.md)
