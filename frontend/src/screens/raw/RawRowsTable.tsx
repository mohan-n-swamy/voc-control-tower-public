// RawRowsTable.tsx — renders the ten column groups (rawColumns.ts) with sticky group
// headers. Horizontal scroll lives INSIDE this container; the page never scrolls
// sideways. `in_cohort_at_event_time` is a real column, never a tooltip.
//
// design-gate: ignore — pixel translation of the vendored artboard
// specs/217-specialist-360-v2/design/V2-RAW.html (GROUPS + COLS + table rows); no new design.
import { rowKey, type EnrichedRow } from '../../api/rows'
import { GROUPS } from './rawColumns'

interface Props {
  rows: EnrichedRow[]
  expandedRequestId: string | null
  onExpand: (requestId: string) => void
  selected?: ReadonlySet<string>
  onSelect?: (key: string) => void
  onSelectPage?: () => void
}

export function RawRowsTable({ rows, expandedRequestId, onExpand, selected, onSelect, onSelectPage }: Props): React.JSX.Element {
  return (
    <div className="raw-scroll ui-scroll">
      <table className="raw-table">
        <thead>
          <tr>
            {onSelect && <th rowSpan={2} scope="col" className="raw-th-col"><input type="checkbox" aria-label="Select current page" checked={rows.length > 0 && rows.every(r => selected?.has(rowKey(r)))} onChange={onSelectPage} /></th>}
            {GROUPS.map(g => (
              <th key={g.label} colSpan={g.cols.length} className="raw-th-group" scope="colgroup">
                {g.label}
              </th>
            ))}
          </tr>
          <tr>
            {GROUPS.flatMap(g =>
              g.cols.map(col => (
                <th key={`${g.label}:${col.label}`} className={`raw-th-col${col.kind === 'end' ? ' raw-end' : ''}`} scope="col">
                  {col.label}
                </th>
              )),
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => {
            const key = `${r.request_id}:${r.specialist_id}`
            const expanded = expandedRequestId === r.request_id
            return (
              <tr
                key={key}
                className={`raw-tr${i % 2 ? ' raw-tr-alt' : ''}${expanded ? ' raw-tr-expanded' : ''}`}
                data-row-state={r.row_state_code}
                onClick={() => onExpand(r.request_id)}
                aria-expanded={expanded}
              >
                {onSelect && <td className="raw-td" onClick={e => e.stopPropagation()}><input type="checkbox" aria-label={`Select request ${r.request_id}, FieldSpecialist ${r.specialist_id}`} checked={selected?.has(rowKey(r)) ?? false} onChange={() => onSelect(rowKey(r))} /></td>}
                {GROUPS.flatMap(g =>
                  g.cols.map(col => {
                    const v = col.cell(r)
                    const absent = v === '—'
                    const cls = [
                      'raw-td',
                      col.kind === 'mono' ? 'raw-mono' : '',
                      col.kind === 'strong' && !absent ? 'raw-strong' : '',
                      col.kind === 'end' ? 'raw-end' : '',
                      absent ? 'raw-absent' : '',
                    ]
                      .filter(Boolean)
                      .join(' ')
                    return (
                      <td key={`${key}:${g.label}:${col.label}`} className={cls}>
                        {col.label === 'Reveal' ? (
                          <button
                            type="button"
                            className="raw-link-btn"
                            onClick={e => {
                              e.stopPropagation()
                              onExpand(r.request_id)
                            }}
                          >
                            reveal
                          </button>
                        ) : (
                          v
                        )}
                      </td>
                    )
                  }),
                )}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
