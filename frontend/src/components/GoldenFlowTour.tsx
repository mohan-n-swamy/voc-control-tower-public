// polish-exempt: Static guided tour has no loading, empty, or data-error state.
/**
 * GoldenFlowTour — in-product guided wizard (coach-mark tour) for the Golden Flow screen.
 *
 * Implemented from the auteur design pack `designs/golden-flow-wizard/Golden Flow Tour.html`
 * (spotlight = box-shadow cutout, 360px coach card, orange step dots, esc/arrow keys,
 * "?" replay button lives in GoldenFlow's toolbar). 7 steps: welcome → KPI → collection
 * pills → flow → click-a-break drilldown + exact-case CSV → trend → exports.
 *
 * First-run: auto-opens when localStorage lacks GF_TOUR_KEY. Any dismissal persists the
 * key unless the final-step "Do not show this again" box is UNCHECKED (then it re-offers
 * next visit). The parent re-opens it via the `openSignal` counter prop.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export const GF_TOUR_KEY = 'gf_tour_seen_v1'

export type TourTargets = {
  kpi: React.RefObject<HTMLElement | null>
  pills: React.RefObject<HTMLElement | null>
  flow: React.RefObject<HTMLElement | null>
  trend: React.RefObject<HTMLElement | null>
  exports: React.RefObject<HTMLElement | null>
}

type Step = {
  target: keyof TourTargets | null // null = centered welcome modal
  place: 'top' | 'bottom'
  title: string
  body: string
  pri?: string
  dna?: boolean // "do not show again" checkbox on this step
}

const STEPS: Step[] = [
  {
    target: null, place: 'bottom', title: 'Welcome to Golden Flow', pri: 'Start tour',
    body: 'One order is GOLDEN when it fires zero of 8 defect signals across its whole journey. This tour takes 60 seconds.',
  },
  {
    target: 'kpi', place: 'bottom', title: 'Read the headline first',
    body: 'The big number is the share of orders in the period that stayed golden. Next to it, the WoW delta compares it with the prior week. The provisional badge means the period is still settling, roughly 7 days, so treat the delta as directional.',
  },
  {
    target: 'pills', place: 'bottom', title: 'Collection filter is page-wide',
    body: 'Default is At-Home because G3 arrival-late only has meaning for at-home collection. ServiceHub, In-Clinic and Camps dilute it. Toggle several pills together and counts are summed, percentages recomputed across the page.',
  },
  {
    target: 'flow', place: 'top', title: 'Where orders drain',
    body: 'Every non-golden order drains at the first stage where a defect fired, so an order is counted once. The orange ribbon that survives to the right edge is your golden share.',
  },
  {
    target: 'flow', place: 'top', title: 'Click a break, get the exact cases',
    body: 'Click any defect label in the diagram to open its failed-case drilldown right below. The panel lists the exact orders behind that break, and "Download this signal (CSV)" exports precisely that slice for investigation.',
  },
  {
    target: 'trend', place: 'top', title: 'Composition over time',
    body: 'Bands show each defect as a share of non-golden orders, per week or per month. Dashed bars are provisional periods and will move as data settles.',
  },
  {
    target: 'exports', place: 'bottom', title: 'Take it with you', pri: 'Done', dna: true,
    body: 'CSV of all failed cases for the period, or the whole page as a PNG on one A4 sheet or full length. Every panel also has its own PNG button: a tight image with its period and scope, ready for Slack and decks.',
  },
]

const CARD_W = 360
const PAD = 8
const GAP = 18

const TOUR_CSS = `
.gft-veil{position:fixed;inset:0;z-index:1000}
.gft-dim{position:absolute;inset:0;background:rgba(51,51,51,.55);opacity:0;transition:opacity .2s}
.gft-dim.on{opacity:1}
.gft-spot{position:fixed;border-radius:10px;box-shadow:0 0 0 9999px rgba(51,51,51,.55),0 0 0 2px #F7941D inset;transition:top .28s cubic-bezier(.4,0,.2,1),left .28s cubic-bezier(.4,0,.2,1),width .28s,height .28s;pointer-events:none}
.gft-coach{position:fixed;width:${CARD_W}px;background:#fff;border:1px solid var(--brand-border,#E7E4DF);border-radius:10px;box-shadow:0 18px 40px rgba(51,51,51,.22);padding:20px 20px 14px;font:400 13px/1.62 var(--font)}
.gft-coach:focus-visible{outline:2px solid #F7941D;outline-offset:3px}
.gft-coach.gft-mid{left:50%;top:50%;transform:translate(-50%,-50%);width:420px}
.gft-arrow{position:fixed;width:12px;height:12px;background:#fff;border-left:1px solid var(--brand-border,#E7E4DF);border-top:1px solid var(--brand-border,#E7E4DF)}
.gft-skip{position:absolute;top:14px;right:16px;font:600 11px/1 var(--font);color:#a5a4a2;background:none;border:0;cursor:pointer}
.gft-skip:hover{color:#616262;text-decoration:underline}
.gft-stepno{font:600 10px/1 var(--font);letter-spacing:.12em;color:#F7941D;text-transform:uppercase;margin-bottom:7px}
.gft-coach h4{margin:0 0 8px;font:700 16px/1.3 var(--font);color:#333;padding-right:60px}
.gft-coach p{margin:0;font-size:13px;color:#616262}
.gft-foot{display:flex;align-items:center;gap:12px;margin-top:18px;padding-top:13px;border-top:1px solid #F0EDE8}
.gft-dots{display:flex;gap:5px;margin-right:auto}
.gft-dots i{width:6px;height:6px;border-radius:50%;background:#E0DCD5;display:block;transition:width .2s}
.gft-dots i.on{background:#F7941D;width:16px;border-radius:3px}
.gft-btn{font:600 12px/1 var(--font);border-radius:7px;padding:10px 16px;cursor:pointer;border:1px solid transparent}
.gft-btn.pri{background:#F7941D;color:#fff}
.gft-btn.pri:hover{background:#e5860f}
.gft-btn.sec{background:#fff;border-color:var(--brand-border,#E7E4DF);color:#616262}
.gft-btn.sec:hover{border-color:#C9C5BE}
.gft-btn:focus-visible{outline:2px solid #333;outline-offset:2px}
.gft-esc{margin-top:10px;font:600 10px/1 var(--font);letter-spacing:.06em;color:#b4b2af;text-transform:uppercase}
.gft-dna{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:12px;color:#7d7c7a}
.gft-dna input{accent-color:#F7941D;width:14px;height:14px}
.gft-wel{display:flex;align-items:center;gap:12px;margin-bottom:14px}
`

export function GoldenFlowTour({ targets, openSignal }: {
  targets: TourTargets
  /** Increment to (re)open the tour — the "?" replay button bumps this counter. */
  openSignal: number
}) {
  const [open, setOpen] = useState(false)
  const [step, setStep] = useState(0)
  const [dontShowAgain, setDontShowAgain] = useState(true)
  const [box, setBox] = useState<{ x: number; y: number; w: number; h: number } | null>(null)
  const coachRef = useRef<HTMLDivElement>(null)
  const [coachPos, setCoachPos] = useState<{ x: number; y: number; ax: number; below: boolean; inside?: boolean } | null>(null)

  // First run: auto-open once per browser (unless previously dismissed for good).
  useEffect(() => {
    try {
      if (!localStorage.getItem(GF_TOUR_KEY)) { setStep(0); setOpen(true) }
    } catch { /* private mode — never auto-open */ }
  }, [])
  // Replay button.
  useEffect(() => {
    if (openSignal > 0) { setStep(0); setOpen(true) }
  }, [openSignal])

  const close = (persist: boolean) => {
    setOpen(false)
    if (persist) {
      try { localStorage.setItem(GF_TOUR_KEY, '1') } catch { /* private mode */ }
    }
  }

  const s = STEPS[step]

  // Position spotlight + coach. Re-runs on step change, scroll and resize; the
  // target is scrolled into view first so below-the-fold cards get spotlit.
  useLayoutEffect(() => {
    if (!open) return
    if (!s.target) { setBox(null); setCoachPos(null); return }
    const node = s.target ? targets[s.target].current : null
    if (!node) { setBox(null); setCoachPos(null); return }
    // Tall cards (flow, trend) exceed the viewport: scroll their TOP into view and
    // spotlight only the visible portion, otherwise the cutout runs off-screen and
    // the coach card gets clamped somewhere unrelated (bug: "tour points to wrong
    // places", Mohan 2026-07-31).
    // Instant scroll, not smooth: the focus() call below (and any user input) cancels an
    // in-flight smooth scroll, leaving the spotlight measured against a half-scrolled page
    // (bug: exports step spotlit the flow card, 2026-07-31).
    const tall = node.getBoundingClientRect().height > window.innerHeight - 160
    // scroll-margin keeps the target clear of the sticky nav — without it, 'nearest'
    // considers a target hidden UNDER the nav as already in view and never scrolls
    // (bug: exports step kept the previous step's spotlight, 2026-07-31).
    const prevMargin = node.style.scrollMarginTop
    node.style.scrollMarginTop = '96px'
    node.scrollIntoView({ behavior: 'auto', block: tall ? 'start' : s.place === 'top' ? 'center' : 'nearest' })
    node.style.scrollMarginTop = prevMargin
    let raf = 0
    const position = () => {
      const r = node.getBoundingClientRect()
      // Clamp the spotlight to the on-screen part of the target (8px viewport margin).
      const x0 = Math.max(r.left, 8)
      // Prefer clearing the sticky nav; if that inverts the box (target wholly under
      // the nav), fall back to the plain viewport clamp rather than keeping a stale box.
      let y0 = Math.max(r.top, 64)
      const x1 = Math.min(r.right, window.innerWidth - 8)
      const y1 = Math.min(r.bottom, window.innerHeight - 8)
      if (y1 <= y0) y0 = Math.max(r.top, 8)
      if (x1 <= x0 || y1 <= y0) return // fully off-screen mid-scroll — wait for next event
      const bx = { x: x0 - PAD, y: y0 - PAD, w: x1 - x0 + PAD * 2, h: y1 - y0 + PAD * 2 }
      setBox(bx)
      const ch = coachRef.current?.offsetHeight ?? 220
      const cx = Math.min(Math.max(bx.x + bx.w / 2 - CARD_W / 2, 20), window.innerWidth - CARD_W - 20)
      const spaceBelow = window.innerHeight - (bx.y + bx.h)
      const spaceAbove = bx.y
      const fits = ch + GAP + 12
      let cy: number
      let below: boolean
      let inside = false
      // Preferred side first, then the other side, else float INSIDE the spotlight
      // near its top (arrow hidden) — never off in unrelated space.
      if (s.place === 'bottom' && spaceBelow >= fits) { cy = bx.y + bx.h + GAP; below = true }
      else if (spaceAbove >= fits) { cy = bx.y - GAP - ch; below = false }
      else if (spaceBelow >= fits) { cy = bx.y + bx.h + GAP; below = true }
      else { cy = Math.min(Math.max(bx.y + 28, 20), window.innerHeight - ch - 20); below = true; inside = true }
      const ax = Math.min(Math.max(bx.x + bx.w / 2 - cx - 6, 24), CARD_W - 36)
      setCoachPos({ x: cx, y: cy, ax, below, inside })
    }
    // Delay one tick so smooth-scroll has begun and the card has a height.
    const t = window.setTimeout(() => { raf = requestAnimationFrame(position) }, 60)
    const onMove = () => { raf = requestAnimationFrame(position) }
    window.addEventListener('scroll', onMove, true)
    window.addEventListener('resize', onMove)
    return () => {
      window.clearTimeout(t)
      cancelAnimationFrame(raf)
      window.removeEventListener('scroll', onMove, true)
      window.removeEventListener('resize', onMove)
    }
  }, [open, step, s.target, s.place, targets])

  // Keyboard: esc closes, arrows navigate. Focus the card on step change.
  useEffect(() => {
    if (!open) return
    coachRef.current?.focus({ preventScroll: true })
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close(true)
      else if (e.key === 'ArrowRight') setStep(v => Math.min(v + 1, STEPS.length - 1))
      else if (e.key === 'ArrowLeft') setStep(v => Math.max(v - 1, 0))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, step])

  if (!open) return null
  const isWelcome = !s.target
  const last = step === STEPS.length - 1

  return (
    <div className="gft-veil" role="dialog" aria-modal="true" aria-label="Golden Flow guided tour">
      <style>{TOUR_CSS}</style>
      {isWelcome && <div className="gft-dim on" onClick={() => close(true)} />}
      {!isWelcome && box && (
        <div className="gft-spot" style={{ left: box.x, top: box.y, width: box.w, height: box.h }} />
      )}
      {!isWelcome && coachPos && !coachPos.inside && (
        <div className="gft-arrow" aria-hidden="true" style={{
          left: coachPos.x + coachPos.ax,
          top: coachPos.below ? coachPos.y - 6 : coachPos.y + (coachRef.current?.offsetHeight ?? 220) - 6,
          transform: coachPos.below ? 'rotate(45deg)' : 'rotate(225deg)',
        }} />
      )}
      <div ref={coachRef} tabIndex={-1}
        className={`gft-coach${isWelcome ? ' gft-mid' : ''}`}
        style={isWelcome || !coachPos ? undefined : { left: coachPos.x, top: coachPos.y }}>
        <button type="button" className="gft-skip" onClick={() => close(true)}>
          {isWelcome ? 'Skip' : 'Skip tour'}
        </button>
        {isWelcome ? (
          <div className="gft-wel">
            <span aria-hidden="true" style={{ width: 34, height: 34, borderRadius: 8, background: 'var(--brand-orange, #F7941D)', display: 'grid', placeItems: 'center', color: '#fff', font: '700 16px var(--font)' }}>G</span>
            <h4 style={{ margin: 0, padding: 0 }}>{s.title}</h4>
          </div>
        ) : (
          <>
            <div className="gft-stepno">Step {step} of {STEPS.length - 1}</div>
            <h4>{s.title}</h4>
          </>
        )}
        <p>{s.body}</p>
        {s.dna && (
          <label className="gft-dna">
            <input type="checkbox" checked={dontShowAgain} onChange={e => setDontShowAgain(e.target.checked)} />
            Do not show this again
          </label>
        )}
        <div className="gft-foot">
          <div className="gft-dots" aria-hidden="true">
            {STEPS.map((_, k) => <i key={k} className={k === step ? 'on' : ''} />)}
          </div>
          {!isWelcome && (
            <button type="button" className="gft-btn sec" onClick={() => setStep(v => Math.max(v - 1, 0))}>Back</button>
          )}
          <button type="button" className="gft-btn pri"
            onClick={() => (last ? close(dontShowAgain) : setStep(v => v + 1))}>
            {s.pri ?? 'Next'}
          </button>
        </div>
        <div className="gft-esc">esc to dismiss</div>
      </div>
    </div>
  )
}
