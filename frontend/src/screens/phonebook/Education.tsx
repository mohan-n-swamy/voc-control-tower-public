// Education.tsx — S1 education list. Read-only in C9: the Add affordance
// appears only when C11 supplies onAdd.
import type { EducationItem } from '../../api/phonebook'

function eduYears(item: EducationItem): string {
  if (item.start_year != null && item.end_year != null) return `${item.start_year} to ${item.end_year}`
  if (item.end_year != null) return `${item.end_year}`
  if (item.start_year != null) return `From ${item.start_year}`
  return ''
}

export function Education({
  items,
  onAdd,
}: {
  items: EducationItem[]
  onAdd?: () => void
}): JSX.Element {
  return (
    <section className="card">
      <div className="sec-head">
        <h2>Education and background</h2>
        {onAdd && (
          <button type="button" className="ghost" onClick={onAdd}>
            Add
          </button>
        )}
      </div>
      {items.length === 0 ? (
        <div className="pad"><p className="pb-empty">No education added yet.</p></div>
      ) : (
        <ul className="edu">
          {items.map((item) => (
            <li key={item.id}>
              <div>
                <div className="deg">{item.degree}</div>
                <div className="inst">{item.institution}</div>
              </div>
              {eduYears(item) && <div className="yr">{eduYears(item)}</div>}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
