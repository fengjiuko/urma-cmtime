# urma_cmtime

`urma_cmtime` 测量两台 Linux 主机之间 URMA RC 连接建立和拆除的开销。使用原生 UDMA 设备、RTP 和同步 liburma API。管理通道通过 `--mgmt-proto tcp|ub` 选择，默认 TCP。UB 模式使用应用自建的 RM/CTP 公知 Jetty 交换业务端点标识与阶段状态，双方各自导入并绑定业务 Jetty。

## 构建

需要 Linux、支持 C11 的 C 编译器、CMake 3.16 或更新版本，以及已安装的 UMDK URMA 开发头文件和 `liburma`。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

使用源码树构建的 UMDK 时，用 `-DURMA_INCLUDE_DIR=/path/to/umdk/src/urma/lib/urma/core/include` 和 `-DURMA_LIBRARY=/path/to/liburma.so` 指定同一版本的头文件与库。运行时需能加载该版本的 `liburma`、`liburma_common` 和 UDMA provider。本项目使用 UMDK `ed827541` 的头文件及 liburma 完成了编译和链接验证。

## 双机运行

在两端用 `urma_admin show` 确认可用的原生 UDMA 设备和 EID 索引。让客户端能访问服务端的 TCP 管理地址和端口，并在可信管理网络上运行。以下示例在服务端使用 `udma0`，客户端使用 `udma1`。

```sh
# 服务端。将 192.0.2.10 替换为实际管理地址。
./build/urma_cmtime --server --bind 192.0.2.10 --device udma0 \
  --eid-index 0 --port 18515 --connections 100 --verify
```

```sh
# 客户端
./build/urma_cmtime --client 192.0.2.10 --device udma1 \
  --eid-index 0 --port 18515 --connections 100 --verify
```

两端的 `--connections` 和 `--verify` 必须一致。默认测 100 对 Jetty，参数范围为 1 到 1,000,000，实际规模取决于两端设备和可用资源。`--timeout-ms` 默认 30,000 毫秒，控制管理通道的连接等待、消息交换和收发验证轮询。同步 URMA 调用的等待由驱动处理。所有选项见 `--help`。

### 公知 Jetty 管理通道

先在服务端执行下面的命令。将客户端命令中的 `fe80::1`
替换为服务端实际 EID。本地管理端点默认复用 `--device` 设备与
`--eid-index` 索引，自动从设备 EID 表中读取本地 EID。
设备须支持原生 UDMA、RM 和 CTP。

```sh
# 服务端，先启动。21115 是应用申请的固定管理 Jetty ID。
./build/urma_cmtime --server --device udma0 --eid-index 0 \
  --mgmt-proto ub --jetty-id 21115 \
  --connections 100 --verify

# 客户端，在服务端打印 Listening on UB control 后启动。
./build/urma_cmtime --client fe80::1 --device udma1 --eid-index 0 \
  --mgmt-proto ub --jetty-id 21115 \
  --connections 100 --verify
```

`--jetty-id` 的短参数是 `-P`。两端填写服务端的同一个管理 Jetty ID，
客户端本地管理 Jetty 使用驱动自动分配的 ID。需要单独选择管理 EID
时可传入 `--mgmt-addr EID`，程序会据此查找管理设备和 EID 索引。
`--mgmt_proto`、`--mgmt_addr` 也可作为参数拼写。UB 模式通过 `--client` 指定服务端
EID，并使用 `--jetty-id` 指定约定 ID。

服务端预投递握手和数据接收请求后才打印监听就绪。客户端导入服务端
公知 Jetty 并发送 1 字节握手。服务端从握手接收完成项的
`remote_id` 获取客户端 EID 和 Jetty ID，反向导入并回复握手。
之后配置交换、业务端点交换和所有阶段同步均走该管理 Jetty 对。
管理 Jetty 配置 RM、多路径和 CTP 优先级，SEND 请求设置
`URMA_STRONG_ORDER`。业务 Jetty 仍使用 RC/RTP。

每个进程服务一个对端。大于 4096 字节的端点数组按块交换，管理报文
操作由 `--timeout-ms` 限时。管理通道的创建、导入、内存注册与握手
发生在业务批次计时前，计时期间的标识交换和阶段同步包含所选通道的开销。
公知 Jetty 和业务 Jetty 使用独立的队列及完成队列。

## 计时口径

每端使用自己的单调时钟。Context、JFC、JFR 在各轮间共用，`endpoint_setup_us` 单独显示其初始化耗时。工具先预热一对 Jetty，再进行正式批量测试。各端在每个阶段内串行处理 Jetty。

| 输出 | 含义 |
| --- | --- |
| `create_jetty`、`import_jetty`、`bind_jetty` | 创建本地端点、导入远端端点、执行 RC 绑定 |
| `unbind_jetty`、`unimport_jetty`、`delete_jetty` | 解绑定、释放远端对象、删除本地端点 |
| `ok`、`failed`、`skipped` | 各阶段的成功、失败和未执行数 |
| `min`、`avg`、`max`、`sum` | 各阶段成功样本的单次耗时统计，单位为微秒 |
| `total` | 本端处理整批该阶段的耗时，单位为微秒 |
| `stage_percentiles` | 该进程逐次成功调用的样本数、p50 和 p99，单位为微秒 |
| `local_setup` | 逐 Jetty 操作之和，独立段计入，共享段单列。比较布局使用 `setup_local` |
| `exchange_ids_us` | 正式批次的 Jetty 标识编码、所选管理通道交换和解码时间 |
| `batch_ready_us` | 从开始创建本批 Jetty，到本端确认双方完成绑定。包含标识交换和阶段同步 |
| `connections/s` | 正式批次的连接对数除以本端的批量就绪时间 |

### 建链窗口与 TP 对照

正式计时从业务资源就绪后、首个 Jetty 创建前开始。客户端收到对端绑定成功确认时停止，服务端记录自己的发送返回时间。建议把客户端作为主结果，双端分别保存。N=1 测单条时延，N>1 测按阶段串行执行的整批耗时。`batch_amortized_us` 是整批均值除以 N。

`timing_begin version=2` 在每个正式批次输出下列 `stage_batch_ns`。同一端的相邻窗口共享单调时钟时间戳。

| 指标 | 起止与含义 |
|---|---|
| `batch_ready` | 创建本批 Jetty 前至完成最终绑定确认 |
| `create_path` | 创建开始至创建状态同步结束 |
| `segment_path` | 创建同步结束至段导入同步结束。含分配、初始化、token、注册、描述符交换、导入和同步。无段取 0 |
| `exchange_ids` | 段准备结束至 Jetty ID 编解码和交换完成 |
| `tp_path` | ID 交换结束至最终绑定确认。两条路径都含导入、绑定与同步，显式路径还含获取 TP 和交换 handle/PSN |
| `tp_pre_confirm` | ID 交换结束至开始最终确认 |
| `jetty_local`、`segment_local`、`setup_local` | 本端整批 Jetty/TP 操作和、段操作和、两者合计，均排除管理通道交互。共享段按一次实际调用计入 |

```text
batch_ready = create_path + segment_path + exchange_ids + tp_path
tp_path = tp_pre_confirm + sync_bind_jetty
setup_local = jetty_local + segment_local
```

各等式单独使用。阶段调用及同步已经包含在相应路径中。两端都测相同工作流，避免将双端时间或父子窗口相加。

默认预热一次，保留各阶段状态同步。两端可按需同时加以下选项。

- `--cold-start` 跳过预热，新增 `startup_to_ready`。该窗口从管理通道打开前连续计至最终绑定确认，包含握手和共享资源初始化。服务端还包含等待客户端接入的时间，冷启动对照看客户端。
- `--compact-sync` 把注册段和获取 TP 的成功标志各用一个字节附在相应描述符后。对应的独立 `sync_register_seg`、`sync_get_tp` 省略，双方即使准备失败也按协商长度交换状态。创建、导入及最终绑定确认保留。
- `--verify` 在主窗口停止后、拆除之前逐条验证原 Jetty。无段组执行双向 SEND/RECV，含段组从导入的远端段 READ 最多 4 字节并核对标记，共享段按连接下标分片。验证使用独立的本地临时缓冲区。任一验证失败或新建绑定返回 `URMA_EEXIST` 时该轮失败。

[测试矩阵和配对结果说明](tools/README.md#tp-matrix) 包含两端复测命令和 CSV 口径。

正式轮次在各阶段计时结束后输出 `stage_samples_ns`。样本按调用顺序记录，使用纳秒整数。p50 与 p99 取排序后的第 `ceil(0.50 × n)` 和第 `ceil(0.99 × n)` 个样本，秩从 1 开始。预热和验证不进入建链窗口。小于 100 个样本时，p99 等于样本最大值。比较尾延迟时，固定并发配置，多跑独立轮次，并同时查看样本数和有效轮次。

### TP 绑定与逐连接 segment

两端可添加 `--tp-aware`，也接受 perftest 的 `--tp_aware` 写法。两种路径均由 `--device`、`--eid-index` 选择本地端点。显式 TP 路径按本地和远端 Jetty 的 EID 调用 `urma_get_tp_list()` 获取一个 RTP handle，交换两端 handle/PSN，然后调用 `urma_import_jetty_ex()` 和 `urma_bind_jetty_ex()`。默认路径调用 `urma_import_jetty()` 和 `urma_bind_jetty()`，TP 处理由运行库与 provider 完成。该选项遵循本地 SDK 的 perftest RC/RTP 流程。

`--segment-bytes N` 为每个 Jetty 预留 N 字节，默认 0 表示仅测 Jetty。启用后默认注册一个覆盖本批次 `N × connections` 字节的共享 segment，申请一次 token 并导入一次远端 segment，与 UMDK perftest 的默认共享方式对齐。添加 `--seg_pre_jetty` 可逐 Jetty 注册独立 segment。两端协商 segment 大小、布局和 token 模式。

`--token-id-mode table` 调用普通 `urma_alloc_token_id()`，是本地 UDMA provider 的 table mode，也是 perftest 当前使用的接口。`--token-id-mode entry` 调用 `urma_alloc_token_id_ex()` 并设置 `multi_seg=0`，需要 SDK 提供该扩展接口。两种布局的每个 token 均只注册一个 segment，可以分别测量 entry 和 table 模式。缓冲区按页对齐，显式设置 READ/WRITE、URMA_TOKEN_NONE、URMA_TOKEN_ID_VALID 和 URMA_NON_CACHEABLE。

阶段样本保留 `seg_pre_jetty` 和 `token_id_mode`。共享布局的内存 API 每批调用一次，统一报表将其标为 `scope=batch_call`。`local_setup` 是逐 Jetty API 样本和，共享内存耗时由独立阶段和 `batch_ready` 覆盖。历史日志缺少新字段时按旧版的逐 Jetty、table mode 解释。参数审查与旧数据含义见 [UMDK 接口对齐审查](docs/umdk-parameter-audit.md)。

| 指标 | 起止边界 |
| --- | --- |
| `alloc_seg_buffer / init_seg_buffer` | 页对齐分配 / 清零触页 |
| `alloc_token_id / free_token_id` | 显式分配 / 释放 token ID |
| `register_seg / unregister_seg` | 注册本地业务段 / 注销 |
| `exchange_segments` | 批量编码、交换、解码业务段描述符，含远端地址及访问元数据 |
| `import_seg / unimport_seg` | 导入远端业务段 / 取消导入 |
| `get_tp` | 按 Jetty 的双端 EID 获取一个 TP handle |
| `exchange_tps` | 批量准备、交换及解码双端 TP handle 和 PSN |
| `import_jetty / bind_jetty` | 按所选路径分别调用普通或扩展 API |
| `sync_*` | 对应阶段的双端状态确认及对端等待 |

逐连接资源操作保留原始样本和 p50/p99。共享 segment 的内存阶段每批产生一个样本，标记为 `batch_call`。交换及同步的 `stage_batch_ns` 每轮各产生一个整批样本。`local_setup` 对同一连接的已启用建立阶段求和，独立 segment 模式包含内存操作，共享内存单列。`batch_ready_us` 涵盖两种布局下的全部建立阶段、标识交换和双端同步。segment 注册成功后，双方先完成远端段取消导入的确认，再注销本地段并释放内存。

两端在现有命令后分别添加下面的参数即可对照。先固定两端设备、EID、连接数、内存大小、并发进程与预热条件。

```sh
# 默认 TP 处理，共享 segment，字节数为 4096 × 连接数
--segment-bytes 4096
# 显式 TP 获取、交换及绑定，保持相同内存布局
--segment-bytes 4096 --tp-aware
# 复现每 Jetty 独立 segment 的布局
--segment-bytes 4096 --seg_pre_jetty
```

双端需重新构建同一版二进制。无 segment 时参数协商协议为 v2，启用 segment 时为 v3，
会检查对端版本、内存布局和 token 模式。完整对齐参数、CM 打点口径及复测步骤见
[测试方法复核](docs/rdma-urma-methodology-audit.md)。

### 内存管理打点

每个 `memory_sample_ns` 记录用途、阶段、字节数、结果和纳秒耗时。`ub_control` 对应 `--mgmt-proto ub` 的共享控制缓冲区，`verify` 对应 `--verify` 的验证缓冲区。每个缓冲区各记录一组实际操作。

| 阶段 | 计时窗口 |
| --- | --- |
| `buffer_alloc` | 页对齐分配 `posix_memalign()` |
| `buffer_init` | 清零并触碰缓冲区。验证缓冲区在此写入校验载荷 |
| `segment_register` | 本地 `urma_register_seg()` 调用 |
| `segment_unregister` | 队列清理后的 `urma_unregister_seg()` 调用 |
| `buffer_free` | 可安全释放后调用 `free()` |

管理缓冲区在正式建联批次前注册，验证缓冲区在主计时结束后注册。内存样本在进程收尾时输出，独立于 `batch_ready_us` 和逐 Jetty 统计。独立 SEND/RECV 验证使用本地 segment。正式轮次启用 `--segment-bytes` 后会另外测量业务段的远端导入和取消导入。

`--live-metrics`（短参数 `-l`）在正式测量中逐阶段输出成功数、失败数、跳过数、最小值、平均值、最大值、累计和批次耗时。端点交换完成和双方确认绑定后也会立即输出对应的数值。单阶段计时在打印前结束，批量就绪是墙钟耗时，实时模式会计入该模式下的输出与同步开销。跨轮比较时保持实时设置一致。

阶段统计参考 [rdma-core cmtime](https://github.com/linux-rdma/rdma-core/blob/4b7b208c6ba521aef52c6d6205677cd70942dafd/librdmacm/examples/cmtime.c)。URMA 生命周期参考 [UMDK urma_perftest](https://github.com/openeuler-mirror/umdk/tree/master/src/urma/tools/urma_perftest)。[实现方案](tasks/plan.md)

## URMA 与 RDMA 建联的对应关系

RC 通信都需要准备本地端点和队列、取得远端标识、建立可靠传输关系，并按数据访问方式准备可供设备使用的内存。应用通过 TCP 交换标识时，URMA 和手动 verbs 的流程形态接近。交换内容和后续资源操作各有对应对象。

| 工作 | URMA RC/RTP | RDMA RC |
| --- | --- | --- |
| 本地端点 | 创建 Jetty，共享 JFC/JFR | 创建 QP，关联 CQ/SRQ/PD |
| 远端通信标识 | EID、UASID、Jetty ID | QPN、PSN、GID/LID 等 |
| 远端对象和路径 | 导入 target Jetty，再绑定。TP aware 显式获取并交换 TP | 手动 verbs 设置 RTR/RTS。CM 路径执行寻址、路由解析和请求响应 |
| 本地内存 | 注册 segment | 注册 MR |
| 远端内存访问准备 | 交换 segment 描述符并导入 | 交换远端地址和 rkey，按 verbs 操作使用 |
| 就绪确认 | 双端绑定确认，可额外验证实际收发 | QP/CM 就绪确认，可额外验证实际收发 |

TP 是 URMA 的传输路径对象，Jetty 的通信端点职责与路径管理分开。RDMA RC QP 的状态和远端连接参数则通过 verbs 或 CM 配置。内存 segment 与通信端点的创建/关联分别计量，普通 RC Jetty 建联可先于业务内存准备。

总耗时差分布在资源创建、内存管理、路径选择、绑定或状态转换、协议握手及对端等待中。分析当前实测时，以各段原始样本和同边界的批次窗口判断占比。默认路径中的 TP 选择成本可能落入 import/bind，显式路径将部分工作前移到 get_tp 和额外信息交换，对照时同时检查这些阶段和整批时间。

## 批量测试与折线图

使用 [批测配置与报告工具](tools/README.md) 扫描连接数、并行进程数和业务场景，输出 CSV、瓶颈摘要和按客户端、服务端分列的时延图。

与 RDMA TCP/CM 合并对照时使用 `tools/cmtime_compare.py`。
三个程序的正式结果均提供 `timing_begin version=1` 结果块、逐次纳秒样本和整批窗口。
统一 CSV 标明阶段、原始操作、单次/异步/整批范围和包含关系，按原始样本计算 p50/p99。
具体起止点与命令见 [统一输出说明](tools/README.md)。

token高时延的provider分段补丁、诊断wrapper、解析与TCP/UB并发复测步骤见
[Token分段定位与管理通道复测](docs/token-profiling-and-control-retest.md)。
