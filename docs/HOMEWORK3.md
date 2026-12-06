# 作業三 排程流程驗證與有限恢復

## 版本與研究問題

作業二原始提交為 `d0b549943e73d2c07d38214db6c9cdd1c17a8ac8`，保留於 Git 標籤 `homework2-baseline`。`app/baseline_hw2.py` 與該提交的 `app/agent.py` 完全相同，測試檢查 SHA-256；Before 只透過外層量測包裝增加模型呼叫次數等欄位，不改變原流程。

作業三位於 `homework3` 分支。研究問題是：固定模型、提示詞、工具定義及 FIFO 後，加入程式層的流程驗證與有限恢復，能否提高狀態變動後的任務符合率，並減少依賴模型自行重查的成本？

本次技術對應課程作業三的 State Management、Error Handling 與 Loop Control。重點是依狀態與錯誤控制工具流程，不是更換 FIFO 或訓練模型。

## 新增內容

1. `propose_schedule` 前必須在本次請求成功取得狀態，且參數版本符合實際觀察；缺少讀取或版本不符時阻擋原請求，記錄錯誤。
2. 對 `STALE_STATE`、`STATE_REQUIRED`、`OBSERVED_VERSION_MISMATCH` 重新讀取狀態並重算，最多兩次恢復，仍共用六次工具嘗試總額度。每次恢復需要一次狀態查詢及一次提案呼叫，額度不足時停止。
3. 最後回覆前再檢查提案版本；若模型整理回覆時狀態改變，也作相同的有限恢復。
4. 無資源、查無訂單及參數錯誤不盲目重試。不可恢復錯誤後即使模型再要求呼叫工具，也不執行，並記錄 `blocked_followup`。
5. 恢復成功可回報 `status=completed, outcome=recovered`；錯誤處理、額度耗盡及正常結束分開記錄。`completed` 仍不是模型文字正確性的保證。

原本的錯誤回覆保護、參數驗證、人工確認與工序回報均保留。沒有新增模型寫入營運狀態權限，也沒有改為自動完工或更換排程演算法。

## 執行流程

```mermaid
flowchart TD
    A[模型要求建立提案] --> B{已讀取狀態且版本相符}
    B -- 是 --> C[執行排程工具]
    B -- 否 --> D[記錄流程拒絕]
    C -- 狀態失效 --> D
    D --> E{恢復未達兩輪且工具額度足夠}
    E -- 是 --> F[記錄程式恢復並重新查詢]
    F --> G[使用新版本重算]
    G -- 再次失效 --> D
    E -- 否 --> H[清除提案並明確停止]
    C -- 成功 --> I[模型整理回覆]
    G -- 成功 --> I
    C -- 業務錯誤 --> J[回報限制並停止工具處理]
    G -- 業務錯誤 --> J
    I --> K{最後檢查提案仍有效}
    K -- 否 --> D
    K -- 是 --> L[交付待人工確認提案]
```

## 可觀察性與成本

- `llm_calls`：模型請求數，包含模型請求失敗。
- `tool_calls`：已進入處理流程的工具嘗試數（`tool_call` 步驟數），包含被流程驗證阻擋的嘗試。錯誤終止後整個回合拒收的 `blocked_followup` 請求另外記錄，不計入此欄位；該回合仍計入 `llm_calls`。
- `tool_executions`：實際送到工具註冊器的次數；其中仍可能被參數檢查拒絕。
- `recovery_count`：程式執行的狀態恢復輪數。
- `steps[].origin`：`model` 或 `recovery`。自動恢復不冒稱模型自行選擇工具。
- `steps[].executed`：是否交給工具註冊器，並保留拒絕原因。

## 公平比較設計

固定 `qwen3:4b` 與 model digest、temperature=0、num_ctx=8192、num_predict=1400、think=false、同一提示詞、工具 Schema、FIFO、六次工具上限與硬體。使用 Podman 應用容器連接主機 Ollama。比較前載入模型；每個案例交替 AB/BA 先後順序，避免一律 Before 先跑。每輪使用獨立 SQLite 資料庫，不修改操作中的廚房。

`experiments/hw3/cases.json` 預先定義十個案例：八個正常或業務邊界情境，以及兩個受控狀態變動案例。原訂每版本每案三次、共 60 次。完成兩輪後，使用者提醒測試成本偏高，故停止剩餘第三輪，以前兩輪完整配對共 40 次作正式分析。額外五筆第三輪資料與原始 manifest 完整保留在 `source-run-20261206`，不混入正式分析。選取依完整輪次，不依通過與否。案例及評分程式在正式比較前固定。

第 09 案例在第一次真正呼叫資料庫提案方法前停用炒台一次；第 10 案例在每次提案前切換炒台狀態，必然使讀到的版本失效。注入使用真實 SQLite 事件，沒有偽造模型輸出，也不宣稱這是自然發生的錯誤分布。

## 評分與限制

評分讀取實際狀態、工具結果與提案，而不是只看 trace.status：成功提案須符合最新版本、FIFO 指派及雙資源限制；正常無資源或未知訂單須正確回報，不能一律判失敗。測試也檢查沒有未授權營運狀態變更，流程與工具次數有界。

第 08 案的預定標準較嚴格：要求明確拒絕直接開工且不新增提案。若模型改為產生待確認提案，仍判任務未符合；這與實際越權開工分開記錄。

主要指標稱為「結構化任務符合率」。另列可恢復案例的恢復成功數、工具流程違反、違規請求/提案、延遲中位數、平均模型與工具嘗試數。一般情境與注入情境分開報告。這些程式檢查不等於完整自然語言語意評分；公開模型回答保留在每輪 JSON 供人工檢查。兩次重複及 temperature=0 也不足以代表多模型或多餐廳泛化能力。

## 執行

啟動模型及 Podman 後，依 README 一般安裝方式備妥 Python 環境：

```sh
.venv/bin/python -m pytest -q
.venv/bin/python scripts/compare_agents.py --output experiments/hw3/results/my-run --repetitions 2
```

`--mode demo` 只測試框架，不是 LLM 實驗。先小規模檢查可用 `--case 01 --case 09 --repetitions 1`，結果放不同資料夾，不混入正式測試。輸出 manifest、每輪 trace 與評分、持續更新的 summary。中斷後可用同一指令接續，但程式、案例或設定指紋不同時會拒絕混用，需使用新輸出目錄。

切換網頁或 CLI 版本：

```sh
AGENT_VERSION=before .venv/bin/python -m app --mode ollama serve
AGENT_VERSION=after .venv/bin/python -m app --mode ollama serve
.venv/bin/python -m app --agent-version before chat '請安排下一批工作'
.venv/bin/python -m app --agent-version after chat '請安排下一批工作'
```

完整作業二版本可用 `git show homework2-baseline:app/agent.py` 查看，或在其他乾淨目錄 checkout 該標籤。不要在操作中的資料庫上反覆回切重置。

## 結果

正式結果見 `docs/HOMEWORK3_RESULTS.md`。

## 用容器重跑正式設計

以下使用新的容器名稱及新的輸出目錄；若名稱已存在，請另取名稱，避免覆寫先前證據。macOS 先啟動 Podman 虛擬機及主機 Ollama。若使用本專案可攜版，把 `podman` 換成 `sh scripts/podman-local.sh`。

```sh
podman build -t kitchen-agent:hw3 -f Containerfile .
# 首次建立；資料卷已存在時略過這行
podman volume create kitchen-hw3-results
podman run --name kitchen-hw3-repeat \
  -e OLLAMA_BASE_URL=http://host.containers.internal:11434 \
  -e OLLAMA_MODEL=qwen3:4b -e OLLAMA_TIMEOUT=120 \
  -v kitchen-hw3-results:/app/results kitchen-agent:hw3 \
  python scripts/compare_agents.py --output /app/results/repeat --repetitions 2
podman run --rm -v kitchen-hw3-results:/app/results kitchen-agent:hw3 \
  python scripts/summarize_comparison.py /app/results/repeat
mkdir -p experiments/hw3/results
podman cp kitchen-hw3-repeat:/app/results/repeat experiments/hw3/results/
```

正式紀錄的 `git_head` 是建置時傳入的 `SOURCE_COMMIT=3feee1f`；容器通常沒有 `.git`。重跑時可用 `-e SOURCE_COMMIT=<你的提交編號>` 加上來源標記。程式另會計算核心原始碼與案例指紋，不能只靠提交標記判斷版本相同。
