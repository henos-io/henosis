#!/usr/bin/env bash
# Builds henosis-canvas-v2 (a sibling checkout) and copies it into the engine package.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
canvas="${HENOSIS_CANVAS_REPO:-$here/../henosis-canvas-v2}"
target="$here/src/henosis/canvas/static"

(cd "$canvas" && pnpm install --frozen-lockfile && pnpm build)
rm -rf "$target"
cp -R "$canvas/dist" "$target"
echo "Canvas $(git -C "$canvas" rev-parse --short HEAD) copied to $target"
