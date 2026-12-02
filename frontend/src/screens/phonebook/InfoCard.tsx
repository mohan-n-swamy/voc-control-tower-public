// InfoCard.tsx: HR-locked fields (lock icons) + dashed self-filled fields +
// legend. Emergency contact is NEVER in the composite (lld.md §2): it renders
// masked with a Reveal button that calls the onReveal prop; PersonProfile owns
// the POST /emergency/reveal call and hands the revealed values back down.
import type { PersonComposite } from '../../api/phonebook'
import { CopyValue } from './CopyValue'
import { fmtDateLong } from './phonebookHelpers'
import type { EmergencyInfo } from './phonebookHelpers'

function LockIcon(): JSX.Element {
  return (
    <svg className="lock" viewBox="0 0 24 24" fill="none" strokeWidth="2" aria-hidden="true">
      <rect x="4" y="10" width="16" height="11" rx="2"></rect>
      <path d="M8 10V7a4 4 0 018 0v3"></path>
    </svg>
  )
}

export function InfoCard({
  person,
  emergency,
  revealPending,
  revealError,
  onReveal,
  onEdit,
  onAddVehicle,
}: {
  person: PersonComposite
  emergency: EmergencyInfo | null
  revealPending: boolean
  revealError: string | null
  onReveal: () => void
  onEdit?: () => void
  /** Passed by PersonProfile only when can_edit, so `Add vehicle` never
   *  renders on someone else's profile. Opens edit mode, not a modal. */
  onAddVehicle?: () => void
}): JSX.Element {
  const office = [person.office_city, person.office_building].filter(Boolean).join(', ') || 'Not available'
  const revealed = emergency
    ? [emergency.emergency_name, emergency.emergency_relation, emergency.emergency_phone]
        .filter(Boolean)
        .join(', ')
    : null
  return (
    <section className="card">
      <div className="sec-head">
        <h2>Information</h2>
        {onEdit && (
          <button type="button" className="ghost" onClick={onEdit}>
            Edit my fields
          </button>
        )}
      </div>
      <div className="fields">
        <div className="field">
          <div className="k">Designation <LockIcon /></div>
          <div className="v">{person.designation ?? 'Not available'}</div>
        </div>
        <div className="field">
          <div className="k">Official email <LockIcon /></div>
          {person.company_email
            ? <CopyValue className="v" value={person.company_email} />
            : <div className="v">Not available</div>}
        </div>
        <div className="field">
          <div className="k">Office and desk <LockIcon /></div>
          <div className="v">{office}</div>
        </div>
        <div className="field">
          <div className="k">Date of joining <LockIcon /></div>
          <div className="v">{fmtDateLong(person.date_of_joining)}</div>
        </div>
      </div>
      <div className="split">
        <div className="fields">
          <div className="field editable">
            <div className="k">Personal email</div>
            {person.personal_email
              ? <CopyValue className="v" value={person.personal_email} />
              : <div className="v">Not added</div>}
          </div>
          <div className="field editable">
            <div className="k">Mobile</div>
            {person.mobile
              ? <CopyValue className="v" value={person.mobile} />
              : <div className="v">Not available</div>}
          </div>
          {/* Slack handle: stored WITHOUT '@'; the UI renders it. */}
          <div className="field editable">
            <div className="k">Slack handle</div>
            {person.slack_handle
              ? <CopyValue className="v" value={`@${person.slack_handle}`} />
              : <div className="v">Not added</div>}
          </div>
          <div className="field editable">
            <div className="k">Emergency contact</div>
            {revealed !== null ? (
              <>
                <div className="v">{revealed || 'Not provided'}</div>
                {/* C11 reveal-flow note: non-owner/non-admin reveals write an
                    access_log row server-side; can_edit marks exactly the
                    unlogged owner/admin case, so this note is always true. */}
                {!person.can_edit && <p className="selfnote">This view is logged.</p>}
              </>
            ) : person.emergency_set ? (
              <div className="v masked">
                <span aria-hidden="true">•••• ••••</span>
                <button
                  type="button"
                  className="ghost"
                  onClick={onReveal}
                  disabled={revealPending}
                  title="Viewing an emergency contact is recorded"
                >
                  {revealPending ? 'Revealing…' : 'Reveal'}
                </button>
              </div>
            ) : (
              <div className="v">Not provided</div>
            )}
            {revealError && <p className="pb-err" role="alert">{revealError}</p>}
          </div>
          {/* Vehicles (design/pack/README.md §3). Full width inside the grid. */}
          <div className="field editable vehicles">
            <div className="k">Vehicles</div>
            <p className="cap">Used to trace the owner of a vehicle parked on site</p>
            {person.vehicles.length > 0 ? (
              <div className="plates">
                {person.vehicles.map((v) => (
                  <CopyValue
                    key={v.id}
                    className="plate"
                    value={v.plate}
                    label={`Copy vehicle number ${v.plate}`}
                  >
                    {v.plate}
                    <span className="ic">{v.kind}</span>
                  </CopyValue>
                ))}
                {onAddVehicle && (
                  <button type="button" className="ghost" onClick={onAddVehicle}>Add vehicle</button>
                )}
              </div>
            ) : (
              <div className="plates">
                <span className="pb-empty">None added yet</span>
                {onAddVehicle && (
                  <button type="button" className="ghost" onClick={onAddVehicle}>Add vehicle</button>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
      <div className="legend">
        <span><i className="lk"></i>Locked, comes from the HR system</span>
        <span><i className="sf"></i>Self filled, the owner can edit</span>
      </div>
    </section>
  )
}
