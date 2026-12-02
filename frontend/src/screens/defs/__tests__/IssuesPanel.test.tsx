import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { IssuesPanel } from '../IssuesPanel'
import type { OpenIssueRow } from '../../../api/definitions'
const issues = [
  { issue_id: 1, metric_id: 'vpp', description: 'VPP denominator', opened_at: '2026-09-01', guard_state: 'not-computed' },
  { issue_id: 2, metric_id: 'mpp', description: 'MPP numerator', opened_at: '2026-09-02', guard_state: 'not-computed' },
] as OpenIssueRow[]
it('shows only the requested metric with an explicit way back to all issues', () => {
  const html = renderToStaticMarkup(<IssuesPanel issues={issues} metricId="vpp" onClearFilter={() => {}} onOpen={() => {}} onClose={() => {}} />)
  expect(html).toContain('VPP denominator')
  expect(html).not.toContain('MPP numerator')
  expect(html).toContain('Show all metrics')
  expect(renderToStaticMarkup(<IssuesPanel issues={issues} onOpen={() => {}} onClose={() => {}} />)).toContain('MPP numerator')
})
it('names the selected metric when no issues match', () => {
  expect(renderToStaticMarkup(<IssuesPanel issues={issues} metricId="dv" onClearFilter={() => {}} onOpen={() => {}} onClose={() => {}} />)).toContain('No open issues for dv.')
})
