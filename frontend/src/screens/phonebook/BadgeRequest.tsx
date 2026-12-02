// Request a badge — #phonebook/badges/request (spec 214 / pack S2).
import { type FormEvent, useEffect, useState } from 'react'

import type { BadgeFamily, BadgeType } from '../../api/phonebook'
import { getBadgeAdmin, listBadgeTypes, submitBadgeRequest } from '../../api/phonebook'
import { BADGE_FAMILIES, badgeGraphicSrc, fileToBase64, parseRecipientEmails } from './badgeHelpers'
import { PbSkeleton, PbStateCard } from './phonebookKit'
import { useToast } from './Toast'

const MAX_GRAPHIC = 2 * 1024 * 1024

export function BadgeRequest(): JSX.Element {
  const { push } = useToast()
  const [types, setTypes] = useState<BadgeType[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mode, setMode] = useState<'existing' | 'new'>('existing')
  const [typeId, setTypeId] = useState<number | null>(null)
  const [name, setName] = useState('')
  const [family, setFamily] = useState<BadgeFamily>('award')
  const [hover, setHover] = useState('')
  const [period, setPeriod] = useState('Q1-2026')
  const [emails, setEmails] = useState('')
  const [graphic, setGraphic] = useState<{ data: string; type: 'image/jpeg' | 'image/png'; preview: string } | null>(null)
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState<{ count: number; admin: string; name: string } | null>(null)
  const [adminHref, setAdminHref] = useState(false)

  useEffect(() => {
    let stale = false
    Promise.all([listBadgeTypes(), getBadgeAdmin()])
      .then(([catalog, admin]) => {
        if (stale) return
        setTypes(catalog.types)
        if (catalog.types[0]) setTypeId(catalog.types[0].type_id)
        setAdminHref(admin.is_admin)
      })
      .catch((e) => {
        if (!stale) setError(e instanceof Error ? e.message : String(e))
      })
    return () => {
      stale = true
    }
  }, [])

  const selected = types?.find((t) => t.type_id === typeId) ?? null
  const parsed = parseRecipientEmails(emails)

  async function onFile(file: File | undefined) {
    if (!file) return
    if (file.size > MAX_GRAPHIC) {
      push('That file is over 2 MB. Please resize it.')
      return
    }
    const type = file.type === 'image/png' ? 'image/png' : file.type === 'image/jpeg' ? 'image/jpeg' : null
    if (!type) {
      push('Use a PNG or JPEG.')
      return
    }
    const data = await fileToBase64(file)
    setGraphic({ data, type, preview: URL.createObjectURL(file) })
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault()
    if (!parsed.good.length || parsed.bad.length) {
      push('Add at least one NorthstarOps email and fix any that are not.')
      return
    }
    setSending(true)
    try {
      const body = mode === 'existing'
        ? {
            existing_type_id: typeId,
            recipients_csv: parsed.good.join(', '),
            period,
          }
        : {
            proposed_name: name.trim(),
            proposed_family: family,
            proposed_hover_template: hover.trim(),
            graphic_data: graphic?.data,
            graphic_content_type: graphic?.type,
            recipients_csv: parsed.good.join(', '),
            period,
          }
      const result = await submitBadgeRequest(body)
      const label = mode === 'existing' ? (selected?.name || 'the badge') : name.trim()
      setSent({ count: result.recipients.length, admin: result.admin_email, name: label })
      push(`${result.recipients.length === 1 ? '1 grant' : `${result.recipients.length} grants`} sent to ${result.admin_email}`)
    } catch (e) {
      push(e instanceof Error ? e.message : String(e))
    } finally {
      setSending(false)
    }
  }

  if (error) return <PbStateCard title="Could not open the request form" body={error} role="alert" />
  if (!types) return <PbSkeleton label="Loading badge types" />

  const grouped = BADGE_FAMILIES.map((fam) => ({
    fam,
    list: types.filter((t) => t.family === fam),
  })).filter((g) => g.list.length)

  return (
    <div className="wrap">
      <div className="page">
        <p className="crumbline">
          <a href="#phonebook">Back to the profile</a>
          <span className="sep">/</span>
          <span>Request a badge</span>
        </p>
        <section className="card">
          <div className="sec-head">
            <div className="rackhead">
              <span className="sec-sub">Badge request</span>
              <h2>Request a badge</h2>
            </div>
            {adminHref && <a className="ghost" href="#phonebook/badges">Admin list</a>}
          </div>
          <p className="lead">
            Pick a badge that already exists, or describe a new one. Every request goes to the badge admin for review. A badge shows on a profile only after it is accepted.
          </p>
          <form className="frm" onSubmit={onSubmit} noValidate>
            <div className="frow">
              <span className="k">Badge</span>
              <div className="seg">
                <label>
                  <input type="radio" name="mode" checked={mode === 'existing'} onChange={() => setMode('existing')} />
                  Existing type
                </label>
                <label>
                  <input type="radio" name="mode" checked={mode === 'new'} onChange={() => setMode('new')} />
                  New type
                </label>
              </div>
            </div>

            {mode === 'existing' ? (
              <div className="fset">
                <span className="sub">Existing type</span>
                <label className="frow">
                  <span className="k">Choose the badge</span>
                  <select
                    aria-label="Choose the badge"
                    value={typeId ?? ''}
                    onChange={(e) => setTypeId(Number(e.target.value))}
                  >
                    {grouped.map((g) => (
                      <optgroup key={g.fam} label={g.fam}>
                        {g.list.map((t) => (
                          <option key={t.type_id} value={t.type_id}>{t.name}</option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
                {selected && (
                  <div className="prev">
                    <span className="pinart">
                      <img className="medal" src={badgeGraphicSrc(selected.graphic_url)} alt="" />
                    </span>
                    <span className="pt">
                      <b>{selected.name}</b>
                      <span>{selected.family} · {selected.hover_template.replace('{period}', period || 'a period')}</span>
                      <span>
                        {selected.holder_people === 1 ? '1 person holds' : `${selected.holder_people} people hold`} this badge today
                        {selected.holder_grants !== selected.holder_people ? `, across ${selected.holder_grants} grants` : ''}.
                      </span>
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <div className="fset">
                <span className="sub">New type</span>
                <div className="two">
                  <label className="frow">
                    <span className="k">Badge name</span>
                    <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Central Lab Launch, ISO Assessor" />
                  </label>
                  <label className="frow">
                    <span className="k">Family</span>
                    <select aria-label="Family" value={family} onChange={(e) => setFamily(e.target.value as BadgeFamily)}>
                      {BADGE_FAMILIES.map((f) => <option key={f} value={f}>{f}</option>)}
                    </select>
                  </label>
                </div>
                <label className="frow">
                  <span className="k">Hover sentence</span>
                  <input value={hover} onChange={(e) => setHover(e.target.value)} placeholder="Awarded Speak Your Mind Award" />
                  <span className="hint">This is what a colleague reads when they hover the stamp. The period is added after it, so it reads: Awarded Speak Your Mind Award for Q1-2026.</span>
                </label>
                <div className="frow">
                  <span className="k">Graphic</span>
                  <div className="upload">
                    <label className="drop">
                      <span className="ring" style={graphic ? { backgroundImage: `url(${graphic.preview})` } : undefined}>
                        {graphic ? '' : 'Drop or pick'}
                      </span>
                      <input
                        type="file"
                        accept="image/png,image/jpeg"
                        aria-label="Badge graphic file"
                        onChange={(e) => void onFile(e.target.files?.[0])}
                      />
                    </label>
                    <div className="spec">
                      <span className="st">Graphic spec</span>
                      <ul>
                        <li>Square 512 by 512 px.</li>
                        <li>PNG preferred or JPEG.</li>
                        <li>2 MB or smaller.</li>
                        <li>Cropped to a circle.</li>
                      </ul>
                    </div>
                  </div>
                  <span className="hint">The five MERIT values, Transparent, Innovative, Genuine, Efficient and Rigorous, use the tiger stamp and need no upload.</span>
                </div>
              </div>
            )}

            <label className="frow period">
              <span className="k">Period</span>
              <input value={period} onChange={(e) => setPeriod(e.target.value)} placeholder="Q1-2026" />
              <span className="hint">A quarter like Q1-2026, or a year like 2026.</span>
            </label>

            <div className="frow">
              <span className="k">Recipients</span>
              <textarea
                value={emails}
                onChange={(e) => setEmails(e.target.value)}
                placeholder="staff1@ops.example.org, staff20@ops.example.org"
                aria-label="Recipient emails, comma separated"
              />
              <span className="hint">NorthstarOps emails only, separated by commas. One grant is one badge plus one email, so three recipients make three grants.</span>
              <div className="rcp">
                {[...parsed.good, ...parsed.bad].map((em) => (
                  <span key={em} className={`tagx ${DOMAIN_OK(em) ? 'ok' : 'bad'}`}>
                    {em}<em>{DOMAIN_OK(em) ? 'ready' : 'not an NorthstarOps email'}</em>
                  </span>
                ))}
              </div>
              <span className="tally">
                {parsed.good.length || parsed.bad.length
                  ? `${parsed.good.length} ${parsed.good.length === 1 ? 'recipient' : 'recipients'} ready, ${parsed.good.length} ${parsed.good.length === 1 ? 'grant' : 'grants'} to create${parsed.bad.length ? `, ${parsed.bad.length} to fix` : ''}`
                  : ''}
              </span>
            </div>

            <div className="frow">
              <div className="seg">
                <button className="ghost primary big" type="submit" disabled={sending}>
                  {sending ? 'Sending…' : 'Send to Mohan for review'}
                </button>
              </div>
              <span className="fact-line">Nothing appears on a profile until Mohan accepts the request on the admin list.</span>
            </div>
          </form>
        </section>

        {sent && (
          <section className="card">
            <div className="sec-head">
              <div className="rackhead">
                <span className="sec-sub">Sent</span>
                <h2>Waiting with Mohan</h2>
              </div>
            </div>
            <div className="frm">
              <div className="receipt">
                <span className="rt">
                  {sent.count === 1 ? '1 grant sent' : `${sent.count} grants sent`} for review
                </span>
                <span className="fact-line">
                  {sent.name} was sent to {sent.admin}. Each grant is accepted or rejected on its own. Nothing shows on a profile until then.
                </span>
              </div>
            </div>
          </section>
        )}
      </div>
    </div>
  )
}

function DOMAIN_OK(email: string): boolean {
  return /^[a-z0-9._%+-]+@ops\.example\.org$/i.test(email)
}
