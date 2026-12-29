"""Provisioning options used by the controlled single-case study."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ICAE-EVAL"))
from harness import docker_env


class DockerIsolationTests(unittest.TestCase):
    def test_network_none_and_single_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(docker_env, "ensure_image", return_value="ruby-test"), \
                 patch.object(docker_env.C, "docker_egress_args", return_value=[]), \
                 patch.object(docker_env.subprocess, "run"), \
                 patch.object(docker_env, "_run", return_value=subprocess.CompletedProcess([], 0, "container-id\n", "")) as run:
                container = docker_env.provision(
                    "realcode@003", Path(root), "Known material only", Path(root) / "ruby.tar",
                    network="none", retries=1, clean_workdir=False, name_suffix="isolated",
                )
                command = run.call_args.args[0]
                self.assertEqual(command[command.index("--network") + 1], "none")
                self.assertEqual(container.container_id, "container-id")
                self.assertEqual((Path(root) / "start.md").read_text(), "Known material only")
                self.assertEqual(run.call_count, 1)

    def test_failure_not_retried_when_one_attempt_requested(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(docker_env, "ensure_image", return_value="ruby-test"), \
                 patch.object(docker_env.C, "docker_egress_args", return_value=[]), \
                 patch.object(docker_env.subprocess, "run"), \
                 patch.object(docker_env, "_run", side_effect=docker_env.DockerError("offline")) as run:
                with self.assertRaisesRegex(docker_env.DockerError, "after 1 attempts"):
                    docker_env.provision("realcode@003", Path(root), "S", Path(root) / "ruby.tar",
                                         network="none", retries=1, clean_workdir=False)
                self.assertEqual(run.call_count, 1)

    def test_reject_zero_attempts_before_side_effects(self):
        with patch.object(docker_env, "ensure_image") as image:
            with self.assertRaises(ValueError):
                docker_env.provision("realcode@003", Path("unused"), "S", Path("unused.tar"), retries=0)
            image.assert_not_called()


if __name__ == "__main__":
    unittest.main()
