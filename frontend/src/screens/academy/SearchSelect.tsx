/**
 * SearchSelect — type-ahead replacement for every TrainingAcademy filter <select>.
 *
 * Implements specs/218-TrainingAcademy-filters-exports/design/TrainingAcademy Searchable
 * Select.html (auteur, lms design v3 project, 2026-08-28), section 1
 * "Searchable single select": closed it is the shipped `select.chip`
 * footprint; open it is the shipped `.msp` panel with a search input on top.
 *
 * Behaviour, from the design's section 5:
 *   - case-insensitive substring on the label; source order is kept
 *   - Down/Up move, Home/End jump, Enter picks, Escape closes, Tab closes
 *   - commit closes; the query is discarded on close
 *   - the closed chip shows the selected label only, never the query
 *   - a panel that would cross the viewport's right edge right-aligns
 *   - aria: combobox / listbox / option, aria-activedescendant on the input
 *
 * The `allLabel` option maps to value '' (the same contract the native
 * selects used: '' = no filter). Pass `allLabel={null}` for pickers with no
 * "All" row (the course picker, the team picker).
 */
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from 'react'

export interface SearchSelectOption {
  value: string
  label: string
}

export interface SearchSelectProps {
  id?: string
  /** Short noun for aria + hint copy, e.g. "course", "city". */
  label: string
  value: string
  onChange: (value: string) => void
  /** Strings are used as both value and label. */
  options: ReadonlyArray<string | SearchSelectOption>
  /** Label of the '' row. null = no "All" row. Default "All {label}s". */
  allLabel?: string | null
  className?: string
  title?: string
}

const VISIBLE_ROWS = 7

/**
 * The search contract, as a pure function so it can be tested without a DOM:
 * empty query returns the All row (when present) plus every option in source
 * order; a query drops the All row and keeps options whose label contains it,
 * case-insensitively, still in source order.
 */
// eslint-disable-next-line react-refresh/only-export-components -- pure search contract colocated with its component and directly tested
export function filterSearchOptions(
  items: ReadonlyArray<SearchSelectOption>,
  q: string,
  allRowLabel: string | null,
): SearchSelectOption[] {
  if (!q) return allRowLabel === null ? [...items] : [{ value: '', label: allRowLabel }, ...items]
  const needle = q.toLowerCase()
  return items.filter((o) => o.label.toLowerCase().includes(needle))
}

function normalise(options: ReadonlyArray<string | SearchSelectOption>): SearchSelectOption[] {
  return options.map((o) => (typeof o === 'string' ? { value: o, label: o } : o))
}

function Highlight({ label, q }: { label: string; q: string }) {
  if (!q) return <>{label}</>
  const i = label.toLowerCase().indexOf(q.toLowerCase())
  if (i < 0) return <>{label}</>
  return (
    <>
      {label.slice(0, i)}
      <b className="hl">{label.slice(i, i + q.length)}</b>
      {label.slice(i + q.length)}
    </>
  )
}

export function SearchSelect({
  id,
  label,
  value,
  onChange,
  options,
  allLabel,
  className,
  title,
}: SearchSelectProps) {
  const reactId = useId()
  const baseId = id ?? `ss-${reactId}`
  const listId = `${baseId}-lb`
  const rootRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)

  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [act, setAct] = useState(-1)
  const [alignRight, setAlignRight] = useState(false)

  const items = useMemo(() => normalise(options), [options])
  const allRowLabel = allLabel === undefined ? `All ${label.toLowerCase()}s` : allLabel
  const visible = useMemo(
    () => filterSearchOptions(items, q, allRowLabel),
    [items, q, allRowLabel],
  )

  const selected = items.find((o) => o.value === value)
  const chipLabel = selected?.label ?? (value ? value : allRowLabel ?? '')

  const close = useCallback(() => {
    setOpen(false)
    setQ('')
    setAct(-1)
  }, [])

  const pick = useCallback(
    (v: string) => {
      onChange(v)
      close()
      buttonRef.current?.focus()
    },
    [onChange, close],
  )

  // Outside click / other control opening closes this one.
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) close()
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open, close])

  // Measure on open: right-align when the panel would cross the viewport.
  useEffect(() => {
    if (!open) return
    setAlignRight(false)
    const raf = requestAnimationFrame(() => {
      const r = panelRef.current?.getBoundingClientRect()
      if (r && r.right > document.documentElement.clientWidth - 8) setAlignRight(true)
      inputRef.current?.focus()
    })
    return () => cancelAnimationFrame(raf)
  }, [open])

  // Keep the active row inside the scrolled band.
  useEffect(() => {
    if (act < 0 || !listRef.current) return
    const row = listRef.current.children[act] as HTMLElement | undefined
    if (!row) return
    const list = listRef.current
    const top = row.offsetTop
    const bottom = top + row.offsetHeight
    if (top < list.scrollTop) list.scrollTop = top
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight
  }, [act])

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    const n = visible.length
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setAct(n ? Math.min(n - 1, act + 1) : -1)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setAct(Math.max(0, act - 1))
    } else if (e.key === 'Home' && n) {
      e.preventDefault()
      setAct(0)
    } else if (e.key === 'End' && n) {
      e.preventDefault()
      setAct(n - 1)
    } else if (e.key === 'Enter') {
      e.preventDefault()
      const o = visible[act]
      if (o) pick(o.value)
    } else if (e.key === 'Escape') {
      e.preventDefault()
      close()
      buttonRef.current?.focus()
    } else if (e.key === 'Tab') {
      close()
    }
  }

  const lower = label.toLowerCase()
  const hint = q
    ? `${visible.length} of ${items.length} ${lower} options match "${q}".`
    : `${items.length} ${lower} options. Type to narrow.`

  return (
    <div
      ref={rootRef}
      className={`ss${value ? ' sel' : ''}${open ? ' open' : ''}${className ? ` ${className}` : ''}`}
    >
      <button
        ref={buttonRef}
        id={baseId}
        type="button"
        className="chip car ssb"
        role="combobox"
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-controls={listId}
        aria-label={title ?? label}
        title={selected ? selected.label : title}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <span className="lbl">{chipLabel}</span>
      </button>
      {open && (
        <div ref={panelRef} className={`ssp${alignRight ? ' right' : ''}`}>
          <div className="sq">
            <input
              ref={inputRef}
              type="text"
              className="sqi"
              placeholder="Type to search"
              aria-label={`Search ${lower} options`}
              aria-autocomplete="list"
              aria-controls={listId}
              aria-activedescendant={act >= 0 && visible[act] ? `${baseId}-o${act}` : undefined}
              autoComplete="off"
              value={q}
              onChange={(e) => {
                setQ(e.target.value)
                setAct(e.target.value ? 0 : -1)
              }}
              onKeyDown={onKey}
            />
            {q && (
              <button
                type="button"
                className="sqx"
                aria-label="Clear search"
                onClick={() => {
                  setQ('')
                  setAct(-1)
                  inputRef.current?.focus()
                }}
              >
                ×
              </button>
            )}
          </div>
          <div
            ref={listRef}
            className="ssl"
            id={listId}
            role="listbox"
            aria-label={label}
            style={{ maxHeight: VISIBLE_ROWS * 29 }}
          >
            {visible.length === 0 ? (
              <div className="ssnone">
                No match for <b>“{q}”</b> in {items.length} {lower} options.
                <button
                  type="button"
                  onClick={() => {
                    setQ('')
                    setAct(-1)
                    inputRef.current?.focus()
                  }}
                >
                  Clear search
                </button>
              </div>
            ) : (
              visible.map((o, i) => {
                const isAll = o.value === '' && allRowLabel !== null
                const isSel = isAll ? !value : o.value === value
                return (
                  <button
                    key={o.value || '__all'}
                    type="button"
                    className={`opt${i === act ? ' act' : ''}`}
                    role="option"
                    id={`${baseId}-o${i}`}
                    aria-selected={isSel}
                    onClick={() => pick(o.value)}
                    onMouseMove={() => setAct(i)}
                  >
                    <span className="tk">✓</span>
                    <span>
                      {isAll ? (
                        <>
                          {o.label}
                          <u>No filter, every {lower} included</u>
                        </>
                      ) : (
                        <Highlight label={o.label} q={q} />
                      )}
                    </span>
                  </button>
                )
              })
            )}
          </div>
          <span className="hint">{hint}</span>
        </div>
      )}
    </div>
  )
}
