"""Physician SOAP Review Window (Phase 30: D-30-03, D-30-05, D-30-12).

Tkinter desktop window for physician SOAP review.
Tkinter is imported lazily inside run_review_window so this module can be safely imported on headless Linux.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable, Optional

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
    patient_identity: Optional[dict] = None,
    fallback_identity_loader: Optional[Callable[[], Optional[dict]]] = None,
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

    cloud_frame = ttk.LabelFrame(paned, text="健保雲端病歷 1 年摘要（唯讀參考，不混入 SOAP）", padding=8)
    cloud_toolbar = ttk.Frame(cloud_frame)
    cloud_toolbar.pack(side="top", fill="x", pady=(0, 4))

    cloud_recent_var = tk.StringVar(master=root)
    cloud_recent_combo = ttk.Combobox(cloud_toolbar, textvariable=cloud_recent_var, state="readonly", width=34)
    cloud_recent_combo.pack(side="left", padx=(0, 4))
    cloud_recent_map: dict[str, str] = {}
    cloud_poll_after_id: Optional[str] = None
    identity_poll_after_id: Optional[str] = None
    identity_queue: "queue.Queue[Optional[dict]]" = queue.Queue()
    window_closed = False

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
        "【雲端病歷 1 年疾病 Summary（唯讀）】\n\n"
        "請從上方下拉選單選擇今日遮罩清單，或使用「2/3 核對」查詢。\n"
        "（此區僅供醫師參考，絕不會混入貼往展望 HIS 的 SOAP 文字）"
    )

    def _set_cloud_text(content: str) -> None:
        cloud_text.config(state="normal")
        cloud_text.delete("1.0", tk.END)
        cloud_text.insert("1.0", content)
        cloud_text.config(state="disabled")

    def _cancel_cloud_poll() -> None:
        nonlocal cloud_poll_after_id
        if cloud_poll_after_id is not None:
            try:
                root.after_cancel(cloud_poll_after_id)
            except Exception:
                pass
            cloud_poll_after_id = None

    def _display_cloud_snapshot(snap: dict) -> None:
        nonlocal cloud_poll_after_id
        _cancel_cloud_poll()
        status = snap.get("summary_status", "")
        label = snap.get("masked_label", "")
        if status == "pending":
            _set_cloud_text(f"【{label}】\n\n一年疾病摘要產生中，請稍候...")
            snapshot_id = snap.get("snapshot_id")
            if snapshot_id and not window_closed:
                def _poll_one() -> None:
                    nonlocal cloud_poll_after_id
                    cloud_poll_after_id = None
                    if window_closed:
                        return
                    try:
                        updated = client.get_nhi_cloud_snapshot(snapshot_id)
                        if updated:
                            _display_cloud_snapshot(updated)
                    except Exception:
                        pass
                cloud_poll_after_id = root.after(2000, _poll_one)
        else:
            body = snap.get("summary_text") or "（尚無摘要內容）"
            src = snap.get("summary_source") or ""
            header = f"【{label}】" + (f" ({src})" if src else "")
            _set_cloud_text(f"{header}\n\n{body}")

    def _refresh_cloud_recent() -> None:
        try:
            items = client.list_recent_nhi_cloud(hours=24, limit=30)
            cloud_recent_map.clear()
            labels = []
            for it in items:
                lbl = f"{it.get('masked_label', '未提供')} [{it.get('summary_status', '')}]"
                labels.append(lbl)
                cloud_recent_map[lbl] = it.get("snapshot_id", "")
            cloud_recent_combo["values"] = labels
        except Exception:
            pass

    def _on_cloud_select(_event) -> None:
        sel = cloud_recent_var.get()
        sid = cloud_recent_map.get(sel)
        if not sid:
            return
        try:
            snap = client.get_nhi_cloud_snapshot(sid)
            if snap:
                _display_cloud_snapshot(snap)
        except Exception:
            pass

    def _on_cloud_quick_match() -> None:
        from tkinter import simpledialog

        q_name = simpledialog.askstring("2/3 快速核對", "病患姓名（可留空）：", parent=root) or ""
        q_id = simpledialog.askstring("2/3 快速核對", "身分證字號（可留空）：", parent=root) or ""
        q_dob = simpledialog.askstring("2/3 快速核對", "生日民國或西元（可留空）：", parent=root) or ""
        try:
            res = client.match_nhi_cloud(name=q_name, national_id=q_id, dob=q_dob)
            if res.get("matched") and res.get("snapshot"):
                _display_cloud_snapshot(res["snapshot"])
            else:
                reason = res.get("reason", "not_found")
                _set_cloud_text(f"未命中雲端病歷（原因：{reason}）")
        except Exception as exc:
            _set_cloud_text(f"核對失敗：{exc}")

    cloud_recent_combo.bind("<<ComboboxSelected>>", _on_cloud_select)
    ttk.Button(cloud_toolbar, text="🔄", width=3, command=_refresh_cloud_recent).pack(side="left", padx=2)
    ttk.Button(cloud_toolbar, text="2/3 核對", command=_on_cloud_quick_match).pack(side="left", padx=2)

    def _cancel_identity_poll() -> None:
        nonlocal identity_poll_after_id
        if identity_poll_after_id is not None:
            try:
                root.after_cancel(identity_poll_after_id)
            except Exception:
                pass
            identity_poll_after_id = None

    def _on_destroy(_event) -> None:
        nonlocal window_closed
        window_closed = True
        _cancel_cloud_poll()
        _cancel_identity_poll()

    root.bind("<Destroy>", _on_destroy, add="+")

    _set_cloud_text(cloud_summary_text or default_cloud_placeholder)
    paned.add(cloud_frame, weight=2)

    def _poll_identity_queue() -> None:
        nonlocal identity_poll_after_id
        identity_poll_after_id = None
        if window_closed:
            return
        try:
            auto_res = identity_queue.get_nowait()
        except queue.Empty:
            identity_poll_after_id = root.after(200, _poll_identity_queue)
            return
        if isinstance(auto_res, dict) and auto_res.get("matched") and auto_res.get("snapshot"):
            _display_cloud_snapshot(auto_res["snapshot"])

    def _start_background_identity_match(initial_id: Optional[dict]) -> None:
        nonlocal identity_poll_after_id

        def _worker() -> None:
            ident = initial_id
            try:
                if ident is None and fallback_identity_loader is not None:
                    ident = fallback_identity_loader()
                if not isinstance(ident, dict):
                    identity_queue.put(None)
                    return
                res = client.match_nhi_cloud(
                    name=ident.get("name"),
                    national_id=ident.get("national_id"),
                    dob=ident.get("dob"),
                )
                identity_queue.put(res if isinstance(res, dict) else None)
            except Exception:
                identity_queue.put(None)
            finally:
                ident = None

        threading.Thread(target=_worker, name="nhi-cloud-auto-match", daemon=True).start()
        identity_poll_after_id = root.after(200, _poll_identity_queue)

    if (patient_identity and isinstance(patient_identity, dict)) or fallback_identity_loader is not None:
        _start_background_identity_match(
            dict(patient_identity) if isinstance(patient_identity, dict) else None
        )
        patient_identity = None
    _refresh_cloud_recent()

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
