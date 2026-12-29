(() => {
  if (window.__aakiFormBridgeLoaded) return;
  window.__aakiFormBridgeLoaded = true;

  const BLOCKED_INPUT_TYPES = new Set([
    "password", "hidden", "file", "submit", "button", "reset", "image"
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

    // Google Forms & modern card-based forms
    const listItem = el.closest('[role="listitem"], .form-group, .field, fieldset');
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

  function extractFields() {
    const nodes = document.querySelectorAll(
      'input, textarea, select, [contenteditable="true"]'
    );
    const fields = [];
    let idx = 0;

    for (const el of nodes) {
      if (el.disabled || el.readOnly) continue;
      const tag = el.tagName.toLowerCase();
      const type = tag === "input" ? (el.getAttribute("type") || "text").toLowerCase() : tag;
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
        current_value: tag === "select" ? (el.options[el.selectedIndex]?.text || "") : (el.value || el.innerText || "").trim(),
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

      fields.push(item);
      idx += 1;
    }

    return { url: location.href, title: document.title, fields };
  }

  function setNativeValue(el, value) {
    const tag = el.tagName.toLowerCase();
    if (el.isContentEditable) {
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

  function flashHighlight(el) {
    const prev = el.style.outline;
    const prevOffset = el.style.outlineOffset;
    el.style.outline = "2px solid #38bdf8";
    el.style.outlineOffset = "2px";
    setTimeout(() => {
      el.style.outline = prev;
      el.style.outlineOffset = prevOffset;
    }, 2400);
  }

  function fillFields(assignments) {
    const filled = [];
    const skipped = [];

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
      const ok = setNativeValue(el, String(entry.value ?? ""));
      if (ok) {
        flashHighlight(el);
        filled.push(label);
      } else {
        skipped.push(label);
      }
    }

    return { ok: true, filled, skipped };
  }

  const runtime = typeof browser !== "undefined" ? browser.runtime : chrome.runtime;
  runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !msg.type) return;
    if (msg.type === "extract_fields") {
      sendResponse(extractFields());
      return true;
    }
    if (msg.type === "fill_fields") {
      sendResponse(fillFields(msg.assignments));
      return true;
    }
  });
})();
