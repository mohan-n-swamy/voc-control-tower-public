// Achievements rack — first card in the profile main column (spec 214).
// The API returns every grant. The pack shows 10, then "Show all".
import { useEffect, useState } from 'react'

import type { BadgeGrant } from '../../api/phonebook'
import { getBadgeAdmin } from '../../api/phonebook'
import { badgeGraphicSrc, RACK_VISIBLE_CAP } from './badgeHelpers'

export function AchievementsRack({
  badges,
}: {
  badges: BadgeGrant[]
}): JSX.Element {
  const [expanded, setExpanded] = useState(false)
  const [showAdmin, setShowAdmin] = useState(false)

  useEffect(() => {
    let stale = false
    getBadgeAdmin()
      .then((r) => {
        if (!stale) setShowAdmin(r.is_admin)
      })
      .catch(() => {
        // The request link still works; admin is a hint.
      })
    return () => {
      stale = true
    }
  }, [])
  const more = badges.length - RACK_VISIBLE_CAP
  const visible = !expanded && more > 0 ? badges.slice(0, RACK_VISIBLE_CAP) : badges

  return (
    <section className="card" id="rackCard">
      <div className="sec-head">
        <div className="rackhead">
          <span className="sec-sub">Achievements</span>
          <h2>Marks earned</h2>
        </div>
        <span className="rackacts">
          <a className="ghost" href="#phonebook/badges/request">Request a badge</a>
          {showAdmin && <a className="ghost" href="#phonebook/badges">Admin list</a>}
        </span>
      </div>
      {badges.length === 0 ? (
        <p className="rackempty">
          No marks on this profile yet.{' '}
          <a href="#phonebook/badges/request">Request a badge</a>
          {' '}for a launch, a certification, an award or an accomplishment.
        </p>
      ) : (
        <>
          <div className="pins">
            {visible.map((grant) => (
              <figure
                key={grant.grant_id}
                className="pin"
                tabIndex={0}
                aria-label={`${grant.name} stamp. ${grant.hover_text}`}
              >
                <span className="pinart">
                  <img
                    className={grant.is_tiger ? 'medal' : 'medal cut'}
                    src={badgeGraphicSrc(grant.graphic_url)}
                    alt=""
                  />
                </span>
                <figcaption>
                  {grant.is_tiger ? null : <b>{grant.name}</b>}
                  <span>{grant.period || 'Period not stated'}</span>
                </figcaption>
                <span className="pintip">{grant.hover_text}</span>
              </figure>
            ))}
          </div>
          {more > 0 && (
            <div className="rackmore">
              <button
                type="button"
                className="ghost"
                aria-expanded={expanded}
                onClick={() => setExpanded((open) => !open)}
              >
                {expanded ? 'Show fewer marks' : `Show all ${badges.length} marks`}
              </button>
            </div>
          )}
          <p className="rackfoot">
            {badges.length === 1 ? '1 mark' : `${badges.length} marks`} earned, out of the 20 this rack holds.
            {more > 0 && (
              <span>
                {expanded
                  ? ` Showing all ${badges.length}.`
                  : ` Showing the ${RACK_VISIBLE_CAP} most recent.`}
              </span>
            )}
            {' '}Hover a stamp to read the award and the period.
          </p>
        </>
      )}
    </section>
  )
}
