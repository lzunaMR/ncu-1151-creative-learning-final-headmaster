from fastapi import FastAPI

from . import analytics, evidence_rerun, ollama_check, pipeline, regulations, retrieval, router
from .pipeline import handle
from .schemas import ChatRequest, ChatResponse, RerunRequest

app = FastAPI()


@app.on_event("startup")
def startup():
    models = [pipeline.LOCAL_MODEL]
    if router.ROUTER_MODE != "off":
        models.append(router.CHAT_MODEL)
    if router.ROUTER_MODE in ("llm", "fields"):
        models.append(router.ROUTER_MODEL)
    if retrieval.EMBED_BACKEND == "ollama":
        models.append(retrieval.EMBED_MODELS[retrieval.PRESETS["A"]["embed"]][0])
    ollama_check.ensure_models(pipeline.OLLAMA_URL, list(dict.fromkeys(models)))
    retrieval.warmup()
    regulations.warmup()


@app.get("/health")
def health():
    # 規格只要求 200；另外附上 Ollama 狀態，方便 demo 時排查
    try:
        sems = analytics.semesters()
        scores = {"file": analytics.SCORES_CSV.name, "rows": len(analytics.load_scores())}
    except Exception:  # noqa: BLE001  成績資料讀不到時 /health 仍回 200
        sems, scores = [], {}
    return {"status": "ok", "ollama": ollama_check.STATUS,
            "features": {"course": router.COURSE_ENABLED, "regulations": regulations.enabled(),
                         "semesters": sems, "scores": scores}}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest) -> ChatResponse:
    return handle(req.session_id, req.message)


@app.post("/evidence/rerun")
def evidence_rerun_endpoint(req: RerunRequest) -> dict:
    """介面上的「重跑」按鈕：對目前的成績資料重新執行 evidence.query，和 evidence.result 比對。
    只接受這次啟動後系統產生過的查詢，見 evidence_rerun.py。"""
    return evidence_rerun.rerun(req.query, req.result)
