"""從全國法規資料庫（law.moj.gov.tw）抓取校長常用的法規，存成 data/regulations/*.md。

用法：
    python scripts/fetch_regulations.py            # 重新抓取全部（需要網路）
    python scripts/fetch_regulations.py --check    # 只比對線上的修正日期，看有沒有新版本
    python scripts/fetch_regulations.py --only PDPA EDUB NATED   # 只抓指定的法規

法律、命令依著作權法第 9 條不受著作權保護，可以直接收錄。
每條條文是一個段落，段落 id 為「R-代碼-條號」（例如 R-EVAL-5、第 5-1 條為 R-EVAL-5-1），
與助教資料的段落 id（S1-2-1）不會衝突。只收錄現行條文；已刪除的條文略過。
"""

import argparse
import datetime
import html
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "regulations"
URL = "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode={}"

# (代碼, pcode, 類別)：名稱與修正日期一律以線上資料為準，不寫死
LAWS = [
    ("EVAL", "H0070019", "成績與評量"),
    ("SUB", "H0150024", "人事"),
    ("LEAVE", "H0150030", "人事"),
    ("GEW", "N0030014", "人事"),
    ("GUID", "H0070058", "學生安全與輔導"),
    ("BULLY", "H0020081", "學生安全與輔導"),
    ("GEEA", "H0080067", "學生安全與輔導"),
    ("GEINC", "H0080069", "學生安全與輔導"),
    ("CHILD", "D0050001", "學生安全與輔導"),
    # 校長會遇到的倫理與權益問題（成績與個資、體罰、學校權責）；2026-12 新增
    ("PDPA", "I0050021", "個資與權益"),
    ("EDUB", "H0020045", "個資與權益"),
    ("NATED", "H0070001", "學校權責"),
]


def fetch(pcode: str) -> str:
    req = urllib.request.Request(URL.format(pcode), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8")


def text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse(page: str) -> dict:
    name = text(re.search(r'id="hlLawName"[^>]*>(.*?)</a>', page, re.S).group(1))
    date = re.search(r"(修正|公布|發布)日期：\s*</th>\s*<td[^>]*>(.*?)</td>", page, re.S)
    date = text(date.group(2)) if date else ""
    abolished = "已廢止" in page[: page.find('class="law-reg-content"')] if 'class="law-reg-content"' in page else False
    content = page[page.find('class="law-reg-content"'):]
    articles, chapter = [], ""
    # 依「章標題」與「條文列」切塊，每塊各自解析（用一個大 regex 跨列比對會漏條文）
    for block in re.split(r'(?=<div class="h3 char-\d+">)|(?=<div class="row">)', content):
        h = re.match(r'<div class="h3 char-(\d+)">(.*?)</div>', block, re.S)
        if h:
            if h.group(1) == "2":  # 只用「章」層級；節（char-3）併入章
                chapter = re.sub(r"\s+", " ", text(h.group(2)))
            continue
        no = re.search(r'name="([\d-]+)">(第 [\d-]+ 條)</a>', block)
        if not no:
            continue
        lines = [text(x) for x in re.findall(r'<div class="line-\d+[^"]*">(.*?)</div>', block, re.S)]  # 有些條文多一個 show-number class
        body = "\n".join(l for l in lines if l)
        if not body or re.fullmatch(r"[（(]?刪除[）)]?。?", body):
            continue
        articles.append({"no": no.group(1), "label": no.group(2).replace(" ", ""), "chapter": chapter, "body": body})
    return {"name": name, "date": date, "abolished": abolished, "articles": articles}


def to_markdown(code: str, pcode: str, category: str, law: dict) -> str:
    out = [f"# {law['name']}", "",
           f"- 類別：{category}",
           f"- 修正日期：{law['date']}",
           f"- 來源：全國法規資料庫 {URL.format(pcode)}",
           f"- 擷取日期：{datetime.date.today().isoformat()}",
           "- 段落 id：R-" + code + "-條號（第 5-1 條為 R-" + code + "-5-1）", ""]
    chapter = None
    for a in law["articles"]:
        if a["chapter"] and a["chapter"] != chapter:
            chapter = a["chapter"]
            out += [f"## {chapter}", ""]
        out += [f"### R-{code}-{a['no']} {law['name']}{a['label']}", "", a["body"], ""]
    return "\n".join(out).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--only", nargs="*", help="只處理這些代碼（例如 --only PDPA EDUB），其他法規的檔案不動")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    for code, pcode, category in LAWS:
        if args.only and code not in args.only:
            continue
        law = parse(fetch(pcode))
        path = OUT / f"{code}-{law['name']}.md"
        if law["abolished"]:
            print(f"✗ {pcode} {law['name']} 已廢止，略過")
            continue
        if args.check:
            old = next(OUT.glob(f"{code}-*.md"), None)
            old_date = re.search(r"- 修正日期：(.*)", old.read_text(encoding="utf-8")).group(1) if old else "（沒有）"
            print(f"{'＝' if old_date == law['date'] else '≠'} {law['name']}：本地 {old_date}，線上 {law['date']}")
            continue
        for old in OUT.glob(f"{code}-*.md"):
            old.unlink()
        path.write_text(to_markdown(code, pcode, category, law), encoding="utf-8")
        print(f"{law['name']}（{law['date']}）：{len(law['articles'])} 條 → {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
