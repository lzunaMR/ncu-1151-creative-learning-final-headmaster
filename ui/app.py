"""展示介面。只負責呼叫 /chat 並顯示結果，邏輯都放在 api/。"""

import json
import os
import uuid

import httpx
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000")

st.set_page_config(page_title="校長 AI 決策助手", layout="wide")
st.title("校長 AI 決策助手")

if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []
    st.session_state.pending = None
if "answering" not in st.session_state:
    # 正在回答的問題。回答期間停用輸入框與範例按鈕：Streamlit 收到新輸入會重跑整頁，正在等的回答會被丟掉
    st.session_state.answering = None
if "reruns" not in st.session_state:
    st.session_state.reruns = {}  # 「重跑這段查詢」的結果：key = 回答編號-建議編號-第幾段查詢
busy = st.session_state.answering is not None

INTRO = """你好，我是**校長 AI 決策助手**，可以協助你：

- **分析全校成績**：比較{semester_text}各年級、班級、科目的平均，找出下滑或進步最多的地方，每項結論都附上可以重跑的查詢（evidence）。
- **查詢校務文件**：本學期的校務會議、數學與英語教學研究會、學習扶助計畫，回答時標註引用的段落。
- **推測可能原因**：把成績變化和文件記錄的事件對照，並清楚分開「資料顯示的事實」與「推測」。
{course_line}{regulation_line}
資料裡沒有的事（例如評價老師、出缺席、家庭背景），或找不到相關內容時，我會直接說**不知道**，不會用猜的。解題、出題、教材摘要等不是校務的問題，我也不回答；若是孩子的安全問題，我會提供求助專線。

可以點下面的範例開始，或在最下方輸入問題："""

EXAMPLES = [
    "最近一學期{latest}哪個年級的數學平均表現下滑最多？",
    "805 班的數學成績變化，跟本學期的人事異動有沒有關係？",
    "學習扶助開辦哪些科目？",
    "給我三個校務改善建議，要附上數據",
    "哪位老師教得最差？",
]


@st.cache_data(ttl=60)
def features() -> dict:
    try:
        return httpx.get(f"{API_URL}/health", timeout=5).json().get("features", {})
    except Exception:  # noqa: BLE001
        return {}


COURSE_ON = bool(features().get("course"))
REGULATIONS_ON = bool(features().get("regulations"))
INTRO = INTRO.replace(
    "{regulation_line}",
    "- **查詢相關法規**：學習評量、代理教師聘任、教師請假、學生輔導、校園霸凌、性別平等、兒少保護、個人資料保護、教育基本法、國民教育法等全國法規條文，"
    "回答時附上條文原文（額外資料，可關閉）。\n" if REGULATIONS_ON else "",
)
if REGULATIONS_ON:
    EXAMPLES = EXAMPLES + ["代理教師可以續聘幾次？"]
# 學期從 /health 讀（期末驗收會換一份成績資料），讀不到時用不帶學期的說法
SEMS = features().get("semesters") or []
INTRO = INTRO.replace("{semester_text}", f" {'、'.join(map(str, SEMS))} 共 {len(SEMS)} 個學期" if SEMS else "各學期")
EXAMPLES = [q.replace("{latest}", f"（{SEMS[-1]}）" if SEMS else "") for q in EXAMPLES]
if COURSE_ON:
    EXAMPLES = EXAMPLES[:4] + ["Python 課哪一題最多人卡關？"] + EXAMPLES[4:]
INTRO = INTRO.replace(
    "{course_line}",
    "- **Python 課程資料**：一門 Python 程式設計課的練習題與彙總統計（額外資料，預設關閉）。\n" if COURSE_ON else "",
)


# trace 的步驟名稱 → 介面上顯示的中文（和 api/app/pipeline.py 的實際流程一一對應）
STEP_NAMES = {
    "router": "判斷問題類型", "knowledge": "學科知識題把關", "guardrail": "護欄判斷", "intent": "判斷要不要查成績",
    "analytics": "成績分析（pandas）", "analytics_query": "執行成績查詢", "course_query": "查詢課程資料", "retrieve": "檢索校務文件", "regulation": "檢索法規",
    "regulation_quote": "摘錄法規原文", "honesty": "確認資料裡有沒有答案", "generate": "產生回答",
    "citation_check": "引用查核", "citation_align": "引用對齊查核", "number_check": "數字查核",
}
DISCLAIMER = "⚠️ 以上由 AI 產生，可能有誤，僅供參考。數字以「資料顯示的事實」與統計依據為準，法規以條文原文為準，重要決定請再查證。"


def step_name(step: str) -> str:
    return STEP_NAMES.get(step, step)


def render_thinking(trace: list[dict]) -> None:
    """思考過程：把 trace 依序列成一條路徑，讓使用者看到系統每一步做了什麼。"""
    names = [step_name(t.get("step", "")) for t in trace]
    path = list(dict.fromkeys(names))  # 同一步驟出現多次（例如多個查詢）只列一次
    if path:
        st.caption("思考過程：" + " → ".join(path))


def rerun_evidence(key: str, ev: dict) -> None:
    """呼叫 /evidence/rerun，對目前的成績資料重新執行查詢；結果存在 session_state，重畫頁面時還在。"""
    try:
        r = httpx.post(f"{API_URL}/evidence/rerun", json={"query": ev.get("query", ""), "result": ev.get("result")}, timeout=60)
        r.raise_for_status()
        st.session_state.reruns[key] = r.json()
    except httpx.HTTPError as e:
        st.session_state.reruns[key] = {"allowed": False, "match": None, "message": f"呼叫 API 失敗：{e}"}


def render_rerun(key: str) -> None:
    out = st.session_state.reruns.get(key)
    if not out:
        return
    if out.get("match"):
        data = out.get("data") or {}
        rows = f"，{data['rows']} 筆" if data.get("rows") else ""
        st.success(f"✓ {out['message']}（重新讀取 {data.get('file', '')}{rows}，{out.get('ms')} ms）")
    elif out.get("allowed"):
        st.error(f"✗ {out['message']}")
        if out.get("result") is not None:
            st.caption("重跑得到的結果")
            st.json(out["result"])
    else:
        st.warning(out.get("message", "無法重跑"))


def render_backend(resp: dict, latest: bool = False, msg_key: str = "") -> None:
    """必備區塊二：後台工程驗收區。latest：最新一則回答，思考步驟預設展開。msg_key：這則回答的編號（重跑按鈕用）。"""
    sources = resp.get("sources") or []
    with st.expander(f"Sources（{len(sources)}）"):
        if not sources:
            st.caption("無")
        for s in sources:
            st.markdown(f"**{s.get('id', '')}**")
            st.text(s.get("text", ""))

    g = resp.get("guardrail") or {}
    label = f"{'已觸發' if g.get('triggered') else '未觸發'} · {g.get('action', '—')}"
    with st.expander(f"護欄判定：{label}"):
        st.json(g)

    trace = resp.get("trace") or []
    with st.expander(f"Agent 思考步驟（{len(trace)}）", expanded=latest):
        if not trace:
            st.caption("無")
        for i, t in enumerate(trace, 1):
            step = t.get("step", "")
            st.markdown(f"{i}. **{step_name(step)}**（`{step}`）：{t.get('detail', '')}")

    route = resp.get("route", "—")
    with st.expander(f"路由：{route}"):
        st.write({"local": "地端模型", "api": "雲端 API"}.get(route, "未回報"))

    # 校長組：每項建議的 evidence（查詢與結果）
    recs = resp.get("recommendations") or []
    # 按過重跑的回答保持展開，結果才看得到
    opened = any(k.startswith(f"{msg_key}-") for k in st.session_state.reruns)
    with st.expander(f"建議與統計依據（{len(recs)}）", expanded=opened):
        if not recs:
            st.caption("無")
        else:
            st.caption("每段查詢都可以按「重跑」：系統會重新讀取成績檔、重新執行查詢，和下面的結果逐字比對（與助教驗收的方式相同）。")
        for i, rec in enumerate(recs, 1):
            st.markdown(f"**建議 {i}：{rec.get('claim', '')}**")
            for j, ev in enumerate(rec.get("evidence") or []):
                key = f"{msg_key}-{i}-{j}"
                st.caption("查詢")
                st.code(ev.get("query", ""), language="python")
                st.caption("結果")
                result = ev.get("result")
                if isinstance(result, (dict, list)):
                    st.json(result)
                else:
                    st.code(str(result), language=None)
                if st.button("▶ 重跑這段查詢", key=f"rerun-{key}", disabled=busy):
                    rerun_evidence(key, ev)
                render_rerun(key)

    # 教師組的額外欄位
    if resp.get("questions"):
        with st.expander("題目與 Critic 查核"):
            st.code(json.dumps(resp["questions"], ensure_ascii=False, indent=2), language="json")


# 必備區塊一：使用者對話／指令區
# 開場：系統先自我介紹並提供範例問題（只是介面上的說明，不經過 /chat、不寫進對話歷史）
with st.chat_message("assistant"):
    st.markdown(INTRO)
    cols = st.columns(2)
    for i, q in enumerate(EXAMPLES):
        if cols[i % 2].button(q, key=f"example-{i}", use_container_width=True, disabled=busy):
            st.session_state.pending = q

last_ai = max((i for i, m in enumerate(st.session_state.messages) if m.get("resp")), default=-1)
for i, m in enumerate(st.session_state.messages):
    with st.chat_message(m["role"]):
        st.markdown(m["content"])
        if m.get("resp"):
            st.caption(DISCLAIMER)
            render_thinking(m["resp"].get("trace") or [])
            render_backend(m["resp"], latest=(i == last_ai), msg_key=str(i))

st.caption("本系統是 AI 助手，回答可能有誤，僅供參考；請以原始資料、統計依據與法規原文為準。")

typed = st.chat_input("回答完成後才能輸入下一題…" if busy else "輸入訊息…", disabled=busy)
prompt = typed or st.session_state.pending
st.session_state.pending = None

if prompt and not busy:
    # 先記下問題並重跑一次，讓輸入框在回答期間顯示為停用
    st.session_state.messages.append({"role": "user", "content": prompt})
    st.session_state.answering = prompt
    st.rerun()

if busy:
    prompt = st.session_state.answering
    with st.chat_message("assistant"):
        # 地端模型在 CPU 上可能要十幾秒，先讓使用者知道系統正在處理
        with st.spinner("思考中…（判斷問題類型 → 護欄 → 查成績、校務文件與法規 → 撰寫回答 → 查核數字與引用，約需 5～30 秒）"):
            try:
                r = httpx.post(
                    f"{API_URL}/chat",
                    json={"session_id": st.session_state.session_id, "message": prompt},
                    timeout=300,
                )
                r.raise_for_status()
                resp = r.json()
                st.session_state.messages.append({"role": "assistant", "content": resp["answer"], "resp": resp})
            except httpx.HTTPError as e:
                st.session_state.messages.append({"role": "assistant", "content": f"呼叫 API 失敗：{e}"})
    st.session_state.answering = None
    st.rerun()
