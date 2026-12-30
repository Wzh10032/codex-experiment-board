"""Offline tests. All accounts, jobs and conversation records are synthetic."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "experiment-board"
sys.path.insert(0, str(PLUGIN))
import server
import board
import collector
import experiment_tracker as tracker
import thread_links


def example(host="gpu-a", outputs="~/runs"):
    return {"alias": host, "outputs": outputs}


def sample(job=None, devices=None):
    return dict(host="demo", uid=42, jobs=[job] if job else [], stamp=int(time.time()),
                devices=devices or [], gpu_ok=True, recent=[], ended={})


def task(pid=41, label="flowers"):
    worker = dict(script="train.py", pid=pid, ppid=1, tick=32, start=int(time.time())-2,
                  project=label, root="/demo/" + label, log="", gpus=[])
    row = collector.groups({pid: worker})[0]
    row.update(phase="训练", progress={}, waiting=False)
    return row


class BoardTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.home = Path(workspace.name).resolve()
        self.base = self.home / "experiment-board"
        for mock in (patch.object(server, "BASE", self.base), patch.object(thread_links, "HOME", self.home),
                     patch.object(collector, "OUTPUTS", self.home / "runs")):
            mock.start()
            self.addCleanup(mock.stop)
        block = patch.object(subprocess, "run", side_effect=AssertionError("external call"))
        self.process = block.start()
        self.addCleanup(block.stop)

    def call(self, method, **args):
        return server.dispatch("tools/call", {"name": method, "arguments": args})

    def snap(self, method="board_snapshot", **args):
        result = self.call(method, **args)
        self.assertFalse(result["isError"], result["content"])
        return result["_meta"]["board"]

    def test_plugin_contract(self):
        market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
        path = ROOT / market["plugins"][0]["source"]["path"]
        manifest = json.loads((path / ".codex-plugin/plugin.json").read_text())
        self.assertEqual(manifest["version"], server.VERSION)
        tools = server.dispatch("tools/list", {})["tools"]
        self.assertEqual([t["name"] for t in tools if "model" in t["_meta"]["ui"]["visibility"]], ["show_board"])
        resource = server.dispatch("resources/read", {"uri": tools[0]["_meta"]["ui"]["resourceUri"]})["contents"][0]
        self.assertIn("任务详情", resource["text"])
        self.assertNotIn("<script src=", resource["text"])
        self.assertEqual(resource["_meta"]["ui"]["csp"]["connectDomains"], [])

    def test_first_run(self):
        first = self.snap("show_board")
        self.assertFalse(first["settings"] or first["servers"] or first["active"])
        self.assertTrue(self.call("board_query")["isError"])
        self.assertEqual((self.base / ".state/state.json").stat().st_mode & 0o777, 0o600)
        self.process.assert_not_called()

    def test_alias_and_folder_validation(self):
        for host in ("-X", "a b", "user@host", "a/b", "node\n", "a;abc"):
            self.assertTrue(self.call("board_configure", servers=[example(host)])["isError"])
        for path in ("/", "~", "runs", "/../data", "/a/../b", "~/run\nx", "/a;bad"):
            self.assertTrue(self.call("board_configure", servers=[example(outputs=path)])["isError"])
        for hosts in ([example(), example("GPU-A")], [dict(example(), command="invalid")], None):
            self.assertTrue(self.call("board_configure", servers=hosts)["isError"])
        self.assertTrue(self.call("board_query", host="other")["isError"])
        self.process.assert_not_called()

    def test_manual_shared_local_only(self):
        self.snap("board_configure", servers=[example()])
        self.snap("board_add", name="offline example", note="local note")
        row = self.snap("show_board")["active"][0]
        response = self.call("board_archive", key=row["key"], status="done")
        self.assertNotIn("local note", str(response["content"]))
        self.assertEqual(response["_meta"]["board"]["history"][0]["status"], "完成")
        self.process.assert_not_called()

    def test_one_request_per_alias_only_on_click(self):
        self.snap("board_configure", servers=[example(), example("gpu-b", "/srv/jobs")])
        self.snap("board_add", name="private note")
        self.snap("show_board")
        self.process.assert_not_called()
        self.process.side_effect = None
        self.process.return_value = subprocess.CompletedProcess([], 0, json.dumps(sample(task())), "")
        data = self.snap("board_query")
        self.assertEqual(self.process.call_count, 2)
        self.assertEqual({r["server"] for r in data["active"] if not r.get("manual")}, {"gpu-a", "gpu-b"})
        for cmd in self.process.call_args_list:
            self.assertIn("BatchMode=yes", cmd.args[0])
            self.assertIn("StrictHostKeyChecking=yes", cmd.args[0])
            self.assertNotIn("private note", cmd.kwargs["input"])
            self.assertNotIn("CODEX_THREAD_ID", cmd.kwargs["input"])
            compile(cmd.kwargs["input"], "sampler", "exec")
        self.snap()
        self.assertEqual(self.process.call_count, 2)
        self.assertFalse(self.snap("board_configure", servers=[])["servers"])

    def test_per_host_failure_does_not_archive(self):
        self.snap("board_configure", servers=[example()])
        with patch.object(board, "probe", return_value=(sample(task()), "")):
            self.snap("board_query")
        with patch.object(board, "probe", return_value=(None, "SSH timeout")):
            result = self.snap("board_query")
        self.assertTrue(result["active"][0]["offline"])
        self.assertFalse(result["history"])
        self.assertFalse(result["servers"][0]["devices"])

    def test_gpu_accounts_only_in_local_metadata(self):
        device = dict(index=9, owner="shared", used=4096, total=8192, util=15,
                      users=[dict(name="guest_demo", mine=False, pid=10)])
        self.snap("board_configure", servers=[example()])
        with patch.object(board, "probe", return_value=(sample(devices=[device]), "")):
            result = self.call("board_query")
        self.assertNotIn("guest_demo", str(result["content"]))
        gpu = result["_meta"]["board"]["servers"][0]["devices"][0]
        self.assertEqual(gpu["users"], [{"name":"guest_demo", "mine":False}])

    def test_device_ownership(self):
        with patch.object(os, "geteuid", return_value=42):
            self.assertEqual(collector.gpu_owner((42, "python"), "/bin/python"), "own")
            self.assertEqual(collector.gpu_owner((77, "python"), "/bin/python"), "other")
            self.assertEqual(collector.gpu_owner((42, "unrelated"), "/bin/python"), "unknown")
            self.assertEqual(collector.gpu_owner(None, "python"), "unknown")

    def test_metrics_end_to_end(self):
        job = task(os.getpid())
        output = collector.OUTPUTS / job["project"]
        job["root"] = str(output)
        run = tracker.init(output, total_steps=10, rank=0)
        for step in (1, 2):
            self.assertTrue(run.log({"train/loss": 1/step, "reward/mean": step/10,
                                     "reward/count": 8, "train/seconds": 3}, step=step))
        collector.CurveReader().capture(job)
        self.assertEqual(job["progress"]["done"], 2)
        self.snap("board_configure", servers=[example()])
        with patch.object(board, "probe", return_value=(sample(job), "")):
            row = self.snap("board_query")["active"][0]
        self.assertEqual(row["progress"]["finish"]-row["progress"]["when"], 24)
        self.assertNotIn("curves", row)
        curves = self.call("board_curves", key=row["key"])["_meta"]["curves"]
        self.assertEqual(curves["train"]["series"]["train/loss"], [[1,1],[2,0.5]])
        self.assertEqual(tracker.check_log(run.path, require=["reward/mean","reward/count"])["train"]["count"], 2)
        done = sample()
        done["ended"][job["key"]] = dict(end=done["stamp"], proof="exit.json", status="完成", rc=0)
        with patch.object(board, "probe", return_value=(done, "")):
            archive = self.snap("board_query")["history"][0]
        self.assertEqual(archive["linkKey"], row["linkKey"])
        self.assertEqual(self.call("board_curves", key=archive["key"])["_meta"]["curves"], curves)

    def test_tracker_only_writer_and_finite_values(self):
        output = collector.OUTPUTS / "flowers"
        self.assertFalse(tracker.init(output, rank=1).log({"loss":1.},step=1))
        self.assertFalse(output.exists())
        with self.assertWarns(RuntimeWarning):
            tracker.init(output, rank=0).log({"loss":float("nan")}, step=1)
        self.assertFalse((output/"board_metrics.jsonl").exists())

    def test_legacy_log_filter_and_symlinks(self):
        job = task()
        run = collector.OUTPUTS / job["project"]
        run.mkdir(parents=True)
        job["root"] = str(run)
        (run / "training.jsonl").write_text('{"step":5,"loss":0.42,"prompt":"example"}\n')
        collector.CurveReader().capture(job)
        self.assertEqual(job["curves"]["train"]["series"], {"loss":[[5,0.42]]})
        outside = self.home / "outside"
        outside.write_text("hidden")
        (run/"status.json").symlink_to(outside)
        self.assertFalse(collector.content(run/"status.json")[0])
        self.assertFalse(collector.content(outside)[0])

    def test_thread_registration_and_safe_open(self):
        tid = "00000000-0000-4000-8000-000000000001"
        with sqlite3.connect(self.home/"state_1.sqlite") as db:
            db.execute("CREATE TABLE threads (id, title, cwd, archived, updated_at)")
            db.execute("INSERT INTO threads VALUES (?, 'Demo chat', '/demo', 0, 42)",(tid,))
        db.close()
        self.snap("board_configure", servers=[example()])
        job = task()
        thread_links.record_launch(self.base, "gpu-a", job["project"], job["pid"], job["start"], tid)
        with patch.object(board, "probe", return_value=(sample(job), "")):
            row = self.snap("board_query")["active"][0]
        self.assertEqual(row["origin"]["title"], "Demo chat")
        self.assertTrue(self.call("board_open_thread", key=row["linkKey"], threadId="file://invalid")["isError"])
        self.process.assert_not_called()
        self.process.side_effect = None
        self.assertFalse(self.call("board_open_thread", key=row["linkKey"], threadId=tid)["isError"])
        self.assertEqual(self.process.call_args.args[0][-1], "codex://threads/"+tid)
        self.snap("board_set_thread", key=row["linkKey"], threadId="")
        self.assertNotIn("origin", self.snap()["active"][0])

    def test_launch_identity(self):
        row = dict(task(), server="gpu-a")
        thread = "00000000-0000-4000-8000-000000000001"
        thread_links.record_launch(self.base, "gpu-a", row["project"], row["pid"], row["start"], thread)
        data = thread_links.load(self.base)
        for other in (dict(row, server="gpu-b"), dict(row, start=row["start"]+500), dict(row,pid=44)):
            self.assertIsNone(thread_links.resolve(data,other))


if __name__ == "__main__":
    unittest.main()
