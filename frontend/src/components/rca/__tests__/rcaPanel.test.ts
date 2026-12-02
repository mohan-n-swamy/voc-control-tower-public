import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import type { CasePanel } from '../../../api/types'
import { scopePanelToCase } from '../../../lib/casePanel'
import { isRcaComplete } from '../rcaModel'

const panelSource = readFileSync(new URL('../RcaPanel.tsx', import.meta.url), 'utf8')
const screenSource = readFileSync(new URL('../../../screens/S2S7CaseFlow.tsx', import.meta.url), 'utf8')

describe('RCA panel boundary', () => {
  it('uses only the dedicated RCA, resolve, and close mutations', () => {
    expect(panelSource).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/rca')
    expect(panelSource).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/rca-complete')
    expect(panelSource).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/resolve')
    expect(panelSource).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/close')
    expect(panelSource).not.toContain('/transition')
    expect(panelSource).not.toContain('/launch-capa')
    expect(panelSource).not.toContain('/capa-export')
  })

  it('requires a saved three-step tagged chain before completion', () => {
    expect(panelSource).toContain('steps.length >= 3')
    expect(panelSource).toContain('taggedCount === steps.length')
    expect(panelSource).toContain('&& !dirty')
    expect(panelSource).toContain('disabled={!canMutate || !email || saving || completing || !completeReady}')
  })

  it('blocks blank RCA bypasses and omits bypass text after RCA completion', () => {
    expect(panelSource).toContain("(!rcaComplete && !skipRcaReason.trim())")
    expect(panelSource).toContain('const rcaComplete = isRcaComplete(caseRecord)')
    expect(panelSource).toContain('{ skip_rca_reason: rcaComplete ? null : skipRcaReason.trim() }')
    expect(panelSource).toContain("disabled={!canMutate || !email || busy || (!rcaComplete && !skipRcaReason.trim())}")
  })

  it('requires both completion timestamp and disposition before omitting the bypass reason', () => {
    expect(isRcaComplete({ rca_complete_at: '2026-07-14T10:00:00Z', rca_disposition: null })).toBe(false)
    expect(isRcaComplete({ rca_complete_at: null, rca_disposition: 'rca_sufficient' })).toBe(false)
    expect(isRcaComplete({
      rca_complete_at: '2026-07-14T10:00:00Z',
      rca_disposition: 'needs_detailed_capa',
    })).toBe(true)
  })

  it('preserves resolution drafts across same-case refresh and uses the resolve response status', () => {
    expect(panelSource).toContain('if (draftDirty) return')
    expect(panelSource).toContain('setLocalStatus(response.pipeline_status)')
    expect(panelSource).toContain("if (localStatus === 'resolved')")
    expect(screenSource).toContain('const candidatePanel = fullReq.data ?? lastGoodFullRef.current')
    expect(screenSource).toContain('const livePanel = scopePanelToCase(candidatePanel, vocCaseId)')
    expect(screenSource).toContain('Showing the last loaded case state.')
  })

  it('keeps the close action reachable as a sibling of the verdict conditional', () => {
    const verdict = screenSource.indexOf('<SectionHead num="§14" title="Verdict"')
    const closeAction = screenSource.indexOf('<RcaCaseResolutionAction', verdict)
    const verdictSectionEnd = screenSource.indexOf('</Section>', verdict)

    expect(verdict).toBeGreaterThan(-1)
    expect(closeAction).toBeGreaterThan(verdict)
    expect(closeAction).toBeLessThan(verdictSectionEnd)
  })

  it('hands successful RCA completion to the sibling close action before refresh finishes', () => {
    expect(panelSource).toContain('onCompleted({')
    expect(panelSource).toContain('vocCaseId: response.voc_case_id')
    expect(screenSource).toContain('setRcaCompletionOverride(null)')
    expect(screenSource).toContain('rcaCompletionOverride?.vocCaseId === vocCaseId')
    expect(screenSource).toContain('caseRecord={rcaCaseRecord}')
    expect(screenSource).toContain('onCompleted={setRcaCompletionOverride}')
  })

  it('waits for the live case record before rendering RCA children', () => {
    expect(screenSource).not.toContain('rcaCaseRecord ?? livePanel.case')
    expect(screenSource.match(/\{rcaCaseRecord && \(/g)).toHaveLength(2)
    expect(screenSource.match(/caseRecord=\{rcaCaseRecord\}/g)).toHaveLength(2)
  })

  it('rejects a cached panel from a previously opened case', () => {
    const panel = { case: { voc_case_id: 41 } } as CasePanel

    expect(scopePanelToCase(panel, 41)).toBe(panel)
    expect(scopePanelToCase(panel, 42)).toBeNull()
    expect(scopePanelToCase(null, 41)).toBeNull()
  })
})
