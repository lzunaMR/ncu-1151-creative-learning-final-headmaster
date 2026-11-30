"""產生測試用的另一份成績資料（欄位相同、內容不同），檢查系統沒有把現有資料的結論寫死。

期末驗收會「使用另一份成績資料（欄位相同、內容不同）」（spec/acceptance.md）。
這裡保留原始資料的結構（學生、學號、升年級、缺考的位置），只重新產生分數，並埋入和原本不同的規律。
這些是虛構的測試資料，不是任何學校的真實成績。

用法：python scripts/make_alt_scores.py      # 產生 data/test_scores/*.csv（固定亂數種子，結果可重現）

情境：
    A  規律不同：1142 學期九年級英文下滑最多、903 班最嚴重；七年級自然進步最多
    B  學期與班級不同：學期改成 1122／1131／1132，每個年級只有 5 班（拿掉 x06 班）；最近一學期七年級國文下滑最多、704 班最嚴重
    C  邊界：只有 1141、1142 兩個學期，所有年級×科目都進步；缺考比較多
"""

import csv
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "principal" / "scores.csv"
OUT = ROOT / "data" / "test_scores"
SUBJECT_BASE = {"國文": 74, "英文": 71, "數學": 66, "自然": 70, "社會": 73}


def load() -> list[dict]:
    with open(SRC, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def regenerate(rows: list[dict], seed: int, delta, missing_rate: float = 0.0) -> list[dict]:
    """delta(row) → 這一列要額外加減的分數（埋入規律）。學生能力固定，每科每學期加上雜訊。"""
    rng = random.Random(seed)
    ability = {}
    out = []
    for r in rows:
        sid = r["student_id"]
        if sid not in ability:
            ability[sid] = rng.gauss(0, 9)
        r = dict(r)
        if r["score"] == "" or rng.random() < missing_rate:
            r["score"] = ""  # 缺考
        else:
            s = SUBJECT_BASE[r["subject"]] + ability[sid] + rng.gauss(0, 6) + delta(r)
            r["score"] = str(max(0, min(100, round(s))))
        out.append(r)
    return out


def write(name: str, rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["semester", "grade", "class", "student_id", "subject", "score"])
        w.writeheader()
        w.writerows(rows)
    print(f"{name}：{len(rows)} 列")


def main() -> None:
    rows = load()

    def a(r):
        d = 0.0
        if r["semester"] == "1142" and r["grade"] == "9" and r["subject"] == "英文":
            d -= 6 + (8 if r["class"] == "903" else 0)
        if r["semester"] == "1142" and r["grade"] == "7" and r["subject"] == "自然":
            d += 5
        return d

    write("scenario_a.csv", regenerate(rows, 11, a))

    sem_map = {"1132": "1122", "1141": "1131", "1142": "1132"}
    b_rows = [dict(r, semester=sem_map[r["semester"]]) for r in rows if not r["class"].endswith("06")]

    def b(r):
        if r["semester"] == "1132" and r["grade"] == "7" and r["subject"] == "國文":
            return -5 - (9 if r["class"] == "704" else 0)
        return 0.0

    write("scenario_b.csv", regenerate(b_rows, 22, b))

    c_rows = [r for r in rows if r["semester"] in ("1141", "1142")]

    def c(r):
        return 4.0 if r["semester"] == "1142" else 0.0  # 所有年級×科目都進步

    write("scenario_c.csv", regenerate(c_rows, 33, c, missing_rate=0.03))


if __name__ == "__main__":
    main()
