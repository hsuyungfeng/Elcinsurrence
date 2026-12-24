"""Physician SOAP Review Window (Phase 30: D-30-03, D-30-05, D-30-12).

Tkinter desktop window for physician SOAP review.
Tkinter is imported lazily inside run_review_window so this module can be safely imported on headless Linux.
"""

from __future__ import annotations

import logging
from typing import Optional

from deploy.windows_agent.review_client import (
    DraftChangedError,
    ReviewClient,
    build_review_view_model,
)

logger = logging.getLogger("windows_agent.review_window")


def run_review_window(
    client: ReviewClient,
    poll_seconds: float = 10.0,
    initial_draft_id: Optional[str] = None,
    cycle_id: Optional[str] = None,
    cloud_summary_text: Optional[str] = None,
) -> None:
    """Launch the Tkinter review window.

    Tkinter is imported inside this function to allow Linux headless import.
    """
    import tkinter as tk
    from tkinter import messagebox, ttk

    parent = getattr(tk, "_default_root", None)
    owns_mainloop = True
    if parent is not None:
        try:
            if parent.winfo_exists():
                root = tk.Toplevel(parent)
                owns_mainloop = False
            else:
                root = tk.Tk()
        except Exception:
            root = tk.Tk()
    else:
        root = tk.Tk()
    root.title("Elcinsurrence - SOAP 審核視窗")
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    win_w = min(640, max(480, int(screen_w * 0.42)))
    win_h = min(760, max(480, screen_h - 90))
    pos_x = max(0, screen_w - win_w - 8)
    pos_y = 20
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
    root.minsize(460, 440)
    from deploy.windows_agent.window_utils import keep_on_top
    from deploy.windows_agent.win32_visual_driver import (
        format_combined_soap,
        parse_combined_soap,
    )

    keep_on_top(root)

    current_draft: Optional[dict] = None
    current_vm: Optional[dict] = None

    # 1. 先 pack 頂部列與底部按鈕列，確保按鈕永遠固定顯示不被中間編輯區擠掉
    top_frame = ttk.LabelFrame(root, text="待審病歷", padding=6)
    top_frame.pack(side="top", fill="x", padx=10, pady=(6, 4))

    list_var = tk.StringVar(master=root)
    draft_selector = ttk.Combobox(top_frame, textvariable=list_var, state="readonly", width=48)
    draft_selector.pack(side="left", padx=5)

    status_var = tk.StringVar(master=root, value="就緒")
    status_bar = ttk.Label(root, textvariable=status_var, relief="sunken", anchor="w", padding=4)
    status_bar.pack(side="bottom", fill="x")

    btn_frame = ttk.Frame(root, padding=(10, 6))
    btn_frame.pack(side="bottom", fill="x")

    # 2. 視窗靠右停靠，中間採上下可調分欄：上＝SOAP 合併大框，下＝健保雲端病歷 1 年摘要預留區
    paned = ttk.PanedWindow(root, orient="vertical")
    paned.pack(side="top", fill="both", expand=True, padx=10, pady=4)

    editor_frame = ttk.LabelFrame(paned, text="SOAP 合併病歷內容（核准後直接貼入展望大文字框）", padding=8)
    scroll_y = ttk.Scrollbar(editor_frame, orient="vertical")
    scroll_y.pack(side="right", fill="y")

    soap_text = tk.Text(
        editor_frame,
        wrap="word",
        font=("Microsoft JhengHei UI", 11),
        yscrollcommand=scroll_y.set,
        padx=8,
        pady=8,
    )
    soap_text.pack(side="left", fill="both", expand=True)
    scroll_y.config(command=soap_text.yview)
    paned.add(editor_frame, weight=3)

    cloud_frame = ttk.LabelFrame(paned, text="健保雲端病歷 1 年摘要（預留區）", padding=8)
    cloud_scroll = ttk.Scrollbar(cloud_frame, orient="vertical")
    cloud_scroll.pack(side="right", fill="y")

    cloud_text = tk.Text(
        cloud_frame,
        wrap="word",
        font=("Microsoft JhengHei UI", 10),
        bg="#f5f7fa",
        fg="#334155",
        yscrollcommand=cloud_scroll.set,
        padx=8,
        pady=8,
    )
    cloud_text.pack(side="left", fill="both", expand=True)
    cloud_scroll.config(command=cloud_text.yview)
    default_cloud_placeholder = (
        "【雲端病歷 1 年疾病 Summary 預留區】\n\n"
        "待串接健保 VPN 雲端藥歷 2.0 擴充套件與本機 Agent 摘要 API 後，\n"
        "看診核對（姓名／身分證／生日三取二）命中時將自動顯示：\n\n"
        "• 近一年主要慢性病與就醫脈絡\n"
        "• 關鍵異常檢驗趨勢（HbA1c、eGFR、LDL 等）\n"
        "• 跨院用藥重點與重複用藥提醒\n\n"
        "（此區僅供醫師參考，不會混入貼往展望 HIS 的 SOAP 文字）"
    )
    cloud_text.insert("1.0", cloud_summary_text or default_cloud_placeholder)
    cloud_text.config(state="disabled")
    paned.add(cloud_frame, weight=2)

    def _load_draft_into_ui(draft_id: str):
        nonlocal current_draft, current_vm
        try:
            draft_data = client.get_draft(draft_id)
            current_draft = draft_data
            current_vm = build_review_view_model(draft_data)

            combined = format_combined_soap(
                {
                    "soap": {
                        "s": current_vm["editors"]["s"]["value"],
                        "o": current_vm["editors"]["o"]["value"],
                        "a": current_vm["editors"]["a"]["value"],
                        "p": current_vm["editors"]["p"]["value"],
                    }
                }
            )
            soap_text.delete("1.0", tk.END)
            soap_text.insert("1.0", combined)
            status_var.set(f"已載入草稿：{draft_id} (版本 v{current_vm['version']})")
        except Exception as exc:
            messagebox.showerror("載入失敗", f"無法載入草稿內容：{exc}")

    def _refresh_pending():
        try:
            pending = client.list_pending()
            if not pending:
                status_var.set("目前無待審草稿")
                draft_selector["values"] = []
                return
            items = [f"{p['draft_id']} ({p.get('patient_ref', '***')})" for p in pending]
            draft_selector["values"] = items
            if items and not current_draft:
                draft_selector.current(0)
                _load_draft_into_ui(pending[0]["draft_id"])
        except Exception as exc:
            status_var.set(f"輪詢失敗: {exc}")
        finally:
            root.after(int(poll_seconds * 1000), _refresh_pending)

    def _on_select(event):
        sel = draft_selector.get()
        if sel:
            draft_id = sel.split(" ")[0]
            _load_draft_into_ui(draft_id)

    draft_selector.bind("<<ComboboxSelected>>", _on_select)

    def _on_approve():
        if not current_draft or not current_vm:
            return
        draft_id = current_draft["draft_id"]
        content_hash = current_vm["content_hash"]
        edited_soap = parse_combined_soap(soap_text.get("1.0", tk.END))
        try:
            if cycle_id:
                client.confirm_and_archive_cycle(cycle_id, content_hash, soap=edited_soap)
            else:
                client.approve(draft_id, content_hash)
            if initial_draft_id or cycle_id:
                root.destroy()
                return
            messagebox.showinfo("核准成功", f"草稿 {draft_id} 已排入 HIS 寫入佇列，即將自動貼入展望 HIS。")
            _refresh_pending()
        except DraftChangedError:
            messagebox.showwarning("內容已變更", "伺服器端內容已被其他程序或使用者更新，請重新載入！")
            _load_draft_into_ui(draft_id)
        except Exception as exc:
            messagebox.showerror("核准失敗", str(exc))

    def _on_edit():
        if not current_draft or not current_vm:
            return
        draft_id = current_draft["draft_id"]
        base_hash = current_vm["content_hash"]
        new_soap = parse_combined_soap(soap_text.get("1.0", tk.END))
        try:
            res = client.edit(draft_id, new_soap, base_hash)
            messagebox.showinfo("儲存成功", f"草稿已更新至版本 v{res.get('version', 2)}")
            _load_draft_into_ui(draft_id)
        except DraftChangedError:
            messagebox.showwarning("更新衝突", "伺服器端內容已被其他程序更新，請重新載入！")
            _load_draft_into_ui(draft_id)
        except Exception as exc:
            messagebox.showerror("儲存失敗", str(exc))

    def _on_reject():
        if not current_draft:
            return
        draft_id = current_draft["draft_id"]
        try:
            client.reject(draft_id, reason_code="PHYSICIAN_REJECT", reason_text="醫師手動退回")
            messagebox.showinfo("退回成功", f"草稿 {draft_id} 已退回。")
            if initial_draft_id or cycle_id:
                root.destroy()
                return
            _refresh_pending()
        except Exception as exc:
            messagebox.showerror("退回失敗", str(exc))

    btn_approve = ttk.Button(btn_frame, text="✅ 核准並貼入展望 HIS", command=_on_approve)
    btn_approve.pack(side="right", padx=5)

    btn_edit = ttk.Button(btn_frame, text="💾 儲存修改", command=_on_edit)
    btn_edit.pack(side="right", padx=5)

    btn_reject = ttk.Button(btn_frame, text="❌ 退回草稿", command=_on_reject)
    btn_reject.pack(side="left", padx=5)

    if not initial_draft_id:
        btn_refresh = ttk.Button(btn_frame, text="🔄 立即重整", command=_refresh_pending)
        btn_refresh.pack(side="left", padx=5)

    if initial_draft_id:
        _load_draft_into_ui(initial_draft_id)
        draft_selector["values"] = [f"{initial_draft_id} (本次錄音)"]
        draft_selector.current(0)
    else:
        _refresh_pending()
    if owns_mainloop:
        root.mainloop()
