"""Export the small, source-audited evidence set used by case_materials_003."""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qa_experiment.case_materials_003 import G1, ORACLE_LINES, QUIZ_QUESTIONS, QUIZ_START, RUN, RUN_ID, TRAJECTORY

FILES = [
    "realcode@003/start.md",
    "quiz/realcode@003/history.log",
    ".qa-bank/realcode@003/records/history.log",
    *(f".qa-bank/realcode@003/questions/{qid}.md" for qid in G1),
]


def export(root: Path) -> None:
    selected = {1, 19, 181, QUIZ_START, QUIZ_QUESTIONS, *ORACLE_LINES}
    selected.update(line for lines in G1.values() for line in lines)
    events = {}
    hashes = {}
    prefix = hashlib.sha256()
    with (RUN / TRAJECTORY).open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if line > 4508:
                break
            prefix.update(raw)
            if line in selected:
                events[line] = json.loads(raw)
                hashes[line] = hashlib.sha256(raw).hexdigest()
    parents = {event["content"][0]["tool_use_id"] for event in events.values()
               if event.get("content") and event["content"][0].get("kind") == "tool_result"}
    with (RUN / TRAJECTORY).open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if line > 4508:
                break
            if line in events:
                continue
            event = json.loads(raw)
            blocks = event.get("content", [])
            if blocks and blocks[0].get("kind") == "tool_use" and blocks[0].get("id") in parents:
                events[line] = event
                hashes[line] = hashlib.sha256(raw).hexdigest()

    root.mkdir(parents=True, exist_ok=False)
    with (root / "fixture_trajectory.jsonl").open("x", encoding="utf-8") as stream:
        for line in sorted(events):
            stream.write(json.dumps({"source_line": line, "event": events[line],
                                     "raw_event_sha256": hashes[line]}, ensure_ascii=False) + "\n")
    manifest = {
        "schema_version": 1,
        "run_id": RUN_ID,
        "source_trajectory": TRAJECTORY,
        "through_line": 4508,
        "trajectory_prefix_sha256": prefix.hexdigest(),
        "event_count": len(events),
        "files": FILES,
    }
    (root / "fixture_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for relative in FILES:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RUN / relative, target)
    print(f"Exported {len(events)} events and {len(FILES)} files to {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.output)
