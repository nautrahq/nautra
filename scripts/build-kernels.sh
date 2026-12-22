#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the kernel as Wasm in the three forms it is used in:
#
#   kernel-one.wasm    everything in one memory, as a browser runs it
#   kernel.wasm        the guests' frames in a 32-bit memory of their own
#   kernel-wide.wasm   the same in a 64-bit one, for a guest of more than 4 GiB
#
#   bash scripts/build-kernels.sh [OUT]      OUT defaults to target/kernels
#
# nautra carries the last two in native/engine.
set -euo pipefail
cd "$(dirname "$0")/.."
almide="${ALMIDE:-$PWD/.tools/almide/almide}"
out="${1:-target/kernels}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
cd kernel
build() { "$almide" build src/main.almd --target wasm --allow-incomplete-verification "${@:2}" -o "$out/$1"; }
build kernel-one.wasm
build kernel.wasm --buf-memory=32
build kernel-wide.wasm --buf-memory=64
