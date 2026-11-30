# urma_cmtime 批量测试与时延分析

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

脚本为所有配置轮次预分配端口，用 `ss` 等待服务端监听后启动对应客户端。各轮日志、端口、配置及进程退出码保存在结果目录。默认一轮失败就停止，使用 `--keep-going` 可以继续剩余轮次。每次测试使用新的结果目录。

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
| `stages.csv` | 各进程逐阶段的计数、最小、平均、最大、累计和总耗时 |
| `summary.csv` | 按场景、每进程连接数、并发进程对数、端别汇总的有效轮次及统计 |
| `bottlenecks.md` | 每个配置的最慢建连步骤、最慢拆连步骤和批量就绪数据 |
| `plots/*.png` | 固定一维并发参数，沿另一维比较场景。区分服务端和客户端 |

每个阶段的聚合均值按成功调用次数加权。批量就绪图对每一轮、每一端取各进程自己记录的 `batch_ready_us` 最大值，再对有效轮次求均值，表示最慢进程的批次就绪耗时。阶段图的纵轴使用对称对数刻度，小于 1 µs 的区域为线性。阶段完整、双端退出成功且通过所要求验证的轮次进入图表。历史日志导入使用记录中的阶段计数和验证标记。只有一个实测配置时显示测量点。

图表和报表的测量值均来自 `urma_cmtime`。业务启停日志只用于排查调度状态。
