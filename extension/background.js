const BRIDGE_URL = "http://127.0.0.1:47123";
const extApi = typeof browser !== "undefined" ? browser : chrome;

let pollTimer = null;
let failCount = 0;
let activeTabId = null;
let lastTabId = null;

if (extApi.tabs && extApi.tabs.onActivated) {
  extApi.tabs.onActivated.addListener((info) => {
    if (activeTabId !== null && activeTabId !== info.tabId) {
      lastTabId = activeTabId;
    }
    activeTabId = info.tabId;
  });
}

function setBadge(text, color) {
  try {
    if (extApi.browserAction) {
      extApi.browserAction.setBadgeText({ text });
      extApi.browserAction.setBadgeBackgroundColor({ color });
    }
  } catch (_e) {}
}

async function getActiveTab() {
  const tabs = await extApi.tabs.query({ active: true, currentWindow: true });
  return tabs && tabs.length ? tabs[0] : null;
}

async function sendToTab(tabId, message) {
  try {
    return await extApi.tabs.sendMessage(tabId, message);
  } catch (_err) {
    await extApi.tabs.executeScript(tabId, { file: "content.js" });
    return await extApi.tabs.sendMessage(tabId, message);
  }
}

async function postResult(id, payload) {
  try {
    await fetch(`${BRIDGE_URL}/result`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, result: payload }),
    });
  } catch (_err) {}
}

async function pollOnce() {
  let delay = 800;
  try {
    const resp = await fetch(`${BRIDGE_URL}/poll`, { cache: "no-store" });
    if (!resp.ok) throw new Error("bridge non-200");
    failCount = 0;
    setBadge("ON", "#22c55e");
    const cmd = await resp.json();

    if (cmd && cmd.action && cmd.action !== "none") {
      setBadge("...", "#38bdf8");
      try {
        if (cmd.action === "list_tabs") {
          const allTabs = await extApi.tabs.query({});
          const items = (allTabs || [])
            .map((t) => ({ id: t.id, title: t.title || "", url: t.url || "", active: !!t.active, lastAccessed: t.lastAccessed || 0 }))
            .sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0));
          await postResult(cmd.id, { ok: true, tabs: items.slice(0, 30) });
        } else if (cmd.action === "switch_tab") {
          const query = String((cmd.payload && cmd.payload.query) || "").trim().toLowerCase();
          const allTabs = await extApi.tabs.query({});
          const current = (allTabs || []).find((t) => t.active) || null;
          let target = null;

          if (!query || query === "last" || query === "previous" || query === "prev" || query === "back") {
            if (lastTabId !== null && (!current || lastTabId !== current.id)) {
              target = (allTabs || []).find((t) => t.id === lastTabId) || null;
            }
            if (!target) {
              const others = (allTabs || [])
                .filter((t) => !current || t.id !== current.id)
                .sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0));
              target = others[0] || null;
            }
          } else {
            target =
              (allTabs || []).find((t) => (t.title || "").toLowerCase().includes(query)) ||
              (allTabs || []).find((t) => (t.url || "").toLowerCase().includes(query)) ||
              null;
          }

          if (!target) {
            await postResult(cmd.id, { ok: false, error: `No matching tab found for '${query || "last"}'.` });
          } else {
            if (current && current.id !== target.id) {
              lastTabId = current.id;
              activeTabId = target.id;
            }
            await extApi.tabs.update(target.id, { active: true });
            if (target.windowId !== undefined && extApi.windows) {
              await extApi.windows.update(target.windowId, { focused: true });
            }
            await postResult(cmd.id, { ok: true, title: target.title || "", url: target.url || "" });
          }
        } else {
          const tab = await getActiveTab();
          if (!tab || !tab.id) {
            await postResult(cmd.id, { ok: false, error: "No active browser tab found." });
          } else if (cmd.action === "extract") {
            const data = await sendToTab(tab.id, { type: "extract_fields" });
            await postResult(cmd.id, { ok: true, ...data });
          } else if (cmd.action === "fill") {
            const payload = cmd.payload || {};
            const assignments = Array.isArray(payload) ? payload : (payload.assignments || []);
            const overwrite = Array.isArray(payload) ? false : !!payload.overwrite;
            const data = await sendToTab(tab.id, {
              type: "fill_fields",
              assignments,
              overwrite,
            });
            await postResult(cmd.id, data);
          } else if (cmd.action === "undo") {
            const data = await sendToTab(tab.id, { type: "undo_fill" });
            await postResult(cmd.id, data);
          }
        }
      } catch (tabErr) {
        await postResult(cmd.id, {
          ok: false,
          error: `Extension couldn't access this tab: ${String(tabErr?.message || tabErr)}`,
        });
      }
      setBadge("ON", "#22c55e");
      delay = 120;
    }
  } catch (_err) {
    failCount = Math.min(failCount + 1, 4);
    setBadge("OFF", "#64748b");
    delay = Math.min(2000, 800 + failCount * 300);
  } finally {
    pollTimer = setTimeout(pollOnce, delay);
  }
}

setBadge("OFF", "#64748b");
pollOnce();
