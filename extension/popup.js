const BRIDGE_URL = "http://127.0.0.1:47123";
const dotEl = document.getElementById("dot");
const statusEl = document.getElementById("status");
const msgEl = document.getElementById("msg");

async function refreshHealth() {
  try {
    const r = await fetch(`${BRIDGE_URL}/health`, { cache: "no-store" });
    if (!r.ok) throw new Error();
    const data = await r.json();
    if (data.ok) {
      dotEl.className = "dot on";
      statusEl.textContent = "Connected to AAKI";
      return;
    }
  } catch (_e) {}
  dotEl.className = "dot";
  statusEl.textContent = "AAKI not reachable";
}

async function trigger(mode) {
  msgEl.textContent = mode === "undo" ? "Undoing…" : "Filling…";
  try {
    const r = await fetch(`${BRIDGE_URL}/trigger`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    const data = await r.json();
    if (data.ok) {
      if (mode === "undo") {
        msgEl.textContent = `Restored ${data.restored_count ?? 0} field(s).`;
      } else {
        msgEl.textContent = `Filled ${data.filled_count ?? 0}, skipped ${data.skipped_count ?? 0}.`;
      }
    } else {
      msgEl.textContent = data.error || "Failed.";
    }
  } catch (_e) {
    msgEl.textContent = "AAKI bridge offline.";
  }
}

document.getElementById("fillBtn").addEventListener("click", () => trigger("fill"));
document.getElementById("undoBtn").addEventListener("click", () => trigger("undo"));
refreshHealth();
