// Badges admin — #phonebook/badges (spec 214 / pack S3). Break-glass only.
import { useCallback, useEffect, useState } from 'react'

import type { BadgeHolder, BadgeRequestRow, BadgeType } from '../../api/phonebook'
import {
  acceptBadgeRequest,
  addBadgeHolders,
  getBadgeAdmin,
  getBadgeType,
  listBadgeRequests,
  listBadgeTypes,
  rejectBadgeRequest,
  removeBadgeGrant,
} from '../../api/phonebook'
import { badgeGraphicSrc, parseRecipientEmails } from './badgeHelpers'
import { PbSkeleton, PbStateCard } from './phonebookKit'
import { useToast } from './Toast'

export function BadgeAdmin(): JSX.Element {
  const { push } = useToast()
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [types, setTypes] = useState<BadgeType[]>([])
  const [requests, setRequests] = useState<BadgeRequestRow[]>([])
  const [selected, setSelected] = useState<number | null>(null)
  const [holders, setHolders] = useState<BadgeHolder[]>([])
  const [addEmails, setAddEmails] = useState('')
  const [addPeriod, setAddPeriod] = useState('Q1-2026')
  const [error, setError] = useState<string | null>(null)

  const reload = useCallback(async () => {
    const [catalog, queue] = await Promise.all([listBadgeTypes(), listBadgeRequests()])
    setTypes(catalog.types)
    setRequests(queue.requests)
    return catalog.types
  }, [])

  useEffect(() => {
    let stale = false
    getBadgeAdmin()
      .then(async (admin) => {
        if (stale) return
        setAllowed(admin.is_admin)
        if (!admin.is_admin) return
        const catalog = await reload()
        if (!stale && catalog[0]) setSelected(catalog[0].type_id)
      })
      .catch((e) => {
        if (!stale) setError(e instanceof Error ? e.message : String(e))
      })
    return () => {
      stale = true
    }
  }, [reload])

  useEffect(() => {
    if (selected == null) return
    let stale = false
    getBadgeType(selected)
      .then((r) => {
        if (!stale) setHolders(r.holders)
      })
      .catch((e) => {
        if (!stale) push(e instanceof Error ? e.message : String(e))
      })
    return () => {
      stale = true
    }
  }, [selected, push])

  if (error) return <PbStateCard title="Could not open badge admin" body={error} role="alert" />
  if (allowed === null) return <PbSkeleton label="Checking badge admin access" />
  if (!allowed) {
    return (
      <PbStateCard
        title="Badge admin only"
        body="Only the badge admin can accept requests or add emails. Request a badge from the form instead."
      />
    )
  }

  const current = types.find((t) => t.type_id === selected) ?? null
  const parsed = parseRecipientEmails(addEmails)

  async function onAccept(id: number) {
    try {
      const result = await acceptBadgeRequest(id)
      push(
        result.unresolved.length
          ? `Accepted. ${result.granted} granted, ${result.unresolved.length} unresolved.`
          : `Accepted. ${result.granted} granted.`,
      )
      const catalog = await reload()
      setSelected(result.type_id || catalog[0]?.type_id || null)
    } catch (e) {
      push(e instanceof Error ? e.message : String(e))
    }
  }

  async function onReject(id: number) {
    try {
      await rejectBadgeRequest(id)
      push('Rejected. Nothing was granted.')
      await reload()
    } catch (e) {
      push(e instanceof Error ? e.message : String(e))
    }
  }

  async function onRemove(grantId: number, email: string) {
    try {
      await removeBadgeGrant(grantId)
      push(`Removed ${email} from this badge`)
      if (selected != null) {
        const r = await getBadgeType(selected)
        setHolders(r.holders)
        await reload()
      }
    } catch (e) {
      push(e instanceof Error ? e.message : String(e))
    }
  }

  async function onAdd() {
    if (selected == null || !parsed.good.length) {
      push('Add at least one NorthstarOps email')
      return
    }
    try {
      const result = await addBadgeHolders(selected, {
        recipients_csv: parsed.good.join(', '),
        period: addPeriod,
      })
      const bits = [`Added ${result.granted}`]
      if (result.unresolved.length) bits.push(`${result.unresolved.length} unresolved`)
      if (result.invalid.length) bits.push(`${result.invalid.length} not an NorthstarOps email`)
      push(bits.join(', '))
      setAddEmails('')
      const r = await getBadgeType(selected)
      setHolders(r.holders)
      await reload()
    } catch (e) {
      push(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="wrap">
      <div className="page">
        <p className="adminnote">
          <span className="who">Signed in as badge admin</span>
          <span>Only the badge admin sees this page. Everyone else sees the marks after you accept them.</span>
        </p>
        <section className="card">
          <div className="sec-head">
            <div className="rackhead">
              <span className="sec-sub">Admin</span>
              <h2>Badges</h2>
            </div>
            <a className="ghost" href="#phonebook/badges/request">Request form</a>
          </div>
          <p className="lead">
            Requests wait here until you decide. Pick a badge on the left to see everyone who holds it, then add people one email or several at a time, or remove them.
          </p>
          <div className="pendwrap">
            {requests.length === 0 ? (
              <p className="pendnone">No requests waiting. New requests land here.</p>
            ) : requests.map((req) => (
              <div className="pend" key={req.request_id}>
                <span className="pl">
                  <b>{req.name} for {req.recipients.join(', ')}</b>
                  <span>
                    {req.family} · {req.requester_email} · period {req.period || 'not stated'}
                  </span>
                  {req.unresolved.length > 0 && (
                    <span>Will not resolve: {req.unresolved.join(', ')}</span>
                  )}
                </span>
                <span className="pa">
                  <button type="button" className="ghost yes" onClick={() => void onAccept(req.request_id)}>Accept</button>
                  <button type="button" className="ghost no" onClick={() => void onReject(req.request_id)}>Reject</button>
                </span>
              </div>
            ))}
          </div>
          <div className="adm">
            <div className="tlist">
              {types.map((t) => (
                <button
                  key={t.type_id}
                  type="button"
                  className={`tbtn${t.type_id === selected ? ' on' : ''}`}
                  onClick={() => setSelected(t.type_id)}
                >
                  <span className="mini">
                    <img className="medal" src={badgeGraphicSrc(t.graphic_url)} alt="" />
                  </span>
                  <span className="tt">
                    <b>{t.name}</b>
                    <span>{t.family}</span>
                  </span>
                  <span className="n">{t.holder_people}</span>
                </button>
              ))}
            </div>
            <div className="panel">
              {current && (
                <>
                  <div className="prev">
                    <span className="pinart">
                      <img className="medal" src={badgeGraphicSrc(current.graphic_url)} alt="" />
                    </span>
                    <span className="pt">
                      <b>{current.name}</b>
                      <span>{current.family} · {current.hover_template}</span>
                      <span>
                        {current.holder_people === 1 ? '1 person holds' : `${current.holder_people} people hold`} this badge live
                        {current.holder_grants !== current.holder_people ? `, across ${current.holder_grants} grants` : ''}.
                      </span>
                    </span>
                  </div>
                  <div className="hold">
                    {holders.length === 0 ? (
                      <p className="holdnone">No one holds this badge yet. Add the first email below.</p>
                    ) : holders.map((h) => (
                      <div className="hrow" key={h.grant_id}>
                        <span className="em">{h.full_name} {h.employee_email}</span>
                        <span className="pd">{h.period || 'Period not stated'}</span>
                        <button type="button" className="ghost" onClick={() => void onRemove(h.grant_id, h.employee_email)}>
                          Remove
                        </button>
                      </div>
                    ))}
                  </div>
                  <div className="frm add-holders">
                    <span className="k">Add holders</span>
                    <div className="addrow">
                      <textarea
                        rows={2}
                        value={addEmails}
                        onChange={(e) => setAddEmails(e.target.value)}
                        placeholder="name@ops.example.org, other@ops.example.org"
                        aria-label="Emails to add, separated by commas"
                      />
                      <input
                        type="text"
                        value={addPeriod}
                        onChange={(e) => setAddPeriod(e.target.value)}
                        placeholder="Q1-2026"
                        aria-label="Period"
                      />
                      <button type="button" className="ghost primary" onClick={() => void onAdd()}>
                        Add to this badge
                      </button>
                    </div>
                    <div className="rcp">
                      {parsed.good.map((em) => <span key={em} className="tagx ok">{em}<em>ready</em></span>)}
                      {parsed.bad.map((em) => <span key={em} className="tagx bad">{em}<em>not an NorthstarOps email</em></span>)}
                    </div>
                    <span className="fact-line">
                      One email or several separated by commas, all with the same period. Adding here grants the badge at once, with no request step.
                    </span>
                  </div>
                </>
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}
