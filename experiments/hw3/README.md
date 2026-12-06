# 作業三實驗資料

`cases.json` 固定十個情境；`evaluation.py` 提供真實狀態變動注入與結構化評分。

正式分析為 `results/formal-20261206`，40 筆（前後各 20），含來源 manifest、逐輪 JSON、CSV、摘要、回答問題筆記、比較圖與驗證證據。

`results/source-run-20261206` 完整保留原訂 60 次實驗中已完成的 45 筆，包含同一批前 40 筆與額外第三輪 5 筆；其餘停止，不當作失敗也不當作成功。兩個目錄有重複資料，不能加總成 85 次。

報告選取完整前兩輪，原因及時間記錄於正式分析的 `manifest.json.analysis_amendment`。這是測試成本調整，未依通過與否選取。評分標準與核心程式維持正式執行前的版本。

完整結果與限制見 [報告說明](../../docs/HOMEWORK3_RESULTS.md)，重跑方式見 [設計文件](../../docs/HOMEWORK3.md)。
