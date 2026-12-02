/* _adhoc.js — M15 "Add Manual VOC" workbench UI.
 *
 *  Surfaces:
 *   - .adhoc-btn buttons on index.html / 04-reviewer-queue / 05-reviewer-detail
 *   - vanilla <dialog> modal injected on first open (template inline below;
 *     reference copy in _adhoc_modal.html)
 *   - Triage queue tab on 04-reviewer-queue (window.AdhocTriage.render)
 *
 *  XSS discipline: every dynamic string written into innerHTML is passed
 *  through escapeHtml() first. Static template strings contain no user
 *  data. Where possible we use textContent / DOM construction instead.
 *
 *  API surface (all browser-side; nginx injects X-Internal-Key server-side):
 *   - POST   /adhoc/v1/adhoc/complaint           (create)
 *   - GET    /adhoc/v1/adhoc/complaint/{id}      (poll for extraction)
 *   - PATCH  /adhoc/v1/adhoc/complaint/{id}      (override / lifecycle)
 *   - GET    /adhoc/v1/adhoc/complaint/recent    (triage queue)
 *   - GET    /api/orch/v1/order-patient/{rid}    (preview customer on blur)
 *   - GET    /api/orch/v1/coc-catalog/categories (enum prefetch; falls back)
 *
 *  Path assumptions documented at the bottom of this file.
 *
 *  Loaded via:  <script src="_adhoc.js" defer></script>
 */
(function () {
  "use strict";

  // ───────────────────────── helpers ─────────────────────────
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.from((root || document).querySelectorAll(sel)); }

  function escapeHtml(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function setText(el, t) { if (el) el.textContent = (t == null ? "" : String(t)); }

  function uuidv4() {
    if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      var r = Math.random() * 16 | 0, v = c === "x" ? r : (r & 0x3 | 0x8);
      return v.toString(16);
    });
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var args = arguments, self = this;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(self, args); }, ms);
    };
  }

  function toast(msg, kind) { if (window.toast) window.toast(msg, kind); }

  // ───────────────────────── fetch wrappers ─────────────────────────
  // M15 adhoc-api lives at nginx prefix /adhoc/* (mirrors /specialist-360/* and
  // /freshdesk-recent/*). nginx injects X-Internal-Key server-side and gates
  // the call behind the Google-SSO auth_request — browser never carries the
  // internal key. Same shape as window.api.orch.
  async function adhocFetch(path, init) {
    var cleaned = path.replace(/^\/+/, "");
    var url = path.startsWith("/adhoc/") ? path : "/adhoc/" + cleaned;
    var opts = Object.assign({
      credentials: "same-origin",
      headers: { "Accept": "application/json" },
    }, init || {});
    var r = await fetch(url, opts);
    if (!r.ok) {
      var txt = await r.text().catch(function () { return ""; });
      var err = new Error("HTTP " + r.status + " " + r.statusText + " — " + txt.slice(0, 200));
      err.status = r.status;
      err.body = txt;
      throw err;
    }
    var ct = r.headers.get("content-type") || "";
    if (ct.includes("application/json")) return r.json();
    return r.text();
  }

  // ───────────────────────── enums ─────────────────────────
  var SENTIMENTS = ["positive", "neutral", "mixed", "negative", "distressed"];
  var SOURCES = [
    "email", "whatsapp", "chat", "phone_off_record",
    "verbal_walkin", "internal_observation", "other",
  ];
  var FALLBACK_CATEGORIES = [
    { category: "Lab",       subcategories: ["Test result", "Sample handling", "Report delay", "Other"] },
    { category: "Logistics", subcategories: ["Late pickup", "No-show", "Wrong slot", "Other"] },
    { category: "Service",   subcategories: ["Behaviour", "Grooming", "Communication", "Other"] },
    { category: "Tech",      subcategories: ["App crash", "Booking flow", "Payment", "Other"] },
    { category: "Support",   subcategories: ["Slow reply", "Wrong info", "Unresolved", "Other"] },
  ];
  var IMG_DOMAIN_RE = /^(https?:\/\/)?(?:[a-z0-9-]+\.)*(s3\.amazonaws\.com|s3\.[a-z0-9-]+\.amazonaws\.com|NorthstarOps-static\.s3\.[a-z0-9-]+\.amazonaws\.com|files\.slack\.com|cdn\.slack-files\.com|web\.whatsapp\.com|pps\.whatsapp\.net|cloudflarestorage\.com|r2\.cloudflarestorage\.com|NorthstarOps\.in|ops_host\.dev)\/.+/i;

  // ───────────────────────── modal lifecycle ─────────────────────────
  var modalEl = null;
  var modalCtx = null;

  // Template — STATIC string with no user-data interpolation.
  // Kept in sync with the reference copy at _adhoc_modal.html.
  var MODAL_TEMPLATE = [
    '<dialog id="adhoc-modal" class="adhoc-modal" aria-labelledby="adhoc-modal-title">',
    '  <div class="adhoc-modal-inner">',
    '    <header class="adhoc-modal-header">',
    '      <span class="eyebrow">M15 · Adhoc VOC</span>',
    '      <h2 id="adhoc-modal-title">Add Manual VOC</h2>',
    '      <button type="button" class="close-x" aria-label="Close" data-act="close">&times;</button>',
    '    </header>',
    '    <div class="adhoc-stages" role="tablist" aria-label="Modal stages">',
    '      <span class="stage cur" data-stage="input">1 · Input</span>',
    '      <span class="stage" data-stage="extracting">2 · Extracting</span>',
    '      <span class="stage" data-stage="review">3 · Review</span>',
    '    </div>',
    '    <div class="adhoc-modal-body">',
    '      <div data-stage-panel="input">',
    '        <div class="adhoc-error-banner hidden" data-role="input-error" role="alert"></div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-request-id">Request ID <span class="req" aria-hidden="true">*</span><span class="hint">Validated on blur against customer 360</span></label>',
    '          <input type="text" id="adhoc-request-id" name="request_id" autocomplete="off" spellcheck="false" placeholder="BLR1234567" />',
    '          <div class="adhoc-preview" data-role="request-preview" aria-live="polite"></div>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-channel-source">How did this reach us? <span class="req" aria-hidden="true">*</span><span class="hint">Required</span></label>',
    '          <select id="adhoc-channel-source" name="channel_source" required>',
    '            <option value="">Select a channel…</option>',
    '            <option value="email">Email</option>',
    '            <option value="whatsapp">WhatsApp</option>',
    '            <option value="call">Call</option>',
    '            <option value="walk_in">Walk-in</option>',
    '            <option value="other">Other</option>',
    '          </select>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-raw-content">Message / Email body<span class="hint">At least one of body or screenshot URL required</span></label>',
    '          <textarea id="adhoc-raw-content" name="raw_content" rows="9" maxlength="20000" placeholder="Paste customer\'s email / WhatsApp / chat message here…"></textarea>',
    '          <div class="adhoc-char-counter" data-role="char-counter">0 / 20000</div>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <span class="lbl-row">Screenshot URLs<span class="hint">S3 / R2 / Slack / WhatsApp pre-hosted</span></span>',
    '          <div class="adhoc-url-list" data-role="url-list"></div>',
    '          <button type="button" class="adhoc-add-url" data-act="add-url">+ Add another URL</button>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-entered-by">Entered by<span class="hint">Auto from session</span></label>',
    '          <input type="text" id="adhoc-entered-by" name="entered_by" readonly />',
    '        </div>',
    '      </div>',
    '      <div data-stage-panel="extracting" hidden>',
    '        <div class="adhoc-extracting">',
    '          <div class="spin" aria-hidden="true"></div>',
    '          <h3>Extracting structured fields…</h3>',
    '          <p>Claude Sonnet 4.6 is reading the paste, classifying category/sentiment, and inferring the source channel. Typically 3-8 seconds.</p>',
    '          <div class="progress" data-role="poll-progress">elapsed 0s</div>',
    '          <div class="timeout-actions" data-role="timeout-actions" hidden>',
    '            <button type="button" class="btn btn-ghost" data-act="poll-cancel">Save as draft</button>',
    '            <button type="button" class="btn btn-primary" data-act="poll-retry">Keep waiting</button>',
    '          </div>',
    '        </div>',
    '      </div>',
    '      <div data-stage-panel="review" hidden>',
    '        <div class="adhoc-error-banner hidden" data-role="review-error" role="alert"></div>',
    '        <div class="adhoc-review-summary" data-role="review-summary"></div>',
    '        <div class="adhoc-review-section-title">LLM extracted · you can edit</div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-summary">Summary <span class="hint" data-role="flag-summary"></span></label>',
    '          <textarea id="adhoc-summary" name="override_summary" rows="3" maxlength="500"></textarea>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-category">Category <span class="hint" data-role="flag-category"></span></label>',
    '          <select id="adhoc-category" name="override_category"></select>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <label for="adhoc-subcategory">Subcategory <span class="hint" data-role="flag-subcategory"></span></label>',
    '          <select id="adhoc-subcategory" name="override_subcategory"></select>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <span class="lbl-row">Sentiment <span class="hint" data-role="flag-sentiment"></span></span>',
    '          <div class="adhoc-radio-row" data-role="sentiment-row"></div>',
    '        </div>',
    '        <div class="adhoc-field">',
    '          <span class="lbl-row">Source (inferred)</span>',
    '          <div class="adhoc-radio-row" data-role="source-row"></div>',
    '        </div>',
    '        <div class="adhoc-note">Override fields you correct will mark this row <b>has_override=true</b>; tracked for LLM quality monitoring via <span class="mono">/stats/extractor-quality</span>.</div>',
    '      </div>',
    '    </div>',
    '    <footer class="adhoc-modal-footer">',
    '      <span class="spacer" data-role="footer-status"></span>',
    '      <button type="button" class="btn btn-ghost" data-act="cancel">Cancel</button>',
    '      <button type="button" class="btn btn-primary" data-act="submit" data-stage-btn="input" disabled>Submit · Extract</button>',
    '      <button type="button" class="btn btn-ghost" data-act="save-draft" data-stage-btn="review" hidden>Save draft</button>',
    '      <button type="button" class="btn btn-primary" data-act="save-open" data-stage-btn="review" hidden>Save &amp; Open case</button>',
    '    </footer>',
    '  </div>',
    '</dialog>',
  ].join("\n");

  function ensureModal() {
    if (modalEl) return modalEl;
    var host = document.createElement("div");
    host.innerHTML = MODAL_TEMPLATE; // STATIC template, no user data
    modalEl = host.firstElementChild;
    document.body.appendChild(modalEl);
    wireModal(modalEl);
    return modalEl;
  }

  function wireModal(root) {
    root.addEventListener("click", function (ev) {
      var act = ev.target.closest && ev.target.closest("[data-act]");
      if (!act) return;
      var name = act.getAttribute("data-act");
      switch (name) {
        case "close": closeModal(); break;
        case "cancel": closeModal(); break;
        case "add-url": addUrlRow(); break;
        case "submit": doSubmit(); break;
        case "save-draft": doSaveDraft(); break;
        case "save-open": doSaveAndOpen(); break;
        case "poll-cancel":
          stopPolling();
          closeModal();
          toast("Saved as draft — open from triage tab to review extraction later", "info");
          break;
        case "poll-retry":
          modalCtx.pollStart = Date.now();
          $('[data-role="timeout-actions"]', root).hidden = true;
          startPolling();
          break;
        case "remove-url":
          var row = ev.target.closest(".adhoc-url-row");
          if (row && row.parentNode) row.parentNode.removeChild(row);
          revalidateInput();
          break;
      }
    });

    root.addEventListener("close", function () { stopPolling(); });
    root.addEventListener("cancel", function (ev) { ev.preventDefault(); closeModal(); });

    // Click on backdrop closes
    root.addEventListener("click", function (ev) {
      if (ev.target === root) closeModal();
    });

    var rid = $("#adhoc-request-id", root);
    rid.addEventListener("blur", onRequestIdBlur);
    rid.addEventListener("input", debounce(function () { revalidateInput(); }, 120));

    var channel = $("#adhoc-channel-source", root);
    channel.addEventListener("change", revalidateInput);

    var ta = $("#adhoc-raw-content", root);
    ta.addEventListener("input", function () {
      var n = ta.value.length;
      var el = $('[data-role="char-counter"]', root);
      setText(el, n + " / 20000");
      el.classList.toggle("warn", n > 16000);
      el.classList.toggle("over", n >= 20000);
      revalidateInput();
    });

    var review = root.querySelector('[data-stage-panel="review"]');
    review.addEventListener("change", onReviewChange);
    review.addEventListener("input", debounce(onReviewChange, 350));
  }

  function openModal(opts) {
    opts = opts || {};
    ensureModal();
    resetState();
    var rid = $("#adhoc-request-id", modalEl);
    rid.value = opts.requestId || "";
    var enteredBy = $("#adhoc-entered-by", modalEl);
    enteredBy.value = "";
    if (window.api && window.api.whoami) {
      window.api.whoami().then(function (w) {
        enteredBy.value = (w && w.email) || "";
      }).catch(function () { enteredBy.value = ""; });
    } else if (window.APP_USER && window.APP_USER.email) {
      enteredBy.value = window.APP_USER.email;
    }

    if (typeof modalEl.showModal === "function") modalEl.showModal();
    else modalEl.setAttribute("open", "");

    addUrlRow();
    if (opts.requestId) onRequestIdBlur();
    revalidateInput();
    setTimeout(function () {
      if (opts.requestId) $("#adhoc-raw-content", modalEl).focus();
      else rid.focus();
    }, 50);
  }

  function closeModal() {
    if (!modalEl) return;
    stopPolling();
    if (typeof modalEl.close === "function" && modalEl.open) modalEl.close();
    else modalEl.removeAttribute("open");
  }

  function resetState() {
    modalCtx = {
      stage: "input",
      complaintId: null,
      idempotencyKey: uuidv4(),
      pollTimer: null,
      pollStart: 0,
      llmRow: null,
      categories: null,
      prefillRequestId: null,
    };
    $$('[data-stage-panel]', modalEl).forEach(function (p) {
      p.hidden = (p.getAttribute("data-stage-panel") !== "input");
    });
    $$('.adhoc-stages .stage', modalEl).forEach(function (s) {
      s.classList.toggle("cur", s.getAttribute("data-stage") === "input");
      s.classList.remove("done");
    });
    $$('[data-stage-btn]', modalEl).forEach(function (b) {
      b.hidden = b.getAttribute("data-stage-btn") !== "input";
    });
    $("#adhoc-raw-content", modalEl).value = "";
    $("#adhoc-channel-source", modalEl).value = "";
    setText($('[data-role="char-counter"]', modalEl), "0 / 20000");
    var urlList = $('[data-role="url-list"]', modalEl);
    while (urlList && urlList.firstChild) urlList.removeChild(urlList.firstChild);
    hideBanner('input-error');
    hideBanner('review-error');
    setText($('[data-role="request-preview"]', modalEl), "");
    $('[data-role="request-preview"]', modalEl).className = "adhoc-preview";
    setText($('[data-role="footer-status"]', modalEl), "");
  }

  function setStage(name) {
    modalCtx.stage = name;
    $$('[data-stage-panel]', modalEl).forEach(function (p) {
      p.hidden = (p.getAttribute("data-stage-panel") !== name);
    });
    $$('.adhoc-stages .stage', modalEl).forEach(function (s) {
      var st = s.getAttribute("data-stage");
      var order = { input: 0, extracting: 1, review: 2 };
      s.classList.toggle("cur", st === name);
      s.classList.toggle("done", order[st] < order[name]);
    });
    $$('[data-stage-btn]', modalEl).forEach(function (b) {
      b.hidden = b.getAttribute("data-stage-btn") !== name;
    });
  }

  // ───────────────────────── url repeater ─────────────────────────
  // STATIC innerHTML template — no user data.
  function addUrlRow(value) {
    var host = $('[data-role="url-list"]', modalEl);
    var row = document.createElement("div");
    row.className = "adhoc-url-row";
    // STATIC template; user data goes into input.value (set via DOM, not HTML)
    row.innerHTML =
      '<input type="url" class="adhoc-url-input" placeholder="https://… (S3 / R2 / Slack / WhatsApp)" />'
      + '<span class="row-warn" data-role="row-warn" hidden>outside allowlist</span>'
      + '<button type="button" class="row-x" data-act="remove-url" aria-label="Remove URL">&times;</button>';
    host.appendChild(row);
    var inp = row.querySelector("input");
    if (value) inp.value = value;
    inp.addEventListener("input", function () {
      var warn = row.querySelector('[data-role="row-warn"]');
      if (inp.value && !IMG_DOMAIN_RE.test(inp.value.trim())) {
        warn.hidden = false;
      } else {
        warn.hidden = true;
      }
      revalidateInput();
    });
  }

  function collectUrls() {
    return $$('.adhoc-url-input', modalEl)
      .map(function (i) { return (i.value || "").trim(); })
      .filter(function (v) { return v.length > 0; });
  }

  // ───────────────────────── validation ─────────────────────────
  function revalidateInput() {
    var rid = ($("#adhoc-request-id", modalEl).value || "").trim();
    var channelSource = $("#adhoc-channel-source", modalEl).value || "";
    var body = $("#adhoc-raw-content", modalEl).value || "";
    var urls = collectUrls();
    var ok = !!rid && !!channelSource && (body.trim().length > 0 || urls.length > 0);
    var submitBtn = modalEl.querySelector('[data-act="submit"]');
    if (submitBtn) submitBtn.disabled = !ok;
  }

  function showBanner(role, msg, kind) {
    var el = modalEl.querySelector('[data-role="' + role + '"]');
    if (!el) return;
    setText(el, msg); // textContent — safe even if msg has special chars
    el.classList.remove("hidden");
    el.classList.toggle("warn", kind === "warn");
  }
  function hideBanner(role) {
    var el = modalEl.querySelector('[data-role="' + role + '"]');
    if (el) el.classList.add("hidden");
  }

  // ───────────────────────── request_id preview ─────────────────────────
  function normalizeRid(v) {
    if (!v) return "";
    v = String(v).trim().replace(/\s+/g, "");
    return v.replace(/^([A-Za-z]+)/, function (_, p) { return p.toUpperCase(); });
  }

  async function onRequestIdBlur() {
    var input = $("#adhoc-request-id", modalEl);
    var raw = input.value || "";
    var rid = normalizeRid(raw);
    if (rid !== raw) input.value = rid;
    var prev = $('[data-role="request-preview"]', modalEl);
    if (!rid) { prev.className = "adhoc-preview"; setText(prev, ""); return; }
    prev.className = "adhoc-preview loading";
    setText(prev, "Checking customer 360…");
    try {
      var row = await window.api.orch("/v1/order-patient/" + encodeURIComponent(rid));
      var name = row && (row.customer_name || row.patient_name || row.name) || "(name redacted)";
      var ch = row && (row.channel || row.order_channel || "");
      var od = row && (row.order_date || row.created_at || "");
      var em = row && (row.specialist_name || row.specialist_id || "");
      var line = "✓ " + name + (ch ? " · " + ch : "") + (od ? " · " + String(od).slice(0, 10) : "");
      if (em) line += " · FieldSpecialist " + em;
      prev.className = "adhoc-preview ok";
      setText(prev, line); // textContent — safe
    } catch (e) {
      prev.className = "adhoc-preview err";
      if (e && e.status === 404) setText(prev, "✗ Not found in customer 360");
      else setText(prev, "✗ Preview failed (" + (e.status || "?") + ")");
    }
  }

  // ───────────────────────── submit (stage 1 → 2) ─────────────────────────
  async function doSubmit() {
    hideBanner('input-error');
    var rid = normalizeRid($("#adhoc-request-id", modalEl).value);
    var channelSource = $("#adhoc-channel-source", modalEl).value || "";
    var body = ($("#adhoc-raw-content", modalEl).value || "").trim();
    var urls = collectUrls();
    if (!rid) { showBanner('input-error', "Request ID is required."); return; }
    if (!channelSource) { showBanner('input-error', "Choose how this reached us."); return; }
    if (!body && urls.length === 0) { showBanner('input-error', "Paste a message OR add at least one screenshot URL."); return; }
    if (body.length > 20000) { showBanner('input-error', "Message body exceeds 20,000 chars."); return; }
    var badUrls = urls.filter(function (u) { return !IMG_DOMAIN_RE.test(u); });
    if (badUrls.length > 0) {
      showBanner('input-error', badUrls.length + " URL(s) are outside the allowed domain list. Server may reject — proceed?", "warn");
    }

    var enteredBy = ($("#adhoc-entered-by", modalEl).value || "").trim();
    var payload = {
      request_id: rid,
      channel_source: channelSource,
      raw_content: body || null,
      raw_image_urls: urls.length > 0 ? urls : null,
      entered_by: enteredBy || null,
    };

    setStage("extracting");
    var submitBtn = modalEl.querySelector('[data-act="submit"]');
    if (submitBtn) submitBtn.disabled = true;

    try {
      var resp = await adhocFetch("/adhoc/v1/adhoc/complaint", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": modalCtx.idempotencyKey,
        },
        body: JSON.stringify(payload),
      });
      modalCtx.complaintId = resp.complaint_id || resp.id || null;
      if (!modalCtx.complaintId) {
        throw new Error("Server returned no complaint_id");
      }
      modalCtx.pollStart = Date.now();
      startPolling();
    } catch (e) {
      setStage("input");
      if (e.status === 422) {
        showBanner('input-error', "Validation error: " + (e.body || "request_id not found or input invalid"));
      } else if (e.status === 409) {
        showBanner('input-error', "A complaint with this request_id was created in the last hour. Open the existing one from the triage queue, or refresh + retry to override.", "warn");
      } else {
        showBanner('input-error', "Submit failed: " + e.message);
      }
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  // ───────────────────────── poll (stage 2) ─────────────────────────
  function startPolling() {
    stopPolling();
    var POLL_INTERVAL = 2000;
    var POLL_CAP = 30000;
    function tick() {
      var elapsed = Date.now() - modalCtx.pollStart;
      var prog = $('[data-role="poll-progress"]', modalEl);
      setText(prog, "elapsed " + Math.round(elapsed / 1000) + "s");
      if (elapsed > POLL_CAP) {
        $('[data-role="timeout-actions"]', modalEl).hidden = false;
        return;
      }
      adhocFetch("/adhoc/v1/adhoc/complaint/" + encodeURIComponent(modalCtx.complaintId))
        .then(function (row) {
          var done = !!row && (
            row.llm_extracted_at
            || (row.extractor_status && row.extractor_status !== "pending_extraction")
            || (row.status && row.status === "extraction_failed")
          );
          if (done) {
            modalCtx.llmRow = row;
            enterReview(row);
          } else {
            modalCtx.pollTimer = setTimeout(tick, POLL_INTERVAL);
          }
        })
        .catch(function (e) {
          if (e.status && e.status >= 400 && e.status < 500 && e.status !== 408 && e.status !== 429) {
            setStage("input");
            showBanner('input-error', "Poll failed: " + e.message);
            return;
          }
          modalCtx.pollTimer = setTimeout(tick, POLL_INTERVAL);
        });
    }
    tick();
  }
  function stopPolling() {
    if (modalCtx && modalCtx.pollTimer) {
      clearTimeout(modalCtx.pollTimer);
      modalCtx.pollTimer = null;
    }
  }

  // ───────────────────────── review (stage 3) ─────────────────────────
  function enterReview(row) {
    setStage("review");
    hideBanner('review-error');
    fetchCategories().then(function (cats) {
      modalCtx.categories = cats || FALLBACK_CATEGORIES;
      renderReview(row);
    });
  }

  // Builds the review-summary kv panel via DOM construction — no innerHTML for user data.
  function renderReview(row) {
    var sum = $('[data-role="review-summary"]', modalEl);
    while (sum.firstChild) sum.removeChild(sum.firstChild);
    function kv(k, v) {
      var k1 = document.createElement("span"); k1.className = "k"; k1.textContent = k;
      var v1 = document.createElement("span"); v1.className = "v";
      if (v == null || v === "") {
        var m = document.createElement("span"); m.className = "muted"; m.textContent = "—";
        v1.appendChild(m);
      } else {
        v1.textContent = String(v); // textContent — XSS-safe
      }
      sum.appendChild(k1); sum.appendChild(v1);
    }
    var customerLabel = row.customer_name ? row.customer_name + " (" + row.request_id + ")" : row.request_id;
    kv("Customer", customerLabel);
    kv("FieldSpecialist", row.specialist_name || row.specialist_id || "—");
    kv("Order date", row.order_date || "—");
    kv("Hub", row.hub_label || row.hub_name || row.hub_id || "—");

    var summaryTa = $("#adhoc-summary", modalEl);
    summaryTa.value = row.override_summary || row.llm_summary || "";
    summaryTa.setAttribute("data-llm", row.llm_summary || "");

    // Category select — build via DOM, textContent on option (no innerHTML)
    var catSel = $("#adhoc-category", modalEl);
    while (catSel.firstChild) catSel.removeChild(catSel.firstChild);
    var blankOpt = document.createElement("option");
    blankOpt.value = ""; blankOpt.textContent = "(none)";
    catSel.appendChild(blankOpt);
    (modalCtx.categories || FALLBACK_CATEGORIES).forEach(function (c) {
      var o = document.createElement("option");
      o.value = c.category; o.textContent = c.category;
      catSel.appendChild(o);
    });
    var effCat = row.override_category || row.llm_category || "";
    catSel.value = effCat;
    catSel.setAttribute("data-llm", row.llm_category || "");

    var subSel = $("#adhoc-subcategory", modalEl);
    function reloadSubcat(cat, currentVal) {
      while (subSel.firstChild) subSel.removeChild(subSel.firstChild);
      var b = document.createElement("option");
      b.value = ""; b.textContent = "(none)";
      subSel.appendChild(b);
      var entry = (modalCtx.categories || FALLBACK_CATEGORIES).find(function (c) { return c.category === cat; });
      var subs = (entry && entry.subcategories) || [];
      subs.forEach(function (s) {
        var o = document.createElement("option");
        o.value = s; o.textContent = s;
        subSel.appendChild(o);
      });
      if (currentVal && !subs.includes(currentVal)) {
        var o2 = document.createElement("option");
        o2.value = currentVal; o2.textContent = currentVal + " (existing)";
        subSel.appendChild(o2);
      }
      subSel.value = currentVal || "";
    }
    var effSub = row.override_subcategory || row.llm_subcategory || "";
    reloadSubcat(effCat, effSub);
    subSel.setAttribute("data-llm", row.llm_subcategory || "");
    catSel.onchange = function () { reloadSubcat(catSel.value, ""); };

    // Sentiment radios — values are static enum strings, safe to interpolate,
    // but we still build via DOM with textContent for the visible label.
    var sentRow = $('[data-role="sentiment-row"]', modalEl);
    while (sentRow.firstChild) sentRow.removeChild(sentRow.firstChild);
    var effSent = row.override_sentiment || row.llm_sentiment || "";
    SENTIMENTS.forEach(function (s) {
      var lbl = document.createElement("label");
      if (s === effSent) lbl.className = "checked";
      var input = document.createElement("input");
      input.type = "radio"; input.name = "adhoc-sentiment"; input.value = s;
      if (s === effSent) input.checked = true;
      lbl.appendChild(input);
      lbl.appendChild(document.createTextNode(s));
      sentRow.appendChild(lbl);
    });
    sentRow.setAttribute("data-llm", row.llm_sentiment || "");
    sentRow.addEventListener("click", function (ev) {
      var inp = ev.target.closest && ev.target.closest('input[type="radio"]');
      if (!inp) return;
      $$('label', sentRow).forEach(function (l) {
        l.classList.toggle("checked", l.querySelector('input').checked);
      });
    });

    // Source radios (read-only display in v1; user can adjust if desired)
    var srcRow = $('[data-role="source-row"]', modalEl);
    while (srcRow.firstChild) srcRow.removeChild(srcRow.firstChild);
    var effSrc = row.llm_source_inference || "";
    SOURCES.forEach(function (s) {
      var lbl = document.createElement("label");
      if (s === effSrc) lbl.className = "checked";
      var input = document.createElement("input");
      input.type = "radio"; input.name = "adhoc-source"; input.value = s;
      if (s === effSrc) input.checked = true;
      lbl.appendChild(input);
      lbl.appendChild(document.createTextNode(s));
      srcRow.appendChild(lbl);
    });

    refreshOverrideFlags();

    if (!row.llm_extracted_at) {
      showBanner('review-error', "Extraction did not complete cleanly — fields below are blank. Fill in manually + Save.", "warn");
    }
  }

  // Sets/clears the small "override" pill next to fields the user changed.
  // STATIC HTML pill — no user data, safe innerHTML.
  function refreshOverrideFlags() {
    var row = modalCtx.llmRow || {};
    var pairs = [
      { field: "summary", id: "#adhoc-summary", llm: row.llm_summary || "" },
      { field: "category", id: "#adhoc-category", llm: row.llm_category || "" },
      { field: "subcategory", id: "#adhoc-subcategory", llm: row.llm_subcategory || "" },
    ];
    var overridePill = '<span class="adhoc-override-flag">override</span>';
    pairs.forEach(function (p) {
      var el = modalEl.querySelector(p.id);
      var hint = modalEl.querySelector('[data-role="flag-' + p.field + '"]');
      if (!hint) return;
      var cur = el ? (el.value || "") : "";
      if (cur !== p.llm && cur) {
        hint.innerHTML = overridePill; // STATIC
      } else {
        hint.textContent = "";
      }
    });
    var sentInputs = modalEl.querySelectorAll('input[name="adhoc-sentiment"]');
    var sentCur = "";
    sentInputs.forEach(function (i) { if (i.checked) sentCur = i.value; });
    var sentLlm = (row.llm_sentiment || "");
    var sentHint = $('[data-role="flag-sentiment"]', modalEl);
    if (sentHint) {
      if (sentCur && sentCur !== sentLlm) sentHint.innerHTML = overridePill; // STATIC
      else sentHint.textContent = "";
    }
  }

  var pendingPatchTimer = null;
  var pendingPatch = {};
  function onReviewChange() {
    if (!modalCtx || !modalCtx.complaintId) return;
    var row = modalCtx.llmRow || {};
    var summary = $("#adhoc-summary", modalEl).value || "";
    var cat = $("#adhoc-category", modalEl).value || "";
    var sub = $("#adhoc-subcategory", modalEl).value || "";
    var sentInputs = modalEl.querySelectorAll('input[name="adhoc-sentiment"]');
    var sent = "";
    sentInputs.forEach(function (i) { if (i.checked) sent = i.value; });

    if (summary && summary !== (row.llm_summary || "")) pendingPatch.override_summary = summary;
    if (cat && cat !== (row.llm_category || "")) pendingPatch.override_category = cat;
    if (sub && sub !== (row.llm_subcategory || "")) pendingPatch.override_subcategory = sub;
    if (sent && sent !== (row.llm_sentiment || "")) pendingPatch.override_sentiment = sent;

    refreshOverrideFlags();

    clearTimeout(pendingPatchTimer);
    pendingPatchTimer = setTimeout(flushPatch, 600);
  }

  async function flushPatch() {
    if (!modalCtx || !modalCtx.complaintId) return;
    var keys = Object.keys(pendingPatch);
    if (keys.length === 0) return;
    var body = Object.assign({}, pendingPatch);
    pendingPatch = {};
    setText($('[data-role="footer-status"]', modalEl), "saving…");
    try {
      var updated = await adhocFetch("/adhoc/v1/adhoc/complaint/" + encodeURIComponent(modalCtx.complaintId), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (updated && typeof updated === "object") modalCtx.llmRow = Object.assign(modalCtx.llmRow || {}, updated);
      setText($('[data-role="footer-status"]', modalEl), "saved " + new Date().toLocaleTimeString());
    } catch (e) {
      showBanner('review-error', "Save failed: " + e.message);
      setText($('[data-role="footer-status"]', modalEl), "");
    }
  }

  async function doSaveDraft() {
    await flushPatch();
    toast("Draft saved — find it in the Adhoc Manual VOC tab", "success");
    closeModal();
  }

  async function doSaveAndOpen() {
    await flushPatch();
    try {
      await adhocFetch("/adhoc/v1/adhoc/complaint/" + encodeURIComponent(modalCtx.complaintId), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "in_progress" }),
      });
    } catch (e) { /* tolerate */ }
    var id = modalCtx.complaintId;
    closeModal();
    // v1 fallback per spec R11: route to detail page w/ complaint_id + kind=adhoc
    // (M16 case page not yet built; detail page will degrade gracefully).
    window.location.href = "05-reviewer-detail-v5.html?complaint_id=" + encodeURIComponent(id) + "&kind=adhoc";
  }

  // ───────────────────────── coc-catalog prefetch ─────────────────────────
  var _categoriesCache = null;
  async function fetchCategories() {
    if (_categoriesCache) return _categoriesCache;
    var paths = [
      "/v1/coc-catalog/categories",
      "/v1/categories",
      "/v1/voc/categories",
    ];
    for (var i = 0; i < paths.length; i++) {
      try {
        var r = await window.api.orch(paths[i]);
        if (r && Array.isArray(r)) { _categoriesCache = r; return r; }
        if (r && Array.isArray(r.categories)) { _categoriesCache = r.categories; return r.categories; }
      } catch (e) { /* try next */ }
    }
    _categoriesCache = FALLBACK_CATEGORIES;
    return FALLBACK_CATEGORIES;
  }

  // ───────────────────────── public open API ─────────────────────────
  window.AdhocVOC = window.AdhocVOC || {};
  window.AdhocVOC.open = openModal;

  // ───────────────────────── triage queue renderer (Screen 04) ─────────────────────────
  // Renders the "Adhoc Manual VOC" tab content into the host element via
  // DOM construction (no innerHTML on user data; only static empty/error
  // strings + table chrome).
  var AdhocTriage = window.AdhocTriage = window.AdhocTriage || {};
  AdhocTriage.render = async function (host) {
    if (!host) return;
    host.innerHTML = '<div class="live-loading">Loading adhoc complaints…</div>'; // STATIC
    try {
      var rows = await adhocFetch("/adhoc/v1/adhoc/complaint/recent?limit=100");
      var data = Array.isArray(rows) ? rows : (rows && rows.rows) || [];
      if (!data.length) {
        // STATIC string — no user data
        host.innerHTML = '<div class="adhoc-queue-empty">No adhoc complaints yet. Click <b>Add Manual VOC</b> to enter the first one.</div>';
        return;
      }
      // Build table via DOM (XSS-safe; textContent for every cell value)
      while (host.firstChild) host.removeChild(host.firstChild);
      var t = document.createElement("table");
      t.className = "adhoc-queue-table";
      t.setAttribute("aria-label", "Adhoc complaints");
      var thead = document.createElement("thead");
      var trh = document.createElement("tr");
      ["Request", "Customer", "Entered by", "When", "Category", "Sentiment", "Override", "Classified", "Status"].forEach(function (h) {
        var th = document.createElement("th"); th.textContent = h; trh.appendChild(th);
      });
      thead.appendChild(trh); t.appendChild(thead);
      var tb = document.createElement("tbody"); t.appendChild(tb);
      data.forEach(function (r) {
        var tr = document.createElement("tr");
        tr.setAttribute("tabindex", "0");
        tr.setAttribute("role", "link");
        tr.dataset.complaintId = r.complaint_id || r.id || "";

        function tdText(text, className) {
          var c = document.createElement("td");
          if (className) {
            var s = document.createElement("span");
            s.className = className;
            s.textContent = text == null ? "—" : String(text);
            c.appendChild(s);
          } else {
            c.textContent = text == null ? "—" : String(text);
          }
          tr.appendChild(c);
          return c;
        }
        function tdPill(text, pillClass) {
          var c = document.createElement("td");
          var p = document.createElement("span");
          p.className = "pill " + (pillClass || "");
          p.textContent = text;
          c.appendChild(p);
          tr.appendChild(c);
          return c;
        }

        tdText(r.request_id, "req-id");
        tdText(r.customer_name || r.customer_id);
        tdText(r.entered_by);
        tdText(formatWhen(r.entered_at));
        tdText(r.effective_category);
        tdText(r.effective_sentiment);
        tdPill(r.has_override ? "override" : "—", r.has_override ? "has-override" : "");
        tdPill(r.is_classified ? "classified" : "pending", r.is_classified ? "classified" : "unclassified");
        tdPill(r.status || "open", "status-" + (r.status || "open"));

        tr.addEventListener("click", function () { goToCase(r.complaint_id || r.id); });
        tr.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            goToCase(r.complaint_id || r.id);
          }
        });
        tb.appendChild(tr);
      });
      host.appendChild(t);
    } catch (e) {
      // STATIC error chrome; escape the dynamic message.
      while (host.firstChild) host.removeChild(host.firstChild);
      var d = document.createElement("div");
      d.className = "live-error";
      d.textContent = "Adhoc queue unavailable (" + e.message + ").";
      host.appendChild(d);
    }
  };

  function goToCase(id) {
    if (!id) return;
    window.location.href = "05-reviewer-detail-v5.html?complaint_id=" + encodeURIComponent(id) + "&kind=adhoc";
  }
  function formatWhen(iso) {
    if (!iso) return "—";
    try {
      var d = new Date(iso);
      if (isNaN(+d)) return iso;
      return d.toLocaleString("en-IN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "short" });
    } catch (e) { return String(iso); }
  }

  // ───────────────────────── auto-wire `.adhoc-btn` ─────────────────────────
  document.addEventListener("DOMContentLoaded", function () {
    document.body.addEventListener("click", function (ev) {
      var btn = ev.target.closest && ev.target.closest(".adhoc-btn");
      if (!btn) return;
      ev.preventDefault();
      openModal({
        requestId: btn.getAttribute("data-request-id") || "",
        source: btn.getAttribute("data-source") || "",
      });
    });
  });

  /* ─────────────────────────────────────────────────────────────────
     PATH ASSUMPTIONS (will be reconciled with sister API agent)
     ─────────────────────────────────────────────────────────────────
     - /adhoc/* nginx prefix maps to adhoc-api on :8018 (mirrors
       /specialist-360/* and /freshdesk-recent/* patterns in
       ops/nginx/app.example.org.conf). nginx auth_request gates the
       call behind Google SSO and injects X-Internal-Key server-side.
     - Endpoints (all gated, JSON):
         POST   /adhoc/v1/adhoc/complaint
         GET    /adhoc/v1/adhoc/complaint/{id}
         PATCH  /adhoc/v1/adhoc/complaint/{id}
         GET    /adhoc/v1/adhoc/complaint/recent[?limit=]
     - Customer preview goes through /api/orch/v1/order-patient/{rid}
       (customer_360_api router prefix is /v1 per routes.py:21).
     - coc-catalog categories: tried 3 plausible paths under /api/orch/:
       /v1/coc-catalog/categories, /v1/categories, /v1/voc/categories.
       Falls back to FALLBACK_CATEGORIES (5-root list) if all 404.
     - Response shapes assumed (renderer tolerates either):
         POST: {complaint_id, status} or {id, status}
         GET:  row w/ llm_extracted_at (null = pending), customer_name,
               specialist_name, hub_label, order_date, llm_*, override_*
         GET recent: Array<row> or {rows: Array<row>}
     - "Save & Open Case" v1 fallback: routes to
       05-reviewer-detail-v5.html?complaint_id=N&kind=adhoc (per spec
       R11; M16 case page not yet built; detail degrades gracefully).
     ───────────────────────────────────────────────────────────────── */
})();
