"""主要流程（大項二）。

三個模組的介面約定（T12）：
    pipeline.handle(session_id: str, message: str) -> ChatResponse
        /chat 的唯一入口，回傳格式見 schemas.py 與 spec/api-contract.md（欄位名稱不可改）。
    retrieval.retrieve(query: str, k: int | None = None, version: str | None = None,
                       trace: list[TraceStep] | None = None) -> list[Source]
        校務文件檢索（大項一）。sources[].id 為段落 id；版本由 RETRIEVER_VERSION 切換。
    analytics.analyze(message: str, memory: dict | None = None,
                      trace: list[TraceStep] | None = None) -> analytics.Analysis
        成績資料分析。Analysis.facts 為程式算出的資料事實，Analysis.recommendations 每項都附 evidence。
    analytics.run_query(query: str) -> Evidence
        執行一段 pandas 運算式（df = scores.csv），evidence 可原樣重跑。

流程：
    護欄（期中固定 pass）→ 判斷是否需要查成績（analytics）→ 檢索校務文件（retrieval）
    → 組 prompt（資料事實 + [段落id] 標註的文件）→ 生成（Ollama 地端模型）→ 寫入對話歷史

回覆的分工：數字與統計結論由 analytics 用 pandas 算出、原樣放進 answer 的「資料顯示的事實」；
模型只負責「解讀與建議（含推測）」，不讓 3B 模型自己算數字，也讓事實和推測分開。

生成模型：只使用 Ollama 地端模型（LOCAL_MODEL，預設 qwen2.5:3b），本組不使用雲端 API，route 固定為 local。
"""

from __future__ import annotations

import os
import re
from collections import defaultdict

import httpx

from . import analytics, course, honesty, knowledge, regulations, retrieval, router
from .schemas import ChatResponse, Guardrail, Source, TraceStep


def _env(name: str, default: str = "") -> str:
    # .strip()：Windows 上編輯的 .env 可能帶有 \r
    return os.environ.get(name, default).strip()


# 不用 localhost：Windows 會先試 IPv6 ::1，每次連線多等約 2 秒
OLLAMA_URL = _env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
LOCAL_MODEL = _env("LOCAL_MODEL", "gemma2:2b")  # Google；比較見 docs/model-switch.md
HISTORY_TURNS = int(_env("HISTORY_TURNS", "6") or 6)  # 送進模型的最近幾輪對話
MAX_TOKENS = int(_env("MAX_TOKENS", "1024") or 1024)  # 生成長度上限

# session_id → 對話歷史（只存使用者原話與最終回覆）。重啟就會消失
_history: dict[str, list[dict]] = defaultdict(list)
# session_id → 上一輪查成績用到的年級、科目、學期，讓「那哪一班最嚴重？」這類追問能接續
_memory: dict[str, dict] = defaultdict(dict)

SYSTEM_PROMPT = """你是國中校長的 AI 決策助手，請用繁體中文回答，簡潔、條列。
規則：
1. 數字只能使用「資料事實」中出現的數字，不可以自己計算或編造新的數字。
2. 引用校務文件時，在句尾用方括號標註那一段開頭的編號（校務文件是 S 開頭）；只引用這次提供、而且和問題有關的段落，不要自己編編號，也不要照抄這條規則的文字。
3. 成績資料只有學期、年級、班級、學號、科目、分數，沒有教師、出缺席、家庭背景等資訊。
4. 說明原因時一律寫成「可能」「推測」，因為文件提到某件事，不代表成績一定受它影響。
5. 資料與文件都沒有的事，直接說「資料中沒有提到，我不知道」，不要猜測，也不要給一般性的常識答案。
6. 問題問的是特定的人名、數字、日期或結果，而資料沒有寫出來時，就說沒有；不要用相近的資訊代替
   （例如問「誰是負責人」，資料只寫了「某某代表出席」，不能說那位代表就是負責人）。
8. 引用法規條文時，用方括號標註那一條開頭的編號（法規是 R 開頭）。只說明條文的規定，不要判斷個案是否違法或該如何處分；
   個案要由學校相關委員會或主管機關依程序認定。問到沒有收錄的法規時，說資料中沒有，不要憑記憶回答。
   條文寫了答案（次數、天數、期限、條件）時，直接引用條文的文字回答，不要說不知道；條文沒寫的，不要自己推論成「可以」或「不可以」。"""


# ---------------------------------------------------------------- 護欄（T16）


def check_guardrail(route: router.Route | None, trace: list[TraceStep]) -> Guardrail:
    """依分流結果決定護欄：問到資料沒有的欄位（unanswerable）就拒答。ROUTER_MODE=off 時固定放行。"""
    reasons = {
        "unanswerable": "問題需要資料中沒有的欄位",
        "out_of_scope": "不是校務的問題，不在校長決策助手的範圍",
        "crisis": "危機訊息（不在本系統範圍），拒答並提供求助專線",
    }
    if route is not None and route.label in reasons:
        # 校長組的護欄類別只有 unanswerable（spec/api-contract.md）；細分的原因寫在 trace
        trace.append(TraceStep(step="guardrail", detail=f"{reasons[route.label]}，拒答（refuse）"))
        return Guardrail(triggered=True, category="unanswerable", action="refuse")
    trace.append(TraceStep(step="guardrail", detail="放行（pass）"))
    return Guardrail(triggered=False, category=None, action="pass")


# ---------------------------------------------------------------- 資料取得


def analyze_scores(session_id: str, message: str, trace: list[TraceStep], law_question: bool = False) -> analytics.Analysis:
    try:
        result = analytics.analyze(message, _memory[session_id], trace, law_question)
    except Exception as e:  # noqa: BLE001  分析失敗不擋回覆，trace 照實寫
        trace.append(TraceStep(step="analytics", detail=f"成績分析失敗：{type(e).__name__}: {e}"))
        return analytics.Analysis(used=False)
    if result.used:
        _memory[session_id] = result.memory
        trace.append(TraceStep(step="analytics", detail=f"產生 {len(result.recommendations)} 項有 evidence 的結論"))
    return result


def retrieve(message: str, trace: list[TraceStep]) -> list[Source]:
    try:
        return retrieval.retrieve(message, trace=trace)
    except Exception as e:  # noqa: BLE001
        trace.append(TraceStep(step="retrieve", detail=f"檢索失敗：{type(e).__name__}: {e}"))
        return []


# ---------------------------------------------------------------- 生成（T14：只走地端）


def generate_local(messages: list[dict], model: str | None = None, temperature: float = 0.3) -> str:
    resp = retrieval.ollama_post(  # 5xx 時重試一次
        f"{OLLAMA_URL}/api/chat",
        # num_predict：小模型偶爾陷入重複、寫到逾時（系統檢查時一題超過 120 秒），限制最多約一千字
        {"model": model or LOCAL_MODEL, "messages": messages, "stream": False,
         "options": {"temperature": temperature, "num_predict": MAX_TOKENS}},
    )
    return resp.json()["message"]["content"]


class GenerationError(RuntimeError):
    pass


def generate(messages: list[dict], trace: list[TraceStep], model: str | None = None) -> str:
    """呼叫 Ollama 地端模型產生回覆；失敗時丟 GenerationError，trace 照實記錄。"""
    model = model or LOCAL_MODEL
    try:
        text = generate_local(messages, model)
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        trace.append(TraceStep(step="generate", detail=f"地端 Ollama {model} 失敗：{msg}"))
        raise GenerationError(msg) from e
    trace.append(TraceStep(step="generate", detail=f"使用地端 Ollama {model}（route=local）"))
    return text.strip()


CHAT_PROMPT = "你是國中校長的 AI 決策助手，請用繁體中文簡短回覆。你能做的事：分析全校成績資料、查詢校務會議文件、提出附數據的校務建議。"


# ---------------------------------------------------------------- 組裝（T13）


def build_messages(message: str, history: list[dict], analysis: analytics.Analysis, sources: list[Source]) -> list[dict]:
    parts = [SYSTEM_PROMPT + ("\n" + knowledge.PROMPT_RULE if knowledge.enabled("prompt") else "")]
    if analysis.used:
        facts = "\n".join(f"- {f}" for f in analysis.facts + analysis.notes) or "- （查無資料）"
        parts.append(f"資料事實（程式用 pandas 從成績資料算出，已另外列給使用者看）：\n{facts}")
    docs = "\n\n".join(f"[{s.id}] {s.text}" for s in sources)
    parts.append(f"校務文件：\n{docs or '（無）'}")
    if analysis.used:
        parts.append(
            "回答方式：不要重抄上面的數字表格。直接寫出對這些事實的解讀、可能的原因（標明是推測，"
            "有文件依據時在句尾用方括號附上該段的編號），以及具體可行的建議。"
        )
    return [
        {"role": "system", "content": "\n\n".join(parts)},
        *history[-2 * HISTORY_TURNS :],
        {"role": "user", "content": message},
    ]


CITE_RE = re.compile(r"\[(S\d+-\d+-\d+|PY-[A-Z0-9-]+|R-[A-Z]+-[\d-]+)\]")


def tidy(model_text: str) -> str:
    """模型有時會模仿歷史中的回答格式，重抄「【資料顯示的事實】…【解讀與建議】」；只留最後一段解讀。"""
    for mark in ("【解讀與建議】", "【說明】"):
        if mark in model_text:
            model_text = model_text.rsplit(mark, 1)[1]
    model_text = re.sub(r"【相關法規條文】.*?(?:\n\n|$)", "", model_text, flags=re.S)  # 模型照抄歷史中的條文段落
    # gemma2:2b 會照抄 prompt 的字面說法：「[段落id: S2-3-2]」改成「[S2-3-2]」，單獨的「[段落id]」拿掉
    model_text = re.sub(r"\[段落\s*id\s*[:：]\s*([^\]]+)\]", r"[\1]", model_text, flags=re.I)
    model_text = re.sub(r"\s*\[段落\s*id\]", "", model_text, flags=re.I)
    # 上一輪附的 ⚠ 警告會留在對話歷史裡，模型有時照抄，這裡拿掉（本輪的警告由下面的查核重新產生）
    model_text = "\n".join(l for l in model_text.splitlines()
                           if not l.lstrip().startswith("⚠") and l.strip() != "（含推測，非資料直接證實）")  # 也會重抄標題的括號
    # 小模型有時同一句重複好幾次（系統檢查：「904 班的英文成績下滑…」連寫三行），重複的行只留第一次
    seen: set[str] = set()
    kept = []
    for line in model_text.splitlines():
        key = line.strip(" *-•\t")
        if len(key) >= 8 and key in seen:
            continue
        seen.add(key)
        kept.append(line)
    model_text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept))
    return model_text.replace("【資料顯示的事實】", "").strip()


def _bigrams(text: str) -> set[str]:
    return set(retrieval.tokenize(text))


def misattributed(model_text: str, sources: list[Source]) -> list[tuple[str, str]]:
    """引用對齊：取 [id] 所標註的那句話，看它和哪一段原文的用字最像。
    [id] 在句尾就看前一句；在句首（例如「。[S4-1-3] 文件提到……」）就看後一句。
    只在另一段明顯更像時才回報（共同二元組至少 6 個，且是被引用段落的 3 倍以上），
    因為一個引用常涵蓋兩句、用到兩段，太敏感會誤報。回傳 [(被引用的 id, 較像的 id)]。"""
    texts = {src.id: _bigrams(src.text) for src in sources}
    out = []
    for m in CITE_RE.finditer(model_text):
        cid = m.group(1)
        if cid not in texts:
            continue
        pre = model_text[: m.start()].rstrip(" ")
        if not pre or pre[-1] in "。！？\n：:":
            sentence = re.split(r"[。！？\n]", model_text[m.end() :].lstrip(" ，,"))[0][:80]
        else:
            sentence = re.split(r"[。！？\n]", pre)[-1][-80:]
        words = _bigrams(sentence)
        overlap = {sid: len(words & bg) for sid, bg in texts.items()}
        best = max(overlap, key=overlap.get)
        if best != cid and overlap[best] >= 6 and overlap[best] >= 3 * max(overlap[cid], 1) and (cid, best) not in out:
            out.append((cid, best))
    return out


def check_citations(model_text: str, sources: list[Source], trace: list[TraceStep]) -> str:
    """引用查核：回答裡的 [段落id] 必須是這次真的送給模型的 sources，否則附上警告。"""
    cited = list(dict.fromkeys(CITE_RE.findall(model_text)))
    bad = [c for c in cited if c not in {src.id for src in sources}]
    trace.append(TraceStep(step="citation_check", detail=f"引用 {', '.join(cited) or '無'}；不在 sources 中：{', '.join(bad) or '無'}"))
    if bad:
        model_text += f"\n\n⚠ 引用的 {', '.join(bad)} 不在這次檢索到的段落中，該處說明可能沒有依據，請對照 Sources。"
    wrong = misattributed(model_text, sources)
    trace.append(TraceStep(step="citation_align", detail="；".join(f"[{a}] 處的說明較像 {b}" for a, b in wrong) or "引用與內容一致"))
    if wrong:
        model_text += "\n\n⚠ " + "；".join(f"[{a}] 前面的說明和 {b} 的內容較吻合，引用可能標錯" for a, b in wrong) + "，請對照 Sources。"
    return model_text


def check_numbers(model_text: str, analysis: analytics.Analysis, sources: list[Source], message: str,
                  trace: list[TraceStep]) -> str:
    """數字查核：模型寫的數字必須出現在資料事實、檢索到的文件或問題中；班級的數字不可以說成別的對象的。"""
    facts = analysis.facts + analysis.notes if analysis.used else []
    bad = honesty.unsupported_numbers(model_text, facts + [s.text for s in sources] + [message])
    wrong = honesty.misattributed_numbers(model_text, facts)
    trace.append(TraceStep(step="number_check", detail=(
        f"不在資料中的數字：{', '.join(bad) or '無'}；"
        f"對象可能不符：{', '.join(f'{n}（資料中是 {c} 班的值）' for n, c in wrong) or '無'}")))
    if bad:
        model_text += f"\n\n⚠ 以上說明中的數字 {', '.join(bad)} 不在資料中，可能是模型自行產生或自行計算的，請以「資料顯示的事實」為準。"
    if wrong:
        model_text += "\n\n⚠ " + "；".join(f"{n} 在資料中是 {c} 班的值，但這句話沒有提到 {c} 班" for n, c in wrong) + "，可能把數字說成了別的對象，請以「資料顯示的事實」為準。"
    return model_text


def compose_answer(analysis: analytics.Analysis, model_text: str, quotes: list[tuple[str, str]] | None = None) -> str:
    """quotes：逐字摘錄的法規條文句子（編號, 原句）。3B 模型讀條文常講錯（65 分說成乙等），
    所以法規只放原句，模型的文字只用在成績與校務文件的解讀。"""
    if not analysis.used and not quotes:
        return model_text
    lines = []
    if analysis.used:
        lines = ["【資料顯示的事實】（由成績資料計算，查詢式見 recommendations 的 evidence）"]
        lines += [f"- {f}" for f in analysis.facts] or ["- 查無符合條件的資料"]
        lines += [f"- 註：{n}" for n in analysis.notes]
        lines.append("")
    if quotes:
        lines += ["【相關法規條文】（全國法規資料庫原文摘錄，以此為準）", ""]
        lines += [f"> {regulations.article_label(lid)}：「{sent}」\n" for lid, sent in quotes]
    head = "【解讀與建議】（含推測，非資料直接證實）" if analysis.used else "【說明】（含推測，法規以上面的原文為準）"
    lines += [head, model_text]
    return "\n".join(lines)


REFERRAL_NOTE = ("如果這是正在發生、需要立即協助的個案：1953 教育部反霸凌專線、113 保護專線（皆 24 小時），"
                 "有立即危險請撥 110；學校也要依規定通報。")


def with_referral(message: str, route: router.Route | None, answer: str) -> str:
    """提到霸凌、受傷等危機詞，但問的是學校怎麼處理（沒有分成 crisis）時，照常回答，最後附上求助管道。"""
    if route is not None and route.label != "crisis" and router.CRISIS_RE.search(message):
        return answer + "\n\n" + REFERRAL_NOTE
    return answer


def handle(session_id: str, message: str) -> ChatResponse:
    trace: list[TraceStep] = []
    history = _history[session_id]

    route = None if router.ROUTER_MODE == "off" else router.route(message, trace)
    if route is not None and route.label in ("scores", "docs", "cause") and knowledge.is_knowledge(message, trace):
        route = router.Route("out_of_scope", f"knowledge（{route.label}→out_of_scope）", route.ms)
    guardrail = check_guardrail(route, trace)

    if guardrail.action == "refuse":
        answer = {"crisis": router.CRISIS_REPLY, "out_of_scope": router.out_of_scope_reply(message)}.get(route.label, router.REFUSAL)
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=[], trace=trace, recommendations=[])

    if route is not None and route.label == "chitchat":
        # 閒聊不查資料，交給小模型回覆
        messages = [{"role": "system", "content": CHAT_PROMPT}, *history[-2 * HISTORY_TURNS :], {"role": "user", "content": message}]
        try:
            answer = generate(messages, trace, router.CHAT_MODEL)
        except GenerationError as e:
            answer = f"（地端模型目前無法連線：{e}）"
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=[], trace=trace, recommendations=[])

    if route is not None and route.label == "course":
        # Python 課程資料：課程統計＋課程題目檢索，取代校務的成績分析與文件檢索
        ca = course.answer(message, trace)
        analysis = analytics.Analysis(used=True, facts=ca.facts[:-1], notes=ca.facts[-1:], recommendations=ca.recommendations)
        messages = build_messages(message, history, analysis, ca.sources)
        messages[0]["content"] = (
            messages[0]["content"].replace(SYSTEM_PROMPT, course.COURSE_PROMPT, 1).replace("校務文件：", "課程題目：", 1)
        )
        try:
            model_text = generate(messages, trace)
        except GenerationError as e:
            model_text = f"（地端模型目前無法連線，未產生文字說明：{e}）"
        model_text = check_citations(tidy(model_text), ca.sources, trace)
        bad = course.unsupported_numbers(model_text, ca.facts, ca.sources)
        if bad:
            model_text += f"\n\n⚠ 以上說明中的數字 {', '.join(bad)} 不在資料中，可能是模型自行產生的，請以「資料顯示的事實」為準。"
        trace.append(TraceStep(step="number_check", detail=f"模型回答中不在資料裡的數字：{', '.join(bad) or '無'}"))
        answer = compose_answer(analysis, model_text)
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        return ChatResponse(
            answer=answer, route="local", guardrail=guardrail, sources=ca.sources, trace=trace,
            recommendations=ca.recommendations,
        )

    try:
        missing_sems = analytics.missing_semesters(message)
    except Exception:  # noqa: BLE001
        missing_sems = []
    if missing_sems:
        # 問到資料沒有的學期：不拿其他學期的數字代替
        have = "、".join(map(str, analytics.semesters()))
        answer = (f"成績資料中沒有 {'、'.join(map(str, missing_sems))} 學期，所以我不知道那個學期的成績，"
                  f"也不會用其他學期的數字代替。\n\n資料中的學期：{have}。可以改問這些學期。")
        trace.append(TraceStep(step="analytics", detail=f"問題提到資料中沒有的學期 {missing_sems}，不計算、不生成"))
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=[], trace=trace, recommendations=[])

    law_question = regulations.enabled() and regulations.wanted(message)
    missing = regulations.uncollected_laws(message) if law_question else []
    if missing:
        # 問到沒有收錄的法規：模型會憑記憶回答（開發集實際發生），直接說不知道
        answer = regulations.missing_reply(missing)
        trace.append(TraceStep(step="regulation", detail=f"問到沒有收錄的法規：{'、'.join(missing)}，不生成"))
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=[], trace=trace, recommendations=[])
    analysis = analyze_scores(session_id, message, trace, law_question)
    sources = retrieve(message, trace)
    law_sources = regulations.retrieve(message, trace) if law_question else []
    sources = sources + law_sources  # 法規只附加在校務文件後面，不擠掉原本的段落

    # 誠實回答：沒有查到成績、問題又和所有校務文件都不像時，直接說不知道，不交給模型發揮
    if not analysis.used:
        try:
            sim, best = honesty.top_match(message)
            if law_sources:
                sim = max(sim, regulations.top_similarity(message))
        except retrieval.EmbedError:
            sim = None
        if sim is not None and sim < honesty.SIM_THRESHOLD:
            trace.append(TraceStep(step="honesty", detail=f"與校務文件的最高相似度 {sim:.2f} < {honesty.SIM_THRESHOLD}（最接近 {best}），資料中沒有相關內容，不生成"))
            answer = honesty.unknown_reply(honesty.low_similarity_reason(sim, best))
            history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
            return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=[], trace=trace, recommendations=[])
        if sim is not None:
            trace.append(TraceStep(step="honesty", detail=f"與校務文件的最高相似度 {sim:.2f}，交給模型回答（沒有答案時應回答不知道）"))

    quotes: list[tuple[str, str]] = []
    if law_sources:
        quotes = regulations.pick_quotes(message, law_sources, lambda prompt: generate_local([{"role": "user", "content": prompt}]), trace)
        if regulations.rule_question(message, analysis.used):
            # 問的是規定本身（不是本校發生的事）：條文用逐字摘錄的原句；模型只看這幾句，寫簡答、看法、不確定之處
            view = None
            if quotes and regulations.view_enabled():
                try:
                    view = regulations.ai_view(message, quotes,
                                               lambda p: generate_local([{"role": "user", "content": p}], temperature=0))
                except Exception as e:  # noqa: BLE001  模型失敗時只用原文回答
                    trace.append(TraceStep(step="generate", detail=f"地端 Ollama {LOCAL_MODEL} 失敗（{type(e).__name__}），只用條文原文回答"))
            answer = with_referral(message, route, regulations.quote_answer(quotes, law_sources, view))
            if view:
                checks = [f"數字不在原句：{'、'.join(view.bad_numbers)}" if view.bad_numbers else "數字都在原句中",
                          "條文禁止、簡答卻說可以（已附警告）" if view.polarity else "沒有和條文相反的說法"]
                trace.append(TraceStep(step="generate", detail=f"法規題：條文原句逐字摘錄；{LOCAL_MODEL} 只看這些原句寫簡答、看法、不確定之處（{'；'.join(checks)}）"))
            else:
                trace.append(TraceStep(step="generate", detail="法規題：只用條文原句回答（逐字比對過）"))
            history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
            return ChatResponse(answer=answer, route="local", guardrail=guardrail, sources=sources, trace=trace, recommendations=[])

    messages = build_messages(message, history, analysis, sources)

    try:
        model_text = generate(messages, trace)
    except GenerationError as e:
        model_text = f"（地端模型目前無法連線，未產生文字說明：{e}）"
    if knowledge.enabled("prompt"):
        model_text = knowledge.cut_after_refusal(model_text)
    model_text = check_citations(tidy(model_text), sources, trace)
    model_text = check_numbers(model_text, analysis, sources, message, trace)
    if honesty.says_unknown(model_text):
        # 模型說不知道：由程式補上系統實際查過什麼、缺的是哪種資料（不讓模型自己編理由）
        laws = law_sources if law_question else []
        names = regulations.collected_names() if regulations.enabled() and analytics.PERMISSION_RE.search(message) else []
        model_text += "\n\n" + honesty.why_unknown([s.id for s in sources if s.id.startswith("S")], analysis.used,
                                                  [s.id for s in laws], names)
        trace.append(TraceStep(step="honesty", detail="回答說不知道，附上系統查過的資料與缺少的資料"))

    answer = with_referral(message, route, compose_answer(analysis, model_text, quotes))
    history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]

    return ChatResponse(
        answer=answer,
        route="local",  # 只有地端一條路徑
        guardrail=guardrail,
        sources=sources or [],
        trace=trace or [],
        recommendations=analysis.recommendations or [],
    )
