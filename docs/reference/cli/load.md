# nautra load

Take in images that `docker save` wrote.

## Usage

```text
Usage: docker save IMAGE | nautra load [-q]
       nautra load [-q] -i FILE

Takes in the Linux images (linux/arm64) of an archive that `docker save` or
`podman save` wrote, and prints the name of each: an image built on this
machine runs here, or goes into a site, without a registry in between.

  -i, --input FILE    the archive, in place of standard input
  -q, --quiet         print the names and nothing else
      --platform linux/arm64   accepted: it is the one platform there is
```

## Examples

An application built with Docker, as a site that runs it in the browser:

```bash
docker build -t my-app .
docker save my-app | nautra load
nautra web -o site my-app
```

```text
$ docker save my-app | nautra load
Loaded image: my-app:latest
```

The same image from the command line:

```bash
nautra run --linux -p 8080:5000 my-app
```

An archive that is a file:

```bash
docker save -o my-app.tar my-app
nautra load -i my-app.tar
```

## Description

Nautra and Docker each keep their own images, so what `docker build` made is not
in nautra's store until it is handed over. `docker save` writes an image out and
`nautra load` reads it, from a pipe or a file, with no registry in between and
no login.

An image keeps the names it was saved under, and all of them when the archive
has several. Podman puts `localhost/` before the name of what it builds, and that
is part of the name here too. An image saved by its id has no name, and is
refused.

**For which processor.** A Linux image runs here as `linux/arm64`, on any
machine. On a Mac with Apple silicon that is what `docker build` makes. On an
Intel or AMD machine, ask for it:

```bash
docker build --platform linux/arm64 -t my-app .
```

An image for another processor is refused, and the message says this line.

**What is stored.** The image's config and its layers. A layer that comes
unpacked, as it does from a Docker that keeps them so, is compressed, since a
site made of the image is downloaded by everyone who opens it. An archive that
is cut short, or that holds a file whose contents are not what its name says, is
refused and leaves nothing behind.

## See also

[Your application in a browser tab](../../guides/in-the-browser.md) · [`nautra web`](web.md) · [`nautra run`](run.md) · [Linux images](../../manuals/linux-images.md) · [`nautra pull`](pull.md)
