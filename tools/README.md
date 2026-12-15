# urma_cmtime 批量测试与时延分析

token provider分段采集使用 cmtime_patch_udma.py、cmtime_token_run.sh 和
cmtime_token_report.py。TCP/UB并发配置由 cmtime_control_matrix.py 生成，
详细构建、加载与复测见 [Token分段定位与管理通道复测](../docs/token-profiling-and-control-retest.md)。

每个场景运行 `connections × process_pairs × repeats` 的参数组合。`connections` 是每个进程在一批中创建的 Jetty 对数，`process_pairs` 是同一轮并行运行的服务端和客户端进程对数。因此 `connections=100`、`process_pairs=4` 的一轮会同时调度 4 对进程，共测 400 对 Jetty。每个 `urma_cmtime` 进程仍按自己的阶段顺序执行。

## 配置与运行

在 Linux 调度机上使用 Python 3.9+，两端准备可执行的 `urma_cmtime`。服务端需要 `ss`，两端需要 GNU `timeout`，配置 CPU 列表时需要 `taskset`。设置 SSH 的一端使用已配置的免交互登录和主机密钥。省略 `ssh` 则在调度机本地执行。管理 TCP 端口需要对客户端可达。

复制 [示例配置](cmtime_sweep.example.json)，填写两端的设备、EID 索引和可执行文件路径。`server.address` 是客户端访问地址，`server.bind` 可指定单独的监听地址。可选 `cpus` 列表按进程序号绑核，每端需要至少为最大并发数提供对应数量的不同 CPU。相对的本地可执行文件路径以调度机当前工作目录为基准。

```sh
cp tools/cmtime_sweep.example.json cmtime.local.json
# 填好配置后预览轮次和管理端口
python3 tools/cmtime_sweep.py cmtime.local.json --dry-run
# 在空载条件下运行 idle 场景
python3 tools/cmtime_sweep.py cmtime.local.json --scenario idle --out runs/idle
```

脚本为所有配置轮次预分配端口，用 `ss` 等待服务端监听后启动对应客户端。调度终端实时显示两端的输出，每行用 `[server-001]` 或 `[client-001]` 标记角色及进程编号。各轮原始日志、端口、配置及进程退出码保存在结果目录。默认一轮失败就停止，使用 `--keep-going` 可以继续剩余轮次。每次测试使用新的结果目录。

配置 `"live_metrics": true` 后，脚本会给两端的 `urma_cmtime` 传入 `--live-metrics`。终端会在正式批次各阶段结束时打印 `ok`、`failed`、`skipped` 和 `min_us`、`avg_us`、`max_us`、`sum_us`、`total_us`，也会打印端点交换和批量就绪的耗时。启用前在两端重新构建 `urma_cmtime`。跨场景比较批量就绪时间时保持该设置一致。报告脚本使用最终统计表生成 CSV 和图表。

### 公知 Jetty 批测

复制 [UB 管理通道示例](cmtime_sweep.ub.example.json)，填写两端实际的
`device`、`eid_index` 和二进制路径。管理端点默认复用本地设备与
EID 索引，可选 `mgmt_addr` 用于单独指定本地管理 EID。配置 `mgmt_proto` 为 `ub`，
`server.address` 为服务端管理 EID，`base_jetty_id` 为首个应用公知
Jetty ID。脚本为每个进程对、每个轮次分配独立 ID，并等待服务端日志中的
`Listening on UB control` 就绪消息后启动客户端。
每个进程持有一对管理 Jetty，并行进程对使用各自的管理资源。

```sh
cp tools/cmtime_sweep.ub.example.json cmtime.ub.json
# 填写两端实际配置后执行。
python3 tools/cmtime_sweep.py cmtime.ub.json --dry-run
python3 tools/cmtime_sweep.py cmtime.ub.json --out runs/ub
python3 tools/cmtime_report.py runs/tcp runs/ub --out runs/compare
```

CSV 与瓶颈报告记录 `mgmt_proto`，图例同时展示场景和管理通道，
可在相同连接数、进程对数和业务场景下比较 TCP 与 UB。
配置顶层可设置 `"tp_aware": true`、`"segment_bytes": 4096`，会向双端传入
`--tp-aware --segment-bytes 4096`。默认值为 false 和 0。调度记录、CSV 和图例保留
这两项配置，报告按各自配置聚合。对照自动 TP 与显式 TP 时使用独立结果目录。
新日志还保留 `stage_batch_ns`，对应 segment/TP 交换和各阶段同步的整批耗时。
配置可设置 `"seg_pre_jetty": true` 逐 Jetty 注册内存，默认 false 使用共享 segment。
`"token_id_mode": "table"` 是默认的普通接口，`"entry"` 使用 SDK 扩展接口。
配对扫测的同名环境变量为 `SEG_PRE_JETTY=0|1` 和 `TOKEN_ID_MODE=table|entry`。
扫测握手、CSV 和图例均保留布局与 token 模式，历史 SEG 日志按逐 Jetty table mode 读取。
共享 segment 的内存阶段只有一个样本，`stages.csv` 和统一报表用 `batch_call` 标记。
这些批量指标在 `summary.csv` 中按跨轮样本计算 p50/p99。
历史日志按 TCP 处理。UB 批测的管理寻址和就绪检查均使用 EID、Jetty ID
和进程日志。

## 业务场景

已有业务在运行时，使用 `--scenario` 选择对应场景，在不同条件下分别采集并合并报告。示例中的 `write-load` 场景用于已经启动写入业务的环境，场景名只用于标识数据。若使用已有的 `urma_multi_bw.sh` 产生背景负载，可固定 `COUNTS`，让业务覆盖完整采集时间，并使用与 cmtime 不同的 TCP 管理端口。

```sh
# 在目标写入业务稳定运行时采集
python3 tools/cmtime_sweep.py cmtime.local.json --scenario write-load --out runs/write-load
```

也可在场景内配置成对的 `start`、`stop` 和可选 `settle_s`，自动完成一组业务的启停。启停命令是调度机上执行的参数列表，可调用现场已有的控制脚本。启动命令应在提交后台任务后返回，停止命令应支持部分启动后的清理。两条命令各自受 `hook_timeout_s` 限制，默认 60 秒。

```json
{
  "name": "write-load",
  "connections": [16, 64, 100, 256],
  "process_pairs": [1, 2, 4],
  "repeats": 3,
  "start": ["/opt/bench/workload-control", "start", "write"],
  "stop": ["/opt/bench/workload-control", "stop", "write"],
  "settle_s": 5
}
```

## 绘图与分析

报告可在 Linux 或 Windows 上生成，绘图使用 Matplotlib。在有此依赖的 Python 环境中运行以下命令。只需 CSV 和 Markdown 时可加 `--no-plot`。

```sh
python3 -m pip install -r tools/requirements.txt
python3 tools/cmtime_report.py runs/idle runs/write-load --out runs/report

# 从包含一次服务端和一次客户端的已有记录独立生成报告
python3 tools/cmtime_report.py --transcript ../test_result.md --label recorded-100 --out runs/recorded
```

| 输出 | 内容 |
| --- | --- |
| `rounds.csv` | 轮次是否双端完整成功、失败或未执行的原因 |
| `processes.csv` | 双端进程的连接就绪、标识交换和初始化耗时、连接速率及收发验证结果 |
| `stages.csv` | 各进程逐阶段计数、p50、p99、均值和整阶段耗时 |
| `summary.csv` | 同场景、并发配置和端别的合并分位数、样本数和有效轮次 |
| `memory.csv` | 各进程缓冲区管理的逐次耗时及操作状态 |
| `memory_summary.csv` | 按用途、字节数、端别和测试配置聚合的内存操作 p50 和 p99 |
| `bottlenecks.md` | 每个配置的最慢建连步骤、最慢拆连步骤和批量就绪数据 |
| `plots/*.png` | 固定一维并发参数，沿另一维比较场景。区分服务端和客户端 |

阶段分位数由完整成功轮次的原始纳秒样本合并后直接计算。终端显示每进程的分位数，原始样本保存在轮次日志。历史日志仍可导入，缺少逐次样本的配置在阶段分位数列留空，并保留阶段均值。批量就绪图先按每轮、每端取并发进程的 `batch_ready_us` 最大值，再对这些轮次值取分位数。支持原始样本的配置分别输出 p50 和 p99 图。

`percentile_samples` 是分位数的实际样本数，`p99_tail_samples` 是排序后 p99 秩之后的样本数。小批次和每进程只执行一次的 segment 操作尤其需要多轮采样。固定并发配置，采集约 1,000 个样本时，p99 秩之后约有 10 个样本。判断复现性时同时看不同轮次的结果。

图表和报表的测量值均来自 `urma_cmtime`。业务启停日志只用于排查调度状态。

## URMA、RDMA TCP、RDMA CM 统一输出

新版三个程序在正式结果后输出 `timing_begin`、纳秒样本及 `timing_end`。
URMA 的 `mode=tcp/ub` 表示管理通道，业务端点均使用 RC/RTP Jetty。
RDMA 的 `mode=tcp/cm` 表示手动 verbs 配合 TCP 交换，或 RDMA CM 建联。

双端重新编译后，保存各进程的完整原始日志，再合并分析。

```sh
python3 tools/cmtime_compare.py urma-tcp-client.log urma-ub-client.log \
  rdma-tcp-client.log rdma-cm-client.log --out runs/unified
```

输出 `samples.csv` 保留纳秒整数、来源、结果块和样本编号。
`summary.csv` 使用相同配置下的原始样本计算 p50、p99、样本数和有效结果块数。
配置包括 stack、mode、端别、结果组、连接数、TP 模式、segment 大小、
共享接收队列设置和工作线程数。URMA 使用 `version=2`，解析器兼容完整的 URMA 和 RDMA `version=1` 日志。
RDMA 的真实 QP 结果组为 `qp_conn`，模拟 QP 的 `cm_conn` 和普通 socket 另有组标识。

| 字段 | 含义 |
| --- | --- |
| `phase` | 寻址、端点准备、内存、信息交换、传输建立、同步、总窗口或拆除 |
| `metric` | 用于横向对照的统一名称，例如 endpoint_create、rtr_attr、ready_sync |
| `operation` | 实际操作，例如 create_jetty、create_qp、rdma_init_qp_attr 对应的 rtr_qp_attr |
| `scope` | call 为单次本地操作，async 为提交到异步完成，batch 为整批墙钟 |
| `relation / parent` | leaf 标记子操作，inclusive 标记包含内部工作的窗口，parent 指出所属窗口 |
| `status` | measured、disabled、not_measured、not_applicable、provider_managed 或 included_in_cm_connect |

### 可对照的阶段与完成点

| 阶段 | RDMA TCP | RDMA CM |
| --- | --- | --- |
| QP 创建 | ibv_create_qp | ibv_create_qp |
| INIT/RTR/RTS 属性准备 | 模板复制、按连接填写 QPN/PSN | rdma_init_qp_attr |
| INIT/RTR/RTS 状态转换 | ibv_modify_qp | ibv_modify_qp |
| 远端参数与握手 | exchange_qp 批量交换 | cm_connect 异步请求响应窗口 |
| 最终确认 | peer_ready | 本端连接完成后的 OOB CONNECT 同步，记录为 peer_ready |
| batch_ready | 开始创建本批 QP → 双端就绪确认结束 | 开始创建本批 QP → 双端就绪确认结束 |
| full_connect | 同该模式的原始整批窗口 | 保留从 CM ID 创建前开始的原始窗口，包含寻址和路由解析 |

两侧属性准备阶段各自执行实际配置逻辑。TCP 的参数交换与 CM 的本地属性准备在表中分别展示。
CM 客户端的 cm_connect 包含 RTR/RTS 属性准备、状态转换和 establish。
服务端的 cm_connect 从每条 CONNECT_REQUEST 开始，到对应 ESTABLISHED，
包含本端 QP 创建与配置。父窗口和内部操作均有独立行，求总量时按边界选择窗口。
各阶段分位数按原始样本计算，总窗口直接使用其墙钟样本。

URMA 的 batch_ready 从业务 Jetty 创建开始，到双端绑定确认结束。
启用 segment 时，该窗口包含额外内存准备，配置列会记录大小。
与当前 RDMA QP 建联基线对照时使用 segment_bytes=0。
RDMA TCP 在 segment_bytes>0 时测量 MR 注册；CM 的 MR 注册标为 not_measured。
URMA 独有的 Jetty 导入和 TP 操作保留独立指标。
零条连接的 TCP 结果仅用于空批次开销参考。

统一脚本要求完整的版本化结果块，缺失样本或失败的结果块会报错。
历史汇总日志继续使用原来的分析工具，新增边界和分位数需要重新采集。

2026-12-10 修订见 [测试方法复核](../docs/rdma-urma-methodology-audit.md)。
RDMA TCP 默认共享 MR，`SEG_PRE_QP=1` 对应原生 `--seg-pre-qp`，恢复历史逐 QP 布局。
CM 的 `CM_THREADS` 默认 1，可设置 4 做排队对照，轮次握手会核对线程数。
CM 增加 connect/accept 调用和 request/response 应用工作队列等待样本。
统一 CSV 增加 avg_us，同名 CM 的 scope=async 与 scope=batch 分组保存。
scope=batch_call 表示共享资源的一次调用，queue_wait 表示应用工作队列等待。

2026-12-14 的[建链计时核查与复测方法](../docs/cmtime-latency-audit-20261214.md)给出了上游 PR 对照和 UMDK 探针部署方法。
summary.csv 的 batch_amortized_us 仅对 batch 行计算，公式为 avg_us / connections。
CM 的 full_connect 和 cm_connect 均区分 async 与 batch。
开启 URMA_API_TIMING=1 并加载诊断版 liburma 后，可查看 alloc_token_id_api 及逐次外内差值 alloc_token_id_gap。

<a id="tp-matrix"></a>

## TP 与 segment 配对复测

先在两端从同一提交重新构建。默认使用原有分阶段同步和一条预热连接，正式测试关闭实时打印和 token 探针。每个管理通道、N 和重复轮次内运行六组配置。

| 布局 | SEGMENT_BYTES | SEG_PRE_JETTY | TP_AWARE |
|---|---:|---:|---|
| none | 0 | 0 | 0、1 |
| shared | 4096 | 0 | 0、1 |
| independent | 4096 | 1 | 0、1 |

共享布局为每端一次注册 4096 × N 字节。独立布局每端注册 N 个 4096 字节段。固定 table 模式，奇数轮先跑 TP=0，偶数轮先跑 TP=1，轮换三种布局的顺序。建议固定 CPU、NUMA、设备、EID 和软件版本。

### 两端分别启动

先设置现有的 DEV、EID_IDX、SYNC_PEER_IP、LISTEN_IP 和 PEER_IP。UB 客户端还要设置服务端 PEER_EID。两端各自的 URMA_REPO 指向本次构建的仓库。先在服务端运行第一行，再在客户端运行第二行。

```bash
PROTOCOLS=tcp COUNTS="1 3" REPEAT=2 VERIFY=1 bash tools/retest.sh server matrix
PROTOCOLS=tcp COUNTS="1 3" REPEAT=2 VERIFY=1 bash tools/retest.sh client matrix
```

去掉示例的环境变量即按 TCP、UB，N=1/10/100，每档 30 轮运行。默认 VERIFY=0，可设为 1 启用计时后的逐条验证。COLD_START=1 和 COMPACT_SYNC=1 分别启用冷启动和精简同步。每次复测生成独立目录。也可在原 `urma_tcp_run.sh` 或 `urma_run_pub_jetty.sh` 上设置 `TP_MATRIX=1`、`COUNT_MIN`、`COUNT_MAX`、`REPEAT`，明确给两侧指定新的 LOGFILE。配对模式需要 TCP 调度同步，业务管理通道随脚本选择。

两端脚本各自产生本端报告。将两端日志放在不同目录后可合并生成慢端结果。

```bash
python3 tools/cmtime_compare.py server-logs/*.log client-logs/*.log --out runs/paired
```

### 单一调度端

在 `cmtime_sweep.py` 配置顶层设置 `"tp_matrix": true`，删除固定的 TP 和 segment 选项。可选 `cold_start` 和 `compact_sync` 均为布尔值。也可在原 `cmtime_control_matrix.py` 命令中附加 `--tp-matrix` 生成 tcp-tp-matrix.json、ub-tp-matrix.json，默认每档一对进程。调度端按每个实际批次分配独立端口或 Jetty ID，并在矩阵的相邻批次间等待 settle_s。

```bash
python3 tools/cmtime_sweep.py configs/tcp-tp-matrix.json --dry-run
python3 tools/cmtime_sweep.py configs/tcp-tp-matrix.json --out runs/tcp
python3 tools/cmtime_report.py runs/tcp --out runs/tcp-report
```

### 读取结果

- `summary.csv` 保留原始分布。调度报告中的 `batch_ready_us` 对应统一报告中的 `batch_ready`，另外查看 `tp_path`、`segment_path`、`setup_local`。三条连续路径与各项本地调用的关系见[计时口径](../README.md#计时口径)。旧版日志保留原有指标。
- `paired.csv` 按实验、协议、同步和预热策略、规模、进程对、端别和重复轮次配对。每项取 variant 减 baseline，负值表示变快。每种布局对比 TP1 与 TP0，每种 TP 对比共享或独立段与无段。对比总体、TP 路径、段路径和本地操作和。跨配置总时延增量和同轮段窗口分别保留。
- `slower_endpoint` 取同一轮同一指标的双端持续时间最大值，再比较两组。只提供单端日志时仅生成该端结果。`paired_summary.csv` 统计配对差值的均值、p50 和 p99，列出计划数和有效数。缺少配对项标为 incomplete，排除出分布。30 轮的最近秩 p99 为最大值。
- 解析器按模式检查必需交换、同步、样本数、父子窗口和本地操作和。调度端还检查两端退出码与验证覆盖。错误明细见 rounds.csv 和 processes.csv。双端脚本记录双方成功后才写 matrix_ok。
- 不依赖设备的检查可使用 `python3 -m unittest discover -s tests`，再运行 `bash tests/check_token_api.sh "$SDK_SRC" "$NEW_OUTPUT_DIR"`，后者在独立目录构建 liburma 和测试程序，通过 TCP 回环、模拟 provider 和错误注入检查两种采集流程。
