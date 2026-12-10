#!/usr/bin/env bash
# Use this executable on BOTH nodes, including as server/client.binary in JSON sweeps.
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
profile_prefix="${URMA_TOKEN_PROFILE_PREFIX:-$HOME/urma-token-profile}"
provider="$profile_prefix/lib/urma/liburma-udma.so"
if [[ ! -r "$profile_prefix/lib/liburma.so.0" || ! -r "$provider" ]] ||
   ! grep -aFq 'udma_token_timing_summary version=1' "$provider"; then
    echo "Stage the profiled SDK under $profile_prefix first; see docs/token-profiling-and-control-retest.md" >&2
    exit 1
fi
export LD_LIBRARY_PATH="$profile_prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export UDMA_TOKEN_TIMING=1
exec "${URMA_CMTIME_BIN:-$script_dir/../build/urma_cmtime}" "$@"
