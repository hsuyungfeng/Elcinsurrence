# 健保雲端病歷 2.0 多電腦唯讀同步擴充（MV3）

## 安裝方式（院內多台電腦共用）

1. 在 Ubuntu Server 執行打包腳本：
   ```bash
   python3 deploy/nhi_cloud_extension/build_zip.py --server-url http://192.168.68.117:5000
   ```
   產出位於 `data/output/nhi-cloud-extension-clinic.zip`（已 `.gitignore`）。
2. 將該 zip 複製至掛號櫃檯、護理站或診間 Windows 電腦並解壓縮。
3. 開啟 Chrome / Edge → `chrome://extensions/` → 開啟「開發人員模式」→「載入未封裝項目」選擇解壓後的資料夾。
4. 點開擴充圖示，確認伺服器位址與 Token 後按「儲存並測試連線」，顯示綠燈即完成。

## 安全保證
- **純唯讀**：`content_readonly.js` 嚴禁修改健保雲端網頁 DOM。
- **不外傳**：僅連線至 `medcloud2.nhi.gov.tw` 與打包時指定的院內伺服器位址。
- **合法 MV3 權限**：`host_permissions` 不含 port、不含萬用 IP（如 `192.168.*`）。
