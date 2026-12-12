#!/usr/bin/env bash
# Complete original uploads, GET and restart checks; default to one video.
set -euo pipefail
cd "$(dirname "$0")/.."
limit="${1:-1}"
if [[ "$limit" != 1 && "$limit" != 2 ]]; then
  echo 'Usage: bash scripts/verify_real_video.sh [1|2]' >&2
  exit 2
fi
mkdir -p experiment
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
if [[ -f experiment/large-upload-results.json ]]; then
  cp experiment/large-upload-results.json "experiment/large-upload-results.before-$stamp.json"
fi
python3 -u tests/verify_large_uploads.py --limit "$limit" 2>&1 | tee "experiment/real-video-restart-$stamp.log"
