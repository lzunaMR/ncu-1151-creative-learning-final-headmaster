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


# ---------------------------------------------------------------- 法規回答：逐字摘錄（不讓模型改寫條文）
# 3B 以下的模型整理條文時會講錯而且很肯定（65 分說成乙等、「可以另組調查小組」），見 docs/system-audit.md。
# 所以法規的回答只用條文原句：選出回答問題的句子，程式逐字比對原文後才放進回答。
# 選句的方法（REGULATION_QUOTE）：llm（模型挑句子、程式逐字驗證）、embed／embed2（向量相似度排序取前 1／2 句）、
# llm+embed／llm+embed2（模型挑不到時改用向量）；比較見 scripts/eval_reg_quote.py

QUOTE_PROMPT = """下面是幾條法規條文，每條前面有編號。請從條文中找出能直接回答問題的句子，逐字照抄，不要改寫、不要加字。
每行一句，格式是：編號｜照抄的句子。最多 2 行。如果沒有句子能回答，只輸出「無」。

條文：
{articles}

問題：{q}
"""
SENT_SPLIT_RE = re.compile(r"(?<=[。；])|\n")


def quote_method() -> str:
    return os.environ.get("REGULATION_QUOTE", "embed2").strip()  # 依 scripts/eval_reg_quote.py 選定


def _norm(s: str) -> str:
    return re.sub(r"[\s「」『』]", "", s)


LIST_ITEM_RE = re.compile(r"^([一二三四五六七八九十]+、|（[一二三四五六七八九十]+）)")


def sentences(law: Source) -> list[str]:
    """把條文切成句子。以「：」結尾的句子（例如「其等第與分數之轉換如下：」）和後面的列表項目合成一段，
    否則只會摘到「如下：」，答案卻在列表裡（開發集「65 分是什麼等第」）。"""
    body = law.text.split("：", 1)[1] if "：" in law.text else law.text
    out: list[str] = []
    for line in body.split("\n"):
        line = line.strip()
        if out and LIST_ITEM_RE.match(line) and (out[-1].endswith("：") or "\n" in out[-1]):
            out[-1] += "\n" + line  # 接在「如下：」或同一個列表的前一項後面
            continue
        out += [x.strip() for x in re.split(r"(?<=[。；])", line) if len(x.strip()) >= 6]
    return out


def quote_by_llm(message: str, laws: list[Source], generate_fn) -> tuple[list[tuple[str, str]], int]:
    """回傳（逐字比對通過的 (條文編號, 句子)，模型給了幾句）。"""
    text = generate_fn(QUOTE_PROMPT.format(articles="\n\n".join(f"{s.id}：{s.text}" for s in laws), q=message.strip()))
    by_id = {s.id: _norm(s.text) for s in laws}
    out, given = [], 0
    for line in text.splitlines():
        if "｜" not in line and "|" not in line:
            continue
        given += 1
        lid, sent = re.split(r"[｜|]", line, maxsplit=1)
        lid, sent = lid.strip(" -*[]【】"), sent.strip(" 「」\"'")
        if len(_norm(sent)) < 6:
            continue
        # 編號可能寫錯，所以在全部條文裡找；逐字（忽略空白與引號）出現才算
        hit = next((i for i, t in by_id.items() if _norm(sent) in t), None)
        if hit and (hit, sent) not in out:
            out.append((hit, sent))
    return out[:2], given


def quote_by_embedding(message: str, laws: list[Source], k: int = 1, hybrid: bool = False) -> list[tuple[str, str]]:
    """向量相似度排序條文的句子；hybrid 時再加上 BM25（字元二元組），以 RRF 合併。"""
    cands = [(s.id, sent) for s in laws for sent in sentences(s)]
    if not cands:
        return []
    query = expand(message)
    q = retrieval.embed([query], retrieval.EMBED_MODEL, kind="query")[0]
    vecs = retrieval.embed([c[1] for c in cands], retrieval.EMBED_MODEL)
    n = range(len(cands))
    dense = sorted(n, key=lambda i: -retrieval._dot(q, vecs[i]))
    if hybrid:
        bm = retrieval.BM25([retrieval.tokenize(c[1]) for c in cands]).scores(retrieval.tokenize(query))
        fused = retrieval.rrf([dense, sorted(n, key=lambda i: -bm[i])])
        dense = sorted(n, key=lambda i: (-fused[i], i))  # 同分時依原順序，排序固定
    return [cands[i] for i in dense[:k]]


def pick_quotes(message: str, laws: list[Source], generate_fn, trace: list[TraceStep], how: str | None = None) -> list[tuple[str, str]]:
    how = how or quote_method()
    quotes: list[tuple[str, str]] = []
    if how.startswith("llm"):
        try:
            quotes, given = quote_by_llm(message, laws, generate_fn)
            trace.append(TraceStep(step="regulation_quote", detail=f"模型摘錄 {given} 句，逐字比對原文通過 {len(quotes)} 句"
                                   + (f"（{', '.join(i for i, _ in quotes)}）" if quotes else "")))
        except Exception as e:  # noqa: BLE001
            trace.append(TraceStep(step="regulation_quote", detail=f"模型摘錄失敗（{type(e).__name__}）"))
    if not quotes and ("embed" in how or "hybrid" in how):
        try:
            quotes = quote_by_embedding(message, laws, k=2 if how.endswith("2") else 1, hybrid="hybrid" in how)
            trace.append(TraceStep(step="regulation_quote", detail=f"改用向量相似度挑出最相關的句子（{', '.join(i for i, _ in quotes)}）"))
        except retrieval.EmbedError as e:
            trace.append(TraceStep(step="regulation_quote", detail=f"向量挑句失敗：{e}"))
    return quotes


def article_label(law_id: str) -> str:
    a = load_articles().get(law_id)
    if not a:
        return law_id
    no = law_id.split("-", 2)[2]
    return f"《{a.law}》第 {no} 條"


def quote_answer(quotes: list[tuple[str, str]], laws: list[Source]) -> str:
    """對話式的法規回答：只用逐字摘錄的條文句子，不加入模型的改寫。"""
    if not quotes:
        top = laws[0]
        return ("我找到幾條可能相關的法規，但沒辦法確定哪一句直接回答您的問題，所以不幫您下結論。"
                f"最相關的是{article_label(top.id)}，原文如下：\n\n> " + top.text.split("：", 1)[-1].replace("\n", "  \n> ")
                + "\n\n其他條文請展開下方的 Sources 查看。")
    lines = []
    for i, (lid, sent) in enumerate(quotes):
        lead = "根據" if i == 0 else "另外，"
        quoted = sent.replace("\n", "  \n> ")  # 列表的每一行都要在引用區塊裡
        lines.append(f"{lead}{article_label(lid)}，規定是這樣寫的：\n\n> 「{quoted}」")
    lines.append("以上是條文的原文摘錄，完整條文可以展開下方的 Sources 查看。"
                 "條文怎麼套用到個別的人或事件，需要由學校相關委員會或主管機關依程序認定。")
    return "\n\n".join(lines)


# 問的是本校發生的事（這學期、某班、某年級…）時，答案在校務文件或成績，法規只是附帶
SCHOOL_EVENT_RE = re.compile(r"這學期|本學期|上學期|這學年|本學年|本校|我們學校|我們的|(?<!\d)[789]\d{2}\s*班|[七八九]年級|國[一二三]|(?<!\d)1\d{3}(?!\d)")


def rule_question(message: str, used_scores: bool) -> bool:
    """這題是不是在問「規定本身」：沒有用到成績、沒有提到本校的人事物、而且和法規比和校務文件更像。
    「這學期有老師請長假、找人代課嗎？」和法規比較像，但問的是本校的事（答案在 S1-2-1），所以不算。"""
    from .honesty import top_similarity as doc_similarity  # 避免循環匯入

    if used_scores or SCHOOL_EVENT_RE.search(message):
        return False
    try:
        return top_similarity(message) >= doc_similarity(message)
    except retrieval.EmbedError:
        return False
