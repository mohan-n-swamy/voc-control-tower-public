// Guided tour — the LOCKED design's cinematic "one minute tour"
// (specs/075-TrainingAcademy-lms-v3/design/TrainingAcademy Tour.html), vendored verbatim into
// frontend/public/TrainingAcademy-tour/ (7 animated scenes, screenshots, background
// music with a Play/Mute toggle). Served as a self-contained static bundle and
// shown in a full-screen iframe: it is isolated from the app router, so it
// cannot bounce the route the way a hand-rolled in-DOM tour did (2026-07-31).
//
// Auto-opens once per browser (localStorage); replayable from the rail's
// "Take the tour" button; Escape or the close control dismisses it.

import { useEffect, useRef } from 'react'

export const TOUR_SEEN_KEY = 'TrainingAcademy-tour-seen-v1'

// Vite serves frontend/public/* under the app base ('/dashboard/v2/').
const TOUR_SRC = `${import.meta.env.BASE_URL}TrainingAcademy-tour/index.html`

export function AcademyTour({ onClose }: { onClose: () => void }): JSX.Element {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const frameRef = useRef<HTMLIFrameElement>(null)
  const frameCleanup = useRef<(() => void) | null>(null)
  const frameControls = (doc: Document) => Array.from(doc.querySelectorAll<HTMLElement>(
    'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )).filter((element) => element.getClientRects().length > 0)

  const bindFrame = () => {
    frameCleanup.current?.()
    const doc = frameRef.current?.contentDocument
    if (!doc) return
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onClose() }
      if (event.key === 'Tab') {
        const controls = frameControls(doc)
        const first = controls[0]
        const last = controls[controls.length - 1]
        if (!first || (event.shiftKey && (doc.activeElement === first || doc.activeElement === doc.body))
          || (!event.shiftKey && doc.activeElement === last)) {
          event.preventDefault()
          closeRef.current?.focus()
        }
      }
    }
    doc.addEventListener('keydown', keydown)
    frameCleanup.current = () => doc.removeEventListener('keydown', keydown)
  }

  useEffect(() => {
    const previousFocus = document.activeElement as HTMLElement | null
    const dialog = dialogRef.current
    dialog?.showModal()
    closeRef.current?.focus()
    try {
      localStorage.setItem(TOUR_SEEN_KEY, '1')
    } catch {
      /* private mode — replays every visit, harmless */
    }
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose() }
      if (e.key === 'Tab') {
        e.preventDefault()
        const doc = frameRef.current?.contentDocument
        const controls = doc ? frameControls(doc) : []
        const target = e.shiftKey ? controls[controls.length - 1] : controls[0]
        if (target) target.focus()
        else closeRef.current?.focus()
      }
    }
    document.addEventListener('keydown', onEsc)
    return () => {
      document.removeEventListener('keydown', onEsc)
      frameCleanup.current?.()
      dialog?.close()
      previousFocus?.focus()
    }
  }, [onClose])

  return (
    <dialog
      ref={dialogRef}
      aria-modal="true"
      onCancel={(event) => { event.preventDefault(); onClose() }}
      aria-label="TrainingAcademy guided tour"
      style={{ position: 'fixed', inset: 0, zIndex: 300, background: '#0B0E10', width: '100vw', height: '100vh', maxWidth: 'none', maxHeight: 'none', margin: 0, padding: 0, border: 0 }}
    >
      <iframe
        ref={frameRef}
        onLoad={bindFrame}
        title="TrainingAcademy, the one minute tour"
        src={TOUR_SRC}
        allow="autoplay"
        style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', border: 'none' }}
      />
      <button
        ref={closeRef}
        type="button"
        onClick={onClose}
        aria-label="Close tour"
        style={{
          position: 'fixed',
          top: 16,
          right: 18,
          zIndex: 301,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          background: 'rgba(20,25,28,.9)',
          border: '1px solid #2C3338',
          color: '#98A0A6',
          font: '700 11px Montserrat, sans-serif',
          letterSpacing: '.04em',
          padding: '9px 14px',
          borderRadius: 999,
          cursor: 'pointer',
        }}
      >
        Close tour ✕
      </button>
    </dialog>
  )
}
