# ADR-0016: Translations go with an image

Status: proposed, 2026-12-27. Issue: [#121](https://github.com/nautrahq/nautra/issues/121)

A Linux program's code is translated to Wasm while it runs, and the Wasm is
compiled. For a large program that is most of the first run. In an arm64
container with one processor and 1 GB, a program that imports pandas took about
45 s the first time. With its translations carried and compiled at pull it took
about 2.5 s; the pull took about two minutes.

That 0.9.1 was killed in such a container is another matter: it compiled its
kernel for runs with `--timeout` on the spot. The kernel is now carried compiled
for those too.

What was done at pull (#156) does not cover it. Only the image's own command is
run then, and only for runs without `--timeout`, whose compiled code is other
code.

## 1. The Wasm is carried, not what it compiles to

For a program that imports pandas and groups 10,000 rows, the Wasm and its index
are 47 MB, 6 MB as a layer. The native code is 252 MB for each kind of run, and is
for one kind of processor and one version of wasmtime.

*Why:* ADR-0009 loads native code only from what the user alone can write. Native
code made elsewhere would need a signature and somebody to hold its key. Wasm
needs neither: wasmtime checks it, and it reaches what it is given.

## 2. It is a layer of the image

One layer with one file, `.nautra/translated`, named by its diff id in the
label `dev.nautra.translated`.

*Why:* the image's digest then covers it, so an image pinned to a digest is
pinned with its translations. Registries, `docker save` and a `FROM` keep it
with nothing new to support. An artifact beside the image could be changed by
whoever can push, under the same image digest.

## 3. It is used by that image alone

What a kernel translates is otherwise shared by all images. An index says "this
code of the guest is that Wasm", and nothing can check that it is true. Shared,
an image could name libc's code and have its own Wasm run in another image's
run, with that run's grants. So for an image that carries translations:

- they are kept in a directory of its own, and its runs read and write there;
- the kernel is given a directory with that image's layers and no other's.

*What is left:* Wasm that lies can take the place of the kernel, in runs of the
image it came with. The program was the image author's already. What it gains is
what the kernel has and a program does not, and that is held by the host: the
mounts, with `:ro`; the destinations, and the secrets put on requests; the memory
and the deadline. What only the kernel holds is lost to it: the image's own users
and file modes, and the count of system calls not answered.

## 4. It is for one kernel

Translated code reads what the kernel laid out, so it is kept under a part of the
kernel's digest, and a pack says which. Another nautra ignores it and says so.

## Not decided

- A ceiling on the memory compiling takes where the image is pulled.
- Translating programs that need a mount or the network.
- Packs for images others publish.
