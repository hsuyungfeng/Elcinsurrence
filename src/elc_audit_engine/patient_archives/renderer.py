"""Deterministic Markdown renderer for patient clinical archives (JSON -> MD)."""

from __future__ import annotations

from typing import Any, Dict, List

_LIGHT_BADGE = {
    "GREEN": "🟢 處方合理",
    "YELLOW": "🟡 需注意覆核",
    "RED": "🔴 高風險異常",
    "UNKNOWN": "⚪ 待檢驗",
}

_STATE_LABEL = {
    "version_snapshot": "單次版本快照",
    "live_merged": "日間即時彙整",
    "nightly_finalized": "夜間全人定稿",
}


def _bullet_lines(items: List[str], empty_hint: str = "無") -> List[str]:
    if not items:
        return [f"- {empty_hint}"]
    return [f"- {it}" for it in items]


def render_archive_markdown(record: Dict[str, Any]) -> str:
    """將標準化 JSON 歸檔紀錄決定性渲染為易讀的繁體中文 Markdown 文件。"""
    meta = record.get("meta") or {}
    ctx = record.get("clinical_context") or {}
    advice = record.get("current_treatment_advice") or {}
    handoff = record.get("followup_handoff") or {}
    selfpay = record.get("selfpay_nhi_complement") or {}
    synth = record.get("nightly_synthesis")

    pk = meta.get("patient_key") or "UNKNOWN"
    vdate = meta.get("visit_date") or ""
    light = str(advice.get("overall_light") or "UNKNOWN").upper()
    light_badge = _LIGHT_BADGE.get(light, _LIGHT_BADGE["UNKNOWN"])
    state_label = _STATE_LABEL.get(str(meta.get("consolidation_state") or ""), str(meta.get("consolidation_state") or ""))
    version_count = len(meta.get("source_versions") or []) or meta.get("version") or 1
    icd10 = ctx.get("icd10_codes") or []
    crm_no = meta.get("crm_chart_no") or "未綁定"
    sha_short = str(meta.get("sha256") or "")[:12]

    lines: List[str] = [
        f"# 病患臨床分析歸檔｜{pk}（{vdate}）",
        "",
        f"> **安全燈號**：{light_badge} ｜ **歸檔狀態**：{state_label}（合併 {version_count} 版） ｜ **CRM 假名**：`{crm_no}`",
        f"> **診斷碼 (ICD-10)**：{', '.join(icd10) if icd10 else '未填寫'} ｜ **更新時間**：{meta.get('updated_at') or ''}",
        "",
    ]

    if isinstance(synth, dict) and synth.get("summary"):
        mode_tag = "本地 LLM 歸納" if synth.get("mode") == "llm" else "規則整併摘要"
        lines.extend(
            [
                f"## 🌙 全日全人整合摘要（{mode_tag}）",
                "",
                str(synth["summary"]).strip(),
                "",
            ]
        )

    # 區塊 1：目前處置建議
    lines.append("## 1. 🩺 目前處置建議（處方與照護計畫終檢）")
    lines.append("")
    lines.append(f"- **總體燈號**：{light_badge}")
    findings = advice.get("findings") or []
    if findings:
        lines.append("- **檢核發現與修正建議**：")
        for f in findings:
            sev = _LIGHT_BADGE.get(str(f.get("severity") or "YELLOW").upper(), "🟡")
            title = f.get("title") or "檢核項目"
            msg = f.get("message") or ""
            sugg = f.get("suggestion") or ""
            detail = f"{msg}（建議：{sugg}）" if (msg and sugg) else (msg or sugg)
            lines.append(f"  - [{sev}] **{title}**：{detail}" if detail else f"  - [{sev}] **{title}**")
    else:
        lines.append("- **檢核發現與修正建議**：未發現處方或照護計畫異常。")

    decisions = advice.get("physician_decisions") or []
    if decisions:
        lines.append("- **醫師最終處置決策**：")
        for d in decisions:
            dec_text = "✅ 採納修正" if d.get("decision") == "accepted" else "⚠️ 維持原處方"
            reason = str(d.get("override_reason") or "").strip()
            doc = str(d.get("doctor_id") or "").strip()
            doc_part = f"（醫師：{doc}）" if doc else ""
            reason_part = f" — 覆寫理由：{reason}" if reason else ""
            lines.append(f"  - {dec_text}{doc_part}{reason_part}")
    lines.append("")

    # 區塊 2：簡潔的病人後續治療計畫交班本
    lines.append("## 2. 📋 病人後續治療計畫交班本")
    lines.append("")
    if handoff.get("summary"):
        lines.append(f"**就醫重點摘要**：{handoff['summary']}")
        lines.append("")
    lines.append("### 用藥異動與本次處置")
    lines.extend(_bullet_lines(list(handoff.get("medication_changes") or []), "無特別異動"))
    lines.append("")
    lines.append("### 後續治療計畫")
    lines.extend(_bullet_lines(list(handoff.get("future_plan") or []), "依常規追蹤"))
    lines.append("")
    lines.append("### 下次就醫檢核清單（Checklist）")
    checklist = list(handoff.get("next_visit_checklist") or [])
    if checklist:
        for item in checklist:
            lines.append(f"- [ ] {item}")
    else:
        lines.append("- 無特別待辦")
    lines.append("")
    lines.append("### 臨床警示紅旗（Red Flags）")
    lines.extend(_bullet_lines(list(handoff.get("red_flags") or []), "無特殊警示"))
    lines.append("")

    # 區塊 3：自費與健保互補建議
    lines.append("## 3. 💊 自費與健保互補建議")
    lines.append("")
    if selfpay.get("nhi_baseline_summary"):
        lines.append(f"- **健保基礎處置／計畫**：{selfpay['nhi_baseline_summary']}")
    catalog = list(selfpay.get("clinic_catalog") or [])
    lines.append("- **本院白名單主力自費品項**：")
    if catalog:
        for item in catalog:
            name = item.get("name") or item.get("item_key") or "未命名品項"
            rationale = item.get("rationale") or ""
            lines.append(f"  - **{name}**" + (f"：{rationale}" if rationale else ""))
    else:
        lines.append("  - 無建議品項")

    lit = list(selfpay.get("literature_non_formulary") or [])
    lines.append("- **文獻非處方補充建議**：")
    if lit:
        for item in lit:
            name = item.get("name") or item.get("item_key") or "補充建議"
            rationale = item.get("rationale") or ""
            lines.append(f"  - **{name}**" + (f"：{rationale}" if rationale else ""))
    else:
        lines.append("  - 無額外補充建議")

    feedbacks = list(selfpay.get("feedback_records") or [])
    if feedbacks:
        lines.append("- **醫師回饋紀錄**：")
        for fb in feedbacks:
            status = "✅ 已採納" if fb.get("accepted") else "⏭️ 略過"
            lines.append(f"  - `{fb.get('item_key')}`：{status}")
    lines.append("")

    # 來源版本追溯
    sources = list(meta.get("source_versions") or [])
    if sources:
        lines.append("---")
        src_labels = [
            f"v{s.get('version')}({s.get('doctor_id') or s.get('source') or 'sys'})"
            for s in sources
        ]
        lines.append(f"*來源版本：{', '.join(src_labels)} ｜ Schema v{meta.get('schema_version', '1.0')} ｜ SHA-256: `{sha_short}`*")

    return "\n".join(lines).rstrip() + "\n"
