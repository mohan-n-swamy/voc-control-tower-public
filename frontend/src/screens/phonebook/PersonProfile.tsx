// PersonProfile.tsx - S1 profile layout shell (rail + main). Owns the
// composite fetch, the loading/not-found/error states, the audited
// emergency-reveal state and the page-level edit-mode flag. Section
// components are presentational.
import { useCallback, useEffect, useState } from 'react'

import { getPerson, revealEmergency } from '../../api/phonebook'
import type { PersonComposite } from '../../api/phonebook'
import { AchievementsRack } from './AchievementsRack'
import { BadgeCard } from './BadgeCard'
import { PersonalCard } from './PersonalCard'
import { InfoCard } from './InfoCard'
import { WorkHistory } from './WorkHistory'
import { Education } from './Education'
import { ReportingLine } from './ReportingLine'
import { PbSkeleton, PbStateCard } from './phonebookKit'
import { isApiNotFound } from './phonebookHelpers'
import type { EmergencyInfo } from './phonebookHelpers'
import { EditMode } from './EditMode'
import { PhotoUploadModal } from './PhotoUpload'

type ProfileState =
  | { status: 'loading' }
  | { status: 'ready'; person: PersonComposite }
  | { status: 'not_found' }
  | { status: 'error'; message: string }

/** True when a clicked in-page link would take the reader off the profile that
 *  is currently open in edit mode. Links back to the same profile (the crumb,
 *  the person's own pill in the reporting line) must never prompt.
 *
 *  Takes the HANDLE as well as the id since specs/213b: the canonical href is
 *  now #phonebook/alex.r, so comparing only against #phonebook/391 would treat
 *  a self-link as a departure and prompt "discard your changes?" for a click
 *  that goes nowhere. Both forms address the same person and both must count
 *  as staying. */
// eslint-disable-next-line react-refresh/only-export-components -- pure navigation guard colocated with its component and directly tested
export function leavesProfile(
  href: string | null,
  personId: number,
  handle?: string | null,
): boolean {
  if (!href || !href.startsWith('#')) return false
  if (href === `#phonebook/${personId}`) return false
  const h = (handle ?? '').replace(/@+$/, '').trim()
  if (h && href === `#phonebook/${encodeURIComponent(h)}`) return false
  return true
}

export function PersonProfile({ personId }: { personId: number }): JSX.Element {
  const [state, setState] = useState<ProfileState>({ status: 'loading' })
  const [retryToken, setRetryToken] = useState(0)

  const [emergency, setEmergency] = useState<EmergencyInfo | null>(null)
  const [revealPending, setRevealPending] = useState(false)
  const [revealError, setRevealError] = useState<string | null>(null)

  // Page-level edit mode (specs/213 C19): ONE boolean for the whole page,
  // replacing the four modal discriminants. The photo stays its own modal,
  // because it is a file picker, not a field.
  const [editing, setEditing] = useState(false)
  const [photoOpen, setPhotoOpen] = useState(false)

  useEffect(() => {
    let stale = false
    setState({ status: 'loading' })
    // Revealed emergency data must never leak across profiles.
    setEmergency(null)
    setRevealPending(false)
    setRevealError(null)
    // Leaving edit mode on navigation is contractual, not incidental: the pack
    // says "Navigating away leaves edit mode", and a draft that survived a
    // person change would save one colleague's typing onto another's profile
    // (specs/213 risks.md R22). EditMode is unmounted here, so its draft dies
    // with it, which is why the draft lives in EditMode and not in this file.
    setEditing(false)
    setPhotoOpen(false)
    getPerson(personId)
      .then((person) => {
        if (!stale) setState({ status: 'ready', person })
      })
      .catch((e) => {
        if (stale) return
        const message = e instanceof Error ? e.message : String(e)
        setState(isApiNotFound(message) ? { status: 'not_found' } : { status: 'error', message })
      })
    return () => {
      stale = true
    }
  }, [personId, retryToken])

  // Unsaved-changes guard. The topbar search, the logo and "Back to VoC" all
  // stay live while edit mode is open (they sit outside `body` in
  // PhoneBookApp), and every one of them changes the hash. A hash change
  // remounts this screen, which unmounts EditMode and takes the draft with it,
  // so leaving must be a decision rather than an accident. Capture phase is
  // required: PersonSearch's own onClick closes its dropdown, so the confirm
  // has to run first. Gated on `editing` because the draft lives inside
  // EditMode and this file cannot see whether it is dirty; confirming while
  // edit mode is open is the honest, cheap version of that guard.
  // The composite carries the handle; a self-link uses it (specs/213b).
  const selfHandle = state.status === 'ready' ? state.person.handle : null

  useEffect(() => {
    if (!editing) return
    const message = 'Leave edit mode? Changes you have not saved will be lost.'
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    const onClick = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null
      const anchor = target?.closest?.('a[href^="#"]') as HTMLAnchorElement | null
      if (!anchor) return
      if (!leavesProfile(anchor.getAttribute('href'), personId, selfHandle)) return
      if (window.confirm(message)) return
      event.preventDefault()
      event.stopPropagation()
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    document.addEventListener('click', onClick, true)
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload)
      document.removeEventListener('click', onClick, true)
    }
  }, [editing, personId, selfHandle])

  const onReveal = useCallback(() => {
    setRevealPending(true)
    setRevealError(null)
    revealEmergency(personId)
      .then((info) => {
        setEmergency(info)
        setRevealPending(false)
      })
      .catch((e) => {
        setRevealError(e instanceof Error ? e.message : String(e))
        setRevealPending(false)
      })
  }, [personId])

  if (state.status === 'loading') return <PbSkeleton label="Loading profile" />
  if (state.status === 'not_found') {
    return (
      <PbStateCard
        title="Profile not found"
        body="This person is not in the Phone Book. The link may be stale, or they may have left NorthstarOps."
      />
    )
  }
  if (state.status === 'error') {
    return (
      <PbStateCard
        title="Could not load this profile"
        body={state.message}
        retry={() => setRetryToken((t) => t + 1)}
        role="alert"
      />
    )
  }

  const person = state.person

  // Edit mode replaces the read view rather than sitting beside it, so no
  // field is ever in the DOM twice.
  if (editing) {
    return (
      <EditMode
        person={person}
        onSaved={() => {
          setEditing(false)
          setRetryToken((t) => t + 1)
        }}
        onCancel={() => setEditing(false)}
      />
    )
  }

  const openEdit = person.can_edit ? () => setEditing(true) : undefined

  return (
    <div className="wrap grid">
      <aside className="rail">
        <BadgeCard
          person={person}
          onEditPhoto={person.can_edit ? () => setPhotoOpen(true) : undefined}
        />
        <PersonalCard person={person} onEdit={openEdit} />
      </aside>
      <main className="main">
        {person.can_edit && (
          <div className="viewnote">
            <button type="button" className="ghost" onClick={() => setEditing(true)}>
              Edit my profile
            </button>
          </div>
        )}
        <AchievementsRack badges={person.badges} />
        <InfoCard
          person={person}
          emergency={emergency}
          revealPending={revealPending}
          revealError={revealError}
          onReveal={onReveal}
          onEdit={openEdit}
          onAddVehicle={openEdit}
        />
        <ReportingLine personId={person.person_id} />
        {/* Deviation D4 (specs/213 prd.md) drops the pack's trivia section
            that sat between the reporting line and work history: its numbers
            were sample data, and inventing live ones was the only alternative.
            The layout closes over the gap here. No placeholder, no empty
            section, no commented-out block. */}
        <WorkHistory items={person.work_history} onAdd={openEdit} />
        <Education items={person.education} onAdd={openEdit} />
        <details className="defs">
          <summary>Definitions and notes</summary>
          <div className="body">
            <p><b>Locked fields.</b> Designation, official email, office city and date of joining are read from the HR system (Darwinbox). Raise a ticket with People Ops to correct them.</p>
            <p><b>Self filled fields.</b> Personal email, mobile, Slack handle, emergency contact, interests, vehicles, office building and floor, work history and education are entered by the employee and visible to everyone at NorthstarOps.</p>
            <p><b>Handle.</b> The short form ending in @ is the official email prefix.</p>
            <p><b>Emergency contact.</b> Hidden by default. Revealing it is recorded, showing who viewed it and when.</p>
            <p><b>Reporting line.</b> Peers are everyone reporting to the same manager. Reports are direct reports only.</p>
            <p><b>Vehicles.</b> Number plates you add yourself, so a colleague can find the owner of a car parked on site. Optional, and visible to everyone at NorthstarOps.</p>
            <p><b>Slack handle.</b> Your Slack name, entered by you. Used for search as well as display.</p>
            <p><b>Copying.</b> Clicking any value with a copy tag puts it on your clipboard.</p>
            <p><b>Achievements.</b> Marks for awards, launches, certifications and accomplishments. Hover a stamp to read the award and the period. Request a badge from the rack. Nothing shows until the badge admin accepts it.</p>
          </div>
        </details>
        {photoOpen && (
          <PhotoUploadModal
            person={person}
            onClose={(changed: boolean) => {
              setPhotoOpen(false)
              if (changed) setRetryToken((t) => t + 1)
            }}
          />
        )}
      </main>
    </div>
  )
}
