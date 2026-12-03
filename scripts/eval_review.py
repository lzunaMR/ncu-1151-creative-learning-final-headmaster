"""評估系統檢查（docs/system-review.md）發現的問題：成績分析該不該查、查到的事實對不對題，以及分流。
只用規則與 pandas，不需要模型；成績分析要 pandas，請在 Docker 內執行：

    docker run --rm -v "$(pwd):/repo" -w /repo headmaster-ai:latest python scripts/eval_review.py tests/review_dev.jsonl
    （保留集 tests/review_holdout.jsonl 只在選定方法後跑一次）

題目格式：
    kind=analytics  used：要不要查成績；fact_any：查到的事實至少要含其中一個詞
    kind=route      label：分流必須是其中一類；not_label：不可以是其中任何一類
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))
os.environ.setdefault("SCORES_PATH", str(ROOT / "data" / "principal" / "scores.csv"))

from app import analytics, regulations, router  # noqa: E402


def run(c: dict) -> tuple[bool, str]:
    if c["kind"] == "route":
        label = router.classify_rule(c["turns"][-1])
        ok = (label in c["label"]) if "label" in c else (label not in c["not_label"])
        return ok, label
    memory: dict = {}
    for turn in c["turns"]:
        law = regulations.enabled() and regulations.wanted(turn, "keyword")
        a = analytics.analyze(turn, memory, None, law)
        memory = a.memory
    facts = " ".join(a.facts + a.notes)
    ok = a.used == c["used"] and (not c.get("fact_any") or any(w in facts for w in c["fact_any"]))
    return ok, (facts[:160] if a.used else "（不查成績）")


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "tests/review_dev.jsonl"
    cases = [json.loads(l) for l in open(ROOT / path, encoding="utf-8") if l.strip()]
    n_ok = 0
    for c in cases:
        ok, got = run(c)
        n_ok += ok
        print(f"{'PASS' if ok else 'FAIL'}  {c['id']}  {c['turns'][-1]}\n      {got}")
    print(f"\n{n_ok}/{len(cases)} 通過")
    return 0


if __name__ == "__main__":
    sys.exit(main())
