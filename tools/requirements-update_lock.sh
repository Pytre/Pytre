#!/usr/bin/env bash
# Regenerates requirements-build.lock (pinned versions + hashes) used by the GitHub build workflow.
#   tools/requirements-update_lock.sh                            resolve changes made to requirements*.txt, keep other versions
#   tools/requirements-update_lock.sh --upgrade                  upgrade every dependency
#   tools/requirements-update_lock.sh --upgrade-package fastapi  upgrade a single dependency
set -euo pipefail
cd "$(dirname "$0")/.." # the repository root, next to requirements*.txt

uv pip compile requirements-dev.txt \
    --universal \
    --python-version 3.14 \
    --generate-hashes \
    -o requirements-build.lock \
    "$@"
