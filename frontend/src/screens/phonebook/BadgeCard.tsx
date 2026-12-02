// BadgeCard.tsx - the S1 ID-badge card (left rail).
//
// The badge is the page's governing metaphor: a physical ID badge on a lanyard.
// design/pack/README.md §1 fixes the element order as band, top row, photo,
// name, designation, site chip, club chip, dashed perforation, contact rows,
// footer strip. The lanyard slot and the diagonal sheen are ::before / ::after
// on `.badge` (C10), so they are not elements here.
//
// Photo falls back to initials; both brand logos render and CSS shows the
// theme-correct one.
import type { PersonComposite } from '../../api/phonebook'
import { CopyValue } from './CopyValue'
import { brandAsset, clubChip, initialsOf, tierOf } from './phonebookHelpers'

export function BadgeCard({
  person,
  onEditPhoto,
}: {
  person: PersonComposite
  onEditPhoto?: () => void
}): JSX.Element {
  // ONE class on the root drives border, band, body tint, perforation, footer
  // and chip. That cascade is why the tier is a class and not five props
  // (architecture.md §1 design-it-twice).
  const tier = tierOf(person.years_at_org)
  const chip = clubChip(person.years_at_org)
  return (
    <div className={`badge ${tier}`}>
      <div className="band"></div>
      <div className="top">
        <span>
          <img className="logo-c" src={brandAsset('logo-horizontal-color.png')} alt="Northstar Operations" />
          <img className="logo-w" src={brandAsset('logo-horizontal-white.png')} alt="Northstar Operations" />
        </span>
        <span className="eid">EMP {person.darwinbox_employee_id}</span>
      </div>
      <div className="photo">
        {person.photo_url ? (
          <img src={person.photo_url} alt={`Photo of ${person.full_name}`} />
        ) : (
          <span className="pin" aria-hidden="true">{initialsOf(person.full_name)}</span>
        )}
      </div>
      {onEditPhoto && (
        <button type="button" className="ghost photo-edit" onClick={onEditPhoto}>
          Change photo
        </button>
      )}
      <div className="who">
        <h1>{person.full_name}</h1>
        {person.designation && <p>{person.designation}</p>}
        {person.office_city && <span className="site">{person.office_city}</span>}
        {/* Absent, not empty, when there is no joining date: clubChip returns
            null precisely so the element can be omitted. */}
        {chip && <span className="club">{chip}</span>}
      </div>
      {/* The dashed perforation. Decorative, so it is hidden from the a11y tree. */}
      <div className="perf" aria-hidden="true"></div>
      <div className="contact">
        <div>
          <span>Mobile</span>
          {person.mobile
            ? <CopyValue value={person.mobile} label={`Copy mobile ${person.mobile}`} />
            : <b>Not available</b>}
        </div>
        <div>
          <span>Email</span>
          {person.company_email
            ? <CopyValue value={person.company_email} label={`Copy email ${person.company_email}`} />
            : <b>Not available</b>}
        </div>
        <div>
          <span>Slack</span>
          {person.slack_handle
            ? <CopyValue value={`@${person.slack_handle}`} label={`Copy Slack @${person.slack_handle}`} />
            : <b>Not added</b>}
        </div>
      </div>
      <div className="foot">ISO 15189 CERTIFIED | QUALITY DIAGNOSTICS</div>
    </div>
  )
}
