# M15 Adhoc Manual VOC — Dashboard UI

Browser-side workbench for the `adhoc.complaint` paste-and-extract flow.
Spec: `docs/plans/m15-adhoc-voc-stage1.md` §6d.

## Files

| File | Role |
|---|---|
| `_adhoc.js` | Modal logic, polling, PATCH on override, triage queue renderer, button auto-wire. Loaded as `<script src="_adhoc.js" defer>` on `index.html`, `04-reviewer-queue-v4.html`, `05-reviewer-detail-v5.html`. |
| `_adhoc_modal.html` | Readable reference copy of the modal markup. **Not fetched at runtime** — `_adhoc.js` keeps a static-string copy of the same template (one fewer round-trip on first open). Both must stay in sync; edit the JS template + this file together. |
| `_shared.css` | M15 styles (`.adhoc-btn`, `dialog.adhoc-modal`, `.adhoc-tab-bar`, `.adhoc-queue-table`, etc.) appended after the existing dashboard tokens. |

## Surfaces

| Surface | Where | Entry mode |
|---|---|---|
| **`index.html`** | Top-right of brandbar | Primary entry; no prefill |
| **`04-reviewer-queue-v4.html`** | Top-right of qh-r (queue header) + `Adhoc Manual VOC` tab | Quick log while triaging |
| **`05-reviewer-detail-v5.html`** | Side panel above main scroll | Pre-fills `request_id` from current case (`#chip-request-id`) |

Any element with class `.adhoc-btn` opens the modal. Pre-fill via `data-request-id` attribute (Screen 05 sets this at click-time via a `MutationObserver` on the identity chip).

## Flow

```
click [.adhoc-btn]
    ↓
modal opens (Stage 1: Input)
    request_id  → blur → GET /api/orch/v1/order-patient/{rid} → preview ✓/✗
    channel_source → required manual choice: email / whatsapp / call / walk_in / other
    raw_content → 20K char cap, counter
    raw_image_urls → repeater + client-side allowlist regex (server is authoritative)
    entered_by  → auto from /auth/whoami
    Submit (disabled until rid + (body || urls))
    ↓
Stage 2: Extracting
    POST /adhoc/v1/adhoc/complaint with Idempotency-Key header
    poll GET /adhoc/v1/adhoc/complaint/{id} every 2s
    cap 30s → show Save-draft / Keep-waiting options
    ↓
Stage 3: Review
    GET /api/orch/v1/coc-catalog/categories (with 3 fallback paths + hardcoded 5-root)
    render summary panel (customer / FieldSpecialist / hub / order_date)
    editable: summary / category / subcategory / sentiment
    on change → debounced PATCH /adhoc/v1/adhoc/complaint/{id} with override_* fields only
    [Save draft]  → flush + close
    [Save & Open] → flush + PATCH status=in_progress + navigate to detail page
```

## Endpoints (assumed paths — will be reconciled with API agent)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/adhoc/v1/adhoc/complaint` | Create with required `channel_source`. `Idempotency-Key` header (UUID per modal-open). Returns `{complaint_id, status}` (or `{id, ...}`). |
| `GET` | `/adhoc/v1/adhoc/complaint/{id}` | Poll. Done when `llm_extracted_at !== null` OR `extractor_status !== "pending_extraction"`. |
| `PATCH` | `/adhoc/v1/adhoc/complaint/{id}` | Override individual fields (only changed `override_*` keys sent) + lifecycle (`status`). |
| `GET` | `/adhoc/v1/adhoc/complaint/recent?limit=100` | Triage queue. Returns `Array<row>` or `{rows: [...]}` (renderer tolerates either). |
| `GET` | `/api/orch/v1/order-patient/{rid}` | Preview customer on blur (existing customer_360 route). |
| `GET` | `/api/orch/v1/coc-catalog/categories` | Enum prefetch. Falls back to 5-root list if 404. |

## nginx wiring (server-side, NOT in this directory)

Mirror the `/specialist-360/` and `/freshdesk-recent/` blocks in `ops/nginx/app.example.org.conf`:

```nginx
location /adhoc/ {
    auth_request /auth/check;
    error_page 401 = @auth_login_redirect;
    auth_request_set $auth_email $upstream_http_x_auth_email;
    rewrite ^/adhoc/(.*)$ /$1 break;
    proxy_pass http://voc-ct-adhoc:8018;
    proxy_set_header X-Internal-Key $voc_internal_key;
    proxy_set_header X-Auth-Email $auth_email;
    ...
}
```

The browser never carries `X-Internal-Key`; nginx injects it server-side, same pattern as the other `/v1/*` services.

## XSS / security notes

- Every dynamic string written into `innerHTML` is `escapeHtml()`'d OR is a STATIC string with no user data interpolation.
- Where possible, the renderer uses DOM construction + `textContent`. The triage queue table is built entirely via DOM construction.
- Modal template is a static string (no user data).
- `request_id` is uppercased + whitespace-stripped client-side (`normalizeRid`) to mirror server R6 normalization — both layers do it, server is authoritative.

## v1 fallback

"Save & Open Case" routes to `05-reviewer-detail-v5.html?complaint_id=N&kind=adhoc`. The detail page does not yet read `complaint_id` (it currently reads `case_id` / `queue_id`); this is the documented v1 fallback per spec §11 R11. v1.1 ships when M16 case page lands and replaces the navigation target.
