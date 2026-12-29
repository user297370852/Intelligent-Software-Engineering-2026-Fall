"""Container-only, single-session runner; importing this module runs nothing.

The caller owns container provisioning/teardown: network=none, only this group's
workspace mounted, no control-plane credentials or host sockets in the container.
The runner does not inspect/start Docker. All non-final prompts are tool-free.
Requires the local claude-agent-sdk (including its bundled CLI).
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
from typing import Any

import claude_agent_sdk as sdk
from claude_agent_sdk import Transport
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

COMMAND_TIMEOUT = 600.0
CLOSE_TIMEOUT = 15.0
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
              "cache_read_input_tokens")
# Equivalent to harness.agent_runner.build_env's control-plane allowlist, plus
# API-key authentication. Do not import harness config or its QA passthroughs.
MODEL_ENV_KEYS = ("ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL",
                  "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _redact(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, dict):
        return {str(k): _redact(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, secrets) for v in value]
    return value


def _environment(model_entry: dict, root: Path) -> dict[str, str]:
    # options.env normally MERGES os.environ. Our transport passes this mapping
    # directly to exec, never changes global os.environ and never inherits it.
    env = {key: str(model_entry[key]) for key in MODEL_ENV_KEYS if model_entry.get(key)}
    env.update({
        "PATH": os.defpath, "LANG": "C.UTF-8", "HOME": str(root / "home"),
        "CLAUDE_CONFIG_DIR": str(root / "config"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"), "TMPDIR": str(root / "tmp"),
        "PWD": str(root / "cwd"), "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_MAX_RETRIES": "0",
        "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    })
    return env


class _IsolatedTransport(Transport):
    """Use SDK argument construction, but never its inherited-environment spawn.

    _build_command is the single private SDK dependency. No CLI discovery/version
    subprocess is run, and there is no system-CLI fallback. Upgrade incompatibility
    is an infrastructure error, not a relaxation of isolation.
    """

    def __init__(self, options: sdk.ClaudeAgentOptions, audit):
        self.options = options
        self.audit = audit
        self.process = None
        self.stderr_task = None

    async def connect(self):
        builder = SubprocessCLITransport(prompt="", options=self.options)
        command = builder._build_command()
        self.process = await asyncio.create_subprocess_exec(
            *command, cwd=self.options.cwd, env=dict(self.options.env),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024,
        )
        self.stderr_task = asyncio.create_task(self._stderr())

    async def _stderr(self):
        while line := await self.process.stderr.readline():
            self.audit("stderr", {"text": line.decode("utf-8", errors="replace")})

    async def write(self, data):
        self.process.stdin.write(data.encode("utf-8"))
        await self.process.stdin.drain()

    async def read_messages(self):
        while line := await self.process.stdout.readline():
            message = json.loads(line)
            if not isinstance(message, dict):
                raise RuntimeError("non-object SDK protocol message")
            yield message
        code = await self.process.wait()
        if code:
            raise RuntimeError(f"CLI exited with status {code}")

    async def end_input(self):
        if self.process and self.process.stdin:
            self.process.stdin.close()

    def is_ready(self):
        return self.process is not None and self.process.returncode is None

    async def close(self):
        if self.process and self.process.returncode is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.stderr_task:
            self.stderr_task.cancel()
            await asyncio.gather(self.stderr_task, return_exceptions=True)


class _StopRun(Exception):
    def __init__(self, status: str, detail: str):
        self.status, self.detail = status, detail
        super().__init__(detail)


async def run_controlled(*, container, model_entry, phases: list[str], log_path: Path,
                         max_turns=80, timeout=2700) -> dict:
    """Run ordered prompts in ONE session. Only the final phase can execute.

    ``max_turns`` counts AssistantMessage objects across ALL phases. ``timeout``
    is one wall-clock deadline (including startup); bounded cleanup is additional.
    log_path is a full JSONL audit, not a truncated human-readable log. Known
    credentials are redacted in audit, MCP outputs, prompts and returned errors.
    Missing/incomplete aggregate accounting is null; per-phase results remain in
    ``phase_results`` and the audit. No application retries or fallback occur.
    """
    started = time.monotonic()
    deadline = started + timeout
    summary = {"status": "error", "turns": 0, "elapsed": 0.0,
               "tokens": {k: None for k in TOKEN_KEYS}, "cost_usd": None,
               "error": None, "detail": None, "phase_results": []}
    if (not phases or not all(isinstance(p, str) and p.strip() for p in phases)
            or isinstance(max_turns, bool) or not isinstance(max_turns, int)
            or max_turns <= 0 or not math.isfinite(timeout) or timeout <= 0):
        summary.update(error="invalid_arguments", detail="nonempty prompts and positive finite budgets required")
        return summary
    # Copy mutable caller inputs before any await.
    phases, model_entry = list(phases), dict(model_entry)
    if not model_entry.get("ANTHROPIC_MODEL") or not any(
            model_entry.get(k) for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")):
        summary.update(error="invalid_model_entry", detail="explicit model and API credential required")
        return summary
    secrets = sorted({str(v) for k, v in model_entry.items() if v and any(
        name in k.upper() for name in ("TOKEN", "KEY", "SECRET", "PASSWORD", "BASE_URL"))},
        key=len, reverse=True)
    phase_index = -1
    active = False
    fatal = None
    client = transport = None
    requested = 0
    log_path = Path(log_path)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # Audit failure fails closed instead of silently running unrecorded work.
        with log_path.open("a", encoding="utf-8") as log:
            def audit(kind, data):
                record = {"type": kind, "phase": phase_index, "ts": time.time(),
                          "data": _redact(_jsonable(data), secrets)}
                log.write(json.dumps(record, ensure_ascii=False) + "\n")
                log.flush()

            def tool_result(text, error=False):
                result = {"content": [{"type": "text", "text": _redact(text, secrets)}],
                          "is_error": error}
                audit("toolresult", result)
                return result

            @sdk.tool("container_exec", "Execute a command only in the assigned container; final phase only.",
                      {"type": "object", "properties": {
                          "command": {"type": "string"}, "timeout": {"type": "number"}},
                       "required": ["command"], "additionalProperties": False})
            async def container_exec(args):
                nonlocal fatal
                audit("tooluse", {"name": "container_exec", "input": args})
                if not active or phase_index != len(phases) - 1:
                    return tool_result("Denied: tools are disabled in review/QA phases.", True)
                remaining = deadline - time.monotonic()
                if summary["turns"] >= max_turns or remaining <= 0 or fatal:
                    return tool_result("Denied: run budget exhausted or run stopped.", True)
                command = args.get("command")
                seconds = args.get("timeout", COMMAND_TIMEOUT)
                if (not isinstance(command, str) or not command.strip()
                        or isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                        or not math.isfinite(seconds) or seconds <= 0):
                    return tool_result("Invalid command or timeout.", True)
                # Never send model credentials back into the data-plane container.
                if any(secret in command for secret in secrets):
                    return tool_result("Denied: command contains a control-plane credential.", True)
                seconds = min(float(seconds), COMMAND_TIMEOUT, remaining)
                # Host subprocess timeout alone kills docker exec, NOT the container
                # process. Require GNU timeout in the container (fail closed if absent).
                bounded = f"timeout --signal=TERM --kill-after=1s {seconds:g}s bash -lc {shlex.quote(command)}"
                try:
                    completed = await asyncio.to_thread(
                        container.exec, bounded, timeout=seconds + 2, check=False)
                    payload = {"returncode": completed.returncode,
                               "stdout": completed.stdout, "stderr": completed.stderr}
                    # The shell can legitimately return 126/127 for a model's
                    # missing command; that is repairable code feedback, not an
                    # infrastructure failure. Provisioning prechecks timeout.
                    if completed.returncode == 125:
                        fatal = "container execution transport failed"
                    return tool_result(json.dumps(payload, ensure_ascii=False), completed.returncode != 0)
                except asyncio.CancelledError:
                    audit("toolresult", {"cancelled": True})
                    raise
                except subprocess.TimeoutExpired:
                    fatal = "container command transport timeout"
                    return tool_result(fatal, True)
                except Exception as exc:
                    fatal = f"container infrastructure error: {type(exc).__name__}: {exc}"
                    return tool_result(fatal, True)

            with tempfile.TemporaryDirectory(prefix="icae-controlled-") as tmp:
                root = Path(tmp)
                for name in ("cwd", "home", "config", "cache", "tmp"):
                    (root / name).mkdir()
                try:
                    async with asyncio.timeout_at(deadline):
                        cli = Path(sdk.__file__).parent / "_bundled" / "claude"
                        if not cli.is_file():
                            raise RuntimeError("bundled CLI unavailable; no fallback permitted")
                        options = sdk.ClaudeAgentOptions(
                            model=model_entry["ANTHROPIC_MODEL"], tools=[], setting_sources=[],
                            strict_mcp_config=True, plugins=[], agents={}, skills=[], add_dirs=[],
                            mcp_servers={"controlled": sdk.create_sdk_mcp_server(
                                name="controlled", tools=[container_exec])},
                            permission_mode="bypassPermissions", max_turns=max_turns,
                            cwd=str(root / "cwd"), cli_path=str(cli),
                            env=_environment(model_entry, root), fallback_model=None,
                            extra_args={"disable-slash-commands": None, "no-session-persistence": None},
                        )
                        transport = _IsolatedTransport(options, audit)
                        client = sdk.ClaudeSDKClient(options=options, transport=transport)
                        await client.connect()
                        for phase_index, prompt in enumerate(phases):
                            if summary["turns"] >= max_turns:
                                raise _StopRun("max_turns", "aggregate assistant-message limit reached")
                            active = True
                            # Prefix prevents leading /commands from becoming local CLI commands.
                            prompt = _redact(f"Experiment phase {phase_index + 1}/{len(phases)}\n{prompt}", secrets)
                            audit("prompt", {"prompt": prompt})
                            requested += 1
                            await client.query(prompt)
                            got_result = False
                            async for message in client.receive_response():
                                kind = type(message).__name__
                                audit(kind, message)
                                if isinstance(message, sdk.AssistantMessage):
                                    summary["turns"] += 1
                                    if getattr(message, "error", None):
                                        raise _StopRun("error", f"assistant error: {message.error}")
                                    if summary["turns"] >= max_turns:
                                        raise _StopRun("max_turns", "aggregate assistant-message limit reached")
                                if isinstance(message, sdk.ResultMessage):
                                    got_result = True
                                    summary["phase_results"].append(_jsonable(message))
                                    if message.is_error:
                                        status = "max_turns" if message.subtype == "error_max_turns" else "error"
                                        raise _StopRun(status, f"SDK result: {message.subtype}; {message.errors}")
                                if fatal:
                                    raise _StopRun("error", fatal)
                            active = False
                            if not got_result:
                                raise _StopRun("error", "SDK stream ended without ResultMessage")
                        summary["status"] = "completed"
                except asyncio.TimeoutError:
                    summary.update(status="timeout", error="timeout", detail="aggregate wall-clock limit reached")
                except _StopRun as exc:
                    summary.update(status=exc.status, error=None if exc.status == "max_turns" else "infrastructure_error",
                                   detail=exc.detail)
                except asyncio.CancelledError:
                    summary.update(status="error", error="cancelled", detail="caller cancelled run")
                    raise
                except Exception as exc:
                    summary.update(status="error", error="infrastructure_error", detail=f"{type(exc).__name__}: {exc}")
                finally:
                    active = False
                    async def close():
                        try:
                            if client:
                                await asyncio.wait_for(client.disconnect(), CLOSE_TIMEOUT)
                        finally:
                            if transport:
                                await transport.close()
                    cleanup = asyncio.create_task(close())
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        await asyncio.shield(cleanup)
                        raise
                    except Exception as exc:
                        summary.update(status="error", error="cleanup_error", detail=f"{type(exc).__name__}: {exc}")
                    # usage is per query; cost is cumulative in a streaming session
                    # (verified against the bundled CLI result schema). Do NOT sum cost.
                    results = summary["phase_results"]
                    if requested and len(results) == requested:
                        for key in TOKEN_KEYS:
                            values = [(r.get("usage") or {}).get(key) for r in results]
                            if all(isinstance(v, (int, float)) for v in values):
                                summary["tokens"][key] = sum(values)
                        costs = [r.get("total_cost_usd") for r in results]
                        if all(isinstance(c, (int, float)) for c in costs):
                            summary["cost_usd"] = costs[-1]
                    summary["elapsed"] = time.monotonic() - started
                    audit("summary", summary)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        summary.update(status="error", error="infrastructure_error", detail=f"{type(exc).__name__}: {exc}")
    summary["elapsed"] = time.monotonic() - started
    return _redact(summary, secrets)
