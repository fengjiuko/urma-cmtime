# Token 分段定位与 TCP/UB 管理通道复测

本轮增加 UDMA provider 分段计时及解析工具，并核对12月10日的采集方法。
provider 补丁随本仓库保存，适配基线见
[provider-base.json](../instrumentation/provider-base.json)。

## 新打点

| 字段 | 起止位置 | 统计对象 |
| --- | --- | --- |
| calloc | provider 中 calloc 前后 | 用户态 token 对象分配 |
| ummu | ummu_allocate_tid 前后 | UMMU TID 分配 |
| token_cmd | urma_cmd_alloc_token_id 前后 | token 命令函数，内部包含 alloc_token ioctl |
| total | provider 公共分配函数进入分配路径到返回前 | 子项及剩余 provider 工作 |
| other | total 减上述三个子项 | 阶段间工作，失败时也可包含回滚 |

每段记录 CLOCK_MONOTONIC 墙钟和 CLOCK_THREAD_CPUTIME_ID 线程 CPU 时间，
单位为整数纳秒。wall−CPU 包含阻塞和调度等待；具体等待点再结合调度/驱动跟踪定位。

UDMA_TOKEN_TIMING=1 才开启。每次调用只采样并写进程内缓冲区，provider卸载/
进程正常退出时统一输出 stderr，逐次stdio位于正式计时之后。
容量8192条；溢出、缺尾、时钟失败会使解析工具报错。
诊断开启与关闭分别保存结果，性能组使用关闭状态。

记录 PID、TID、序号、table/entry、阶段、返回码和最终 errno。
benchmark 标记 startup / warmup / measure / verify / shutdown，解析默认只取 measure。
解析核对共享/独立布局的分配次数，并可验证外层 alloc_token_id 覆盖 provider 窗口。

## 两端构建和部署

以下在115、116两端各执行一次。保留 SDK 提交、包版本、库路径和 SHA-256。
SDK源码、构建目录与已安装核心库使用同版。SDK_SRC、SDK_BUILD、NEW_PROVIDER 按现场填写。

```sh
cd ~/urma-cmtime
git pull --ff-only origin main
python3 -m unittest discover -s tests -v
cmake --build build -j 16

SDK_SRC=/path/to/matching/umdk
SDK_BUILD=/path/to/existing/umdk-build
python3 tools/cmtime_patch_udma.py --sdk "$SDK_SRC" --check
python3 tools/cmtime_patch_udma.py --sdk "$SDK_SRC" --apply
cmake --build "$SDK_BUILD" --target BETA_UDMA_SO -j 16
find "$SDK_BUILD" -type f -name liburma-udma.so
```

补丁工具校验上下文，重复应用报告 already applied，源文件不匹配时报错。
修改 udma_u_tid.c 并新增 udma_token_timing.h，UMMU与内核接口沿用原有调用。
源码补丁见 [udma_u_tid.patch](../instrumentation/udma_u_tid.patch)。

独立 SDK 目录用于诊断。URMA 根据实际加载的 liburma 所在目录扫描相邻的 urma/
子目录，所以核心库与新provider需要放在以下层次。本基线核心库 SONAME 为 liburma.so.0。

```sh
set -euo pipefail
cd ~/urma-cmtime
NEW_PROVIDER=/path/from/find/liburma-udma.so
CORE_SO=$(ldd build/urma_cmtime | awk '$1 ~ /^liburma\.so/ {print $3}')
test -f "$CORE_SO"
readelf -d "$CORE_SO" | grep SONAME
grep -aFq 'udma_token_timing_summary version=1' "$NEW_PROVIDER"

PROFILE_PREFIX="$HOME/urma-token-profile"
test ! -e "$PROFILE_PREFIX"    # 首次创建；已有目录先保留对应版本
mkdir -p "$PROFILE_PREFIX/lib/urma"
cp -L "$CORE_SO" "$PROFILE_PREFIX/lib/liburma.so.0"
ln -s liburma.so.0 "$PROFILE_PREFIX/lib/liburma.so"
cp "$NEW_PROVIDER" "$PROFILE_PREFIX/lib/urma/liburma-udma.so"
sha256sum "$PROFILE_PREFIX/lib/liburma.so.0" "$PROFILE_PREFIX/lib/urma/liburma-udma.so"
LD_LIBRARY_PATH="$PROFILE_PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ldd build/urma_cmtime
```

依赖的 libummu、liburma_common 等由同版已安装SDK提供。原环境需要额外的
LD_LIBRARY_PATH时保留该设置。wrapper默认使用 $HOME/urma-token-profile，也可设置
URMA_TOKEN_PROFILE_PREFIX；通过SSH调度时两端采用默认目录最方便。
tools/cmtime_token_run.sh 检查核心库、provider和profile标记，再设置路径与诊断开关。

## Token 最小复测

先固定 TCP、N=1、逐Jetty table，重复5轮冒烟；再对 N=1/10/100 各30轮。
每个N在双端设置COUNT_MIN=COUNT_MAX，并使用独立结果目录。
随后对照 SEG_PRE_JETTY=0/1、TOKEN_ID_MODE=table/entry、TCP/UB。

两端均设置：

```sh
cd ~/urma-cmtime
export BIN="$PWD/tools/cmtime_token_run.sh"
export DEV=udmac0d1e2 EID_IDX=0 TP_AWARE=1
export SEGMENT_BYTES=4096 SEG_PRE_JETTY=1 TOKEN_ID_MODE=table
export COUNT_MIN=1 COUNT_MAX=1 REPEAT=5 SETTLE=2 VERIFY=0
export SYNC_PEER_IP=90.96.13.115
export LOGDIR="$HOME/cmtime_out/token-tcp-pj-table-N1"
```

115服务端先启动，116客户端随后启动：

```sh
# 115
LISTEN_IP=192.168.100.115 python3 tools/cmtime_pair_sweep.py urma-tcp server
# 116
PEER_IP=192.168.100.115 python3 tools/cmtime_pair_sweep.py urma-tcp client
```

UB保持同样资源，只更换模式与管理寻址；设置新的LOGDIR：

```sh
# 115
python3 tools/cmtime_pair_sweep.py urma-ub server
# 116
PEER_EID=::1:200:10:0:df00:200 python3 tools/cmtime_pair_sweep.py urma-ub client
```

成功日志应同时出现 token_timing_context、外层 stage_samples_ns alloc_token_id、
measure阶段 udma_token_timing 与零丢失的 udma_token_timing_summary。
每进程独立布局应有N条measure分配，shared布局应有1条。

收齐两端原始日志，分开命名，保留PID上下文后解析：

```sh
python3 tools/cmtime_token_report.py \
  /path/to/115-token.log /path/to/116-token.log \
  --require-parent --out results/token-split
```

输出 token-samples.csv、token-summary.csv、parent-checks.csv、token-report.md。
parent-checks的差值涵盖外层URMA包装与采样/缓冲记录开销。
若慢在ummu，继续检查UMMU分配/等待；若慢在token_cmd，继续检查alloc_token ioctl；
若wall显著超过CPU，优先补调度与off-CPU跟踪。

## 当前 TCP/UB 步骤的发现

| 检查项 | 12月10日配置 | 解释 |
| --- | --- | --- |
| TCP/UB作用 | --mgmt-proto选择管理通道 | 两组业务端点均是URMA RC/RTP |
| 负载 | 每档1个进程对，重复1次，档间静置2秒 | 有限批次建联；持续数据负载需独立施加 |
| 背景负载记录 | 步骤未记录负载启动、持续时间与吞吐 | 复测保存负载起止及逐轮覆盖证据 |
| 业务数据 | 采集阶段建资源与交换控制信息 | --verify只在计时后额外检查一对端点 |
| 本地慢项 | 每Jetty独立table token，约8.4–8.5ms/次 | 两组进入相同provider分配路径 |
| 表格保留项 | 本地阶段均值 | 管理差异还需exchange、sync和batch_ready原始窗口 |
| UB管理实现 | 最大4096B/块，串行请求响应，等待发送完成 | 控制交换在途窗口为1，可用多进程对增加并发 |
| 顺序 | 现有步骤未记录TCP/UB逐轮交替 | 新复测按ABBA交替，降低时间漂移影响 |

客户端token跨规模中位数为TCP 8502.020µs、UB 8423.912µs，约差0.92%。
这是同一个本地token API在两组采集中的差异。
管理通道比较应拆分本地API、交换、同步与对端等待。
例如某组控制窗口占完成时间2%时，将该窗口缩短50%对应约1%整体改善；
实际占比由新采集的批次窗口计算。

N=100、逐Jetty布局时，每方向Jetty描述符2400B，segment描述符4400B，TP描述符1200B，
另有阶段状态消息。44B的segment描述符在N=94时超过4096B，UB会拆成两次串行交换。
新增 control_exchange_plan 记录实际字节数与块大小，便于核对N=93/94附近的曲线。

## 管理通道并发复测

关闭诊断。先noSEG排除业务token分配，再shared4K统一共享布局。
每组N=1/10/100，P=1/4/16并发进程对，每档30轮。
生成器为TCP/UB生成相同资源、重复次数与并发度的配置。

在116调度机执行。--binary是两端同路径的普通二进制；--cpus可填现场确认的16个
设备本地NUMA CPU，两个节点分别核对拓扑。

```sh
cd ~/urma-cmtime
unset UDMA_TOKEN_TIMING UDMA_TOKEN_TIMING_PHASE
python3 tools/cmtime_control_matrix.py \
  --server-ssh h30086230@90.96.13.115 \
  --server-ip 192.168.100.115 --server-eid ::1:200:10:0:df00:200 \
  --device udmac0d1e2 --eid-index 0 \
  --binary "$HOME/urma-cmtime/build/urma_cmtime" --out control-configs
python3 tools/cmtime_sweep.py control-configs/tcp-noSEG.json --dry-run
python3 tools/cmtime_sweep.py control-configs/ub-noSEG.json --dry-run

# TCP / UB / UB / TCP，每次使用新目录。
python3 tools/cmtime_sweep.py control-configs/tcp-noSEG.json --out runs/tcp-A1
python3 tools/cmtime_sweep.py control-configs/ub-noSEG.json --out runs/ub-B1
python3 tools/cmtime_sweep.py control-configs/ub-noSEG.json --out runs/ub-B2
python3 tools/cmtime_sweep.py control-configs/tcp-noSEG.json --out runs/tcp-A2
python3 tools/cmtime_report.py runs/tcp-A1 runs/ub-B1 runs/ub-B2 runs/tcp-A2 \
  --out results/control-noSEG
```

shared4K使用对应配置重复同一顺序。比较summary.csv的slowest_batch_ready_us、
exchange_ids_us、exchange_segments、exchange_tps、sync_*，再看local_setup。
分别保留每端与最慢端批次统计，同时记录CPU、上下文切换、设备NUMA、吞吐与拥塞/丢包计数。

若目标是数据面的高负载收益，在上述对照期间独立运行持续业务负载，固定操作类型、
消息大小、并发、CPU/NUMA与链路，采样前确认吞吐非零且负载稳定。
可使用已有urma_multi_bw.sh或现场负载控制程序，采用与本测量不同的管理端口；
start/stop hook可管理整个场景。场景名只标识数据，写成write-load本身不会启动业务。
已有脚本默认DURATION=20秒，COUNTS还会逐档变化。背景负载实验应固定COUNTS，
持续时间覆盖完整采集，并保存吞吐日志；原99档仅静置时间就接近200秒。
URMA perftest的--mgmt_proto同样只切换管理通道；业务UB与业务TCP的吞吐比较需另用
对应的数据面基准，单独保存结果。

## 已执行的本地验证

Linux验证覆盖25项测试，包括实际provider源码应用补丁后配合依赖桩的C编译、UMMU/token命令
分别注入8.4ms、CPU/墙钟分离、失败回滚与errno保持、并发记录、缓冲溢出、时钟失败和
解析拒错；原48组生命周期组合回归通过，benchmark的SDK实库编译通过。
本地没有UDMA设备；115的SSH检查返回connection closed，新增实测分段按上述双端步骤采集。
