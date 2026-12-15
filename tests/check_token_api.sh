#!/usr/bin/env bash
# Build a private liburma copy. No system install or hardware required.
set -euo pipefail
ulimit -c 0
root="$(cd "$(dirname "$0")/.." && pwd)"
sdk="$(realpath "${1:?pass the UMDK source root}")"
out="$(realpath -m "${2:?pass a new build directory}")"
mkdir "$out"
mkdir -p "$out/src/urma/lib/urma"
cp -R "$sdk/src/urma/common" "$out/src/urma/"
cp -R "$sdk/src/urma/lib/urma/core" "$out/src/urma/lib/urma/"
patches=("$root/instrumentation/urma_cp_token.patch")
if [[ -f "$out/src/urma/lib/urma/core/liburma.map" ]]; then
    patches+=("$root/instrumentation/urma_cp_token_map.patch")
fi
GIT_CEILING_DIRECTORIES="$(dirname "$out")" git -C "$out" apply "${patches[@]}"
cat > "$out/CMakeLists.txt" <<'EOF'
cmake_minimum_required(VERSION 3.16)
project(token_check VERSION 0.0.1 LANGUAGES C)
if(CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64")
    add_compile_options(-msse4.2)
    add_compile_definitions(UB_ARCH_X86_64)
elseif(CMAKE_SYSTEM_PROCESSOR MATCHES "aarch64|arm64")
    add_compile_definitions(UB_ARCH_AARCH64)
endif()
add_subdirectory(src/urma/common)
add_subdirectory(src/urma/lib/urma/core)
EOF
cmake -S "$out" -B "$out/build" -DCMAKE_BUILD_TYPE=Release
cmake --build "$out/build" --target urma -j4
core="$out/src/urma/lib/urma/core"
lib="$out/build/src/urma/lib/urma/core"
cmake -S "$root" -B "$out/benchmark" -DURMA_INCLUDE_DIR="$core/include" \
    -DURMA_LIBRARY="$lib/liburma.so" -DCMAKE_BUILD_TYPE=Release
cmake --build "$out/benchmark" -j4
gcc -O2 -std=gnu11 -D_GNU_SOURCE -DHAVE_URMA_ALLOC_TOKEN_ID_EX -Wall -Wextra -Werror \
    -I"$core" -I"$core/include" -I"$out/src/urma/common/include" \
    -ffunction-sections -fdata-sections -Wl,--gc-sections \
    "$root/tests/fixtures/token_api_harness.c" "$root/src/control.c" \
    -L"$lib" -Wl,-rpath,"$lib" -lurma -o "$out/check"
"$out/check" > "$out/pairs.csv"
python3 - "$out/pairs.csv" <<'PY'
import csv, statistics, sys
from collections import defaultdict
groups = defaultdict(list)
with open(sys.argv[1]) as stream:
    for row in csv.DictReader(stream):
        key = tuple(int(row[k]) for k in ('entry','per_jetty','injected_ns','armed'))
        groups[key].append((int(row['outer_ns']),int(row['inner_ns'])))
for key,pairs in groups.items():
    print('entry/per_jetty/injected_ns/armed', key, 'n', len(pairs),
          'outer median ns', statistics.median(a for a,b in pairs))
    if key[-1]:
        gap = sorted(a-b for a,b in pairs)
        print('inner median ns', statistics.median(b for a,b in pairs),
              'gap p50/p99 ns', gap[(len(gap)-1)//2], gap[len(gap)-1-len(gap)//100])
PY

gcc -O2 -std=gnu11 -D_GNU_SOURCE -Wall -Werror -I"$core/include" -I"$root/src" \
    "$root/tests/fixtures/window_provider.c" "$root"/src/*.c -Wl,--wrap=endpoint_open \
    -L"$lib" -Wl,-rpath,"$lib" -lurma -o "$out/window_check"
python3 -B "$root/tests/check_windows.py" "$out/window_check"
