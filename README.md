# Codex 实验看板 · Experiment Board

在 Codex 对话右侧看训练进度、预计结束时间、GPU 占用和 Loss / Reward 曲线。双击任务卡片，就能回到发起实验的那条对话。

**按需查询** · **跨对话共享** · **无需独立网页** · **MIT**

![模拟数据。左侧是花卉分类的训练损失，右侧是迷宫导航的平均奖励。](docs/preview.png)

图中的任务、时间、主机、账号、显存和指标均由[演示脚本](tests/panel.cjs)生成。两侧分别展示浅色和深色主题。

## 安装

本机需要支持插件和 MCP App 侧栏的 Codex 桌面客户端、带 `plugin` 命令的 Codex CLI、Git 和 Python 3.9+。插件运行时仅依赖 Python 标准库。桌面端以 macOS 为验证环境，暂不支持原生 Windows。

在本机终端执行这两条命令。安装过程使用独立的 [Codex 插件市场](https://developers.openai.com/plugins/build/plugins)。

```sh
codex plugin marketplace add https://github.com/Wzh10032/codex-experiment-board.git
codex plugin add experiment-board@experiment-tools
```

重新打开 Codex，在新对话里说 **「打开实验看板」**，或在右侧面板中选择 **实验看板**。首次打开是空看板，可以直接点 **补充** 记录本机任务。打开面板、切换对话、查看曲线都只读本机数据。

<details>
<summary>离线安装、更新和排查</summary>

- **从 ZIP 安装**　下载 [v1.1.0 源码包](https://github.com/Wzh10032/codex-experiment-board/archive/refs/tags/v1.1.0.zip)，解压后在含有 `.agents` 和 `plugins` 的根目录执行 `codex plugin marketplace add "$PWD"`，再执行上面的第二条命令。请保留这个本地市场目录。
- **从 GitHub 更新**　依次执行 `codex plugin marketplace upgrade experiment-tools` 和 `codex plugin add experiment-board@experiment-tools`，再重启客户端。
- **看不到面板**　先用 `codex plugin --help` 和 `codex mcp get experiment_board --json` 检查命令可用、服务已启用，确认桌面端和 CLI 使用同一个 Codex 数据目录，且桌面端能找到 `python3`。如果旧对话没有加载新插件，重启客户端后在新对话中打开。侧栏需要桌面客户端支持，单独的终端不能展示图形面板。
- **移除插件**　执行 `codex plugin remove experiment-board@experiment-tools`。已保存的个人数据在插件缓存目录之外。

</details>

## 接入自己的服务器

1. 在本机的 SSH 配置中给每台远端 Linux 主机设置一个别名，例如 `gpu-a`。先在终端确认 `ssh gpu-a` 指向正确的主机，核对主机指纹，并确保 `ssh -o BatchMode=yes gpu-a 'python3 --version'` 能免交互成功。需要 Linux 的 `/proc`、procps 的 `ps` 和 Python 3.9+。GPU 视图还需要 NVIDIA 驱动和 `nvidia-smi`。
2. 在侧栏点击 **添加服务器**，输入别名 `gpu-a` 和远程输出目录，例如 `~/outputs`。已有配置可以用顶部的设置按钮修改。支持 1 至 8 台主机，每台配置一个输出根目录。只填 SSH 别名，不向插件提供密码或私钥。
3. 点击 **保存** 后，按 **立即查询** 获取一次快照。没有定时轮询。查询失败时保留上次记录并标注待核实，避免误报实验结束。

### 怎么读 GPU 占用

每次点击 **立即查询**，每台主机只建立一次 SSH 连接。采集器立即读取一次整机 GPU 数据，之后每隔 2 秒再读一次，共 10 次，首尾相隔约 18 秒。连接和读取任务还需要一些时间。采样结束后不会继续轮询。

- **填充高度** 表示整卡显存占比或 GPU 利用率的算术平均值。按 GPU UUID 分组，两项指标分别跳过无效读数。悬停可查看有效次数、均值和末次读数。没有有效值时显示「—」。
- **颜色和用户名** 反映采样结束时能核实的进程归属。期间如果换人用卡，均值会包含之前的负载。任务详情中的进程显存取自最后的进程表。
- 均值适合观察持续负载，短暂的峰值可能被平滑或漏采。安排新任务前请重新核对当前进程和剩余显存。

### 用模拟实验试一次

可选。把 [demo_train.py](plugins/experiment-board/demo_train.py) 和 [experiment_tracker.py](plugins/experiment-board/experiment_tracker.py) 放到远端同一目录，在该目录下执行以下命令。假设上一步配置的输出根目录为 `~/outputs`。

```sh
python3 demo_train.py --output "$HOME/outputs/flowers_demo"
```

演示运行约一分钟，使用合成数据，无需 GPU。运行期间点一次 **立即查询**，单击卡片查看两条曲线。演示结束后再查询一次，可在 **历史** 中查看完成记录。再次运行时换一个新的子目录。

## 让看板识别真实实验

每次运行在输出根目录下用一个单独的一级子目录，例如 `~/outputs/flowers_v2`。建议目录名只使用字母、数字、中文、下划线或连字符。把工作目录或标准输出、错误日志放在那里，让采集器能把进程和曲线对应起来。

```sh
run="$HOME/outputs/flowers_v2"
mkdir -p "$run"
python3 train.py >"$run/train.log" 2>&1
```

采集器跟踪 SSH 登录账号的 GPU 进程和可识别的后台脚本，将同一实验的父子进程分组。没有进程匹配时，仅在目录里放一个日志文件不会创建任务。**只在两次查询之间短暂运行且从未被看到的任务可能遗漏**，这类任务可以手动补充。

| 想看到的内容 | 训练代码需要提供什么 |
| --- | --- |
| 运行时长、进程、GPU 归属与负载 | 进程和设备信息能被当前账号读取即可。悬停查看可核实的占用账号，点击自己的 GPU 筛选任务 |
| 进度与预计结束时间 | 上报当前步与总步数。提供每次优化器更新的秒数，或等待两次有进展且间隔足够的快照 |
| Loss、奖励与自定义曲线 | 推荐下文的记录器。也支持从 `progress.json`、`training.jsonl`、`train.jsonl` 等读取常见数值字段 |
| 已完成或异常 | 主流程结束时在实验目录写入 `exit.json`，例如 `{"exit_code": 0}`。主进程消失且没有终态记录时，连续两次确认后归为「退出待核实」 |
| 发起实验的对话 | 双击未关联卡片，按本机对话名搜索或粘贴 Codex 对话链接。可在详情中更改或解除关联 |

### 训练指标

把 [experiment_tracker.py](plugins/experiment-board/experiment_tracker.py) 放在训练脚本旁。输出目录与训练日志使用同一个实验目录。以下为训练循环中的示例，变量取自你的训练代码。

```python
import experiment_tracker as tracker

run = tracker.init(output_dir, name="train", total_steps=max_steps)
# 更新优化器之后，使用实际的全局步数
run.log({
    "train/loss": loss_value,
    "train/seconds": seconds_per_step,
    "train/grad_norm": grad_norm,
}, step=global_step)

# 只在计算了奖励时记录平均值和有效样本数
run.log({"reward/mean": reward_mean, "reward/count": valid_samples}, step=global_step)
```

- 只记录有限标量。缺失值直接省略。分布式训练请先聚合各卡数据，再由全局 rank 0 写入。评测准确率建议同时记录 `eval/accuracy` 和 `eval/count`。
- 每个阶段用独立的 `name`。断点续训可保存并复用 `run.run_id`。使用 Transformers 或 TRL Trainer 时，也可以调用 `trainer.add_callback(run.callback())`。
- 记录器追加写入 `board_metrics.jsonl`。每个任务最多读取 4 个阶段，每阶段 24 项指标，每项最多显示最近 2,048 个记录点。可切换近 100 步、20 点均线和对照曲线。图下方的 **任务详情** 默认折叠。

### 关联发起对话

可以在发起任务的 Codex 对话里说「用实验看板登记刚启动的任务」。也可在本机插件目录中运行以下命令，替换为实际的别名、目录名和主进程 PID。

```sh
python3 -I -B register_launch.py --server gpu-a --project flowers_v2 --pid 12345
```

脚本只在本机读取 `CODEX_THREAD_ID`。启动超过两分钟后登记，需加 `--start` 和真实启动时间的 Unix 秒数。关联按主机、项目、PID 和时间匹配。单击卡片查看详情，双击通过 [Codex 对话链接](https://learn.chatgpt.com/docs/reference/commands) 打开原对话。该功能依赖本机 Codex 的对话索引和链接处理程序，客户端版本变化可能影响跳转。

## 数据与权限

- 默认数据目录为 `~/.codex/experiment-board/`。如设置了 `CODEX_HOME`，则位于该目录下的 `experiment-board/`。同一用户的各个对话共用配置、任务和快照。
- 点击查询才用系统 SSH 向所选主机发送只读 Python 脚本和该主机上次任务的进程标识、启动时间及路径。远端不需要安装常驻服务。采集器不修改实验、不终止进程。
- 快照可能包含项目名、进程号、路径、设备占用账号、数值指标和时间。采集器不会回传完整的训练日志、命令行或训练样本。插件本身不把快照上传到 GitHub。
- 对话选择器只读本机对话索引中的标题等元数据，不扫描聊天正文。关联记录及手动备注不发给训练服务器。分享截图前请检查其中的账号、路径和对话标题。

## 开发

```sh
python3 -I -B -m unittest discover -s tests
node --check plugins/experiment-board/panel.js
```

可选的界面测试需要 Node.js、Playwright 和 Chromium。运行 `node tests/panel.cjs` 验证交互，追加 `--render` 重新生成示例图。测试使用模拟宿主，拦截所有外部页面请求。

[MIT License](LICENSE)
