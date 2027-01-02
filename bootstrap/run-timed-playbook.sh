#!/bin/sh
# Optional common timed local playbook launch; controller selection unchanged.
set -eu
root=$(CDPATH= cd -P "$(dirname -- "$0")" && pwd -P)
exec python3 -I -B "$root/timed_playbook.py" "$@"
