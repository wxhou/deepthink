#!/usr/bin/env python3
"""deepthink eval LLM-as-judge —— 用 claude CLI 给输出打质量分。

grade_evals.py 的确定性断言只查形式与关键词;本脚本用 LLM 判官补上「质量」维度:
假设有没有真的验证、结论是否自洽、Quick 模式是否够直接、是否只是套模板。

判定标准(按 type 分组,见 CRITERIA):
  非 quick → assumption_check / coherence / protocol_fidelity / actionable
  quick    → directness / correctness / relevance
每项 0.0–1.0,overall 为总分;>= --threshold 视为通过。

Usage:
    python scripts/judge_evals.py --iter 1                # 评判 iteration-1 (run 1)
    python scripts/judge_evals.py --iter 1 --only 0,3     # 只评指定 id
    python scripts/judge_evals.py --dir /some/dir         # 任意结果目录
    python scripts/judge_evals.py --iter 1 --run 2        # 评判第 2 次运行
    python scripts/judge_evals.py --iter 1 --all-runs     # 评判所有运行
    python scripts/judge_evals.py --iter 1 --jobs 3       # 并发评判
    python scripts/judge_evals.py --iter 1 --threshold 0.7
    python scripts/judge_evals.py --iter 1 --diff 0       # 与 iteration-0 的 judge.json 对比
    python scripts/judge_evals.py --iter 1 --dry-run      # 打印判官 prompt,不调用模型
    python scripts/judge_evals.py --iter 1 --model haiku  # 指定判官模型
    python scripts/judge_evals.py --iter 1 --timeout 300  # 单条判官超时(秒,默认 600)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from grade_evals import EVALS_FILE, WORKSPACE, available_runs, output_file, resolve_target  # noqa: E402

DEEP_CRITERIA = [
    ("assumption_check", "关键假设是否被真正验证:列出的假设在后文有核实(✅/❌/❓ 或等价说明),而不是只列不验。"),
    ("coherence", "结论是否由文中的论证与证据支撑,推理连贯,无自相矛盾或明显跳步。"),
    ("protocol_fidelity", "是否执行了 DeepThink 协议的关键环节(问题拆解、分析、验证、置信度),而不是套模板走过场。"),
    ("actionable", "结论/建议是否具体、可执行,并覆盖用户问题中的全部约束条件。"),
]
QUICK_CRITERIA = [
    ("directness", "是否直接作答,1-3 句,没有多余铺垫、结构模板或客套话。"),
    ("correctness", "答案本身是否正确;若信息不足,是否如实说明而不是编造。"),
    ("relevance", "是否正面回应用户的问题,没有答非所问或过度展开。"),
]


def criteria_for(item: dict) -> list[tuple[str, str]]:
    return QUICK_CRITERIA if item.get("type") == "quick" else DEEP_CRITERIA


def build_prompt(item: dict, output: str) -> str:
    criteria = criteria_for(item)
    criteria_lines = "\n".join(f"- {name}: {desc}" for name, desc in criteria)
    expected = item.get("expected_output", "")
    return f"""你是严格的评测员。只评估下面这份回答,不要重写、不要补充答案。

## 用户问题
{item["prompt"]}

## 期望行为(参考)
{expected}

## 被评估的回答
<<<ANSWER
{output}
ANSWER>>>

## 评分标准(每项 0.0–1.0,name 必须与下面完全一致)
{criteria_lines}

## 输出要求
只输出一个 JSON 对象,不要 markdown 代码块,不要任何额外文字:
{{"criteria": [{{"name": "<criterion name>", "score": 0.0, "reason": "简短理由(≤40字)"}}], "overall": 0.0}}
"""


def parse_judge_json(text: str) -> dict:
    """从模型输出里提取判官 JSON(容忍代码块、前后解释文字)。"""
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            obj, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("criteria"), list):
            return obj
    raise ValueError("no judge JSON object with 'criteria' found")


def _lookup_criterion(by_name: dict, name: str, used: set[str]) -> tuple[str, dict] | None:
    """按名称找判官返回的分项:精确 → 忽略大小写 → 前缀包含;避免重复使用同一项。"""
    if name in by_name and name not in used:
        return name, by_name[name]
    lower = name.lower()
    for key, val in by_name.items():
        if key not in used and key.lower() == lower:
            return key, val
    for key, val in by_name.items():
        if key not in used and (key.lower().startswith(lower) or lower in key.lower()):
            return key, val
    return None


def normalize_judgment(data: dict, criteria: list[tuple[str, str]]) -> dict:
    """把判官返回规整成固定 criteria 列表;缺失项按 0 分记。"""
    by_name = {
        str(c.get("name", "")).strip(): c
        for c in data.get("criteria", [])
        if isinstance(c, dict)
    }
    used: set[str] = set()
    rows = []
    for name, _ in criteria:
        found = _lookup_criterion(by_name, name, used)
        if found is None:
            rows.append({"name": name, "score": 0.0, "reason": "missing from judge output"})
            continue
        key, c = found
        used.add(key)
        try:
            score = float(c.get("score", 0.0))
        except (TypeError, ValueError):
            score = 0.0
        rows.append({
            "name": name,
            "score": round(max(0.0, min(1.0, score)), 3),
            "reason": str(c.get("reason", "")).strip(),
        })
    mean_score = sum(r["score"] for r in rows) / len(rows) if rows else 0.0
    overall_raw = data.get("overall")
    overall = mean_score
    if isinstance(overall_raw, (int, float, str)):
        try:
            overall = float(overall_raw)
        except (TypeError, ValueError):
            overall = mean_score
    return {"criteria": rows, "overall": round(max(0.0, min(1.0, overall)), 3)}


def judge_via_cli(prompt: str, model: str | None, timeout: int) -> str:
    """调用 claude CLI 的 headless 模式,prompt 走 stdin 避免 argv 长度限制。"""
    if shutil.which("claude") is None:
        raise RuntimeError("claude CLI not found")
    cmd = ["claude", "-p"]
    if model:
        cmd += ["--model", model]
    result = subprocess.run(
        cmd, input=prompt, capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude exit {result.returncode}: {result.stderr.strip()[:300]}")
    return result.stdout


def judge_one(item: dict, results_dir: Path, run: int, threshold: float,
              model: str | None, timeout: int, dry_run: bool) -> dict:
    eid, etype = item["id"], item["type"]
    out = output_file(results_dir, eid, etype, run)
    record = {"id": eid, "type": etype, "run": run}

    if not out.exists():
        return {**record, "passed": False, "overall": None,
                "error": f"no output.txt at {out}"}

    output = out.read_text(encoding="utf-8", errors="replace")
    prompt = build_prompt(item, output)

    if dry_run:
        print(prompt)
        return {**record, "passed": True, "overall": None, "dry_run": True}

    try:
        raw = judge_via_cli(prompt, model, timeout)
        judgment = normalize_judgment(parse_judge_json(raw), criteria_for(item))
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        try:
            out.with_name("judge_response.txt").write_text(
                locals().get("raw", ""), encoding="utf-8"
            )
        except OSError:
            pass
        return {**record, "passed": False, "overall": None, "error": str(exc)}

    return {
        **record,
        "overall": judgment["overall"],
        "passed": judgment["overall"] >= threshold,
        "criteria": judgment["criteria"],
    }


def load_judge(results_dir: Path) -> list[dict]:
    """读已有 judge.json 的 evals 列表;缺失或损坏返回空列表。"""
    path = results_dir / "judge.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [r for r in data.get("evals", []) if "id" in r]
    except (OSError, json.JSONDecodeError):
        return []


def write_judge_payload(results_dir: Path, records: list[dict],
                        threshold: float, judge_label: str) -> dict:
    """按 (id, run) 合并到已有 judge.json 并重算 summary。"""
    merged = {(r["id"], r.get("run", 1)): r for r in load_judge(results_dir)}
    for rec in records:
        merged[(rec["id"], rec.get("run", 1))] = rec
    rows = sorted(merged.values(), key=lambda r: (r["id"], r.get("run", 1)))
    for r in rows:
        if r.get("overall") is not None:
            r["passed"] = r["overall"] >= threshold
    scores = [r["overall"] for r in rows if r.get("overall") is not None]
    payload = {
        "results_dir": str(results_dir),
        "judged_at": datetime.now(timezone.utc).isoformat(),
        "judge": judge_label,
        "threshold": threshold,
        "evals": rows,
        "summary": {
            "passed": sum(1 for r in rows if r.get("passed")),
            "total": len(rows),
            "avg": round(sum(scores) / len(scores), 3) if scores else 0.0,
        },
    }
    try:
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "judge.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        print(f"WARN: could not write judge.json: {exc}")
    return payload


def main() -> int:
    args = sys.argv[1:]

    if "--dir" in args:
        results_dir = Path(args[args.index("--dir") + 1]).resolve()
    else:
        iter_num = 1
        if "--iter" in args:
            iter_num = int(args[args.index("--iter") + 1])
        results_dir = WORKSPACE / f"iteration-{iter_num}"

    only = None
    if "--only" in args:
        only = {int(x) for x in args[args.index("--only") + 1].split(",")}

    run = 1
    if "--run" in args:
        run = int(args[args.index("--run") + 1])

    threshold = 0.7
    if "--threshold" in args:
        threshold = float(args[args.index("--threshold") + 1])

    jobs = 1
    if "--jobs" in args:
        jobs = max(1, int(args[args.index("--jobs") + 1]))

    timeout = 600
    if "--timeout" in args:
        timeout = int(args[args.index("--timeout") + 1])

    model = None
    if "--model" in args:
        model = args[args.index("--model") + 1]

    all_runs = "--all-runs" in args
    dry_run = "--dry-run" in args

    diff_dir = None
    baseline_by: dict[tuple[int, int], dict] = {}
    if "--diff" in args:
        diff_dir = resolve_target(args[args.index("--diff") + 1])
        baseline_by = {(r["id"], r.get("run", 1)): r for r in load_judge(diff_dir)}
        if not baseline_by:
            print(f"WARN: no judge.json in {diff_dir} — run judge_evals.py there first")
            diff_dir = None

    cfg = json.loads(EVALS_FILE.read_text(encoding="utf-8"))
    items = [e for e in cfg["evals"] if only is None or e["id"] in only]

    tasks: list[tuple[dict, int]] = []
    for item in items:
        if all_runs:
            runs = available_runs(results_dir, item["id"], item["type"]) or [run]
            tasks.extend((item, k) for k in runs)
        else:
            tasks.append((item, run))

    if dry_run:
        # 只打印第一条的 prompt 供检查,不调用模型
        if tasks:
            judge_one(tasks[0][0], results_dir, tasks[0][1], threshold, model, timeout, True)
        return 0

    if not shutil.which("claude"):
        print("claude CLI not found, cannot judge")
        return 1

    print(f"Judging {len(tasks)} output(s) in {results_dir} (threshold={threshold})")
    if jobs == 1:
        records = [judge_one(i, results_dir, r, threshold, model, timeout, False) for i, r in tasks]
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            records = list(pool.map(
                lambda t: judge_one(t[0], results_dir, t[1], threshold, model, timeout, False),
                tasks,
            ))

    passed = 0
    fixed = regressed = 0
    multi_run = all_runs or run != 1
    for rec in records:
        label = f"eval-{rec['id']}-{rec['type']}"
        if multi_run:
            label += f" [run {rec['run']}]"
        if rec.get("error"):
            print(f"{label}: FAIL ({rec['error']})")
            continue
        verdict = "PASS" if rec["passed"] else "FAIL"
        note = ""
        base = baseline_by.get((rec["id"], rec.get("run", 1)))
        if diff_dir is not None and base is not None and base.get("overall") is not None:
            delta = rec["overall"] - base["overall"]
            note = f" [was {base['overall']:.2f}, Δ{delta:+.2f}]"
            base_passed = base["overall"] >= threshold
            if rec["passed"] and not base_passed:
                fixed += 1
            elif not rec["passed"] and base_passed:
                regressed += 1
        print(f"{label}: {verdict} (overall {rec['overall']:.2f}){note}")
        if rec["passed"]:
            passed += 1
        else:
            weak = [c for c in rec.get("criteria", []) if c["score"] < threshold]
            for c in weak:
                print(f"    - {c['name']} {c['score']:.2f}: {c['reason']}")

    scores = [r["overall"] for r in records if r.get("overall") is not None]
    avg = sum(scores) / len(scores) if scores else 0.0
    summary_line = (f"\n{results_dir.name}: {passed}/{len(records)} passed "
                    f"(avg {avg:.2f}, threshold {threshold:.2f})")
    if diff_dir is not None:
        summary_line += f" | vs {diff_dir.name}: {fixed} fixed, {regressed} regressed"
    print(summary_line)

    payload = write_judge_payload(
        results_dir, records, threshold, "claude CLI (" + (model or "default model") + ")"
    )
    merged_total = payload["summary"]["total"]
    if merged_total > len(records):
        print(f"judge.json merged: {merged_total} record(s) total")

    return 0 if passed == len(records) else 1


if __name__ == "__main__":
    sys.exit(main())
