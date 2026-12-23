#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the kernel as Wasm in the two forms nautra carries in native/engine:
#
#   kernel.wasm        everything in one memory, also what a browser runs
#   kernel-wide.wasm   the guests' frames in a 64-bit memory of their own, for a
#                      guest given more than 2 GiB
#
#   bash scripts/build-kernels.sh [OUT]      OUT defaults to target/kernels
set -euo pipefail
cd "$(dirname "$0")/.."
almide="${ALMIDE:-$PWD/.tools/almide/almide}"
out="${1:-target/kernels}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
cd kernel
build() { "$almide" build src/main.almd --target wasm --allow-incomplete-verification "${@:2}" -o "$out/$1"; }
build kernel.wasm
build kernel-wide.wasm --buf-memory=64
