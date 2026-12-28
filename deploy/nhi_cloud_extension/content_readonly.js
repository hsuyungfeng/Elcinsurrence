// 純唯讀內容腳本：嚴禁寫入或修改任何健保雲端網頁 DOM，亦不存取瀏覽器 session storage。
(() => {
  "use strict";

  const DEBOUNCE_MS = 1500;
  let debounceTimer = null;

  function safeText(el) {
    return el && typeof el.textContent === "string"
      ? el.textContent.replace(/\s+/g, " ").trim()
      : "";
  }

  function extractIdentity() {
    const bodyText = document.body ? document.body.innerText || "" : "";
    const idMatch = bodyText.match(/[A-Z][1289]\d{8}|[A-Z]{2}\d{8}/);
    const dobMatch = bodyText.match(/(\d{2,4})[-/年](\d{1,2})[-/月](\d{1,2})日?/);
    const nameEl = document.querySelector("[data-patient-name], .patient-name, #patientName");
    return {
      name: nameEl ? safeText(nameEl) : "",
      national_id: idMatch ? idMatch[0] : "",
      dob: dobMatch ? `${dobMatch[1]}-${dobMatch[2]}-${dobMatch[3]}` : "",
    };
  }

  function extractTables() {
    const tables = Array.from(document.querySelectorAll("table"));
    const rows = [];
    for (const table of tables.slice(0, 10)) {
      const trs = Array.from(table.querySelectorAll("tr"));
      for (const tr of trs.slice(0, 60)) {
        const cells = Array.from(tr.querySelectorAll("th, td")).map(safeText).filter(Boolean);
        if (cells.length >= 2) {
          rows.push(cells);
        }
      }
    }
    return rows;
  }

  function collectSnapshot() {
    const identity = extractIdentity();
    const tableRows = extractTables();
    if (!identity.name && !identity.national_id && !identity.dob && tableRows.length === 0) {
      return;
    }
    try {
      chrome.runtime.sendMessage({
        type: "NHI_CLOUD_PAGE_DATA",
        url: window.location.pathname,
        identity,
        table_rows: tableRows,
        captured_at: new Date().toISOString(),
      });
    } catch (_err) {
      // 忽略擴充重載期間的暫時性錯誤
    }
  }

  function scheduleCollect() {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
    }
    debounceTimer = setTimeout(collectSnapshot, DEBOUNCE_MS);
  }

  scheduleCollect();
  const observer = new MutationObserver(scheduleCollect);
  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
  }
})();
