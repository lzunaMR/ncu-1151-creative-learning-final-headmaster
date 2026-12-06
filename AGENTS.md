# AGENTS.md：給 AI 程式助手（與新組員）的規矩

## 專案

1151 創意學習期末專題，校長組「校長 AI 決策助手」：用助教提供的成績資料與校務文件回答校長的問題，每項建議都要附可以重跑的統計依據。

- 規格以助教 repo 為準：`spec/`（`spec/final.md` 期末繳交、`spec/acceptance.md` 驗收、`spec/api-contract.md` 回傳格式）。
- 後端：`api/app/`
  - `api/app/pipeline.py`：整個回答流程
  - `api/app/router.py`：問題分流與護欄
  - `api/app/analytics.py`：成績分析與 evidence
  - `api/app/evidence_rerun.py`：介面上「重跑這段查詢」（`POST /evidence/rerun`，只重跑系統產生過的查詢）
  - `api/app/retrieval.py`：校務文件檢索
  - `api/app/honesty.py`：找不到就說不知道、數字查核
  - `api/app/knowledge.py`：學科知識題把關
  - `api/app/regulations.py`：法規檢索（資料在 `data/regulations/`，由 `scripts/fetch_regulations.py` 從全國法規資料庫抓取）
- 介面：`ui/app.py`（Streamlit）。
- 設計決定與實驗紀錄：`docs/`，期中報告在 `docs/midterm-report.md`。

## 怎麼跑起來

需要先在電腦上安裝 Ollama（模型清單見 README）。

```bash
docker compose up -d --build
```

Windows 可用 `demo.ps1`，macOS／Linux 可用 `demo.sh`，會自動檢查 Ollama 與模型。設定一律寫在 `.env`（範本見 `.env.example`）。

## 測試

先啟動系統，再執行：

```bash
python scripts/check_system.py
python scripts/run_tests.py tests/principal.jsonl
python scripts/check_evidence.py tests/principal.jsonl
```

只看分流規則、不需要模型的評測：`scripts/eval_scope.py`、`scripts/eval_router.py`。各實驗的評測腳本與結果見 `docs/`。

## 慣例

- 一律用繁體中文寫文件、註解與 commit 訊息。
- 改規則或方法之前，先寫好評測集與保留集（`tests/*holdout*.jsonl`）並 commit；保留集只在選定方法後跑一次，不拿來調規則。
- 誤拒校長的問題是最嚴重的錯誤；回報結果時分開「已驗證」與「推測、未測」，答錯的地方照實寫進文件。
- 回答中的數字只能來自程式算出的資料事實；原因一律標明是推測。
- 開分支改，完成後跑完上面的測試再開 PR；PR 描述寫出每個 commit 做了什麼。

## 禁止事項

- 不可以修改助教提供的資料與公開題：`data/principal/`、`tests/principal.jsonl`。
- 不可以為了讓評測集或保留集過關而照著題目改規則；評測集凍結後不再修改題目，發現標錯要另外註明。
- 不可以把金鑰、密碼、個資（姓名、學號、email）放進 repo；原始資料庫備份只放在 repo 以外的地方，`.gitignore` 已排除常見的備份檔。
- 不可以跳過人工審核直接改 `main`：一律透過 PR 合併，合併前要有人看過測試結果。

## 不確定時

- 規格寫法不清楚：以 `spec/` 原文為準，仍不確定就問組員或助教，不要自己猜。
- 不確定資料有沒有答案：讓系統回答「不知道」，不要補常識。
- 不確定改動會不會影響驗收：先跑「測試」段落的指令比對前後結果。
