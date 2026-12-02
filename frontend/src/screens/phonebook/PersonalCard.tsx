// PersonalCard.tsx - interests + birthday (day-month only, PRD data policy) +
// work anniversary, then the tenure colour key (design/pack/README.md §2).
// `onEdit` stays absent when the viewer has no edit rights.
import type { PersonComposite } from '../../api/phonebook'

export function PersonalCard({
  person,
  onEdit,
}: {
  person: PersonComposite
  onEdit?: () => void
}): JSX.Element {
  const first = person.full_name.trim().split(/\s+/)[0] || person.full_name
  const years = person.years_at_org
  return (
    <section className="card">
      <div className="sec-head">
        <h2 className="h-sm">Personal</h2>
        {onEdit && (
          <button type="button" className="ghost" onClick={onEdit}>
            Edit
          </button>
        )}
      </div>
      <div className="pad tight">
        <p className="sec-sub chips-label">Interests</p>
        {person.interests.length > 0 ? (
          <div className="chips">
            {person.interests.map((interest) => (
              <span key={interest} className="chip">{interest}</span>
            ))}
          </div>
        ) : (
          <p className="pb-empty">No interests added yet.</p>
        )}
        {(person.birthday_day_month || person.work_anniversary_day_month) && (
          <div className="dates">
            {person.birthday_day_month && (
              <div><span>Birthday</span>{person.birthday_day_month}</div>
            )}
            {person.work_anniversary_day_month && (
              <div>
                <span>Work anniversary</span>
                {person.work_anniversary_day_month}
                {years != null && years > 0 ? `, ${years} ${years === 1 ? 'year' : 'years'}` : ''}
              </div>
            )}
          </div>
        )}
        <p className="selfnote">Filled in by {first}. Only they can change this section.</p>
        {/* Tenure key last, matching the 19 Aug pack Personal card. Colour
            NEVER carries meaning alone: every tier has its label printed. */}
        <div className="tenurekey">
          <span><i className="t-green" aria-hidden="true"></i>Under 5 years</span>
          <span><i className="t-gold" aria-hidden="true"></i>5 to 10 years</span>
          <span><i className="t-red" aria-hidden="true"></i>Over 10 years</span>
        </div>
      </div>
    </section>
  )
}
