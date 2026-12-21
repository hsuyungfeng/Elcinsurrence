/* Clinical Decision Brain (Tab 5) - Fully Automatic Live Board, Pure DOM, Zero innerHTML, CSP-compliant */
(function () {
  'use strict';

  const state = {
    patientKey: '',
    visitDate: new Date().toISOString().slice(0, 10),
    sourceLabel: '自動監聽中',
    cycleId: null,
    soap: { s: '', o: '', a: '', p: '' },
    diagnoses: [],
    proposedOrders: [],
    rationalityResult: null,
    handoffSheet: null,
    selfpayResult: null,
    lastArchiveVersion: null,
    runningAuto: false
  };

  let liveEventSource = null;

  function el(tag, className, textContent) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (textContent !== undefined && textContent !== null) {
      node.textContent = String(textContent);
    }
    return node;
  }

  function clearNode(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  async function apiJson(url, method, body) {
    const opts = {
      method: method || 'GET',
      headers: { 'Content-Type': 'application/json' }
    };
    if (body !== undefined) {
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const msg = data.message || data.error || ('HTTP ' + resp.status);
      throw new Error(msg);
    }
    return data;
  }

  function updateContextBar() {
    const badge = document.getElementById('brainSourceBadge');
    const summary = document.getElementById('brainPatientSummary');
    const dateInput = document.getElementById('brainVisitDate');
    if (badge) {
      const verTag = state.lastArchiveVersion ? '｜已自動歸檔 v' + state.lastArchiveVersion : '';
      badge.textContent = (state.sourceLabel || '自動監聽中') + verTag;
    }
    if (dateInput && state.visitDate) dateInput.value = state.visitDate;
    if (summary) {
      if (!state.patientKey) {
        summary.textContent = '等待系統自動完成病患分析，畫面將即時更新（全自動，無須手動操作）。';
      } else {
        const dxCount = state.diagnoses.length;
        const ordCount = state.proposedOrders.length;
        summary.textContent = '病患識別：' + state.patientKey + '｜診斷碼 ' + dxCount + ' 筆｜處方醫令 ' + ordCount + ' 筆';
      }
    }
  }

  function setStatusBadge(id, level, text) {
    const node = document.getElementById(id);
    if (!node) return;
    node.className = 'brain-status-badge brain-badge-' + (level || 'neutral');
    node.textContent = text;
  }

  function resetCardsForNextPatient(hintText) {
    const msg = hintText || '新病患看診中，系統分析完成後將自動更新...';
    state.rationalityResult = null;
    state.handoffSheet = null;
    state.selfpayResult = null;
    state.lastArchiveVersion = null;
    setStatusBadge('brainRationalityBadge', 'neutral', '分析中...');
    setStatusBadge('brainHandoffBadge', 'neutral', '分析中...');
    setStatusBadge('brainSelfpayBadge', 'neutral', '分析中...');
    ['brainRationalityBody', 'brainHandoffBody', 'brainSelfpayBody'].forEach((id) => {
      const body = document.getElementById(id);
      if (!body) return;
      clearNode(body);
      body.appendChild(el('p', 'brain-empty-hint', msg));
    });
    updateContextBar();
  }

  function renderRationality(result) {
    const body = document.getElementById('brainRationalityBody');
    if (!body) return;
    clearNode(body);
    state.rationalityResult = result || null;

    if (!result || typeof result !== 'object') {
      setStatusBadge('brainRationalityBadge', 'neutral', '無檢核資料');
      body.appendChild(el('p', 'brain-empty-hint', '尚無處方合理性檢核結果。'));
      return;
    }

    const status = String(result.overall_light || result.overall_status || result.status || 'green').toLowerCase();
    if (status === 'red' || status === 'high') {
      setStatusBadge('brainRationalityBadge', 'red', '🔴 高風險異常');
    } else if (status === 'yellow' || status === 'warning') {
      setStatusBadge('brainRationalityBadge', 'yellow', '🟡 需注意覆核');
    } else {
      setStatusBadge('brainRationalityBadge', 'green', '🟢 處方合理');
    }

    const findings = Array.isArray(result.findings)
      ? result.findings
      : (Array.isArray(result.rule_findings) ? result.rule_findings : []);
    if (findings.length === 0) {
      body.appendChild(el('p', 'brain-empty-hint', '未發現處方或照護計畫異常。'));
    } else {
      findings.forEach((f) => {
        const sev = String(f.severity || 'yellow').toLowerCase();
        const sevCls = sev === 'red' || sev === 'high' ? 'sev-red' : (sev === 'green' || sev === 'low' ? 'sev-green' : 'sev-yellow');
        const item = el('div', 'brain-finding-item ' + sevCls);
        item.appendChild(el('div', 'brain-finding-title', f.title || f.code || f.rule_name || '檢核項目'));
        item.appendChild(el('div', 'brain-finding-detail', f.message || f.reason || f.suggestion || ''));
        body.appendChild(item);
      });
    }
  }

  function renderHandoff(handoff) {
    const body = document.getElementById('brainHandoffBody');
    if (!body) return;
    clearNode(body);
    state.handoffSheet = handoff || null;

    if (!handoff || typeof handoff !== 'object') {
      setStatusBadge('brainHandoffBadge', 'neutral', '尚無交班本');
      body.appendChild(el('p', 'brain-empty-hint', '尚無跨次交班本資料。'));
      return;
    }

    setStatusBadge('brainHandoffBadge', 'green', '已自動生成');

    const sections = [
      ['就醫重點摘要', handoff.summary || handoff.summary_text || handoff.handoff_text],
      ['用藥追蹤與異動', handoff.medication_changes || handoff.today_procedures],
      ['後續治療計畫', handoff.future_plan],
      ['下次追蹤待辦', handoff.next_visit_checklist || handoff.follow_up_items],
      ['臨床警示紅旗', handoff.red_flags || handoff.red_flag_warnings]
    ];

    let renderedAny = false;
    sections.forEach(([title, val]) => {
      if (!val || (Array.isArray(val) && val.length === 0)) return;
      renderedAny = true;
      const sec = el('div', 'brain-handoff-section');
      sec.appendChild(el('div', 'brain-handoff-heading', title));
      const text = Array.isArray(val) ? val.map((x) => '• ' + String(x)).join('\n') : String(val);
      sec.appendChild(el('p', 'brain-handoff-text', text));
      body.appendChild(sec);
    });

    if (!renderedAny) {
      body.appendChild(el('p', 'brain-empty-hint', '本次無特殊跨次交班提醒。'));
    }
  }

  function renderSelfpayGroup(container, title, items) {
    container.appendChild(el('div', 'brain-group-title', title));
    if (!items || items.length === 0) {
      container.appendChild(el('p', 'brain-empty-hint', '無符合項目。'));
      return;
    }
    items.forEach((item) => {
      const row = el('div', 'brain-selfpay-item');
      const info = el('div', 'brain-selfpay-info');
      info.appendChild(el('div', 'brain-selfpay-name', item.name || item.item_name || item.item_key || '自費品項'));
      info.appendChild(el('div', 'brain-selfpay-reason', item.reason || item.rationale || item.description || ''));
      row.appendChild(info);
      container.appendChild(row);
    });
  }

  function renderSelfpay(data) {
    const body = document.getElementById('brainSelfpayBody');
    if (!body) return;
    clearNode(body);
    state.selfpayResult = data || null;

    if (!data || typeof data !== 'object') {
      setStatusBadge('brainSelfpayBadge', 'neutral', '無互補建議');
      body.appendChild(el('p', 'brain-empty-hint', '尚無自費與健保互補分析結果。'));
      return;
    }

    const catalog = Array.isArray(data.clinic_catalog)
      ? data.clinic_catalog
      : (Array.isArray(data.catalog_recommendations) ? data.catalog_recommendations : []);
    const lit = Array.isArray(data.literature_non_formulary)
      ? data.literature_non_formulary.slice(0, 2)
      : (Array.isArray(data.literature_recommendations) ? data.literature_recommendations.slice(0, 2) : []);

    setStatusBadge('brainSelfpayBadge', 'green', '院內 ' + catalog.length + ' / 文獻 ' + lit.length);
    renderSelfpayGroup(body, '🏥 本院白名單主力品項', catalog);
    renderSelfpayGroup(body, '📚 非本院常備／文獻補充（≤ 2 項）', lit);
  }

  function applyDecisionBundle(bundle) {
    if (!bundle || typeof bundle !== 'object') return;
    if (bundle.patient_key) state.patientKey = String(bundle.patient_key);
    if (bundle.visit_date) state.visitDate = String(bundle.visit_date);
    if (bundle.cycle_id) state.cycleId = String(bundle.cycle_id);
    if (bundle.soap && typeof bundle.soap === 'object') state.soap = bundle.soap;
    if (Array.isArray(bundle.icd10_codes)) state.diagnoses = bundle.icd10_codes;
    if (bundle.archive && bundle.archive.version) {
      state.lastArchiveVersion = bundle.archive.version;
    }
    state.sourceLabel = '即時自動同步';
    updateContextBar();

    if (bundle.brain_status === 'pending') {
      resetCardsForNextPatient('SOAP 已完成，系統正在背景執行三項臨床分析...');
      return;
    }
    renderRationality(bundle.rationality);
    renderHandoff(bundle.handoff);
    renderSelfpay(bundle.selfpay);
  }

  async function loadCycleBundle(cycleId) {
    if (!cycleId) return;
    try {
      const bundle = await apiJson('/api/live/encounter/' + encodeURIComponent(cycleId) + '/decision-bundle', 'GET');
      applyDecisionBundle(bundle);
    } catch (_) {
      // 略過短暫輪詢錯誤
    }
  }

  async function loadLatestEncounter() {
    try {
      const res = await apiJson('/api/live/encounters?limit=1', 'GET');
      const items = Array.isArray(res.encounters) ? res.encounters : [];
      if (items.length > 0 && items[0].cycle_id) {
        await loadCycleBundle(items[0].cycle_id);
      }
    } catch (_) {
      // 尚未有看診循環時維持待機狀態
    }
  }

  async function runAllAutoFromContext() {
    if (!state.patientKey || state.runningAuto) return;
    state.runningAuto = true;
    resetCardsForNextPatient('系統正在自動執行三項臨床分析...');
    try {
      const ratRes = await apiJson('/api/clinic-assist/rationality/audit', 'POST', {
        patient_key: state.patientKey,
        visit_date: state.visitDate,
        soap: state.soap,
        diagnoses: state.diagnoses,
        proposed_orders: state.proposedOrders
      });
      renderRationality(ratRes.result || ratRes);

      const hoRes = await apiJson('/api/clinic-assist/handoffs/generate', 'POST', {
        patient_key: state.patientKey,
        visit_date: state.visitDate,
        soap: state.soap,
        diagnoses: state.diagnoses,
        proposed_orders: state.proposedOrders
      });
      renderHandoff(hoRes.handoff || hoRes);

      const spRes = await apiJson('/api/clinic-assist/selfpay/companion', 'POST', {
        rationality_audit: state.rationalityResult,
        handoff: state.handoffSheet
      });
      renderSelfpay(spRes);

      const saved = await apiJson('/api/patient-archives/save', 'POST', {
        patient_key: state.patientKey,
        visit_date: state.visitDate,
        source: 'tab5_auto',
        soap: state.soap,
        icd10_codes: state.diagnoses,
        proposed_orders: state.proposedOrders,
        rationality: state.rationalityResult,
        handoff: state.handoffSheet,
        selfpay: state.selfpayResult
      });
      state.lastArchiveVersion = saved.version || null;
      updateContextBar();
    } catch (_) {
      // 保持降級顯示不中斷介面
    } finally {
      state.runningAuto = false;
    }
  }

  function connectLiveStream() {
    if (typeof window.EventSource !== 'function') return;
    if (liveEventSource) {
      try { liveEventSource.close(); } catch (_) {}
    }
    try {
      liveEventSource = new EventSource('/api/live/events?mode=his_overlay');
      liveEventSource.addEventListener('cycle_recording', () => {
        state.sourceLabel = '新病患看診中';
        resetCardsForNextPatient('偵測到新病患錄音，待分析完成後自動呈現結果...');
      });
      liveEventSource.addEventListener('patient_changed', () => {
        state.sourceLabel = '已切換病患';
        resetCardsForNextPatient('已切換病患，等待新分析結果...');
      });
      liveEventSource.addEventListener('soap_ready', () => {
        state.sourceLabel = 'SOAP 已就緒';
        resetCardsForNextPatient('SOAP 已完成，系統正在背景執行三項臨床分析...');
      });
      liveEventSource.addEventListener('brain_ready', (ev) => {
        try {
          const payload = JSON.parse(ev.data || '{}');
          if (payload.cycle_id) {
            loadCycleBundle(payload.cycle_id);
          }
        } catch (_) {}
      });
    } catch (_) {
      // 無法建立 SSE 時保持靜默
    }
  }

  function init() {
    updateContextBar();
    loadLatestEncounter();
    connectLiveStream();
  }

  window.ClinicalBrain = {
    setContext: function (ctx) {
      if (!ctx || typeof ctx !== 'object') return;
      if (ctx.patient_key !== undefined) state.patientKey = String(ctx.patient_key || '');
      if (ctx.visit_date) state.visitDate = String(ctx.visit_date);
      if (ctx.source_label) state.sourceLabel = String(ctx.source_label);
      if (ctx.soap) state.soap = ctx.soap;
      if (Array.isArray(ctx.diagnoses)) state.diagnoses = ctx.diagnoses;
      if (Array.isArray(ctx.proposed_orders)) state.proposedOrders = ctx.proposed_orders;
      updateContextBar();
      if (state.patientKey) {
        runAllAutoFromContext();
      }
    },
    getState: function () {
      return Object.assign({}, state);
    },
    photoIntake: {
      checkCertStatus: async function (bannerEl) {
        if (!bannerEl) return null;
        try {
          const resp = await fetch('/api/photo-intake/cert-status');
          if (!resp.ok) return null;
          const data = await resp.json();
          if (data.warning) {
            bannerEl.textContent = '憑證到期警示：照片上傳 HTTPS 憑證將於 ' + String(data.days_left ?? '?') + ' 天內到期，請儘速更新。';
            bannerEl.hidden = false;
          } else {
            bannerEl.hidden = true;
          }
          return data;
        } catch (_err) {
          return null;
        }
      },
      issueTicket: async function (opts) {
        const resp = await fetch('/api/photo-intake/tickets', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(opts || {}),
        });
        if (!resp.ok) throw new Error('ticket_issue_failed');
        return resp.json();
      },
      renderPendingPanel: async function (container, opts) {
        if (!container) return;
        const physician = (opts && opts.physician) || 'unknown';
        const onSoapRef = opts && opts.onSoapRef;
        while (container.firstChild) container.removeChild(container.firstChild);

        const resp = await fetch('/api/photo-intake/pending');
        if (!resp.ok) {
          const err = document.createElement('p');
          err.textContent = '無法載入待確認照片清單';
          container.appendChild(err);
          return;
        }
        const data = await resp.json();
        const photos = Array.isArray(data.photos) ? data.photos : [];
        if (photos.length === 0) {
          const empty = document.createElement('p');
          empty.textContent = '目前無待確認照片';
          container.appendChild(empty);
          return;
        }

        photos.forEach(function (p) {
          const row = document.createElement('div');
          row.className = 'photo-intake-item';

          const info = document.createElement('span');
          const consentText = p.category === 'body_part'
            ? (p.consent_obtained ? '已同意(' + String(p.consent_method || '') + ')' : '未同意')
            : '免同意';
          info.textContent = String(p.photo_id).slice(0, 8) + '｜' + String(p.category) + '｜' + consentText + ' ';
          row.appendChild(info);

          const btnFile = document.createElement('button');
          btnFile.type = 'button';
          btnFile.textContent = '納入病歷';
          btnFile.addEventListener('click', async function () {
            const r = await fetch('/api/photo-intake/photos/' + encodeURIComponent(p.photo_id) + '/file', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ physician: physician }),
            });
            const j = await r.json().catch(function () { return {}; });
            if (r.ok && j.soap_reference && typeof onSoapRef === 'function') {
              onSoapRef(j.soap_reference);
            }
          });
          row.appendChild(btnFile);

          const btnVoid = document.createElement('button');
          btnVoid.type = 'button';
          btnVoid.textContent = '作廢';
          btnVoid.addEventListener('click', async function () {
            await fetch('/api/photo-intake/photos/' + encodeURIComponent(p.photo_id) + '/void', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ physician: physician, reason: 'ui_void' }),
            });
          });
          row.appendChild(btnVoid);

          const btnReassign = document.createElement('button');
          btnReassign.type = 'button';
          btnReassign.textContent = '改病人';
          btnReassign.addEventListener('click', async function () {
            const newPk = window.prompt('請輸入新病人 patient_key：');
            const newInc = window.prompt('請輸入新看診 intake_id：');
            if (!newPk || !newInc) return;
            await fetch('/api/photo-intake/photos/' + encodeURIComponent(p.photo_id) + '/reassign', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ physician: physician, new_patient_key: newPk, new_intake_id: newInc }),
            });
          });
          row.appendChild(btnReassign);

          container.appendChild(row);
        });
      },
    },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
