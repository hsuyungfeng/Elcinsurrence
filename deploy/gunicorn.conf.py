"""Gunicorn 設定：正式 WSGI 伺服器（取代 Flask 開發伺服器）。

- 綁定位址由環境變數決定：預設 127.0.0.1:5000（僅本機）。
  要開放區域網路時設 ELC_SERVER_HOST=0.0.0.0；存取控制由應用層以
  請求來源位址把關（院內放行、院外 403），不需金鑰（見 deploy/README.md）。
- 單一 worker + 多執行緒：SQLite（CaseStore）與本機 LLM 呼叫不宜多程序寫入。
- 日誌寫入 logs/，崩潰（worker 例外、啟動失敗）同時輸出至 error log。
"""

import os

_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_log_dir = os.path.join(_root, "logs")
os.makedirs(_log_dir, exist_ok=True)

bind = "{}:{}".format(
    os.getenv("ELC_SERVER_HOST", "127.0.0.1"),
    os.getenv("ELC_SERVER_PORT", "5000"),
)

workers = 1
worker_class = "gthread"
threads = int(os.getenv("ELC_SERVER_THREADS", "8"))

# LLM 判定與文件產出可能耗時數分鐘，預設逾時放寬。
timeout = int(os.getenv("ELC_SERVER_TIMEOUT", "300"))
graceful_timeout = 30
keepalive = 5

# 單一 worker 同時服務長連線 SSE（/api/live/events），預設不啟用 max_requests 自動回收以免卡住 30 秒。
max_requests = int(os.getenv("ELC_GUNICORN_MAX_REQUESTS", "0"))
max_requests_jitter = 100

accesslog = os.path.join(_log_dir, "access.log")
errorlog = os.path.join(_log_dir, "error.log")
loglevel = os.getenv("ELC_SERVER_LOGLEVEL", "info")
# 將 worker 內 print()／未捕捉的 stdout/stderr 也寫入 error.log，避免崩潰訊息遺失。
capture_output = True
access_log_format = '%(t)s %(h)s "%(r)s" %(s)s %(L)ss'
logger_class = "elc_audit_engine.gunicorn_logging.SanitizingGunicornLogger"

# 程序名稱（ps／systemd 顯示用）。
proc_name = "elc-audit-engine"


def when_ready(server):
    """在 gunicorn master 就緒後啟動 UDP 探索應答（C2）。"""
    if os.getenv("ELC_DISCOVERY_ENABLED", "1") != "0":
        try:
            from elc_audit_engine.discovery_responder import start_responder

            start_responder()
            server.log.info("UDP discovery responder started in master process")
        except Exception as exc:
            server.log.warning("Failed to start UDP discovery responder: %s", exc)
