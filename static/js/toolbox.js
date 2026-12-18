(function () {
  "use strict";

  var state = {
    profile: { stage: "toolbox_b1", nhi_enabled: false, allowed_record_scopes: ["selfpay"] },
    encounters: [],
    activeCycleId: null,
    activeBundle: null,
    eventSource: null,
    sseRetries: 0,
    maxSseRetries: 3,
    retryTimer: null,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function showBanner(msg) {
    var banner = el("statusBanner");
    if (!banner) return;
    if (!msg) {
      banner.textContent = "";
      banner.classList.add("is-hidden");
      return;
    }
    banner.textContent = msg;
    banner.classList.remove("is-hidden");
  }

  async function apiJson(url, options) {
    var resp = await fetch(url, options || {});
    var data = await resp.json().catch(function () {
      return {};
    });
    if (!resp.ok) {
      throw new Error(data.error || data.message || ("HTTP " + resp.status));
    }
    return data;
  }

  function applyProfile(profile) {
    state.profile = profile || state.profile;
    var isB2 = Boolean(state.profile.nhi_enabled);
    var badge = el("stageBadge");
    var toggleBtn = el("toggleStageBtn");
    if (badge) {
      badge.textContent = isB2 ? "B2 健保＋自費並行" : "B1 自費先行";
      badge.classList.toggle("tb-badge-b2", isB2);
      badge.classList.toggle("tb-badge-b1", !isB2);
    }
    if (toggleBtn) {
      toggleBtn.textContent = isB2 ? "切換回 B1 自費先行" : "切換至 B2 健保＋自費並行";
    }
    var b2Nodes = document.querySelectorAll('[data-stage-b2="true"]');
    for (var i = 0; i < b2Nodes.length; i += 1) {
      b2Nodes[i].classList.toggle("is-hidden", !isB2);
    }
  }

  async function loadProfile() {
    var data = await apiJson("/api/toolbox/profile");
    applyProfile(data.profile);
  }

  async function toggleStage() {
    var nextStage = state.profile.nhi_enabled ? "toolbox_b1" : "toolbox_b2";
    var data = await apiJson("/api/toolbox/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stage: nextStage }),
    });
    applyProfile(data.profile);
    showBanner("已切換至 " + (data.profile.nhi_enabled ? "B2 健保＋自費並行" : "B1 自費先行"));
  }

  function renderEncounters() {
    var list = el("encounterList");
    var countEl = el("encounterCount");
    if (!list) return;
    clearChildren(list);
    if (countEl) {
      countEl.textContent = String(state.encounters.length);
    }
    state.encounters.forEach(function (item) {
      var li = document.createElement("li");
      li.className = "tb-encounter-item";
      if (item.cycle_id === state.activeCycleId) {
        li.classList.add("is-active");
      }
      var title = document.createElement("div");
      title.className = "tb-encounter-id";
      title.textContent = item.cycle_id;

      var meta = document.createElement("div");
      meta.className = "tb-encounter-meta";
      meta.textContent = [
        item.state || "unknown",
        item.brain_status || "pending",
        item.toolbox_committed ? "已封存(" + (item.toolbox_record_scope || "selfpay") + ")" : "未封存",
      ].join(" · ");

      li.appendChild(title);
      li.appendChild(meta);
      li.addEventListener("click", function () {
        selectEncounter(item.cycle_id);
      });
      list.appendChild(li);
    });
  }

  async function loadEncounters() {
    var data = await apiJson("/api/live/encounters?limit=20");
    state.encounters = Array.isArray(data.encounters) ? data.encounters : [];
    renderEncounters();
    if (!state.activeCycleId && state.encounters.length > 0) {
      await selectEncounter(state.encounters[0].cycle_id);
    }
  }

  function renderSoap(soap) {
    var s = soap && typeof soap === "object" ? soap : {};
    el("soapS").textContent = s.S || s.subjective || "-";
    el("soapO").textContent = s.O || s.objective || "-";
    el("soapA").textContent = s.A || s.assessment || "-";
    el("soapP").textContent = s.P || s.plan || "-";
  }

  function renderRationality(rationality) {
    var box = el("rationalityFindings");
    var lightEl = el("auditLightBadge");
    clearChildren(box);
    var rat = rationality && typeof rationality === "object" ? rationality : {};
    if (lightEl) {
      lightEl.textContent = rat.overall_light || "-";
    }
    var findings = [];
    if (Array.isArray(rat.rule_findings)) findings = findings.concat(rat.rule_findings);
    if (Array.isArray(rat.llm_findings)) findings = findings.concat(rat.llm_findings);
    if (findings.length === 0) {
      var empty = document.createElement("div");
      empty.className = "tb-muted";
      empty.textContent = "尚無異常提醒";
      box.appendChild(empty);
      return;
    }
    findings.forEach(function (f) {
      var row = document.createElement("div");
      row.className = "tb-item-row";
      row.textContent = typeof f === "string" ? f : (f.message || f.title || JSON.stringify(f));
      box.appendChild(row);
    });
  }

  function renderHandoff(handoff) {
    var box = el("handoffBody");
    var idLabel = el("handoffIdLabel");
    clearChildren(box);
    var h = handoff && typeof handoff === "object" ? handoff : {};
    if (idLabel) {
      idLabel.textContent = h.handoff_id ? "ID: " + h.handoff_id : "-";
    }
    var sections = [
      ["今日處置", h.today_procedures],
      ["後續計畫", h.future_plan],
      ["下次追蹤", h.next_visit_checklist],
      ["紅旗警示", h.red_flag_warnings],
    ];
    var hasAny = false;
    sections.forEach(function (pair) {
      var arr = Array.isArray(pair[1]) ? pair[1] : [];
      if (arr.length > 0) {
        hasAny = true;
        var row = document.createElement("div");
        row.className = "tb-item-row";
        row.textContent = pair[0] + "：" + arr.join("、");
        box.appendChild(row);
      }
    });
    if (!hasAny) {
      var empty = document.createElement("div");
      empty.className = "tb-muted";
      empty.textContent = h.summary || h.note || "尚無交班摘要";
      box.appendChild(empty);
    }
  }

  function renderSelfpay(selfpay) {
    var box = el("selfpayList");
    var countEl = el("selfpayCountLabel");
    clearChildren(box);
    var sp = selfpay && typeof selfpay === "object" ? selfpay : {};
    var items = sp.items || sp.recommendations || sp.catalog_recommendations || sp.literature_recommendations || [];
    if (!Array.isArray(items)) items = [];
    if (countEl) {
      countEl.textContent = items.length + " 項";
    }
    if (items.length === 0) {
      var empty = document.createElement("div");
      empty.className = "tb-muted";
      empty.textContent = "尚無自費建議項目";
      box.appendChild(empty);
      return;
    }
    items.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "tb-item-row";
      var label = document.createElement("span");
      var itemKey = item.item_key || item.key || item.code || item.name || "unknown";
      label.textContent = item.title || item.name || itemKey;

      var btnWrap = document.createElement("div");
      var acceptBtn = document.createElement("button");
      acceptBtn.type = "button";
      acceptBtn.className = "tb-btn tb-btn-primary";
      acceptBtn.textContent = "採納";
      acceptBtn.addEventListener("click", function () {
        postAction({
          action: "selfpay_feedback",
          item_key: itemKey,
          source_ref_id: state.activeCycleId,
          patient_key: state.activeBundle ? state.activeBundle.patient_key : undefined,
          accepted: true,
        });
      });

      var rejectBtn = document.createElement("button");
      rejectBtn.type = "button";
      rejectBtn.className = "tb-btn tb-btn-secondary";
      rejectBtn.textContent = "略過";
      rejectBtn.addEventListener("click", function () {
        postAction({
          action: "selfpay_feedback",
          item_key: itemKey,
          source_ref_id: state.activeCycleId,
          patient_key: state.activeBundle ? state.activeBundle.patient_key : undefined,
          accepted: false,
        });
      });

      btnWrap.appendChild(acceptBtn);
      btnWrap.appendChild(rejectBtn);
      row.appendChild(label);
      row.appendChild(btnWrap);
      box.appendChild(row);
    });
  }

  async function selectEncounter(cycleId) {
    state.activeCycleId = cycleId;
    renderEncounters();
    var data = await apiJson("/api/live/encounter/" + encodeURIComponent(cycleId) + "/decision-bundle");
    var bundle = data.bundle || data;
    state.activeBundle = bundle;

    el("emptyState").classList.add("is-hidden");
    el("bundleView").classList.remove("is-hidden");
    el("activeCycleLabel").textContent = "Cycle: " + cycleId;
    el("activeStateBadge").textContent = bundle.brain_status || "pending";

    renderSoap(bundle.soap);
    renderRationality(bundle.rationality);
    renderHandoff(bundle.handoff);
    renderSelfpay(bundle.selfpay);
  }

  async function postAction(payload) {
    if (!state.activeCycleId) {
      showBanner("請先選擇看診循環");
      return;
    }
    try {
      var data = await apiJson(
        "/api/live/encounter/" + encodeURIComponent(state.activeCycleId) + "/action",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      showBanner("操作成功：" + (data.action || payload.action));
      await loadEncounters();
      await selectEncounter(state.activeCycleId);
    } catch (err) {
      showBanner("操作失敗：" + err.message);
    }
  }

  function connectSse() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    var sseEl = el("sseStatus");
    if (sseEl) sseEl.textContent = "SSE 連線中…";

    var es = new EventSource("/api/live/events?mode=doctor_toolbox");
    state.eventSource = es;

    es.onopen = function () {
      state.sseRetries = 0;
      if (sseEl) sseEl.textContent = "SSE 已連線";
    };

    var refreshEvents = ["cycle_recording", "soap_ready", "brain_ready", "toolbox_committed", "his_writeback_queued"];
    refreshEvents.forEach(function (evName) {
      es.addEventListener(evName, function (ev) {
        var payload = {};
        try {
          payload = JSON.parse((ev && ev.data) || "{}");
        } catch (_) {}
        loadEncounters()
          .then(function () {
            if (evName === "brain_ready" && payload.cycle_id) {
              return selectEncounter(payload.cycle_id);
            }
            return null;
          })
          .catch(function () {});
      });
    });

    es.onerror = function () {
      es.close();
      state.eventSource = null;
      if (state.sseRetries < state.maxSseRetries) {
        state.sseRetries += 1;
        var delayMs = state.sseRetries * 2000;
        if (sseEl) sseEl.textContent = "SSE 重連中 (" + state.sseRetries + ")…";
        state.retryTimer = window.setTimeout(connectSse, delayMs);
      } else {
        if (sseEl) sseEl.textContent = "即時串流暫忙，可手動重整";
        showBanner("即時串流暫忙，可手動重整");
      }
    };
  }

  function bindEvents() {
    el("toggleStageBtn").addEventListener("click", function () {
      toggleStage().catch(function (err) {
        showBanner("切換失敗：" + err.message);
      });
    });
    el("refreshBtn").addEventListener("click", function () {
      loadEncounters().catch(function (err) {
        showBanner("重整失敗：" + err.message);
      });
    });
    el("rerunBrainBtn").addEventListener("click", function () {
      postAction({
        action: "rerun_brain",
        soap: state.activeBundle ? state.activeBundle.soap : undefined,
      });
    });
    el("commitSelfpayBtn").addEventListener("click", function () {
      postAction({
        action: "commit_toolbox_record",
        record_scope: "selfpay",
        actor: "doctor_toolbox",
        crm_chart_no: el("crmChartNoInput").value.trim() || undefined,
        include_handoff: true,
      });
    });
    el("commitParallelBtn").addEventListener("click", function () {
      postAction({
        action: "commit_toolbox_record",
        record_scope: "parallel",
        actor: "doctor_toolbox",
        crm_chart_no: el("crmChartNoInput").value.trim() || undefined,
        include_handoff: true,
      });
    });
    el("auditAcceptBtn").addEventListener("click", function () {
      var rat = state.activeBundle && state.activeBundle.rationality;
      postAction({
        action: "audit_decision",
        audit_id: rat ? rat.audit_id : "",
        decision: "accepted",
      });
    });
    el("auditOverrideBtn").addEventListener("click", function () {
      var rat = state.activeBundle && state.activeBundle.rationality;
      postAction({
        action: "audit_decision",
        audit_id: rat ? rat.audit_id : "",
        decision: "overridden",
        override_reason: el("overrideReasonInput").value.trim() || undefined,
      });
    });
    el("handoffAcceptBtn").addEventListener("click", function () {
      var h = state.activeBundle && state.activeBundle.handoff;
      postAction({
        action: "handoff_accept",
        handoff_id: h ? h.handoff_id : "",
        patient_key: state.activeBundle ? state.activeBundle.patient_key : undefined,
        accepted: true,
      });
    });
    el("handoffCrmBtn").addEventListener("click", function () {
      var h = state.activeBundle && state.activeBundle.handoff;
      postAction({
        action: "handoff_crm_preschedule",
        handoff_id: h ? h.handoff_id : "",
        patient_key: state.activeBundle ? state.activeBundle.patient_key : undefined,
        crm_chart_no: el("crmChartNoInput").value.trim(),
        dry_run: true,
      });
    });

    window.addEventListener("beforeunload", function () {
      if (state.retryTimer) {
        window.clearTimeout(state.retryTimer);
      }
      if (state.eventSource) {
        state.eventSource.close();
        state.eventSource = null;
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindEvents();
    loadProfile()
      .then(loadEncounters)
      .catch(function (err) {
        showBanner("初始化失敗：" + err.message);
      });
    connectSse();
  });
})();
