#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ${1:-} == --e2e ]]; then
    shift
    image=${PEERTUBE_IMAGE:-peertube-local}
    docker=(docker)
    if ! docker info >/dev/null 2>&1; then
        docker=(sudo -n docker)
    fi
    exec "${docker[@]}" run --rm --network none --shm-size=1g --memory=4g \
        -v "$PWD/../solution:/app/solution:ro" \
        -v "$PWD:/app/tests:ro" \
        "$image" node tests/verify_workflows.cjs "$@"
fi
mkdir -p ../experiment
if [[ ${1:-} == --live ]]; then
    shift
    exec python3 verify_live.py "$@"
fi
python3 verify.py
python3 verify_media.py
python3 verify_playback.py
python3 verify_following.py
python3 verify_upload_boundaries.py
