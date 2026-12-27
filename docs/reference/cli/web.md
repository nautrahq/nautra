# nautra web

Write a site that runs a Linux image in the browser.

## Usage

```text
Usage: nautra web -o DIR [--name TEXT] [--port PORT] [-m SIZE]
                  [-e NAME=VALUE]… IMAGE

Writes a site of static files that runs a Linux image (linux/arm64) in the
browser of whoever opens it: no server runs it. The image is started as it
says itself, and what listens on its port answers the page. IMAGE is pulled
first when it names a registry and is not stored yet.

  -o, --output DIR    where the site goes: a new or empty directory, or a
                      site made before, which is replaced
      --port PORT     the port that answers, when the image exposes none or
                      more than one
  -m, --memory SIZE   the image's memory, up to 2g (1g unless said)
  -e, --env NAME=VALUE  a variable, over the image's own
      --name TEXT     what the page calls the application (the last part of
                      the image's name unless said)
      --pull WHEN     always, missing (unless said) or never
  -q, --quiet         print DIR and nothing else

Serve DIR at the root of a site, over https or on localhost. Everything in
the image, and every -e, can be read by anyone who can open the site.
```

## Examples

Redmine as Docker Hub has it, with SQLite, in a browser tab:

```bash
nautra web -o site docker.io/library/redmine:6-alpine
python3 -m http.server --bind 127.0.0.1 --directory site 8000
```

Then open <http://localhost:8000/>. The page downloads the image, starts it,
and shows what it serves; clicks, forms and logins reach the program in the
tab.

An application of your own, built with Docker on this machine
([`nautra load`](load.md)):

```bash
docker build --platform linux/arm64 -t my-app .
docker save my-app | nautra load
nautra web -o site --name 'My App' my-app
```

An image that exposes more than one port, with a variable of its own:

```bash
nautra web -o site --port 80 -e SITE_ADDRESS=:80 docker.io/library/caddy:2-alpine
```

## Description

The site is static files: the page, nautra's kernel, and the image's layers as
they were published, in pieces of at most 20 MiB, since some hosts of static
files take none larger than 25. A service worker (`nautra-sw.js`) hands what
the application's pages ask for to the program in the tab. The image's
entry point, command, variables, user and working directory are its own.

**Where it can be served.** At the root of a site, `https://demo.example.com/`
and not `https://example.com/demo/`: the application believes it is at `/`.
Over https, or on `localhost`, which browsers want for a service worker. Paths
under `/__nautra/` are the page's.

**Who can open it.** A browser with WebAssembly's JSPI: Chrome and Firefox
on a computer have been tried, and Edge is built on what Chrome is. The page says so in one that has not. It speaks
English, Japanese and Chinese, and passes the choice to the application as
`Accept-Language`.

**What it holds.** Everything in the image can be read by anyone who can open
the site, so an image with a secret in it is not for this; neither is a
`-e` with one, and a bare `-e NAME` is refused for that reason.

**What is not there.** The program has no network: no other host, no database
in another container. An answer reaches the page once it is whole, so
WebSockets and streams of events do not work. What it writes is gone when the page is reloaded. One tab
runs it at a time. It takes the memory the program uses, up to `-m`, and
the code translated for it.

**What stays in the browser.** The image, unpacked, in the storage browsers keep
for a site, so that the next visit does not download it. It is replaced when the
site has another image, and goes with the site's data. A browser that keeps
nothing, as in a private window, holds it in memory instead.

An image does all it does on its first start each time the page is opened. If
that takes long, make an image that has done it.

## See also

[Your application in a browser tab](../../guides/in-the-browser.md) · [Linux images](../../manuals/linux-images.md) · [`nautra load`](load.md) · [`nautra run`](run.md)
