/* Loading / error / empty primitives — shared across all pilot surfaces.
   Polish baseline per docs/audits/2026-05-16-ui-polish-audit.md.

   Goals:
   - Skeleton placeholder for any panel that loads > 300ms
   - Error banner with retry button when API fails
   - Empty state with iconography + neutral copy when data length = 0
   - All elements carry semantic labels for screen readers */

import { useEffect, useState, type ButtonHTMLAttributes, type CSSProperties, type ReactNode } from 'react'
import { Icon } from './Icon'

/* ────────── Skeleton ──────────
   Shimmer block via the `.skel` rule already in tokens.css. */

interface SkeletonProps {
  width?: number | string
  height?: number | string
  radius?: number
  style?: CSSProperties
  /** screen-reader-only label so AT users hear "Loading X" */
  label?: string
}

export function Skeleton({ width = '100%', height = 16, radius = 6, style, label }: SkeletonProps) {
  return (
    <div
      className="skel"
      role="status"
      aria-live="polite"
      aria-busy="true"
      style={{ width, height, borderRadius: radius, ...style }}
    >
      {label && (
        <span style={{ position: 'absolute', clip: 'rect(0 0 0 0)', clipPath: 'inset(50%)', height: 1, overflow: 'hidden', whiteSpace: 'nowrap', width: 1 }}>
          {label}
        </span>
      )}
    </div>
  )
}

/* Convenience: rows of equal-height skeleton bars for table-like panels. */
export function SkeletonRows({ count = 3, height = 36, gap = 8 }: { count?: number; height?: number; gap?: number }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap }} role="status" aria-busy="true" aria-label="Loading">
      {Array.from({ length: count }).map((_, i) => (
        <Skeleton key={i} height={height} />
      ))}
    </div>
  )
}

/* ────────── Error banner ──────────
   Surfaces silent API failures with a retry hook. */

interface ErrorBannerProps {
  message?: string
  detail?: string
  onRetry?: () => void
  /** dense = compact 1-line layout; full = multi-line with title */
  size?: 'dense' | 'full'
}

export function ErrorBanner({ message = 'Live data unavailable', detail, onRetry, size = 'dense' }: ErrorBannerProps) {
  return (
    <div
      role="alert"
      style={{
        display: 'flex',
        gap: 10,
        alignItems: 'flex-start',
        padding: size === 'dense' ? '8px 12px' : '12px 14px',
        borderRadius: 10,
        background: 'var(--surface-danger-soft, #FDECEA)',
        border: '1px solid var(--text-danger, #F5B4AC)',
        color: 'var(--sla-red)',
        marginBottom: 12,
      }}
    >
      <Icon name="alert-triangle" size={14} stroke={2} style={{ flexShrink: 0, marginTop: 2 }} />
      <div style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere', color: 'var(--sla-red)' }}>
        <div style={{ font: '600 12px/1.3 var(--font)', color: 'var(--sla-red)' }}>{message}</div>
        {detail && (
          <div style={{ font: '400 11px/1.4 var(--font)', color: 'var(--brand-text-muted)', marginTop: 2 }}>
            {detail}
          </div>
        )}
      </div>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="btn btn--ghost btn--sm"
          style={{ flexShrink: 0, color: 'var(--sla-red)' }}
        >
          <Icon name="refresh-cw" size={11} /> Retry
        </button>
      )}
    </div>
  )
}

/* ────────── Empty state ──────────
   For "no data yet" panels: iconography + label + optional hint. */

interface EmptyStateProps {
  icon?: string
  title: string
  hint?: string
  /** compact for inline/small panels; default for full sections */
  size?: 'compact' | 'default'
}

export function EmptyState({ icon = 'inbox', title, hint, size = 'default' }: EmptyStateProps) {
  const pad = size === 'compact' ? 16 : 28
  const iconSize = size === 'compact' ? 20 : 28
  return (
    <div
      role="status"
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 8,
        padding: pad,
        textAlign: 'center',
        background: 'var(--brand-bg-softer)',
        border: '1px dashed var(--brand-border)',
        borderRadius: 10,
      }}
    >
      <div
        style={{
          width: iconSize + 16,
          height: iconSize + 16,
          borderRadius: 999,
          background: '#fff',
          display: 'grid',
          placeItems: 'center',
          color: 'var(--brand-text-soft)',
          border: '1px solid var(--brand-border-soft)',
        }}
      >
        <Icon name={icon} size={iconSize} stroke={1.4} />
      </div>
      <div style={{ font: '600 13px/1.3 var(--font)', color: 'var(--brand-text)' }}>{title}</div>
      {hint && <div style={{ font: '400 12px/1.4 var(--font)', color: 'var(--brand-text-muted)', maxWidth: 340 }}>{hint}</div>}
    </div>
  )
}

/* ────────── Page skeleton ──────────
   AppShell-shaped frame for route switches / page loads: topbar strip
   + content SkeletonRows, so a route swap never paints blank. */

interface PageSkeletonProps {
  /** rows of skeleton bars in the content region */
  rows?: number
  /** extra skeleton bars in the topbar nav strip */
  navItems?: number
  /** screen-reader label, e.g. "Loading case page" */
  label?: string
}

export function PageSkeleton({ rows = 5, navItems = 4, label = 'Loading page' }: PageSkeletonProps) {
  return (
    <div className="app" role="status" aria-busy="true" aria-label={label} style={{ minHeight: '100%', display: 'flex', flexDirection: 'column' }}>
      <header className="topbar" aria-hidden="true">
        <div className="topbar__brand">
          <Skeleton width={28} height={28} radius={8} />
          <Skeleton width={140} height={14} />
        </div>
        <nav className="topbar__nav" style={{ gap: 8 }}>
          {Array.from({ length: navItems }).map((_, i) => (
            <Skeleton key={i} width={72} height={22} radius={6} />
          ))}
        </nav>
        <div className="topbar__search">
          <Skeleton width="100%" height={30} radius={8} />
        </div>
        <div className="topbar__me">
          <Skeleton width={56} height={20} radius={999} />
          <Skeleton width={32} height={32} radius={999} />
        </div>
      </header>
      <main style={{ flex: 1, padding: 24 }}>
        <Skeleton width="32%" height={22} style={{ marginBottom: 16 }} />
        <SkeletonRows count={rows} height={44} gap={10} />
      </main>
    </div>
  )
}

/* ────────── Busy button ──────────
   Short waits (< a few s) on a user action: spinner + busy label, idle
   label stays mounted (invisible) so the button width never jumps. */

interface ButtonBusyProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** true while the action is in flight — disables the button, shows spinner */
  busy?: boolean
  /** label shown next to the spinner while busy; defaults to the idle label */
  busyLabel?: ReactNode
}

export function ButtonBusy({ busy = false, busyLabel, children, disabled, ...buttonProps }: ButtonBusyProps) {
  return (
    <button type="button" disabled={busy || disabled} aria-busy={busy || undefined} {...buttonProps}>
      <span style={{ display: 'inline-grid', alignItems: 'center', justifyItems: 'center' }}>
        <span style={{ gridArea: '1 / 1', visibility: busy ? 'hidden' : 'visible', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          {children}
        </span>
        {busy && (
          <span style={{ gridArea: '1 / 1', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <span className="wait-spin" aria-hidden="true" />
            {busyLabel ?? children}
          </span>
        )}
      </span>
    </button>
  )
}

/* ────────── Phase wait ──────────
   Variable-length single job (attach / transcribe / dial): advancing
   phase string + pulsing dots + optional honest elapsed mm:ss counter. */

interface PhaseWaitProps {
  /** current phase text, e.g. "Transcribing call audio" — advance on backend stage change, never on a timer */
  phase: string
  /** show an elapsed mm:ss counter (honest progress for long jobs) */
  showElapsed?: boolean
  /** epoch ms the job started; defaults to mount time */
  since?: number
  /** compact for inline use inside panels/buttons */
  size?: 'compact' | 'default'
  style?: CSSProperties
}

function formatElapsed(totalSeconds: number) {
  const m = Math.floor(totalSeconds / 60)
  const s = totalSeconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

export function PhaseWait({ phase, showElapsed = false, since, size = 'default', style }: PhaseWaitProps) {
  const [start] = useState(() => since ?? Date.now())
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!showElapsed) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [showElapsed])

  const elapsed = Math.max(0, Math.floor((now - start) / 1000))
  const fontSize = size === 'compact' ? 12 : 13

  return (
    <div
      role="status"
      aria-live="polite"
      aria-busy="true"
      style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--brand-text-soft)', ...style }}
    >
      <span className="wait-dots" aria-hidden="true"><i /><i /><i /></span>
      <span style={{ font: `500 ${fontSize}px/1.3 var(--font)` }}>{phase}…</span>
      {showElapsed && (
        <span className="tnum" style={{ font: `400 ${fontSize - 1}px/1 var(--font-mono)`, color: 'var(--brand-text-muted)' }}>
          {formatElapsed(elapsed)}
        </span>
      )}
    </div>
  )
}

/* ────────── Step wait ──────────
   Multi-step pipeline (e.g. fetch → transcribe → paraphrase): ordered
   strip of done / active / pending steps using the .journey* chrome.
   Steps are sequential — everything before `active` counts as done. */

interface StepWaitProps {
  /** ordered step keys, e.g. ['fetching_audio', 'transcribing', 'paraphrasing'] */
  steps: string[]
  /** key of the step currently running; null = none started yet */
  active: string | null
  /** key → display label map (pairs with RECORDING_STAGE_LABELS-style maps) */
  labels: Record<string, string>
  /** optional sub-text under a label, keyed the same way */
  subs?: Record<string, string>
  style?: CSSProperties
}

export function StepWait({ steps, active, labels, subs, style }: StepWaitProps) {
  const activeIdx = active === null ? -1 : steps.indexOf(active)
  const currentLabel = active !== null ? (labels[active] ?? active) : null

  return (
    <div className="journey" role="status" aria-busy="true" aria-live="polite" style={style}>
      {currentLabel && (
        <span style={{ position: 'absolute', clip: 'rect(0 0 0 0)', clipPath: 'inset(50%)', height: 1, overflow: 'hidden', whiteSpace: 'nowrap', width: 1 }}>
          {`In progress: ${currentLabel}`}
        </span>
      )}
      {steps.map((key, i) => {
        const state = activeIdx === -1 ? 'pending' : i < activeIdx ? 'done' : i === activeIdx ? 'active' : 'pending'
        return (
          <div key={key} className={`journey__step is-${state}`} aria-current={state === 'active' ? 'step' : undefined}>
            <span className="journey__dot" aria-hidden="true">
              {state === 'done' ? <Icon name="check" size={12} stroke={3} /> : i + 1}
            </span>
            <div className="journey__label">
              <span className="ttl">{labels[key] ?? key}</span>
              {subs?.[key] && <span className="sub">{subs[key]}</span>}
            </div>
          </div>
        )
      })}
    </div>
  )
}
