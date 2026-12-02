// phonebookKit.tsx — shared UI states for the Phone Book screens.
// A kit module (academyKit precedent) so PhoneBookApp and PersonProfile can
// share these without importing each other (that would be an import cycle).
import type { ReactNode } from 'react'

export function PbStateCard({
  title,
  body,
  retry,
  role = 'status',
}: {
  title: string
  body: ReactNode
  retry?: () => void
  role?: 'status' | 'alert'
}): JSX.Element {
  return (
    <div className="wrap grid single">
      <section className="card pb-state" role={role}>
        <h2>{title}</h2>
        <p className="pb-empty">{body}</p>
        {retry && (
          <button type="button" className="ghost" onClick={retry}>
            Retry
          </button>
        )}
      </section>
    </div>
  )
}

function Bars({ widths }: { widths: number[] }): JSX.Element {
  return (
    <>
      {widths.map((width, index) => (
        <span
          key={index}
          className="skel"
          aria-hidden="true"
          style={{ height: 14, width: `${width}%` }}
        />
      ))}
    </>
  )
}

/** Profile-shaped loading skeleton (rail + main), .skel shimmer from tokens.css. */
export function PbSkeleton({ label }: { label: string }): JSX.Element {
  return (
    <div className="wrap grid" role="status" aria-live="polite" aria-label={label}>
      <aside className="rail">
        <div className="card skl"><Bars widths={[100, 72, 88]} /></div>
        <div className="card skl"><Bars widths={[72, 100, 88, 60]} /></div>
      </aside>
      <main className="main">
        <div className="card skl"><Bars widths={[100, 88, 72, 60]} /></div>
        <div className="card skl"><Bars widths={[100, 64, 80]} /></div>
      </main>
    </div>
  )
}
