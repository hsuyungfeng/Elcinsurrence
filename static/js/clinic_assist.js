(function () {
  "use strict";

  const dateInput = document.getElementById("ca-date-input");
  const tierSelect = document.getElementById("ca-tier-select");
  const refreshBtn = document.getElementById("ca-refresh-btn");
  const searchInput = document.getElementById("ca-search-input");
  const countBadge = document.getElementById("ca-count-badge");
  const statusBanner = document.getElementById("ca-status-banner");
  const listEl = document.getElementById("ca-intake-list");
  const detailEl = document.getElementById("ca-detail-content");
  const activePatientPill = document.getElementById("ca-active-patient-pill");
  const consultStateBadge = document.getElementById("ca-consult-state-badge");
  const soapSEl = document.getElementById("ca-soap-s");
  const soapOEl = document.getElementById("ca-soap-o");
  const soapAEl = document.getElementById("ca-soap-a");
  const soapPEl = document.getElementById("ca-soap-p");
  const machineIdEl = document.getElementById("ca-machine-id");
  const adviseBtn = document.getElementById("ca-advise-btn");
  const backfillBtn = document.getElementById("ca-backfill-btn");
  const consultAdviceEl = document.getElementById("ca-consult-advice");

  const selfpayAnalyzeBtn = document.getElementById("ca-selfpay-analyze-btn");
  const dtBackupBtn = document.getElementById("ca-dt-backup-btn");
  const crmIntakeBtn = document.getElementById("ca-crm-intake-btn");
  const crmPreschedBtn = document.getElementById("ca-crm-presched-btn");
  const leadSaveBtn = document.getElementById("ca-lead-save-btn");
  const isSelfpayCheckbox = document.getElementById("ca-is-selfpay-checkbox");
  const leadStatusSelect = document.getElementById("ca-lead-status-select");
  const crmChartInput = document.getElementById("ca-crm-chart-no");
  const cloudPatientInput = document.getElementById("ca-cloud-patient-id");
  const syncBadge = document.getElementById("ca-sync-status-badge");
  const analysisBox = document.getElementById("ca-selfpay-analysis-result");
  const reviewLinkBox = document.getElementById("ca-crm-review-link-box");

  const learningStatusEl = document.getElementById("ca-learning-status");
  const learningTrainBtn = document.getElementById("ca-learning-train-btn");

  let allItems = [];
  let activeIntakeId = null;
  let activeLeadId = null;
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

  function setBadgeTone(el, text, tone) {
    if (!el) return;
    el.textContent = text;
    el.className = "ca-badge ca-badge-" + (tone || "muted");
  }

  function setPillTone(el, text, tone) {
    if (!el) return;
    el.textContent = text;
    el.className = "ca-pill ca-pill-" + (tone || "neutral");
  }

  function tierLabel(tier) {
    if (tier === "high_priority") return "高優先";
    if (tier === "medium") return "中度";
    return "常規";
  }

  function deriveLeadId(item) {
    if (item && item.lead && item.lead.lead_id) {
      return item.lead.lead_id;
    }
    if (item && item.lead_id) {
      return item.lead_id;
    }
    if (item && item.intake_id && item.intake_id.startsWith("CA-")) {
      return "LEAD-" + item.intake_id.slice(3);
    }
    return null;
  }

  function syncLeadForm(item) {
    const lead = (item && item.lead) || {};
    activeLeadId = deriveLeadId(item);
    if (leadStatusSelect) {
      leadStatusSelect.value = lead.lead_status || "new";
    }
    if (crmChartInput) {
      crmChartInput.value = lead.crm_chart_no || "";
    }
    if (cloudPatientInput) {
      cloudPatientInput.value = lead.cloud_patient_id || "";
    }
    const isSelfpay = Boolean(lead.is_selfpay_patient);
    if (isSelfpayCheckbox) {
      isSelfpayCheckbox.checked = isSelfpay;
    }
    if (dtBackupBtn) {
      dtBackupBtn.disabled = !isSelfpay;
    }
  }

  function buildKpiBox(label, value, sub) {
    const box = createEl("div", "ca-kpi-box");
    box.appendChild(createEl("div", "ca-kpi-label", label));
    box.appendChild(createEl("div", "ca-kpi-value", value));
    if (sub) {
      box.appendChild(createEl("div", "ca-kpi-sub", sub));
    }
    return box;
  }

  function buildReconTile(title, items, countOverride, dangerThreshold) {
    const tile = createEl("div", "ca-recon-tile");
    const head = createEl("div", "ca-recon-tile-head");
    head.appendChild(createEl("span", "", title));
    const count = countOverride !== undefined ? countOverride : items.length;
    let countCls = "ca-recon-count";
    if (count > 0) {
      countCls += dangerThreshold ? " ca-recon-count-danger" : " ca-recon-count-warn";
    }
    head.appendChild(createEl("span", countCls, count + " 項"));
    tile.appendChild(head);

    if (items.length > 0) {
      const ul = createEl("ul", "ca-recon-list");
      for (const entry of items.slice(0, 4)) {
        const text = typeof entry === "string"
          ? entry
          : (entry.detail || entry.summary || entry.name || entry.code || entry.substance || JSON.stringify(entry));
        ul.appendChild(createEl("li", "", text));
      }
      tile.appendChild(ul);
    } else {
      tile.appendChild(createEl("div", "ca-kpi-sub", count > 0 ? "原始明細已於看診後清除" : "無異常差異"));
    }
    return tile;
  }

  function renderDetail(item) {
    const container = createEl("div", "");
    const profile = item.patient_profile || {};
    const score = item.score || {};
    const recon = item.reconciliation || {};
    const lead = item.lead || {};

    if (activePatientPill) {
      const nameLabel = (profile.name || "未命名") + " ・ " + (item.chart_no || item.intake_id);
      setBadgeTone(activePatientPill, nameLabel, "teal");
    }

    // 1. KPI Summary Strip
    const kpiGrid = createEl("div", "ca-kpi-grid");
    kpiGrid.appendChild(
      buildKpiBox(
        "臨床總分與分級",
        (score.total_score !== undefined ? score.total_score : 0) + " 分",
        tierLabel(score.tier) + " (" + (score.tier || "routine") + ")"
      )
    );
    kpiGrid.appendChild(
      buildKpiBox(
        "本院來診次數",
        (score.visit_count !== undefined ? score.visit_count : 0) + " 次",
        "身分軌：" + (item.identity_type || "chart_no")
      )
    );
    const purged = Boolean(item.cloud_purged_at || recon.purged);
    kpiGrid.appendChild(
      buildKpiBox(
        "健保雲端紀錄",
        purged ? "已自動清除" : "已載入待診",
        purged ? "零殘留保護完成" : "看診完成後自動銷毀"
      )
    );
    const grade = lead.acceptance_grade || (item.acceptance && item.acceptance.grade) || "-";
    const leadStatus = lead.lead_status || "new";
    kpiGrid.appendChild(
      buildKpiBox(
        "自費跟進狀態",
        grade !== "-" ? ("等級 " + grade) : leadStatus,
        "Lead：" + (activeLeadId || "未建立")
      )
    );
    container.appendChild(kpiGrid);

    // 2. Two-Column Clinical Detail + 4-Way Reconciliation
    const cols = createEl("div", "ca-detail-columns");
    const leftCol = createEl("div", "");
    const rightCol = createEl("div", "");

    // Top Diagnoses Chips
    const diagBlock = createEl("div", "ca-detail-block");
    const diags = score.top_diagnoses || [];
    const diagHead = createEl("h3", "", "常見診斷碼");
    diagHead.appendChild(createEl("span", "ca-kpi-sub", diags.length + " 筆"));
    diagBlock.appendChild(diagHead);
    if (diags.length === 0) {
      diagBlock.appendChild(createEl("div", "ca-kpi-sub", "無過往診斷紀錄"));
    } else {
      const chips = createEl("div", "ca-chip-list");
      for (const d of diags) {
        const chip = createEl("span", "ca-chip");
        chip.appendChild(createEl("span", "ca-chip-code", d.code || ""));
        chip.appendChild(createEl("span", "", (d.name_cn || "") + " ×" + (d.count || 1)));
        chips.appendChild(chip);
      }
      diagBlock.appendChild(chips);
    }
    leftCol.appendChild(diagBlock);

    // Red Flags
    const flagBlock = createEl("div", "ca-detail-block");
    const flags = score.red_flags || [];
    const flagHead = createEl("h3", "", "健保雲端紅旗指標");
    flagHead.appendChild(createEl("span", "ca-kpi-sub", flags.length + " 項"));
    flagBlock.appendChild(flagHead);
    if (flags.length === 0) {
      flagBlock.appendChild(createEl("div", "ca-kpi-sub", "目前無紅旗警示指標"));
    } else {
      const stack = createEl("div", "ca-alert-stack");
      for (const f of flags) {
        const sev = String(f.severity || "info").toLowerCase();
        const itemEl = createEl(
          "div",
          "ca-alert-item ca-alert-" + sev,
          "[" + (f.severity || "info") + "] " + (f.detail || "") + " (+" + (f.points || 0) + ")"
        );
        stack.appendChild(itemEl);
      }
      flagBlock.appendChild(stack);
    }
    leftCol.appendChild(flagBlock);

    // 4-Way Cloud Reconciliation (Phase 3.5)
    const reconBlock = createEl("div", "ca-detail-block");
    const reconHead = createEl("h3", "", "外院差異比對（4 類檢核）");
    reconHead.appendChild(createEl("span", "ca-kpi-sub", purged ? "僅留彙總計數" : "即時比對"));
    reconBlock.appendChild(reconHead);

    const reconGrid = createEl("div", "ca-recon-grid");
    const counts = recon.counts || {};
    const dupMeds = Array.isArray(recon.duplicate_medications) ? recon.duplicate_medications : [];
    const unrecDiags = Array.isArray(recon.unrecorded_diagnoses) ? recon.unrecorded_diagnoses : [];
    const overdue = Array.isArray(recon.overdue_followups) ? recon.overdue_followups : [];
    const allergyDiffs = Array.isArray(recon.allergy_discrepancies) ? recon.allergy_discrepancies : [];

    reconGrid.appendChild(
      buildReconTile(
        "重複用藥 (ATC5)",
        dupMeds,
        counts.duplicate_medications !== undefined ? counts.duplicate_medications : dupMeds.length,
        true
      )
    );
    reconGrid.appendChild(
      buildReconTile(
        "外院未收錄診斷",
        unrecDiags,
        counts.unrecorded_diagnoses !== undefined ? counts.unrecorded_diagnoses : unrecDiags.length,
        false
      )
    );
    reconGrid.appendChild(
      buildReconTile(
        "慢病逾期追蹤",
        overdue,
        counts.overdue_followups !== undefined ? counts.overdue_followups : overdue.length,
        false
      )
    );
    reconGrid.appendChild(
      buildReconTile(
        "過敏紀錄差異",
        allergyDiffs,
        counts.allergy_discrepancies !== undefined ? counts.allergy_discrepancies : allergyDiffs.length,
        true
      )
    );
    reconBlock.appendChild(reconGrid);
    rightCol.appendChild(reconBlock);

    cols.appendChild(leftCol);
    cols.appendChild(rightCol);
    container.appendChild(cols);

    detailEl.classList.remove("ca-detail-empty");
    detailEl.replaceChildren(container);
  }

  function highlightActiveCard() {
    const cards = listEl.querySelectorAll(".ca-intake-card");
    for (const c of cards) {
      if (c.dataset.intakeId === activeIntakeId) {
        c.classList.add("is-active");
      } else {
        c.classList.remove("is-active");
      }
    }
  }

  async function loadDetail(intakeId) {
    try {
      const resp = await fetch("/api/clinic-assist/pre-intakes/" + encodeURIComponent(intakeId));
      const data = await resp.json();
      if (!resp.ok || !data.item) {
        detailEl.classList.add("ca-detail-empty");
        detailEl.replaceChildren(createEl("div", "", data.error || "載入詳情失敗"));
        return;
      }
      syncLeadForm(data.item);
      renderDetail(data.item);
    } catch (err) {
      detailEl.classList.add("ca-detail-empty");
      detailEl.replaceChildren(createEl("div", "", "連線錯誤: " + err.message));
    }
  }

  function renderList(items) {
    const keyword = searchInput ? searchInput.value.trim().toLowerCase() : "";
    const filtered = keyword
      ? items.filter(function (item) {
          const profile = item.patient_profile || {};
          const hay = [
            profile.name || "",
            item.chart_no || "",
            item.intake_id || "",
          ]
            .join(" ")
            .toLowerCase();
          return hay.indexOf(keyword) !== -1;
        })
      : items;

    countBadge.textContent = filtered.length + " 筆";
    if (filtered.length === 0) {
      listEl.replaceChildren(createEl("div", "ca-detail-empty", "目前無符合條件之候診資料"));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of filtered) {
      const profile = item.patient_profile || {};
      const score = item.score || {};
      const tier = score.tier || "routine";

      const card = createEl("div", "ca-intake-card ca-card-" + tier);
      card.dataset.intakeId = item.intake_id;
      if (item.intake_id === activeIntakeId) {
        card.classList.add("is-active");
      }

      const top = createEl("div", "ca-card-top");
      const nameWrap = createEl("div", "ca-card-name", profile.name || "未命名");
      top.appendChild(nameWrap);
      top.appendChild(createEl("span", "ca-tier-" + tier, (score.total_score || 0) + " 分"));
      card.appendChild(top);

      card.appendChild(createEl("div", "ca-card-chart", item.chart_no || item.intake_id));

      const meta = createEl(
        "div",
        "ca-card-meta",
        tierLabel(tier) + " ・ 來診 " + (score.visit_count || 0) + " 次 ・ " + (item.status || "ready")
      );
      card.appendChild(meta);

      card.addEventListener("click", function () {
        activeIntakeId = item.intake_id;
        activeLeadId = deriveLeadId(item);
        highlightActiveCard();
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
      allItems = data.items || [];
      statusBanner.textContent = "最後更新: " + new Date().toLocaleTimeString("zh-TW");
      renderList(allItems);
    } catch (err) {
      statusBanner.textContent = "連線錯誤: " + err.message;
    }
  }

  function renderConsultAdvice(data) {
    const wrap = createEl("div", "ca-alert-stack");
    wrap.appendChild(createEl("div", "ca-kpi-sub", "Consult ID: " + (data.consult_id || "-")));

    const advice = data.advice || {};
    if (data.cloud_records_purged || advice.cloud_records_purged) {
      wrap.appendChild(
        createEl(
          "div",
          "ca-alert-item ca-alert-warning",
          "注意：此病患健保雲端過敏／用藥明細已於前次看診後自動清除，請務必口頭覆核過敏史。"
        )
      );
    }

    const alerts = advice.safety_alerts || [];
    if (alerts.length === 0) {
      wrap.appendChild(createEl("div", "ca-alert-item ca-alert-info", "安全檢查：無過敏或交互作用衝突警示。"));
    } else {
      for (const a of alerts) {
        const sev = String(a.severity || "warning").toLowerCase();
        wrap.appendChild(
          createEl(
            "div",
            "ca-alert-item ca-alert-" + sev,
            "[" + (a.severity || "warning") + "] " + (a.message || a.detail || JSON.stringify(a))
          )
        );
      }
    }

    const pre = advice.presubmission || [];
    if (pre.length > 0) {
      for (const p of pre) {
        wrap.appendChild(
          createEl(
            "div",
            "ca-alert-item ca-alert-info",
            "健保事前預審：" + (p.message || p.detail || p.rule || JSON.stringify(p))
          )
        );
      }
    } else {
      wrap.appendChild(createEl("div", "ca-kpi-sub", "事前預審筆數：0 筆"));
    }

    consultAdviceEl.classList.remove("ca-detail-empty");
    consultAdviceEl.replaceChildren(wrap);
  }

  async function runAdvise() {
    setBadgeTone(consultStateBadge, "計算中...", "warn");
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
        setBadgeTone(consultStateBadge, "錯誤", "danger");
        consultAdviceEl.classList.add("ca-detail-empty");
        consultAdviceEl.replaceChildren(createEl("div", "", data.error || "輔助失敗"));
        return;
      }
      activeConsultId = data.consult_id;
      setBadgeTone(consultStateBadge, data.state || "advised", "ok");
      backfillBtn.disabled = false;
      renderConsultAdvice(data);
    } catch (err) {
      setBadgeTone(consultStateBadge, "連線錯誤", "danger");
      consultAdviceEl.classList.add("ca-detail-empty");
      consultAdviceEl.replaceChildren(createEl("div", "", err.message));
    }
  }

  async function runBackfill() {
    if (!activeConsultId) {
      return;
    }
    const machineId = (machineIdEl.value || "").trim();
    if (!machineId) {
      setBadgeTone(consultStateBadge, "請輸入 Machine ID", "warn");
      return;
    }
    setBadgeTone(consultStateBadge, "派發中...", "warn");
    try {
      const resp = await fetch(
        "/api/clinic-assist/consults/" + encodeURIComponent(activeConsultId) + "/backfill",
        {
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
        }
      );
      const data = await resp.json();
      if (!resp.ok) {
        setBadgeTone(consultStateBadge, "回填失敗: " + (data.error || resp.status), "danger");
        return;
      }
      setBadgeTone(consultStateBadge, data.state + " (" + data.his_job_id + ")", "ok");
    } catch (err) {
      setBadgeTone(consultStateBadge, "連線錯誤", "danger");
    }
  }

  function renderSafeReviewUrl(reviewUrl) {
    if (!reviewLinkBox) return;
    reviewLinkBox.replaceChildren();
    if (!reviewUrl || typeof reviewUrl !== "string") return;
    if (!reviewUrl.startsWith("/board?draftId=")) return;
    const link = document.createElement("a");
    link.href = reviewUrl;
    link.textContent = "開啟 CRM 預排草稿 (" + reviewUrl + ")";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    reviewLinkBox.appendChild(link);
  }

  function renderSelfpayAnalysis(ana) {
    const wrap = createEl("div", "");
    const grade = ana.estimated_tier || "C";

    const head = createEl("div", "ca-selfpay-head");
    head.appendChild(createEl("span", "ca-grade-badge ca-grade-" + grade, "自費接受度等級 " + grade));
    if (ana.acceptance_score !== undefined) {
      head.appendChild(createEl("span", "ca-kpi-sub", "評估分數：" + ana.acceptance_score));
    }
    wrap.appendChild(head);

    const recs = ana.recommended_items || ana.recommendations || [];
    if (Array.isArray(recs) && recs.length > 0) {
      const chipList = createEl("div", "ca-chip-list");
      for (const r of recs) {
        const title = typeof r === "string" ? r : (r.title || r.name || r.item_code || "");
        const price = typeof r === "object" && r.unit_price ? " NT$" + r.unit_price : "";
        chipList.appendChild(createEl("span", "ca-chip", title + price));
      }
      wrap.appendChild(chipList);
    }

    const scripts = createEl("div", "ca-script-grid");
    const docCard = createEl("div", "ca-script-card");
    docCard.appendChild(createEl("h4", "", "醫師診間溝通話術"));
    docCard.appendChild(createEl("p", "", ana.physician_script || "無建議話術"));
    scripts.appendChild(docCard);

    const counterCard = createEl("div", "ca-script-card");
    counterCard.appendChild(createEl("h4", "", "櫃檯／個管師跟進話術"));
    counterCard.appendChild(createEl("p", "", ana.counter_script || "無建議話術"));
    scripts.appendChild(counterCard);

    wrap.appendChild(scripts);
    analysisBox.classList.remove("ca-detail-empty");
    analysisBox.replaceChildren(wrap);
  }

  if (isSelfpayCheckbox && dtBackupBtn) {
    isSelfpayCheckbox.addEventListener("change", function () {
      dtBackupBtn.disabled = !isSelfpayCheckbox.checked;
    });
  }

  if (selfpayAnalyzeBtn && analysisBox) {
    selfpayAnalyzeBtn.addEventListener("click", async function () {
      if (!activeIntakeId) {
        analysisBox.classList.add("ca-detail-empty");
        analysisBox.replaceChildren(createEl("div", "", "請先從左側點選一位候診病患"));
        return;
      }
      analysisBox.classList.add("ca-detail-empty");
      analysisBox.replaceChildren(createEl("div", "", "自費分析運算中..."));
      try {
        const resp = await fetch("/api/clinic-assist/selfpay/analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ intake_id: activeIntakeId }),
        });
        const data = await resp.json();
        if (!resp.ok) {
          analysisBox.replaceChildren(createEl("div", "", "分析失敗: " + (data.error || resp.status)));
          return;
        }
        renderSelfpayAnalysis(data.analysis || {});
      } catch (_err) {
        analysisBox.replaceChildren(createEl("div", "", "分析請求失敗"));
      }
    });
  }

  if (leadSaveBtn && syncBadge) {
    leadSaveBtn.addEventListener("click", async function () {
      if (!activeLeadId) {
        setBadgeTone(syncBadge, "請先選取病患", "warn");
        return;
      }
      try {
        const resp = await fetch("/api/clinic-assist/leads/" + encodeURIComponent(activeLeadId), {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            is_selfpay_patient: isSelfpayCheckbox && isSelfpayCheckbox.checked ? 1 : 0,
            lead_status: leadStatusSelect ? leadStatusSelect.value : "new",
            crm_chart_no: crmChartInput ? crmChartInput.value.trim() || null : null,
            cloud_patient_id: cloudPatientInput ? cloudPatientInput.value.trim() || null : null,
          }),
        });
        const data = await resp.json();
        if (resp.ok) {
          setBadgeTone(syncBadge, "已儲存設定", "ok");
        } else {
          setBadgeTone(syncBadge, "儲存失敗: " + (data.error || resp.status), "danger");
        }
      } catch (_err) {
        setBadgeTone(syncBadge, "儲存請求失敗", "danger");
      }
    });
  }

  if (dtBackupBtn && syncBadge) {
    dtBackupBtn.addEventListener("click", async function () {
      if (!activeLeadId) {
        setBadgeTone(syncBadge, "請先選取病患", "warn");
        return;
      }
      try {
        const resp = await fetch("/api/clinic-assist/sync/doctor-toolbox/backup", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lead_id: activeLeadId }),
        });
        const data = await resp.json();
        if (resp.ok) {
          setBadgeTone(syncBadge, "備份狀態: " + (data.status || "ok"), "ok");
        } else {
          setBadgeTone(syncBadge, "備份失敗: " + (data.error || resp.status), "danger");
        }
      } catch (_err) {
        setBadgeTone(syncBadge, "備份請求失敗", "danger");
      }
    });
  }

  if (crmIntakeBtn && syncBadge) {
    crmIntakeBtn.addEventListener("click", async function () {
      if (!activeLeadId) {
        setBadgeTone(syncBadge, "請先選取病患", "warn");
        return;
      }
      try {
        const resp = await fetch("/api/clinic-assist/sync/crm/intake", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            lead_id: activeLeadId,
            facts: { anatomyRegion: "EXTREMITIES_MSK", specialty: "WESTERN" },
          }),
        });
        const data = await resp.json();
        if (resp.ok) {
          setBadgeTone(syncBadge, "CRM Intake: " + (data.status || "ok"), "ok");
        } else {
          setBadgeTone(syncBadge, "CRM 失敗: " + (data.error || resp.status), "danger");
        }
      } catch (_err) {
        setBadgeTone(syncBadge, "CRM Intake 請求失敗", "danger");
      }
    });
  }

  if (crmPreschedBtn && syncBadge) {
    crmPreschedBtn.addEventListener("click", async function () {
      if (!activeLeadId) {
        setBadgeTone(syncBadge, "請先選取病患", "warn");
        return;
      }
      try {
        const resp = await fetch("/api/clinic-assist/sync/crm/preschedule", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            lead_id: activeLeadId,
            spec: {
              sourceChannel: "ELC_DESKTOP_UIA",
              triggerMode: "MANUAL_ASSIST",
              category: "APPOINTMENT",
              intentCertainty: "CONFIRMED",
              itemLabel: "自費療程門診評估",
              confidence: 0.85,
            },
          }),
        });
        const data = await resp.json();
        if (resp.ok) {
          setBadgeTone(syncBadge, "預排草稿: " + (data.status || "ok"), "ok");
        } else {
          setBadgeTone(syncBadge, "預排失敗: " + (data.error || resp.status), "danger");
        }
        if (data.reviewUrl) {
          renderSafeReviewUrl(data.reviewUrl);
        }
      } catch (_err) {
        setBadgeTone(syncBadge, "CRM 預排請求失敗", "danger");
      }
    });
  }

  async function loadPhase4Status() {
    const nhi6El = document.getElementById("ca-nhi6-status");
    const catEl = document.getElementById("ca-catalog-count");
    if (nhi6El) {
      try {
        const res = await fetch("/api/clinic-assist/nhi6/health");
        const data = await res.json();
        if (data.reachable) {
          setPillTone(nhi6El, "健保 6.0：已連線", "ok");
        } else if (data.enabled) {
          setPillTone(nhi6El, "健保 6.0：未連線", "warn");
        } else {
          setPillTone(nhi6El, "健保 6.0：停用", "neutral");
        }
      } catch (_e) {
        setPillTone(nhi6El, "健保 6.0：讀取失敗", "danger");
      }
    }
    if (catEl) {
      try {
        const res = await fetch("/api/clinic-assist/catalog/selfpay");
        const data = await res.json();
        setPillTone(catEl, "自費目錄：" + String(data.count || 0) + " 項", "ok");
      } catch (_e) {
        setPillTone(catEl, "自費目錄：讀取失敗", "danger");
      }
    }
  }

  async function loadPhase7LearningStatus() {
    if (!learningStatusEl) return;
    try {
      const res = await fetch("/api/clinic-assist/learning/summary");
      const data = await res.json();
      if (!res.ok) {
        setPillTone(learningStatusEl, "自學習：待就緒", "neutral");
        return;
      }
      const total = data.total_events || 0;
      const active = data.active_model;
      if (active && active.version) {
        setPillTone(learningStatusEl, "自學習：" + active.version + "（" + total + " 筆）", "ok");
      } else {
        setPillTone(learningStatusEl, "自學習：冷啟動（" + total + " 筆）", "neutral");
      }
    } catch (_e) {
      setPillTone(learningStatusEl, "自學習：無法讀取", "warn");
    }
  }

  if (learningTrainBtn) {
    learningTrainBtn.addEventListener("click", async function () {
      learningTrainBtn.disabled = true;
      setPillTone(learningStatusEl, "自學習：啟動背景訓練...", "warn");
      try {
        const res = await fetch("/api/clinic-assist/learning/train", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const data = await res.json();
        if (res.status === 202) {
          setPillTone(learningStatusEl, "自學習：訓練排程中 (" + (data.job_id || "job") + ")", "ok");
        } else if (res.status === 409) {
          setPillTone(learningStatusEl, "自學習：已有訓練進行中", "warn");
        } else {
          setPillTone(learningStatusEl, "自學習：" + (data.error || res.status), "danger");
        }
      } catch (_e) {
        setPillTone(learningStatusEl, "自學習：訓練觸發失敗", "danger");
      } finally {
        learningTrainBtn.disabled = false;
      }
    });
  }

  dateInput.value = todayTaipeiISO();
  refreshBtn.addEventListener("click", function () {
    loadList();
    loadPhase4Status();
    loadPhase7LearningStatus();
  });
  tierSelect.addEventListener("change", loadList);
  dateInput.addEventListener("change", loadList);
  if (searchInput) {
    searchInput.addEventListener("input", function () {
      renderList(allItems);
    });
  }
  adviseBtn.addEventListener("click", runAdvise);
  backfillBtn.addEventListener("click", runBackfill);

  loadList();
  loadPhase4Status();
  loadPhase7LearningStatus();

  // Phase 10: Rationality Gate, Handoff Engine & Clinical Self-Pay Companion (DOM safe)
  var p10AuditBtn = document.getElementById("ca-rationality-audit-btn");
  var p10LightBadge = document.getElementById("ca-rationality-light");
  var p10FindingsList = document.getElementById("ca-rationality-findings-list");
  var p10AcceptBtn = document.getElementById("ca-rationality-accept-btn");
  var p10OverrideBtn = document.getElementById("ca-rationality-override-btn");
  var p10HandoffGenBtn = document.getElementById("ca-handoff-generate-btn");
  var p10HandoffCopyBtn = document.getElementById("ca-handoff-copy-btn");
  var p10HandoffHisBtn = document.getElementById("ca-handoff-his-btn");
  var p10HandoffCrmBtn = document.getElementById("ca-handoff-crm-btn");
  var p10HandoffPre = document.getElementById("ca-handoff-preview");
  var p10CompanionList = document.getElementById("ca-selfpay-companion-list");
  var lastAuditId = "";
  var lastHandoffId = "";

  function getSelectedPatientKey() {
    if (typeof activeIntakeId === "undefined" || !activeIntakeId) return "";
    var found = (allItems || []).find(function (it) { return it.intake_id === activeIntakeId; });
    return found && (found.patient_key || found.patientKey) ? (found.patient_key || found.patientKey) : "";
  }

  function clearNode(node) {
    if (!node) return;
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function getSelectedLeadBinding() {
    if (typeof activeIntakeId === "undefined" || !activeIntakeId) return { lead_id: "", crm_chart_no: "" };
    var found = (allItems || []).find(function (it) { return it.intake_id === activeIntakeId; });
    if (!found) return { lead_id: "", crm_chart_no: "" };
    var lead = found.lead || found;
    return {
      lead_id: String(lead.lead_id || found.lead_id || ""),
      crm_chart_no: String(lead.crm_chart_no || found.crm_chart_no || "")
    };
  }

  function sendCompanionFeedback(itemKey, accepted) {
    var pk = getSelectedPatientKey();
    var refId = (typeof activeIntakeId !== "undefined" && activeIntakeId) ? activeIntakeId : pk;
    if (!refId || !itemKey) return;
    fetch("/api/clinic-assist/selfpay/companion/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_ref_id: refId,
        item_key: itemKey,
        accepted: Boolean(accepted)
      })
    });
  }

  function appendCompanionFeedbackButtons(li, itemKey) {
    if (!itemKey) return;
    var acceptBtn = document.createElement("button");
    acceptBtn.type = "button";
    acceptBtn.className = "ca-btn";
    acceptBtn.textContent = "採納";
    acceptBtn.addEventListener("click", function () { sendCompanionFeedback(itemKey, true); });
    var skipBtn = document.createElement("button");
    skipBtn.type = "button";
    skipBtn.className = "ca-btn";
    skipBtn.textContent = "略過";
    skipBtn.addEventListener("click", function () { sendCompanionFeedback(itemKey, false); });
    li.appendChild(document.createTextNode(" "));
    li.appendChild(acceptBtn);
    li.appendChild(document.createTextNode(" "));
    li.appendChild(skipBtn);
  }

  function renderSelfPayCompanion(catalogItems, literatureItems) {
    if (!p10CompanionList) return;
    clearNode(p10CompanionList);
    (catalogItems || []).forEach(function (item) {
      var li = document.createElement("li");
      var key = String(item.item_code || item.name || "");
      li.textContent = "[本院白名單] " + (item.name || item.item_code || "");
      appendCompanionFeedbackButtons(li, key);
      p10CompanionList.appendChild(li);
    });
    (literatureItems || []).slice(0, 2).forEach(function (item) {
      var li = document.createElement("li");
      var key = String(item.item_code || item.name || "");
      li.textContent = "[非本院常備（需外購／轉介）] " + (item.name || "") + " - " + (item.rationale || "");
      appendCompanionFeedbackButtons(li, key);
      p10CompanionList.appendChild(li);
    });
  }

  if (p10AuditBtn) {
    p10AuditBtn.addEventListener("click", function () {
        var pk = getSelectedPatientKey();
      if (!pk) return;
      fetch("/api/clinic-assist/rationality/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ patient_key: pk, visit_date: dateInput.value || todayTaipeiISO() })
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (data && data.result) {
          lastAuditId = data.result.audit_id || "";
          if (p10LightBadge) p10LightBadge.textContent = data.result.overall_light || "GREEN";
          clearNode(p10FindingsList);
          (data.result.rule_findings || []).forEach(function (f) {
            var li = document.createElement("li");
            li.textContent = "[" + (f.severity || "INFO") + "] " + (f.message || "");
            p10FindingsList.appendChild(li);
          });
        }
      });
    });
  }

  function sendRationalityDecision(decision) {
    if (!lastAuditId) return;
    fetch("/api/clinic-assist/rationality/" + encodeURIComponent(lastAuditId) + "/decision", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision: decision })
    });
  }

  if (p10AcceptBtn) p10AcceptBtn.addEventListener("click", function () { sendRationalityDecision("accepted"); });
  if (p10OverrideBtn) p10OverrideBtn.addEventListener("click", function () { sendRationalityDecision("overridden"); });

  if (p10HandoffGenBtn) {
    p10HandoffGenBtn.addEventListener("click", function () {
        var pk = getSelectedPatientKey();
      if (!pk) return;
      fetch("/api/clinic-assist/handoffs/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ patient_key: pk, visit_date: dateInput.value || todayTaipeiISO() })
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (data && data.handoff) {
          lastHandoffId = data.handoff.handoff_id || "";
          if (p10HandoffPre) p10HandoffPre.textContent = JSON.stringify(data.handoff, null, 2);
        }
      });
    });
  }

  if (p10HandoffCopyBtn && p10HandoffPre) {
    p10HandoffCopyBtn.addEventListener("click", function () {
      if (navigator.clipboard && p10HandoffPre.textContent) {
        navigator.clipboard.writeText(p10HandoffPre.textContent);
      }
    });
  }

  function dispatchHandoff(action) {
    if (!lastHandoffId) return;
    var pk = getSelectedPatientKey();
    var payload = { action: action, patient_key: pk };
    if (action === "crm_preschedule") {
      var binding = getSelectedLeadBinding();
      if (!binding.lead_id && !binding.crm_chart_no) {
        if (p10HandoffPre) p10HandoffPre.textContent = "尚未綁定 CRM 假名病歷號（Fail-Closed）";
        return;
      }
      if (binding.lead_id) payload.lead_id = binding.lead_id;
      if (binding.crm_chart_no) payload.crm_chart_no = binding.crm_chart_no;
      payload.dry_run = true;
    }
    fetch("/api/clinic-assist/handoffs/" + encodeURIComponent(lastHandoffId) + "/dispatch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
  }

  var p10HandoffAcceptBtn = document.getElementById("ca-handoff-accept-btn");
  var p10CompanionBtn = document.getElementById("ca-selfpay-companion-btn");
  if (p10HandoffAcceptBtn) p10HandoffAcceptBtn.addEventListener("click", function () { dispatchHandoff("accept"); });
  if (p10HandoffHisBtn) p10HandoffHisBtn.addEventListener("click", function () { dispatchHandoff("his_writeback"); });
  if (p10HandoffCrmBtn) p10HandoffCrmBtn.addEventListener("click", function () { dispatchHandoff("crm_preschedule"); });
  if (p10CompanionBtn) {
    p10CompanionBtn.addEventListener("click", function () {
      var pk = getSelectedPatientKey();
      fetch("/api/clinic-assist/selfpay/companion", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ intake_id: (typeof activeIntakeId !== "undefined" ? activeIntakeId : ""), patient_key: pk })
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (data && data.ok) {
          renderSelfPayCompanion(data.clinic_catalog || [], data.literature_non_formulary || []);
        }
      });
    });
  }
  if (p10CompanionList) renderSelfPayCompanion([], []);
})();
