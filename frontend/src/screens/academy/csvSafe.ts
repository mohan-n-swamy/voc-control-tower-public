/**
 * CSV formula injection prevention (RFC-4180 + OWASP A03:2021).
 *
 * Guard against cell injection: if a value starts with formula chars
 * (= + - @) or tab/CR, prefix with a single quote so spreadsheet tools
 * render it as text, not a formula/command.
 *
 * Applied to EVERY cell written to CSV/TSV exports across TrainingAcademy v1 (SEE).
 * Does NOT apply to:
 * - On-screen rendering (never quoted; display only)
 * - TSV paste content (tabs already replaced with spaces by toTsv)
 *
 * Gotchas:
 * - Single quote prefix is the CSV standard defense (Excel, Sheets, LibreOffice)
 * - Tabs/CR in TSV are already escaped by toTsv (spaces). This fn only blocks
 *   formula chars at start of cells.
 * - Normal double-quotes for RFC-4180 happen in csvCell; this fn wraps before that.
 * - Null/undefined → empty string (no quote needed).
 */

/**
 * Escape a single cell value against formula injection.
 * Coerces unknown types to string; prefixes = + - @ with single quote.
 * Safe to call on any value type.
 *
 * @param value - Cell value (string, number, null, undefined, etc.)
 * @returns String safe for CSV export (single quote prefix if needed)
 */
export function safeCsvCell(value: unknown): string {
  if (value === null || value === undefined) return ''
  const s = String(value).trim()
  if (s.length === 0) return s

  // Block formula injection: = + - @ at cell start.
  // Single-quote prefix is the CSV standard defense (Excel, Sheets, LibreOffice).
  if (/^[=+\-@]/.test(s)) return `'${s}`
  // Also block tab/CR at start (though toTsv should have caught them)
  if (/^[\t\r]/.test(s)) return `'${s}`

  return s
}

// ============================================================================
// ASSERTION (runnable proof)
// ============================================================================

/**
 * Unit assertion: verify safeCsvCell blocks known injection vectors.
 * Intended as a quick smoke test during development/CI.
 * Does NOT run automatically; caller must invoke explicitly.
 *
 * @throws if any assertion fails
 */
export function assertSafeCsvCell(): void {
  const tests: Array<[unknown, string]> = [
    // Formula injection (=cmd)
    ['=cmd("calc")', "'=cmd(\"calc\")"],
    // Plus/minus
    ['+1E9', "'+1E9"],
    ['-1E9', "'-1E9"],
    // At symbol (rare, but listed in OWASP)
    ['@shell', "'@shell"],
    // Mixed
    ['=A1+B1', "'=A1+B1"],
    // Normal values (no prefix)
    ['hello', 'hello'],
    ['123', '123'],
    ['user@example.com', 'user@example.com'], // @ not at start
    ['', ''],
    [null, ''],
    [undefined, ''],
    // Whitespace + formula
    ['  =calc', "'=calc"], // trim first, then check
    // Non-string types
    [42, '42'],
    [3.14, '3.14'],
    [false, 'false'],
  ]

  for (const [input, expected] of tests) {
    const result = safeCsvCell(input)
    if (result !== expected) {
      throw new Error(
        `safeCsvCell(${JSON.stringify(input)}) = ${JSON.stringify(result)}, ` +
        `expected ${JSON.stringify(expected)}`,
      )
    }
  }
}

// Run the assertion on module load (dev/test only; will not block production).
// Uncomment this line in __tests__/csvSafe.test.ts or CI scripts if you want it to run.
// assertSafeCsvCell()
