"""現場重跑 evidence：Demo 時在介面上按「重跑」，當場證明每項建議的統計依據可以重現。

做法和助教驗收、scripts/check_evidence.py 相同：
    1. 重新讀一次成績檔（pd.read_csv，不用 analytics 的快取），
    2. eval(query)，
    3. 結果轉成 JSON 後，和回答裡的 evidence.result 逐字比對（json.dumps，key 排序）。

安全：只重跑這次啟動後系統自己產生過的查詢（analytics.ISSUED）。
analytics 執行查詢時清空了 __builtins__，但這不是安全的沙盒（例如 ().__class__ 可以一路找到任意函式），
所以這個 API 不執行使用者送來的任意字串。API 重啟後名單會清空，舊回答的查詢要重新提問才能重跑。
"""

from __future__ import annotations

import json
import time
from typing import Any

import pandas as pd

from . import analytics, course


def _dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def rerun(query: str, expected: Any) -> dict:
    source = analytics.ISSUED.get(query)
    if source is None:
        return {
            "allowed": False, "match": None, "result": None, "ms": None, "data": None,
            "message": "只能重跑本系統這次啟動後產生的查詢；API 重啟過的話，請重新提問一次。",
        }
    t0 = time.perf_counter()
    try:
        if source == "course":
            raw = eval(query, {"pd": pd}, course._frames())  # noqa: S307  名單上的查詢，見模組說明
            data = {"file": "data/course/python/", "rows": None}
        else:
            df = pd.read_csv(analytics.SCORES_CSV)  # 重新讀檔，和助教重跑的方式相同
            raw = eval(query, {"df": df, "pd": pd})  # noqa: S307  名單上的查詢，見模組說明
            data = {"file": analytics.SCORES_CSV.name, "rows": len(df)}
    except Exception as e:  # noqa: BLE001  重跑失敗照實回報
        return {
            "allowed": True, "match": False, "result": None, "ms": None, "data": None,
            "message": f"重跑時發生錯誤：{type(e).__name__}: {e}",
        }
    result = analytics.to_jsonable(raw)
    match = _dump(result) == _dump(expected)
    return {
        "allowed": True,
        "match": match,
        "result": result,
        "ms": round((time.perf_counter() - t0) * 1000, 1),
        "data": data,
        "message": "重跑結果與 evidence.result 完全相同" if match else "重跑結果與 evidence.result 不同",
    }
