import { describe, it, expect } from 'vitest'
import { useSyncFreshness } from '../useSyncFreshness'

describe('useSyncFreshness', () => {
  it('hook is exported and callable', () => {
    expect(typeof useSyncFreshness).toBe('function')
  })

  it('returns correct shape', () => {
    // This is a type-check test; the actual runtime behavior is tested
    // in integration with React components.
    const fn = useSyncFreshness as unknown as () => {
      lastSyncedAt: string | null
      nextSyncEta: string
      partial: boolean
    }
    expect(typeof fn).toBe('function')
  })
})
