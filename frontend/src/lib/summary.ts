/** Preserve decimal rates when displaying sentence-based summary bullets. */
export function summaryPoints(text: string): string[] {
  return Array.from(new Intl.Segmenter('en', { granularity: 'sentence' }).segment(text),
    part => part.segment.trim())
    // ICU joins "per 1000. 2 people"; separate those numeric sentences, not decimal rates.
    .flatMap(part => part.split(/(?<=\d\.)\s+(?=\d)/u)).filter(Boolean)
}
