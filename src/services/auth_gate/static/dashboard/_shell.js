/* _shell.js — shared dashboard chrome.
 *
 *  - Populates `.app-bar .me` with the authed email + Sign out button.
 *  - Provides window.api.orch(path, init?) helper that prefixes /api/orch/
 *    so screens never embed the internal X-Internal-Key (server-side only).
 *  - Provides window.toast(msg, kind?) for one-line user feedback.
 *  - Idempotent + handles React-rendered topbars via MutationObserver.
 *
 *  Loaded via:  <script src="_shell.js" defer></script>
 */
(function () {
  "use strict";

  // ---------- DOM-ready helper ----------
  function onReady(fn) {
    if (document.readyState !== "loading") fn();
    else document.addEventListener("DOMContentLoaded", fn);
  }

  // ---------- Toast ----------
  function ensureToastHost() {
    let host = document.getElementById("__toast_host");
    if (host) return host;
    host = document.createElement("div");
    host.id = "__toast_host";
    host.className = "dashboard-toast-host";
    document.body.appendChild(host);
    return host;
  }
  function toast(msg, kind) {
    const host = ensureToastHost();
    const el = document.createElement("div");
    el.className = "dashboard-toast " + (kind || "info");
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => { el.classList.add("show"); }, 10);
    setTimeout(() => { el.classList.remove("show"); }, 3200);
    setTimeout(() => { el.remove(); }, 3700);
  }

  // ---------- Orch fetch helper ----------
  // Prefixes /api/orch/ so the request goes through nginx, which injects
  // X-Internal-Key server-side. Falls back to throwing structured error.
  async function orchFetch(path, init) {
    const url = path.startsWith("/api/orch/") ? path : "/api/orch/" + path.replace(/^\/+/, "");
    const opts = Object.assign({ credentials: "same-origin", headers: { "Accept": "application/json" } }, init || {});
    const r = await fetch(url, opts);
    if (!r.ok) {
      const txt = await r.text().catch(() => "");
      const err = new Error(`HTTP ${r.status} ${r.statusText} — ${txt.slice(0, 200)}`);
      err.status = r.status;
      err.body = txt;
      throw err;
    }
    const ct = r.headers.get("content-type") || "";
    if (ct.includes("application/json")) return r.json();
    return r.text();
  }

  // ---------- FieldSpecialist-360 fetch helper ----------
  // Direct route to the specialist-360-api service (port :8006). nginx /specialist-360/
  // location injects X-Internal-Key server-side and gates the call behind the
  // Google-SSO auth_request — browser never carries the internal key.
  // Mirrors orchFetch shape so consumers can swap helpers freely.
  async function specialist360Fetch(path, init) {
    const cleaned = path.replace(/^\/+/, "");
    const url = path.startsWith("/specialist-360/") ? path : "/specialist-360/" + cleaned;
    const opts = Object.assign({ credentials: "same-origin", headers: { "Accept": "application/json" } }, init || {});
    const r = await fetch(url, opts);
    if (!r.ok) {
      const txt = await r.text().catch(() => "");
      const err = new Error(`HTTP ${r.status} ${r.statusText} — ${txt.slice(0, 200)}`);
      err.status = r.status;
      err.body = txt;
      throw err;
    }
    const ct = r.headers.get("content-type") || "";
    if (ct.includes("application/json")) return r.json();
    return r.text();
  }

  // ---------- /auth/whoami ----------
  let whoamiCache = null;
  async function whoami() {
    if (whoamiCache) return whoamiCache;
    const r = await fetch("/auth/whoami", { credentials: "same-origin" });
    if (!r.ok) throw new Error("not authed");
    whoamiCache = await r.json();
    return whoamiCache;
  }

  // ---------- Topbar decoration ----------
  function buildSignoutForm(email) {
    // POST /auth/logout via a tiny form so it works without JS too.
    const form = document.createElement("form");
    form.action = "/auth/logout";
    form.method = "POST";
    form.style.display = "inline-flex";
    form.style.alignItems = "center";
    form.style.gap = "8px";
    form.style.margin = "0";

    const initials = (email || "?").slice(0, 1).toUpperCase();

    const avatar = document.createElement("span");
    avatar.className = "avatar";
    avatar.textContent = initials;

    const name = document.createElement("span");
    name.className = "name";
    name.title = email || "";
    name.textContent = email || "loading…";

    const signout = document.createElement("button");
    signout.type = "submit";
    signout.className = "signout";
    signout.title = "Sign out";
    signout.setAttribute("aria-label", "Sign out");
    signout.textContent = "Sign out";

    form.appendChild(avatar);
    form.appendChild(name);
    form.appendChild(signout);
    return form;
  }

  function decorateMe(el, email) {
    if (!el || el.dataset.decorated === "1") return;
    el.dataset.decorated = "1";
    // Remove existing children — we own this slot now.
    while (el.firstChild) el.removeChild(el.firstChild);
    el.appendChild(buildSignoutForm(email));
  }

  function decorateAll(email) {
    document.querySelectorAll(".app-bar .me").forEach((el) => decorateMe(el, email));
  }

  // Watch for React-rendered topbars.
  function watchForLateTopbars(email) {
    const obs = new MutationObserver(() => decorateAll(email));
    obs.observe(document.body, { childList: true, subtree: true });
    // Stop observing after 8 seconds (covers slow React mount).
    setTimeout(() => obs.disconnect(), 8000);
  }

  onReady(async () => {
    let email = "";
    try {
      const w = await whoami();
      email = (w && w.email) || "";
    } catch (e) {
      // Not authed — let the auth_request gate handle it. Render placeholder.
      email = "";
    }
    decorateAll(email);
    watchForLateTopbars(email);
  });

  // ---------- Public API ----------
  window.api = window.api || {};
  window.api.orch = orchFetch;
  window.api.specialist360 = specialist360Fetch;
  window.api.whoami = whoami;
  window.toast = toast;
})();
