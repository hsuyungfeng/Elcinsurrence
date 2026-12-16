"""Windows HIS 懸浮決策卡純邏輯與延遲載入 Tkinter UI（Phase 42 Workstream B4）。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


def format_handoff_preview(handoff: Optional[Dict[str, Any]]) -> str:
    """將 ClinicAssist 結構化 handoff 或既有 summary/note 格式化為精簡中文預覽。"""
    if not isinstance(handoff, dict) or not handoff:
        return ""
    for key in ("summary", "note"):
        val = handoff.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    parts: List[str] = []
    field_labels = (
        ("today_procedures", "今日處置"),
        ("future_plan", "後續計畫"),
        ("next_visit_checklist", "下次回診追蹤"),
        ("red_flag_warnings", "紅旗警示"),
    )
    for field, label in field_labels:
        raw = handoff.get(field)
        if isinstance(raw, list):
            items = [str(x).strip() for x in raw if str(x).strip()]
            if items:
                parts.append(f"{label}：{'、'.join(items)}")
        elif isinstance(raw, str) and raw.strip():
            parts.append(f"{label}：{raw.strip()}")
    return "；".join(parts)


def build_decision_overlay_vm(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """將 Phase 41 /decision-bundle 真實結構轉換為決策卡 ViewModel。"""
    cycle_id = str(bundle.get("cycle_id") or "")
    presented_content_hash = str(bundle.get("content_hash") or "")

    rationality = bundle.get("rationality")
    if not isinstance(rationality, dict):
        rationality = {}

    brain_status = str(bundle.get("brain_status") or rationality.get("brain_status") or "").lower()
    raw_light = str(rationality.get("overall_light") or "").upper()
    if not raw_light or (brain_status and brain_status != "ready"):
        audit_light = "DEGRADED"
    else:
        audit_light = raw_light

    alerts: List[str] = []
    for source_key in ("rule_findings", "llm_findings"):
        findings = rationality.get(source_key)
        if isinstance(findings, list):
            for item in findings:
                if len(alerts) >= 2:
                    break
                if isinstance(item, dict):
                    msg = str(
                        item.get("message")
                        or item.get("title")
                        or item.get("summary")
                        or item.get("reason")
                        or ""
                    ).strip()
                else:
                    msg = str(item).strip()
                if msg:
                    alerts.append(msg)
        if len(alerts) >= 2:
            break

    raw_soap = bundle.get("soap")
    soap_dict = raw_soap if isinstance(raw_soap, dict) else {}
    soap = {
        "s": str(soap_dict.get("s") or ""),
        "o": str(soap_dict.get("o") or ""),
        "a": str(soap_dict.get("a") or ""),
        "p": str(soap_dict.get("p") or ""),
    }

    handoff_summary = format_handoff_preview(bundle.get("handoff"))
    handoff_available = bool(handoff_summary)

    selfpay_items: List[str] = []
    selfpay = bundle.get("selfpay")
    if isinstance(selfpay, dict):
        for key in ("recommendations", "clinic_catalog", "items"):
            raw_list = selfpay.get(key)
            if isinstance(raw_list, list):
                for entry in raw_list:
                    if isinstance(entry, dict):
                        label = str(entry.get("name") or entry.get("title") or entry.get("item") or "").strip()
                    else:
                        label = str(entry).strip()
                    if label:
                        selfpay_items.append(label)

    return {
        "cycle_id": cycle_id,
        "presented_content_hash": presented_content_hash,
        "audit_light": audit_light,
        "alerts": alerts,
        "soap": soap,
        "handoff_summary": handoff_summary,
        "handoff_available": handoff_available,
        "selfpay_items": selfpay_items,
        "auto_popup": audit_light in {"YELLOW", "RED"},
    }


def build_clipboard_segments(
    soap: Dict[str, str],
    *,
    handoff_summary: str = "",
    include_handoff: bool = False,
) -> Dict[str, str]:
    """建立 Tier 3 兜底分段複製字典。"""
    s_text = str(soap.get("s") or "").strip()
    o_text = str(soap.get("o") or "").strip()
    a_text = str(soap.get("a") or "").strip()
    p_text = str(soap.get("p") or "").strip()
    handoff_clean = handoff_summary.strip()

    if include_handoff and handoff_clean:
        p_with_handoff = f"{p_text}\n[交班摘要] {handoff_clean}".strip()
    else:
        p_with_handoff = p_text

    all_text = "\n\n".join(
        part
        for part in (
            f"S:\n{s_text}" if s_text else "",
            f"O:\n{o_text}" if o_text else "",
            f"A:\n{a_text}" if a_text else "",
            f"P:\n{p_with_handoff}" if p_with_handoff else "",
        )
        if part
    )

    return {
        "S": s_text,
        "O": o_text,
        "A": a_text,
        "P": p_with_handoff,
        "HANDOFF": handoff_clean,
        "ALL": all_text,
    }


def show_decision_overlay(
    bundle: Dict[str, Any],
    *,
    on_write_his: Optional[Callable[[str, str, Dict[str, str], bool], Dict[str, Any]]] = None,
    master: Any = None,
) -> Any:
    """於 Tkinter 主執行緒顯示置頂不搶焦點之懸浮決策卡（延遲載入 tkinter）。"""
    import tkinter as tk
    from tkinter import messagebox

    vm = build_decision_overlay_vm(bundle)
    win = tk.Toplevel(master) if master is not None else tk.Tk()
    win.title(f"ELC 決策卡 ({vm['audit_light']})")
    win.attributes("-topmost", True)

    status_var = tk.StringVar(value=f"燈號：{vm['audit_light']}")
    tk.Label(win, textvariable=status_var, font=("Microsoft JhengHei", 10, "bold")).pack(
        anchor="w", padx=10, pady=(8, 4)
    )

    if vm["alerts"]:
        for alert in vm["alerts"]:
            tk.Label(win, text=f"• {alert}", fg="#b45309", wraplength=420, justify="left").pack(
                anchor="w", padx=12
            )

    text_widgets: Dict[str, tk.Text] = {}
    for sec in ("s", "o", "a", "p"):
        tk.Label(win, text=sec.upper()).pack(anchor="w", padx=10, pady=(4, 0))
        tw = tk.Text(win, height=3, width=56)
        tw.insert("1.0", vm["soap"][sec])
        tw.pack(padx=10, pady=2)
        text_widgets[sec] = tw

    include_handoff_var = tk.BooleanVar(value=vm["handoff_available"])
    if vm["handoff_available"]:
        tk.Checkbutton(
            win,
            text=f"附加交班摘要：{vm['handoff_summary'][:60]}",
            variable=include_handoff_var,
        ).pack(anchor="w", padx=10, pady=4)

    def _current_soap() -> Dict[str, str]:
        return {k: w.get("1.0", "end-1c") for k, w in text_widgets.items()}

    def _do_write() -> None:
        if on_write_his is None:
            return
        try:
            on_write_his(
                vm["cycle_id"],
                vm["presented_content_hash"],
                _current_soap(),
                bool(include_handoff_var.get()),
            )
            status_var.set("✅ 已排入 HIS 病歷回寫")
        except Exception as exc:
            if "409" in str(exc):
                messagebox.showwarning("草稿已更新", "伺服器草稿已有新版本，請重新載入後再寫入。")
            else:
                messagebox.showerror("寫入失敗", str(exc))

    def _do_copy() -> None:
        segs = build_clipboard_segments(
            _current_soap(),
            handoff_summary=vm["handoff_summary"],
            include_handoff=bool(include_handoff_var.get()),
        )
        win.clipboard_clear()
        win.clipboard_append(segs["ALL"])
        status_var.set("📋 已複製全部內容至剪貼簿")

    btn_frame = tk.Frame(win)
    btn_frame.pack(fill="x", padx=10, pady=8)
    tk.Button(btn_frame, text="✅ 寫入 HIS 病歷", command=_do_write).pack(side="left", padx=4)
    tk.Button(btn_frame, text="📋 分段複製", command=_do_copy).pack(side="left", padx=4)
    tk.Button(btn_frame, text="關閉", command=win.destroy).pack(side="right", padx=4)
    return win
