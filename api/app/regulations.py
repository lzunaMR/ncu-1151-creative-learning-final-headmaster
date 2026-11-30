"""法規檢索：data/regulations/ 的全國法規條文（scripts/fetch_regulations.py 抓取）。

與校務文件分開建索引：校務文件的檢索完全不變，法規條文只「附加」在後面，
所以助教公開題與隱藏題檢查的 sources（S1-2-1 這類段落）不會被法規擠掉。

什麼時候查法規（REGULATION_TRIGGER），以及怎麼檢索（REGULATION_METHOD），
比較見 docs/regulations.md 與 scripts/eval_regulations.py。
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from . import retrieval
from .schemas import Source, TraceStep

REG_DIR = Path(os.environ.get("REGULATIONS_DIR", "/data/regulations"))
if not REG_DIR.exists():  # 不在 Docker 內時，改用 repo 內的資料
    REG_DIR = Path(__file__).resolve().parents[2] / "data" / "regulations"

ARTICLE_RE = re.compile(r"^### (R-[A-Z]+-[\d-]+) (.*?)\n\n(.*?)(?=\n### |\n## |\Z)", re.S | re.M)

# 法規類問題的線索詞（keyword 觸發）
LAW_RE = re.compile(
    r"法規|法律|依法|合法|違法|規定|規則|辦法|準則|條例|條文|第.{1,4}條"
    r"|通報|請假|事假|病假|婚假|產假|娩假|喪假|陪產|育嬰|留職停薪|代理教師|代課|聘任|續聘|甄選|教評會|教師評審"
    r"|霸凌|性別事件|性平|性騷擾|性侵|輔導教師|三級輔導|發展性輔導|介入性輔導|處遇性輔導"
    r"|等第|畢業|修業證明|補行評量|定期評量|平時評量|評量方式|兒少保護|虐待|保密"
)


# 口語 → 法規用語（依開發集的漏檢寫成；例如「段考請假沒考可以補考嗎」原文是「定期評量」「補行評量」）
SYNONYMS = {
    "定期評量": ("段考", "期中考", "期末考"),
    "補行評量": ("補考",),
    "平時評量": ("小考", "平時考"),
    "代理教師": ("代理老師", "代課老師"),
    "教師評審委員會": ("教評會",),
    "娩假": ("產假",),
    "未達及格之基準": ("不及格",),
    "專任輔導教師": ("輔導老師",),
}

# 問題提到的法規名稱。收錄的法規以檔案第一行的名稱為準，另外加上常見簡稱與舊名
NAME_RE = re.compile(r"《?([一-鿿]{2,16}?(?:施行細則|條例|準則|辦法|規則|要點|法(?![則律院官定令人])(?!規(?!定))))》?")  # 「法律」「法規」「法定」的法不是法規名稱的結尾（保留集 reg-holdout-13 發現的錯誤）
NOT_LAW = re.compile(r"(方法|什麼辦法|沒有?辦法|有辦法|想辦法|個辦法|做法|作法|看法|想法|說法|用法|寫法|算法|文法|語法|解法|教法|手法"
                     r"|合法|違法|守法|依法|立法|執法|療法|技法|筆法|加法|減法|乘法|除法)$")
LEAD_RE = re.compile(r"^.*(請問|問|依照|根據|按照|依|照|的|，|,|看|查)")  # 名稱前面的字：「請問國民教育法」→「國民教育法」
ALIASES = {
    "性平法": "GEEA", "兒少法": "CHILD", "兒少權法": "CHILD", "兒少權益保障法": "CHILD", "性工法": "GEW",
    "性別工作平等法": "GEW", "輔導法": "GUID", "霸凌防制準則": "BULLY", "學習評量辦法": "EVAL",
    "成績評量準則": "EVAL", "學生成績評量準則": "EVAL", "代理教師聘任辦法": "SUB", "請假規則": "LEAVE",
}


def expand(query: str) -> str:
    extra = [formal for formal, casual in SYNONYMS.items() if formal not in query and any(c in query for c in casual)]
    return query + (" " + " ".join(extra) if extra else "")


def collected_names() -> list[str]:
    return sorted({a.law for a in load_articles().values()})


def uncollected_laws(message: str) -> list[str]:
    """問題點名、但沒有收錄的法規（例如「教師法規定…」）。用名稱比對，不是列舉特定法規。"""
    names = collected_names()
    out = []
    for m in NAME_RE.finditer(message):
        if NOT_LAW.search(m.group(1)):
            continue
        name = LEAD_RE.sub("", m.group(1))
        if len(name) < 3 or name in ALIASES:
            continue
        if any(name in n or n in name for n in names):
            continue
        out.append(name)
    return list(dict.fromkeys(out))


def missing_reply(missing: list[str]) -> str:
    names = "、".join(f"《{n}》" for n in missing)
    return (f"目前收錄的法規沒有{names}，所以我不知道它的規定，也不會憑記憶回答。\n\n"
            f"目前收錄的法規（全國法規資料庫）：{'、'.join(collected_names())}。")


def enabled() -> bool:
    return os.environ.get("ENABLE_REGULATIONS", "1").strip() == "1"


@dataclass
class Article:
    id: str
    title: str  # 法規名＋條號
    body: str
    law: str


def load_articles(reg_dir: Path = REG_DIR) -> dict[str, Article]:
    out: dict[str, Article] = {}
    for f in sorted(reg_dir.glob("*.md")):
        s = f.read_text(encoding="utf-8")
        law = s.splitlines()[0].lstrip("# ").strip()
        for m in ARTICLE_RE.finditer(s):
            out[m.group(1)] = Article(m.group(1), m.group(2).strip(), m.group(3).strip(), law)
    return out


_cache: dict[str, tuple] = {}
_lock = threading.Lock()  # 兩個請求同時第一次查法規時，只建一次索引


def _index(method: str):
    """method：dense（只用向量）／hybrid（向量＋BM25，RRF）；title 版本在條文前加上法規名稱與條號。"""
    with _lock:
        return _build(method)


def _build(method: str):
    if method not in _cache:
        arts = load_articles()
        ids = list(arts)
        with_title = method.endswith("+title")
        texts = [f"{arts[i].title}\n{arts[i].body}" if with_title else arts[i].body for i in ids]
        # 分批嵌入：四百多條一次送，Ollama 的 runner 曾中斷連線（400，connection refused）；單條或小批都正常
        vecs = [v for i in range(0, len(texts), 32) for v in retrieval.embed(texts[i:i + 32], retrieval.EMBED_MODEL)]
        bm25 = retrieval.BM25([retrieval.tokenize(t) for t in texts])
        _cache[method] = (arts, ids, vecs, bm25)
    return _cache[method]


def method() -> str:
    return os.environ.get("REGULATION_METHOD", "hybrid").strip()


def search(query: str, k: int = 3, how: str | None = None) -> list[tuple[Article, float]]:
    """回傳 (條文, 與問題的向量相似度)，依檢索方法排序。"""
    how = how or method()
    arts, ids, vecs, bm25 = _index(how)
    query = expand(query)
    q = retrieval.embed([query], retrieval.EMBED_MODEL, kind="query")[0]
    sims = [retrieval._dot(q, v) for v in vecs]
    n = range(len(ids))
    dense = sorted(n, key=lambda i: -sims[i])
    if how.startswith("dense"):
        ranked = dense
    else:
        bm = bm25.scores(retrieval.tokenize(query))
        fused = retrieval.rrf([dense, sorted(n, key=lambda i: -bm[i])])
        ranked = sorted(n, key=lambda i: -fused[i])
    return [(arts[ids[i]], sims[i]) for i in ranked[:k]]


def top_similarity(query: str) -> float:
    arts, ids, vecs, _ = _index(method())
    q = retrieval.embed([query], retrieval.EMBED_MODEL, kind="query")[0]
    return max(retrieval._dot(q, v) for v in vecs)


def trigger() -> str:
    return os.environ.get("REGULATION_TRIGGER", "keyword").strip()


SIM_TRIGGER = float(os.environ.get("REGULATION_SIM", "0.55"))


def wanted(message: str, how: str | None = None) -> bool:
    """這題要不要查法規。keyword：有法規線索詞；similarity：與法規的最高相似度達門檻。"""
    how = how or trigger()
    if how == "keyword":
        return bool(LAW_RE.search(message))
    if how == "similarity":
        return top_similarity(message) >= SIM_TRIGGER
    return bool(LAW_RE.search(message)) or top_similarity(message) >= SIM_TRIGGER  # either


def warmup() -> None:
    """啟動時先建好法規索引（四百多條要嵌入，第一次查詢時才建會等上一分鐘以上）；失敗不擋啟動。"""
    if not enabled():
        return
    try:
        _index(method())
    except Exception as e:  # noqa: BLE001
        print(f"[regulations] 預建索引失敗，將於第一次查詢時重試：{e}")


def retrieve(message: str, trace: list[TraceStep], k: int = 3) -> list[Source]:
    if not enabled() or not wanted(message):
        return []
    try:
        hits = search(message, k)
    except retrieval.EmbedError as e:
        trace.append(TraceStep(step="regulation", detail=f"法規檢索失敗：{e}"))
        return []
    trace.append(TraceStep(step="regulation", detail=f"法規檢索（{method()}，觸發：{trigger()}）命中 {', '.join(a.id for a, _ in hits)}"))
    return [Source(id=a.id, text=f"{a.title}：{a.body}") for a, _ in hits]
