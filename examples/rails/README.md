# rails

A Rails application in an ordinary Linux image: Rails 8.1 on Ruby 3.4, with
SQLite and Puma. It is built with Docker, compilers and all, and nautra only
runs it.

```bash
nautra run --linux -p 3000:3000 ghcr.io/nautrahq/rails-example
```

Open <http://localhost:3000> and add a talk. Control-C stops it.

The first run fetches the image and translates its code, which takes a minute
or so; after that the first page is there about ten seconds after the
command, and later pages in about 20 ms. That was on an Apple M4 Pro that was
busy with other work.

## What the line gives it

One port of this machine, and nothing else. The application reaches no host
and sees no directory. Its database is in the image, so what you add is gone
when the run ends.

## What is in it

- [`Dockerfile`](Dockerfile) makes the application with `rails new`, installs
  its gems and migrates its database. The second stage takes the result and
  leaves the compilers behind.
- [`template.rb`](template.rb) is what `rails new` is told to add: a scaffold,
  and the settings that matter here.

Three things here are worth taking to an application of your own:

- **Install gems while the image is built.** Compiling their C code under
  nautra takes minutes.
- **Run in production mode, with bootsnap precompiled in the image.** The two
  together took the first page from 16–18 s to about 10 s.
- **Turn YJIT off** (`config.yjit = false`). It writes arm64 code while the
  application runs, and nautra has to translate that code again. With it on,
  early pages took about half a second, and some took several seconds.

## Build it yourself

nautra takes Linux images from a registry, so give the image to one. This one
is on your own machine:

```bash
docker run -d -p 127.0.0.1:5057:5000 registry:2
docker build --platform linux/arm64 -t localhost:5057/rails-example examples/rails
docker push localhost:5057/rails-example
nautra run --linux -p 3000:3000 localhost:5057/rails-example
```

`python3 examples/rails/check.py nautra localhost:5057/rails-example` starts it
and adds a talk through its form, as CI does.
