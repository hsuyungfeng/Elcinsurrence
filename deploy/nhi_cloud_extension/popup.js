"use strict";

async function loadPopup() {
  let defaults = { server_url: "http://127.0.0.1:5000", extension_token: "", source_pc: "" };
  try {
    const resp = await fetch(chrome.runtime.getURL("default_config.json"));
    if (resp.ok) {
      defaults = Object.assign(defaults, await resp.json());
    }
  } catch (_err) {
    // ignore
  }
  const stored = await chrome.storage.local.get(["server_url", "extension_token", "source_pc"]);
  document.getElementById("server_url").value = stored.server_url || defaults.server_url || "";
  document.getElementById("extension_token").value = stored.extension_token || defaults.extension_token || "";
  document.getElementById("source_pc").value = stored.source_pc || defaults.source_pc || "";
}

async function saveAndCheck() {
  const statusEl = document.getElementById("status");
  const serverUrl = document.getElementById("server_url").value.trim().replace(/\/+$/, "");
  const token = document.getElementById("extension_token").value.trim();
  const sourcePc = document.getElementById("source_pc").value.trim();

  await chrome.storage.local.set({
    server_url: serverUrl,
    extension_token: token,
    source_pc: sourcePc,
  });

  statusEl.textContent = "連線測試中...";
  try {
    const resp = await fetch(`${serverUrl}/api/nhi-cloud/health`, {
      method: "GET",
      headers: { "X-Elc-Extension-Token": token },
    });
    if (resp.ok) {
      statusEl.textContent = "連線成功（綠燈）";
    } else {
      statusEl.textContent = `連線失敗：HTTP ${resp.status}`;
    }
  } catch (_err) {
    statusEl.textContent = "無法連線至內網伺服器";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  loadPopup();
  document.getElementById("save_btn").addEventListener("click", saveAndCheck);
});
