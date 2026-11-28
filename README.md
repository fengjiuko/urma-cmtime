# urma_cmtime

`urma_cmtime` 测量两台 Linux 主机之间 URMA RC 连接建立和拆除的开销。当前使用原生 UDMA 设备、RTP 和同步 liburma API。测试进程通过 TCP 管理地址交换 Jetty 标识，双方各自导入并绑定对端 Jetty。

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

两端的 `--connections` 和 `--verify` 必须一致。默认测 100 对 Jetty，参数范围为 1 到 1,000,000，实际规模取决于两端设备和可用资源。`--timeout-ms` 默认 30,000 毫秒，控制等待连接、每次 TCP 消息交换和收发验证轮询。同步 URMA 调用的等待由驱动处理。所有选项见 `--help`。

## 计时口径

每端使用自己的单调时钟。Context、JFC、JFR 在各轮间共用，`endpoint_setup_us` 单独显示其初始化耗时。工具先预热一对 Jetty，再进行正式批量测试。各端在每个阶段内串行处理 Jetty。

| 输出 | 含义 |
| --- | --- |
| `create_jetty`、`import_jetty`、`bind_jetty` | 创建本地端点、导入远端端点、执行 RC 绑定 |
| `unbind_jetty`、`unimport_jetty`、`delete_jetty` | 解绑定、释放远端对象、删除本地端点 |
| `ok`、`failed`、`skipped` | 各阶段的成功、失败和未执行数 |
| `min`、`avg`、`max`、`sum` | 各阶段成功样本的单次耗时统计，单位为微秒 |
| `total` | 本端处理整批该阶段的耗时，单位为微秒 |
| `exchange_ids_us` | 正式批次的 Jetty 标识编码、TCP 交换和解码时间 |
| `batch_ready_us` | 从开始创建本批 Jetty，到本端确认双方完成绑定。包含标识交换和阶段同步 |
| `connections/s` | 正式批次的连接对数除以本端的批量就绪时间 |

`--verify` 在正式计时结束后新建一对 Jetty，双方各发一个 8 字节消息，检查 SEND 和 RECV 完成项、接收长度与内容。任一阶段失败时，程序尝试回收已取得的资源并返回非零退出状态。

阶段统计参考 [rdma-core cmtime](https://github.com/linux-rdma/rdma-core/blob/4b7b208c6ba521aef52c6d6205677cd70942dafd/librdmacm/examples/cmtime.c)。URMA 生命周期参考 [UMDK urma_perftest](https://github.com/openeuler-mirror/umdk/tree/master/src/urma/tools/urma_perftest)。[实现方案](tasks/plan.md)

## 批量测试与折线图

使用 [批测配置与报告工具](tools/README.md) 扫描连接数、并行进程数和业务场景，输出 CSV、瓶颈摘要和按客户端、服务端分列的时延图。
