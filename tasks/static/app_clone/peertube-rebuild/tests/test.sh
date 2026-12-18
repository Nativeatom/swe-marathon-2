#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 verify.py
python3 verify_media.py
python3 verify_playback.py
python3 verify_following.py
