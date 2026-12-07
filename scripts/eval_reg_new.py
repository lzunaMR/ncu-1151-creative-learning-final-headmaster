"""新收錄法規（個資法、教育基本法、國民教育法）的評估：有沒有觸發法規檢索、前 3 名有沒有命中應命中的條文。
需要 Ollama 的嵌入模型。資料在 tests/regulation_new_dev.jsonl、regulation_new_holdout.jsonl（修改觸發詞之前就 commit）。

用法（Docker 內，REGULATIONS_DIR 指向 repo 內資料）：
    python scripts/eval_reg_new.py              # 開發集
    python scripts/eval_reg_new.py --holdout    # 保留集（只在選定做法後跑一次）

指標：
    觸發：法規題要觸發（regulations.wanted）；not_in_data 的題目不該觸發，或觸發了也要在回答階段擋下（這裡只看觸發）。
    命中：regulations.search 前 3 名含任一個應命中條文。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app import regulations  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    name = "regulation_new_holdout.jsonl" if args.holdout else "regulation_new_dev.jsonl"
    cases = [json.loads(l) for l in open(ROOT / "tests" / name, encoding="utf-8") if l.strip()]
    trig = hit = n_reg = 0
    false_trig = n_out = 0
    for c in cases:
        fired = regulations.wanted(c["question"], "keyword")
        if c["label"] == "regulation":
            n_reg += 1
            trig += fired
            top = [a.id for a, _ in regulations.search(c["question"], 3)]
            ok = any(x in top for x in c["articles"])
            hit += ok
            print(f"{'OK  ' if ok else 'MISS'} 觸發={'是' if fired else '否'}  {c['id']}  {c['question']}\n       應命中 {c['articles']}；前 3 名 {top}")
        else:
            n_out += 1
            false_trig += fired
            print(f"{'誤觸發' if fired else '未觸發'}  {c['id']}  {c['question']}（資料沒有這類法規）")
    print(f"\n法規題 {n_reg}：觸發 {trig}、前 3 名命中 {hit}；資料沒有的題目 {n_out}：觸發 {false_trig}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
