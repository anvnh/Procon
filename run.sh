#!/usr/bin/env sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$root"

if [ -x "$root/.venv/bin/python" ]; then
    python_cmd="$root/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    python_cmd=python3
else
    python_cmd=python
fi

sh "$root/cpp/build.sh"
"$python_cmd" -m unittest discover -s tests -q

if [ "$#" -eq 0 ]; then
    set -- --once
fi

case "$1" in
    solve|roles|rollout|inspect-api|fetch|normalize-api|play-api|roles-api|run-api)
        exec "$python_cmd" -m hexudon "$@"
        ;;
    *)
        exec "$python_cmd" -m hexudon run-api "$@"
        ;;
esac
