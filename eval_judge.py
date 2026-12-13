"""错因判题标注集评测脚本。

用法：python eval_judge.py [标注集路径，默认 eval_dataset.jsonl]

读标注集（每行一个 JSON），逐条跑 extractor._judge_wrong，输出：
  1. 整体一致率（gold_is_wrong vs predict_is_wrong）
  2. 错因混淆矩阵（gold_error_type vs predict_error_type，只看双方都判错的题）
  3. 逐条错误明细（题号、gold、predict、question_text）

不接线上库、不调真实收费模型：本脚本直接跑本地 _judge_wrong，纯算式/空白会走
短路，其余（需要模型）在未配置模型时返回 None 视为「无法判断」，计入「未判」而非误判。
主要用于改提示词 / 换模型 / 调规则后，对同一批标注样本跑回归看一致率。

标注集格式（eval_dataset.jsonl，每行一个 JSON 对象）：
  {"question_text": "...", "student_answer": "...",
   "gold_is_wrong": true, "gold_error_type": "计算错误"}
"""
import json
import sys
from collections import Counter, defaultdict

import extractor


def _load(path: str) -> list[dict]:
    items = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            items.append(json.loads(line))
    return items


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "eval_dataset.jsonl"
    items = _load(path)
    if not items:
        print("标注集为空，请先填充 eval_dataset.jsonl")
        return 1

    total = 0
    agree = 0
    skipped = 0  # 模型不可用 / 解析失败 → 判 None，无法判断
    # 混淆矩阵：只统计「gold 判错 且 predict 判错」的题，看错因分类对不对
    matrix = defaultdict(Counter)
    gold_labels = set()
    pred_labels = set()
    details = []

    for it in items:
        total += 1
        q = it.get("question_text", "")
        a = it.get("student_answer", "")
        gold_wrong = bool(it.get("gold_is_wrong"))
        gold_type = it.get("gold_error_type", "")
        judge = extractor._judge_wrong(q, a)
        no = it.get("question_no", "")

        if judge is None:
            skipped += 1
            details.append({
                "no": no, "q": q, "gold_wrong": gold_wrong, "gold_type": gold_type,
                "pred_wrong": None, "pred_type": None, "note": "无法判断（模型不可用/解析失败）",
            })
            continue

        pred_wrong = bool(judge["is_wrong"])
        pred_type = judge.get("error_type", "")

        if pred_wrong == gold_wrong:
            agree += 1

        # 混淆矩阵只看「双方都判错」的题，比较错因分类是否一致
        if gold_wrong and pred_wrong:
            gold_labels.add(gold_type)
            pred_labels.add(pred_type)
            matrix[gold_type][pred_type] += 1

        if pred_wrong != gold_wrong or (gold_wrong and pred_wrong and pred_type != gold_type):
            details.append({
                "no": no, "q": q, "gold_wrong": gold_wrong, "gold_type": gold_type,
                "pred_wrong": pred_wrong, "pred_type": pred_type, "note": "",
            })

    print(f"标注集：{path}（{total} 条）")
    print(f"判对错一致率：{agree}/{total - skipped} 可判 = "
          f"{agree / (total - skipped) * 100:.1f}%"
          + (f"（{skipped} 条因模型不可用跳过）" if skipped else ""))
    print()

    # 混淆矩阵（错因分类）
    if matrix:
        labels = sorted(gold_labels | pred_labels)
        print("错因混淆矩阵（gold 行 × predict 列，只统计双方都判错的题）：")
        header = "gold\\predict".ljust(16) + "".join(f"{l:>12}" for l in labels) + "  合计"
        print(header)
        for g in labels:
            row = g.ljust(16)
            row_sum = 0
            for p in labels:
                c = matrix[g].get(p, 0)
                row_sum += c
                row += f"{c:>12}"
            print(row + f"{row_sum:>6}")
        print()
    else:
        print("没有双方都判错的题，无法生成混淆矩阵。\n")

    # 逐条错误明细
    if details:
        print(f"不一致明细（{len(details)} 条）：")
        for d in details:
            note = f"  [{d['note']}]" if d["note"] else ""
            print(f"  题{d['no'] or '-'} | gold: wrong={d['gold_wrong']},{d['gold_type']}"
                  f" | pred: wrong={d['pred_wrong']},{d['pred_type']}{note}")
            print(f"      {d['q'][:60]}")
    else:
        print("全部一致，无错误明细。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
