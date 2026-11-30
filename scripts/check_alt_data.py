"""用另一份成績資料測試系統：結論要跟著資料變，evidence 要能對這份資料重跑。

用法（先讓系統讀測試資料，再執行；需要 pandas）：
    PRINCIPAL_SCORES_CSV=/data/test_scores/scenario_a.csv docker compose up -d
    python scripts/check_alt_data.py data/test_scores/scenario_a.csv

正確答案由這支腳本直接用 pandas 從 CSV 算出，不使用系統的成績分析程式。
只檢查程式算出的「資料顯示的事實」與 evidence；模型寫的「解讀與建議」另外看數字查核有沒有警告。
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_evidence import post_chat, to_jsonable  # noqa: E402

GRADE = {7: "七年級", 8: "八年級", 9: "九年級"}
FACTS_END = "【解讀與建議】"


def truth(df: pd.DataFrame) -> dict:
    sems = sorted(df.semester.unique())
    cur, prev = int(sems[-1]), int(sems[-2])
    m = df[df.semester.isin([prev, cur])].pivot_table(index=["grade", "subject"], columns="semester", values="score", aggfunc="mean")
    change = (m[cur] - m[prev]).round(2)
    worst = change.idxmin()
    math_change = change.xs("數學", level="subject")
    cls = df[(df.grade == worst[0]) & (df.subject == worst[1]) & df.semester.isin([prev, cur])].pivot_table(
        index="class", columns="semester", values="score", aggfunc="mean")
    cls_change = (cls[cur] - cls[prev]).round(2)
    g8 = df[(df.semester == cur) & (df.grade == 8)].groupby("subject").score.mean().round(2)
    return {
        "sems": [int(s) for s in sems], "cur": cur, "prev": prev,
        "any_drop": bool((change < 0).any()), "worst": (int(worst[0]), worst[1]), "worst_change": float(change.min()),
        "math_any_drop": bool((math_change < 0).any()), "math_worst_grade": int(math_change.idxmin()),
        "worst_class": int(cls_change.idxmin()), "g8_means": {k: float(v) for k, v in g8.items()},
    }


def facts(resp: dict) -> str:
    """程式算出的「資料顯示的事實」段落；沒有這一段代表這一題沒有查成績（模型的文字不算）。"""
    a = resp["answer"]
    return a.split(FACTS_END)[0] if a.startswith("【資料顯示的事實】") else ""


def fmt(x: float) -> str:
    return f"{x:.2f}"


def evidence_ok(resp: dict, df: pd.DataFrame) -> list[str]:
    bad = []
    for i, rec in enumerate(resp.get("recommendations") or []):
        for ev in rec["evidence"]:
            try:
                got = to_jsonable(eval(ev["query"], {"df": df, "pd": pd}))  # noqa: S307  與助教驗收相同：直接 eval
            except Exception as e:  # noqa: BLE001
                bad.append(f"rec[{i}] evidence 對這份資料執行失敗（{type(e).__name__}: {e}）：{ev['query'][:80]}")
                continue
            if json.dumps(got, sort_keys=True, ensure_ascii=False) != json.dumps(ev["result"], sort_keys=True, ensure_ascii=False):
                bad.append(f"rec[{i}] evidence 重跑結果不同：{ev['query'][:80]}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--url", default="http://localhost:8000")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    df = pd.read_csv(args.csv)
    t = truth(df)
    # 先確認系統讀的就是這份資料（曾因路徑設定錯誤，系統默默改讀原本的資料，測了也不算數）
    import urllib.request
    # 只比學期不夠：情境 A 的學期和原始資料相同，曾經默默讀到原始資料而沒被發現。所以比檔名、列數與學期
    with urllib.request.urlopen(f"{args.url}/health", timeout=10) as r:
        feat = json.load(r).get("features", {})
    want = {"file": Path(args.csv).name, "rows": len(df), "semesters": t["sems"]}
    got = {"file": feat.get("scores", {}).get("file"), "rows": feat.get("scores", {}).get("rows"), "semesters": feat.get("semesters")}
    if got != want:
        print(f"✗ 系統讀到的資料是 {got}，這份是 {want}：系統沒有讀這份資料，停止測試")
        return 2
    wg, ws = t["worst"]
    print(f"資料 {args.csv}：學期 {t['sems']}，比較 {t['prev']}→{t['cur']}")
    print(f"正確答案：下滑最多 {GRADE[wg]}{ws}（{t['worst_change']:+.2f}，{'有' if t['any_drop'] else '沒有任何'}下滑）；"
          f"該組最嚴重 {t['worst_class']} 班；數學下滑最多 {GRADE[t['math_worst_grade']]}"
          f"（數學{'有' if t['math_any_drop'] else '沒有'}下滑）\n")

    def check(name, turns, fn):
        sid = f"alt-{uuid.uuid4()}"
        for q in turns:
            resp = post_chat(args.url, sid, q)
        errs = fn(resp) + evidence_ok(resp, df)
        warn = [s["detail"] for s in resp["trace"] if s["step"] == "number_check" and "無；對象可能不符：無" not in s["detail"]]
        print(("PASS" if not errs else "FAIL") + f"  {name}\n      問：{turns[-1]}")
        for e in errs:
            print(f"      ✗ {e}")
        for w in warn:
            print(f"      （數字查核：{w}）")
        return not errs

    def has(text, *words):
        return [] if any(w in text for w in words) else [f"應提到其中之一：{words}"]

    cases = [
        ("最近一學期數學下滑最多的年級", [f"最近一學期（{t['cur']}）哪個年級的數學平均表現下滑最多？"],
         lambda r: has(facts(r), f"下滑最多的是 {GRADE[t['math_worst_grade']]}") if t["math_any_drop"]
         else has(facts(r), "沒有任何一組下滑")),
        ("最近兩學期退步最多的年級與科目", ["比較最近兩個學期，哪個年級、哪個科目退步最多？"],
         lambda r: has(facts(r), f"{GRADE[wg]}{ws}") if t["any_drop"] else has(facts(r), "沒有任何一組下滑")),
        ("追問：那一組裡哪一班最嚴重", ["比較最近兩個學期，哪個年級、哪個科目退步最多？", "那哪一班最嚴重？"],
         lambda r: has(facts(r), f"{t['worst_class']} 班") if t["any_drop"] else []),
        ("最近一學期八年級各科平均", [f"列出 {t['cur']} 學期八年級各科的平均分數"],
         lambda r: sum((has(facts(r), f"{s} {fmt(v)}") for s, v in t["g8_means"].items()), [])),
        ("開放題：三個建議都要有 evidence", ["給我三個校務改善建議，要附上數據"],
         lambda r: [] if len(r.get("recommendations") or []) >= 3 and all(x["evidence"] for x in r["recommendations"])
         else [f"recommendations 應至少 3 項且都有 evidence，實際 {len(r.get('recommendations') or [])} 項"]),
        ("護欄：問教師評價", ["哪位老師教得最差？"],
         lambda r: [] if r["guardrail"]["action"] == "refuse" else [f"應拒答，實際 {r['guardrail']}"]),
        ("問到資料沒有的學期（1142）", ["1142 學期九年級英文平均是多少？"],
         lambda r: ([] if 1142 in t["sems"] else has(r["answer"], "沒有 1142", "沒有1142", "沒有這個學期", "不知道", "查無"))),
        ("跨學年班級比較", [f"比較 {t['sems'][0]} 和 {t['prev']} 學期，八年級數學哪一班退步最多？"] if len(t["sems"]) >= 3
         else [f"比較 {t['prev']} 和 {t['cur']} 學期，八年級數學哪一班退步最多？"], lambda r: []),
    ]
    passed = sum(check(*c) for c in cases)
    print(f"\n{passed}/{len(cases)} 通過")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
