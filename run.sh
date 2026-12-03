#!/usr/bin/env sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

cd "$root"
if command -v python3 >/dev/null 2>&1; then
    python_cmd=python3
elif command -v python >/dev/null 2>&1; then
    python_cmd=python
elif [ -x "$root/.venv/bin/python" ]; then
    python_cmd="$root/.venv/bin/python"
else
    echo "python3 or python is required" >&2
    exit 1
fi

run_tests=0
arg_count=$#
i=0
while [ "$i" -lt "$arg_count" ]; do
    arg=$1
    shift
    if [ "$arg" = "--test" ]; then
        run_tests=1
    else
        set -- "$@" "$arg"
    fi
    i=$((i + 1))
done

sh "$root/cpp/build.sh" --if-needed

if [ "$run_tests" -eq 1 ]; then
    "$python_cmd" -m unittest discover -s tests -q
    if [ "$#" -eq 0 ]; then
        exit 0
    fi
fi

if [ "$#" -eq 0 ]; then
    set -- --once
fi

case "$1" in
solve | roles | rollout | inspect-api | fetch | normalize-api | play-api | roles-api | run-api)
    exec "$python_cmd" -m hexudon "$@"
    ;;
*)
    exec "$python_cmd" -m hexudon run-api "$@"
    ;;
esac
