#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
nautra=$(realpath "$1")
shift
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/programs" "$work/home"
cc=${CC:-cc}
$cc -nostdlib -static -o "$work/programs/steady" "$here/switches.S"
$cc -nostdlib -static -DWIDE -o "$work/programs/wide" "$here/switches.S"
python3 "$here/switches.py" "$nautra" "$work/programs" "$work/home" "$@"
