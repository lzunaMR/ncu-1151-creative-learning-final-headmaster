"""法規題 AI「簡答」的正確率：簡答有沒有寫出正確答案的關鍵詞（tests/regulation_answer_keys.json，改回答方式前寫好）。
需要 Ollama（LOCAL_MODEL 與嵌入模型）。

用法：
    python scripts/eval_reg_answer.py              # 開發集
    python scripts/eval_reg_answer.py --holdout    # 保留集（法規保留集之前已用過，只當參考）

流程和系統相同：法規檢索 → 摘錄條文原句（REGULATION_QUOTE）→ 模型只看原句寫簡答、看法、不確定。
「簡答錯」要人工再讀一次：關鍵詞比對只能抓到沒寫出答案，抓不到寫了答案又加上錯的話。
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
    r = httpx.post(f"{OLLAMA_URL}/api/chat", json={"model": MODEL, "messages": [{"role": "user", "content": prompt}],
                                                  "stream": False, "options": {"temperature": float(os.environ.get("VIEW_TEMPERATURE", "0"))}}, timeout=300)
    r.raise_for_status()
    return r.json()["message"]["content"]


def correct(text: str, key: dict) -> bool:
    if "all" in key:
        return all(w in text for w in key["all"])
    return any(w in text for w in key["any"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--final", action="store_true", help="全新的保留集 tests/regulation_final_holdout.jsonl（12/8 寫的，數字、天數、班級數題）")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    keys = json.load(open(ROOT / "tests" / "regulation_answer_keys.json", encoding="utf-8"))
    name = "regulation_final_holdout.jsonl" if args.final else ("regulation_holdout.jsonl" if args.holdout else "regulation_eval.jsonl")
    cases = [json.loads(l) for l in open(ROOT / "tests" / name, encoding="utf-8") if l.strip()]
    cases = [c for c in cases if c["label"] == "regulation"]
    ok = parsed = flagged = 0
    for c in cases:
        laws = [regulations.Source(id=a.id, text=f"{a.title}：{a.body}") for a, _ in regulations.search(c["question"], 3)]
        quotes = regulations.pick_quotes(c["question"], laws, generate, [])
        view = regulations.ai_view(c["question"], quotes, generate)
        if view is None:
            print(f"FORMAT  {c['id']}  {c['question']}\n        （模型輸出格式不對，系統只顯示原文）")
            continue
        parsed += 1
        hit = correct(view.answer, {"any": c["answer_any"]} if args.final else keys[c["id"]])
        ok += hit
        flagged += bool(view.bad_numbers)
        print(f"{'OK   ' if hit else 'WRONG'}  {c['id']}  {c['question']}\n        簡答：{view.answer}"
              f"\n        看法：{view.opinion}\n        不確定：{view.unsure or '（無）'}"
              + (f"\n        ⚠ 數字不在原句：{view.bad_numbers}" if view.bad_numbers else "")
              + f"\n        摘錄：{[q[:30] for _, q in quotes]}")
    print(f"\n簡答含正確答案 {ok}/{len(cases)}；格式正確 {parsed}/{len(cases)}；數字警告 {flagged} 題（模型 {MODEL}，"
          f"選句 {regulations.quote_method()}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
