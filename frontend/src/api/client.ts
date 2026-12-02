import { useState, useEffect, useRef, useCallback } from 'react'

// In prod: nginx injects X-Internal-Key — browser sends no auth headers.
// In dev: pass VITE_INTERNAL_KEY from .env.local (copy from .env.local.example).
const DEV_KEY = import.meta.env.VITE_INTERNAL_KEY as string | undefined

/** Marker error so callers can branch on session-expired without parsing the message. */
export class AuthExpiredError extends Error {
  constructor(url: string) {
    super(`Session expired or signed out — ${url}`)
    this.name = 'AuthExpiredError'
  }
}

/** Top-level signal for any auth-aware listener (e.g. a redirect banner). */
function emitAuthExpired(url: string): void {
  // Guard for non-DOM contexts (SSR, vitest jsdom-less).
  if (typeof window === 'undefined') return
  try {
    window.dispatchEvent(new CustomEvent('voc-ct-auth-expired', { detail: { url } }))
  } catch {
    /* CustomEvent unavailable — caller catches AuthExpiredError instead */
  }
}

/** Sentinel thrown by a single attempt when the result LOOKS like an auth bounce
 *  but may be a transient cold-start race (nginx auth_request 302 before the
 *  session cookie is validated). apiFetch retries ONCE on this before deciding
 *  the session is really gone. A genuine logout persists across the retry; a
 *  race does not. See the 2026-07-22 TrainingAcademy "loads-then-error, reload-fixes-it"
 *  investigation — every warm retry succeeded, proving the bounce was transient. */
class MaybeAuthBounce extends Error {}

/** One request attempt. Returns parsed JSON, or throws:
 *  - MaybeAuthBounce  → opaqueredirect / 401 / non-JSON-200 (retryable-once)
 *  - AbortError       → deadline or unmount (never retried)
 *  - Error            → network error / non-ok status (not auth) */
async function apiFetchOnce<T>(url: string, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (import.meta.env.DEV && DEV_KEY) headers['X-Internal-Key'] = DEV_KEY

  // CRITICAL: `redirect: 'manual'` makes the nginx auth_request 302 to /auth/login
  // observable instead of silently following the redirect and yielding HTML that
  // breaks res.json() (and gets caught as a generic error → fixture fallback).
  // With manual redirects on a same-origin request, an opaqueredirect response
  // surfaces as `res.type === 'opaqueredirect'` (status 0). That's our signal.
  let res: Response
  try {
    res = await fetch(url, { headers, signal, redirect: 'manual', credentials: 'same-origin' })
  } catch (e) {
    if ((e as { name?: string })?.name === 'AbortError') throw e
    throw new Error(`API network error: ${url} — ${(e as Error)?.message ?? e}`)
  }

  // Auth-gate bounce: nginx returned 302 (manual mode → opaqueredirect) OR
  // an in-app 401 surfaced (route says "no session"). 2026-05-19: 403 is
  // permission-denied for THIS resource, NOT a missing session — surfacing
  // as auth-expired bounced rbac_admin users back to /auth/login when any
  // tier-gated endpoint refused them. 403 now propagates as a generic API
  // error so the screen can render an inline "permission denied" instead.
  // 2026-07-22: this may be a transient cold-start race → MaybeAuthBounce so
  // apiFetch retries once before declaring the session expired.
  if (res.type === 'opaqueredirect' || res.status === 401) {
    throw new MaybeAuthBounce(url)
  }

  if (!res.ok) throw new Error(`API ${res.status}: ${url}`)

  // Defensive: if upstream is misconfigured and returns HTML with status 200,
  // surface a clear error rather than crashing inside res.json().
  const ct = res.headers.get('content-type') || ''
  if (!ct.toLowerCase().includes('application/json')) {
    // Likely HTML from /auth/login leaked through (redirect mode changed, etc).
    throw new MaybeAuthBounce(url)
  }

  return res.json() as Promise<T>
}

/** Retry-once delay for a transient auth bounce. Short enough to be invisible on
 *  a real cold-start race, long enough for the session cookie to settle. */
export const AUTH_BOUNCE_RETRY_MS = 300

export async function apiFetch<T>(url: string, signal?: AbortSignal): Promise<T> {
  try {
    return await apiFetchOnce<T>(url, signal)
  } catch (e) {
    // Only auth-bounce is retryable. AbortError + network/status errors propagate
    // immediately (a deadline or a genuine 5xx must not double-fire).
    if (!(e instanceof MaybeAuthBounce)) throw e

    // One warm retry after a brief settle. If the signal already aborted (deadline
    // or unmount), don't retry — respect the caller's cancellation.
    if (signal?.aborted) { emitAuthExpired(url); throw new AuthExpiredError(url) }
    await new Promise((r) => setTimeout(r, AUTH_BOUNCE_RETRY_MS))
    if (signal?.aborted) { emitAuthExpired(url); throw new AuthExpiredError(url) }

    try {
      return await apiFetchOnce<T>(url, signal)
    } catch (e2) {
      // Retry also bounced → the session is really gone (or a persistent
      // misconfig). NOW surface auth-expired. AbortError/other errors propagate.
      if (e2 instanceof MaybeAuthBounce) {
        emitAuthExpired(url)
        throw new AuthExpiredError(url)
      }
      throw e2
    }
  }
}

// --------------------------------------------------------------------------- #
// GET memo — short-TTL response cache + in-flight dedup for read-mostly
// analytics GETs. Opt-in per URL via registerApiGetMemo; URLs the policy does
// not claim take the plain apiFetch path with unchanged semantics.
// --------------------------------------------------------------------------- #

/** Milliseconds a GET response may be reused. 0 = dedup concurrent calls only.
 *  undefined = bypass the memo entirely. */
export type ApiGetMemoPolicy = (url: string) => number | undefined

let _memoPolicy: ApiGetMemoPolicy = () => undefined

/** Register the URL → TTL policy (called once at import time by the feature
 *  module that owns the routes, e.g. academy-api.ts). Last registration wins. */
export function registerApiGetMemo(policy: ApiGetMemoPolicy): void {
  _memoPolicy = policy
}

/** TTL the registered policy assigns a URL (undefined = plain fetch path). */
export function apiGetMemoTtl(url: string): number | undefined {
  return _memoPolicy(url)
}

const _memoValues = new Map<string, { expiresAt: number; value: unknown }>()
const _memoInflight = new Map<string, Promise<unknown>>()
const _invalidationListeners = new Set<{ url: string; refresh: () => void }>()

/** Invalidate matching responses and detach pre-change requests. Mounted readers
 * refetch too, so a new watermark cannot leave an old screen showing old counts. */
export function invalidateApiGetMemo(matches: (url: string) => boolean): void {
  for (const url of _memoValues.keys()) if (matches(url)) _memoValues.delete(url)
  for (const url of _memoInflight.keys()) if (matches(url)) _memoInflight.delete(url)
  for (const listener of _invalidationListeners) {
    if (matches(listener.url)) listener.refresh()
  }
}

export function subscribeApiInvalidation(url: string, refresh: () => void): () => void {
  const listener = { url, refresh }
  _invalidationListeners.add(listener)
  return () => { _invalidationListeners.delete(listener) }
}

/**
 * apiFetch with in-flight dedup + optional TTL caching.
 * - Concurrent calls for the same URL share one underlying fetch.
 * - ttlMs > 0 caches the resolved value; rejections are never cached.
 * - Takes no AbortSignal on purpose: a shared fetch must outlive any single
 *   caller, so callers detach (ignore the result) instead of aborting.
 */
export function apiFetchMemo<T>(url: string, ttlMs: number): Promise<T> {
  const hit = _memoValues.get(url)
  if (hit) {
    if (hit.expiresAt > Date.now()) return Promise.resolve(hit.value as T)
    _memoValues.delete(url)
  }
  const pending = _memoInflight.get(url)
  if (pending) return pending as Promise<T>
  const p = apiFetch<T>(url)
    .then((value) => {
      // An invalidated older response must not overwrite a newer generation.
      if (ttlMs > 0 && _memoInflight.get(url) === p) {
        _memoValues.set(url, { expiresAt: Date.now() + ttlMs, value })
      }
      return value
    })
    .finally(() => { if (_memoInflight.get(url) === p) _memoInflight.delete(url) })
  _memoInflight.set(url, p)
  return p
}

/** Test-only: drop memoized values + in-flight bookkeeping between vitest cases. */
export function __resetApiMemoForTests(): void {
  _memoValues.clear()
  _memoInflight.clear()
}

/** Keep stalled upstream requests from leaving TrainingAcademy screens in a spinner
 * forever. 504s are still surfaced by the server; this covers a hung proxy or
 * database connection and gives the user an actionable retry state. */
export const API_REQUEST_TIMEOUT_MS = 25_000

/**
 * Memo-path fetch with a hung-request deadline (API_REQUEST_TIMEOUT_MS).
 * The deadline guards a HUNG shared fetch only — it is disarmed the moment the
 * fetch settles. (Previously the timer was cleared only by the caller's cancel,
 * so it fired 25s after a SUCCESSFUL load, wiping the rendered data with a
 * spurious "request timed out" error — the 2026-07-22 TrainingAcademy "loads fine,
 * then the page blanks out" bug.) A deadline fire routes through onError as a
 * plain Error with the timeout message. Returns a cancel fn for unmount:
 * the caller stops listening and the deadline is disarmed.
 */
export function memoFetchWithDeadline<T>(
  url: string,
  memoTtl: number,
  onData: (d: T) => void,
  onError: (e: unknown) => void,
): () => void {
  let detached = false
  const timeoutId = setTimeout(() => {
    detached = true
    onError(new Error(`Request timed out after ${Math.round(API_REQUEST_TIMEOUT_MS / 1000)}s. Please retry.`))
  }, API_REQUEST_TIMEOUT_MS)
  apiFetchMemo<T>(url, memoTtl)
    .then(d => {
      clearTimeout(timeoutId)
      if (!detached) onData(d)
    })
    .catch(e => {
      clearTimeout(timeoutId)
      if (detached) return
      onError(e)
    })
  return () => { detached = true; clearTimeout(timeoutId) }
}

/** Structured POST error for mutation handlers — preserves status + parsed body
 *  so the UI can branch on 422 / 403 / 409 / 5xx. */
export class ApiPostError extends Error {
  status: number
  body: unknown
  url: string
  constructor(status: number, body: unknown, url: string) {
    const rawDetail = body && typeof body === 'object' && 'detail' in body
      ? (body as { detail: unknown }).detail
      : null
    const detail = typeof rawDetail === 'string'
      ? rawDetail
      : rawDetail == null
        ? `HTTP ${status}`
        : JSON.stringify(rawDetail)
    super(detail)
    this.name = 'ApiPostError'
    this.status = status
    this.body = body
    this.url = url
  }
}

/** POST helper for mutation endpoints. Mirrors apiFetch auth wiring.
 *  Adds X-Actor-Email when provided (case-page actions are associate-attributed).
 *  Throws ApiPostError on non-2xx so callers can branch on status code.
 *  Throws AuthExpiredError on session bounce (opaqueredirect / 401 / 403)
 *  and dispatches `voc-ct-auth-expired` so the global banner can react —
 *  mirrors apiFetch so S1 claim/transition, S2 call-attempt, S5 finalize
 *  see the same failure mode the GET helpers do. */
export async function apiPost<TReq, TRes>(
  url: string,
  body: TReq,
  opts: ApiMutationOptions = {},
): Promise<TRes> {
  return apiJsonMutation<TReq, TRes>(url, body, { ...opts, method: 'POST' })
}

/** Same-origin PATCH helper for partial case updates. Mutation semantics,
 * auth handling, actor attribution, and structured errors match apiPost. */
export async function apiPatch<TReq, TRes>(
  url: string,
  body: TReq,
  opts: ApiMutationOptions = {},
): Promise<TRes> {
  return apiJsonMutation<TReq, TRes>(url, body, { ...opts, method: 'PATCH' })
}

/** Same-origin PUT helper for full-resource replacement mutations. */
export async function apiPut<TReq, TRes>(
  url: string,
  body: TReq,
  opts: ApiMutationOptions = {},
): Promise<TRes> {
  return apiJsonMutation<TReq, TRes>(url, body, { ...opts, method: 'PUT' })
}

/** Same-origin DELETE helper (spec 210 work-history/education CRUD). Sends an
 *  empty JSON `{}` body so the shared mutation path — auth wiring, manual
 *  redirect, structured ApiPostError — stays identical; FastAPI DELETE routes
 *  ignore it. 204 responses resolve to undefined (callers type TRes = void). */
export async function apiDelete<TRes>(
  url: string,
  opts: ApiMutationOptions = {},
): Promise<TRes> {
  return apiJsonMutation<Record<string, never>, TRes>(url, {}, { ...opts, method: 'DELETE' })
}

export interface ApiMutationOptions {
  actorEmail?: string
  signal?: AbortSignal
  timeoutMs?: number
}

async function apiJsonMutation<TReq, TRes>(
  url: string,
  body: TReq,
  opts: ApiMutationOptions & { method: 'POST' | 'PATCH' | 'PUT' | 'DELETE' },
): Promise<TRes> {
  if (opts.timeoutMs === undefined) return sendJsonMutation(url, body, opts)
  if (!Number.isFinite(opts.timeoutMs) || opts.timeoutMs <= 0) throw new Error('Invalid request timeout')
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (opts.signal?.aborted) abort()
  else opts.signal?.addEventListener('abort', abort, { once: true })
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; controller.abort() }, opts.timeoutMs)
  try {
    return await sendJsonMutation(url, body, { ...opts, signal: controller.signal })
  } catch (error) {
    if (timedOut) throw new Error('Save timed out. Reload to check whether it completed before trying again.')
    throw error
  } finally {
    clearTimeout(timer)
    opts.signal?.removeEventListener('abort', abort)
  }
}

async function sendJsonMutation<TReq, TRes>(
  url: string,
  body: TReq,
  opts: { actorEmail?: string; signal?: AbortSignal; method: 'POST' | 'PATCH' | 'PUT' | 'DELETE' },
): Promise<TRes> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    'Content-Type': 'application/json',
  }
  if (import.meta.env.DEV && DEV_KEY) headers['X-Internal-Key'] = DEV_KEY
  if (opts.actorEmail) headers['X-Actor-Email'] = opts.actorEmail

  // CRITICAL: `redirect: 'manual'` makes the nginx auth_request 302 to /auth/login
  // observable instead of silently following the redirect and yielding HTML that
  // breaks res.json(). With manual redirects on a same-origin request, an
  // opaqueredirect response surfaces as `res.type === 'opaqueredirect'`
  // (status 0). That's our signal — same as apiFetch above.
  let res: Response
  try {
    res = await fetch(url, {
      method: opts.method,
      headers,
      body: JSON.stringify(body),
      signal: opts.signal,
      redirect: 'manual',
      credentials: 'same-origin',
    })
  } catch (e) {
    if ((e as { name?: string })?.name === 'AbortError') throw e
    throw new Error(`API network error: ${url} — ${(e as Error)?.message ?? e}`)
  }

  // Auth-gate bounce: nginx returned 302 (manual mode → opaqueredirect) OR
  // an in-app 401 surfaced. 2026-05-19: 403 = permission-denied for THIS
  // resource (e.g. require_tier mismatch), NOT a missing session. Let 403
  // propagate as ApiPostError below so callers can branch on status.
  if (res.type === 'opaqueredirect' || res.status === 401) {
    emitAuthExpired(url)
    throw new AuthExpiredError(url)
  }

  if (!res.ok) {
    // Try JSON-parse the error body; if it's HTML (e.g. nginx error page leaked
    // through), parsed stays null and ApiPostError surfaces a generic HTTP N message.
    const ct = res.headers.get('content-type') || ''
    let parsed: unknown = null
    if (ct.toLowerCase().includes('application/json')) {
      try { parsed = await res.json() } catch { parsed = null }
    }
    throw new ApiPostError(res.status, parsed, url)
  }

  // 204 No Content (or any zero-length success body) — endpoint succeeded with
  // no payload. Return undefined cast to TRes; callers that expect a body will
  // see undefined and can branch.
  if (res.status === 204 || res.headers.get('content-length') === '0') {
    return undefined as TRes
  }

  // Defensive: if upstream is misconfigured and returns HTML with status 200,
  // surface as auth-expired rather than crashing inside res.json(). Same guard
  // apiFetch uses — covers the case where /auth/login leaked through with 200.
  const ct = res.headers.get('content-type') || ''
  if (!ct.toLowerCase().includes('application/json')) {
    emitAuthExpired(url)
    throw new AuthExpiredError(url)
  }

  return res.json() as Promise<TRes>
}

/** Trigger browser download of a non-JSON response (CSV / XLSX / PDF / etc).
 *  Mirrors apiFetch's auth wiring (DEV_KEY header, opaqueredirect detect, 401
 *  bounce). Filename pulled from Content-Disposition when present, else falls
 *  back to the `defaultFilename` arg. Used by E1Search's CSV button. */
export async function apiDownload(url: string, defaultFilename: string): Promise<void> {
  const headers: Record<string, string> = {}
  if (import.meta.env.DEV && DEV_KEY) headers['X-Internal-Key'] = DEV_KEY

  let res: Response
  try {
    res = await fetch(url, { headers, redirect: 'manual', credentials: 'same-origin' })
  } catch (e) {
    throw new Error(`Download network error: ${url} — ${(e as Error)?.message ?? e}`)
  }

  if (res.type === 'opaqueredirect' || res.status === 401) {
    emitAuthExpired(url)
    throw new AuthExpiredError(url)
  }
  if (!res.ok) throw new Error(`Download ${res.status}: ${url}`)

  const cd = res.headers.get('content-disposition') ?? ''
  const m = /filename="?([^";]+)"?/i.exec(cd)
  const filename = m?.[1] ?? defaultFilename

  const blob = await res.blob()
  const objUrl = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = objUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(objUrl), 0)
}

export interface ApiState<T> {
  data: T | null
  loading: boolean
  error: string | null
  /** True when the failure was caused by an expired/missing auth session. */
  authExpired: boolean
  /** Re-fire the request from scratch. */
  retry: () => void
}

/** Fetch once on mount (or when url changes). Aborts on unmount.
 *  Returns a `retry()` handle so error states can re-fire the request.
 *  URLs claimed by the registered GET memo policy (see registerApiGetMemo)
 *  instead share one fetch across concurrent mounts and reuse fresh cached
 *  responses; those callers detach on unmount rather than aborting, and
 *  retry() drops the cached value so it truly refires. */
export function useApi<T>(url: string | null): ApiState<T> {
  const [response, setResponse] = useState<{ url: string; data: T } | null>(null)
  const [loading, setLoading] = useState<boolean>(!!url)
  const [error, setError] = useState<string | null>(null)
  const [authExpired, setAuthExpired] = useState<boolean>(false)
  const [retryToken, setRetryToken] = useState(0)
  const prevUrl = useRef<string | null>(null)

  useEffect(() => {
    if (!url) return
    return subscribeApiInvalidation(url, () => setRetryToken(t => t + 1))
  }, [url])

  useEffect(() => {
    if (!url) { setResponse(null); setLoading(false); setError(null); setAuthExpired(false); return }

    // Re-fire on retryToken bump OR on url change.
    prevUrl.current = url
    setLoading(true)
    setError(null)
    setAuthExpired(false)

    const memoTtl = apiGetMemoTtl(url)
    if (memoTtl !== undefined) {
      // Memo path: the fetch is shared, so this caller never aborts it — on
      // unmount/url-change it just stops listening. The deadline surfaces a
      // retryable error while the shared fetch keeps filling the cache.
      return memoFetchWithDeadline<T>(
        url,
        memoTtl,
        (d) => { setResponse({ url, data: d }); setLoading(false) },
        (e) => {
          setResponse(null)
          setLoading(false)
          if (e instanceof AuthExpiredError || (e as { name?: string })?.name === 'AuthExpiredError') {
            setAuthExpired(true)
            setError('Session expired. Sign in again to load live data.')
          } else {
            setError(String((e as Error)?.message ?? e))
          }
        },
      )
    }

    const ctrl = new AbortController()
    let timedOut = false
    const timeoutId = window.setTimeout(() => { timedOut = true; ctrl.abort() }, API_REQUEST_TIMEOUT_MS)
    apiFetch<T>(url, ctrl.signal)
      .then(d => { if (!ctrl.signal.aborted) { setResponse({ url, data: d }); setLoading(false) } })
      .catch(e => {
        if (ctrl.signal.aborted && !timedOut) return
        if (e.name === 'AbortError') {
          // Abort from our deadline is a real failure; unmount/url changes are
          // intentionally silent. The signal remains aborted in both cases,
          // so inspect the deadline flag before deciding what to show.
          if (timedOut) {
            setResponse(null)
            setLoading(false)
            setError(`Request timed out after ${Math.round(API_REQUEST_TIMEOUT_MS / 1000)}s. Please retry.`)
          }
          return
        }
        setResponse(null)
        setLoading(false)
        if (e instanceof AuthExpiredError || e?.name === 'AuthExpiredError') {
          setAuthExpired(true)
          setError('Session expired. Sign in again to load live data.')
        } else {
          setError(String(e?.message ?? e))
        }
      })
    return () => {
      window.clearTimeout(timeoutId)
      ctrl.abort()
    }
  }, [url, retryToken])

  const retry = useCallback(() => {
    // Bypass any memoized value so retry really goes back to the network.
    if (prevUrl.current) {
      _memoValues.delete(prevUrl.current)
      _memoInflight.delete(prevUrl.current)
    }
    setRetryToken(t => t + 1)
  }, [])

  // A changed filter must never pair the previous response with the new URL.
  const current = prevUrl.current === url
  return {
    data: response?.url === url ? response.data : null,
    loading: !!url && (!current || loading),
    error: current ? error : null,
    authExpired: current && authExpired,
    retry,
  }
}
