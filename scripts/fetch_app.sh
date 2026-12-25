#!/bin/sh
# Fetch the application at the pinned commit into .app/. Tests use it; the images fetch their own copy.
set -eu
cd "$(dirname "$0")/.."
. deploy/pins.env
if [ "$(git -C .app rev-parse HEAD 2>/dev/null || true)" != "$APP_COMMIT" ]; then
  rm -rf .app
  git init -q .app
  git -C .app fetch -q --depth 1 "$APP_REPO" "$APP_COMMIT"
  git -C .app -c advice.detachedHead=false checkout -q FETCH_HEAD
fi
test "$(git -C .app rev-parse HEAD)" = "$APP_COMMIT"
