# What a Linux guest is held to

`nautra run --linux` runs an image on a kernel of nautra's own. This page says
what that kernel has to do before a change goes in, what is known not to work,
and what nobody has tested, so that you can tell whether it will do for you.

The rule is one line: **what works on Linux in a container that Docker gives its
usual rights works here, or is on a list of what does not.** Nothing is made to
pass by treating a test apart, and a test on a list that begins to pass is
named, so that it comes off.

## Before a change goes in

Every row has to hold, or the change waits.

| | What has to hold | Checked by |
|---|---|---|
| System calls | the tests of the Linux Test Project and of gVisor that pass on Linux in a container pass | `scripts/ltp.py`, `scripts/gvisor.py` |
| Languages | the tests CPython, Go's standard library and Node.js have of themselves pass, as on Linux | `scripts/cpython.py`, `scripts/gotests.py`, `scripts/nodetests.py` |
| Everyday use | `apt-get`, `pip`, `npm`, redis, a web server and some eighty commands of common images print what they print on Linux | `scripts/real_use.py`, `scripts/compat.py` |
| Instructions | each arm64 instruction that busybox, musl, OpenSSL and Python hold does what the processor does, interpreted and translated | the `kernel-cpu` job |
| Confinement | a guest that attacks from inside reaches only what was granted, and never sees a key | `scripts/linux_guest.py`, `scripts/kernel_net.py` |
| Killed | what redis and SQLite had said was written to a `-v` directory is there after nautra is killed, eight times over | `scripts/hard_times.py` |
| Damaged | with files of nautra's cache cut short or changed, a run answers the same | `scripts/hard_times.py` |
| Disk full | the guest is told, and goes on when there is room | `scripts/hard_times.py` |
| Many at once | 16 guests side by side each have their own answer | `scripts/hard_times.py` |
| Upgraded | what the last release kept is used, and going back to it works | `scripts/hard_times.py` |
| Speed | none of ten kinds of work takes more than 1.1 times the processor time, 1.3 times the time or 1.15 times the memory: not of the commit before, and not of the last release | `scripts/speed.py` |

A change that is to be slower says so in `kernel/check/speed.txt`, with the
reason.

## Each day

| | What has to hold | Checked by |
|---|---|---|
| Under load for an hour | redis and a Python server answer every request rightly, and do not grow | `scripts/soak.py` |

Each week Rails is installed, its C extensions built, and an application made
and asked for pages (`scripts/rails.py`).

## What does not work

The lists are `kernel/check/ltp.txt`, `gvisor.txt`, `cpython.txt`, `gotests.txt`
and `nodetests.txt`; a line that starts with `- ` is a test that does not count,
and most give the reason. What a program can notice of them:

- There are no raw or packet sockets, so no `ping` and no `tcpdump`.
- There is no network interface but `lo`; connections go out through nautra.
- One CPU is shown, and threads take turns on it.
- A file that is mapped is read whole, and counts against `-m`.

[Linux images](../manuals/linux-images.md) has the rest.

## What is not tested

- A power cut. Nautra asks the host's disk to keep what a guest synced; whether
  the disk does is not something these tests can see.
- More than an hour without a restart, and more than 16 guests at once.
- Hosts other than Linux on x86-64 and arm64. On macOS only a part of the engine
  is tested on each change.
