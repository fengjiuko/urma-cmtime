# URMA 与 RDMA 统一建联打点测试步骤

打点函数、计时起止位置和阶段包含关系见 [打点逻辑及函数调用位置](timing-call-sites.md)。

2026-12-10 的 [测试方法复核](rdma-urma-methodology-audit.md) 补充了社区源码对照、
CM 平均值口径、应用队列打点和复测矩阵。本轮新增参数需在双端更新并重新编译后使用。

在服务端 A 和客户端 B 使用同版代码与 SDK。下面用 A 的管理地址
`90.96.13.115` 举例。两端的设备、EID 索引、GID 索引和 RDMA 网络接口按现场填写。
各组测试依次执行，先启动 A，再启动 B。

## 1. 两端更新并编译

首次获取源码时执行下面两条 clone。

```sh
cd ~
git clone https://github.com/fengjiuko/urma-cmtime.git
git clone https://github.com/fengjiuko/rdma-core-hyf.git
```

已有工作副本时，在两端执行以下更新及编译命令。URMA 使用本机安装的 UMDK 开发库。

```sh
git -C ~/urma-cmtime pull --ff-only origin main
git -C ~/rdma-core-hyf pull --ff-only origin master

cmake -S ~/urma-cmtime -B ~/urma-cmtime/build -DCMAKE_BUILD_TYPE=Release
cmake --build ~/urma-cmtime/build -j

cmake -S ~/rdma-core-hyf -B ~/rdma-core-hyf/build \
  -DIN_PLACE=1 -DNO_PYVERBS=1 -DNO_MAN_PAGES=1
cmake --build ~/rdma-core-hyf/build --target cmtime cmtime_tcp -j

git -C ~/urma-cmtime rev-parse HEAD
git -C ~/rdma-core-hyf rev-parse HEAD
~/urma-cmtime/build/urma_cmtime --help
```

核对两端各仓库的提交号一致。URMA 帮助应包含 `--tp-aware` 和
`--segment-bytes`。运行 `urma_admin show` 核对设备与 EID，
通过 `ibv_devinfo`、`ibdev2netdev` 和设备的 GID 表核对 RDMA 配置。

## 2. 固定采样条件

两端先进入统一调度脚本所在仓库，并设置相同批次配置。

```sh
cd ~/urma-cmtime
export COUNT_MIN=2 COUNT_MAX=2 REPEAT=1
export SETTLE=1 COOLDOWN_EVERY=0 TIMEOUT_MS=120000
export TP_AWARE=0 SEGMENT_BYTES=0 VERIFY=0
export LOGDIR="$HOME/cmtime_out/unified-base"
export OUTDIR="$LOGDIR"
```

先按这个配置跑通四条路径。正式采样时，两端将同一组变量改为以下值，再重跑各组。

```sh
export COUNT_MIN=100 COUNT_MAX=100 REPEAT=100
export LOGDIR="$HOME/cmtime_out/unified-n100-r100"
export OUTDIR="$LOGDIR"
```

每端每组得到 10,000 个逐连接样本和 100 个整批样本。阶段 p99 和批量 p99
使用各自的实际样本数。各端固定设备、队列共享方式、CPU 亲和性与负载条件。
如需绑核，可在每条调度命令前添加 `taskset -c 本端CPU编号`，子进程继承亲和性。

## 3. URMA TCP 管理通道

A 执行以下命令。

```sh
DEV=udmac0d1e2 EID_IDX=0 LISTEN_IP=90.96.13.115 \
  bash tools/urma_tcp_run.sh server
```

B 执行以下命令。

```sh
DEV=udmac0d1e2 EID_IDX=0 PEER_IP=90.96.13.115 \
  bash tools/urma_tcp_run.sh client
```

同步脚本通过独立 TCP 端口确认每轮服务端已监听，再启动客户端。
结果写入各端 LOGDIR 下的 `urma-tcp-server.log` 和 `urma-tcp-client.log`。

## 4. URMA UB 管理通道

A 执行以下命令。

```sh
DEV=udmac0d1e2 EID_IDX=0 \
  bash tools/urma_run_pub_jetty.sh server
```

B 执行以下命令。PEER_EID 填 A 选定设备和 EID 索引对应的 EID。

```sh
DEV=udmac0d1e2 EID_IDX=0 SYNC_PEER_IP=90.96.13.115 \
PEER_EID=0000:0000:0001:0200:0010:0000:df00:0200 \
  bash tools/urma_run_pub_jetty.sh client
```

UB 测试的标识交换走公知 Jetty 管理通道。脚本的轮次协调仍使用独立 TCP 连接，
这些协调消息位于被测建联窗口之外。
结果写入 `urma-ub-server.log` 和 `urma-ub-client.log`。

## 5. RDMA TCP 建联

两端都使用同一份 URMA 仓库中的调度脚本，通过 BIN 指定 RDMA 程序。
RDMA 设备和 GID 索引可按各端独立设置，双方选择相互可达的同一 RoCE 版本。

A 执行以下命令。

```sh
BIN="$HOME/rdma-core-hyf/build/bin/cmtime_tcp" \
DEV=mlx5_0 IB_PORT=1 GID_IDX=3 BIND_ADDR=90.96.13.115 \
  python3 tools/cmtime_pair_sweep.py rdma-tcp server
```

B 执行以下命令。

```sh
BIN="$HOME/rdma-core-hyf/build/bin/cmtime_tcp" \
DEV=mlx5_0 IB_PORT=1 GID_IDX=3 SERVER_ADDR=90.96.13.115 \
  python3 tools/cmtime_pair_sweep.py rdma-tcp client
```

脚本自动传入 `-R` 使用共享接收队列，逐阶段执行 QP 创建、属性准备、状态转换和就绪确认。
结果写入 OUTDIR 下的 `rdma-tcp-server.log` 和 `rdma-tcp-client.log`。

比较带业务缓冲区的建联时，在两端设置与 URMA 相同的 `SEGMENT_BYTES` 后重跑本节。
例如，`export SEGMENT_BYTES=4096` 默认分配并清零一个 `4096 × N` 字节共享缓冲区、
注册一次 MR，同步注册结果，再通过 TCP 交换远端地址、长度和 rkey。
双端设置 `SEG_PRE_QP=1` 后改为逐 QP 独立注册，复现历史布局。
这些建立阶段计入 `batch_ready`，注销 MR 和释放缓冲区单列在拆除阶段。
`SEGMENT_BYTES=0` 是默认的纯建联基线。RDMA TCP 和 RDMA CM 都可先用该基线比较。

## 6. RDMA CM 建联

BIND_IF 填各端业务 RDMA 网卡对应的本地网络接口。也可改为
`BIND_ADDR=本端业务RDMA地址`，两项选一项。CONTROLLER_ADDR 为 A 的管理地址。

A 执行以下命令。

```sh
BIN="$HOME/rdma-core-hyf/build/bin/cmtime" \
CONTROLLER_ADDR=90.96.13.115 BIND_IF=enp39s0f0np0 \
  python3 tools/cmtime_pair_sweep.py rdma-cm server
```

B 执行以下命令。

```sh
BIN="$HOME/rdma-core-hyf/build/bin/cmtime" \
CONTROLLER_ADDR=90.96.13.115 BIND_IF=enp39s0f0np0 \
  python3 tools/cmtime_pair_sweep.py rdma-cm client
```

脚本自动传入 `-R -Q -n 1 -P 2`，使用真实 QP、共享接收队列、单工作线程及双节点。
结果写入 `rdma-cm-server.log` 和 `rdma-cm-client.log`。

## 7. URMA TP aware 与 segment 对照

在两端同时设置以下参数，然后按第 3、4 步重跑 URMA 两条路径。

| 组别 | TP_AWARE | SEGMENT_BYTES | LOGDIR 示例 |
| --- | --- | --- | --- |
| 显式 TP | 1 | 0 | `$HOME/cmtime_out/unified-tp-aware` |
| 默认 TP 与业务 segment | 0 | 4096 | `$HOME/cmtime_out/unified-segment` |
| 显式 TP 与业务 segment | 1 | 4096 | `$HOME/cmtime_out/unified-tp-segment` |

例如，测试显式 TP 与 4 KiB segment 时，两端都先执行以下设置。

```sh
export TP_AWARE=1 SEGMENT_BYTES=4096
export SEG_PRE_JETTY=0 TOKEN_ID_MODE=table
export LOGDIR="$HOME/cmtime_out/unified-tp-segment"
```

如需独立收发验证，两端同时设置 `VERIFY=1`。该验证在正式计时结束后执行。
业务 segment 注册、导入、TP 获取、TP 信息交换和 Jetty 绑定均有各自阶段样本。
轮次握手会核对 TP 模式与 segment 大小。

`SEG_PRE_JETTY=0` 让本批 Jetty 共用一个大小为 `SEGMENT_BYTES × N` 的 segment，
对应 UMDK perftest 的默认共享方式。RDMA TCP 默认也采用共享布局。
独立布局对照时，URMA 设置 `SEG_PRE_JETTY=1`，RDMA 设置 `SEG_PRE_QP=1`。
两种布局分别保留结果目录。
`TOKEN_ID_MODE=table` 复用普通 token 分配接口；`entry` 使用
`urma_alloc_token_id_ex(..., multi_seg=0)`，每个 token 注册一个 segment。
旧版 SEG 数据使用逐 Jetty table mode，见 [参数与数据口径审查](umdk-parameter-audit.md)。

## 8. 统一检查与汇总

每组应有 `TOTAL_FAIL=0`，每个正式结果块应以 `timing_end status=ok` 结束。
URMA 六个基础阶段应满足 ok=N、failed=0、skipped=0。
RDMA 应输出真实 QP 的 `qp_conn` 结果组。

把 A 的各组原始日志复制到 B 上对应目录的 `server/` 子目录。
在 B 上运行以下命令可保留原始日志名。

```sh
mkdir -p "$LOGDIR/server"
scp h30086230@90.96.13.115:"$LOGDIR/*.log" "$LOGDIR/server/"
python3 tools/cmtime_compare.py "$LOGDIR"/*.log "$LOGDIR/server"/*.log \
  --out "$LOGDIR/report"
```

上面的 scp 假定两端用户名和 LOGDIR 绝对路径相同，按实际登录方式与 A 的路径填写。
汇总默认基线与 TP/segment 组时，可在同一条 compare 命令中列出多个组的日志。

`samples.csv` 保存原始纳秒样本。`summary.csv` 按模式、端别、连接数、
TP 模式、segment 大小、共享接收队列和线程数分组，输出 p50、p99 及样本数。

- 跨四条基线比较，选择 segment_bytes=0、shared_receive=1、threads=1。
- 总体就绪比较选 scope=batch、metric=batch_ready。
- 本地操作比较选 scope=call，并按统一 metric 对照。
- CM 的 cm_connect 为 inclusive 父窗口，RTR/RTS 和 establish 作为内部阶段展示。
- 对比带业务缓冲区的结果，选择相同的 `segment_bytes > 0`。RDMA TCP 的
  `register_mr` 和 URMA 的 `register_seg` 统一为 `memory_register`，
  描述符交换统一为 `memory_exchange`。RDMA CM 的 MR 注册仍标为 `not_measured`。

起止边界及字段定义见 [统一输出说明](../tools/README.md)。
