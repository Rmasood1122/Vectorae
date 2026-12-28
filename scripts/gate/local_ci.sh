#!/usr/bin/env bash
# Run the required CI jobs on this machine, from the workflow files themselves,
# and record the result for `safe_merge.sh <PR> --local-ci`.
# All logic and the full explanation: scripts/gate/local_ci.py.
set -euo pipefail
exec python3 "$(dirname "$0")/local_ci.py" "$@"
