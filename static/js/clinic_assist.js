(function () {
  "use strict";

  const dateInput = document.getElementById("ca-date-input");
  const tierSelect = document.getElementById("ca-tier-select");
  const refreshBtn = document.getElementById("ca-refresh-btn");
  const countBadge = document.getElementById("ca-count-badge");
  const statusBanner = document.getElementById("ca-status-banner");
  const listEl = document.getElementById("ca-intake-list");
  const detailEl = document.getElementById("ca-detail-content");
  const consultStateBadge = document.getElementById("ca-consult-state-badge");
  const soapSEl = document.getElementById("ca-soap-s");
  const soapOEl = document.getElementById("ca-soap-o");
  const soapAEl = document.getElementById("ca-soap-a");
  const soapPEl = document.getElementById("ca-soap-p");
  const machineIdEl = document.getElementById("ca-machine-id");
  const adviseBtn = document.getElementById("ca-advise-btn");
  const backfillBtn = document.getElementById("ca-backfill-btn");
  const consultAdviceEl = document.getElementById("ca-consult-advice");

  let activeIntakeId = null;
  let activeConsultId = null;

  function todayTaipeiISO() {
    const now = new Date();
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Taipei",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(now);
    const map = {};
    for (const p of parts) {
      map[p.type] = p.value;
    }
    return map.year + "-" + map.month + "-" + map.day;
  }

  function createEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (text !== undefined && text !== null) {
      el.textContent = String(text);
    }
    return el;
  }

  function renderDetail(item) {
    const container = createEl("div", "");
    const profile = item.patient_profile || {};
    const score = item.score || {};

    const headerSec = createEl("div", "ca-detail-section");
    headerSec.appendChild(createEl("h3", "", "病患與評分摘要"));
    const infoList = createEl("ul", "ca-detail-list");
    infoList.appendChild(createEl("li", "", "Intake ID: " + item.intake_id));
    infoList.appendChild(createEl("li", "", "姓名: " + (profile.name || "未提供")));
    infoList.appendChild(createEl("li", "", "病歷號: " + (item.chart_no || "無") + " (" + item.identity_type + ")"));
    infoList.appendChild(createEl("li", "", "總分: " + score.total_score + " (" + score.tier + ")"));
    infoList.appendChild(createEl("li", "", "來診次數: " + score.visit_count));
    headerSec.appendChild(infoList);
    container.appendChild(headerSec);

    const diagSec = createEl("div", "ca-detail-section");
    diagSec.appendChild(createEl("h3", "", "常見診斷碼"));
    const diagList = createEl("ul", "ca-detail-list");
    const diags = score.top_diagnoses || [];
    if (diags.length === 0) {
      diagList.appendChild(createEl("li", "", "無診斷紀錄"));
    } else {
      for (const d of diags) {
        diagList.appendChild(
          createEl("li", "", d.code + " " + (d.name_cn || "") + " × " + d.count)
        );
      }
    }
    diagSec.appendChild(diagList);
    container.appendChild(diagSec);

    const flagSec = createEl("div", "ca-detail-section");
    flagSec.appendChild(createEl("h3", "", "健保雲端紅旗指標"));
    const flagList = createEl("ul", "ca-detail-list");
    const flags = score.red_flags || [];
    if (flags.length === 0) {
      flagList.appendChild(createEl("li", "", "無紅旗指標"));
    } else {
      for (const f of flags) {
        flagList.appendChild(
          createEl("li", "", "[" + f.severity + "] " + f.detail + " (+" + f.points + ")")
        );
      }
    }
    flagSec.appendChild(flagList);
    container.appendChild(flagSec);

    detailEl.replaceChildren(container);
  }

  async function loadDetail(intakeId) {
    try {
      const resp = await fetch("/api/clinic-assist/pre-intakes/" + encodeURIComponent(intakeId));
      const data = await resp.json();
      if (!resp.ok || !data.item) {
        detailEl.replaceChildren(createEl("div", "ca-detail-empty", data.error || "載入詳情失敗"));
        return;
      }
      renderDetail(data.item);
    } catch (err) {
      detailEl.replaceChildren(createEl("div", "ca-detail-empty", "連線錯誤: " + err.message));
    }
  }

  function renderList(items) {
    countBadge.textContent = items.length + " 筆";
    if (items.length === 0) {
      listEl.replaceChildren(createEl("div", "ca-detail-empty", "目前無符合條件之候診資料"));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of items) {
      const card = createEl("div", "ca-intake-card");
      const profile = item.patient_profile || {};
      const score = item.score || {};

      const top = createEl("div", "ca-card-top");
      top.appendChild(createEl("span", "", (profile.name || "未命名") + " (" + (item.chart_no || item.intake_id) + ")"));
      top.appendChild(createEl("span", "ca-tier-" + (score.tier || "routine"), score.total_score + " 分"));
      card.appendChild(top);

      const meta = createEl(
        "div",
        "ca-card-meta",
        "分級: " + score.tier + " | 來診: " + score.visit_count + " | 狀態: " + item.status
      );
      card.appendChild(meta);

      card.addEventListener("click", function () {
        activeIntakeId = item.intake_id;
        loadDetail(item.intake_id);
      });
      frag.appendChild(card);
    }
    listEl.replaceChildren(frag);
  }

  async function loadList() {
    const params = new URLSearchParams();
    if (dateInput.value) {
      params.set("visit_date", dateInput.value);
    }
    if (tierSelect.value) {
      params.set("tier", tierSelect.value);
    }
    statusBanner.textContent = "載入中...";
    try {
      const resp = await fetch("/api/clinic-assist/pre-intakes?" + params.toString());
      const data = await resp.json();
      if (!resp.ok) {
        statusBanner.textContent = "載入失敗: " + (data.error || resp.status);
        return;
      }
      statusBanner.textContent = "最後更新: " + new Date().toLocaleTimeString("zh-TW");
      renderList(data.items || []);
    } catch (err) {
      statusBanner.textContent = "連線錯誤: " + err.message;
    }
  }

  async function runAdvise() {
    consultStateBadge.textContent = "計算中...";
    backfillBtn.disabled = true;
    try {
      const resp = await fetch("/api/clinic-assist/consult/advise", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          intake_id: activeIntakeId,
          visit_date: dateInput.value || todayTaipeiISO(),
          soap: {
            S: soapSEl.value,
            O: soapOEl.value,
            A: soapAEl.value,
            P: soapPEl.value,
          },
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        consultStateBadge.textContent = "錯誤";
        consultAdviceEl.replaceChildren(createEl("div", "ca-detail-empty", data.error || "輔助失敗"));
        return;
      }
      activeConsultId = data.consult_id;
      consultStateBadge.textContent = data.state;
      backfillBtn.disabled = false;

      const box = createEl("div", "ca-detail-section");
      box.appendChild(createEl("h3", "", "Consult ID: " + data.consult_id));
      const ul = createEl("ul", "ca-detail-list");
      const alerts = (data.advice && data.advice.safety_alerts) || [];
      ul.appendChild(createEl("li", "", "安全警示筆數: " + alerts.length));
      const pre = (data.advice && data.advice.presubmission) || [];
      ul.appendChild(createEl("li", "", "事前預審筆數: " + pre.length));
      box.appendChild(ul);
      consultAdviceEl.replaceChildren(box);
    } catch (err) {
      consultStateBadge.textContent = "連線錯誤";
      consultAdviceEl.replaceChildren(createEl("div", "ca-detail-empty", err.message));
    }
  }

  async function runBackfill() {
    if (!activeConsultId) {
      return;
    }
    const machineId = (machineIdEl.value || "").trim();
    if (!machineId) {
      consultStateBadge.textContent = "請輸入 Machine ID";
      return;
    }
    consultStateBadge.textContent = "派發中...";
    try {
      const resp = await fetch("/api/clinic-assist/consults/" + encodeURIComponent(activeConsultId) + "/backfill", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_machine_id: machineId,
          confirmed: {
            soap: {
              S: soapSEl.value,
              O: soapOEl.value,
              A: soapAEl.value,
              P: soapPEl.value,
            },
          },
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        consultStateBadge.textContent = "回填失敗: " + (data.error || resp.status);
        return;
      }
      consultStateBadge.textContent = data.state + " (" + data.his_job_id + ")";
    } catch (err) {
      consultStateBadge.textContent = "連線錯誤: " + err.message;
    }
  }

  dateInput.value = todayTaipeiISO();
  refreshBtn.addEventListener("click", loadList);
  tierSelect.addEventListener("change", loadList);
  dateInput.addEventListener("change", loadList);
  adviseBtn.addEventListener("click", runAdvise);
  backfillBtn.addEventListener("click", runBackfill);
  loadList();
})();
