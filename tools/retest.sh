#!/usr/bin/env bash
# Run on both nodes. Set URMA_REPO and RDMA_REPO if checkouts are elsewhere.
set -euo pipefail
role=${1:?server or client}
task=${2:?matrix, smoke, cm, baseline, api or provider}
case "$role" in server|client) ;; *) exit 2;; esac
cd "${URMA_REPO:-$HOME/urma-cmtime}"
rdma=${RDMA_REPO:-$HOME/rdma-core-hyf}
if [[ -z ${RDMA_REPO:-} && ! -d $rdma ]]; then rdma="$HOME/rdma-core"; fi
profile=${URMA_TOKEN_PROFILE_PREFIX:-$HOME/urma-token-profile}
export SYNC_PEER_IP=${SYNC_PEER_IP:-90.96.13.115}
export CONTROLLER_ADDR=${CONTROLLER_ADDR:-$SYNC_PEER_IP}
export BIND_IF=${BIND_IF:-enp39s0f0np0}
export DEV=${DEV:-udmac0d1e2} EID_IDX=${EID_IDX:-0}
export LISTEN_IP=${LISTEN_IP:-192.168.100.115} PEER_IP=${PEER_IP:-192.168.100.115}
export TP_AWARE=${TP_AWARE:-1} SEG_PRE_JETTY=${SEG_PRE_JETTY:-1} TOKEN_ID_MODE=${TOKEN_ID_MODE:-table}
export VERIFY=${VERIFY:-0} TP_MATRIX=0
export SETTLE=${SETTLE:-2} COOLDOWN_EVERY=0 SYNC_MODE=tcp
unset BIND_ADDR URMA_API_TIMING UDMA_TOKEN_TIMING
case "$task" in
  matrix) counts="${COUNTS:-1 10 100}"; export REPEAT=${REPEAT:-30} TP_MATRIX=1 ;;
  smoke) counts="1"; export REPEAT=2 ;;
  cm) counts="1 10 25 51 100"; export REPEAT=${REPEAT:-30} ;;
  baseline|api|provider) counts="1 10 100"; export REPEAT=${REPEAT:-30} ;;
  *) echo "Unknown task $task" >&2; exit 2 ;;
esac
if [[ $task == api || $task == provider ]]; then
  export LD_LIBRARY_PATH="$profile/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  export URMA_API_TIMING=1
  nm -D "$profile/lib/liburma.so.0" | grep ' T urma_cmtime_token_probe'
  ldd build/urma_cmtime | grep -F "$profile/lib/liburma.so.0"
  if [[ $task == provider ]]; then
    grep -aFq 'udma_token_timing_summary version=1' "$profile/lib/urma/liburma-udma.so"
    export UDMA_TOKEN_TIMING=1
  fi
fi
mkdir -p "$HOME/cmtime_out"
out=$(mktemp -d "$HOME/cmtime_out/$task-$role-XXXXXX")
echo "Results: $out"
export LOGDIR="$out" OUTDIR="$out"
export BASE_PORT=18515
urma_bytes=${SEGMENT_BYTES:-4096}
run_one() {
    local mode=$1 n=$2 threads=$3
    export COUNT_MIN=$n COUNT_MAX=$n CM_THREADS=$threads
    export LOGFILE="$mode-$role-n$n-t$threads.log"
    if [[ $mode == rdma-cm ]]; then
        export BIN="$rdma/build/bin/cmtime" SEGMENT_BYTES=0
    else
        export BIN="$PWD/build/urma_cmtime" SEGMENT_BYTES="$urma_bytes"
    fi
    python3 tools/cmtime_pair_sweep.py "$mode" "$role" > "$out/$LOGFILE.console" ||
        { tail -30 "$out/$LOGFILE.console"; return 1; }
    grep 'TOTAL_FAIL=0' "$out/$LOGFILE"
    BASE_PORT=$((BASE_PORT+REPEAT*(1+5*TP_MATRIX)+101))
    export BASE_JETTY_ID=$((${BASE_JETTY_ID:-21115}+REPEAT*(1+5*TP_MATRIX)+101))
}
if [[ $task == cm || $task == smoke ]]; then
    for threads in 1 4; do
        for n in $counts; do run_one rdma-cm "$n" "$threads"; done
    done
fi
if [[ $task == matrix ]]; then
    for proto in ${PROTOCOLS:-tcp ub}; do
        case "$proto" in tcp|ub) ;; *) echo "Expected tcp or ub" >&2; exit 2;; esac
        for n in $counts; do run_one "urma-$proto" "$n" 1; done
    done
elif [[ $task != cm ]]; then
    for n in $counts; do run_one urma-tcp "$n" 1; done
fi
python3 tools/cmtime_compare.py "$out"/*.log --out "$out/report"
if [[ $task == provider ]]; then
    python3 tools/cmtime_token_report.py "$out"/*.log --require-parent --out "$out/provider"
fi
echo "Results: $out"
