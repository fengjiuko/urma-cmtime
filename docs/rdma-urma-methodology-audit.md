# RDMA / URMA 测试方法复核

复核日期为 2026-12-10。对象是本轮测试程序及历史原始表，参考本地 UMDK
`ed827541e11920f4dee456baf9f6856461af66e1`，以及当天检索后固定提交的社区源码。
文档描述本轮修订，实机采集仍待执行。

配套 RDMA 修订为 [rdma-core-hyf 3d2f13acf](https://github.com/fengjiuko/rdma-core-hyf/commit/3d2f13acf)，
包含共享 MR、CM 调用与应用队列打点及模拟检查。

## CM 的 20k µs 是什么

旧 `RDMA_CM.md` 的 `cm connect` 是每连接异步窗口的算术平均。
客户端从 `rdma_connect()` 前开始，到工作线程处理 CONNECT_RESPONSE、完成
RTR/RTS 和 `rdma_establish()` 后结束。服务端从处理 CONNECT_REQUEST 开始，
包含工作队列等待、创建 QP、INIT/RTR/RTS、accept，直到处理 ESTABLISHED。
这些计时边界沿用社区 cmtime 的实现，两个端点的起止事件各有定义。

程序默认只有一个工作线程，客户端连续提交 N 个请求，服务端工作线程逐个执行
QP 创建和状态切换。旧数据的增长与这个排队模型非常吻合。

| 原始数据重新计算 | 服务端 | 客户端 |
| --- | ---: | ---: |
| N=100 的异步平均，µs | 31567.130 | 31678.760 |
| N=2–100 线性拟合斜率，µs/新增连接 | 309.458 | 310.114 |
| 线性拟合 R² | 0.999700 | 0.999694 |
| create + INIT + RTR + RTS 每连接之和的中位数，µs | 621.979 | 601.716 |

串行服务时间约 620 µs 时，批量提交的平均排队项约为 `(N−1)/2 × 620 µs`，
N=100 约 30.7 ms。代码路径与实测斜率都把单工作线程下的累计等待列为首要定位方向。
各类等待的实际占比由下面新增打点在实机复测后给出。

![原始 CM 异步平均与新表 avg 列，以及本地 QP API 成本](assets/methodology-20261210/cm-window-comparison.png)

图中使用的 [198 行核对数据](assets/methodology-20261210/cm-metric-audit.csv) 和
[拟合统计](assets/methodology-20261210/metrics.json) 随文档保存。

## 历史表的平均值混用了两种口径

社区 cmtime 同时打印以下字段。

| 字段 | 计算 | 用途 |
| --- | --- | --- |
| `total(us)` | 整批阶段起止时间差 | 整批完成时间 |
| `avg/conn` | total / N | 墙钟摊销成本 |
| `sum(us)` | 各连接窗口之和 | 操作或等待累计量 |
| `us/conn` | sum / N | 每连接窗口平均 |
| `min/max` | 各连接窗口的极值 | 每连接分布 |

根目录旧表保留了 `us/conn` 的小数平均。TEST-RESULTS 的 RDMA CM `avg`
呈现 `avg/conn` 的整数特征。N=100 服务端为 avg=621、min=1026、max=61671 µs，
客户端为 avg=621、min=1070、max=61817 µs。两端各 99 个连接规模点都出现 avg < min，
可直接确认该 avg 与 min/max 属于不同统计对象。历史汇总缺少逐连接原始样本。

后续统一从 `stage_samples_ns` 计算单连接 avg/p50/p99，直接保存
`stage_batch_ns` 的整批墙钟。每个规模的重复轮次独立统计，整批统计每轮只有一个样本。
本次 CSV 添加 `avg_us`，保留 `scope`；同名 CM 窗口的 `async` 与 `batch`
分别分组。历史图表中的旧 avg 列保留原数值，并标注此审查。

## 已修订的打点

| 新字段 | 端点 | 起止边界 |
| --- | --- | --- |
| `cm_connect_call` | 客户端 | 单次 rdma_connect 前后 |
| `cm_accept_call` | 服务端 | 单次 rdma_accept 前后 |
| `cm_request_queue` | 服务端 | 请求进入应用工作队列前，到工作函数开始 |
| `cm_response_queue` | 客户端 | 响应进入应用工作队列前，到工作函数开始 |
| batch `cm_connect` | 双端 | 原有整批连接窗口 |

每连接 `cm_connect` 继续保留，以上调用和应用队列等待是它的子窗口。
请求尚未从内核事件通道取出前的等待、内核工作队列和链路时间仍在父窗口内。
同时输出固定资源配置与预热连接数。配对扫测新增 `CM_THREADS`，默认 1，
可以显式对照 1 / 4 个工作线程；两端的轮次计划会核对该配置。

```mermaid
flowchart LR
    A[客户端 connect 调用] --> B[CM 协议与事件通知]
    B --> C[服务端 request queue]
    C --> D[服务端 create QP + INIT/RTR/RTS]
    D --> E[服务端 accept 调用]
    E --> F[客户端 response queue]
    F --> G[客户端 RTR/RTS + establish]
    G --> H[服务端 ESTABLISHED]
```

## 参数逐项对照

当前自研测试是资源深度很小的 RC 建联测试。与 perftest 对齐时，应显式选择
传输模式、资源共享策略、真实内存长度和队列深度，并记录工具最终生效的配置。
`urma_perftest` 源码中 LAT 的 JFC 默认深度为 512，帮助文本存在不同表述，核对以
初始化与参数修正后的实际输出为准。

| 项目 | 本轮自研工具 | 社区 / UMDK 参考与复测要求 |
| --- | --- | --- |
| 数据传输模式 | URMA RC/RTP；RDMA RC | urma_perftest 默认 RM，要显式 `-p 1`；RDMA 显式 `-c RC` |
| 管理通道 | URMA TCP/UB；RDMA TCP/CM | TCP 对 TCP 为主对照，UB 和 CM 分别展示控制协议成本 |
| 并发模型 | 单进程 N 端点；URMA 逐阶段同步；CM 有事件线程和工作线程 | 先 N=1，再扩到 2/10/50/100；CM 另测 threads=4 |
| 发送深度 | 自研工具均为 1 | 两侧 perftest BW 默认 128，LAT 为 1 |
| 共享接收队列 | URMA 1 个共享 JFR；RDMA 使用自定义 `-R` 时 1 个 SRQ | 两侧 perftest 默认不共享，要显式开启；SEND 实测时共享深度应覆盖端点数 |
| 接收深度 | 自研工具均为 1 | perftest SEND 通常 512，UMDK WRITE 也是 512；深度 1 对应当前建联配置 |
| 完成队列 | 自研共享接收配置中为 1 个深度 2 的 CQ/JFC | perftest 常有独立收发 CQ/JFC，深度按模式和端点数计算 |
| SGE / inline | 1 / 0 | 两侧显式设 1 / 0，记录 provider 返回的实际能力 |
| 预热 | 每轮同进程先建并拆 1 个端点 | 这是建联预热；perftest 的数据收发 warm-up 单独记录 |
| 业务内存 | noSEG 或每连接字节预算 × N | perftest `-s 4096` 是消息长度，真实注册长度还包括页/缓存行对齐、收发两部分及 N 倍因子 |
| segment / MR 布局 | 修订后两侧默认共享；显式选逐端点布局 | URMA `--seg_pre_jetty`；RDMA perftest `--mr_per_qp` |
| token | URMA table 默认，entry 显式选；RDMA 无对应独立 API | UMDK perftest 普通 alloc 对应 table；entry 作为独立实验列 |
| 内存权限 | READ/WRITE；RDMA 加 LOCAL_WRITE | 按所测操作一致配置，记录实际权限 |
|重试 / 超时 | URMA RNR=7、err_timeout=17；TCP QP retry=7、RNR=7、timeout=14；CM 参数 retry/RNR=0 | 保留历史值并输出参数；额外复测应固定各自配置，结合重试计数分析异常 |
| 数据正确性 | URMA 可在计时后额外 SEND 验证；RDMA TCP 仅建立资源 | perftest 先做数据通路交叉验证，另存结果 |
| CPU / NUMA | 历史结果缺少完整亲和性记录 | 保存设备 NUMA、CPU 集合、IRQ/调度情况；CM 至少分配主线程、事件线程和 worker 所需的 CPU |

RDMA 的 `-R` 在本地 cmtime/cmtime_tcp 中表示共享接收队列，在社区 perftest 中
表示由 RDMA CM 创建数据 QP。社区 perftest 的 `-z` 表示只用 CM 交换控制信息。
这三个选项按工具分别记录。

## 内存布局修订与兼容

RDMA TCP 现在 `--segment-bytes B` 默认只注册一个 `B × N` 大小的共享 MR，
与 URMA 默认共享 segment 的资源数量和字节预算配对。
`--seg-pre-qp` 恢复每 QP 一个 B 字节 MR 的历史布局。两端布局不同会在计时前拒绝，
共享长度超过 wire 格式的 uint32 范围也会拒绝。

配对脚本变量 `SEG_PRE_QP=0/1` 对应 RDMA 布局，`SEG_PRE_JETTY=0/1`
对应 URMA 布局。日志统一用 `seg_pre_jetty` 列作为逐端点内存布局标志；旧 RDMA
日志按逐 QP 读取。共享注册/注销阶段每批一个样本，scope 为 `batch_call`。
RDMA TCP 的 `sq_sig_all` 统一设置为 1，与 CM 当前配置一致。

4 KiB 独立 URMA table 场景的 8 ms token 成本单独保留。共享 table 模式将每端
token 分配次数从 N 降至 1。单次 table 的 UMMU / ioctl 成本定位见
[UMDK 参数审查](umdk-parameter-audit.md)。

## 复测顺序和命令

先做纯建联，依次运行 N=1、2、10、50、100，各 30 轮。每组保持相同 SDK、
设备、路由和 CPU/NUMA 配置。双端原始 stdout/stderr、参数、提交和环境信息一起保存。
主比较采用 TCP 控制、shared receive、单线程业务操作、noSEG。

在现有 [双机环境配置](unified-testing.md) 上，两端使用以下变量控制一组规模。

```sh
# 两端均设置；每个 N 使用独立 OUTDIR。
export COUNT_MIN=1 COUNT_MAX=1 REPEAT=30 SEGMENT_BYTES=0
export CM_THREADS=1
# 原有 BIN、设备、管理地址、角色参数继续按统一测试文档填写。
python3 tools/cmtime_pair_sweep.py rdma-cm server   # A 端
python3 tools/cmtime_pair_sweep.py rdma-cm client   # B 端
```

N=100 另跑 `CM_THREADS=4`，分开保存结果。比较 cm_connect_call、两端 queue、
QP 状态切换、每连接异步分布和 batch_ready。若 queue 随 N 增长且增加 worker 后缩短，
优先优化应用调度；若直接调用或本地 QP API 显著升高，继续分解 provider/ioctl；
若 N=1 异步窗口仍有长尾，结合 CM 事件和网络重试定位。

然后两侧都设置 `SEGMENT_BYTES=4096`，分别匹配共享 0/0 与独立 1/1 布局，
URMA 各跑 table / entry。最后补 URMA TP0/1、UB/TCP 完整矩阵。
注册次数与真实字节数以 `segment_plan` 为准。

以下 perftest 命令用于资源策略和数据通路交叉验证。示例 N=100、共享接收深度 512、
发送深度 128、inline=0，URMA 显式 RC。它们输出的是数据阶段性能，
建联阶段仍使用上述逐阶段计时。两端按各自设备与地址替换占位值。

```sh
# RDMA TCP 交换端点，服务端 / 客户端
ib_send_bw -d RDMA_DEV -i 1 -x GID -c RC -q 100 -t 128 -r 512 -I 0 -Q 1 -s 4096 --use-srq
ib_send_bw -d RDMA_DEV -i 1 -x GID -c RC -q 100 -t 128 -r 512 -I 0 -Q 1 -s 4096 --use-srq SERVER_IP
# CM 数据 QP 交叉验证，在同一组命令双端加 -R。
# 独立内存布局交叉验证，在同一组命令双端加 --mr_per_qp。

# URMA TCP 管理通道，服务端 / 客户端
urma_perftest send_bw -d URMA_DEV --eid_idx EID -p 1 -J 100 -T 128 -R 512 -C 4096 -I 0 -Q 1 -s 4096 -j true --jettys_pre_jfr 100 --mgmt_proto tcp
urma_perftest send_bw -d URMA_DEV --eid_idx EID -p 1 -J 100 -T 128 -R 512 -C 4096 -I 0 -Q 1 -s 4096 -j true --jettys_pre_jfr 100 --mgmt_proto tcp -S SERVER_IP
# TP1 时双端加 --tp_aware；独立内存时双端加 --seg_pre_jetty。
```

保存工具启动时的最终参数与实际 MR/segment 字节数。自研建联的 1/1/2 深度配置和
上述数据收发的 128/512 配置作为两组资源规模分别解读。

## 来源与验证

社区检索使用 GitHub 源码及文档，下载 10 个文件，清单含固定提交 URL 和 SHA-256，
见 [社区源码提交及校验清单](assets/methodology-20261210/sources.json)。

- [rdma-core cmtime，035047a](https://github.com/linux-rdma/rdma-core/blob/035047aa52f787fb981da5a1f040f6e6d7dbb688/librdmacm/examples/cmtime.c)，核对计时和工作线程流程。
- [perftest README，8bf320a](https://github.com/linux-rdma/perftest/blob/8bf320a9568845b76e7a7c1638131d8c6b2dbade/README)，核对模式、命令和数据测试方法。
- [perftest 参数实现](https://github.com/linux-rdma/perftest/blob/8bf320a9568845b76e7a7c1638131d8c6b2dbade/src/perftest_parameters.c)，核对默认值、SRQ 限制及参数修正。
- [perftest 资源实现](https://github.com/linux-rdma/perftest/blob/8bf320a9568845b76e7a7c1638131d8c6b2dbade/src/perftest_resources.c)，核对共享 MR 与缓冲区长度公式。
- 本地 UMDK 的 perftest_parameters.c/.h、perftest_resources.c、urma_opcode.h，以及 URMA API/User Guide。

本地验证覆盖 10 项 Python 报表回归、28 项实际 C 源码的模拟 CM/TCP 配对检查，
并编译两侧程序。CM 模拟时钟注入 20 ms 事件前等待与 5 ms 应用队列等待，验证
API 调用维持 3/4 µs 且异步窗口保留所有等待。TCP 覆盖共享/独立、空批/1/2/130
连接、协议与大小不匹配、注册失败清理。当前机器无 RDMA/UDMA 设备节点，
真实延迟和线程数变化后的结果需在原测试机采集。
