import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthExpiredError, apiFetch } from '../client'

// Regression guard for the 2026-07-22 TrainingAcademy "loads-then-error, reload-fixes-it"
// bug: a transient nginx auth_request 302 (cold-start race) surfaced as
// opaqueredirect and immediately threw AuthExpiredError with NO retry, so one
// auth blip = the user saw "Could not load" and had to reload. apiFetch now
// retries ONCE on an auth-bounce before declaring the session expired.

/** application/json 200 — the success shape. */
function jsonResponse(body: unknown): Response {
  return {
    type: 'default',
    status: 200,
    ok: true,
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
    json: () => Promise.resolve(body),
  } as unknown as Response
}

/** nginx auth_request 302 under redirect:'manual' → opaqueredirect (status 0). */
function opaqueRedirect(): Response {
  return {
    type: 'opaqueredirect',
    status: 0,
    ok: false,
    headers: { get: () => null },
    json: () => Promise.reject(new Error('no body')),
  } as unknown as Response
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('apiFetch auth-bounce retry', () => {
  it('retries once on a transient bounce and returns the warm result', async () => {
    // First attempt bounces (cold-start race), retry succeeds — the real-world
    // pattern where every warm retry returned 200.
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(opaqueRedirect())
      .mockResolvedValueOnce(jsonResponse({ ok: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(apiFetch<{ ok: number }>('/v1/TrainingAcademy/summary')).resolves.toEqual({ ok: 1 })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('throws AuthExpiredError only when the retry ALSO bounces (real logout)', async () => {
    // A genuine expired session bounces on both attempts.
    const fetchMock = vi.fn().mockResolvedValue(opaqueRedirect())
    vi.stubGlobal('fetch', fetchMock)

    await expect(apiFetch('/v1/TrainingAcademy/summary')).rejects.toBeInstanceOf(AuthExpiredError)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not retry a genuine network error (fail-fast, single attempt)', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error('boom'))
    vi.stubGlobal('fetch', fetchMock)

    await expect(apiFetch('/x')).rejects.toThrow(/API network error/)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('does not retry once the caller signal has aborted (respects deadline/unmount)', async () => {
    const ctrl = new AbortController()
    const fetchMock = vi.fn().mockImplementationOnce(() => {
      ctrl.abort() // deadline fires between attempt 1 bounce and the retry
      return Promise.resolve(opaqueRedirect())
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(apiFetch('/v1/TrainingAcademy/summary', ctrl.signal)).rejects.toBeInstanceOf(AuthExpiredError)
    expect(fetchMock).toHaveBeenCalledTimes(1) // no second attempt after abort
  })
})
