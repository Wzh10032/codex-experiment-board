"""Synthetic driver replays. No network, GPU or real account lookups."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins" / "experiment-board"))
import board
import collector


def reading(slot, uuid, used, util, total=20480):
    return f"{slot}, {uuid}, Sample GPU, {used}, {total}, {util}"


class SamplingTests(unittest.TestCase):
    def replay(self, frames, clients=()):
        self.starts = []
        self.waits = []
        self.process_reads = []
        elapsed = 0

        def pause(seconds):
            nonlocal elapsed
            self.waits.append(seconds)
            elapsed += seconds

        def command(*args, **kwargs):
            nonlocal elapsed
            if args == ("nvidia-smi",):
                return []
            self.assertEqual(args[0], "nvidia-smi")
            if args[1].startswith("--query-compute-apps="):
                self.process_reads.append(len(self.starts))
                return clients
            self.assertTrue(args[1].startswith("--query-gpu="))
            self.assertLessEqual(kwargs["timeout"], 2)
            frame = frames[len(self.starts)]
            self.starts.append(elapsed)
            elapsed += .125
            if isinstance(frame, Exception):
                raise frame
            return frame

        with patch.object(collector.time, "monotonic", side_effect=lambda: elapsed), \
                patch.object(collector.time, "sleep", side_effect=pause), \
                patch.object(collector, "command", side_effect=command), \
                patch.object(collector, "gpu_processes", return_value={42: (73, "python3")}), \
                patch.object(collector, "gpu_username", return_value="demo_alex"), \
                patch.object(collector.os, "geteuid", return_value=73):
            return collector.gpu_map()

    def test_ten_readings_nine_gaps_one_process_table(self):
        frames = []
        for i in range(10):
            rows = [reading(0, "GPU-a", 1000+i, 9*i), reading(1, "GPU-b", 5120, 20)]
            frames.append(rows if i % 2 else list(reversed(rows)))
        bindings, ok, cards = self.replay(frames, ["GPU-a, 42, python3, 900"])
        self.assertTrue(ok)
        self.assertEqual(self.starts, list(range(0, 20, 2)))
        self.assertEqual(len(self.waits), 9)
        self.assertEqual(self.process_reads, [10])
        self.assertEqual([(d["used"], d["util"]) for d in cards], [(1004.5, 40.5), (5120, 20)])
        self.assertEqual(cards[0]["users"], [dict(name="demo_alex", mine=True)])
        self.assertEqual(bindings[42][0]["mib"], 900)
        self.assertNotIn("GPU-a", json.dumps(cards))
        # The board validates both when saving a snapshot and when serving it.
        saved = board.device_summary(cards, include_users=True)
        row = board.device_summary(saved)[0]
        self.assertEqual((row["used"], row["last_used"], row["used_samples"]), (1004.5, 1009, 10))
        self.assertEqual((row["util"], row["last_util"], row["util_samples"]), (40.5, 81, 10))
        self.assertNotIn("users", row)

    def test_bad_counters_and_timeouts_are_not_zero(self):
        frames = [[reading(0, "GPU-a", 0, 0)]] * 5 + [
            ["invalid row", reading(0, "GPU-a", "N/A", 77)],
            [reading(0, "GPU-a", 501, "N/A")],
            [reading(0, "GPU-a", 30000, 101)],
            subprocess.TimeoutExpired("nvidia-smi", 2),
            [reading(0, "GPU-a", "N/A", 0)]]
        row = self.replay(frames)[2][0]
        self.assertEqual((row["used"], row["used_samples"]), (83.5, 6))
        self.assertEqual((row["util"], row["util_samples"]), (11, 7))
        self.assertIsNone(row["last_used"])
        self.assertEqual(row["owner"], "unknown")

    def test_idle_requires_a_valid_final_reading(self):
        busy = [reading(0, "GPU-a", 12288, 100)]
        idle = [reading(0, "GPU-a", 0, 0)]
        row = self.replay([busy]*9 + [idle])[2][0]
        self.assertEqual((row["owner"], row["util"], row["last_util"]), ("idle", 90, 0))
        row = self.replay([idle]*9 + [[]])[2][0]
        self.assertEqual((row["owner"], row["util_samples"], row["last_util"]), ("unknown", 9, None))

    def test_changed_card_does_not_inherit_load(self):
        frames = [[reading(0, "GPU-a", 8192, 90)]]*9 + [[reading(0, "GPU-b", 0, 0)]]
        cards = self.replay(frames)[2]
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]["used"], cards[0]["util_samples"]), (0, 1))

    def test_unavailable_counters_and_cpu_only_host(self):
        row = self.replay([[reading(0, "GPU-a", "N/A", "N/A")]]*10)[2][0]
        self.assertEqual((row["used"], row["util"], row["util_samples"]), (None, None, 0))
        self.assertEqual(self.replay([FileNotFoundError()]), ({}, False, []))
        self.assertEqual(self.waits, [])
        self.assertEqual(self.process_reads, [])

    def test_old_snapshots_are_not_averages(self):
        row = board.device_summary([dict(index=0, owner="own", used=40, total=80, util=99)])[0]
        self.assertEqual(row["util"], 99)
        self.assertNotIn("util_samples", row)
        bad = dict(index=1, used=float("nan"), util=float("inf"), used_samples=True, util_samples=11)
        row = board.device_summary([bad])[0]
        self.assertIsNone(row["used"])
        self.assertIsNone(row["util"])
        self.assertNotIn("used_samples", row)
        self.assertNotIn("util_samples", row)


if __name__ == "__main__":
    unittest.main()
