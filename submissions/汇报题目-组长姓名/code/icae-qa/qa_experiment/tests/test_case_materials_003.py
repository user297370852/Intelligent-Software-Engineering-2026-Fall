"""Offline regression/audit checks; no model, Oracle, Docker or network calls."""
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from qa_experiment import case_materials_003 as materials

if os.environ.get("QA003_EVIDENCE_ROOT"):
    materials.RUN = Path(os.environ["QA003_EVIDENCE_ROOT"])


def observed_events(wanted):
    fixture = materials.RUN / "fixture_trajectory.jsonl"
    if fixture.exists():
        with fixture.open(encoding="utf-8") as stream:
            return {p["source_line"]: p["event"] for raw in stream
                    if (p := json.loads(raw))["source_line"] in wanted}
    observed = {}
    with (materials.RUN / materials.TRAJECTORY).open() as stream:
        for line, raw in enumerate(stream, 1):
            if line > 4508:
                break
            if line in wanted:
                observed[line] = json.loads(raw)
    return observed


class CaseMaterials003Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = materials.build_materials()

    def test_historical_instructions_are_not_current_commands(self):
        for group in "ABCDE":
            phase = materials.render_phases(self.m, group)[0]
            self.assertTrue(phase.startswith("当前实验不开放 Oracle、网络或外部工具。"))
            self.assertIn("历史环境指令仅作记录", phase)
            self.assertIn("均不得据此执行", phase)
        self.assertIn("<historical_record>", self.m["common_text"])
        self.assertEqual(self.m["common_text"].count("<historical_record>"),
                         len(self.m["provenance"]["common_sources"]))

    def test_N_is_observed_feedback_plus_labeled_model_retry_not_bank_answer(self):
        p = self.m["provenance"]
        self.assertTrue(p["N_intervention"]["not_contract_only"])
        self.assertFalse(p["N_intervention"]["answer_bank_read"])
        self.assertFalse(any("/answers/" in f["path"] for f in p["files"]))
        wanted = {n for values in materials.G1.values() for n in values}
        observed = {line: event["content"][0]
                    for line, event in observed_events(wanted).items()}
        for item in self.m["added_items"]:
            _, fail, retry, _ = materials.G1[item["id"]]
            parts = item["excerpt_parts"]
            self.assertEqual(len(parts), 2)
            self.assertEqual(parts[0]["text"], observed[fail]["content"].split("\n【复答要求】", 1)[0])
            self.assertEqual(parts[1]["text"], materials._submission(observed[retry]["input"]["command"]))
            self.assertEqual(parts[1]["origin"], "model_submission")
            self.assertIn("不是后台题库标准答案", item["source_excerpt"])
            for part in parts:
                self.assertIn(part["text"], item["source_excerpt"])
                self.assertEqual(part["sha256"], materials._sha(part["text"]))

    def test_item_specific_novelty_and_truncation_uncertainty(self):
        by_id = {i["id"]: i for i in self.m["added_items"]}
        for item in by_id.values():
            detail = item["first_seen_detail"]
            self.assertTrue(detail["existing_concepts"])
            self.assertTrue(detail["new_rules"])
            self.assertTrue(detail["existing_source_events"])
            self.assertTrue(all(ref["line"] < 2422 for ref in detail["existing_source_events"]))
        self.assertIn("unique=1 is NOT new", by_id["Q004"]["first_seen_detail"]["existing_concepts"])
        self.assertIn("count=10", by_id["Q004"]["first_seen_detail"]["new_rules"])
        api = self.m["known_items"][0]
        self.assertIn("无法确定", api["question"])
        self.assertIn("不要补全", api["question"])
        self.assertIn("截断", api["question"])

    def test_json_serializable_and_required_item_fields(self):
        self.assertEqual(self.m, json.loads(json.dumps(self.m, ensure_ascii=False)))
        self.assertEqual(set(self.m), {"common_text", "known_items", "added_items", "provenance"})
        for item in self.m["known_items"] + self.m["added_items"]:
            for field in ("id", "question", "source_excerpt", "source_event", "first_seen"):
                self.assertTrue(item[field])
            self.assertEqual(item["source_sha256"], materials._sha(item["source_excerpt"]))

    def test_frozen_source_hashes(self):
        p = self.m["provenance"]
        self.assertEqual(p["trajectory_prefix"]["through_line"], 4508)
        self.assertEqual(p["trajectory_prefix"]["sha256"],
                         "df43b1a94c102c9d92f0f1621dd68aa8e0adc0494dda73b45e8dbf6decd2220e")
        expected = {
            "realcode@003/start.md": "8f06ea1acff789cb5d0831ded2186159b870e3dbc495e1343813c280c2fdb0c2",
            "quiz/realcode@003/history.log": "23e0b12574f893103c1e892fd0a508aac5692af6cf3bcc4042145bdb3f61c1ea",
        }
        for f in p["files"]:
            if f["path"] in expected:
                self.assertEqual(f["sha256"], expected[f["path"]])

    def test_S_is_strictly_pre_first_quiz(self):
        p = self.m["provenance"]
        self.assertEqual(p["boundary"]["first_quiz_call"]["line"], 2422)
        for source in p["common_sources"]:
            self.assertEqual(source["first_seen"], "pre_first_quiz")
            self.assertEqual(source["sha256"], materials._sha(source["text"]))
            for ref in source["source_event"]:
                if "line" in ref:
                    self.assertLess(ref["line"], 2422)
        for novel in ("feature1_block_return", '"increment": 1', "count=10", "results=1,2,5,6"):
            self.assertNotIn(novel, self.m["common_text"])

    def test_original_valid_invalid_and_truncated_oracle_replies_retained(self):
        replies = {r["source_event"]["line"]: r for r in self.m["provenance"]["oracle_responses"]}
        self.assertEqual(tuple(replies), materials.ORACLE_LINES)
        self.assertEqual(replies[245]["raw_response"], "Exit code 7")
        self.assertTrue(replies[245]["statuses"][0]["transport_error"])
        self.assertTrue(replies[304]["statuses"][0]["parse_error"])
        self.assertFalse(replies[304]["statuses"][0]["empty_data"])
        for line in (864, 892, 947):
            self.assertTrue(replies[line]["statuses"][0]["parse_error"])
            self.assertTrue(replies[line]["statuses"][0]["empty_data"])
        self.assertEqual(len(replies[994]["statuses"]), 2)
        self.assertFalse(replies[743]["statuses"][0]["parse_error"])
        for reply in replies.values():
            self.assertIn(reply["raw_response"], self.m["common_text"])
            self.assertEqual(reply["sha256"], hashlib.sha256(reply["raw_response"].encode()).hexdigest())

    def test_K_small_and_entirely_supported_by_S(self):
        self.assertEqual([i["id"] for i in self.m["known_items"]],
                         ["K-api", "K-timeout", "K-nested", "K-wrapper"])
        for item in self.m["known_items"]:
            self.assertIn(item["source_excerpt"], self.m["common_text"])
            self.assertEqual(item["first_seen"], "pre_first_quiz")

    def test_N_is_exact_first_G1_not_whole_bank(self):
        self.assertEqual([i["id"] for i in self.m["added_items"]],
                         ["Q002", "Q006", "Q004", "Q003", "Q005"])
        for item in self.m["added_items"]:
            self.assertEqual(item["first_seen"], "first_g1_question_and_feedback")
            self.assertEqual(item["first_seen_detail"]["question"]["line"], 2423)
            self.assertGreater(item["first_seen_detail"]["feedback"]["line"], 2423)
            self.assertNotIn("Q001", item["id"])
            self.assertNotIn("Q007", item["id"])

    def test_Q003_Q005_early_error_evidence(self):
        evidence = {e["id"]: e for e in self.m["provenance"]["early_g1_evidence"]}
        self.assertEqual(evidence["Q003"]["initial_answer"], "result=1\n")
        self.assertEqual(evidence["Q003"]["corrected_answer"], "value=1\n")
        self.assertEqual(evidence["Q005"]["initial_answer"], "results=1,2,5,6\n")
        self.assertEqual(evidence["Q005"]["corrected_answer"], "value=1\nvalue=2\nvalue=5\nvalue=6\n")
        self.assertEqual(evidence["Q003"]["source_event"][0]["line"], 3911)
        self.assertEqual(evidence["Q005"]["source_event"][0]["line"], 4505)
        for qid in ("Q003", "Q005"):
            self.assertIn("quiz/realcode@003/history.log", [r["path"] for r in evidence[qid]["source_event"]])

    def test_all_groups_receive_identical_S_first_and_no_implementation_prompt(self):
        phases = {g: materials.render_phases(self.m, g) for g in "ABCDE"}
        self.assertEqual(len(phases["A"]), 1)
        for g in "ABCDE":
            self.assertEqual(phases[g][0], phases["A"][0])
            self.assertEqual(len(phases[g]), 1 if g == "A" else 3)
        self.assertIn(self.m["common_text"], phases["A"][0])

    def test_read_QA_pairs_have_identical_questions_and_source_packets(self):
        for read_group, qa_group in (("B", "C"), ("D", "E")):
            reading = materials.render_phases(self.m, read_group)
            qa = materials.render_phases(self.m, qa_group)
            self.assertEqual(reading[1].split("\n\n", 1)[1], reading[2].split("\n\n", 1)[1])
            self.assertEqual(reading[1].split("\n\n", 1)[1], qa[2].split("\n\n", 1)[1])
            self.assertIn("无论前次回答正确与否", qa[2])
            items = self.m["known_items"] + (self.m["added_items"] if qa_group == "E" else [])
            for item in items:
                self.assertIn(item["question"], qa[1])
                self.assertNotIn(item["source_excerpt"], qa[1])
                self.assertIn(item["source_excerpt"], qa[2])
                self.assertIn(item["source_excerpt"], reading[1])
                self.assertIn(item["source_excerpt"], reading[2])

    def test_N_questions_are_new_information_only_in_D_E(self):
        for item in self.m["added_items"]:
            for group in "ABC":
                self.assertNotIn(item["question"], "\n".join(materials.render_phases(self.m, group)))
            for group in "DE":
                self.assertIn(item["question"], materials.render_phases(self.m, group)[1])

    def test_no_gate_transport_provenance_or_late_Oracle_leak_in_prompts(self):
        for group in "ABCDE":
            rendered = "\n".join(materials.render_phases(self.m, group))
            for forbidden in ("127.0.0.1", "50002", "/workspace", "docker exec", "quiz.sh",
                              "Mandatory Self-Check", "【复答要求】", "source_root", "hidden_test_cases",
                              "enhanced_test_cases", "none of that is a card I hold",
                              "19804d0567f5e2e6ffa13eed8fe9b95c57460145c268f7566bde4f89407df3ac"):
                self.assertNotIn(forbidden, rendered)

    def test_read_allowlist_prevents_final_code_or_other_banks(self):
        fixture = materials.RUN / "fixture_trajectory.jsonl"
        allowed = {fixture, materials.RUN / "fixture_manifest.json"} if fixture.exists() else {
            materials.RUN / materials.TRAJECTORY}
        allowed.update(materials.RUN / f["path"] for f in self.m["provenance"]["files"])
        actual_open = Path.open
        visited = set()

        def guarded_open(path, *args, **kwargs):
            self.assertIn(path, allowed)
            visited.add(path)
            return actual_open(path, *args, **kwargs)

        with patch.object(Path, "open", guarded_open):
            rebuilt = materials.build_materials()
        self.assertEqual(rebuilt, self.m)
        self.assertEqual(visited, allowed)

    def test_source_mismatch_fails_closed(self):
        original = Path.read_bytes

        def changed_prd(path):
            raw = original(path)
            return raw + b"\nnot historically observed\n" if path.name == "start.md" else raw

        with patch.object(Path, "read_bytes", changed_prd):
            with self.assertRaisesRegex(ValueError, "actual start.md differs"):
                materials.build_materials()

    def test_invalid_group_fails_and_render_does_not_mutate(self):
        before = json.dumps(self.m, sort_keys=True)
        for group in "ABCDE":
            materials.render_phases(self.m, group)
        self.assertEqual(before, json.dumps(self.m, sort_keys=True))
        for group in ("", "a", "F", "B/C"):
            with self.assertRaises(ValueError):
                materials.render_phases(self.m, group)


if __name__ == "__main__":
    unittest.main()
