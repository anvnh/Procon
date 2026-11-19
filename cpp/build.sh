#!/usr/bin/env sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
mkdir -p "$root/build"
"${CXX:-g++}" -std=c++17 -O3 -DNDEBUG -Wall -Wextra -Wpedantic \
    "$root/cpp/src/main.cpp" -o "$root/build/hexudon_solver"
echo "Built $root/build/hexudon_solver"
