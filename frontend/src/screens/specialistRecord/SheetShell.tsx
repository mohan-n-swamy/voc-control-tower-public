/**
 * SheetShell — shared chrome for the record's write sheets (spec 217 V2-specialist).
 * Bottom sheet on phone, right panel at 1440 (record.css .er-sheet — R64).
 * Implements the state-2 sheet pattern of specs/217-specialist-360-v2/design/V2-specialist.html.
 * design-gate: ignore — implements the vendored pack in specs/217-specialist-360-v2/design/.
 */
import type { ReactNode } from 'react'

export function SheetShell({
  overline,
  title,
  intro,
  children,
  foot,
  onClose,
}: {
  overline: string
  title: string
  intro?: ReactNode
  children: ReactNode
  foot?: ReactNode
  onClose: () => void
}) {
  return (
    <>
      <div className="er-scrim" onClick={onClose} aria-hidden="true" />
      <div className="er-sheet" role="dialog" aria-modal="true" aria-label={title}>
        <div>
          <div className="er-overline">{overline}</div>
          <h2>{title}</h2>
          {intro ? <p>{intro}</p> : null}
        </div>
        {children}
        {foot ? <div className="er-sheet-foot">{foot}</div> : null}
      </div>
    </>
  )
}
