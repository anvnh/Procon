#!/usr/bin/env sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
build_dir="$root/build"
compiler=${CXX:-g++}
target=hexudon_solver
source=src/main.cpp
if_needed=0

for option in "$@"; do
    case "$option" in
        --arena) target=hexudon_arena; source=arena/main.cpp ;;
        --if-needed) if_needed=1 ;;
        *) echo "Unknown build option: $option" >&2; exit 2 ;;
    esac
done

binary="$build_dir/$target"
stamp="$binary.build-info"
set -- "$root/cpp/src" "$root/cpp/build.sh"
if [ "$target" = hexudon_arena ]; then
    set -- "$@" "$root/cpp/arena"
fi

# Include source paths so added and removed headers also invalidate the build.
inputs=$(find "$@" -type f -exec cksum {} +)
inputs=$(printf '%s\n' "$inputs" | LC_ALL=C sort)
signature=$(printf '%s\n%s\n' "$compiler" "$inputs" | cksum)

if [ "$if_needed" -eq 1 ] && [ -x "$binary" ] && [ -f "$stamp" ]; then
    if [ "$(cat "$stamp")" = "$(printf '%s\n' "$signature"; cksum < "$binary")" ]; then
        exit 0
    fi
fi

mkdir -p "$build_dir"
temporary=$(mktemp -d "$build_dir/.hexudon-build.XXXXXX")
trap 'rm -rf -- "$temporary"' EXIT
trap 'exit 1' HUP INT TERM

"$compiler" -std=c++17 -O3 -DNDEBUG -Wall -Wextra -Wpedantic -pthread \
    "$root/cpp/$source" -o "$temporary/$target"

# Record which binary belongs to the input signature before publishing it.
{
    printf '%s\n' "$signature"
    cksum < "$temporary/$target"
} > "$temporary/build-info"
mv -f -- "$temporary/$target" "$binary"
mv -f -- "$temporary/build-info" "$stamp"
echo "Built $binary"
