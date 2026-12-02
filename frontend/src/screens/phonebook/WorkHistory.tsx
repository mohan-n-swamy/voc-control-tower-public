// WorkHistory.tsx — S1 timeline. The composite guarantees the synthetic
// current-role spine row first (source 'spine', lld.md §2); ORG rows carry the
// orange rail + tag, outside rows the grey one. Read-only in C9: the Add-role
// affordance appears only when C11 supplies onAdd.
import type { WorkHistoryItem } from '../../api/phonebook'
import { fmtMonthYear } from './phonebookHelpers'

export function WorkHistory({
  items,
  onAdd,
}: {
  items: WorkHistoryItem[]
  onAdd?: () => void
}): JSX.Element {
  return (
    <section className="card">
      <div className="sec-head">
        <h2>Work history and experience</h2>
        {onAdd && (
          <button type="button" className="ghost" onClick={onAdd}>
            Add role
          </button>
        )}
      </div>
      <div className="tl">
        {items.length === 0 && <p className="pb-empty">No work history recorded yet.</p>}
        {items.map((item, index) => {
          const oh = item.is_NorthstarOps
          // start_month is Optional on the wire (schemas.py:140): the synthetic
          // spine row takes it straight from employee.date_of_joining, which is
          // nullable, so any employee whose Darwinbox record lacks a joining
          // date sends null here. fmtMonthYear would throw on it and take the
          // whole Phone Book route down through the error boundary, so guard it
          // exactly like end_month on the same line.
          const start = item.start_month ? fmtMonthYear(item.start_month) : 'Date not recorded'
          const when = `${start} to ${item.end_month ? fmtMonthYear(item.end_month) : 'now'}`
          return (
            <div key={item.id ?? `${item.source}-${index}`} className={oh ? 'tl-item oh' : 'tl-item ext'}>
              <div className="tl-when">{when}</div>
              <div className="tl-mark"><i></i></div>
              <div className="tl-body">
                <h3>{item.title}</h3>
                <p className="org-name">{item.org_name}</p>
                <p className="meta">
                  <span className={oh ? 'tag oh' : 'tag ext'}>
                    {oh ? 'NorthstarOps' : 'Before NorthstarOps'}
                  </span>
                  {item.area_of_work && <span>Area of work: {item.area_of_work}</span>}
                  {item.reported_to && <span>Reported to {item.reported_to}</span>}
                </p>
              </div>
            </div>
          )
        })}
      </div>
    </section>
  )
}
