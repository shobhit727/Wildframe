#!/usr/bin/env bash
# Pull Docker images ONE AT A TIME with retry and backoff.
# Docker Hub answers 429 to anonymous clients that pull in parallel, so never
# fan this out. Images that are already present are skipped.
#
# usage: pull_images.sh IMAGE [IMAGE ...]
# exit:  0 every image present, 1 at least one image could not be pulled
set -uo pipefail
[ $# -gt 0 ] || { echo "usage: pull_images.sh IMAGE [IMAGE ...]" >&2; exit 2; }
TRIES="${PULL_TRIES:-6}"; BACKOFF="${PULL_BACKOFF:-45}"
rc=0
for img in "$@"; do
  ok=0
  for t in $(seq 1 "$TRIES"); do
    if docker image inspect "$img" >/dev/null 2>&1; then echo "  image present  $img"; ok=1; break; fi
    log="$(mktemp)"
    if docker pull -q "$img" >"$log" 2>&1; then echo "  image pulled   $img"; ok=1; rm -f "$log"; break; fi
    echo "  pull $img try $t/$TRIES failed: $(head -c 160 "$log" | tr '\n' ' ')" >&2
    rm -f "$log"; [ "$t" -lt "$TRIES" ] && sleep "$BACKOFF"
  done
  [ "$ok" = 1 ] || { echo "  FAILED to pull $img" >&2; rc=1; }
done
exit "$rc"
