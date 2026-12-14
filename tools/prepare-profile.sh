#!/usr/bin/env bash
# Use an independent copy of the same UMDK source as the target host.
set -euo pipefail
repo="${URMA_REPO:-$HOME/urma-cmtime}"
sdk=$(realpath "${1:?pass the UMDK source root}")
test -f "$sdk/src/urma/lib/urma/core/urma_cp_api.c"
cd "$repo"
profile="${URMA_TOKEN_PROFILE_PREFIX:-$HOME/urma-token-profile}"
if [[ -e "$profile" ]]; then
    echo "Choose a fresh URMA_TOKEN_PROFILE_PREFIX. Already exists: $profile" >&2
    exit 1
fi
work=$(mktemp -d "$HOME/umdk-profile-build-XXXXXX")
echo "Private build: $work"
mkdir "$work/sdk"
cp -R "$sdk/src" "$work/sdk/"
patches=("$PWD/instrumentation/urma_cp_token.patch")
if [[ -f "$work/sdk/src/urma/lib/urma/core/liburma.map" ]]; then
    patches+=("$PWD/instrumentation/urma_cp_token_map.patch")
fi
git -C "$work/sdk" apply "${patches[@]}"
python3 tools/cmtime_patch_udma.py --sdk "$work/sdk" --apply
cmake -S "$work/sdk/src" -B "$work/build" -DBUILD_ALL=disable -DBUILD_URMA=enable -DBUILD_UDMA=enable
cmake --build "$work/build" --target urma BETA_UDMA_SO -j 16
base="$work/build/urma"
mkdir -p "$work/lib/urma"
cp -L "$base/lib/urma/core/liburma.so.0" "$work/lib/"
cp -L "$base/common/liburma_common.so.0" "$work/lib/"
cp -L "$base/hw/udma/liburma-udma.so" "$work/lib/urma/"
nm -D "$work/lib/liburma.so.0" | grep ' T urma_cmtime_token_probe'
grep -aFq 'udma_token_timing_summary version=1' "$work/lib/urma/liburma-udma.so"
if LD_LIBRARY_PATH="$work/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ldd "$work/lib/urma/liburma-udma.so" | grep 'not found'; then
    echo "Missing SDK dependencies" >&2
    exit 1
fi
mkdir "$profile"
cp -R "$work/lib" "$profile/"
echo "Profile ready: $profile"
