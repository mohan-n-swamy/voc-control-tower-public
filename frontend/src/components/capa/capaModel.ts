import type { CapaDepartment, CapaRootCauseDepth, CasePanel } from '../../api/types'

export interface CapaVerdictSeed {
  penaltyAmountInr: number | null
  penaltyPoints: number | null
}

export interface CapaDraft {
  department: CapaDepartment
  isSystemic: boolean
  correctiveActionTaken: string
  preventiveActionProposed: string
  rootCauseDraft: string
  rootCauseDepth: CapaRootCauseDepth | ''
  evidenceText: string
  ownerEmail: string
  dueDate: string
  monetaryImpact: string
  iapActionApplied: string
  penaltyPointsApplied: string
  customersAffected: string
  slaBreaches: string
}

export function deriveSlaContext(panel: CasePanel | null | undefined): string {
  const breached = (panel?.journey_sla_strip ?? []).filter(
    (row) => row.severity === 'amber' || row.severity === 'red',
  )
  return breached.map((row) => {
    const delay = row.delta_minutes == null ? '' : ` · ${Math.round(row.delta_minutes)} min late`
    return `${row.label} · ${row.severity.toUpperCase()}${delay}`
  }).join('\n')
}

export function draftFromCase(
  panel: CasePanel | null | undefined,
  email: string | null,
  verdictSeed?: CapaVerdictSeed | null,
): CapaDraft {
  const current = panel?.case
  const owner = current?.capa_owner_email
    ?? (current?.assigned_to?.includes('@') ? current.assigned_to : email)
  return {
    department: current?.capa_department
      ?? deriveCapaDepartment(current?.voc_category, current?.voc_subcategory),
    isSystemic: current?.capa_is_systemic ?? false,
    correctiveActionTaken: current?.immediate_corrective_action
      ?? current?.corrective_action
      ?? '',
    preventiveActionProposed: current?.preventive_action ?? '',
    rootCauseDraft: current?.capa_root_cause_draft ?? '',
    rootCauseDepth: current?.capa_root_cause_depth ?? '',
    evidenceText: (current?.capa_supporting_evidence_links ?? []).join('\n'),
    ownerEmail: owner ?? '',
    // A due date is a commitment, not a UI default. Require the investigator
    // to choose one when no canonical value exists.
    dueDate: current?.capa_due_date?.slice(0, 10) ?? '',
    monetaryImpact: current?.capa_monetary_impact != null
      ? String(current.capa_monetary_impact)
      : current?.capa_penalty_amount_inr != null
        ? String(current.capa_penalty_amount_inr)
      : verdictSeed?.penaltyAmountInr != null
        ? String(verdictSeed.penaltyAmountInr)
        : '',
    iapActionApplied: current?.capa_iap_action_applied ?? '',
    penaltyPointsApplied: current?.capa_penalty_points_applied != null
      ? String(current.capa_penalty_points_applied)
      : verdictSeed?.penaltyPoints != null
        ? String(verdictSeed.penaltyPoints)
        : '',
    customersAffected: String(current?.capa_customers_affected ?? 1),
    slaBreaches: current?.capa_sla_breaches ?? deriveSlaContext(panel),
  }
}

export function deriveCapaDepartment(category?: string | null, subcategory?: string | null): CapaDepartment {
  const value = `${category ?? ''} ${subcategory ?? ''}`.toLowerCase()
  if (/lab|report|test/.test(value)) return 'Lab'
  if (/logistic|pickup|delivery|transport/.test(value)) return 'Logistics'
  if (/billing|refund|payment|invoice/.test(value)) return 'Billing'
  if (/app|tech|digital|website/.test(value)) return 'Tech'
  if (/specialist|phlebot|sample|collection|prick/.test(value)) return 'Phlebotomy'
  return 'Other'
}

export function parseEvidenceLinks(value: string): { links: string[]; error: string | null } {
  const links = [...new Set(value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))]
  for (const link of links) {
    try {
      const url = new URL(link)
      if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error('protocol')
    } catch {
      return { links, error: `Evidence link must be an absolute http(s) URL: ${link}` }
    }
  }
  return { links, error: null }
}

export function validateCapaDraft(draft: CapaDraft): string[] {
  const errors: string[] = []
  if (!draft.correctiveActionTaken.trim()) errors.push('Corrective source context is required.')
  if (!draft.ownerEmail.trim() || !/^[^\s@]+@[^\s@]+$/.test(draft.ownerEmail)) errors.push('A valid CAPA owner email is required.')
  if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.dueDate)) errors.push('CAPA due date is required.')
  if (Boolean(draft.rootCauseDraft.trim()) !== Boolean(draft.rootCauseDepth)) {
    errors.push('Root-cause seed and depth must be supplied together.')
  }
  if (draft.rootCauseDraft.length > 500) errors.push('Root-cause seed must be 500 characters or fewer.')
  const evidence = parseEvidenceLinks(draft.evidenceText)
  if (evidence.error) errors.push(evidence.error)
  if (draft.monetaryImpact && (Number(draft.monetaryImpact) < 0 || !Number.isFinite(Number(draft.monetaryImpact)))) {
    errors.push('Monetary impact must be zero or greater.')
  }
  if (draft.penaltyPointsApplied && (!Number.isInteger(Number(draft.penaltyPointsApplied)) || Number(draft.penaltyPointsApplied) < 0)) {
    errors.push('Penalty points must be a non-negative whole number.')
  }
  if (!Number.isInteger(Number(draft.customersAffected)) || Number(draft.customersAffected) < 1 || Number(draft.customersAffected) > 100_000) {
    errors.push('Customers affected must be a whole number from 1 to 100,000.')
  }
  return errors
}
