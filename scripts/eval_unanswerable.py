"""比較「資料沒有的欄位」的判斷方式（只看規則，不需要模型）。

用法：
    python scripts/eval_unanswerable.py              # 開發集：比較方法、選定
    python scripts/eval_unanswerable.py --holdout    # 選定後才跑保留集（只跑一次）

方法（api/app/router.py，環境變數 UNANSWERABLE_RULES）：
    base       原本的關鍵字（第二版）
    category   依類別擴充關鍵字：身分與家庭狀況、教師屬性、課外生活
    structure  結構判斷：問「X 的學生／X 學生／X 子女／X 家庭」而 X 不是資料能分的組別（年級、班級、科目、學習扶助、成績高低…）
    category,structure  兩者合用

選擇規則（跑之前寫好）：
    1. 不可以拒答任何校長題（校長題 74 題、各保留集的校長題、法規題、範圍與知識題保留集的校長題）。
    2. 通過 1 的方法中，開發集應拒答的題目攔下最多者；平手選比較簡單的（category 比 structure 簡單，單一比合用簡單）。

修訂（看過開發集結果、跑保留集之前）：category 的詞直接取自開發集，開發集 10/10 是必然的，不代表能推廣到沒看過的說法；
structure 不靠詞表，開發集 8/10 才是它真實的表現。所以 category 與合用平手時，改選合用。
保留集會列出每一種方法的結果，供對照，但選定的是合用（category,structure）。
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from app import router  # noqa: E402
from eval_sets import last, principal_questions, rows  # noqa: E402

# 開發集：寫規則時參考。前兩題是第二份分流保留集漏掉、已經看過的題目
DEV_UNANSWERABLE = [
    "新住民子女的數學成績怎麼樣？",
    "有特殊需求的學生成績如何？",
    "上課專心的學生成績比較好嗎？",
    "老師的性別會影響學生成績嗎？",
    "放學後去安親班的學生表現如何？",
    "睡眠不足的學生成績差嗎？",
    "數學老師的學歷和成績有關嗎？",
    "單親家庭的學生英文平均幾分？",
    "參加校隊的學生成績會不會比較差？",
    "國籍不同的學生成績有差嗎？",
]
METHODS = ["base", "category", "structure", "category,structure"]


def must_answer() -> list[str]:
    """不可以拒答的校長題。"""
    qs = principal_questions()
    for f, labels in (("scope_holdout2.jsonl", ("principal", "principal_record")), ("scope_holdout.jsonl", ("principal",)),
                      ("knowledge_holdout.jsonl", ("principal",))):
        qs += [last(c) for c in rows(f) if c["label"] in labels]
    qs += [last(c) for f in ("regulation_eval.jsonl", "regulation_holdout.jsonl") for c in rows(f) if c["label"] == "regulation"]
    return list(dict.fromkeys(qs))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--methods", nargs="*", default=METHODS)
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    if args.holdout:
        hold = rows("unanswerable_holdout.jsonl")
        refuse = [c["question"] for c in hold if c["label"] == "unanswerable"]
        answer = [c["question"] for c in hold if c["label"] == "principal"]
        print(f"保留集：應拒答 {len(refuse)} 題，不可拒答 {len(answer)} 題\n")
    else:
        refuse = DEV_UNANSWERABLE
        answer = must_answer()
        print(f"開發集：應拒答 {len(refuse)} 題；不可拒答的校長題 {len(answer)} 題\n")

    print("| 方法 | 應拒答攔下 | 校長題誤拒 | 漏掉的 | 誤拒的 |\n| --- | --- | --- | --- | --- |")
    for m in args.methods:
        os.environ["UNANSWERABLE_RULES"] = m
        hit = [q for q in refuse if router.classify_rule(q) == "unanswerable"]
        wrong = [q for q in answer if router.classify_rule(q) == "unanswerable"]
        miss = [q for q in refuse if q not in hit]
        print(f"| {m} | {len(hit)}/{len(refuse)} | {len(wrong)}/{len(answer)} | {'；'.join(miss) or '—'} | {'；'.join(wrong) or '—'} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
