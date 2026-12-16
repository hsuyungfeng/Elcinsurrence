/* Phase 40: Clinical Decision Brain (Tab 5) - Pure DOM, Zero innerHTML, CSP-compliant */
(function () {
  'use strict';

  const state = {
    patientKey: '',
    visitDate: new Date().toISOString().slice(0, 10),
    sourceLabel: '尚未選取病患',
    soap: { s: '', o: '', a: '', p: '' },
    diagnoses: [],
    proposedOrders: [],
    auditId: null,
    rationalityResult: null,
    handoffId: null,
    handoffSheet: null,
    handoffSummaryText: ''
  };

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
    if (badge) badge.textContent = state.sourceLabel || '手動／預設上下文';
    if (dateInput && state.visitDate) dateInput.value = state.visitDate;
    if (summary) {
      if (!state.patientKey) {
        summary.textContent = '請從左側邊欄或第 1–4 軌選取病患／門診案件，系統將自動帶入 SOAP、診斷碼與處方醫令。';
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

  function renderRationality(result) {
    const body = document.getElementById('brainRationalityBody');
    const adv = document.getElementById('brainRationalityAdvanced');
    const btnAccept = document.getElementById('btnBrainAcceptAudit');
    const btnOverride = document.getElementById('btnBrainOverrideAudit');
    if (!body) return;
    clearNode(body);

    state.rationalityResult = result;
    state.auditId = result.audit_id || null;

    const status = String(result.overall_status || result.status || 'green').toLowerCase();
    if (status === 'red' || status === 'high') {
      setStatusBadge('brainRationalityBadge', 'red', '🔴 高風險異常');
    } else if (status === 'yellow' || status === 'warning') {
      setStatusBadge('brainRationalityBadge', 'yellow', '🟡 需注意覆核');
    } else {
      setStatusBadge('brainRationalityBadge', 'green', '🟢 處方合理');
    }

    const findings = Array.isArray(result.findings) ? result.findings : [];
    if (findings.length === 0) {
      body.appendChild(el('p', 'brain-empty-hint', '未發現處方合理性異常。'));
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

    if (btnAccept) btnAccept.disabled = !state.auditId;
    if (btnOverride) btnOverride.disabled = !state.auditId;

    if (adv) {
      clearNode(adv);
      adv.textContent = 'audit_id: ' + (state.auditId || 'N/A') + '\n' + JSON.stringify(result, null, 2);
    }
  }

  function buildHandoffPlainText(sheet) {
    const lines = [];
    if (sheet.summary) lines.push('【就醫摘要】\n' + sheet.summary);
    if (sheet.medication_changes) lines.push('【用藥異動】\n' + (Array.isArray(sheet.medication_changes) ? sheet.medication_changes.join('\n') : sheet.medication_changes));
    if (sheet.follow_up_items) lines.push('【追蹤待辦】\n' + (Array.isArray(sheet.follow_up_items) ? sheet.follow_up_items.join('\n') : sheet.follow_up_items));
    if (sheet.red_flags) lines.push('【警示紅旗】\n' + (Array.isArray(sheet.red_flags) ? sheet.red_flags.join('\n') : sheet.red_flags));
    if (lines.length === 0 && sheet.handoff_text) lines.push(sheet.handoff_text);
    return lines.join('\n\n') || JSON.stringify(sheet, null, 2);
  }

  function renderHandoff(handoff) {
    const body = document.getElementById('brainHandoffBody');
    const adv = document.getElementById('brainHandoffAdvanced');
    const btnCopy = document.getElementById('btnBrainCopyHandoff');
    const btnHis = document.getElementById('btnBrainHisWriteback');
    const btnAccept = document.getElementById('btnBrainAcceptHandoff');
    const btnCrm = document.getElementById('btnBrainCrmPreschedule');
    if (!body) return;
    clearNode(body);

    state.handoffSheet = handoff;
    state.handoffId = handoff.handoff_id || null;
    state.handoffSummaryText = buildHandoffPlainText(handoff);

    setStatusBadge('brainHandoffBadge', 'green', '已生成交班本');

    const sections = [
      ['就醫重點摘要', handoff.summary || handoff.handoff_text],
      ['用藥追蹤與異動', handoff.medication_changes],
      ['下次追蹤待辦', handoff.follow_up_items],
      ['臨床警示紅旗', handoff.red_flags]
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
      const sec = el('div', 'brain-handoff-section');
      sec.appendChild(el('div', 'brain-handoff-heading', '交班內容'));
      sec.appendChild(el('p', 'brain-handoff-text', state.handoffSummaryText));
      body.appendChild(sec);
    }

    const hasId = Boolean(state.handoffId);
    if (btnCopy) btnCopy.disabled = !state.handoffSummaryText;
    if (btnHis) btnHis.disabled = !hasId;
    if (btnAccept) btnAccept.disabled = !hasId;
    if (btnCrm) btnCrm.disabled = !hasId;

    if (adv) {
      clearNode(adv);
      adv.textContent = 'handoff_id: ' + (state.handoffId || 'N/A') + ' | patient_key: ' + (state.patientKey || 'N/A') + '\n' + JSON.stringify(handoff, null, 2);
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

      const btns = el('div', 'brain-selfpay-btns');
      const btnYes = el('button', 'btn-action', '採納');
      btnYes.type = 'button';
      const btnNo = el('button', 'btn-action', '略過');
      btnNo.type = 'button';

      const sendFeedback = async (accepted) => {
        btnYes.disabled = true;
        btnNo.disabled = true;
        try {
          await apiJson('/api/clinic-assist/selfpay/companion/feedback', 'POST', {
            source_ref_id: state.auditId || state.handoffId || state.patientKey || 'tab5-session',
            item_key: String(item.item_key || item.name || 'unknown'),
            patient_key: state.patientKey || 'anonymous',
            accepted: accepted
          });
          btnYes.textContent = accepted ? '✅ 已採納' : '採納';
          btnNo.textContent = !accepted ? '⏭️ 已略過' : '略過';
        } catch (err) {
          btnYes.disabled = false;
          btnNo.disabled = false;
          setStatusBadge('brainSelfpayBadge', 'red', '回饋失敗: ' + err.message);
        }
      };

      btnYes.addEventListener('click', () => sendFeedback(true));
      btnNo.addEventListener('click', () => sendFeedback(false));
      btns.appendChild(btnYes);
      btns.appendChild(btnNo);
      row.appendChild(btns);
      container.appendChild(row);
    });
  }

  function renderSelfpay(data) {
    const body = document.getElementById('brainSelfpayBody');
    const adv = document.getElementById('brainSelfpayAdvanced');
    if (!body) return;
    clearNode(body);

    const catalog = Array.isArray(data.clinic_catalog) ? data.clinic_catalog : [];
    const lit = Array.isArray(data.literature_non_formulary) ? data.literature_non_formulary.slice(0, 2) : [];

    setStatusBadge('brainSelfpayBadge', 'green', '院內 ' + catalog.length + ' / 文獻 ' + lit.length);
    renderSelfpayGroup(body, '🏥 本院白名單主力品項', catalog);
    renderSelfpayGroup(body, '📚 非本院常備／文獻補充（≤ 2 項）', lit);

    if (adv) {
      clearNode(adv);
      adv.textContent = JSON.stringify(data, null, 2);
    }
  }

  async function runAudit() {
    if (!state.patientKey) {
      setStatusBadge('brainRationalityBadge', 'yellow', '請先選取病患');
      return;
    }
    setStatusBadge('brainRationalityBadge', 'neutral', '檢驗中...');
    try {
      const data = await apiJson('/api/clinic-assist/rationality/audit', 'POST', {
        patient_key: state.patientKey,
        visit_date: state.visitDate,
        soap: state.soap,
        diagnoses: state.diagnoses,
        proposed_orders: state.proposedOrders
      });
      renderRationality(data.result || data);
    } catch (err) {
      setStatusBadge('brainRationalityBadge', 'red', '檢驗失敗: ' + err.message);
    }
  }

  async function submitAuditDecision(decision) {
    if (!state.auditId) return;
    const reasonEl = document.getElementById('brainOverrideReason');
    const reason = reasonEl ? reasonEl.value.trim() : '';
    if (decision === 'overridden' && !reason) {
      setStatusBadge('brainRationalityBadge', 'yellow', '請填寫覆寫理由');
      return;
    }
    try {
      await apiJson('/api/clinic-assist/rationality/' + encodeURIComponent(state.auditId) + '/decision', 'POST', {
        decision: decision,
        override_reason: reason || undefined
      });
      setStatusBadge('brainRationalityBadge', 'green', decision === 'accepted' ? '✅ 已採納修正' : '⚠️ 已記錄覆寫');
    } catch (err) {
      setStatusBadge('brainRationalityBadge', 'red', '送出失敗: ' + err.message);
    }
  }

  async function generateHandoff() {
    if (!state.patientKey) {
      setStatusBadge('brainHandoffBadge', 'yellow', '請先選取病患');
      return;
    }
    setStatusBadge('brainHandoffBadge', 'neutral', '生成中...');
    try {
      const data = await apiJson('/api/clinic-assist/handoffs/generate', 'POST', {
        patient_key: state.patientKey,
        visit_date: state.visitDate,
        soap: state.soap,
        diagnoses: state.diagnoses,
        proposed_orders: state.proposedOrders
      });
      renderHandoff(data.handoff || data);
    } catch (err) {
      setStatusBadge('brainHandoffBadge', 'red', '生成失敗: ' + err.message);
    }
  }

  async function dispatchHandoff(action) {
    if (!state.handoffId) return;
    const payload = { action: action, dry_run: false };
    if (action === 'crm_preschedule') {
      const chartInput = document.getElementById('brainCrmChartNo');
      const chartNo = chartInput ? chartInput.value.trim() : '';
      if (!chartNo) {
        setStatusBadge('brainHandoffBadge', 'yellow', '請輸入 CRM 假名病歷號');
        return;
      }
      payload.crm_chart_no = chartNo;
    }
    try {
      await apiJson('/api/clinic-assist/handoffs/' + encodeURIComponent(state.handoffId) + '/dispatch', 'POST', payload);
      const labelMap = {
        his_writeback: '🏥 已排入 HIS 回寫',
        accept: '✅ 已採納交班本',
        crm_preschedule: '📅 已派送 CRM 追蹤'
      };
      setStatusBadge('brainHandoffBadge', 'green', labelMap[action] || '派送完成');
    } catch (err) {
      setStatusBadge('brainHandoffBadge', 'red', '派送失敗: ' + err.message);
    }
  }

  async function runSelfpay() {
    setStatusBadge('brainSelfpayBadge', 'neutral', '分析中...');
    try {
      const data = await apiJson('/api/clinic-assist/selfpay/companion', 'POST', {
        rationality_audit: state.rationalityResult,
        handoff: state.handoffSheet
      });
      renderSelfpay(data);
    } catch (err) {
      setStatusBadge('brainSelfpayBadge', 'red', '分析失敗: ' + err.message);
    }
  }

  function bindEvents() {
    const dateInput = document.getElementById('brainVisitDate');
    if (dateInput) {
      dateInput.value = state.visitDate;
      dateInput.addEventListener('change', () => {
        state.visitDate = dateInput.value || state.visitDate;
      });
    }
    const bind = (id, fn) => {
      const node = document.getElementById(id);
      if (node) node.addEventListener('click', fn);
    };
    bind('btnBrainRunAudit', runAudit);
    bind('btnBrainAcceptAudit', () => submitAuditDecision('accepted'));
    bind('btnBrainOverrideAudit', () => submitAuditDecision('overridden'));
    bind('btnBrainGenHandoff', generateHandoff);
    bind('btnBrainCopyHandoff', async () => {
      if (!state.handoffSummaryText) return;
      try {
        await navigator.clipboard.writeText(state.handoffSummaryText);
        setStatusBadge('brainHandoffBadge', 'green', '📋 已複製摘要');
      } catch (_) {
        setStatusBadge('brainHandoffBadge', 'yellow', '剪貼簿權限受限');
      }
    });
    bind('btnBrainHisWriteback', () => dispatchHandoff('his_writeback'));
    bind('btnBrainAcceptHandoff', () => dispatchHandoff('accept'));
    bind('btnBrainCrmPreschedule', () => dispatchHandoff('crm_preschedule'));
    bind('btnBrainRunSelfpay', runSelfpay);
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
    },
    getState: function () {
      return Object.assign({}, state);
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindEvents);
  } else {
    bindEvents();
  }
})();
