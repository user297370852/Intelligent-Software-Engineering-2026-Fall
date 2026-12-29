"""Offline scheduler contract tests: no Docker daemon, network, or paid API calls."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qa_experiment import case_study_003 as S


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.batch = self.root / "batch"
        self.results = self.root / "results"
        self.tar = self.root / "ruby.tar"
        self.tar.write_bytes(b"fake image")
        self.events = []
        self.containers = []
        self.ark = {"ANTHROPIC_BASE_URL": "https://ark.cn-beijing.volces.com/api/plan",
                    "ANTHROPIC_MODEL": "glm-5.3-flash", "ANTHROPIC_AUTH_TOKEN": "SECRET-ARK"}
        self.zcode = {**self.ark, "ANTHROPIC_BASE_URL": "https://open.bigmodel.cn/api/anthropic",
                      "ANTHROPIC_AUTH_TOKEN": "SECRET-ZCODE"}
        self.materials = {"common_text": "COMMON\nPublic input/output only.\n",
                          "known_items": ["KNOWN"], "added_items": ["ADDED"],
                          "provenance": {"source": "allowed public material"}}
        def phases(materials, group):
            common = "S: Read only; no tools.\n" + materials["common_text"]
            if group == "A":
                return [common]
            info = "KNOWN" if group in "BC" else "KNOWN ADDED"
            return [common, info, info]
        module = types.SimpleNamespace(build_materials=Mock(return_value=self.materials), render_phases=phases)
        for target, value in [("C.RESULTS", self.results), ("_materials_module", Mock(return_value=module)),
                              ("_source_hashes", Mock(return_value={"/mock/source.py": "sha256"}))]:
            self.patch(target, value)
        self.resolve = self.patch("C.resolve_model", Mock(return_value=[self.ark, self.zcode]))
        self.patch("C.resolve_docker_tar", Mock(return_value=self.tar))
        self.runner = AsyncMock(side_effect=self.run_agent)
        self.patch("_runner_module", Mock(return_value=types.SimpleNamespace(run_controlled=self.runner)))
        self.provision = self.patch("docker_env.provision", Mock(side_effect=self.make_container))
        self.inspection = self.patch("subprocess.run", Mock(side_effect=self.docker_command))
        self.evaluate = self.patch("evaluate_repo", Mock(side_effect=self.score))

    def patch(self, target, value):
        p = patch("qa_experiment.case_study_003." + target, value)
        self.addCleanup(p.stop)
        return p.start()

    def prepare(self, channel="ark"):
        return S.prepare(self.batch, channel=channel, seed=42)

    def make_container(self, alias, code, common, tar, **kwargs):
        self.assertEqual(alias, S.ALIAS)
        self.assertEqual(kwargs["network"], "none")
        self.assertEqual(kwargs["retries"], 1)
        self.assertFalse(kwargs["clean_workdir"])
        self.assertIsNone(kwargs["scaffold_src"])
        self.assertIsNone(kwargs["proxy"])
        self.assertEqual(list(code.iterdir()), [])
        (code / "start.md").write_text(common)
        container = types.SimpleNamespace(container_id=f"cid-{len(self.containers)}", workdir="/workspace",
                                          code_path=code, image_tag="ruby:fixed", teardown=Mock(),
                                          exec=Mock(return_value=subprocess.CompletedProcess([], 0, "ruby 3.2.0\n", "")))
        self.containers.append(container)
        return container

    def docker_command(self, cmd, **kwargs):
        if cmd[:2] == ["docker", "inspect"]:
            container = next(c for c in self.containers if c.container_id == cmd[-1])
            info = [{"HostConfig": {"NetworkMode": "none", "Privileged": False},
                     "Mounts": [{"Type": "bind", "Source": str(container.code_path),
                                 "Destination": "/workspace", "RW": True}]}]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(info), "")
        if cmd[:3] == ["docker", "rm", "-f"]:
            for container in self.containers:
                if container.container_id == cmd[-1]:
                    container.teardown()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def run_agent(self, **kwargs):
        self.events.append("agent")
        self.assertEqual(kwargs["max_turns"], 80)
        self.assertEqual(kwargs["timeout"], 2700)
        self.assertEqual(kwargs["model_entry"], self.ark)
        self.assertEqual(kwargs["phases"][-1], S.IMPLEMENTATION_PROMPT)
        self.assertIn(self.materials["common_text"], kwargs["phases"][0])
        self.assertNotIn("hidden expected", "\n".join(kwargs["phases"]))
        code = kwargs["container"].code_path
        self.assertEqual((code / "start.md").read_text(), self.materials["common_text"])
        self.assertEqual([p.name for p in code.iterdir()], ["start.md"])
        (code / "implementation.rb").write_text("puts 'done'\n")
        kwargs["log_path"].write_text('{"event":"mock"}\n')
        return {"status": "completed", "turns": 3, "elapsed": 1.5,
                "tokens": {"input_tokens": 100, "output_tokens": 20}}

    def score(self, run_id, alias, image_tag, **kwargs):
        self.assertEqual(self.events.count("agent"), 15)
        self.assertTrue((self.batch / "all_agents_finished.json").exists())
        self.assertTrue(all(c.teardown.called for c in self.containers))
        self.assertIsNone(kwargs["fallback_proxy"])
        self.events.append("score")
        eval_dir = self.results / run_id / "_eval" / S.ALIAS
        eval_dir.mkdir(parents=True)
        for sub in ("public_test_cases", "test_cases", "enhanced_test_cases"):
            (eval_dir / f".build_log_{sub}.txt").write_text(
                f"--- BEGIN test.sh trace (cases-dir={sub}) ---\n--- END test.sh trace rc=0 ---\n")
        # Diagnostics are deliberately never copied into prompts or score summaries.
        return {tier: {"passed": n - 1, "total": n, "sample": "hidden expected"}
                for tier, n in S.DENOMINATORS.items()}

    def test_prepare_is_offline_frozen_randomized_and_secret_free(self):
        frozen = self.prepare()
        self.resolve.assert_called_once_with("GLM-5.3-Flash")
        self.runner.assert_not_called()
        self.provision.assert_not_called()
        self.inspection.assert_not_called()
        self.evaluate.assert_not_called()
        self.assertEqual(S.load_freeze(self.batch), frozen)
        self.assertEqual(frozen["source_hashes"], {"/mock/source.py": "sha256"})
        schedule = frozen["schedule"]
        self.assertEqual(len({r["run_id"][:8] for r in schedule}), 15)
        for repeat in (1, 2, 3):
            self.assertEqual(sorted(r["group"] for r in schedule if r["repeat"] == repeat), list("ABCDE"))
        data = (self.batch / "freeze.json").read_text()
        self.assertNotIn("SECRET", data)
        self.assertNotIn("AUTH_TOKEN", data)
        self.assertEqual(len(frozen["phases"]["A"]), 2)
        self.assertEqual(len({v[0] for v in frozen["phases"].values()}), 1)
        self.assertEqual(len({v[-1] for v in frozen["phases"].values()}), 1)
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_run_requires_freeze_and_refuses_tampering(self):
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.prepare()
        with (self.batch / "freeze.json").open("a") as stream:
            stream.write(" ")
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.runner.assert_not_called()
        self.provision.assert_not_called()

    def test_source_and_endpoint_changes_require_new_batch(self):
        self.prepare()
        with patch.object(S, "_source_hashes", return_value={"changed": "hash"}):
            with self.assertRaises(S.ExperimentError):
                S.run(self.batch)
        self.ark["ANTHROPIC_BASE_URL"] += "/changed"
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.runner.assert_not_called()

    def test_channels_do_not_rotate_or_change(self):
        self.prepare()
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch, channel="zcode")
        self.provision.assert_not_called()
        self.resolve.return_value = [self.zcode]
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.runner.assert_not_called()
        self.assertEqual(S.select_model("zcode"), self.zcode)
        self.resolve.return_value = [self.ark, self.ark]
        with self.assertRaises(S.ExperimentError):
            S.select_model("ark")

    def test_full_serial_barrier_and_report_denominators(self):
        self.prepare()
        result = S.run(self.batch, channel="ark")
        self.assertEqual(self.events, ["agent"] * 15 + ["score"] * 15)
        self.assertTrue(result["complete"])
        self.assertEqual(self.runner.call_count, 15)
        for g in "ABCDE":
            summary = result["groups"][g]
            self.assertEqual(summary["public_visible"]["total"], 18)
            self.assertEqual(summary["hidden"]["total"], 24)
            self.assertEqual(summary["enhanced"]["total"], 54)
            self.assertEqual(summary["overall_hidden_enhanced"], {"passed": 72, "total": 78, "rate": 72 / 78})
        self.assertTrue(all(r["usage"]["cost_usd"] == "unknown" for r in result["runs"]))
        self.assertNotIn("hidden expected", (self.batch / "report.json").read_text())
        self.assertIn("unknown", (self.batch / "report.md").read_text())
        self.assertEqual(S.report(self.batch), result)
        with self.assertRaises(FileExistsError):
            S.run(self.batch)
        self.assertEqual(self.runner.call_count, 15)

    def test_infra_failure_stops_no_retry_no_score_and_cleans(self):
        self.prepare()
        self.runner.side_effect = RuntimeError("secret credential must not be persisted")
        with self.assertRaises(RuntimeError):
            S.run(self.batch)
        self.assertEqual(self.runner.call_count, 1)
        self.assertEqual(self.provision.call_count, 1)
        self.evaluate.assert_not_called()
        self.containers[0].teardown.assert_called_once()
        failure = (self.batch / "run_failed.json").read_text()
        self.assertNotIn("secret credential", failure)
        report = S.report(self.batch)
        self.assertTrue(report["failed"])
        self.assertEqual(report["groups"]["A"]["hidden"]["total"], 0)
        self.assertTrue((self.containers[0].code_path / "start.md").exists())

    def test_infra_result_stops_and_budget_exhaustion_does_not_retry(self):
        self.prepare()
        self.runner.side_effect = None
        self.runner.return_value = {"status": "infra_error", "error": "redacted"}
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.evaluate.assert_not_called()
        self.assertEqual(self.runner.call_count, 1)

    def test_isolation_failure_prevents_any_model_call(self):
        self.prepare()
        real = self.docker_command
        def bad_inspect(cmd, **kwargs):
            value = real(cmd, **kwargs)
            if cmd[:2] == ["docker", "inspect"]:
                data = json.loads(value.stdout)
                data[0]["HostConfig"]["NetworkMode"] = "bridge"
                value.stdout = json.dumps(data)
            return value
        self.inspection.side_effect = bad_inspect
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.runner.assert_not_called()
        self.containers[0].teardown.assert_called_once()

    def test_extra_mount_socket_and_wrong_workspace_rejected(self):
        code = self.root / "code"
        code.mkdir()
        c = self.make_container(S.ALIAS, code, "common", self.tar, network="none", retries=1,
                                clean_workdir=False, scaffold_src=None, proxy=None)
        good = json.loads(self.docker_command(["docker", "inspect", c.container_id]).stdout)
        mutations = [lambda d: d[0]["Mounts"].append({"Source": "/var/run/docker.sock"}),
                     lambda d: d[0]["Mounts"][0].update(Source="/var/run/docker.sock"),
                     lambda d: d[0]["Mounts"][0].update(Destination="/host"),
                     lambda d: d[0]["HostConfig"].update(Privileged=True)]
        for mutation in mutations:
            data = json.loads(json.dumps(good))
            mutation(data)
            with self.subTest(data=data):
                self.inspection.side_effect = None
                self.inspection.return_value = subprocess.CompletedProcess([], 0, json.dumps(data), "")
                with self.assertRaises(S.ExperimentError):
                    S.inspect_isolation(c, code)

    def test_existing_run_directory_is_never_cleaned_or_overwritten(self):
        frozen = self.prepare()
        existing = self.results / frozen["schedule"][0]["run_id"]
        existing.mkdir(parents=True)
        sentinel = existing / "keep"
        sentinel.write_text("precious")
        with self.assertRaises(FileExistsError):
            S.run(self.batch)
        self.assertEqual(sentinel.read_text(), "precious")
        self.provision.assert_not_called()

    def test_uuid_prefix_collision_fails_before_creating_batch(self):
        with patch.object(S.uuid, "uuid4", return_value=types.SimpleNamespace(hex="a" * 32)):
            with self.assertRaises(S.ExperimentError):
                self.prepare()
        self.assertFalse(self.batch.exists())

    def test_scores_missing_runner_is_zero_not_infra_and_denominators_strict(self):
        score = S.normalize_scores({"error": "no rcb_tests/test.sh in generated code"})
        self.assertEqual(score["hidden"], {"passed": 0, "total": 8, "rate": 0.0})
        self.assertEqual(score["overall_hidden_enhanced"]["total"], 26)
        with self.assertRaises(S.ExperimentError):
            S.normalize_scores({"error": "daemon unavailable"})
        objective = {tier: {"passed": 0, "total": n} for tier, n in S.DENOMINATORS.items()}
        objective["hidden"]["total"] = 7
        with self.assertRaises(S.ExperimentError):
            S.normalize_scores(objective)

    def test_report_without_run_never_calls_model_or_docker(self):
        self.prepare()
        result = S.report(self.batch)
        self.assertFalse(result["complete"])
        self.assertTrue(all(g["hidden"]["rate"] is None for g in result["groups"].values()))
        self.runner.assert_not_called()
        self.inspection.assert_not_called()
        self.evaluate.assert_not_called()

    def test_budget_exhaustion_scores_once_and_null_usage_is_unknown(self):
        self.prepare()
        self.runner.side_effect = None
        self.runner.return_value = {"status": "timeout", "error": "timeout", "elapsed": 2700,
                                    "tokens": {"input_tokens": None, "output_tokens": None}}
        # Budget exhaustion may produce no test.sh; this is not an infra error.
        self.evaluate.side_effect = None
        self.evaluate.return_value = {"error": "no rcb_tests/test.sh in generated code"}
        result = S.run(self.batch)
        self.assertEqual(self.runner.await_count, 15)
        self.assertEqual(self.evaluate.call_count, 15)
        self.assertEqual(result["groups"]["A"]["hidden"], {"passed": 0, "total": 24, "rate": 0.0})
        self.assertTrue(all(r["usage"]["input_tokens"] == "unknown" for r in result["runs"]))

    def test_missing_eval_trace_stops_without_fake_zero_scores(self):
        self.prepare()
        self.evaluate.side_effect = None
        self.evaluate.return_value = {tier: {"passed": 0, "total": n}
                                      for tier, n in S.DENOMINATORS.items()}
        with self.assertRaises(S.ExperimentError):
            S.run(self.batch)
        self.assertEqual(self.runner.await_count, 15)
        self.assertEqual(self.evaluate.call_count, 1)
        self.assertFalse(any(self.results.glob("*/scores.json")))

    def test_cleanup_failure_stops_before_next_model(self):
        self.prepare()
        real = self.docker_command
        def command(cmd, **kwargs):
            if cmd[:3] == ["docker", "rm", "-f"]:
                raise subprocess.CalledProcessError(1, cmd)
            return real(cmd, **kwargs)
        self.inspection.side_effect = command
        with self.assertRaises(subprocess.CalledProcessError):
            S.run(self.batch)
        self.assertEqual(self.runner.await_count, 1)
        self.evaluate.assert_not_called()

    def test_cli_does_not_print_sensitive_exceptions(self):
        self.resolve.side_effect = RuntimeError("SECRET-ARK")
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            rc = S.main(["prepare", "--batch-dir", str(self.batch), "--channel", "ark", "--seed", "42"])
        self.assertEqual(rc, 1)
        self.assertNotIn("SECRET-ARK", output.getvalue())


if __name__ == "__main__":
    unittest.main()
