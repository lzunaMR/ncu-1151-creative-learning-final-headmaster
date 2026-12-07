"""法規回答的選句方法比較：摘錄的條文原句有沒有包含回答問題的關鍵句。需要 Ollama（LOCAL_MODEL 與嵌入模型）。

用法：
    python scripts/eval_reg_quote.py                 # 開發集：比較 llm／embed／llm+embed
    python scripts/eval_reg_quote.py --holdout       # 保留集（這份保留集在法規實驗時已經用過一次，只當參考）

關鍵句（每題答案所在的那一句的一段文字）寫在 tests/regulation_quote_keys.json，都已確認逐字出現在應命中條文裡。
摘錄的句子都經過程式逐字比對，不可能出現條文以外的文字；這裡比的是「挑的句子對不對」。

選擇規則（跑之前寫好）：開發集「摘錄含關鍵句」最多者；平手選不需要模型的（embed 類），再平手選摘錄句數少的（回答比較短）。
修訂（看過第一次 3 種方法的結果後、跑保留集前）：加入取前 2 句的 embed2、llm+embed2。
修訂（embed2 選定並跑過保留集後）：開發集「事假」題挑不到「每學年准給七日」，加入向量＋BM25 的 hybrid、hybrid2；這次的保留集結果不是乾淨成績。
修訂（系統檢查二，docs/system-review.md）：列表逐項切開的 item1、item2；開發集 item2 與 embed2 同分（14/16），依「平手選摘錄較短」改用 item2。
"""

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app import regulations  # noqa: E402

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("LOCAL_MODEL", "gemma2:2b")


def generate(prompt: str) -> str:
    r = httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": MODEL, "prompt": prompt, "stream": False,
                                                      "options": {"temperature": 0}}, timeout=300)
    r.raise_for_status()
    return r.json()["response"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--final", action="store_true", help="全新的保留集 tests/regulation_final_holdout.jsonl（關鍵句寫在題目裡）")
    ap.add_argument("--methods", nargs="*", default=["llm", "embed", "llm+embed", "embed2", "llm+embed2"])
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    keys = json.load(open(ROOT / "tests" / "regulation_quote_keys.json", encoding="utf-8"))
    name = "regulation_final_holdout.jsonl" if args.final else ("regulation_holdout.jsonl" if args.holdout else "regulation_eval.jsonl")
    cases = [json.loads(l) for l in open(ROOT / "tests" / name, encoding="utf-8") if l.strip()]
    cases = [c for c in cases if c["label"] == "regulation"]
    if args.final:
        keys = {c["id"]: c["quote_key"] for c in cases}
    print(f"{'保留集' if args.holdout or args.final else '開發集'} {len(cases)} 題（模型 {MODEL}）\n")
    laws_of = {}
    for c in cases:
        laws_of[c["id"]] = [regulations.Source(id=a.id, text=f"{a.title}：{a.body}") for a, _ in regulations.search(c["question"], 3)]
    print("| 方法 | 摘錄含關鍵句 | 沒有摘錄 | 摘錄了但不是關鍵句 |\n| --- | --- | --- | --- |")
    detail = {}
    for m in args.methods:
        hit, none, other = [], [], []
        for c in cases:
            quotes = regulations.pick_quotes(c["question"], laws_of[c["id"]], generate, [], how=m)
            k = keys[c["id"]]
            if any(k in s for _, s in quotes):
                hit.append(c["id"])
            elif not quotes:
                none.append(c["id"])
            else:
                other.append(c["id"])
            detail.setdefault(c["id"], {})[m] = quotes
        print(f"| {m} | {len(hit)}/{len(cases)} | {len(none)} | {len(other)}（{'、'.join(other) or '—'}） |")
    print()
    for cid, d in detail.items():
        print(f"== {cid} 關鍵句：{keys[cid]}")
        for m, q in d.items():
            print(f"   {m}: {[s[:40] for _, s in q] or '—'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
