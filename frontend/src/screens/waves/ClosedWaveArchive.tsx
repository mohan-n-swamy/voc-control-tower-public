// C11 — closed-wave archive (design: collapsed details). Each closed wave with
// the batch of interventions its close wrote — read-only; supersession shows
// as superseded_by_id, never as an edited row (E5). Wave 1 carries the locked
// backfill note; an online wave shows an honest, labelled empty.
import { useState } from 'react'
import { downloadMembersCsv, getArchive, type ArchiveResponse, type WaveRow } from '../../api/waves'
import { fmtDay, value } from './wavesHelpers'

export function ClosedWaveArchive({ closedWaves }: { closedWaves: WaveRow[] }): React.JSX.Element {
  const [batches, setBatches] = useState<Record<number, ArchiveResponse | 'loading' | 'error'>>({})

  async function load() {
    for (const w of closedWaves) {
      if (batches[w.wave_id]) continue
      setBatches(b => ({ ...b, [w.wave_id]: 'loading' }))
      try {
        const r = await getArchive(w.wave_id)
        setBatches(b => ({ ...b, [w.wave_id]: r }))
      } catch {
        setBatches(b => ({ ...b, [w.wave_id]: 'error' }))
      }
    }
  }

  return (
    <details className="ui-disc" onToggle={e => { if ((e.target as HTMLDetailsElement).open) void load() }}>
      <summary>Closed-wave archive<span>Each closed wave with the batch of interventions it wrote</span></summary>
      <div className="ui-disc__body">
        <table>
          <thead>
            <tr><th>Wave</th><th>Closed on</th><th>Closed by</th><th className="wv-num">Interventions written</th><th>Remark on the batch</th><th className="wv-num">Rows</th></tr>
          </thead>
          <tbody>
            {closedWaves.map(w => {
              const b = batches[w.wave_id]
              const batch = typeof b === 'object' ? b : null
              return (
                <tr key={w.wave_id}>
                  <td className="wv-strong">{w.badge_label} wave {w.wave_no}{w.backfilled && <span className="wv-cell-caption"> · backfilled from the WBR sheet on 28 Aug</span>}</td>
                  <td className="wv-faint">{fmtDay(w.closed_at)}</td>
                  <td className="wv-faint">{value(w.closed_by)}</td>
                  <td className="wv-num wv-faint">{b === 'loading' ? '…' : b === 'error' ? 'unavailable' : batch ? batch.interventions.length : '—'}</td>
                  <td>{batch?.note ?? `${w.cohort_name} wave ${w.wave_no}`}</td>
                  <td className="wv-num"><a href={`#waves:${w.wave_id}`} onClick={e => { e.preventDefault(); void downloadMembersCsv(w.wave_id) }}>→ {batch ? batch.interventions.length : '—'} rows</a></td>
                </tr>
              )
            })}
            {closedWaves.length === 0 && <tr><td colSpan={6} className="wv-empty">No closed waves yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </details>
  )
}
