"""Gunicorn 存取日誌脫敏器（Phase 44：避免 access.log 留存明文 ROC ID）。"""

from __future__ import annotations

import gunicorn.glogging

from elc_audit_engine.audit_log import sanitize_audit_text


class SanitizingGunicornLogger(gunicorn.glogging.Logger):
    """覆寫 Gunicorn Logger.atoms()，對請求行／路徑／查詢字串執行 ROC ID 脫敏。"""

    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        for key in ("r", "U", "q"):
            val = atoms.get(key)
            if isinstance(val, str) and val:
                atoms[key] = sanitize_audit_text(val)
        return atoms
