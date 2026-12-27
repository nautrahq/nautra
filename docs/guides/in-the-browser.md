# Your application in a browser tab

An application you have as a Docker image can be a link: whoever opens it runs
the application in their own browser, and no server of yours runs anything.
This page goes from a Dockerfile to that link. It needs nautra 0.10 or newer.

[WordPress](https://sandbox-wordpress.nautra.dev/) and
[Rails](https://sandbox-rails.nautra.dev/) are examples of what comes out.

## What fits

It fits an application that is whole in one image and answers over HTTP: a demo,
a tool for a colleague, an example beside its documentation.

| It has to | Because |
|---|---|
| hold its own data, as SQLite does | there is one container, and no database beside it |
| do without other hosts | the program has no network |
| answer requests whole | WebSockets and streams of events do not get through |
| hold no secret | whoever can open the site can read everything in the image |
| forget what is written | a reload starts it again from the image |

Those who open it need Chrome, Edge or Firefox on a computer. They download the image
once, so its size is what they wait for first.

## Build the image

Build it for arm64, which is what nautra's kernel runs. On a Mac with Apple
silicon that is what Docker does anyway.

```bash
docker build --platform linux/arm64 -t my-app .
```

A small application, to try the rest of this page with:

```python
# app.py
import sqlite3
from flask import Flask, request, redirect

app = Flask(__name__)
db = sqlite3.connect("/tmp/notes.db", check_same_thread=False)
db.execute("create table if not exists notes(text)")

@app.get("/")
def home():
    rows = "".join(f"<li>{text}</li>" for (text,) in db.execute("select text from notes"))
    return f"<h1>Notes</h1><form method=post><input name=text><button>Add</button></form><ul>{rows}</ul>"

@app.post("/")
def add():
    db.execute("insert into notes values (?)", (request.form["text"],))
    db.commit()
    return redirect("/")
```

```dockerfile
FROM python:3.13-alpine
RUN pip install --no-cache-dir flask
WORKDIR /app
COPY app.py .
EXPOSE 5000
CMD ["flask", "run", "--host", "0.0.0.0"]
```

## Make the site

Hand the image to nautra, and have it write the site:

```text
$ docker save my-app | nautra load
Loaded image: my-app:latest

$ nautra web -o site --name "My App" my-app
nautra: 22.5 MB of image, port 5000. Serve site at the root of a site; everything in the image can be read there
site
```

## Look at it here

```bash
python3 -m http.server --bind 127.0.0.1 --directory site 8000
```

Open <http://localhost:8000/>. The application above is up in about five seconds.
Turn the network off and add a note: it still works, because the server is in
the tab.

## Publish it

`site` is a directory of static files, so any host of those will do that serves
it over https **at the root of an address**: `https://my-app.example.com/`, not
`https://example.com/my-app/`. No file in it is larger than 20 MiB.

**Cloudflare.** Beside `site`, a `wrangler.toml`:

```toml
name = "my-app"
compatibility_date = "2026-12-01"

[assets]
directory = "./site"
not_found_handling = "404-page"
```

```bash
npx wrangler dev       # the same thing, on this machine
npx wrangler deploy
```

**GitHub Pages.** A project's pages are under a path, `you.github.io/my-app/`,
which is not a root. Give the repository a
[domain of its own](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site),
or use the one named `you.github.io`.

Everyone who opens the site downloads the image from there the first time. Look
at what your host says about traffic before you give the link to many.

## Make it start sooner

- **Do the first start while building.** Migrations, sample data and compiled
  assets made with `RUN` are not made again in every tab.
- **Start one process.** The tab gives the program one processor, so more
  workers do not make it faster.
- **Take a small base.** An `alpine` or `slim` image is a shorter download.

## When it does not start

- **It asks for a port.** The image exposes none, or several: name the one that
  answers a browser, `--port 5000`.
- **The page waits and nothing comes.** Run the same image in the terminal, where
  its log can be read: `nautra run --linux -p 8080:5000 my-app`.
- **It needs a variable.** `-e NAME=VALUE`, which anyone who opens the site can
  read.
- **It runs out of memory.** `-m 2g` is the most a tab gives it.

## See also

[`nautra web`](../reference/cli/web.md) · [`nautra load`](../reference/cli/load.md) · [Linux images](../manuals/linux-images.md)
