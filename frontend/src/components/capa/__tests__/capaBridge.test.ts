import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import {
  deriveCapaDepartment,
  deriveSlaContext,
  draftFromCase,
  parseEvidenceLinks,
  validateCapaDraft,
  type CapaDraft,
} from '../capaModel'
import { normalisePromiseItems, promiseItemsFingerprint } from '../promiseModel'
import type { CasePanel } from '../../../api/types'

const validDraft: CapaDraft = {
  department: 'Phlebotomy',
  isSystemic: true,
  correctiveActionTaken: 'Customer callback completed and BIP applied',
  preventiveActionProposed: 'Run hub refresher training',
  rootCauseDraft: 'Possible SOP coaching gap',
  rootCauseDepth: 'OPERATIONAL',
  evidenceText: 'https://voc.example/evidence/1',
  ownerEmail: 'owner@ops.example.org',
  dueDate: '2026-07-24',
  monetaryImpact: '500',
  iapActionApplied: 'BIP',
  penaltyPointsApplied: '4',
  customersAffected: '2',
  slaBreaches: 'Closed 3h late',
}

describe('CAPA export draft model', () => {
  it('derives a conservative CAPA department from complaint classification', () => {
    expect(deriveCapaDepartment('Sample Collection', 'Painful prick')).toBe('Phlebotomy')
    expect(deriveCapaDepartment('Lab Excellence', 'Delayed report')).toBe('Lab')
    expect(deriveCapaDepartment('Unknown', null)).toBe('Other')
  })

  it('deduplicates absolute evidence links and rejects unsafe schemes', () => {
    expect(parseEvidenceLinks('https://a.example/x\nhttps://a.example/x\nhttp://b.example/y')).toEqual({
      links: ['https://a.example/x', 'http://b.example/y'],
      error: null,
    })
    expect(parseEvidenceLinks('javascript:alert(1)').error).toContain('absolute http(s) URL')
  })

  it('requires root-cause seed and depth as a pair', () => {
    expect(validateCapaDraft(validDraft)).toEqual([])
    expect(validateCapaDraft({ ...validDraft, rootCauseDepth: '' })).toContain(
      'Root-cause seed and depth must be supplied together.',
    )
  })

  it('hydrates persisted CAPA truth before transient verdict seed', () => {
    const panel = {
      case: {
        voc_case_id: 42,
        source_pk: 'source-42',
        source: 'nps_flagged',
        voc_category: 'Sample Collection',
        voc_subcategory: 'Painful prick',
        summary: 'Summary',
        pipeline_status: 'investigating',
        assigned_to: 'agent@ops.example.org',
        received_at: '2026-07-10T05:20:00Z',
        city: 'Bengaluru',
        channel: 'NPS',
        request_id: 'BLR42',
        clarity_verdict: 'clear',
        capa_summary: 'BIP issued',
        capa_department: 'Lab',
        capa_is_systemic: true,
        capa_owner_email: 'owner@ops.example.org',
        capa_due_date: '2026-07-24',
        capa_customers_affected: 3,
        capa_monetary_impact: 700,
        capa_penalty_points_applied: 6,
        capa_supporting_evidence_links: ['https://evidence.example/1'],
      },
    } as CasePanel
    const draft = draftFromCase(panel, 'signed-in@ops.example.org', {
      penaltyAmountInr: 500,
      penaltyPoints: 4,
    })
    expect(draft.department).toBe('Lab')
    expect(draft.ownerEmail).toBe('owner@ops.example.org')
    expect(draft.monetaryImpact).toBe('700')
    expect(draft.penaltyPointsApplied).toBe('6')
    expect(draft.customersAffected).toBe('3')
    expect(draft.evidenceText).toBe('https://evidence.example/1')
  })

  it('does not invent corrective action or a due-date commitment', () => {
    const panel = {
      case: {
        voc_case_id: 43,
        source_pk: 'source-43',
        source: 'nps_flagged',
        voc_category: 'Other',
        voc_subcategory: null,
        summary: 'Summary',
        pipeline_status: 'resolved',
        assigned_to: 'agent@ops.example.org',
        received_at: '2026-07-10T05:20:00Z',
        city: null,
        channel: 'NPS',
        request_id: 'BLR43',
        capa_summary: 'Verdict narrative is not an action taken',
        capa_penalty_amount_inr: 500,
      },
    } as CasePanel
    const draft = draftFromCase(panel, 'signed-in@ops.example.org')
    expect(draft.correctiveActionTaken).toBe('')
    expect(draft.dueDate).toBe('')
    expect(draft.monetaryImpact).toBe('500')
  })

  it('carries measured amber/red journey SLA indicators into export context', () => {
    const panel = {
      journey_sla_strip: [
        { milestone: 'arrival', label: 'FieldSpecialist arrival', severity: 'red', delta_minutes: 42 },
        { milestone: 'report', label: 'Report ready', severity: 'green', delta_minutes: -3 },
      ],
    } as CasePanel
    expect(deriveSlaContext(panel)).toBe('FieldSpecialist arrival · RED · 42 min late')
    expect(draftFromCase(panel, 'signed-in@ops.example.org').slaBreaches).toBe(
      'FieldSpecialist arrival · RED · 42 min late',
    )
  })
})

describe('CAPA bridge boundary', () => {
  const source = readFileSync(new URL('../CapaBridgePanel.tsx', import.meta.url), 'utf8')

  it('uses only same-origin VoC routes and authenticated tier identity', () => {
    expect(source).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/capa-export')
    expect(source).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/capa')
    expect(source).toContain('useTier()')
    expect(source).not.toContain('app.example.org')
    expect(source).not.toContain('Authorization:')
    expect(source).not.toContain('VITE_CAPA')
  })

  it('polls at 30 seconds while delivery can change or a CAPA is linked', () => {
    expect(source).toContain("state === 'pending'")
    expect(source).toContain("state === 'delivering'")
    expect(source).toContain("state === 'retry'")
    expect(source).toContain('readState?.linked')
    expect(source).toContain('if (!shouldPoll) return')
    expect(source).toContain('30_000')
    expect(source).toContain('new AbortController()')
    expect(source).toContain('readGeneration.current')
    expect(source).toContain('window.setTimeout(pollAfterCompletion, 30_000)')
    expect(source).toContain('window.clearTimeout(timer)')
    expect(source).not.toContain('window.setInterval')
  })

  it('refreshes parent case truth once when the canonical link appears', () => {
    expect(source).toContain('linkedNotified.current = true')
    expect(source).toContain('onLinked?.()')
  })

  it('keeps the linked tracker bounded, collapsible, and honest about masked evidence', () => {
    expect(source).toContain('<details')
    expect(source).toContain('ACTION_PAGE_SIZE = 25')
    expect(source).toContain('actionItems.slice(0, visibleActionCount)')
    expect(source).toContain('Evidence links are hidden by policy; reveal is unavailable.')
  })

  it('is manual-only and gates export on delivery plus saved verdict truth', () => {
    expect(source).toContain('const manualExportReady = readState?.delivery_enabled === true && verdictReady')
    expect(source).toContain('auto_export_capa: false')
    expect(source).not.toContain('Auto-export this draft')
  })

  it('keeps finalized monetary and penalty authority read-only and discloses transcript omission', () => {
    expect(source).toContain('Verdict monetary impact ₹ · read-only')
    expect(source).toContain('Verdict penalty points · read-only')
    expect(source).toContain('readOnly aria-readonly="true"')
    expect(source).toContain('Transcript link omitted: no canonical audited permalink exists.')
  })

  it('offers the disabled-only durable Sheet fallback without claiming a canonical export', () => {
    expect(source).toContain('/voc-complaints/v1/voc/case/${vocCaseId}/capa-fallback')
    expect(source).toContain('readState.fallback_available')
    expect(source).toContain('readState.fallback_queued')
    expect(source).toContain('Queue Pending CAPA fallback')
    expect(source).toContain('legacy Pending CAPA Sheet')
    expect(source).toContain('No canonical CAPA export intent was created.')
  })

  it('does not claim export state when the read failed or a link already exists', () => {
    expect(source).toContain('!readError && !readState?.export')
    expect(source).toContain("linked ? 'Canonical CAPA link established.' : readState.delivery_message")
  })

  it('does not render fabricated telemetry or inert verdict actions', () => {
    const screen = readFileSync(new URL('../../../screens/S2S7CaseFlow.tsx', import.meta.url), 'utf8')
    expect(screen).not.toContain('cost · $0.014')
    expect(screen).not.toContain('HIGH CONFIDENCE')
    expect(screen).not.toContain('Edit verdict</button>')
    expect(screen).not.toContain('Reopen later</button>')
  })
})

describe('customer promise compatibility', () => {
  it('hydrates legacy text rows and preserves unknown JSONB fields', () => {
    const [item] = normalisePromiseItems([{ text: 'Refund ₹420', sla_hours: 24, source: 'legacy' }])
    expect(item.description).toBe('Refund ₹420')
    expect(item.text).toBe('Refund ₹420')
    expect(item.source).toBe('legacy')
    expect(item.sla_hours).toBe(24)
  })

  it('fingerprints normalized promise truth independent of object-key order', () => {
    const left = [{ description: 'Call back', type: 'callback', sla_hours: 24, metadata: { b: 2, a: 1 } }]
    const right = [{ metadata: { a: 1, b: 2 }, sla_hours: 24, type: 'callback', description: 'Call back' }]
    expect(promiseItemsFingerprint(left)).toBe(promiseItemsFingerprint(right))
    expect(promiseItemsFingerprint([{ ...right[0], status: 'delivered' }])).not.toBe(
      promiseItemsFingerprint(right),
    )
  })
})

describe('S1 authenticated identity wiring', () => {
  const source = readFileSync(new URL('../../../screens/S1Kanban.tsx', import.meta.url), 'utf8')

  it('uses signed-in identity and mutation capability, never a fixed actor', () => {
    expect(source).toContain('const { email, canMutate } = useTier()')
    expect(source).toContain('{ target_status: targetStatus, actor_email: email }')
    expect(source).toContain('{ actor_email: email }')
    expect(source).not.toContain('ACTOR_EMAIL')
    expect(source).not.toContain("'operator@ops.example.org'")
  })
})
