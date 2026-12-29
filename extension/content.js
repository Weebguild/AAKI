(() => {
  if (window.__aakiFormBridgeLoaded) return;
  window.__aakiFormBridgeLoaded = true;
  window.__aakiLastFill = [];

  const BLOCKED_INPUT_TYPES = new Set([
    "password", "hidden", "submit", "button", "reset", "image"
  ]);
  const BLOCKED_AUTOCOMPLETE = /password|one-time-code|cc-|card|cvc|cvv/i;
  const BLOCKED_LABEL = /password|passcode|otp|one[- ]time|cvv|cvc|card number|credit card|debit card|aadhaar|aadhar|ssn|social security|pan number/i;

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function resolveLabel(el) {
    const aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim();

    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const txt = labelledBy
        .split(/\s+/)
        .map((id) => document.getElementById(id)?.innerText || "")
        .join(" ")
        .trim();
      if (txt) return txt.slice(0, 140);
    }

    if (el.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab && lab.innerText.trim()) return lab.innerText.trim().slice(0, 140);
    }

    const wrapLabel = el.closest("label");
    if (wrapLabel && wrapLabel.innerText.trim()) {
      return wrapLabel.innerText.trim().slice(0, 140);
    }

    const listItem = el.closest('[role="listitem"], .form-group, .field, fieldset, .row');
    if (listItem) {
      const heading = listItem.querySelector('[role="heading"], legend, label, .freebirdFormviewerComponentsQuestionBaseTitle');
      if (heading && heading.innerText.trim()) return heading.innerText.trim().slice(0, 140);
    }

    return (
      el.getAttribute("placeholder") ||
      el.getAttribute("name") ||
      el.getAttribute("id") ||
      ""
    ).trim().slice(0, 140);
  }

  function isSensitive(el, label) {
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (BLOCKED_INPUT_TYPES.has(type)) return true;
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (BLOCKED_AUTOCOMPLETE.test(ac)) return true;
    const combined = `${label} ${el.getAttribute("name") || ""} ${el.getAttribute("id") || ""}`;
    return BLOCKED_LABEL.test(combined);
  }

  function getCurrentValue(el, tag) {
    if (tag === "select") return el.options[el.selectedIndex]?.text || "";
    if (el.isContentEditable) return (el.innerText || "").trim();
    return (el.value || "").trim();
  }

  function extractFields() {
    const nodes = document.querySelectorAll(
      'input, textarea, select, [contenteditable="true"], [role="combobox"]'
    );
    const seen = new Set();
    const fields = [];
    let idx = 0;

    for (const el of nodes) {
      if (seen.has(el) || el.disabled || el.readOnly) continue;
      seen.add(el);

      const tag = el.tagName.toLowerCase();
      const role = (el.getAttribute("role") || "").toLowerCase();
      const type = role === "combobox"
        ? "combobox"
        : tag === "input"
          ? (el.getAttribute("type") || "text").toLowerCase()
          : tag;
      if (tag === "input" && BLOCKED_INPUT_TYPES.has(type)) continue;

      const label = resolveLabel(el);
      if (isSensitive(el, label)) continue;

      el.setAttribute("data-aaki-idx", String(idx));

      const item = {
        idx,
        tag,
        type,
        label,
        placeholder: (el.getAttribute("placeholder") || "").trim(),
        name: (el.getAttribute("name") || "").trim(),
        required: !!(el.required || el.getAttribute("aria-required") === "true"),
        current_value: getCurrentValue(el, tag),
        visible: isVisible(el),
      };

      if (type === "radio" || type === "checkbox") {
        item.option_value = (el.getAttribute("value") || "").trim();
        item.checked = !!el.checked;
      }

      if (tag === "select") {
        item.options = Array.from(el.options)
          .slice(0, 40)
          .map((o) => ({ value: o.value, text: o.text.trim() }));
      }

      if (type === "file") {
        item.accept = (el.getAttribute("accept") || "").trim();
        item.has_file = !!(el.files && el.files.length > 0);
      }

      fields.push(item);
      idx += 1;
    }

    return { url: location.href, title: document.title, fields };
  }

  function flashOutline(el, color) {
    const prev = el.style.outline;
    const prevOffset = el.style.outlineOffset;
    el.style.outline = `2px solid ${color}`;
    el.style.outlineOffset = "2px";
    setTimeout(() => {
      el.style.outline = prev;
      el.style.outlineOffset = prevOffset;
    }, 2400);
  }

  async function selectComboboxOption(el, value) {
    const want = String(value).trim().toLowerCase();
    if (!want) return false;
    el.focus();
    el.click();
    await new Promise((r) => setTimeout(r, 120));

    const opts = Array.from(document.querySelectorAll('[role="option"], [id*="-option-"]'));
    const match =
      opts.find((o) => (o.innerText || "").trim().toLowerCase() === want) ||
      opts.find((o) => (o.innerText || "").trim().toLowerCase().includes(want));

    if (match) {
      match.click();
      return true;
    }
    el.blur();
    return false;
  }

  async function setNativeValue(el, value, overwrite = false) {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute("role") || "").toLowerCase();

    if (role === "combobox") {
      return await selectComboboxOption(el, value);
    }

    if (el.isContentEditable) {
      const prev = (el.innerText || "").trim();
      if (prev && !overwrite) return "skipped_non_empty";
      el.focus();
      el.textContent = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      el.blur();
      return true;
    }

    if (tag === "select") {
      const target = String(value).trim().toLowerCase();
      const opt = Array.from(el.options).find(
        (o) =>
          o.text.trim().toLowerCase() === target ||
          o.value.trim().toLowerCase() === target ||
          o.text.trim().toLowerCase().includes(target)
      );
      if (!opt) return false;
      el.value = opt.value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      el.blur();
      return true;
    }

    if (tag === "input") {
      const itype = (el.getAttribute("type") || "text").toLowerCase();
      if (itype === "radio" || itype === "checkbox") {
        const want = String(value).trim().toLowerCase();
        const shouldCheck = !["false", "0", "no", "off", ""].includes(want);
        if (Boolean(el.checked) !== shouldCheck) {
          el.click();
          if (Boolean(el.checked) !== shouldCheck) {
            el.checked = shouldCheck;
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
        return true;
      }
    }

    const prev = (el.value || "").trim();
    if (prev && !overwrite) return "skipped_non_empty";

    const proto = tag === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    el.focus();
    if (setter) {
      setter.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.blur();
    return true;
  }

  function attachBase64File(el, fileSpec, overwrite = false) {
    if (!fileSpec || !fileSpec.file_b64 || !fileSpec.file_name) {
      return { ok: false, error: "missing file payload" };
    }
    if (el.files && el.files.length > 0 && !overwrite) return "skipped_non_empty";
    try {
      const bin = atob(fileSpec.file_b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      const mime = fileSpec.mime_type || "application/pdf";
      const file = new File([bytes], fileSpec.file_name, { type: mime });
      const dt = new DataTransfer();
      dt.items.add(file);
      el.files = dt.files;
      if (!el.files || el.files.length === 0) {
        // Firefox WebExtension Xray fallback: construct DataTransfer in page context if available
        if (typeof window.wrappedJSObject !== "undefined" && typeof cloneInto === "function") {
          const pageBytes = cloneInto(bytes, window.wrappedJSObject);
          const pageFile = new window.wrappedJSObject.File(
            cloneInto([pageBytes], window.wrappedJSObject),
            fileSpec.file_name,
            cloneInto({ type: mime }, window.wrappedJSObject)
          );
          const pageDt = new window.wrappedJSObject.DataTransfer();
          pageDt.items.add(pageFile);
          el.wrappedJSObject.files = pageDt.files;
        }
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      if (!el.files || el.files.length === 0) {
        return { ok: false, error: "browser rejected synthetic FileList" };
      }
      return true;
    } catch (err) {
      return { ok: false, error: String(err?.message || err) };
    }
  }

  async function fillFields(assignments, overwrite = false) {
    const filled = [];
    const skipped = [];
    const keptExisting = [];
    const errors = [];
    const snapshot = [];

    for (const entry of assignments || []) {
      const el = document.querySelector(`[data-aaki-idx="${entry.idx}"]`);
      if (!el) {
        skipped.push(entry.label || `#${entry.idx}`);
        continue;
      }
      const label = resolveLabel(el) || entry.label || `#${entry.idx}`;
      if (isSensitive(el, label)) {
        skipped.push(label);
        continue;
      }

      const tag = el.tagName.toLowerCase();
      const itype = (el.getAttribute("type") || "").toLowerCase();
      const prior = {
        el,
        tag,
        itype,
        isContentEditable: !!el.isContentEditable,
        value: el.value,
        checked: !!el.checked,
        text: el.textContent,
      };

      const res =
        tag === "input" && itype === "file"
          ? attachBase64File(el, entry.file, overwrite)
          : await setNativeValue(el, String(entry.value ?? ""), overwrite);
      if (res === "skipped_non_empty") {
        keptExisting.push(label);
      } else if (res === true) {
        snapshot.push(prior);
        flashOutline(el, "#38bdf8");
        filled.push(label);
      } else {
        if (res && typeof res === "object" && res.error) {
          errors.push(`${label}: ${res.error}`);
        }
        skipped.push(label);
      }
    }

    if (snapshot.length) {
      window.__aakiLastFill = snapshot;
    }
    return { ok: true, filled, skipped, kept_existing: keptExisting, errors };
  }

  function undoFill() {
    const snap = window.__aakiLastFill || [];
    if (!snap.length) {
      return { ok: false, error: "Nothing to undo on this tab.", restored_count: 0 };
    }
    let restored = 0;
    for (const item of snap) {
      const el = item.el;
      if (!el || !el.isConnected) continue;
      if (item.isContentEditable) {
        el.textContent = item.text ?? "";
      } else if (item.tag === "input" && item.itype === "file") {
        try {
          el.files = new DataTransfer().files;
        } catch (_e) {
          el.value = "";
        }
      } else if (item.tag === "input" && (item.itype === "radio" || item.itype === "checkbox")) {
        el.checked = !!item.checked;
      } else {
        const proto = item.tag === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
        if (setter) setter.call(el, item.value ?? "");
        else el.value = item.value ?? "";
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      flashOutline(el, "#fbbf24");
      restored += 1;
    }
    window.__aakiLastFill = [];
    return { ok: true, restored_count: restored };
  }

  const runtime = typeof browser !== "undefined" ? browser.runtime : chrome.runtime;
  runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !msg.type) return;
    if (msg.type === "extract_fields") {
      sendResponse(extractFields());
      return true;
    }
    if (msg.type === "fill_fields") {
      fillFields(msg.assignments, !!msg.overwrite).then(sendResponse);
      return true;
    }
    if (msg.type === "undo_fill") {
      sendResponse(undoFill());
      return true;
    }
  });
})();
