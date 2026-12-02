import type { CasePanel } from '../api/types'

export function scopePanelToCase(
  panel: CasePanel | null | undefined,
  vocCaseId: number | undefined,
): CasePanel | null {
  if (!panel || vocCaseId == null) return null
  return panel.case.voc_case_id === vocCaseId ? panel : null
}
