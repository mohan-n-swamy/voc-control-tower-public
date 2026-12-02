export interface RcaCompletionRecord {
  rca_complete_at?: string | null
  rca_disposition?: 'rca_sufficient' | 'needs_detailed_capa' | null
}

export function isRcaComplete(caseRecord: RcaCompletionRecord): boolean {
  return Boolean(caseRecord.rca_complete_at && caseRecord.rca_disposition)
}
