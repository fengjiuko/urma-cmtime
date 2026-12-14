# 建链计时核查与复测方法

2026 年 12 月 14 日核查了 12 月 7 日及 10 日的测试表。12 月 10 日实测版本为 RDMA `3d2f13acf` 和 URMA `680a91a`，每档 1 轮。后文的本地探针实验单独列出。

## RDMA CM 如何对照上游

[PR #1448](https://github.com/linux-rdma/rdma-core/pull/1448) 的第一组为 1000 个真实 QP。按客户端表格的 total(us) 换算，full connect 为 889795/1000 = 889.795 µs，cm connect 为 442226/1000 = 442.226 µs。相同输出中，cm connect 的逐连接平均达 221221 µs。PR 没有列出网卡型号。

| 客户端来源 | 统计对象 | full connect | cm connect |
|---|---|---:|---:|
| 上游样例，N=1000 | 整批墙钟 / N | 0.890 ms | 0.442 ms |
| 12 月 7 日 RDMA_CM.md 第 202 行，N=100 | 旧表 avg，按整批墙钟 / N 读 | 0.950 ms | 0.621 ms |
| 12 月 10 日 RDMA_CM_12.10.MD 第 153 行，N=51 | 逐连接窗口平均 | 35.191 ms | 17.896 ms |
| 12 月 10 日同表第 202 行，N=100 | 逐连接窗口平均 | 67.756 ms | 34.304 ms |

12 月 7 日客户端的 cm connect 为 avg 621 µs，min 1070 µs。full connect 为 avg 950 µs，min 33965 µs。这与旧版 cmtime 的首列 avg/conn 及逐连接极值一致。按该列与 PR 比较，约为 1.07 倍和 1.40 倍。两次规模和环境不同，适合比较量级。旧表的 full connect 含寻址，与另表 BATCH_READY 的起止点也有区别。

12 月 10 日的两个中位数恰好都落在 N=51。C 程序对同名阶段分别输出样本和批次。客户端的 full connect 从各自创建 ID 前到各自 establish 结束，cm connect 从提交连接前到处理完响应。多个窗口同时计入等待。整批计时则只取公共起止点。该目录缺少这一轮原始日志，表中的逐连接均值无法还原整批起止时间。直接把 67.756 或 34.304 再除以 100 会引入新误差。

### 为什么出现 8000 到 9999 µs

| 12 月 10 日的列 | 落入该范围的规模 | 含义 |
|---|---|---|
| CM 客户端 full connect | 10–12 | 含寻址、QP 准备和异步握手 |
| CM 客户端 cm connect | 20–25 | 异步请求到完成 |
| CM 服务端 cm connect | 21–26 | 收请求到 ESTABLISHED |
| CM 服务端 cm request queue | 24–29 | 事件线程送入工作队列前，到工作函数开始 |
| URMA TCP、UB 的 alloc_token_id | 两端合计 395/396 档 | 同步 token 分配调用 |

N=100 时，客户端 rdma_connect 平均 3.725 µs，服务端 rdma_accept 平均 5.124 µs。服务端本地每条请求的 create QP、INIT、RTR、RTS、属性准备及 accept 合计 667.738 µs。单个工作线程串行处理一批近乎同时到达的请求，估算平均等待为 (100−1)/2 × 667.738 = 33053.031 µs。实测请求队列为 33119.993 µs，占同端 cm connect 的 97.08%。这个模型忽略到达间隔和调度，实测队列来自独立打点。

RDMA TCP 客户端整批 full connect 摊销在 639.689–807.798 µs。N=100 时为 655.179 µs，其中共享 MR 的 register_mr 摊销为 0.241 µs，按该表换算单次约 24.1 µs。URMA 为每 Jetty 独立段，资源调用次数不同。

### 用哪一列回答问题

使用 [cmtime_compare.py](../tools/cmtime_compare.py) 读取双端原始日志。按 role、group、connections、threads、布局和 scope 分组，保留每次测试的日志。

| 目标 | 取值方法 |
|---|---|
| 对照上游 avg/iter 或当前 avg/conn | client，qp_conn，scope=batch，operation=full_connect 或 cm_connect，取 batch_amortized_us |
| 同一条连接等待多久 | scope=async，取 avg_us、p50_us、p99_us |
| 单次调用耗时 | scope=call，查看 cm_connect_call、cm_accept_call 或具体本地操作 |
| 整批业务就绪 | scope=batch，operation=batch_ready，取 avg_us。跨双端时逐轮取慢端，再跨轮统计 |
| 低并发单次建链 | 单独跑 N=1，报告同一窗口的多轮分布。CM 客户端 batch_ready 从创建 QP 开始，full_connect 从创建 ID 开始 |

推荐固定设备、CPU 和资源布局，按 N=1、10、25、51、100 各重复 30 轮，CM_THREADS=1 和 4 分组，另加 N=1000 对照 PR。两端使用同一版 URMA 仓库下的配对脚本，保存 stage_samples_ns 和 stage_batch_ns。比较相同 N 下请求队列、两端 QP 操作、整批摊销和 p99。RDMA 与 URMA 的资源对照分成无段、共享 4 KiB × N、每连接 4 KiB 三组。CM 单列无段。

## URMA 函数内外的配对实验

[benchmark.c](../src/benchmark.c) 的外层窗口起于 run_operation 之前，止于返回并保存 errno 之后。原始样本包含分支、调用、状态判断，统计和打印在窗口之外。新补丁在 liburma 的 urma_alloc_token_id 和 urma_alloc_token_id_ex 内部读取 CLOCK_MONOTONIC，覆盖参数检查、provider 调用、引用计数及成功返回前的处理。探针通过线程局部指针写入预分配槽，绑定和清除在外层计时之外。报告按调用顺序逐对做差，再求分位数。

本地 WSL x86_64 测试使用真实 run_step、run_operation、liburma 和模拟 provider。对每次回调请求休眠 8.4 ms，用于检查毫秒级耗时在两层计时中的归属。每行 100 对，分位数取升序第 50、99 个差值。

| UMDK | 模式 | 外层减 API 的 p50 | p99 |
|---|---|---:|---:|
| ed827541 | table | 0.600 µs | 1.263 µs |
| ed827541 | entry | 0.774 µs | 1.634 µs |
| 80a24a7d | table | 0.825 µs | 1.992 µs |
| 80a24a7d | entry | 0.808 µs | 1.461 µs |

这组差值包括读钟、包装和窗口间调度。两版 table 的无注入对照各 10000 次，关闭内层打点的外层中位数为 21 ns，开启后为 47 ns。目标机为 aarch64，现场差值需要在同一轮硬件调用中采集。12 月 10 日的 8.4–8.5 ms 已定位到 token 分配，UMMU 与 token 命令各占多少仍待实测。

### 在隔离目录复现

在本仓库根目录执行。脚本接受 UMDK 源码目录和一个尚未创建的输出目录，复制核心库源码、应用补丁、编译并生成 pairs.csv。无需网卡。

```sh
bash tests/check_token_api.sh "$SDK_SRC" "$HOME/token-api-check-01"
```

### 目标机采集

在两端分别使用与在运行 SDK 版本相同的独立源码副本和构建目录。下列命令从本仓库根目录运行，SDK_SRC 指向副本，SDK_BUILD 指向已配置 UDMA 的副本构建目录。

```bash
set -euo pipefail
patches=("$PWD/instrumentation/urma_cp_token.patch")
if [[ -f "$SDK_SRC/src/urma/lib/urma/core/liburma.map" ]]; then
    patches+=("$PWD/instrumentation/urma_cp_token_map.patch")
fi
git -C "$SDK_SRC" apply --check "${patches[@]}"
git -C "$SDK_SRC" apply "${patches[@]}"
python3 tools/cmtime_patch_udma.py --sdk "$SDK_SRC" --check
python3 tools/cmtime_patch_udma.py --sdk "$SDK_SRC" --apply
cmake --build "$SDK_BUILD" --target urma BETA_UDMA_SO -j 16
cmake --build build --target urma_cmtime -j 16
```

按[隔离目录部署说明](token-profiling-and-control-retest.md)放置动态库。这里 CORE_SO 必须指向本次构建的 liburma.so.0，NEW_PROVIDER 指向同次构建的 liburma-udma.so。用 ldd 核对实际加载路径，用 nm -D 检查 liburma 的 urma_cmtime_token_probe 导出。保留原始 SDK 做基准组。

沿用两端现有的业务地址与设备参数。原始 SDK 关闭两种探针采基准。诊断 SDK 先只设 URMA_API_TIMING=1，再同时设 UDMA_TOKEN_TIMING=1。三组分目录保存。保持 TP_AWARE=1、SEGMENT_BYTES=4096、TOKEN_ID_MODE=table，分别测试 SEG_PRE_JETTY=1 和 0。前者每端每轮有 N 个分配样本，后者有 1 个。只看 API 差值时直接运行诊断二进制，cmtime_token_run.sh 会强制开启 provider 采样。

```sh
python3 tools/cmtime_compare.py "$CLIENT_LOG" "$SERVER_LOG" --out results/paired
# 同时开启 provider 诊断的日志再执行下行
python3 tools/cmtime_token_report.py "$CLIENT_LOG" "$SERVER_LOG" --require-parent --out results/provider
```

summary.csv 中 alloc_token_id 是外层，alloc_token_id_api 是函数内部，alloc_token_id_gap 是逐次差值。token-samples.csv 给出外层、API、provider 三层的纳秒差值。三层嵌套，不相加。若 API 内部仍接近 8.4 ms，检查 ummu_wall_ns 和 token_cmd_wall_ns，并对照相应线程 CPU 时间。若差值本身很大，优先检查发生长尾的样本及线程调度。
