"""測試本機 8080 摘要產生器與離線規則降級。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from unittest.mock import patch

from elc_audit_engine.nhi_cloud.summarizer import NhiCloudSummaryWorker, summarize_cloud_emr


class _FakeResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_summarize_success_local_llm():
    def fake_urlopen(req, timeout=30.0):
        url = req.full_url
        if url.endswith("/v1/models"):
            return _FakeResp({"data": [{"id": "Qwen-Test"}]})
        return _FakeResp({"choices": [{"message": {"content": "1. 慢性病穩定"}}]})

    with patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
        text, source, status = summarize_cloud_emr({"diagnoses": ["I10"]}, base_url="http://127.0.0.1:8080")
    assert "慢性病穩定" in text
    assert source == "local_llm"
    assert status == "ready"


def test_summarize_offline_fallback():
    with patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")):
        text, source, status = summarize_cloud_emr(
            {"diagnoses": ["E11"], "medications": ["Metformin"], "labs": ["HbA1c 7.2"]},
            base_url="http://127.0.0.1:8080",
        )
    assert "離線規則式摘要" in text
    assert "E11" in text
    assert source == "fallback_rule"
    assert status == "fallback"


def test_worker_updates_store():
    updates = []

    class _FakeStore:
        def update_summary(self, sid, **kwargs):
            updates.append((sid, kwargs))

    worker = NhiCloudSummaryWorker(_FakeStore(), summarizer=lambda _r: ("ok summary", "local_llm", "ready"))
    worker.enqueue("snap-1", {"diagnoses": ["I10"]})
    worker.shutdown(wait=True)
    assert updates == [
        ("snap-1", {"summary_text": "ok summary", "summary_source": "local_llm", "summary_status": "ready"})
    ]
