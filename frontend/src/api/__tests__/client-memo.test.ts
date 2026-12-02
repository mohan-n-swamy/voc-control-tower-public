import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  __resetApiMemoForTests,
  API_REQUEST_TIMEOUT_MS,
  apiFetchMemo,
  apiGetMemoTtl,
  memoFetchWithDeadline,
  invalidateApiGetMemo,
  subscribeApiInvalidation,
} from '../client'
import {
  ACADEMY_GET_MEMO_TTL_MS,
  auditExportUrl,
  capabilityUrl,
  deptAgentsUrl,
  followupsUrl,
  academyGetMemoTtl,
  learnerPhotoUrl,
  learnerProfileUrl,
  learnersSearchUrl,
  legendUrl,
  meUrl,
  myTeamUrl,
  summaryUrl,
  trainingDetailUrl,
  trainingsUrl,
  clearAcademyMemos,
} from '../../lib/academy-api'

/** Minimal Response stand-in for apiFetch's type/status/ok/json reads. */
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

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (err: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

afterEach(() => {
  __resetApiMemoForTests()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('apiFetchMemo', () => {
  it('sync invalidation refreshes mounted TrainingAcademy readers without evicting other features', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ count: 1 }))
    vi.stubGlobal('fetch', fetchMock)
    const url = summaryUrl()
    await apiFetchMemo(url, 60_000)
    await apiFetchMemo('/other', 60_000)
    const refresh = vi.fn()
    const otherRefresh = vi.fn()
    const dispose = subscribeApiInvalidation(url, refresh)
    const disposeOther = subscribeApiInvalidation('/other', otherRefresh)
    clearAcademyMemos()
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(otherRefresh).not.toHaveBeenCalled()
    fetchMock.mockResolvedValue(jsonResponse({ count: 2 }))
    await expect(apiFetchMemo(url, 60_000)).resolves.toEqual({ count: 2 })
    await expect(apiFetchMemo('/other', 60_000)).resolves.toEqual({ count: 1 })
    expect(fetchMock).toHaveBeenCalledTimes(3)
    dispose()
    disposeOther()
    clearAcademyMemos()
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('an invalidated in-flight response cannot overwrite or detach the new request', async () => {
    const old = deferred<Response>()
    const fresh = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(fresh.promise)
    vi.stubGlobal('fetch', fetchMock)
    const staleRequest = apiFetchMemo('/x', 60_000)
    invalidateApiGetMemo(url => url === '/x')
    const newRequest = apiFetchMemo('/x', 60_000)
    old.resolve(jsonResponse({ version: 1 }))
    await staleRequest
    expect(apiFetchMemo('/x', 60_000)).toBe(newRequest)
    fresh.resolve(jsonResponse({ version: 2 }))
    await newRequest
    await expect(apiFetchMemo('/x', 60_000)).resolves.toEqual({ version: 2 })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
  it('shares one underlying fetch between concurrent calls for the same URL', async () => {
    const d = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValue(d.promise)
    vi.stubGlobal('fetch', fetchMock)

    const p1 = apiFetchMemo<{ a: number }>('/x', 60_000)
    const p2 = apiFetchMemo<{ a: number }>('/x', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/x')

    d.resolve(jsonResponse({ a: 1 }))
    await expect(p1).resolves.toEqual({ a: 1 })
    await expect(p2).resolves.toEqual({ a: 1 })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('serves the cached value within the TTL without refetching', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ a: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    await apiFetchMemo('/x', 60_000)
    await expect(apiFetchMemo('/x', 60_000)).resolves.toEqual({ a: 1 })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('refetches once the TTL has expired', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ a: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    await apiFetchMemo('/x', 60_000)
    vi.advanceTimersByTime(61_000)
    await apiFetchMemo('/x', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('never caches a rejection — the next call retries the network', async () => {
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue(jsonResponse({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(apiFetchMemo('/x', 60_000)).rejects.toThrow(/API network error/)
    await expect(apiFetchMemo('/x', 60_000)).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('rejects every concurrent caller and still clears the in-flight slot', async () => {
    const d = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValueOnce(d.promise)
    vi.stubGlobal('fetch', fetchMock)

    const p1 = apiFetchMemo('/x', 60_000)
    const p2 = apiFetchMemo('/x', 60_000)
    d.reject(new Error('down'))
    await expect(p1).rejects.toThrow(/API network error/)
    await expect(p2).rejects.toThrow(/API network error/)

    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }))
    await expect(apiFetchMemo('/x', 60_000)).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not share the fetch or the cache across different URLs', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ v: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    await Promise.all([apiFetchMemo('/a', 60_000), apiFetchMemo('/b', 60_000)])
    expect(fetchMock).toHaveBeenCalledTimes(2)

    await apiFetchMemo('/a', 60_000)
    await apiFetchMemo('/b', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('TTL 0 dedups concurrent calls but never caches the result', async () => {
    const d = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValueOnce(d.promise)
    vi.stubGlobal('fetch', fetchMock)

    const p1 = apiFetchMemo<{ v: number }>('/x', 0)
    const p2 = apiFetchMemo<{ v: number }>('/x', 0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    d.resolve(jsonResponse({ v: 1 }))
    await expect(p1).resolves.toEqual({ v: 1 })
    await expect(p2).resolves.toEqual({ v: 1 })

    fetchMock.mockResolvedValueOnce(jsonResponse({ v: 2 }))
    await expect(apiFetchMemo('/x', 0)).resolves.toEqual({ v: 2 })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('__resetApiMemoForTests drops cached values so the next call refetches', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ a: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    await apiFetchMemo('/x', 60_000)
    __resetApiMemoForTests()
    await apiFetchMemo('/x', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('mount→unmount mid-fetch→remount renders data without 2nd network call', async () => {
    const d = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValue(d.promise)
    vi.stubGlobal('fetch', fetchMock)

    // Mount 1: initiate fetch.
    const p1 = apiFetchMemo<{ v: number }>('/profile', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(1)

    // Unmount 1 (detach flag set, no effect on in-flight fetch).
    // Remount 2: same URL, fetch still in-flight.
    const p2 = apiFetchMemo<{ v: number }>('/profile', 60_000)
    expect(fetchMock).toHaveBeenCalledTimes(1) // shared in-flight

    // Resolve the fetch.
    d.resolve(jsonResponse({ v: 42 }))
    await expect(p1).resolves.toEqual({ v: 42 })
    await expect(p2).resolves.toEqual({ v: 42 })

    // Remount 3: should serve cached value without refetch.
    await expect(apiFetchMemo<{ v: number }>('/profile', 60_000)).resolves.toEqual({ v: 42 })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('rejection remains uncached across detach cycles', async () => {
    const d = deferred<Response>()
    const fetchMock = vi.fn().mockReturnValue(d.promise)
    vi.stubGlobal('fetch', fetchMock)

    const p1 = apiFetchMemo<{ v: number }>('/profile', 60_000)
    d.reject(new Error('down'))
    await expect(p1).rejects.toThrow(/API network error/)

    // Rejection was not cached; next call refetches.
    fetchMock.mockResolvedValueOnce(jsonResponse({ v: 99 }))
    await expect(apiFetchMemo<{ v: number }>('/profile', 60_000)).resolves.toEqual({ v: 99 })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('10 rapid remounts on same URL trigger 1 fetch', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ v: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    const promises = []
    for (let i = 0; i < 10; i++) {
      promises.push(apiFetchMemo<{ v: number }>('/profile', 60_000))
    }
    await Promise.all(promises)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})

describe('memoFetchWithDeadline', () => {
  it('disarms the deadline once the fetch settles (regression: stale 25s timer wiped loaded data)', async () => {
    // 2026-07-22 TrainingAcademy "loads fine, then blanks out": the deadline timer was
    // only cleared on unmount, so it fired 25s after a SUCCESSFUL load and
    // replaced the rendered data with a spurious timeout error.
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ a: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    const onData = vi.fn()
    const onError = vi.fn()
    memoFetchWithDeadline('/x', 60_000, onData, onError)

    await vi.advanceTimersByTimeAsync(0) // let the fetch + promise chain settle
    expect(onData).toHaveBeenCalledTimes(1)
    expect(onData).toHaveBeenCalledWith({ a: 1 })

    // Well past the deadline: the timer must NOT fire after settle.
    await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS + 5_000)
    expect(onError).not.toHaveBeenCalled()
    expect(onData).toHaveBeenCalledTimes(1)
  })

  it('surfaces a timeout error when the shared fetch hangs', async () => {
    vi.useFakeTimers()
    const d = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(d.promise))

    const onData = vi.fn()
    const onError = vi.fn()
    memoFetchWithDeadline('/x', 60_000, onData, onError)

    await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS)
    expect(onData).not.toHaveBeenCalled()
    expect(onError).toHaveBeenCalledTimes(1)
    expect(String((onError.mock.calls[0]?.[0] as Error).message)).toMatch(/timed out/)
  })

  it('cancel detaches the caller and disarms the deadline (unmount before settle)', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ a: 1 }))
    vi.stubGlobal('fetch', fetchMock)

    const onData = vi.fn()
    const onError = vi.fn()
    const cancel = memoFetchWithDeadline('/x', 60_000, onData, onError)
    cancel()

    await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS + 5_000)
    expect(onData).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
  })

  it('disarms the deadline after a rejection too', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockRejectedValue(new Error('down'))
    vi.stubGlobal('fetch', fetchMock)

    const onData = vi.fn()
    const onError = vi.fn()
    memoFetchWithDeadline('/x', 60_000, onData, onError)

    await vi.advanceTimersByTimeAsync(0)
    expect(onError).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS + 5_000)
    expect(onError).toHaveBeenCalledTimes(1) // no second, spurious timeout error
    expect(onData).not.toHaveBeenCalled()
  })
})

describe('TrainingAcademy GET memo policy', () => {
  it('memoizes the analytics GETs that screens share (60s TTL)', () => {
    expect(academyGetMemoTtl(summaryUrl())).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(myTeamUrl())).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(trainingsUrl())).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(trainingsUrl({ department: 'OPS' }))).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(trainingDetailUrl('Phlebotomy Basics'))).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(deptAgentsUrl('OPS'))).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(academyGetMemoTtl(learnerProfileUrl('ORG-1234'))).toBe(ACADEMY_GET_MEMO_TTL_MS)
  })

  it('dedups learner search in-flight only (unique URL per keystroke)', () => {
    expect(academyGetMemoTtl(learnersSearchUrl('TrainingLead'))).toBe(0)
  })

  it('leaves identity, legend, filter-driven, and non-TrainingAcademy URLs uncached', () => {
    expect(academyGetMemoTtl(meUrl())).toBeUndefined()
    expect(academyGetMemoTtl(legendUrl())).toBeUndefined()
    expect(academyGetMemoTtl(learnerPhotoUrl())).toBeUndefined()
    expect(academyGetMemoTtl(capabilityUrl({ course: 'X', level: 'Certified' }))).toBeUndefined()
    expect(academyGetMemoTtl(followupsUrl())).toBeUndefined()
    expect(academyGetMemoTtl(auditExportUrl('mandatory'))).toBeUndefined()
    expect(academyGetMemoTtl('/voc-complaints/v1/voc/kanban')).toBeUndefined()
  })

  it('is registered as the api client memo policy at import time', () => {
    // academy-api.ts calls registerApiGetMemo(academyGetMemoTtl) on import.
    expect(apiGetMemoTtl(summaryUrl())).toBe(ACADEMY_GET_MEMO_TTL_MS)
    expect(apiGetMemoTtl(meUrl())).toBeUndefined()
  })
})
