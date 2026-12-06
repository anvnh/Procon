#!/usr/bin/env sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
build_dir="$root/build"
binary="$build_dir/hexudon_solver"
stamp="$build_dir/hexudon_solver.build-info"
compiler=${CXX:-g++}

# Include source paths so added and removed headers also invalidate the build.
inputs=$(find "$root/cpp/src" "$root/cpp/build.sh" -type f -exec cksum {} +)
inputs=$(printf '%s\n' "$inputs" | LC_ALL=C sort)
signature=$(printf '%s\n%s\n' "$compiler" "$inputs" | cksum)

if [ "${1:-}" = --if-needed ] && [ -x "$binary" ] && [ -f "$stamp" ]; then
    if [ "$(cat "$stamp")" = "$(printf '%s\n' "$signature"; cksum < "$binary")" ]; then
        exit 0
    fi
fi

mkdir -p "$build_dir"
temporary=$(mktemp -d "$build_dir/.hexudon-build.XXXXXX")
trap 'rm -rf -- "$temporary"' EXIT
trap 'exit 1' HUP INT TERM

"$compiler" -std=c++17 -O3 -DNDEBUG -Wall -Wextra -Wpedantic -pthread \
    "$root/cpp/src/main.cpp" -o "$temporary/hexudon_solver"

# Record which binary belongs to the input signature before publishing it.
{
    printf '%s\n' "$signature"
    cksum < "$temporary/hexudon_solver"
} > "$temporary/build-info"
mv -f -- "$temporary/hexudon_solver" "$binary"
mv -f -- "$temporary/build-info" "$stamp"
echo "Built $binary"
