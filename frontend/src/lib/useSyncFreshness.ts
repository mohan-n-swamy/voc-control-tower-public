/** Monitor TrainingAcademy sync completion; invalidate and refresh mounted readers. */
import { useEffect, useState } from 'react'
import { apiFetch, API_REQUEST_TIMEOUT_MS } from '../api/client'
import type { SyncStatus } from './academy-api'
import { ACADEMY_BASE, clearAcademyMemos } from './academy-api'
import { formatNextSyncEta } from './academy-sync'

// Shared across screen mounts: navigation must not forget the observed watermark.
let lastObservedSync: string | null = null

export function useSyncFreshness(renderedLastSyncedAt?: string | null): {
  lastSyncedAt: string | null
  nextSyncEta: string
  partial: boolean
} {
  const [state, setState] = useState({
    lastSyncedAt: null as string | null,
    nextSyncEta: 'syncing…',
    partial: false,
  })

  useEffect(() => {
    let disposed = false
    let pending = false
    let lastFetchAt = -Infinity
    const refresh = async () => {
      if (pending || Date.now() - lastFetchAt < 5000) return
      pending = true
      lastFetchAt = Date.now()
      try {
        const status = await apiFetch<SyncStatus>(`${ACADEMY_BASE}/sync-status`, AbortSignal.timeout(API_REQUEST_TIMEOUT_MS))
        if (disposed) return
        const watermark = status.last_synced_at ?? null
        if (watermark && watermark !== lastObservedSync) {
          lastObservedSync = watermark
          clearAcademyMemos()
        }
        setState({
          lastSyncedAt: watermark,
          nextSyncEta: formatNextSyncEta(),
          partial: status.partial ?? false,
        })
      } catch {
        // Keep the last verified watermark; a failed probe cannot claim fresh data.
      } finally {
        pending = false
      }
    }
    const onVisible = () => { if (document.visibilityState === 'visible') void refresh() }
    const onFocus = () => { void refresh() }
    void refresh()
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onFocus)
    return () => {
      disposed = true
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onFocus)
    }
  }, [])

  // Screens with a loaded payload show that payload's watermark while it refreshes.
  return { ...state, lastSyncedAt: renderedLastSyncedAt === undefined ? state.lastSyncedAt : renderedLastSyncedAt }
}
