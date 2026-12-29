"""Offline tests: never spawn a CLI, Docker, or an API request."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
from qa_experiment import controlled_runner as runner


def assistant(text="answer"):
    return AssistantMessage(content=[TextBlock(text=text)], model="mock")


def result(cost=1.0, usage=None, **kwargs):
    return ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1,
                         is_error=False, num_turns=1, session_id="one-session",
                         total_cost_usd=cost, usage=usage, **kwargs)


class MockClient:
    instances = []
    scripts = []
    connect_error = None

    def __init__(self, *, options, transport):
        self.options, self.transport = options, transport
        self.prompts = []
        self.closed = False
        self.tool = options.mcp_servers["controlled"]["test_tools"][0]
        self.instances.append(self)

    async def connect(self):
        if self.connect_error:
            raise self.connect_error
        assert list(Path(self.options.cwd).iterdir()) == []
        assert list(Path(self.options.env["HOME"]).iterdir()) == []

    async def disconnect(self):
        await asyncio.sleep(0)
        self.closed = True

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def receive_response(self):
        for item in self.scripts[len(self.prompts) - 1]:
            if callable(item):
                value = await item(self)
                if value is not None:
                    yield value
            else:
                yield item


class Container:
    def __init__(self):
        self.calls = []
        self.exception = None
        self.stdout = "ok"

    def exec(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.exception:
            raise self.exception
        return subprocess.CompletedProcess([], 0, self.stdout, "")


class ControlledRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "audit.jsonl"
        self.container = Container()
        self.model = {"ANTHROPIC_MODEL": "mock", "ANTHROPIC_AUTH_TOKEN": "secret-test-token",
                      "ANTHROPIC_BASE_URL": "https://control.invalid"}
        MockClient.instances = []
        MockClient.scripts = []
        MockClient.connect_error = None
        self.client_patch = patch.object(runner.sdk, "ClaudeSDKClient", MockClient)
        self.server_patch = patch.object(runner.sdk, "create_sdk_mcp_server",
                                       side_effect=lambda **kw: {"test_tools": kw["tools"]})
        self.client_patch.start()
        self.server_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.addCleanup(self.server_patch.stop)
        # Belt-and-suspenders: any accidental process launch fails the test.
        self.spawn_patch = patch.object(asyncio, "create_subprocess_exec",
                                       side_effect=AssertionError("no subprocesses in mock tests"))
        self.spawn_patch.start()
        self.addCleanup(self.spawn_patch.stop)

    async def run_case(self, phases=None, **kwargs):
        return await runner.run_controlled(container=self.container, model_entry=self.model,
                                           phases=phases or ["implement"], log_path=self.log, **kwargs)

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    async def test_isolation_and_one_session_phase_gate(self):
        calls = []

        async def invoke(client):
            calls.append(await client.tool.handler({"command": "printf 'hello'", "timeout": 900}))

        usage = {key: 2 for key in runner.TOKEN_KEYS}
        MockClient.scripts = [[invoke, assistant(), result(cost=n, usage=usage)] for n in (1, 3, 6)]
        with patch.dict(os.environ, {"QA_BANK_DIR": "private-bank", "ORACLE_URL": "secret-oracle",
                                     "ICAE_PLUGIN_DIR": "plugin", "ANTHROPIC_API_KEY": "parent-key",
                                     "NODE_OPTIONS": "--require=evil", "HOME": "/private/home"}):
            outcome = await self.run_case(["review", "QA", "implement"])
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["turns"], 3)
        self.assertEqual(len(MockClient.instances), 1)
        client = MockClient.instances[0]
        options = client.options
        self.assertEqual(options.tools, [])
        self.assertEqual(options.allowed_tools, [])
        self.assertEqual(options.setting_sources, [])
        self.assertTrue(options.strict_mcp_config)
        self.assertEqual(options.plugins, [])
        self.assertEqual(options.agents, {})
        self.assertEqual(options.skills, [])
        self.assertEqual(options.add_dirs, [])
        self.assertIsNone(options.fallback_model)
        self.assertEqual(options.env["CLAUDE_CODE_MAX_RETRIES"], "0")
        self.assertEqual(options.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        for key in ("QA_BANK_DIR", "ORACLE_URL", "ICAE_PLUGIN_DIR", "NODE_OPTIONS", "ANTHROPIC_API_KEY"):
            self.assertNotIn(key, options.env)
        self.assertNotEqual(options.env["HOME"], "/private/home")
        self.assertTrue(client.closed)
        self.assertFalse(Path(options.cwd).exists())
        self.assertEqual([r["is_error"] for r in calls], [True, True, False])
        self.assertEqual(len(self.container.calls), 1)
        command, kwargs = self.container.calls[0]
        self.assertIn("timeout --signal=TERM --kill-after=1s 600s bash -lc", command)
        self.assertEqual(kwargs, {"timeout": 602, "check": False})
        self.assertEqual(outcome["tokens"], {key: 6 for key in runner.TOKEN_KEYS})
        self.assertEqual(outcome["cost_usd"], 6)  # cumulative, NOT 1+3+6
        self.assertEqual(len([r for r in self.records() if r["type"] == "prompt"]), 3)

    async def test_budget_is_cumulative_and_stops_immediately(self):
        MockClient.scripts = [[assistant(), result()], [assistant(), assistant(), result()], [assistant(), result()]]
        outcome = await self.run_case(["review", "QA", "implement"], max_turns=2)
        self.assertEqual(outcome["status"], "max_turns")
        self.assertEqual(outcome["turns"], 2)
        self.assertEqual(len(MockClient.instances[0].prompts), 2)
        self.assertTrue(MockClient.instances[0].closed)
        self.assertIsNone(outcome["cost_usd"])  # interrupted phase has no final accounting
        self.assertEqual(outcome["tokens"], {k: None for k in runner.TOKEN_KEYS})

    async def test_overall_timeout_not_reset_between_phases(self):
        async def pause(client):
            await asyncio.sleep(0.04)
        MockClient.scripts = [[pause, result()], [pause, result()], [result()]]
        outcome = await self.run_case(["review", "QA", "implement"], timeout=0.06)
        self.assertEqual(outcome["status"], "timeout")
        self.assertEqual(len(MockClient.instances[0].prompts), 2)
        self.assertTrue(MockClient.instances[0].closed)
        self.assertLess(outcome["elapsed"], 1)

    async def test_timeout_during_connect(self):
        with patch.object(MockClient, "connect", AsyncMock(side_effect=lambda: None)):
            # A dedicated awaitable implementation, rather than launching CLI.
            async def slow_connect(client):
                await asyncio.sleep(5)
            with patch.object(MockClient, "connect", slow_connect):
                outcome = await self.run_case(timeout=0.01)
        self.assertEqual(outcome["status"], "timeout")
        self.assertTrue(MockClient.instances[0].closed)

    async def test_cancellation_closes_and_propagates(self):
        waiting = asyncio.Event()
        async def wait(client):
            waiting.set()
            await asyncio.sleep(30)
        MockClient.scripts = [[wait]]
        task = asyncio.create_task(self.run_case())
        await waiting.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(MockClient.instances[0].closed)
        self.assertEqual(self.records()[-1]["data"]["error"], "cancelled")

    async def test_missing_accounting_is_null(self):
        MockClient.scripts = [[result(cost=None)]]
        outcome = await self.run_case()
        self.assertEqual(outcome["status"], "completed")
        self.assertIsNone(outcome["cost_usd"])
        self.assertEqual(outcome["tokens"], {k: None for k in runner.TOKEN_KEYS})

    async def test_partial_usage_does_not_claim_complete_totals(self):
        MockClient.scripts = [[result(usage={"input_tokens": 5})], [result(usage={"output_tokens": 7})]]
        outcome = await self.run_case(["QA", "implement"])
        self.assertIsNone(outcome["tokens"]["input_tokens"])
        self.assertIsNone(outcome["tokens"]["output_tokens"])

    async def test_full_audit_redacts_only_secrets_and_tool_output(self):
        text = "long_identifier_abcdefghijklmnopqrstuvwxyz" * 200
        self.container.stdout = text + self.model["ANTHROPIC_AUTH_TOKEN"]
        replies = []
        async def invoke(client):
            replies.append(await client.tool.handler({"command": "printf test"}))
        MockClient.scripts = [[invoke, assistant(text + self.model["ANTHROPIC_AUTH_TOKEN"]), result()]]
        outcome = await self.run_case(["implement " + self.model["ANTHROPIC_AUTH_TOKEN"]])
        self.assertEqual(outcome["status"], "completed")
        audit = self.log.read_text()
        self.assertIn(text, audit)
        self.assertIn("[REDACTED]", audit)
        self.assertNotIn(self.model["ANTHROPIC_AUTH_TOKEN"], audit)
        self.assertNotIn(self.model["ANTHROPIC_AUTH_TOKEN"], str(replies))
        self.assertNotIn(self.model["ANTHROPIC_AUTH_TOKEN"], MockClient.instances[0].prompts[0])
        self.assertIn("toolresult", audit)
        self.assertIn("AssistantMessage", audit)
        self.assertIn("ResultMessage", audit)

    async def test_container_failure_is_infrastructure_error_without_retry(self):
        self.container.exception = RuntimeError("Docker unavailable secret-test-token")
        async def invoke(client):
            await client.tool.handler({"command": "true"})
        MockClient.scripts = [[invoke, result()]]
        outcome = await self.run_case()
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(len(self.container.calls), 1)
        self.assertNotIn("secret-test-token", outcome["detail"])
        self.assertTrue(MockClient.instances[0].closed)

    async def test_connect_failure_no_retry(self):
        MockClient.connect_error = RuntimeError("bad secret-test-token")
        outcome = await self.run_case()
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(len(MockClient.instances), 1)
        self.assertTrue(MockClient.instances[0].closed)
        self.assertNotIn("secret-test-token", str(outcome))

    async def test_stream_without_result_fails_closed(self):
        MockClient.scripts = [[assistant()]]
        outcome = await self.run_case()
        self.assertEqual(outcome["status"], "error")
        self.assertIn("without ResultMessage", outcome["detail"])

    async def test_bad_tool_arguments_do_not_execute(self):
        async def invoke(client):
            for args in ({"command": "true", "timeout": float("nan")},
                         {"command": ""}, {"command": "secret-test-token"}):
                self.assertTrue((await client.tool.handler(args))["is_error"])
        MockClient.scripts = [[invoke, result()]]
        await self.run_case()
        self.assertFalse(self.container.calls)

    async def test_transport_uses_exact_env_and_sdk_tools_flags(self):
        # Test the real argument builder with a fake subprocess, never launch one.
        root = Path(self.tmp.name)
        options = runner.sdk.ClaudeAgentOptions(
            cli_path="/fake/claude", tools=[], setting_sources=[], strict_mcp_config=True,
            cwd=str(root), env=runner._environment(self.model, root))
        process = unittest.mock.MagicMock()
        process.returncode = 0
        process.stderr.readline = AsyncMock(return_value=b"")
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=process)) as spawn:
            transport = runner._IsolatedTransport(options, lambda *args: None)
            await transport.connect()
            await transport.close()
        command = spawn.call_args.args
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertIn("--setting-sources=", command)
        self.assertIn("--strict-mcp-config", command)
        self.assertEqual(spawn.call_args.kwargs["env"], options.env)


if __name__ == "__main__":
    unittest.main()
