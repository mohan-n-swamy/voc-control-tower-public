/**
 * PanelPng — download one Golden Flow panel as a share-ready PNG (T-26, Mohan 2026-10-23:
 * "everyone wants to take a panel and share it as an image").
 *
 * The button captures the nearest [data-png-panel] ancestor (or `target`), cropped tight, with a
 * caption line naming the view, period and scope plus the IST time it was saved. It carries
 * data-png-skip, so it never appears in its own image or in the full-page one.
 * One PNG path: downloadElementAsPng (lib/export-utils.ts).
 */
import { useState } from 'react'
import { Download } from 'lucide-react'
import { captionOf, downloadElementAsPng } from '../lib/export-utils'
import { fmtIST } from '../lib/time'

/** Corner button: absolute in a panel that is position:relative. */
const CORNER: React.CSSProperties = {
  position: 'absolute', top: 10, right: 10, zIndex: 2,
  display: 'inline-flex', alignItems: 'center', gap: 4, minHeight: 26, padding: '0 9px',
  borderRadius: 4, border: '1px solid #C8C9C9', background: '#fff', color: '#333',
  font: '600 11px Montserrat, system-ui, sans-serif', cursor: 'pointer',
}

export function PanelPng({ name, filename, caption, target, page, label = 'PNG', style }: {
  /** What the panel is, for the button's accessible name ("Download <name> as a PNG"). */
  name: string
  filename: string
  caption: string
  /** Element to capture; default is the nearest [data-png-panel] ancestor of the button. */
  target?: React.RefObject<HTMLElement | null>
  page?: 'a4-portrait'
  label?: string
  /** Replaces the corner style (toolbar buttons). */
  style?: React.CSSProperties
}) {
  const [status, setStatus] = useState<'idle' | 'busy' | 'done' | 'error'>('idle')
  const settle = (s: 'done' | 'error') => {
    setStatus(s)
    window.setTimeout(() => setStatus('idle'), s === 'done' ? 2500 : 4000)
  }
  const onClick = (e: React.MouseEvent<HTMLButtonElement>) => {
    const el = target ? target.current : e.currentTarget.closest<HTMLElement>('[data-png-panel]')
    if (!el) { settle('error'); return }
    setStatus('busy')
    downloadElementAsPng(el, filename, {
      footer: false, page, tight: true, caption: captionOf(caption, `saved ${fmtIST(Date.now())}`),
    }).then(() => settle('done'), () => settle('error'))
  }
  const text = status === 'busy' ? 'Capturing…' : status === 'done' ? 'Saved ✓' : status === 'error' ? 'Failed, retry' : label
  const color = status === 'error' ? 'var(--brand-red, #D64541)' : status === 'done' ? 'var(--brand-green, #17A578)' : undefined
  return (
    <button type="button" data-png-skip onClick={onClick} disabled={status === 'busy'}
      title={`Download ${name} as a PNG`} aria-label={`Download ${name} as a PNG`}
      style={{ ...(style ?? CORNER), ...(color ? { color } : null), cursor: status === 'busy' ? 'wait' : 'pointer' }}>
      <Download aria-hidden="true" size={13} strokeWidth={1.5} />
      {text}
    </button>
  )
}
