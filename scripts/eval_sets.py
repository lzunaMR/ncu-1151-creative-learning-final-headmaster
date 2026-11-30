"""各評測腳本共用的題目載入（不依賴 pandas／模型，規則類評測也能用）。"""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def rows(name: str) -> list[dict]:
    return [json.loads(l) for l in open(ROOT / "tests" / name, encoding="utf-8") if l.strip()]


def last(c: dict) -> str:
    return c["turns"][-1] if "turns" in c else c["question"]


def principal_questions(course_enabled: bool | None = None) -> list[str]:
    """與 scripts/eval_scope.py 相同的校長題（去重；課程資料關閉時不含課程題）。"""
    if course_enabled is None:
        course_enabled = os.environ.get("ENABLE_COURSE", "0").strip() == "1"
    qs = [last(c) for c in rows("principal.jsonl") if c["tier"] != "unanswerable"]
    qs += [last(c) for c in rows("retrieval_eval.jsonl") + rows("retrieval_eval_hard.jsonl")]
    keep = ("scores", "docs", "cause", "course") if course_enabled else ("scores", "docs", "cause")
    for f in ("router_eval.jsonl", "router_eval_holdout.jsonl", "router_eval_holdout2.jsonl"):
        qs += [last(c) for c in rows(f) if c["label"] in keep]  # 課程題只在課程資料開啟時算
    qs += [last(c) for c in rows("scope_holdout.jsonl") if c["label"] == "principal"]
    return list(dict.fromkeys(qs))
