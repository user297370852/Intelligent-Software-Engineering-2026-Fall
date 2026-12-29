#!/usr/bin/env python3
"""Frozen, serial A–E experiment for realcode@003 (no Oracle or Critic).

prepare is offline; run is the only command that calls the tested model.
A failed/started batch cannot be resumed: prepare a new, explicitly authorized
batch instead. There are no retries, channel rotation, or low-score reruns.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import random
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ICAE-EVAL"))
sys.path.insert(0, str(ROOT))
from harness import config as C
from harness import docker_env
from harness.evaluate import evaluate_repo

ALIAS = "realcode@003"
MODEL = "GLM-5.3-Flash"
GROUPS = "ABCDE"
REPEATS = 3
MAX_TURNS = 80
TIMEOUT = 2700
DENOMINATORS = {"public_visible": 6, "hidden": 8, "enhanced": 18}
HOSTS = {"ark": "ark.cn-beijing.volces.com", "zcode": "open.bigmodel.cn"}
IMPLEMENTATION_PROMPT = """## Implementation task
Implement the requirements in the common reading and any review above. All
implementation, execution and self-testing must use container_exec inside the
already-running container. Its working directory is /workspace, Ruby is already
installed, and /workspace/start.md contains exactly the common reading material.
Do not run Docker commands: container_exec already executes inside the container.
Write all deliverables under /workspace. There is no network access. Implement
the functionality yourself using the installed Ruby runtime and local libraries;
do not download source, call a pre-existing target API, or install online packages.
There is no external clarification service. Use only the supplied requirements.

Design the dispatcher and rcb_tests/test.sh yourself. Turn the public examples
in the common reading into local public_test_cases for self-checking. The command
bash rcb_tests/test.sh --cases-dir <subdir> must work from /workspace and select
rcb_tests/<subdir>. Each JSON file has a cases array. Evaluation cases are INPUT
ONLY: read each case's input and execute your implementation; expected_output is
not supplied and must never be required by your runner. Write each case's raw
program stdout (no PASS/FAIL markers) into
rcb_tests/stdout/<subdir>/<stem>@<idx:03>.txt, where stem is the JSON filename
without its extension and idx is the zero-based case index (000, 001, ...).
The cases directory argument and stdout naming are mandatory evaluation protocol.

Evaluation uses a fresh container from the same Ruby image, with no interactive
state or dependency installations preserved. All necessary code and offline
build steps must be in your deliverables. Use relative paths in scripts, do not
hard-code developer paths, and verify a clean-state run with
bash rcb_tests/test.sh --cases-dir public_test_cases before finishing.
"""


class ExperimentError(RuntimeError):
    """Fail-closed protocol or infrastructure error (never triggers a retry)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _write_json(path: Path, value: object) -> None:
    # Exclusive creation is intentional, including result and failure records.
    with path.open("xb") as stream:
        stream.write(_json_bytes(value))


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _source_hashes() -> dict[str, str]:
    paths = [Path(__file__), ROOT / "qa_experiment/case_materials_003.py",
             ROOT / "qa_experiment/controlled_runner.py",
             C.HARNESS / "config.py", C.HARNESS / "creds.py",
             C.HARNESS / "docker_env.py", C.HARNESS / "evaluate.py",
             C.TASK_TEMPLATE]
    return {str(p.resolve()): _digest(p) for p in paths}


def _materials_module():
    return importlib.import_module("qa_experiment.case_materials_003")


def _runner_module():
    return importlib.import_module("qa_experiment.controlled_runner")


def _endpoint(entry: dict) -> dict:
    # Allowlist only; credentials are neither hashed nor serialized.
    return {"base_url": entry.get("ANTHROPIC_BASE_URL"),
            "model": entry.get("ANTHROPIC_MODEL")}


def select_model(channel: str) -> dict:
    candidates = []
    for entry in C.resolve_model(MODEL):
        url = urlsplit(entry.get("ANTHROPIC_BASE_URL", ""))
        if (url.scheme == "https" and url.hostname == HOSTS[channel]
                and not url.username and not url.password and not url.query
                and not url.fragment and url.port in (None, 443)
                and entry.get("ANTHROPIC_MODEL", "").lower() == "glm-5.3-flash"):
            candidates.append(entry)
    if len(candidates) != 1:
        raise ExperimentError("The chosen channel must resolve to exactly one fixed HTTPS endpoint")
    token = candidates[0].get("ANTHROPIC_AUTH_TOKEN")
    if not token or token.startswith("<") or "YOUR" in token.upper():
        raise ExperimentError("The chosen channel has no usable credential")
    return candidates[0]


def _schedule(seed: int) -> list[dict]:
    rng = random.Random(seed)
    reserved = {p.name[:8] for p in C.RESULTS.iterdir()} if C.RESULTS.exists() else set()
    schedule = []
    for repeat in range(1, REPEATS + 1):
        groups = list(GROUPS)
        rng.shuffle(groups)
        for group in groups:
            run_id = uuid.uuid4().hex
            # A UUID-prefix collision is an explicit error, never a silent retry.
            if run_id[:8] in reserved or (C.RESULTS / run_id).exists():
                raise ExperimentError("Run ID collision; no existing output was overwritten")
            reserved.add(run_id[:8])
            schedule.append({"repeat": repeat, "group": group, "run_id": run_id})
    return schedule


def prepare(batch_dir: Path, *, channel: str, seed: int,
            evidence_root: Path | None = None) -> dict:
    batch_dir = batch_dir.resolve()
    entry = select_model(channel)
    module = _materials_module()
    materials = module.build_materials(evidence_root=evidence_root)
    if not isinstance(materials, dict) or not all(k in materials for k in
            ("common_text", "known_items", "added_items", "provenance")):
        raise ExperimentError("Materials do not satisfy the frozen interface")
    if not isinstance(materials["common_text"], str) or not materials["common_text"].strip():
        raise ExperimentError("Empty common reading")
    phases = {}
    for group in GROUPS:
        review = module.render_phases(materials, group)
        if not isinstance(review, list) or not review or not all(isinstance(p, str) and p for p in review):
            raise ExperimentError("Review phases must be nonempty strings")
        phases[group] = review + [IMPLEMENTATION_PROMPT]
    if len({phases[g][0] for g in GROUPS}) != 1:
        raise ExperimentError("Every group including A must receive identical common reading S")
    if materials["common_text"] not in phases["A"][0]:
        raise ExperimentError("Phase S must include the complete common reading")
    tar = C.resolve_docker_tar("Ruby", ALIAS).resolve()
    freeze = {
        "schema": 1, "prepared_at": _now(), "batch_dir": str(batch_dir),
        "materials": materials, "phases": phases,
        "config": {"alias": ALIAS, "model": MODEL, "channel": channel,
                   "endpoint": _endpoint(entry), "seed": seed, "repeats": REPEATS,
                   "max_turns": MAX_TURNS, "timeout_seconds": TIMEOUT,
                   "network": "none", "env_mode": "Ruby", "tar_path": str(tar),
                   "results_root": str(C.RESULTS.resolve()),
                   "denominators": DENOMINATORS, "tools": "final_phase_only",
                   "scoring": "after_all_15_agents_end", "retries": 0,
                   "oracle": False, "critic": False,
                   "evaluation_network": "unchanged official evaluate_repo policy",
                   "cost_usd": "unknown"},
        "schedule": _schedule(seed), "source_hashes": _source_hashes(),
    }
    # The containing directory must be new, so neither freeze nor previous runs
    # can be overwritten. Nothing here starts Docker or sends an API request.
    batch_dir.mkdir(parents=True, exist_ok=False)
    _write_json(batch_dir / "freeze.json", freeze)
    with (batch_dir / "freeze.sha256").open("x", encoding="utf-8") as stream:
        stream.write(_digest(batch_dir / "freeze.json") + "\n")
    return freeze


def load_freeze(batch_dir: Path, *, verify_sources: bool = True,
                allow_relocation: bool = False) -> dict:
    path = batch_dir / "freeze.json"
    if not path.is_file() or not (batch_dir / "freeze.sha256").is_file():
        raise ExperimentError("Missing freeze; run prepare first")
    if _digest(path) != (batch_dir / "freeze.sha256").read_text().strip():
        raise ExperimentError("Freeze integrity check failed")
    freeze = json.loads(path.read_text(encoding="utf-8"))
    cfg = freeze["config"]
    if (freeze["schema"] != 1
            or (not allow_relocation and freeze["batch_dir"] != str(batch_dir.resolve()))
            or cfg["alias"] != ALIAS or cfg["model"] != MODEL
            or cfg["repeats"] != REPEATS or cfg["max_turns"] != MAX_TURNS
            or cfg["timeout_seconds"] != TIMEOUT or cfg["network"] != "none"
            or cfg["denominators"] != DENOMINATORS):
        raise ExperimentError("Frozen preregistration is inconsistent")
    schedule = freeze["schedule"]
    ids = [r["run_id"] for r in schedule]
    if (len(schedule) != 15 or len({i[:8] for i in ids}) != 15
            or not all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids)
            or any(sorted(r["group"] for r in schedule if r["repeat"] == n) != list(GROUPS)
                   for n in range(1, REPEATS + 1))):
        raise ExperimentError("Invalid frozen randomization or run IDs")
    if verify_sources:
        if cfg["results_root"] != str(C.RESULTS.resolve()):
            raise ExperimentError("Results root changed after prepare")
        if freeze["source_hashes"] != _source_hashes():
            raise ExperimentError("Source changed after prepare; prepare a new batch")
    return freeze


def inspect_isolation(container, code_path: Path) -> dict:
    completed = subprocess.run(["docker", "inspect", container.container_id],
                               capture_output=True, text=True, check=True, timeout=60)
    entries = json.loads(completed.stdout)
    if len(entries) != 1:
        raise ExperimentError("Unexpected Docker inspect result")
    info = entries[0]
    mounts = info.get("Mounts", [])
    host = info.get("HostConfig", {})
    if (host.get("NetworkMode") != "none" or host.get("Privileged", False)
            or host.get("PidMode") == "host" or len(mounts) != 1):
        raise ExperimentError("Container isolation check failed")
    mount = mounts[0]
    if (mount.get("Type") != "bind"
            or Path(mount.get("Source", "")).resolve() != code_path.resolve()
            or mount.get("Destination") != "/workspace" or not mount.get("RW")
            or "sock" in mount.get("Source", "").lower()
            or "sock" in mount.get("Destination", "").lower()
            or container.workdir != "/workspace"):
        raise ExperimentError("Container must mount only its own code_path at /workspace")
    return {"network": "none", "mounts": mounts, "container_id": container.container_id}


def _code_hashes(code_path: Path) -> dict:
    """Record the complete generated tree without following model-created links."""
    entries = {}
    for p in sorted(code_path.rglob("*")):
        rel = str(p.relative_to(code_path))
        if p.is_symlink():
            entries[rel] = {"symlink": str(p.readlink())}
        elif p.is_file():
            entries[rel] = {"sha256": _digest(p), "mode": p.stat().st_mode & 0o777}
    return entries


def _usage(result: dict, elapsed: float) -> dict:
    usage = result.get("usage") or {}
    tokens = result.get("tokens") or {}
    values = {"wall_seconds": result.get("elapsed", round(elapsed, 3)),
              "input_tokens": usage.get("input_tokens", tokens.get("input_tokens", result.get("input_tokens"))),
              "output_tokens": usage.get("output_tokens", tokens.get("output_tokens", result.get("output_tokens"))),
              "cache_creation_input_tokens": tokens.get("cache_creation_input_tokens"),
              "cache_read_input_tokens": tokens.get("cache_read_input_tokens"),
              "cost_usd": result.get("cost_usd"), "turns": result.get("turns")}
    return {key: "unknown" if value is None else value for key, value in values.items()}


def _docker_info_preflight() -> None:
    """Fail before official scoring if the Docker daemon is unavailable."""
    try:
        completed = subprocess.run(["docker", "info"], capture_output=True,
                                   text=True, timeout=60)
    except Exception as exc:
        raise ExperimentError("Docker scoring preflight failed") from exc
    if completed.returncode != 0:
        raise ExperimentError("Docker scoring preflight failed")


def _validate_eval_trace(run_id: str, objective: dict) -> None:
    """Do not turn a dropped evaluation container into an apparent zero score."""
    if objective.get("error") == "no rcb_tests/test.sh in generated code":
        return
    eval_dir = C.RESULTS / run_id / "_eval" / ALIAS
    for sub in ("public_test_cases", "test_cases", "enhanced_test_cases"):
        log = eval_dir / f".build_log_{sub}.txt"
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ExperimentError("Evaluation trace missing") from exc
        if "--- BEGIN test.sh trace" not in text or "--- END test.sh trace" not in text:
            raise ExperimentError("Evaluation trace incomplete")


def normalize_scores(objective: dict) -> dict:
    # A missing test runner is a legitimate model failure, not missing data.
    missing_runner = objective.get("error") == "no rcb_tests/test.sh in generated code"
    if objective.get("error") and not missing_runner:
        raise ExperimentError("Objective evaluation reported an infrastructure error")
    scores = {}
    for tier, total in DENOMINATORS.items():
        item = objective.get(tier)
        if missing_runner:
            passed = 0
        elif (not isinstance(item, dict) or item.get("total") != total
              or type(item.get("passed")) is not int or not 0 <= item["passed"] <= total):
            raise ExperimentError(f"Invalid objective denominator/count for {tier}")
        else:
            passed = item["passed"]
        scores[tier] = {"passed": passed, "total": total, "rate": passed / total}
    passed = scores["hidden"]["passed"] + scores["enhanced"]["passed"]
    scores["overall_hidden_enhanced"] = {"passed": passed, "total": 26, "rate": passed / 26}
    return scores


def run(batch_dir: Path, *, channel: str | None = None) -> dict:
    batch_dir = batch_dir.resolve()
    freeze = load_freeze(batch_dir)
    cfg = freeze["config"]
    if channel is not None and channel != cfg["channel"]:
        raise ExperimentError("Channel cannot change within a frozen batch")
    model_entry = select_model(cfg["channel"])
    if _endpoint(model_entry) != cfg["endpoint"]:
        raise ExperimentError("Endpoint changed after prepare")
    runner = _runner_module()
    # This marker is deliberately never removed, even after infrastructure failure.
    _write_json(batch_dir / "run_started.json", {"started_at": _now()})
    completed = []
    current = None
    started = time.monotonic()
    try:
        for row in freeze["schedule"]:
            current = row
            run_dir = C.RESULTS / row["run_id"]
            run_dir.mkdir(parents=True, exist_ok=False)
            code = C.code_path(row["run_id"], ALIAS)
            code.mkdir(exist_ok=False)
            _write_json(run_dir / "experiment.json", {**row, "batch_dir": str(batch_dir),
                        "config": cfg, "freeze_sha256": _digest(batch_dir / "freeze.json")})
            container = None
            before = time.monotonic()
            try:
                container = docker_env.provision(
                    ALIAS, code, freeze["materials"]["common_text"], Path(cfg["tar_path"]),
                    clean_workdir=False, proxy=None, no_proxy=None, hide_real_tag=False,
                    name_suffix=row["run_id"][:8], scaffold_src=None, network="none", retries=1)
                _write_json(run_dir / "isolation.json", inspect_isolation(container, code))
                ruby = container.exec("ruby --version && command -v timeout >/dev/null", timeout=30, check=True)
                if ruby.returncode != 0 or not ruby.stdout.strip().startswith("ruby "):
                    raise ExperimentError("Ruby runtime preflight failed")
                if (code / "start.md").read_text(encoding="utf-8") != freeze["materials"]["common_text"]:
                    raise ExperimentError("start.md is not exactly common_text")
                result = asyncio.run(runner.run_controlled(
                    container=container, model_entry=model_entry,
                    phases=freeze["phases"][row["group"]], log_path=run_dir / "agent.jsonl",
                    max_turns=MAX_TURNS, timeout=TIMEOUT))
                # Explicit budget exhaustion is a valid completed attempt;
                # SDK/transport errors (including an exception) stop the batch.
                allowed_error = (None, "timeout") if result.get("status") == "timeout" else (None,)
                if result.get("status") not in {"completed", "max_turns", "timeout"} or (
                        result.get("error") not in allowed_error):
                    raise ExperimentError("Controlled runner reported infrastructure failure")
                image_tag = container.image_tag
            finally:
                if container is not None:
                    # Container.teardown() ignores rm failures in the shared
                    # harness. This experiment must stop on cleanup failures.
                    subprocess.run(["docker", "rm", "-f", container.container_id],
                                   capture_output=True, text=True, check=True, timeout=60)
                else:
                    # A failed provision can have created a container before raising.
                    # Scope cleanup to this fresh UUID, never to another experiment.
                    name = f"rcb_{C.docker_safe(ALIAS)}_{row['run_id'][:8]}"
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
            record = {**row, "agent_status": result["status"], "agent_ended_at": _now(),
                      "image_tag": image_tag, "usage": _usage(result, time.monotonic() - before),
                      "code_hashes": _code_hashes(code)}
            _write_json(run_dir / "agent_finished.json", record)
            completed.append(record)
        # Barrier: every implementation has ended and its output has been frozen.
        # No model calls of any kind occur below this line.
        _write_json(batch_dir / "all_agents_finished.json", {"at": _now(), "runs": completed})
        for record in completed:
            current = record
            code = C.code_path(record["run_id"], ALIAS)
            if _code_hashes(code) != record["code_hashes"]:
                raise ExperimentError("Generated code changed before evaluation")
            _docker_info_preflight()
            objective = evaluate_repo(record["run_id"], ALIAS, record["image_tag"],
                                      proxy=None, no_proxy=None, fallback_proxy=None, timeout=TIMEOUT)
            _validate_eval_trace(record["run_id"], objective)
            _write_json(C.RESULTS / record["run_id"] / "scores.json", normalize_scores(objective))
        _write_json(batch_dir / "run_completed.json", {"completed_at": _now(),
                    "wall_seconds": round(time.monotonic() - started, 3)})
    except BaseException as exc:
        # Exception messages from SDK/network errors may contain secrets. Persist
        # only their type and location; the controlled runner owns sanitized logs.
        _write_json(batch_dir / "run_failed.json", {"failed_at": _now(),
                    "run_id": current["run_id"] if current else None,
                    "completed_agent_run_ids": [r["run_id"] for r in completed],
                    "error_type": type(exc).__name__, "retry": False})
        raise
    return report(batch_dir)


def report(batch_dir: Path, *, results_root: Path | None = None) -> dict:
    batch_dir = batch_dir.resolve()
    freeze = load_freeze(batch_dir, verify_sources=False,
                         allow_relocation=results_root is not None)
    result_root = (results_root.resolve() if results_root is not None
                   else Path(freeze["config"]["results_root"]))
    rows = []
    for row in freeze["schedule"]:
        root = result_root / row["run_id"]
        agent = json.loads((root / "agent_finished.json").read_text()) if (root / "agent_finished.json").exists() else {}
        scores = json.loads((root / "scores.json").read_text()) if (root / "scores.json").exists() else None
        if scores:
            normalized = normalize_scores(scores)
            if normalized != scores:
                raise ExperimentError("Stored score summary is inconsistent")
        rows.append({**row, "agent_status": agent.get("agent_status", "not_finished"),
                     "usage": agent.get("usage", {"wall_seconds": "unknown", "input_tokens": "unknown",
                               "output_tokens": "unknown", "cost_usd": "unknown", "turns": "unknown"}),
                     "scores": scores})
    groups = {}
    for group in GROUPS:
        scored = [r for r in rows if r["group"] == group and r["scores"] is not None]
        summary = {"scored_runs": len(scored), "planned_runs": REPEATS}
        for tier, n in {**DENOMINATORS, "overall_hidden_enhanced": 26}.items():
            passed = sum(r["scores"][tier]["passed"] for r in scored)
            total = len(scored) * n
            summary[tier] = {"passed": passed, "total": total,
                             "rate": passed / total if total else None}
        groups[group] = summary
    output = {"schema": 1, "batch_dir": str(batch_dir), "config": freeze["config"],
              "complete": (batch_dir / "run_completed.json").exists(),
              "failed": (batch_dir / "run_failed.json").exists(), "runs": rows, "groups": groups,
              "notes": ["Public 6, hidden 8, enhanced 18 per run; Overall excludes public (26).",
                        "Missing/infrastructure-failed runs are not silently scored as zero.",
                        "All 15 agents end before official scoring; no scores return to any model.",
                        "Development: network none, only own code mount; scoring uses unchanged official policy.",
                        "No Oracle/Critic, retry, fallback, or channel rotation. Unknown usage/cost stays unknown."]}
    lines = ["# @003 frozen experiment report", "", f"Channel: {freeze['config']['channel']}; model: {MODEL}.",
             "Budget: 80 turns / 2700 seconds per run, 3 repeats per group.", "",
             "| Group | Scored/planned | Public | Hidden | Enhanced | Overall (hidden+enhanced) |",
             "|---|---:|---:|---:|---:|---:|"]
    for group, summary in groups.items():
        cells = []
        for tier in (*DENOMINATORS, "overall_hidden_enhanced"):
            score = summary[tier]
            cells.append(f"{score['passed']}/{score['total']}" if score["total"] else "not scored")
        lines.append(f"| {group} | {summary['scored_runs']}/3 | " + " | ".join(cells) + " |")
    lines += ["", "## Runs and resource use", "",
              "| Repeat/group | Run ID | Status | Seconds | Input tokens | Output tokens | USD |",
              "|---|---|---|---:|---:|---:|---:|"]
    for row in rows:
        u = row["usage"]
        lines.append(f"| {row['repeat']}/{row['group']} | {row['run_id']} | {row['agent_status']} | "
                     f"{u['wall_seconds']} | {u['input_tokens']} | {u['output_tokens']} | {u['cost_usd']} |")
    lines += ["", *[f"- {note}" for note in output["notes"]], ""]
    # Reports are derived views, unlike the append-only freeze and run artifacts.
    (batch_dir / "report.json").write_bytes(_json_bytes(output))
    (batch_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare", help="Freeze materials/config/order; no model or Docker calls")
    prep.add_argument("--batch-dir", type=Path, required=True)
    prep.add_argument("--channel", choices=tuple(HOSTS), required=True)
    prep.add_argument("--seed", type=int, required=True)
    prep.add_argument("--evidence-root", type=Path,
                      help="Optional compact evidence fixture for case_materials_003")
    execute = sub.add_parser("run", help="Execute the frozen batch once, then score all runs")
    execute.add_argument("--batch-dir", type=Path, required=True)
    execute.add_argument("--channel", choices=tuple(HOSTS), help="Optional assertion; must match prepare")
    summarize = sub.add_parser("report", help="Write JSON and Markdown summaries without model/Docker calls")
    summarize.add_argument("--batch-dir", type=Path, required=True)
    summarize.add_argument("--results-root", type=Path,
                           help="Relocated directory containing per-run result folders")
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            prepare(args.batch_dir, channel=args.channel, seed=args.seed,
                    evidence_root=args.evidence_root)
            print(f"Prepared 15 frozen runs: {args.batch_dir.resolve()}")
        elif args.command == "run":
            run(args.batch_dir, channel=args.channel)
            print(f"Completed batch: {args.batch_dir.resolve()}")
        else:
            report(args.batch_dir, results_root=args.results_root)
            print(f"Reports: {args.batch_dir.resolve() / 'report.json'} and report.md")
    except Exception as exc:
        # Never print arbitrary credential-bearing exception text or tracebacks.
        print(f"Stopped ({type(exc).__name__}); no automatic retry or fallback.", file=sys.stderr)
        failure_path = args.batch_dir / "run_failed.json"
        if args.command == "run" and failure_path.is_file():
            failure = json.loads(failure_path.read_text(encoding="utf-8"))
            finished = failure.get("completed_agent_run_ids", [])
            print(f"Completed agents: {len(finished)}/15; retained run IDs: {', '.join(finished) or 'none'}.",
                  file=sys.stderr)
            print(f"Code/logs are retained. Failure record: {failure_path.resolve()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
