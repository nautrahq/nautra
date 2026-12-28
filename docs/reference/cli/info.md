# nautra info

Say what there is here.

## Usage

```text
Usage: nautra info

Says what there is here: how many runs and how many of them running, how
many images, nautra's version, and where it keeps them.
```

## Example

```text
$ nautra info
Containers: 2
 Running: 1
 Stopped: 1
Images: 3
Server Version: 0.10.0
Runtimes: wasmtime
Default Runtime: wasmtime
OSType: linux
Nautra Root Dir: /home/you/.nautra
```

A run is a container in Docker's words, and is counted as one.

## See also

[`nautra system`](system.md) · [`nautra version`](version.md)
