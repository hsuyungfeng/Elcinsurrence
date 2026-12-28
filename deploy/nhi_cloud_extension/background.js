// MV3 Service Worker：跨頁合併病患資料並上傳至院內 Ubuntu Server。
"use strict";

const SESSION_KEY = "nhi_cloud_merged_state";

async function loadConfig() {
  let defaults = { server_url: "http://127.0.0.1:5000", extension_token: "", source_pc: "" };
  try {
    const resp = await fetch(chrome.runtime.getURL("default_config.json"));
    if (resp.ok) {
      defaults = Object.assign(defaults, await resp.json());
    }
  } catch (_err) {
    // fallback to hardcoded defaults
  }
  const stored = await chrome.storage.local.get(["server_url", "extension_token", "source_pc"]);
  return {
    server_url: (stored.server_url || defaults.server_url || "").replace(/\/+$/, ""),
    extension_token: stored.extension_token || defaults.extension_token || "",
    source_pc: stored.source_pc || defaults.source_pc || "",
  };
}

function setBadge(text, color) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

async function mergeAndUpload(msg) {
  const data = await chrome.storage.session.get(SESSION_KEY);
  const state = data[SESSION_KEY] || {
    identity: { name: "", national_id: "", dob: "" },
    pages: {},
  };

  const incoming = msg.identity || {};
  const mergedIdentity = {
    name: incoming.name || state.identity.name || "",
    national_id: incoming.national_id || state.identity.national_id || "",
    dob: incoming.dob || state.identity.dob || "",
  };

  const pageKey = msg.url || "default";
  const nextPages = Object.assign({}, state.pages, {
    [pageKey]: {
      captured_at: msg.captured_at,
      table_rows: Array.isArray(msg.table_rows) ? msg.table_rows.slice(0, 120) : [],
    },
  });

  const nextState = { identity: mergedIdentity, pages: nextPages };
  await chrome.storage.session.set({ [SESSION_KEY]: nextState });

  if (!mergedIdentity.name && !mergedIdentity.national_id && !mergedIdentity.dob) {
    return;
  }

  const cfg = await loadConfig();
  if (!cfg.server_url || !cfg.extension_token) {
    setBadge("CFG", "#d97706");
    return;
  }

  try {
    const resp = await fetch(`${cfg.server_url}/api/nhi-cloud/ingest`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Elc-Extension-Token": cfg.extension_token,
      },
      body: JSON.stringify({
        patient: mergedIdentity,
        source_pc: cfg.source_pc,
        records: { pages: nextPages },
      }),
    });
    if (resp.ok) {
      setBadge("OK", "#16a34a");
    } else {
      setBadge("ERR", "#dc2626");
    }
  } catch (_err) {
    setBadge("ERR", "#dc2626");
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "NHI_CLOUD_PAGE_DATA") {
    mergeAndUpload(msg).then(() => sendResponse({ ok: true }));
    return true;
  }
  return false;
});
