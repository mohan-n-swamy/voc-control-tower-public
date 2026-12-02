import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { LegCell, TableRow } from '../../api/scorecard'
import { DutyTable } from './DutyTable'

function renderLearning(stream: string | null, state: LegCell['state'] = 'ok') {
  const row: TableRow = {
    row_kind: 'team', label: 'Your team', definition_key: 'team', unit_id: null,
    legs: { 'learning-completion': { metric_id: 'learning-completion', value: state === 'blocked' ? null : 92,
      n_num: 92, n_den: 100, state, peer_avg: null, gap: null, stream } },
    rank_in_city: null, expandable: false, children: null, actions: [], meta: {},
  }
  return renderToStaticMarkup(<DutyTable rows={[row]} grain="hmo" learningHeaderTag={null}
    dvTag="NEEDS_LIVE_WIRE" rankBy={null} scopeLabel="Team" requestedBy={null}
    expanded={null} onExpand={() => {}} drill={{ scope: 'hubs', period_type: 'week', period_start: '2026-08-24' }} />)
}

it.each(['MPLE', 'in-person'])('keeps %s beside its own Learning value', stream => {
  expect(renderLearning(stream)).toContain(`92<span class="sc-resp">${stream}</span>`)
})

it('leaves blocked cells unlabelled when the source stream is null', () => {
  const html = renderLearning(null, 'blocked')
  expect(html).toContain('sc-cell--blocked">—</td>')
  expect(html).not.toContain('<span class="sc-resp">MPLE</span>')
  expect(html).not.toContain('<span class="sc-resp">in-person</span>')
})
