"""法規檢索評估：比較檢索方法與「什麼時候查法規」的觸發方式。只做檢索，不生成；需要 Ollama 的 bge-m3。

用法：
    python scripts/eval_regulations.py                 # 開發集：比較所有方法，選定
    python scripts/eval_regulations.py --holdout       # 選定後才跑保留集（只跑一次）

選擇規則（跑實驗前寫在這裡）：
    檢索方法：開發集「前 3 名命中應命中條文」最多者；平手看第 1 名命中；再平手選比較簡單的（dense 比 hybrid 簡單、不加標題比加標題簡單）。
    觸發方式：校長題（不是問法規的）誤觸發率 ≤ 10% 的前提下，開發集法規題觸發率最高者；平手選 keyword（不用多算一次向量）。
    誤觸發只會把幾條法規附加在 sources 後面、讓 prompt 變長，不會擠掉校務文件，所以門檻定得比誤拒寬。
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from app import regulations  # noqa: E402
from eval_sets import principal_questions, rows  # noqa: E402

METHODS = ["dense", "dense+title", "hybrid", "hybrid+title"]
TRIGGERS = [("keyword", None)] + [("similarity", t) for t in (0.45, 0.50, 0.55, 0.60)] + [("either", 0.55)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--methods", nargs="*", default=METHODS)
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    cases = rows("regulation_holdout.jsonl" if args.holdout else "regulation_eval.jsonl")
    reg = [c for c in cases if c["label"] == "regulation"]
    print(f"{'保留集' if args.holdout else '開發集'}：法規題 {len(reg)} 題\n")

    print("## 檢索方法（應命中條文是否在前 1／3 名）")
    print("| 方法 | 第 1 名命中 | 前 3 名命中 | 沒命中的題目 |\n| --- | --- | --- | --- |")
    for m in args.methods:
        h1 = h3 = 0
        miss = []
        for c in reg:
            got = [a.id for a, _ in regulations.search(c["question"], 3, how=m)]
            h1 += got[0] in c["articles"]
            ok = bool(set(got) & set(c["articles"]))
            h3 += ok
            if not ok:
                miss.append(f"{c['id']}（{','.join(got)}）")
        print(f"| {m} | {h1}/{len(reg)} | {h3}/{len(reg)} | {'；'.join(miss) or '—'} |")

    principal = principal_questions()
    print(f"\n## 觸發方式（法規題要觸發；校長題 {len(principal)} 題不該觸發）")
    print("| 觸發 | 法規題觸發 | 校長題誤觸發 | 沒觸發的法規題 | 誤觸發的校長題（前 5） |\n| --- | --- | --- | --- | --- |")
    for how, th in TRIGGERS:
        if th is not None:
            regulations.SIM_TRIGGER = th
        name = how + (f" ≥{th}" if th is not None else "")
        hit = [c for c in reg if regulations.wanted(c["question"], how)]
        false = [q for q in principal if regulations.wanted(q, how)]
        miss = [c["id"] for c in reg if c not in hit]
        print(f"| {name} | {len(hit)}/{len(reg)} | {len(false)}/{len(principal)} | {','.join(miss) or '—'} | {'；'.join(false[:5]) or '—'} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
