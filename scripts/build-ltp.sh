#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the system call tests of the Linux Test Project for arm64 Linux, on
# arm64 Linux, into a directory scripts/ltp.py runs them from. LTP is GPL-2.0:
# it is fetched and run beside nautra, and nothing of it is kept here.
#
#   bash scripts/build-ltp.sh OUT
#
# Needs gcc, make, autoconf, automake, pkg-config and the development files of
# libcap, libacl, libaio, libnuma and libkeyutils.
set -euo pipefail
commit=d65d0c1
out="$(mkdir -p "$1" && cd "$1" && pwd)"
src="$(mktemp -d)"
trap 'rm -rf "$src"' EXIT
git clone -q --filter=blob:none https://github.com/linux-test-project/ltp.git "$src"
cd "$src"
git checkout -q "$commit"
make -s autotools >/dev/null 2>&1
./configure --prefix="$out" >/dev/null
make -s -j"$(nproc)" -C lib >/dev/null 2>&1
make -s -j"$(nproc)" -C libs >/dev/null 2>&1
# A test that does not build here is one scripts/ltp.py says did not run.
make -s -k -j"$(nproc)" -C testcases/kernel/syscalls >/dev/null 2>&1 || true
make -s -k -j"$(nproc)" -C testcases/kernel/syscalls install >/dev/null 2>&1 || true
make -s -k -j"$(nproc)" -C testcases/lib >/dev/null 2>&1 || true
make -s -k -C testcases/lib install >/dev/null 2>&1 || true
mkdir -p "$out/runtest" "$out/lib"
cp runtest/syscalls "$out/runtest/"
for name in libcap.so.2 libacl.so.1 libattr.so.1 libaio.so.1t64 libnuma.so.1 libkeyutils.so.1; do
  cp -L "/usr/lib/aarch64-linux-gnu/$name" "$out/lib/"
done
echo "$(ls "$out/testcases/bin" | wc -l) programs in $out"
