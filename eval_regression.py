"""错因判题「双跑 diff + 带版本回归日志」脚本。

在 eval_judge.py（单次跑、看 gold 一致率/混淆矩阵）之外，补两件起步阶段最需要的事：

1. 双跑 diff 清单：同一批用例、同一版提示词、固定 temperature/seed 连跑两次，
   把「归类翻转」的 case 逐条拉出来，按三类做**建议初判**（需人工打开确认）：
     - definition_boundary   错因定义边界（对错判定摇摆 / 错因标签在两个合法枚举间摇摆）
     - parse_or_call_jitter  解析/格式/调用抖动（一次 None、模型自创标签被归一化为「未分类」）
     - model_instability    模型输出不稳定（其余无法归入前两类的不一致，建议固定 seed 复跑）
   注意：自动分桶只是线索，不是定论——评论里说的「多半是定义边界撞车」要靠打开原始
   两次输出人工确认，脚本负责把 7 条（举例）快速捞出来并排展示。

2. 带版本字段的回归日志：每次运行向 eval_runs/regression_log.jsonl 追加一条记录，
   含日期、提示词版本、模型版本、回归集版本、代码版本、标注口径版本、各错因条数、
   总错条数、双跑翻转数与分桶。两周后翻出来对比，能分清是模型/提示词漂移还是标注口径在变。

用法：
    python eval_regression.py [标注集路径，默认 eval_dataset.jsonl]
    python eval_regression.py --seed 42 --caliber-version caliber-v1
    python eval_regression.py --repeat 2 --out-dir eval_runs
    python eval_regression.py --selftest        # 不调模型，用假返回验证 diff 分桶与日志落盘

标注集格式与 eval_judge.py 相同（每行一个 JSON）：
    {"question_no": "1", "question_text": "...", "student_answer": "...",
     "gold_is_wrong": true, "gold_error_type": "计算错误"}

说明：空白短路 / 纯算式短路在 extractor 内部直接返回、不经过模型，双跑必然一致；
翻转只可能来自模型分支。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import extractor
import config

ROOT = Path(__file__).resolve().parent
DEFAULT_DATASET = ROOT / "eval_dataset.jsonl"
DEFAULT_OUT_DIR = ROOT / "eval_runs"
LOG_NAME = "regression_log.jsonl"

# 双跑翻转的三类建议桶（标签文案用于报告展示）
BUCKET_LABELS = {
    "definition_boundary": "错因定义边界（先改定义/标签说明）",
    "parse_or_call_jitter": "解析/格式/调用抖动（先查返回格式与超时）",
    "model_instability": "模型输出不稳定（固定 seed 复跑确认）",
}


# ---------------------------------------------------------------- 基础工具
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short(h: str, n: int = 12) -> str:
    return h[:n] if h else "unknown"


def git_info() -> dict:
    """best-effort 取当前 commit 与是否有未提交改动；取不到返回 unknown，不阻断运行。"""
    info = {"git_commit": "unknown", "git_dirty": None}
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if out.returncode == 0:
            info["git_commit"] = out.stdout.strip()
        st = subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if st.returncode == 0:
            info["git_dirty"] = bool(st.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def load_dataset(path: Path) -> list[dict]:
    items = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            items.append(json.loads(line))
    return items


def model_version(seed: int | None) -> dict:
    backend = str(getattr(config, "VISION_BACKEND", "unknown")).strip().lower()
    if backend == "api":
        model = getattr(config, "TEXT_MODEL_API", "unknown")
    elif backend == "ollama":
        model = getattr(config, "OLLAMA_TEXT_MODEL", "unknown")
    else:
        model = "unknown"
    return {
        "backend": backend,
        "model": model,
        "temperature": 0,  # extractor._judge_wrong 内固定 0
        "seed": seed,
    }


def fingerprint_versions(dataset_path: Path, caliber_version: str, seed: int | None) -> dict:
    """汇总本次运行的全部版本指纹。任何一项取不到都降级为 unknown，不阻断回归。"""
    dataset_sha = sha256_file(dataset_path) if dataset_path.exists() else "missing"
    try:
        dataset_mtime = datetime.fromtimestamp(dataset_path.stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        dataset_mtime = None
    prompt_sha = sha256_text(extractor.JUDGE_PROMPT_TMPL)
    extractor_sha = sha256_file(ROOT / "extractor.py") if (ROOT / "extractor.py").exists() else "missing"
    return {
        "regression_set_version": f"{short(dataset_sha)}-n{0}",  # case 数在 run_regression 里补
        "dataset": {
            "path": str(dataset_path),
            "sha256": dataset_sha,
            "mtime": dataset_mtime,
        },
        "prompt_version": short(prompt_sha),
        "prompt_sha256": prompt_sha,
        "code_version": {
            **git_info(),
            "extractor_sha256": extractor_sha,
        },
        "model_version": model_version(seed),
        # 标注口径版本：错因定义/标注规则改动时由 --caliber-version 显式升版；
        # 未传则记 unversioned，此时只能靠 dataset.sha256 捕捉 gold 标注数据变化。
        "caliber_version": caliber_version or "unversioned",
    }


# ---------------------------------------------------------------- 双跑 diff
def _judge_signature(j: dict | None) -> dict | None:
    """把一次判题结果压成可比较签名；None 表示调用/解析失败（无法判断）。"""
    if j is None:
        return None
    return {
        "is_wrong": bool(j.get("is_wrong")),
        "error_type": (j.get("error_type") or "").strip(),
        "correct_answer": str(j.get("correct_answer") or ""),
        "confidence": j.get("confidence"),
    }


def classify_pair(a: dict | None, b: dict | None) -> dict | None:
    """比较两次判题结果，返回翻转归因 dict；完全一致返回 None。

    归因是「建议初判」：脚本只做规则分桶，最终原因需人工打开原题与两次输出确认。
    """
    if a is None and b is None:
        return None  # 两次都无法判断，不算翻转（计入 skipped）
    sa, sb = _judge_signature(a), _judge_signature(b)

    # 一次 None、一次正常 → 调用失败 / JSON 解析失败 / 模型返回格式抖动
    if sa is None or sb is None:
        return {
            "bucket": "parse_or_call_jitter",
            "sub": "one_run_none",
            "bucket_label": BUCKET_LABELS["parse_or_call_jitter"],
            "reason": "一次返回 None（模型调用失败或 JSON 解析失败），另一次正常，属调用/解析不稳定。",
            "suggestion": "先原样重跑确认是否偶发；若稳定复现，检查模型原始返回、超时与 _parse_json_fence 容错。",
        }

    # 对错判定在 true/false 间翻转 → 优先怀疑判错标准/题目信息不足（定义边界）
    if sa["is_wrong"] != sb["is_wrong"]:
        return {
            "bucket": "definition_boundary",
            "sub": "verdict_boundary",
            "bucket_label": BUCKET_LABELS["definition_boundary"],
            "reason": f"两次 is_wrong 在 {sa['is_wrong']} / {sb['is_wrong']} 间翻转，优先怀疑判错定义或题目信息不足，而非模型随机。",
            "suggestion": "打开原题与学生答案人工确认对错标准；若定义明确且固定 seed 后仍翻转，再按模型不稳定处理。",
        }

    # 都判错时比较错因标签；都判对时 error_type 本就应为空，不参与翻转
    if sa["is_wrong"]:
        ta, tb = sa["error_type"], sb["error_type"]
        if ta != tb:
            valid = set(getattr(extractor, "ERROR_TYPES", ()))
            if ta in valid and tb in valid:
                return {
                    "bucket": "definition_boundary",
                    "sub": "error_type_boundary",
                    "bucket_label": BUCKET_LABELS["definition_boundary"],
                    "reason": f"两次都判错，但错因在「{ta}」/「{tb}」间摇摆，多为标签边界重叠（如计算错误 vs 概念不清）。",
                    "suggestion": "对照错因定义与同义词表厘清两类边界，补 few-shot 示例；先改定义/提示词，再考虑调模型。",
                }
            return {
                "bucket": "parse_or_call_jitter",
                "sub": "label_drift",
                "bucket_label": BUCKET_LABELS["parse_or_call_jitter"],
                "reason": f"一次错因为「{ta}」、另一次「{tb}」，其中含未归一化标签（未分类/空），疑似模型自创标签或输出格式抖动。",
                "suggestion": "查看模型原始返回确认是否越界输出；必要时收紧提示词枚举并扩充 _normalize_error_type 别名。",
            }

    # 同对错、同有效错因标签 → 归类一致（evidence/solution 自由文本差异不计入翻转）
    return None


def _json_safe_judge(j: dict | None) -> dict | None:
    if j is None:
        return None
    return {
        "is_wrong": bool(j.get("is_wrong")),
        "error_type": j.get("error_type", ""),
        "correct_answer": j.get("correct_answer", ""),
        "solution": j.get("solution", ""),
        "evidence": j.get("evidence", ""),
        "confidence": j.get("confidence"),
    }


def run_double_run(items: list[dict], repeat: int, seed: int | None, judge_fn) -> list[dict]:
    """对每条用例连跑 repeat 次，返回每条的 runs 与翻转归因。"""
    results = []
    for it in items:
        q = it.get("question_text", "")
        a = it.get("student_answer", "")
        kp = it.get("knowledge_point", "")
        runs = []
        for _ in range(repeat):
            runs.append(judge_fn(q, a, kp, seed=seed))

        flip = None
        if repeat >= 2:
            # 以第一次为基准，找第一个与之不一致的运行做归因
            for r in runs[1:]:
                flip = classify_pair(runs[0], r)
                if flip is not None:
                    break

        results.append({
            "question_no": it.get("question_no", ""),
            "question_text": q,
            "student_answer": a,
            "knowledge_point": kp,
            "runs": runs,
            "flip": flip,
        })
    return results


# ---------------------------------------------------------------- 汇总
def build_summary(items: list[dict], double_results: list[dict], repeat: int) -> dict:
    total = len(items)
    run1 = [r["runs"][0] if r["runs"] else None for r in double_results]

    judgeable = sum(1 for j in run1 if j is not None)
    skipped = total - judgeable

    # gold 一致率（以第一次运行为准，与 eval_judge.py 口径一致）
    gold_agree = 0
    gold_mismatch = 0
    confusion: dict[str, Counter] = {}
    pred_type_counts: Counter = Counter()
    pred_wrong_total = 0
    gold_wrong_total = 0

    for it, j in zip(items, run1):
        gold_wrong = bool(it.get("gold_is_wrong"))
        gold_type = it.get("gold_error_type", "") or ""
        if gold_wrong:
            gold_wrong_total += 1
        if j is None:
            continue
        pred_wrong = bool(j.get("is_wrong"))
        pred_type = j.get("error_type", "") or ""
        if pred_wrong:
            pred_wrong_total += 1
            pred_type_counts[pred_type] += 1
        if pred_wrong == gold_wrong:
            gold_agree += 1
        else:
            gold_mismatch += 1
        if gold_wrong and pred_wrong:
            confusion.setdefault(gold_type, Counter())[pred_type] += 1

    # 双跑翻转统计
    flips = [r for r in double_results if r["flip"] is not None]
    by_bucket: Counter = Counter(r["flip"]["bucket"] for r in flips)
    both_none = sum(1 for r in double_results
                    if all(j is None for j in r["runs"]))
    consistent = sum(
        1 for r in double_results
        if r["flip"] is None and any(j is not None for j in r["runs"])
    )
    comparable = total - both_none

    return {
        "total": total,
        "repeat": repeat,
        "run1_judgeable": judgeable,
        "run1_skipped": skipped,
        "gold_agree": gold_agree,
        "gold_agree_rate": round(gold_agree / judgeable, 4) if judgeable else None,
        "gold_mismatch": gold_mismatch,
        "gold_wrong_total": gold_wrong_total,
        "pred_wrong_total": pred_wrong_total,
        "error_type_counts_run1": dict(pred_type_counts),
        "gold_confusion": {g: dict(c) for g, c in confusion.items()},
        "double_run": {
            "enabled": repeat >= 2,
            "flips": len(flips),
            "flip_rate": round(len(flips) / comparable, 4) if comparable else None,
            "comparable_cases": comparable,
            "consistent": consistent,
            "both_unjudgeable": both_none,
            "by_bucket": dict(by_bucket),
        },
    }


# ---------------------------------------------------------------- 报告落盘
def render_diff_md(record: dict, flips: list[dict]) -> str:
    v = record["versions"]
    s = record["summary"]
    lines = []
    lines.append(f"# 双跑 diff 清单 {record['run_id']}")
    lines.append("")
    lines.append(f"- 运行时间：{record['run_at']}")
    lines.append(f"- 回归集：`{v['dataset']['path']}`（{s['total']} 条，sha256 `{v['dataset']['sha256'][:12]}`）")
    lines.append(f"- 提示词版本：`{v['prompt_version']}`；代码：`{v['code_version']['git_commit']}`"
                 f"{'（有未提交改动）' if v['code_version']['git_dirty'] else ''}")
    lines.append(f"- 模型：{v['model_version']['backend']}/{v['model_version']['model']}"
                 f"（temperature={v['model_version']['temperature']}, seed={v['model_version']['seed']}）")
    lines.append(f"- 标注口径版本：`{v['caliber_version']}`")
    lines.append("")
    dr = s["double_run"]
    lines.append(f"## 汇总：双跑翻转 {dr['flips']} 条 / 可比对 {dr['comparable_cases']} 条"
                 f"（翻转率 {dr['flip_rate'] if dr['flip_rate'] is not None else 'N/A'}）")
    if dr["by_bucket"]:
        lines.append("")
        for b, n in dr["by_bucket"].items():
            lines.append(f"- {BUCKET_LABELS.get(b, b)}：{n} 条")
    lines.append("")
    lines.append("> 自动分桶仅为建议初判，需人工打开原题与两次输出确认；"
                 "空白/算式短路用例不经过模型，双跑必然一致。")
    lines.append("")

    if not flips:
        lines.append("## 翻转明细")
        lines.append("")
        lines.append("双跑归类完全一致，无翻转 case。")
        return "\n".join(lines)

    lines.append("## 翻转明细（逐条打开核对）")
    lines.append("")
    for i, r in enumerate(flips, 1):
        f = r["flip"]
        lines.append(f"### {i}. 题{r['question_no'] or '-'} ｜ {f['bucket_label']}")
        lines.append("")
        lines.append(f"- 题干：{r['question_text']}")
        lines.append(f"- 学生答案：{r['student_answer']}")
        lines.append(f"- 建议归因：{f['reason']}")
        lines.append(f"- 建议动作：{f['suggestion']}")
        for tag, j in (("第一次", r["runs"][0]), ("第二次", r["runs"][1])):
            if j is None:
                lines.append(f"- {tag}：**None（无法判断/调用或解析失败）**")
            else:
                lines.append(
                    f"- {tag}：is_wrong={j.get('is_wrong')}，error_type=「{j.get('error_type','')}」，"
                    f"correct_answer=「{j.get('correct_answer','')}」，confidence={j.get('confidence')}"
                )
                if j.get("evidence"):
                    lines.append(f"  - evidence：{j.get('evidence')}")
        lines.append("")
    return "\n".join(lines)


def write_diff_files(out_dir: Path, record: dict, double_results: list[dict]) -> tuple[Path, Path]:
    flips = [r for r in double_results if r["flip"] is not None]
    payload = {
        "run_id": record["run_id"],
        "run_at": record["run_at"],
        "versions": record["versions"],
        "summary": record["summary"],
        "note": "自动分桶仅为建议初判，需人工打开原题与两次输出确认。",
        "flips": [
            {
                "question_no": r["question_no"],
                "question_text": r["question_text"],
                "student_answer": r["student_answer"],
                "knowledge_point": r["knowledge_point"],
                "run1": _json_safe_judge(r["runs"][0]),
                "run2": _json_safe_judge(r["runs"][1]) if len(r["runs"]) > 1 else None,
                "suspected_bucket": r["flip"]["bucket"],
                "sub": r["flip"].get("sub"),
                "bucket_label": r["flip"]["bucket_label"],
                "reason": r["flip"]["reason"],
                "suggestion": r["flip"]["suggestion"],
            }
            for r in flips
        ],
    }
    json_path = out_dir / f"diff_{record['run_id']}.json"
    md_path = out_dir / f"diff_{record['run_id']}.md"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(render_diff_md(record, flips))
    return json_path, md_path


def append_log(log_path: Path, record: dict) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- 主流程
def run_regression(dataset_path: Path, out_dir: Path, repeat: int = 2,
                   seed: int | None = 42, caliber_version: str = "unversioned",
                   judge_fn=None) -> dict:
    """跑一次完整回归：双跑 → 汇总 → 写 diff 文件 → 追加日志。返回本次记录。"""
    if judge_fn is None:
        judge_fn = lambda q, a, kp="", seed=None: extractor._judge_wrong(q, a, kp, seed=seed)

    items = load_dataset(dataset_path)
    if not items:
        raise SystemExit(f"标注集为空：{dataset_path}")

    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    run_at = datetime.now().astimezone().isoformat(timespec="seconds")

    versions = fingerprint_versions(dataset_path, caliber_version, seed)
    versions["regression_set_version"] = f"{short(versions['dataset']['sha256'])}-n{len(items)}"

    double_results = run_double_run(items, repeat, seed, judge_fn)
    summary = build_summary(items, double_results, repeat)

    record = {
        "run_id": run_id,
        "run_at": run_at,
        "tool": "eval_regression.py",
        "versions": versions,
        "summary": summary,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path, md_path = write_diff_files(out_dir, record, double_results)
    record["diff_file_json"] = str(json_path)
    record["diff_file_md"] = str(md_path)
    append_log(out_dir / LOG_NAME, record)
    return record


def print_console(record: dict, log_path: Path) -> None:
    v = record["versions"]
    s = record["summary"]
    dr = s["double_run"]
    print("=" * 60)
    print(f"回归完成 {record['run_id']}")
    print("=" * 60)
    print(f"回归集：{v['dataset']['path']}（{s['total']} 条，{v['regression_set_version']}）")
    print(f"提示词版本：{v['prompt_version']}  代码：{v['code_version']['git_commit']}"
          f"{'（dirty）' if v['code_version']['git_dirty'] else ''}")
    print(f"模型：{v['model_version']['backend']}/{v['model_version']['model']}"
          f"（temperature=0, seed={v['model_version']['seed']}）")
    print(f"标注口径版本：{v['caliber_version']}")
    print("-" * 60)
    rate = f"{s['gold_agree_rate'] * 100:.1f}%" if s["gold_agree_rate"] is not None else "N/A"
    print(f"gold 一致率（第一次运行）：{s['gold_agree']}/{s['run1_judgeable']} = {rate}"
          + (f"（{s['run1_skipped']} 条无法判断）" if s["run1_skipped"] else ""))
    print(f"第一次运行错因条数：{s['error_type_counts_run1']}  总错 {s['pred_wrong_total']} 条")
    if dr["enabled"]:
        fr = f"{dr['flip_rate'] * 100:.1f}%" if dr["flip_rate"] is not None else "N/A"
        print(f"双跑翻转：{dr['flips']}/{dr['comparable_cases']} = {fr}"
              f"（一致 {dr['consistent']}，双次均无法判断 {dr['both_unjudgeable']}）")
        if dr["by_bucket"]:
            for b, n in dr["by_bucket"].items():
                print(f"  - {BUCKET_LABELS.get(b, b)}：{n} 条")
    print("-" * 60)
    print(f"diff 清单：{record['diff_file_md']}")
    print(f"回归日志：{log_path}")
    print("=" * 60)


# ---------------------------------------------------------------- 自检（不调模型）
def _selftest() -> int:
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="eval_regression_selftest_"))
    ds = tmp / "eval_dataset.jsonl"
    rows = [
        {"question_no": "1", "question_text": "1+1", "student_answer": "2",
         "gold_is_wrong": False, "gold_error_type": ""},
        {"question_no": "2", "question_text": "3+5*2", "student_answer": "10",
         "gold_is_wrong": True, "gold_error_type": "计算错误"},
        {"question_no": "3", "question_text": "应用题A", "student_answer": "x",
         "gold_is_wrong": True, "gold_error_type": "概念不清"},
        {"question_no": "4", "question_text": "应用题B", "student_answer": "y",
         "gold_is_wrong": True, "gold_error_type": "审题失误"},
        {"question_no": "5", "question_text": "7-2", "student_answer": "9",
         "gold_is_wrong": True, "gold_error_type": "计算错误"},
    ]
    ds.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    def j(is_wrong, et, conf=80):
        return {"is_wrong": is_wrong, "error_type": et, "correct_answer": "",
                "solution": "", "evidence": "", "confidence": conf}

    # 按 (题干, 学生答案) 脚本化两次运行：1 稳定 / 2 标签边界 / 3 一次 None / 4 对错翻转 / 5 稳定
    scripted = {
        ("1+1", "2"): [j(False, ""), j(False, "")],
        ("3+5*2", "10"): [j(True, "计算错误"), j(True, "概念不清")],
        ("应用题A", "x"): [None, j(True, "概念不清")],
        ("应用题B", "y"): [j(False, ""), j(True, "审题失误")],
        ("7-2", "9"): [j(True, "计算错误"), j(True, "计算错误")],
    }
    calls: dict[tuple, int] = {}

    def fake_judge(q, a, kp="", seed=None):
        key = (q, a)
        idx = calls.get(key, 0)
        calls[key] = idx + 1
        return scripted[key][min(idx, 1)]

    orig = extractor._judge_wrong
    extractor._judge_wrong = fake_judge
    try:
        rec = run_regression(ds, tmp, repeat=2, seed=42,
                             caliber_version="selftest", judge_fn=fake_judge)
    finally:
        extractor._judge_wrong = orig

    dr = rec["summary"]["double_run"]
    assert dr["flips"] == 3, f"期望 3 条翻转，实际 {dr['flips']}"
    assert dr["by_bucket"].get("definition_boundary") == 2, dr["by_bucket"]
    assert dr["by_bucket"].get("parse_or_call_jitter") == 1, dr["by_bucket"]
    # 第一次运行：case2/case5 判错，case3 为 None 跳过，case4 第一次判对 → 2 条错
    assert rec["summary"]["pred_wrong_total"] == 2, rec["summary"]
    assert rec["summary"]["error_type_counts_run1"] == {"计算错误": 2}
    log_lines = (tmp / LOG_NAME).read_text(encoding="utf-8").strip().splitlines()
    assert len(log_lines) == 1, "日志应追加 1 行"
    logged = json.loads(log_lines[0])
    for field in ("run_at", "prompt_version", "model_version", "regression_set_version",
                  "caliber_version", "error_type_counts_run1"):
        assert field in logged["versions"] or field in logged["summary"] or field in logged, field
    assert (tmp / f"diff_{rec['run_id']}.json").exists()
    assert (tmp / f"diff_{rec['run_id']}.md").exists()
    print(f"✅ selftest 通过：3 条翻转（定义边界 2 / 解析抖动 1），日志与 diff 文件已落盘 {tmp}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="错因判题双跑 diff + 带版本回归日志")
    parser.add_argument("dataset", nargs="?", default=str(DEFAULT_DATASET),
                        help="标注集 jsonl 路径（默认 eval_dataset.jsonl）")
    parser.add_argument("--repeat", type=int, default=2, help="每条用例连跑次数（默认 2，设 1 关闭双跑）")
    parser.add_argument("--seed", type=int, default=42, help="透传给模型的 seed（默认 42；短路用例不受影响）")
    parser.add_argument("--no-seed", dest="seed", action="store_const", const=None,
                        help="不向模型请求体传 seed（个别 OpenAI 兼容服务商拒绝该字段时使用）")
    parser.add_argument("--caliber-version", default=os.environ.get("EVAL_CALIBER_VERSION", "unversioned"),
                        help="标注口径版本（错因定义/标注规则改动时显式升版，如 caliber-v1）")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="输出目录（默认 eval_runs/）")
    parser.add_argument("--selftest", action="store_true", help="不调模型，用假返回验证 diff 分桶与日志")
    args = parser.parse_args()

    if args.selftest:
        return _selftest()

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"标注集不存在：{dataset_path}", file=sys.stderr)
        return 1

    record = run_regression(
        dataset_path=dataset_path,
        out_dir=Path(args.out_dir),
        repeat=args.repeat,
        seed=args.seed,
        caliber_version=args.caliber_version,
    )
    print_console(record, Path(args.out_dir) / LOG_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
