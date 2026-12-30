"""训练端的单文件指标记录器，只依赖 Python 标准库。

将本文件和新训练脚本一起部署。output_dir 指向本次实验的 所配置的输出目录下的单次运行子目录，
与训练日志在同一级。多卡先归约标量，再由全局 rank 0 写入。每个阶段用独立的
name。断点续训需要接上旧曲线时，沿用保存在 checkpoint 中的 run.run_id。

    import experiment_tracker as tracker
    run = tracker.init(output_dir, name="GRPO", total_steps=max_steps)
    # 每次 optimizer.step() 后，传入实际计算的值
    run.log({"train/loss": loss_value, "reward/mean": mean_reward,
             "reward/format": format_score, "policy/kl": kl}, step=global_step)
    # 评测稀疏记录，沿用训练步数
    run.log({"eval/accuracy": accuracy}, step=global_step)

Transformers 或 TRL Trainer 可用 trainer.add_callback(run.callback())。
日志只追加到 board_metrics.jsonl，不启动服务，不联网。不要在键名中写样例或凭据。
"""
import json
import math
import os
import re
import socket
import stat
import time
import uuid
import warnings
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
METRIC = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.-]+){0,3}")
PRIVATE = re.compile(r"(?:password|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)", re.I)


def _value(x):
    # Accept a single tensor or numpy scalar, never stringify a model output.
    if hasattr(x, "item"):
        x = x.item()
    if type(x) in (float, int) and abs(x) < 1e100 and math.isfinite(x):
        return x
    raise ValueError("指标必须是有限标量")


class Run:
    def __init__(self, output_dir, *, name="train", total_steps=None, rank=None, run_id=None):
        self.path = Path(output_dir) / "board_metrics.jsonl"
        self.name = name
        self.run_id = uuid.uuid4().hex if run_id is None else run_id
        if not all(isinstance(k, str) and NAME.fullmatch(k) and not PRIVATE.search(k)
                   for k in (self.name, self.run_id)):
            raise ValueError("name 和 run_id 请用简短的字母、数字、点、下划线或连字符")
        if total_steps is not None and not (type(total_steps) is int and 0 < total_steps <= 10**10):
            raise ValueError("total_steps 应为正整数")
        self.total = total_steps
        if rank is None:
            rank = next((os.environ[k] for k in ("RANK", "SLURM_PROCID", "OMPI_COMM_WORLD_RANK")
                         if k in os.environ), 0)
        self.writer = int(rank) == 0
        self.pid = os.getpid()
        self.host = socket.gethostname()
        self.warned = set()

    def _warn(self, message):
        if message not in self.warned:
            self.warned.add(message)
            warnings.warn(message, RuntimeWarning, stacklevel=3)

    def log(self, metrics, *, step):
        """Return True if written. Skip invalid items and never stop training on a disk error."""
        if not self.writer or self.pid != os.getpid():
            return False
        if type(step) is not int or not 0 <= step <= 10**10 or not isinstance(metrics, dict):
            self._warn("实验看板跳过了无效的步数或指标字典")
            return False
        if self.total is not None and step > self.total:
            self._warn("实验看板跳过了超过总步数的记录，请核对计数单位")
            return False
        values = {}
        for key, value in metrics.items():
            if (not isinstance(key, str) or len(key) > 64 or not METRIC.fullmatch(key)
                    or PRIVATE.search(key) or len(values) >= 24):
                self._warn("实验看板跳过了无效指标名或超过上限的指标")
                continue
            try:
                values[key] = _value(value)
            except (ValueError, TypeError, RuntimeError, OverflowError):
                self._warn("实验看板跳过了非标量或非有限值")
        if not values:
            return False
        row = dict(board=1, name=self.name, run_id=self.run_id, host=self.host, pid=self.pid,
                   at=time.time(), step=step, total=self.total, metrics=values)
        payload = (json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n").encode()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | os.O_NOFOLLOW
            fd = os.open(self.path, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                    raise OSError("unsafe log")
                if os.write(fd, payload) != len(payload):
                    raise OSError("incomplete write")
            finally:
                os.close(fd)
        except OSError:
            self._warn("实验看板指标未写入，请检查目录权限和空间。训练继续运行。")
            return False
        return True

    def callback(self):
        """Optional Transformers / TRL adapter. No extra import for ordinary loops."""
        from transformers import TrainerCallback
        run = self

        class BoardCallback(TrainerCallback):
            def on_log(self, args, state, control, logs=None, **kwargs):
                if not state.is_world_process_zero or not logs:
                    return
                if run.total is None and state.max_steps > 0:
                    run.total = state.max_steps
                metrics = {}
                for key, value in logs.items():
                    if key in ("epoch", "total_flos", "step") or isinstance(value, (list, tuple, str, dict)):
                        continue
                    if key.startswith("eval_"):
                        key = "eval/" + key[5:]
                    elif key == "reward":
                        key = "reward/mean"
                    elif key == "reward_std":
                        # TRL versions can report a mean of group standard deviations.
                        key = "reward/trainer_std"
                    elif "/" not in key:
                        key = "train/" + key
                    metrics[key] = value
                if metrics:
                    run.log(metrics, step=state.global_step)

        return BoardCallback()


def init(output_dir, **kwargs):
    return Run(output_dir, **kwargs)


def _validate(row):
    fields = {"board", "name", "run_id", "host", "pid", "at", "step", "total", "metrics"}
    if not isinstance(row, dict) or set(row) != fields or type(row["board"]) is not int or row["board"] != 1:
        raise ValueError("字段或版本不符合看板 v1")
    for key in ("name", "run_id"):
        if not isinstance(row[key], str) or not NAME.fullmatch(row[key]) or PRIVATE.search(row[key]):
            raise ValueError("阶段名或运行标识无效")
    if (not isinstance(row["host"], str) or not row["host"] or type(row["pid"]) is not int
            or row["pid"] < 1 or type(row["at"]) not in (float, int) or not 0 < row["at"] < 1e12):
        raise ValueError("主机、进程号或时间戳无效")
    step, total = row["step"], row["total"]
    if type(step) is not int or not 0 <= step <= 10**10:
        raise ValueError("step 必须是非负整数")
    if total is not None and not (type(total) is int and 0 < total <= 10**10 and step <= total):
        raise ValueError("total 无效或小于当前步数")
    metrics = row["metrics"]
    if not isinstance(metrics, dict) or not 1 <= len(metrics) <= 24:
        raise ValueError("单条记录应包含 1 至 24 个数值指标")
    for key, v in metrics.items():
        if len(key) > 64 or not METRIC.fullmatch(key) or PRIVATE.search(key):
            raise ValueError("指标名无效")
        _value(v)
        if key == "train/seconds" and v <= 0:
            raise ValueError("每步耗时应大于 0")
        if key in ("reward/count", "eval/count", "eval/pair_count") and (v <= 0 or int(v) != v):
            raise ValueError("统计分母应为正整数")
        if key in ("eval/accuracy", "eval/paired_accuracy", "policy/clip_fraction") and not 0 <= v <= 1:
            raise ValueError("准确率和裁剪比例应在 0 至 1 之间")


def check_log(path, *, name=None, require=()):
    """Offline validation of a closed sample or a copy, without printing raw records."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("请选择普通指标文件")
    stages = {}
    pairs = [(metric, count) for metric, count in (("reward/mean", "reward/count"),
             ("eval/accuracy", "eval/count"), ("eval/paired_accuracy", "eval/pair_count"))
             if metric in require and count in require]
    with path.open("rb") as stream:
        for index, raw in enumerate(iter(lambda: stream.readline(8193), b""), 1):
            if len(raw) > 8192 or not raw.endswith(b"\n"):
                raise ValueError(f"第 {index} 行过长或尚未写完")
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                raise ValueError(f"第 {index} 行 JSON 无效") from None
            try:
                _validate(row)
            except (ValueError, OverflowError) as err:
                raise ValueError(f"第 {index} 行 · {err}") from None
            tag = row["name"]
            if name is not None and tag != name:
                continue
            if tag not in stages or stages[tag]["id"] != row["run_id"]:
                stages[tag] = dict(id=row["run_id"], total=row["total"], last=0, count=0, keys=set(), coverage={})
            stage = stages[tag]
            if stage["total"] is None:
                stage["total"] = row["total"]
            if row["total"] is not None and stage["total"] != row["total"]:
                raise ValueError(f"第 {index} 行 · 同一次运行的总步数不一致")
            stage["count"] += 1
            stage["last"] = max(stage["last"], row["step"])
            stage["keys"].update(row["metrics"])
            for metric, count in pairs:
                hits = stage["coverage"].setdefault(metric, (set(), set()))
                for i, key in enumerate((metric, count)):
                    if key in row["metrics"]:
                        hits[i].add(row["step"])
            if len(stage["keys"]) > 24:
                raise ValueError(f"第 {index} 行 · 同一阶段超过 24 个指标")
    if not stages:
        raise ValueError("没有符合条件的指标记录")
    for tag, stage in stages.items():
        for metric, count in pairs:
            values, counts = stage["coverage"][metric]
            if values - counts:
                raise ValueError(f"{tag} 第 {min(values - counts)} 步的 {metric} 缺少同一步的 {count}")
        del stage["coverage"]
        missing = set(require) - stage["keys"]
        if missing:
            raise ValueError(f"{tag} 缺少指定指标 " + "、".join(sorted(missing)))
    return stages


def main():
    import argparse
    parser = argparse.ArgumentParser(description="离线检查实验看板指标文件")
    parser.add_argument("--check", required=True, type=Path, help="board_metrics.jsonl 文件路径")
    parser.add_argument("--name", help="只核对指定阶段的指标是否齐全")
    parser.add_argument("--require", nargs="+", default=[], help="每个选中阶段至少出现一次的指标")
    args = parser.parse_args()
    try:
        stages = check_log(args.check, name=args.name, require=args.require)
    except (ValueError, OSError) as err:
        parser.exit(1, f"检查失败 · {err}\n")
    for tag, stage in stages.items():
        print(f"{tag} · {stage['count']} 条记录 · Step {stage['last']}/{stage['total'] or '?'}"
              f" · {len(stage['keys'])} 项指标")
        print("  " + "  ".join(sorted(stage["keys"])))
    print("本地格式检查通过。进程匹配和服务器权限需在实际环境确认。")


if __name__ == "__main__":
    main()
