# UMDK 接口与 token 计时审查

2026 年 12 月 10 日，按本机 D:/umdk_learn/umdk 中的接口文档、UDMA provider 和 perftest 实现核对。

## 旧数据的配置

旧版 benchmark 为每个 Jetty 创建一个独立 segment，每个 segment 都先调用一次
`urma_alloc_token_id()`。本地 UDMA 的 `udma_u_alloc_tid()` 固定传入
`MAPT_MODE_TABLE`。因此 N=100 对应每端 100 次独立的 table-mode token 分配。

UMDK perftest 的默认 `seg_pre_jetty=false`，同一进程的 Jetty 共用一个
segment 和 token。启用 `--seg_pre_jetty` 后才为每个 Jetty 分配一组资源。
旧测试是有效的逐 Jetty table-mode 场景，前一轮报告把它推广为 URMA 的常规
4 KiB SEG 开销，超出了该配置的比较范围。

报告中的 8.39–8.70 ms 来自该场景的 `alloc_token_id` 阶段 avg，再对
2–100 连接取中位数。`CLOCK_MONOTONIC` 纳秒计时和除以 1000 的微秒输出单位一致。
模拟时钟回归检查了 8,500,000 ns 输出为 8,500 µs。
table mode 与多次分配说明了所测对象和调用次数，单次 table-mode 分配为什么耗时
8 ms 仍需在实机分解 `ummu_allocate_tid()` 和后续 token ioctl。

## 接口核对

| 参数或操作 | 本地 UMDK 定义 | benchmark 设置 |
| --- | --- | --- |
| 共享 segment | perftest 默认关闭 seg_pre_jetty | 默认共享，总大小为 segment_bytes × N |
| 独立 segment | --seg_pre_jetty | 显式启用，每 Jetty 一个 segment |
| 普通 token 接口 | UDMA 固定使用 MAPT_MODE_TABLE | token-id-mode=table |
| 扩展 token 接口 | multi_seg=0 为 entry，1 为 table | token-id-mode=entry 使用 multi_seg=0 |
| table 地址对齐 | 按页对齐 | posix_memalign 按页分配 |
| token_id_valid | 1 时必须提供有效 token 指针 | URMA_TOKEN_ID_VALID 和分配结果配对 |
| 内存权限 | WRITE 要同时设置 READ | READ 和 WRITE |
| cacheable | 0 为 URMA_NON_CACHEABLE | 显式设置为 0 |
| non_pin / user_iova / dsva | 标志位各自控制其功能 | 结构体零初始化 |
| token_policy | NONE 可用，软件仍分配 TokenID | URMA_TOKEN_NONE |
| 释放顺序 | segment 注销后 token 引用清零才能释放 | 先释放远端导入，同步后注销、释放 token 和缓冲区 |
| TP aware | 获取 TP、交换 handle/PSN、扩展导入和绑定 | 与 perftest 的 RC/RTP 路径核对一致 |

共享模式对齐 perftest 的资源共享策略。本测试的内存字节数由
`segment_bytes × N` 定义，perftest 还会按其消息大小、页大小和收发缓冲区倍数计算。
两者复测时需要同时记录实际 segment 长度。

## 修正与报告

工作区已有共享 segment 和 table/entry 选项改动。本次补齐配对扫测、JSON 调度、
旧新日志读取、模式分组、样本数和 CSV scope。每轮输出实际 segment 数量、
每段字节数、token 分配次数和调用的 API。

共享 segment 的内存阶段每批一个样本，标为 `batch_call`。
逐 Jetty 模式每阶段有 N 个样本，标为 `call`。`local_setup` 保留逐 Jetty
调用之和，共享内存成本由独立阶段和 `batch_ready` 记录。
旧日志按原有逐 Jetty table mode 读取，和共享及 entry 模式独立聚合。

## 复测矩阵

两端使用同一提交、SDK 和配置，先固定 N=1 和 N=100，采样重复轮次，
再扩展连接数。配对脚本使用以下变量。

| 场景 | SEGMENT_BYTES | SEG_PRE_JETTY | TOKEN_ID_MODE |
| --- | --- | --- | --- |
| 对齐 perftest 默认共享策略 | 4096 | 0 | table |
| 共享单段 entry | 4096 | 0 | entry |
| 与每 QP 一个 MR 对齐的独立布局 | 4096 | 1 | entry |
| 复现历史数据 | 4096 | 1 | table |

每种场景分别运行 TP_AWARE=0/1、TCP/UB。entry 依赖 SDK 和 provider 的扩展接口。
当前机器通过 UMDK SDK 实库编译，48 组生命周期与报表组合及失败清理回归通过。
本机没有 /dev/infiniband，entry 与 table 的真实延迟需要在原测试机测量。

## 对照来源

- D:/umdk_learn/umdk/doc/ch/urma/URMA API Guide.ch.md 的 2.2.3 和 2.3.2。
- D:/umdk_learn/umdk/doc/ch/urma/URMA User Guide.ch.md 的 perftest 参数和 9.1。
- D:/umdk_learn/umdk/src/urma/hw/udma/udma_u_tid.c 的 udma_u_alloc_tid 和 udma_u_alloc_tid_ex。
- D:/umdk_learn/umdk/src/urma/lib/urma/core/urma_cp_api.c 的 token/segment 参数检查和引用计数。
- D:/umdk_learn/umdk/src/urma/tools/urma_perftest/perftest_resources.c 的 register_mem 和 TP 绑定流程。
