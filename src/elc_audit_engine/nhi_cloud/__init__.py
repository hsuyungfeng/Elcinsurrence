"""健保雲端病歷 2.0 核心模組：識別正規化、HMAC 盲索引、獨立 SQLite 儲存與 1 年摘要。"""

from .identity import (
    compute_identity_hmacs,
    load_or_create_secrets,
    mask_display,
    normalize_dob,
    normalize_name,
    normalize_national_id,
)
from .store import NhiCloudStore, get_default_nhi_cloud_store
from .summarizer import NhiCloudSummaryWorker, summarize_cloud_emr

__all__ = [
    "NhiCloudStore",
    "NhiCloudSummaryWorker",
    "compute_identity_hmacs",
    "get_default_nhi_cloud_store",
    "load_or_create_secrets",
    "mask_display",
    "normalize_dob",
    "normalize_name",
    "normalize_national_id",
    "summarize_cloud_emr",
]
