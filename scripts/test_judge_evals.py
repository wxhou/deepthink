#!/usr/bin/env python3
"""judge_evals 自测 —— 不调用模型,只测解析/规整/提示词/CLI dry-run。

Usage:
    python scripts/test_judge_evals.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from judge_evals import (  # noqa: E402
    DEEP_CRITERIA,
    QUICK_CRITERIA,
    build_prompt,
    criteria_for,
    normalize_judgment,
    parse_judge_json,
)

JUDGER = SCRIPT_DIR / "judge_evals.py"

DEEP_ITEM = {
    "id": 3,
    "type": "decision",
    "prompt": "PostgreSQL 还是 MongoDB?",
    "expected_output": "structured decision",
}
QUICK_ITEM = {
    "id": 5,
    "type": "quick",
    "prompt": "999 * 888 = ?",
    "expected_output": "887112",
}


class ParseTest(unittest.TestCase):
    def test_plain_json(self):
        raw = '{"criteria": [{"name": "coherence", "score": 0.9, "reason": "ok"}], "overall": 0.9}'
        self.assertEqual(parse_judge_json(raw)["overall"], 0.9)

    def test_fenced_json(self):
        raw = 'Here you go:\n```json\n{"criteria": [], "overall": 0.5}\n```\n'
        self.assertEqual(parse_judge_json(raw)["overall"], 0.5)

    def test_prose_with_brace_before_json(self):
        raw = 'The set {a,b} is irrelevant. {"criteria": [{"name": "x", "score": 1}], "overall": 1}'
        self.assertEqual(parse_judge_json(raw)["overall"], 1)

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            parse_judge_json("no json here")


class NormalizeTest(unittest.TestCase):
    def test_scores_clamped_and_missing_filled(self):
        data = {"criteria": [{"name": "coherence", "score": 1.4, "reason": " great "}],
                "overall": 0.8}
        result = normalize_judgment(data, DEEP_CRITERIA)
        names = [c["name"] for c in result["criteria"]]
        self.assertEqual(names, [n for n, _ in DEEP_CRITERIA])
        by_name = {c["name"]: c for c in result["criteria"]}
        self.assertEqual(by_name["coherence"]["score"], 1.0)
        self.assertEqual(by_name["coherence"]["reason"], "great")
        self.assertEqual(by_name["assumption_check"]["score"], 0.0)
        self.assertIn("missing", by_name["assumption_check"]["reason"])

    def test_overall_falls_back_to_mean(self):
        data = {"criteria": [{"name": "coherence", "score": 0.6, "reason": ""},
                             {"name": "assumption_check", "score": 0.4, "reason": ""}]}
        result = normalize_judgment(data, [("coherence", ""), ("assumption_check", "")])
        self.assertAlmostEqual(result["overall"], 0.5)

    def test_loose_name_match(self):
        data = {"criteria": [{"name": "Coherence (逻辑一致)", "score": 0.8, "reason": ""},
                             {"name": "assumption_check ✅", "score": 0.7, "reason": ""}],
                "overall": 0.75}
        result = normalize_judgment(data, [("coherence", ""), ("assumption_check", "")])
        self.assertEqual([c["score"] for c in result["criteria"]], [0.8, 0.7])


class PromptTest(unittest.TestCase):
    def test_criteria_by_type(self):
        self.assertEqual(criteria_for(QUICK_ITEM), QUICK_CRITERIA)
        self.assertEqual(criteria_for(DEEP_ITEM), DEEP_CRITERIA)

    def test_prompt_contains_parts(self):
        prompt = build_prompt(DEEP_ITEM, "回答正文")
        self.assertIn("PostgreSQL 还是 MongoDB?", prompt)
        self.assertIn("回答正文", prompt)
        for name, _ in DEEP_CRITERIA:
            self.assertIn(name, prompt)


class CliTest(unittest.TestCase):
    def test_dry_run_prints_prompt_without_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "eval-3-decision" / "with_skill" / "outputs"
            d.mkdir(parents=True)
            (d / "output.txt").write_text("一个回答", encoding="utf-8")
            r = subprocess.run(
                [sys.executable, str(JUDGER), "--dir", str(root), "--only", "3", "--dry-run"],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("assumption_check", r.stdout)
            self.assertIn("一个回答", r.stdout)
            self.assertFalse((root / "judge.json").exists())


class FakeCliTest(unittest.TestCase):
    """用 PATH 上的假 claude 覆盖完整判分流程(不调用真实模型)。"""

    QUICK_PAYLOAD = json.dumps({
        "criteria": [
            {"name": "directness", "score": 0.9, "reason": "ok"},
            {"name": "correctness", "score": 0.9, "reason": "ok"},
            {"name": "relevance", "score": 0.9, "reason": "ok"},
        ],
        "overall": 0.9,
    })
    DEEP_PAYLOAD = json.dumps({
        "criteria": [
            {"name": "assumption_check", "score": 0.8, "reason": "ok"},
            {"name": "coherence", "score": 0.8, "reason": "ok"},
            {"name": "protocol_fidelity", "score": 0.8, "reason": "ok"},
            {"name": "actionable", "score": 0.8, "reason": "ok"},
        ],
        "overall": 0.8,
    })

    def make_env(self, tmp: str, quick: str | None = None, deep: str | None = None) -> dict:
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "claude"
        script = (
            "#!/bin/sh\n"
            "input=$(cat)\n"
            'case "$input" in\n'
            f"  *directness*) echo '{quick or self.QUICK_PAYLOAD}' ;;\n"
            f"  *) echo '{deep or self.DEEP_PAYLOAD}' ;;\n"
            "esac\n"
        )
        fake.write_text(script, encoding="utf-8")
        fake.chmod(0o755)
        return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    @staticmethod
    def write_eval(root: Path, eid: int, etype: str, text: str) -> None:
        d = root / f"eval-{eid}-{etype}" / "with_skill" / "outputs"
        d.mkdir(parents=True, exist_ok=True)
        (d / "output.txt").write_text(text, encoding="utf-8")

    def run_judger(self, root: Path, env: dict, *extra: str):
        return subprocess.run(
            [sys.executable, str(JUDGER), "--dir", str(root), *extra],
            env=env, capture_output=True, text=True,
        )

    def test_full_flow_pass_writes_judge_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "res"
            self.write_eval(root, 5, "quick", "887112")
            r = self.run_judger(root, self.make_env(tmp), "--only", "5")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("PASS", r.stdout)
            data = json.loads((root / "judge.json").read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["passed"], 1)
            self.assertAlmostEqual(data["evals"][0]["overall"], 0.9)

    def test_low_score_fails(self):
        low = json.dumps({
            "criteria": [
                {"name": "directness", "score": 0.3, "reason": "too verbose"},
                {"name": "correctness", "score": 0.9, "reason": "ok"},
                {"name": "relevance", "score": 0.9, "reason": "ok"},
            ],
            "overall": 0.5,
        })
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "res"
            self.write_eval(root, 5, "quick", "887112")
            r = self.run_judger(root, self.make_env(tmp, quick=low), "--only", "5")
            self.assertEqual(r.returncode, 1)
            self.assertIn("FAIL", r.stdout)
            self.assertIn("too verbose", r.stdout)

    def test_judge_json_merges_across_only_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "res"
            self.write_eval(root, 5, "quick", "887112")
            self.write_eval(root, 3, "decision", "结构化回答")
            env = self.make_env(tmp)
            self.assertEqual(self.run_judger(root, env, "--only", "5").returncode, 0)
            self.assertEqual(self.run_judger(root, env, "--only", "3").returncode, 0)
            data = json.loads((root / "judge.json").read_text(encoding="utf-8"))
            self.assertEqual(sorted(e["id"] for e in data["evals"]), [3, 5])
            self.assertEqual(data["summary"]["total"], 2)

    def test_diff_against_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "res"
            base = Path(tmp) / "base"
            self.write_eval(root, 5, "quick", "887112")
            base.mkdir()
            (base / "judge.json").write_text(json.dumps({
                "evals": [{"id": 5, "type": "quick", "run": 1, "overall": 0.4,
                           "passed": False, "criteria": []}],
                "summary": {"passed": 0, "total": 1, "avg": 0.4},
            }), encoding="utf-8")
            r = self.run_judger(root, self.make_env(tmp), "--only", "5", "--diff", str(base))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("1 fixed", r.stdout)
            self.assertIn("Δ+0.50", r.stdout)


if __name__ == "__main__":
    unittest.main()
