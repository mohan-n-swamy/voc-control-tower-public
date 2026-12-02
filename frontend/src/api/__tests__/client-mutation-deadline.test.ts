import { afterEach, describe, expect, it, vi } from 'vitest'
import { apiPut } from '../client'

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('explicit mutation deadline', () => {
  it('ends a hung save without retrying a potentially committed mutation', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    }))
    vi.stubGlobal('fetch', fetchMock)
    const pending = apiPut('/v1/TrainingAcademy/course-config/example', {}, { timeoutMs: 1000 })
    const rejected = expect(pending).rejects.toThrow('Reload to check whether it completed')
    await vi.advanceTimersByTimeAsync(1000)
    await rejected
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('clears its deadline after a successful response', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      type: 'default', ok: true, status: 200,
      headers: { get: (key: string) => key === 'content-type' ? 'application/json' : null },
      json: async () => ({ saved: true }),
    }))
    await expect(apiPut('/v1/TrainingAcademy/course-config/example', {}, { timeoutMs: 1000 })).resolves.toEqual({ saved: true })
    expect(vi.getTimerCount()).toBe(0)
  })
})
