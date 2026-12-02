/**
 * summaryClip — extract a short BLUF from a full Sonnet narrative summary.
 *
 * Wire shape (B19/B5/B9): `case.summary` returns the raw 5-paragraph LLM
 * output with markdown section headings (## Context / ## What Happened / …),
 * often 1500+ chars. That's the right surface for §5 of the case page, but
 * it's unfit for kanban cards and search-result rows where the user gets
 * ~2 lines of space.
 *
 * Strategy: if the summary opens with a markdown heading, drop the heading
 * and keep only the first paragraph of the first section (typically the
 * "Context" body). Otherwise treat the whole input as the BLUF. Cap at
 * 160 chars and append an ellipsis when truncated. Null/empty → friendly
 * fallback so the consumer never has to write its own guard.
 */
export function clipSummary(s: string | null | undefined): string {
  if (!s || !s.trim()) return 'No summary available.'

  let body = s.trim()

  // Strip a leading markdown heading (## or # …) and pull the first non-empty
  // paragraph that follows. Headings may repeat (## Context / ## What
  // Happened) — we stop at the first blank line OR the next heading.
  if (/^#{1,6}\s/.test(body)) {
    const lines = body.split('\n')
    const para: string[] = []
    let seenContent = false
    for (const line of lines) {
      const trimmed = line.trim()
      if (/^#{1,6}\s/.test(trimmed)) {
        if (seenContent) break
        continue // skip the heading line itself
      }
      if (!trimmed) {
        if (seenContent) break
        continue // skip leading blanks between heading and body
      }
      seenContent = true
      para.push(trimmed)
    }
    body = para.join(' ').trim() || s.trim()
  }

  // Collapse internal whitespace so card layout stays tight.
  body = body.replace(/\s+/g, ' ')

  if (body.length <= 160) return body
  return body.slice(0, 159).trimEnd() + '…'
}
