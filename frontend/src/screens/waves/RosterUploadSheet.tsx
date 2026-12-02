// C7 — upload roster (design state 5, NOM-3): file drop, column mapping,
// matched-row preview, and the unmatched error block with per-row cause and
// Fix or Drop. Resolve writes nothing; only "Add matched rows to candidates"
// appends (2210, nomination_source='uploaded'). Unmatched rows are shown,
// never dropped silently — Drop is an explicit operator action.
import { useEffect, useMemo, useRef, useState } from 'react'
import { rosterAppend, rosterResolve, type RosterResolveResponse } from '../../api/waves'
import { value } from './wavesHelpers'

type Target = 'emp_id' | 'specialist_id' | 'name' | 'hub' | 'ignore'
const TARGET_LABEL: Record<Target, string> = { emp_id: 'emp id', specialist_id: 'FieldSpecialist ID', name: 'name', hub: 'hub', ignore: 'ignore' }

function guessTarget(col: string): Target {
  const c = col.toLowerCase()
  if (c.includes('emp')) return 'emp_id'
  if (/^e[\s_-]?medic[\s_-]?id$/.test(c)) return 'specialist_id'
  if (c.includes('name')) return 'name'
  if (c.includes('hub')) return 'hub'
  return 'ignore'
}

export function RosterUploadSheet({ waveId, onClose, onAppended }: {
  waveId: number
  onClose: () => void
  onAppended: (n: number) => void
}): React.JSX.Element {
  const fileInput = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [header, setHeader] = useState<string[]>([])
  const [mapping, setMapping] = useState<Record<string, Target>>({})
  const [resolved, setResolved] = useState<RosterResolveResponse | null>(null)
  const [dropped, setDropped] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState<'resolve' | 'append' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const generation = useRef(0)
  const appending = useRef(false)

  useEffect(() => () => { generation.current += 1 }, [])

  function invalidate() {
    generation.current += 1
    setResolved(null)
    setDropped(new Set())
    setError(null)
    setBusy(null)
    return generation.current
  }

  const wireMapping = useMemo(() => {
    const out: Record<string, string> = {}
    for (const [col, target] of Object.entries(mapping)) {
      if (target !== 'ignore' && !(target in out)) out[target] = col
    }
    return out
  }, [mapping])
  const mappedTargets = Object.values(mapping).filter(t => t !== 'ignore')
  const mappingProblem = new Set(mappedTargets).size !== mappedTargets.length

  async function resolve(f: File, map: Record<string, string>) {
    if (appending.current) return
    const request = invalidate()
    setBusy('resolve')
    try {
      const r = await rosterResolve(waveId, f, map)
      if (request !== generation.current) return
      setHeader(r.header)
      if (Object.keys(map).length === 0) {
        const guessed: Record<string, Target> = {}
        r.header.forEach(col => { guessed[col] = guessTarget(col) })
        setMapping(guessed)
      } else {
        setResolved(r)
      }
    } catch (e) {
      if (request === generation.current) setError(String((e as Error)?.message ?? e))
    } finally {
      if (request === generation.current) setBusy(null)
    }
  }

  function pick(f: File | undefined | null) {
    if (!f || appending.current) return
    setFile(f)
    setHeader([])
    setMapping({})
    void resolve(f, {})
  }

  function changeMapping(col: string, target: Target) {
    if (appending.current) return
    invalidate()
    setMapping(m => ({ ...m, [col]: target }))
  }

  function fix() {
    if (appending.current) return
    invalidate()
    setError('Fix the row in the file (or the mapping) and upload again — nothing was written.')
  }

  function close() {
    if (!appending.current) onClose()
  }

  async function reResolve() {
    if (file && !mappingProblem) await resolve(file, wireMapping)
  }

  const pendingUnmatched = (resolved?.unmatched ?? []).filter(u => !dropped.has(u.row_no))
  const canAppend = !!resolved && resolved.matched.length > 0 && pendingUnmatched.length === 0 && !busy

  async function append() {
    if (!resolved || !canAppend || appending.current) return
    appending.current = true
    const request = ++generation.current
    setBusy('append')
    setError(null)
    try {
      const r = await rosterAppend(waveId, resolved.matched.map(m => m.specialist_id), 'uploaded')
      if (request === generation.current) onAppended(r.appended)
    } catch (e) {
      if (request !== generation.current) return
      setError(String((e as Error)?.message ?? e))
      appending.current = false
      setBusy(null)
    }
  }

  return (
    <>
      <div className="wv-overlay" onClick={close} />
      <aside className="wv-sheet wv-sheet--wide" role="dialog" aria-labelledby="upload-roster-title">
        <div>
          <div className="wv-sheet-overline">Candidate source</div>
          <h2 id="upload-roster-title">Upload roster</h2>
        </div>

        <div
          className="wv-drop"
          onDragOver={e => e.preventDefault()}
          onDrop={e => { e.preventDefault(); pick(e.dataTransfer.files?.[0]) }}
        >
          <div className="wv-drop-title">{file ? file.name : 'Drop a CSV or XLSX here'}</div>
          <div className="wv-drop-hint">Use an employee ID or FieldSpecialist ID, including a one-person CSV. Names and hubs can resolve rows without IDs. Conflicting IDs need correction. Review matches before adding members.</div>
          <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" style={{ marginTop: 'var(--space-md)' }} disabled={busy === 'append'} onClick={() => fileInput.current?.click()}>Choose a file</button>
          <input ref={fileInput} type="file" accept=".csv,.xlsx" hidden disabled={busy === 'append'} onChange={e => pick(e.target.files?.[0])} />
        </div>

        {header.length > 0 && (
          <div>
            <div className="wv-section-label">Column mapping</div>
            <table>
              <thead><tr><th>File column</th><th>Maps to</th></tr></thead>
              <tbody>
                {header.map(col => (
                  <tr key={col}>
                    <td className="wv-mono-cell">{col}</td>
                    <td>
                      <select className="ui-input ui-input--sm" style={{ width: 'auto' }} value={mapping[col] ?? 'ignore'} disabled={busy === 'append'}
                        onChange={e => changeMapping(col, e.target.value as Target)}>
                        {(Object.keys(TARGET_LABEL) as Target[]).map(t => <option key={t} value={t}>{TARGET_LABEL[t]}</option>)}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {mappingProblem && <p className="wv-error">Map each identifier or name field to only one column.</p>}
            <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" style={{ marginTop: 'var(--space-sm)' }} disabled={!!busy || mappingProblem} onClick={reResolve}>Re-match with this mapping</button>
          </div>
        )}

        {resolved && (
          <div>
            <div className="wv-section-label">Matched rows preview · {resolved.matched.length} of {resolved.row_count}</div>
            <table>
              <thead><tr><th>Identifiers</th><th>Name</th><th>Hub</th><th>Match</th></tr></thead>
              <tbody>
                {resolved.matched.map(m => (
                  <tr key={m.row_no}>
                    <td className="wv-mono-cell">EMP {value(m.resolved_emp_id ?? m.emp_id)} · FieldSpecialist {m.specialist_id}</td>
                    <td>{value(m.resolved_name ?? m.name)}</td>
                    <td>{value(m.resolved_hub ?? m.hub)}</td>
                    <td><span className="ui-badge wv-badge-success">Matched on {m.matched_on}</span></td>
                  </tr>
                ))}
                {resolved.already_member.map(m => (
                  <tr key={`am-${m.row_no}`}>
                    <td className="wv-mono-cell">EMP {value(m.emp_id)}</td>
                    <td>{value(m.name)}</td>
                    <td>{value(m.hub)}</td>
                    <td><span className="ui-badge wv-badge-neutral">Already in wave or file</span></td>
                  </tr>
                ))}
                {resolved.matched.length === 0 && resolved.already_member.length === 0 && (
                  <tr><td colSpan={4} className="wv-empty">no rows matched yet — fix the column mapping above</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {resolved && pendingUnmatched.length > 0 && (
          <div className="wv-unmatched">
            <div className="wv-unmatched-title">{pendingUnmatched.length} rows did not match an FieldSpecialist — fix or drop</div>
            <table style={{ marginTop: 'var(--space-sm)' }}>
              <tbody>
                {pendingUnmatched.map(u => (
                  <tr key={u.row_no}>
                    <td className="wv-mono-cell">row {u.row_no} · EMP {value(u.emp_id)} · FieldSpecialist {value(u.source_specialist_id)} · {value(u.name)}</td>
                    <td className="wv-cause">{u.cause}</td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <span className="wv-actions">
                        <button type="button" className="ui-btn ui-btn--secondary ui-btn--sm" onClick={fix}>Fix</button>
                        <button type="button" className="ui-btn ui-btn--ghost ui-btn--sm" onClick={() => setDropped(d => new Set(d).add(u.row_no))}>Drop</button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {dropped.size > 0 && <div className="wv-note">{dropped.size} unmatched rows explicitly dropped by you — they will not be added.</div>}
        {error && <p className="wv-error">{error}</p>}

        <div className="wv-sheet-actions">
          <button type="button" className="ui-btn ui-btn--secondary" disabled={busy === 'append'} onClick={close}>Cancel</button>
          <button type="button" className="ui-btn ui-btn--primary" disabled={!canAppend} onClick={append}>Add matched rows to candidates</button>
        </div>
      </aside>
    </>
  )
}
