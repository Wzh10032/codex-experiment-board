"""Optional one-minute synthetic job. Writes only to a new directory, uses no GPU."""
import argparse
import json
import math
import os
from pathlib import Path
import random
import time

import experiment_tracker as tracker


def main():
    parser = argparse.ArgumentParser(description="Generate synthetic loss and reward for Experiment Board")
    parser.add_argument("--output", required=True, type=Path, help="new subdirectory in the configured output root")
    parser.add_argument("--steps", type=int, choices=range(1, 601), metavar="1..600", default=60)
    args = parser.parse_args()
    output = args.output.expanduser().resolve()
    if output.exists():
        parser.error("Please choose a NEW subdirectory. This path already exists.")
    output.mkdir(mode=0o700, parents=True)
    os.chdir(output)
    rng = random.Random(42)
    started = time.time()
    run = tracker.init(output, total_steps=args.steps, rank=0)
    print("Synthetic data only. Click 立即查询 while the demo is running.", flush=True)
    for step in range(1, args.steps + 1):
        fraction = step / args.steps
        loss = 0.12 + math.exp(-4 * fraction) + rng.uniform(-0.05, 0.05)
        reward = 0.15 + 0.62 * fraction + rng.uniform(-0.09, 0.09)
        if not run.log({"train/loss": loss, "reward/mean": reward,
                        "reward/count": 8, "train/seconds": 1.0}, step=step):
            raise RuntimeError("Failed to write synthetic metrics.")
        time.sleep(1)
    receipt = dict(started=started, exit_code=0, pid=os.getpid())
    (output / "exit.json").write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    print("Demo finished. Click 立即查询 again to check its history entry.")


if __name__ == "__main__":
    main()
