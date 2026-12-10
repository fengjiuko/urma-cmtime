# URMA 与 RDMA 建联测试打点逻辑及函数调用位置

本文对应 2026-12-04 的代码版本，列出实际执行的打点位置、开始与结束边界、样本粒度和阶段包含关系。

2026-12-10 工作区修订增加 CM API 与工作队列打点，并新增 RDMA 共享 MR 布局，
新增边界及历史 avg 列口径见 [测试方法复核](rdma-urma-methodology-audit.md)。

| 仓库 | 对应提交 | 被测程序 |
| --- | --- | --- |
| urma-cmtime | [`49c0c17`](https://github.com/fengjiuko/urma-cmtime/commit/49c0c17de20d4a571d91cb6d5010f32e84b5ee20) | `urma_cmtime`，TCP / UB 管理通道 |
| rdma-core-hyf | [`00019e9`](https://github.com/fengjiuko/rdma-core-hyf/commit/00019e92858ebb240f3cd744253858f8bc84bb35) | `cmtime_tcp`、`cmtime` |

双机测试命令见 [统一测试步骤](unified-testing.md)。以下源码链接固定到上述提交，行号随该版本核对。

## 1. 共同计时规则

- 各端使用本机 `CLOCK_MONOTONIC`，原始耗时保存为整数纳秒，报表换算为微秒。
- `call` 表示单条连接的一次调用窗口，`async` 表示从发起到异步完成处理的窗口，`batch` 表示本端整批连接的窗口。
- 调用窗口包含该位置的参数准备、包装函数和状态更新等实际代码开销；具体边界见下表。
- 建联窗口中的交换与同步包含本端等待对端的时间。两端分别统计，避免依赖跨机时钟对齐。
- 原始样本在计时后输出。比较时按协议、角色、连接数、线程数、共享接收资源、TP 模式和 segment 大小分别分组。
- p50 / p99 从同组原始样本排序后取第 `ceil(0.50 × n)` / `ceil(0.99 × n)` 个值。它们是经验分位数，可信程度结合样本数、有效轮次和重复测试稳定性判断。
- 逐连接分位数与整批分位数分别计算。包含关系中的父窗口与子阶段分别展示，各阶段 p50 / p99 也分别计算。

时钟实现见 URMA [`now_ns()`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/control.c#L17) 与 RDMA [`gettime_ns()`](https://github.com/fengjiuko/rdma-core-hyf/blob/00019e92858ebb240f3cd744253858f8bc84bb35/librdmacm/examples/common.h#L129)。

## 2. URMA TCP / UB 管理通道

两种管理通道共用 `run_round()` → `establish()` → `run_step()` → `run_operation()` 业务建联路径。`control_exchange()` 和 `control_phase()` 根据管理通道选择 TCP 或 UB 实现。

### 2.1 逐连接 API 打点

统一包装位置在 [`run_step()`，benchmark.c:401](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/benchmark.c#L401)。第 414 行取开始时间，第 415 行调用 `run_operation()`，读取 `errno` 后，第 417 行取结束时间。成功样本由 `record_success()` 保存，失败数单列。

下表行号均位于 [`src/benchmark.c`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/benchmark.c#L257) 的 `run_operation()`。

| 原始阶段名 | 实际函数调用处 | 内容与启用条件 |
| --- | --- | --- |
| `create_jetty` | 第 262 行 `urma_create_jetty()` | 创建本地业务 Jetty |
| `alloc_seg_buffer` | 第 264–271 行，`sysconf()`、`posix_memalign()` 在第 269 行 | 按页对齐分配每连接缓冲区，`segment_bytes > 0` |
| `init_seg_buffer` | 第 274 行 `memset()` | 清零并触碰缓冲区，`segment_bytes > 0` |
| `alloc_token_id` | 第 277 行 `urma_alloc_token_id()` | 分配 token ID，`segment_bytes > 0` |
| `register_seg` | 第 284 行 `urma_register_seg()` | 包含 segment 配置构造与本地注册，`segment_bytes > 0` |
| `import_seg` | 第 290 行 `urma_import_seg()` | 包含访问 / 映射属性准备与远端 segment 导入，`segment_bytes > 0` |
| `get_tp` | 第 297 行 `urma_get_tp_list()` | 按本地 / 对端 EID 获取一个 RC/RTP，`tp_aware = 1` |
| `import_jetty` | 第 302 行 `urma_import_jetty_ex()`；第 303 行 `urma_import_jetty()` | TP aware 选择 `_ex`，默认选择普通接口 |
| `bind_jetty` | 第 306 行 `urma_bind_jetty_ex()`；第 307 行 `urma_bind_jetty()` | 绑定本地和远端 Jetty；窗口包含状态更新，TP aware 下接受 `URMA_EEXIST` |
| `unbind_jetty` | 第 314 行 `urma_unbind_jetty()` | 解绑定并更新状态 |
| `unimport_jetty` | 第 320 行 `urma_unimport_jetty()` | 释放远端 Jetty 导入对象并更新指针 |
| `delete_jetty` | 第 326 行 `urma_delete_jetty()` | 删除本地 Jetty 并更新指针 |
| `unimport_seg` | 第 332 行 `urma_unimport_seg()` | 释放远端 segment 导入对象，`segment_bytes > 0` |
| `unregister_seg` | 第 338 行 `urma_unregister_seg()` | 注销本地 segment，`segment_bytes > 0` |
| `free_seg_buffer` | 第 344 行 `free()` | 释放缓冲区，`segment_bytes > 0` |
| `free_token_id` | 第 348 行 `urma_free_token_id()` | 释放 token ID，`segment_bytes > 0` |

每个阶段的旧表格 `total` 是 `run_step()` 第 407–431 行的整批循环时间，包含循环、条件判断和样本记录。`stage_samples_ns` 保存上述逐连接窗口。

### 2.2 整批交换与同步

调用位置在 [`establish()`，benchmark.c:476](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/benchmark.c#L476)。

| 原始阶段名 | 打点 / 函数调用位置 | 计时内容 |
| --- | --- | --- |
| `exchange_segments` | 第 492–494 行，调用 `exchange_segments()` | segment 描述符编码、整批交换、解码，`segment_bytes > 0` |
| `exchange_ids` | 第 504–506 行，调用 `exchange_ids()` | Jetty 的 EID、UASID、ID 编码、整批交换、解码 |
| `exchange_tps` | 第 519–521 行，调用 `exchange_tps()` | TP handle 与 PSN 编码、交换、解码，`tp_aware = 1` |
| `sync_create` | 第 481 行 `timed_phase(STAGE_CREATE, ...)` | 确认双方创建结果 |
| `sync_register_seg` | 第 489 行 `timed_phase(STAGE_REGISTER_SEG, ...)` | 确认双方注册结果，`segment_bytes > 0` |
| `sync_import_seg` | 第 500 行 `timed_phase(STAGE_IMPORT_SEG, ...)` | 确认双方导入 segment 结果，`segment_bytes > 0` |
| `sync_get_tp` | 第 516 行 `timed_phase(STAGE_GET_TP, ...)` | 确认双方获取 TP 结果，`tp_aware = 1` |
| `sync_import_jetty` | 第 528 行 `timed_phase(STAGE_IMPORT, ...)` | 确认双方导入 Jetty 结果 |
| `sync_bind_jetty` | 第 532 行 `timed_phase(STAGE_BIND, ...)` | 确认双方绑定完成，对应统一指标 `ready_sync` |

同步计时统一在 [`timed_phase()`，benchmark.c:91–98](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/benchmark.c#L91)，包围 `control_phase()`。三个交换函数内部都调用 `control_exchange()`，窗口覆盖序列化和传输处理。

### 2.3 整体窗口与执行顺序

`batch_ready` 在 [`run_round()` 第 561–564 行](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/benchmark.c#L561) 包围 `establish()`，从本批创建 Jetty 前开始，到确认双方绑定完成结束。其前面已完成测试数组分配与阶段同步。

```text
create_jetty → sync_create
  → [alloc_seg_buffer → init_seg_buffer → alloc_token_id → register_seg
     → sync_register_seg → exchange_segments → import_seg → sync_import_seg]
  → exchange_ids
  → [get_tp → sync_get_tp → exchange_tps]
  → import_jetty → sync_import_jetty
  → bind_jetty → sync_bind_jetty
```

方括号内分别由 `segment_bytes > 0` 和 `tp_aware = 1` 启用。`local_setup` 在第 631 行附近按连接累加所有已启用的建立阶段调用样本，再求分位数，覆盖创建、可选内存管理、可选 TP 获取、导入和绑定。

拆除位于 `batch_ready` 结束之后，先解绑定、释放远端 Jetty、同步、删除本地 Jetty，再释放远端 segment。确认双方均释放 segment 导入对象后，才注销本地 segment、释放 token 和缓冲区。

TP 默认模式使用普通 import / bind，由 URMA provider 管理 TP；TP aware 模式增加 TP 获取、handle / PSN 交换和 `_ex` 接口调用。双方本地设备与 EID 仍由命令行配置。

### 2.4 初始化、管理通道和验证内存

| 输出 / scope | 函数与打点位置 | 覆盖内容 |
| --- | --- | --- |
| `endpoint_setup_us` | [`main.c:246–249`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/main.c#L246) 包围 `endpoint_open()` | URMA 初始化、设备查询、创建 Context / JFC / JFR 等一次性业务资源初始化 |
| `memory_sample_ns ub_control` | [`control_ub.c:266–286`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/control_ub.c#L266)；清理第 408–422 行 | 管理通道 `posix_memalign()`、`memset()`、`urma_register_seg()`、`urma_unregister_seg()`、`free()` |
| `memory_sample_ns verify` | [`endpoint.c:163–184`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/src/endpoint.c#L163)；清理第 126–139 行 | 独立验证缓冲区分配、初始化、注册、注销、释放；初始化还包含消息内容复制 |

这些样本单列输出。管理通道创建和握手在正式业务轮次前完成；收发验证使用独立轮次。Context / JFC / JFR 当前合并在 `endpoint_setup_us` 中。

## 3. RDMA TCP 建联

源码 [`librdmacm/examples/cmtime_tcp.c`](https://github.com/fengjiuko/rdma-core-hyf/blob/00019e92858ebb240f3cd744253858f8bc84bb35/librdmacm/examples/cmtime_tcp.c#L433)。本路径用 TCP 交换信息，由应用调用 verbs 配置 RC QP。

### 3.1 逐连接打点

`record()` 第 387–397 行取结束时间，保存原始纳秒样本和旧统计值。以下均为 `call` 粒度。

| 原始阶段名 | 函数调用 / 打点位置 | 计时内容 |
| --- | --- | --- |
| `create_qp` | `run_batch()` 第 494–496 行，`ibv_create_qp()` 在第 495 行 | 创建一个 RC QP；本次 `ibv_qp_init_attr` 拷贝在开始计时前 |
| `init_qp_attr` | `modify_qps()` 第 411–419 行 | 拷贝应用构造的 INIT 属性模板 |
| `init_qp` | 第 420–422 行 `ibv_modify_qp()` | 提交 INIT 状态配置 |
| `rtr_qp_attr` | 第 411–419 行 | 拷贝 RTR 模板，填写对端 QPN、接收 PSN，含字节序转换 |
| `rtr_qp` | 第 420–422 行 `ibv_modify_qp()` | 提交 RTR 状态配置 |
| `rts_qp_attr` | 第 411–419 行 | 拷贝 RTS 模板，填写本端发送 PSN，含字节序转换 |
| `rts_qp` | 第 420–422 行 `ibv_modify_qp()` | 提交 RTS 状态配置 |
| `destroy_qp` | `run_batch()` 第 553–555 行，`ibv_destroy_qp()` 在第 554 行 | 销毁一个 QP |

`modify_qps()` 第 404–429 行另有整批阶段 `total`，包含属性准备、状态提交、循环与统计处理。

### 3.2 整批打点

| 原始阶段名 | `run_batch()` 内的位置 | 起止边界 |
| --- | --- | --- |
| `exchange_qp` | 第 511–523 行 | `exchange()` 交换整批 QPN / PSN，包含对端字段校验 |
| `peer_ready` | 第 534–545 行 | QP 配置完成后，`exchange()` 双方交换并校验 ready 状态 |
| `batch_ready` | 第 490–544 行 | 首个 QP 创建循环前，到双方 ready 确认完成 |
| `full_connect` | 同上 | 该 TCP 程序中与 `batch_ready` 使用同一数值 |

```text
create_qp → init_qp_attr / init_qp → exchange_qp
  → rtr_qp_attr / rtr_qp → rts_qp_attr / rts_qp → peer_ready
```

TCP 控制连接、设备 / PD / CQ / 可选 SRQ 初始化、静态设备地址交换、测试数组分配和第 481 行的批次开始同步均发生在该窗口前。拆除及第 568 行拆除同步在窗口后。

### 3.3 可选的业务缓冲区

两端设置相同的 `--segment-bytes` 后，RDMA TCP 在创建 QP 后、INIT 前执行以下阶段。
缓冲区大小协商在正式计时开始前完成。

| 原始阶段名 | 粒度 | 计时内容 |
| --- | --- | --- |
| `alloc_seg_buffer` | 逐连接 | 页对齐分配缓冲区 |
| `init_seg_buffer` | 逐连接 | 清零并触页 |
| `register_mr` | 逐连接 | 调用 `ibv_reg_mr()` |
| `sync_register_seg` | 整批 | 确认双方完成 MR 注册 |
| `exchange_segments` | 整批 | 编码、交换并校验 MR 描述符 |

以上阶段计入 `batch_ready`。之后的 `deregister_mr` 和 `free_seg_buffer` 在 QP 销毁后单列计时。

## 4. RDMA CM 建联

源码 [`librdmacm/examples/cmtime.c`](https://github.com/fengjiuko/rdma-core-hyf/blob/00019e92858ebb240f3cd744253858f8bc84bb35/librdmacm/examples/cmtime.c#L167)。`start_perf()` / `end_perf()` 第 167–172 行记录逐连接时间，`start_time()` / `end_time()` 第 173–176 行记录整批时间。

下表针对实际创建 QP 的 `group=qp_conn`。`group=cm_conn` 使用模拟 QP 操作，`group=socket` 为 socket 测试，报表按组分开。

### 4.1 调用与异步事件打点

| 原始阶段名 | 开始位置 | 结束位置 / 被测调用 | 粒度与范围 |
| --- | --- | --- | --- |
| `create_id` | `create_ids()` 第 742 行 | 第 743 行 `rdma_create_id()`，第 749 行结束 | `call`，客户端主动创建 CM ID |
| `bind_addr` | `client_connect()` 第 1006 行 | 第 1007 行 `rdma_bind_addr()`，第 1012 行结束 | `call`，客户端绑定本地地址 |
| `resolve_addr` | `resolve_addr()` 第 561 行，随后调用 `rdma_resolve_addr()` | `cma_handler()` 第 651 行处理 `ADDR_RESOLVED` 时结束 | `async`，覆盖地址解析、重试和完成事件处理前的等待 |
| `resolve_route` | `resolve_route()` 第 577 行，随后调用 `rdma_resolve_route()` | `cma_handler()` 第 655 行处理 `ROUTE_RESOLVED` 时结束 | `async`，覆盖路由解析、重试和完成事件处理前的等待 |
| `create_qp` | `create_qp()` 第 474 行 | 第 478 行 `ibv_create_qp()`，第 486 行结束 | `call`，包含一次起始时间原子更新；前面的共享资源初始化、锁和属性准备在本调用样本外 |
| `init_qp_attr` / `rtr_qp_attr` / `rts_qp_attr` | `modify_qp()` 第 497 行 | 第 498 行 `rdma_init_qp_attr()`，第 503 行结束 | `call`，从 CM ID 获取对应状态的 QP 属性和 mask |
| `init_qp` / `rtr_qp` / `rts_qp` | `modify_qp()` 第 505 行 | 第 507 行 `ibv_modify_qp()`，第 516 行结束 | `call`，提交对应 QP 状态 |
| `cm_connect`，客户端 | `connect_qp()` 第 547 行，随后调用 `rdma_connect()` | `connect_response()` 第 596 行 | `async`，包含响应等待、工作队列调度、RTR / RTS 属性和状态配置、`rdma_establish()` |
| `cm_connect`，服务端 | `cma_handler()` 第 666 行，已收到 `CONNECT_REQUEST` | 第 675 行处理 `ESTABLISHED` 时结束 | `async`，包含请求任务排队、QP 创建、INIT / RTR / RTS、`rdma_accept()` 和建立事件等待 |
| `establish`，客户端 | `connect_response()` 第 592 行 | 第 593 行 `rdma_establish()`，第 594 行结束 | `call`，包含在客户端 `cm_connect` 内 |
| `disconnect` | `client_disconnect()` 第 624 行；`server_disconnect()` 第 636 行 | 第 625 / 637 行 `rdma_disconnect()`，第 626 / 638 行结束 | `call`，计 API 返回窗口；后续拆除协调另行进行 |
| `destroy_qp` | `destroy_qps()` 第 774 行 | 第 776 行 `ibv_destroy_qp()`，第 777 行结束 | `call`，包含对象存在判断 |
| `destroy_id` | `destroy_ids()` 第 760 行 | 第 762 行 `rdma_destroy_id()`，第 763 行结束 | `call`，包含对象存在判断 |

服务端 [`req_handler()` 第 613 行](https://github.com/fengjiuko/rdma-core-hyf/blob/00019e92858ebb240f3cd744253858f8bc84bb35/librdmacm/examples/cmtime.c#L600) 调用 `rdma_accept()`，目前合并在服务端 `cm_connect` 中。服务端收到请求后由 CM 提供连接 ID，因此没有与客户端相同的主动 `create_id` / `bind_addr` 样本。

### 4.2 整批同步与整体窗口

| 原始阶段名 | 调用位置 | 起止边界 |
| --- | --- | --- |
| `sync_init`，客户端 | `client_connect()` 第 1055–1057 行 | 包围 `do_sync(STEP_INIT_QP)`，在本端 QP 全部 INIT 后执行 |
| `sync_init`，服务端 | `server_connect()` 第 965–967 行 | 包围同一 `do_sync()`；此时等待客户端完成 INIT，服务端 QP 在收到请求后创建 |
| `peer_ready`，客户端 | 第 1069–1072 行 | 包围 `do_sync(STEP_CONNECT)`，在本端全部连接处理完成后确认对端 |
| `peer_ready`，服务端 | 第 972–975 行 | 在全部 `ESTABLISHED` 后执行同一确认 |
| `batch_ready`，客户端 | 第 1035–1036 行开始，第 1071 行结束 | 从开始派发本批 QP 创建任务，到最终双方 ready 同步结束 |
| `batch_ready`，服务端 | 首次 `create_qp()` 第 474–476 行记录起点，第 974 行结束 | 从首个本地 QP 创建调用窗口，到最终双方 ready 同步结束 |
| `full_connect`，客户端逐连接 | `create_ids()` 第 741 行开始，`connect_response()` 第 597 行结束 | 从该连接的 CM ID 创建前，到本端连接响应处理完成；包含期间批次等待 |
| `full_connect`，客户端整批 | `client_connect()` 第 1000 行开始，第 1067 行结束 | 从批量创建 CM ID 前，到本端全部连接响应处理完成；最终 `peer_ready` 位于其后 |

CM 的 `do_sync()` 使用额外控制通道。CM 协议本身负责连接信息交换，统一表中将 `endpoint_exchange` 标记为 `included_in_cm_connect`。

客户端执行顺序如下。

```text
create_id → bind_addr → resolve_addr → resolve_route
  → create_qp → init_qp_attr / init_qp → sync_init
  → rdma_connect → CONNECT_RESPONSE
  → rtr_qp_attr / rtr_qp → rts_qp_attr / rts_qp
  → establish → peer_ready
```

服务端执行顺序如下。

```text
sync_init → CONNECT_REQUEST
  → create_qp → init_qp_attr / init_qp
  → rtr_qp_attr / rtr_qp → rts_qp_attr / rts_qp
  → rdma_accept → ESTABLISHED → peer_ready
```

`batch_ready` 将比较起点统一到业务端点创建阶段。CM 两端的具体起点保留上述区别，客户端还包含创建任务派发和等待。CM 服务端 `cm_connect` 从请求到达后开始，早于其 `batch_ready`，因此该父子关系在报表中单独处理。

## 5. 对齐阶段与当前覆盖范围

| 统一指标 | URMA TCP / UB | RDMA TCP | RDMA CM |
| --- | --- | --- | --- |
| `endpoint_create` | `urma_create_jetty()` | `ibv_create_qp()` | `ibv_create_qp()` |
| `memory_register` | `urma_register_seg()`，需 `segment_bytes > 0` | `ibv_reg_mr()`，需 `segment_bytes > 0` | 当前未打点 |
| `memory_exchange` | `exchange_segments`，需 `segment_bytes > 0` | `exchange_segments`，需 `segment_bytes > 0` | 当前未打点 |
| `memory_import` | `urma_import_seg()`，需 `segment_bytes > 0` | 接收远端地址和 rkey，计入 `memory_exchange` | 当前未打点 |
| `endpoint_exchange` | `exchange_ids`，批量 | `exchange_qp`，批量 | 合并在 `cm_connect` |
| `init_attr` / `rtr_attr` / `rts_attr` | API 内部由 provider 处理 | 应用模板拷贝与字段填充 | `rdma_init_qp_attr()` |
| `init_state` / `rtr_state` / `rts_state` | API 内部由 provider 处理 | `ibv_modify_qp()` | `ibv_modify_qp()` |
| `tp_get` / `tp_exchange` | TP aware 时单列，默认由 provider 管理 | 无对应独立阶段 | 无对应独立阶段 |
| `endpoint_import` / `transport_bind` | import / bind 接口 | 主要体现在 QP 属性与状态配置 | 主要体现在 CM 处理和 QP 属性与状态配置 |
| `ready_sync` | `sync_bind_jetty` | `peer_ready` | `peer_ready` |
| `batch_ready` | 创建 Jetty 前到确认双方绑定完成 | 创建 QP 前到确认双方 ready | 上节列明的本端 QP 创建阶段到确认双方 ready |

统一名称用于定位相同目的的阶段。TCP 的属性阶段测应用准备工作，CM 的属性阶段测 CM API 调用，两者在报表中保留 `mode` 和原始 `operation` 以区分。

当前细化层次为应用 API 与事件边界。URMA Context / JFC / JFR 仅有初始化总计。RDMA CM 的 `rdma_accept()` 合并在服务端 `cm_connect`。

## 6. 原始输出与统计对应关系

```text
timing_begin version=1 stack=... mode=... role=... group=... connections=... tp_aware=... segment_bytes=... shared_receive=... threads=...
stage_samples_ns create_jetty 1200 1300 ...
stage_batch_ns exchange_ids 18000
stage_batch_ns batch_ready 95000
timing_end status=ok
```

上面是结构示意，省略号和数值用于说明格式。`stage_samples_ns` 为逐连接序列，长序列每 128 个样本换行；`stage_batch_ns` 每轮每阶段一个样本。URMA 还输出本轮 `stage_percentiles`，RDMA 原始块由统一报表计算分位数。

[`tools/cmtime_compare.py`](https://github.com/fengjiuko/urma-cmtime/blob/49c0c17de20d4a571d91cb6d5010f32e84b5ee20/tools/cmtime_compare.py#L15) 将原始阶段映射为 `phase`、`metric`、`operation`、`scope`、`relation` 和 `parent`，输出 `samples.csv` 与 `summary.csv`。`relation=inclusive` 表示覆盖子阶段的窗口，例如 `batch_ready`、`full_connect`、`cm_connect`。

统计合并同一配置下的原始样本后计算 p50 / p99，同时输出 `runs`、`percentile_samples`、`p99_tail_samples`。例如每轮 100 条连接、重复 100 轮，一个完整逐连接阶段有 10,000 个样本，整批阶段有 100 个样本。旧输出中的均值保留作辅助观测。
