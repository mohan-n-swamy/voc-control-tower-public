/**
 * TrainingAcademy export helpers — Copy (TSV) + CSV + PNG (spec 068 / C25).
 *
 * PRD F7+F11: every table/view → copy-as-TSV AND download-CSV (full filtered
 * set). CSV carries legend footer + "as of" stamp (F18).
 * PRD F37 / ui-flow.md: PNG chart export at fixed 2x width, incl. legend +
 * "as of" stamp — for pasting into Slack/decks.
 *
 * Pure builders (csvCell / toCsv / toTsv / build* / PNG_SCALE) are
 * unit-tested under vitest node env. Browser helpers are verified by
 * typecheck + lint + vite build only (repo has no jsdom).
 *
 * Legend text comes from C15 LADDER_LEVELS (mirrors lld.md §11 legend_text).
 * As-of stamp comes from C16 formatLastSynced (IST). Never re-derive.
 *
 * No React. No PII logging (no console.*). No fetch. No new npm deps.
 * Consumed by: frontend/src/components/CopyExportButtons.tsx + any screen
 * that needs offline export helpers.
 */

import type { LadderLevelDefinition } from './ladder-levels'
import { safeCsvCell } from '../screens/academy/csvSafe'
import { LADDER_LEVELS } from './ladder-levels'
import { formatLastSynced } from './academy-sync'

/** Cell accepted by CSV/TSV builders. null/undefined → empty string. */
export type CellValue = string | number | null | undefined

/**
 * Fixed PNG scale factor. Locked by ui-flow.md line 42 + architecture.md
 * responsive contract: "PNG export renders at fixed 2x width regardless of
 * viewport." Do not change; do not read from CSS.
 */
export const PNG_SCALE = 2

/** RFC-4180-ish cell escape: quote when needed; double inner quotes. */
/** RFC-4180-ish cell escape: quote when needed; double inner quotes; block formula injection. */
export function csvCell(value: CellValue): string {
  const safe = safeCsvCell(value)
  if (/[",\n\r]/.test(safe)) return `"${safe.replace(/"/g, '""')}"`
  return safe
}

/** Join a matrix into a CSV document body (CRLF row sep, comma col sep). */
export function toCsv(matrix: CellValue[][]): string {
  return matrix.map((row) => row.map(csvCell).join(',')).join('\r\n')
}

/**
 * Join a matrix into a TSV string (LF row sep, tab col sep).
 * Each cell is first run through safeCsvCell (formula-injection guard — prefixes
 * a leading = + - @ with a quote), THEN tabs/line breaks are replaced with spaces
 * so one logical cell cannot create a new pasted row/column. Null → ''.
 * (sec-review 2026-07-18: TSV copy path previously skipped the formula guard —
 * a =cmd() cell pasted into Excel would execute. Now shares safeCsvCell with CSV.)
 */
export function toTsv(matrix: CellValue[][]): string {
  return matrix
    .map((row) =>
      row
        .map((c) => safeCsvCell(c).replace(/[\t\r\n]+/g, ' '))
        .join('\t'),
    )
    .join('\n')
}

/**
 * Legend footer lines for CSV (F18). Each line is a `# …` comment-style row
 * so spreadsheet tools treat them as free text, not columns.
 * Levels default to C15 LADDER_LEVELS (5 rungs, best-first by sort_order).
 */
export function buildLegendFooterLines(
  levels: LadderLevelDefinition[] = LADDER_LEVELS,
): string[] {
  const sorted = [...levels].sort((a, b) => a.sort_order - b.sort_order)
  const lines: string[] = ['# TrainingAcademy ladder legend']
  for (const l of sorted) {
    lines.push(`# ${l.level}: ${l.description}`)
  }
  return lines
}

/**
 * Single "as of" footer line. Uses C16 formatLastSynced so the stamp matches
 * SyncTimestamp on screen (no drift). Null/invalid → "as of —".
 */
export function buildAsOfFooterLine(
  asOf: string | null | undefined,
): string {
  return `# as of ${formatLastSynced(asOf)}`
}

/**
 * Full CSV document: header + data rows + blank line + legend + as-of.
 * PRD F7+F11 + F18. Always ends with a trailing CRLF.
 */
export function buildCsvDocument(
  headers: string[],
  rows: CellValue[][],
  asOf?: string | null,
  levels?: LadderLevelDefinition[],
): string {
  const body = toCsv([headers, ...rows])
  const footer = [
    '',
    ...buildLegendFooterLines(levels),
    buildAsOfFooterLine(asOf),
  ].join('\r\n')
  return `${body}\r\n${footer}\r\n`
}

/**
 * TSV document for clipboard copy: headers + data only (no legend).
 * Spec.md: "direct paste into Sheets/Slack" — legend is for CSV/PNG only.
 */
export function buildTsvDocument(
  headers: string[],
  rows: CellValue[][],
): string {
  return toTsv([headers, ...rows])
}

/**
 * Write plain text to the system clipboard. Returns true on success.
 * Browser-only; returns false when clipboard API is missing / rejects.
 * Never logs the payload (PII-safe).
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (
    typeof navigator === 'undefined' ||
    !navigator.clipboard ||
    typeof navigator.clipboard.writeText !== 'function'
  ) {
    return false
  }
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/**
 * Trigger a same-origin blob download via a temporary <a download>.
 * Browser-only. No-op when document is undefined (SSR / node import).
 */
export function triggerBlobDownload(filename: string, blob: Blob): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // Revoke after a tick so the browser can start the download.
  setTimeout(() => {
    URL.revokeObjectURL(url)
  }, 1000)
}

/** Ensure filename ends with the given extension (case-sensitive). */
export function withExtension(filename: string, ext: string): string {
  const e = ext.startsWith('.') ? ext : `.${ext}`
  return filename.endsWith(e) ? filename : `${filename}${e}`
}

/**
 * Download a CSV of the full filtered set with legend + as-of footer.
 * PRD F7+F11. MIME: text/csv;charset=utf-8.
 */
export function downloadCsvFile(
  filename: string,
  headers: string[],
  rows: CellValue[][],
  asOf?: string | null,
  levels?: LadderLevelDefinition[],
): void {
  const name = withExtension(filename, '.csv')
  const content = buildCsvDocument(headers, rows, asOf, levels)
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8' })
  triggerBlobDownload(name, blob)
}

/** Copy headers+rows as TSV to the clipboard. Returns success boolean. */
export async function copyTsv(
  headers: string[],
  rows: CellValue[][],
): Promise<boolean> {
  return copyTextToClipboard(buildTsvDocument(headers, rows))
}

/**
 * Inline every computed style from src onto dst (and children, recursively).
 * Required so a detached clone still paints when serialised into an SVG
 * foreignObject (design/Dashboard.html inlStyles).
 */
function inlineComputedStyles(src: Element, dst: Element): void {
  if (typeof getComputedStyle === 'undefined') return
  const cs = getComputedStyle(src)
  let cssText = ''
  for (let i = 0; i < cs.length; i++) {
    const prop = cs.item(i)
    if (!prop) continue
    cssText += `${prop}:${cs.getPropertyValue(prop).replace(/"/g, "'")};`
  }
  ;(dst as HTMLElement).setAttribute('style', cssText)
  const srcKids = src.children
  const dstKids = dst.children
  const n = Math.min(srcKids.length, dstKids.length)
  for (let i = 0; i < n; i++) {
    inlineComputedStyles(srcKids[i], dstKids[i])
  }
}

/** PNG caption "a · b · c", dropping empty parts. */
export const captionOf = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(' · ')

/** Filename-safe join of the parts. */
export const pngFilename = (...parts: string[]) => parts.join('-').replace(/[^a-zA-Z0-9._-]+/g, '_')

/** Safari will not rasterise a canvas above 16,777,216 pixels in area (4096×4096). */
const MAX_CANVAS_PIXELS = 16_777_216
/** The cap leaves 5% for the crop pad and the caption strip, which are added after scaling. */
const CANVAS_BUDGET = MAX_CANVAS_PIXELS * 0.95
/** Even margin, in CSS px, left around the content of a tight export. */
const TIGHT_PAD = 12

/** Longest side iOS Safari will rasterise; a longer canvas fails silently like an oversized one. */
const MAX_CANVAS_SIDE = 8192

/**
 * Size of the final image: unchanged when it fits, else scaled down (aspect kept) until its area
 * is within MAX_CANVAS_PIXELS and its longest side within MAX_CANVAS_SIDE.
 */
export function fitCanvasSize(w: number, h: number): { w: number; h: number } {
  const s = Math.min(1, Math.sqrt(MAX_CANVAS_PIXELS / Math.max(1, w * h)), MAX_CANVAS_SIDE / Math.max(w, h))
  return s >= 1 ? { w, h } : { w: Math.floor(w * s), h: Math.floor(h * s) }
}

/** cv, or a scaled-down copy when the crop pad and caption took it past the canvas limits. */
function fitCanvas(cv: HTMLCanvasElement): HTMLCanvasElement {
  const { w, h } = fitCanvasSize(cv.width, cv.height)
  if (w === cv.width && h === cv.height) return cv
  const out = document.createElement('canvas')
  out.width = w
  out.height = h
  const o = out.getContext('2d')
  if (!o) return cv
  o.drawImage(cv, 0, 0, w, h)
  return out
}

/** Scale for a tight export: PNG_SCALE, lowered only when the canvas would pass CANVAS_BUDGET. */
export function pngScale(width: number, height: number): number {
  return Math.min(PNG_SCALE, Math.sqrt(CANVAS_BUDGET / Math.max(1, width * height)))
}

/** Width that shows every horizontal scroller in full: the element's width plus the largest overflow. */
export function captureWidth(width: number, scrollers: { scrollWidth: number; clientWidth: number }[]): number {
  return Math.round(width + Math.max(0, ...scrollers.map(s => s.scrollWidth - s.clientWidth)))
}

/**
 * Box of the pixels that differ from the top-left pixel by more than tol on any channel, so a
 * tight export can drop the empty margin. Null when every pixel matches (blank image).
 */
export function contentBounds(data: ArrayLike<number>, w: number, h: number, tol = 8):
  { left: number; top: number; right: number; bottom: number } | null {
  const r0 = data[0], g0 = data[1], b0 = data[2]
  let left = w, top = h, right = -1, bottom = -1
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4
      if (Math.abs(data[i] - r0) > tol || Math.abs(data[i + 1] - g0) > tol || Math.abs(data[i + 2] - b0) > tol) {
        if (x < left) left = x
        if (x > right) right = x
        if (y < top) top = y
        bottom = y
      }
    }
  }
  return right < 0 ? null : { left, top, right, bottom }
}

/**
 * Widen the live element until no horizontal scroller inside it is cut: a clone paints only a
 * scroller's visible slice. Returns the laid-out width. The caller restores el.style.width.
 */
function widenForScrollers(el: HTMLElement): number {
  const scrollers = Array.from(el.querySelectorAll<HTMLElement>('*'))
    .filter(n => /auto|scroll/.test(getComputedStyle(n).overflowX))
  const w = el.getBoundingClientRect().width
  const fullW = captureWidth(w, scrollers)
  if (fullW > Math.round(w)) el.style.width = `${fullW}px`
  return Math.max(fullW, el.scrollWidth)
}

/** Copy of cv cut to its content plus pad pixels on every side, in the background colour. */
function cropToContent(cv: HTMLCanvasElement, pad: number): HTMLCanvasElement {
  const ctx = cv.getContext('2d')
  if (!ctx) return cv
  const { data } = ctx.getImageData(0, 0, cv.width, cv.height)
  const b = contentBounds(data, cv.width, cv.height)
  if (!b) return cv
  const w = b.right - b.left + 1, h = b.bottom - b.top + 1
  const out = document.createElement('canvas')
  out.width = w + pad * 2
  out.height = h + pad * 2
  const o = out.getContext('2d')
  if (!o) return cv
  o.fillStyle = `rgb(${data[0]},${data[1]},${data[2]})`
  o.fillRect(0, 0, out.width, out.height)
  o.drawImage(cv, b.left, b.top, w, h, pad, pad, w, h)
  return out
}

/** The Latin @font-face blocks of a Google Fonts stylesheet; Google labels each block with its subset. */
export function latinFontFaces(css: string): string[] {
  return css.split('/* ').filter(b => b.startsWith('latin */')).map(b => b.slice('latin */'.length).trim())
}

/** Google Fonts stylesheets the page loads: <link> sheets and @import rules in bundled sheets. */
function pageFontCssUrls(): string[] {
  const urls = new Set<string>()
  for (const sheet of Array.from(document.styleSheets)) {
    if (sheet.href) urls.add(sheet.href)
    try {
      for (const rule of Array.from(sheet.cssRules)) if (rule instanceof CSSImportRule) urls.add(rule.href)
    } catch { /* cross-origin sheet: its rules cannot be read; its href is enough */ }
  }
  return [...urls].filter(u => u.startsWith('https://fonts.googleapis.com/'))
}

const blobToDataUrl = (b: Blob) => new Promise<string>((resolve, reject) => {
  const r = new FileReader()
  r.onload = () => resolve(String(r.result))
  r.onerror = () => reject(r.error)
  r.readAsDataURL(b)
})

let fontCss: Promise<string> | null = null
/** The page's Latin @font-face rules with every font file inlined as a data URL. Built once per page. */
function embeddedFontCss(): Promise<string> {
  const ok = (r: Response) => { if (!r.ok) throw new Error(`font_fetch_${r.status}`); return r }
  fontCss ??= Promise.all(pageFontCssUrls().map(u => fetch(u).then(ok).then(r => r.text())))
    .then(async sheets => {
      const files = new Map<string, Promise<string>>()
      const inline = (u: string) => {
        if (!files.has(u)) files.set(u, fetch(u).then(ok).then(r => r.blob()).then(blobToDataUrl))
        return files.get(u) as Promise<string>
      }
      const faces = await Promise.all(latinFontFaces(sheets.join('\n')).map(async f => {
        const m = f.match(/url\(([^)]+)\)/)
        return m ? f.replace(m[1], await inline(m[1])) : f
      }))
      if (!faces.length) throw new Error('font_no_latin_faces')
      return faces.join('\n')
    })
    .catch(() => { fontCss = null; return '' }) // offline or blocked: the export keeps the fallback font
  return fontCss
}

/** Words of text packed into lines no wider than maxWidth, as measured by ctx. */
export function wrapLines(text: string, maxWidth: number, measure: (s: string) => number): string[] {
  const lines: string[] = []
  let line = ''
  for (const word of text.split(' ')) {
    const next = line ? `${line} ${word}` : word
    if (line && measure(next) > maxWidth) { lines.push(line); line = word } else line = next
  }
  if (line) lines.push(line)
  return lines
}

/**
 * Copy of cv with the caption drawn under it, left-aligned with the content at pad. Canvas text,
 * so it can never carry markup, and it uses the page's loaded fonts.
 */
function withCaption(cv: HTMLCanvasElement, text: string, pad: number, scale: number, color: string): HTMLCanvasElement {
  const probe = cv.getContext('2d')
  if (!probe) return cv
  const font = `500 ${11 * scale}px Montserrat, system-ui, sans-serif`
  const lineH = Math.round(15 * scale)
  probe.font = font
  const lines = wrapLines(text, cv.width - pad * 2, s => probe.measureText(s).width)
  const bg = probe.getImageData(0, 0, 1, 1).data
  const out = document.createElement('canvas')
  out.width = cv.width
  out.height = cv.height + lines.length * lineH + pad
  const o = out.getContext('2d')
  if (!o) return cv
  o.fillStyle = `rgb(${bg[0]},${bg[1]},${bg[2]})`
  o.fillRect(0, 0, out.width, out.height)
  o.drawImage(cv, 0, 0)
  o.font = font
  o.fillStyle = color
  o.textBaseline = 'top'
  lines.forEach((l, i) => o.fillText(l, pad, cv.height + i * lineH))
  return out
}

/**
 * Deep-clone an element, re-drawing every <canvas> so Chart.js pixels survive
 * cloneNode (which otherwise yields blank canvases). Form values are copied so the
 * image shows what is typed, and [data-png-skip] nodes (the export button itself)
 * are dropped after the style walk, which pairs src and dst children by index.
 */
function cloneWithCanvasPixels(src: HTMLElement): HTMLElement {
  const clone = src.cloneNode(true) as HTMLElement
  const srcCanvases = src.querySelectorAll('canvas')
  const dstCanvases = clone.querySelectorAll('canvas')
  srcCanvases.forEach((sc, i) => {
    const dc = dstCanvases[i]
    if (!dc) return
    dc.width = sc.width
    dc.height = sc.height
    const ctx = dc.getContext('2d')
    if (ctx) ctx.drawImage(sc, 0, 0)
  })
  if (src instanceof HTMLCanvasElement && clone instanceof HTMLCanvasElement) {
    clone.width = src.width
    clone.height = src.height
    const ctx = clone.getContext('2d')
    if (ctx) ctx.drawImage(src, 0, 0)
  }
  inlineComputedStyles(src, clone)
  const srcFields = src.querySelectorAll<HTMLInputElement | HTMLSelectElement>('input, select')
  const dstFields = clone.querySelectorAll<HTMLInputElement | HTMLSelectElement>('input, select')
  srcFields.forEach((sf, i) => {
    const df = dstFields[i]
    if (!df) return
    if (sf instanceof HTMLSelectElement && df instanceof HTMLSelectElement) {
      Array.from(df.options).forEach((o, j) => o.toggleAttribute('selected', j === sf.selectedIndex))
    } else df.setAttribute('value', sf.value)
  })
  clone.querySelectorAll('[data-png-skip]').forEach(n => n.remove())
  return clone
}

/**
 * Append a plain-text legend + as-of strip under the chart in PNG. Text is
 * assigned with textContent, never parsed as HTML: optional live legend data
 * and the sync stamp therefore cannot inject markup into the foreignObject.
 * Uses C15 level names/descriptions + C16 as-of stamp (F37 + F18).
 */
function appendPngFooter(
  parent: HTMLElement,
  asOf: string | null | undefined,
  levels: LadderLevelDefinition[],
  // Resolved against the LIVE document by the caller. The CSS system colours
  // (Canvas / CanvasText / GrayText) cannot be used here: this DOM is
  // serialised into an <foreignObject> and is detached, so they fall back to
  // UA defaults — black text on white — regardless of the viewer's theme.
  theme: { background: string; text: string; border: string },
): void {
  const sorted = [...levels].sort((a, b) => a.sort_order - b.sort_order)
  const legend = sorted
    .map((l) => `${l.level}: ${l.description}`)
    .join('  ·  ')
  const asOfLine = `as of ${formatLastSynced(asOf)}`
  const footer = document.createElement('div')
  footer.style.cssText = [
    'font-family:Montserrat,system-ui,sans-serif',
    'font-size:11px',
    `color:${theme.text}`,
    'padding:8px 10px 0',
    'line-height:1.4',
    `border-top:1px solid ${theme.border}`,
    'margin-top:8px',
    `background:${theme.background}`,
  ].join(';')
  const heading = document.createElement('div')
  heading.style.cssText = 'font-weight:700;letter-spacing:.06em;font-size:9.5px;margin-bottom:3px'
  heading.textContent = 'LADDER'
  const legendLine = document.createElement('div')
  legendLine.textContent = legend
  const asOfEl = document.createElement('div')
  asOfEl.style.cssText = 'margin-top:4px;font-weight:600'
  asOfEl.textContent = asOfLine
  footer.append(heading, legendLine, asOfEl)
  parent.appendChild(footer)
}

/** A4 portrait at 96 CSS-dpi (210×297 mm). Used when page:'a4-portrait'. */
export const A4_PORTRAIT_CSS = { width: 794, height: 1123 } as const

/**
 * Rasterise an HTMLElement to a PNG download at PNG_SCALE × size.
 * Port of design/Dashboard.html snapPNG, plus optional legend + as-of footer (F37).
 *
 * Browser-only. Rejects (Promise) when canvas/document APIs are unavailable
 * or the image fails to load. Never logs element contents (PII-safe).
 *
 * @param el        Live DOM node (chart card / KPI block)
 * @param filename  Base name; `.png` appended if missing
 * @param opts.asOf Wire last_synced_at for the footer stamp
 * @param opts.levels Optional live legend levels (default LADDER_LEVELS)
 * @param opts.footer false = pure snapshot (no TrainingAcademy ladder strip). Use for
 *   non-TrainingAcademy surfaces (Golden Flow funnel). Default true keeps F37 contract.
 * @param opts.page 'a4-portrait' scales the snapshot to fit one A4 portrait
 *   sheet (white margins). Content is letterboxed; never cropped. Before
 *   snapshotting, the live element is probed at several layout widths and the
 *   width whose laid-out height best matches the A4 aspect is used — this
 *   maximises the draw scale, i.e. the printed font size. The element's own
 *   style is restored before returning (same JS task, no paint flicker).
 */
export function downloadElementAsPng(
  el: HTMLElement,
  filename: string,
  opts?: {
    asOf?: string | null
    levels?: LadderLevelDefinition[]
    footer?: boolean
    page?: 'a4-portrait'
    /** Keep fixed page chrome and grid columns at their current width. */
    reflow?: boolean
    /**
     * Share-ready crop (Golden Flow panels): the element's own frame is dropped, the empty
     * margin is cut to an even pad, scrolling tables are widened to show in full, and the
     * scale drops below PNG_SCALE only when the canvas would be too big for Safari.
     */
    tight?: boolean
    /** One plain-text line under the image: what it shows (view, period, scope). */
    caption?: string
  },
): Promise<void> {
  return new Promise((resolve, reject) => {
    if (typeof document === 'undefined' || typeof Image === 'undefined') {
      reject(new Error('png_unavailable'))
      return
    }
    const withFooter = opts?.footer !== false
    const pageA4 = opts?.page === 'a4-portrait'
    const margin = 28 // ~7.5mm @ 96dpi
    // Footer strip height (matches appendPngFooter padding + 3 lines).
    const footerH = withFooter ? 64 : 0

    let width = 1
    let height = 1
    let clone: HTMLElement
    // Every width set on the live element below is put back in finally, whatever throws.
    const restoreWidth = el.style.width
    try {
      if (pageA4) {
        // Probe several layout widths on the LIVE element and keep the one whose
        // reflowed height best matches the A4 aspect ratio. A wider snapshot
        // means the draw scale (and with it every printed font) stays larger.
        // All probes run in this one synchronous task, so nothing ever paints.
        const fitW = A4_PORTRAIT_CSS.width - margin * 2
        const fitH = A4_PORTRAIT_CSS.height - margin * 2
        const naturalW = Math.max(1, Math.round(el.getBoundingClientRect().width))
        const candidates = opts?.reflow === false ? [naturalW] : [...new Set([fitW, 850, 950, 1050, 1150, 1250, naturalW])]
        let bestS = -1
        let bestW = naturalW
        let bestFullW = naturalW
        let bestH = Math.max(1, Math.round(el.getBoundingClientRect().height))
        for (const w of candidates) {
          el.style.width = `${w}px`
          // Content that cannot shrink (a min-width table) overflows a narrow probe; measure what
          // is actually laid out, or the overflow is cut from the sheet.
          const fullW = Math.max(w, el.scrollWidth)
          const h = Math.max(1, Math.round(el.getBoundingClientRect().height))
          const s = Math.min(fitW / fullW, fitH / (h + footerH))
          if (s > bestS) {
            bestS = s
            bestW = w
            bestFullW = fullW
            bestH = h
          }
        }
        el.style.width = `${bestW}px` // held until the clone is made
        width = bestFullW
        height = bestH + footerH
        if (opts?.tight) {
          // A scroller (the Sankey, a month table) still shows only its visible slice at bestW.
          const fullW = widenForScrollers(el)
          if (fullW > width) {
            width = fullW
            height = Math.max(1, Math.round(el.getBoundingClientRect().height)) + footerH
          }
        }
      } else {
        if (opts?.tight) widenForScrollers(el)
        const rect = el.getBoundingClientRect()
        width = Math.max(1, Math.round(rect.width))
        height = Math.max(1, Math.round(rect.height) + footerH)
      }
      clone = cloneWithCanvasPixels(el)
    } finally {
      el.style.width = restoreWidth
    }
    clone.style.margin = '0'
    clone.style.width = `${width}px`
    clone.style.boxSizing = 'border-box'
    if (opts?.tight) {
      // The card frame means nothing once the panel is pasted on its own. Every border longhand
      // goes, logical ones included: border-inline-* / border-block-* come later in the inlined
      // style and would win over a plain border reset.
      Array.from(clone.style)
        .filter(p => /^border-(?!collapse|spacing)|^box-shadow$/.test(p))
        .forEach(p => clone.style.removeProperty(p))
      // A table's computed height includes its caption. Re-applied as CSS height it goes to the
      // rows alone, so each row grows by its share of the caption and the last rows fall out of
      // the box. Tables size themselves.
      clone.querySelectorAll<HTMLElement>('table, thead, tbody, tfoot, tr, td, th, caption').forEach(n => {
        n.style.removeProperty('height')
        n.style.removeProperty('block-size')
      })
    }

    // Resolve the real page background BEFORE serialising. The wrapper used to
    // be set to the CSS system colour `Canvas`, but the export DOM lives inside
    // a serialised <foreignObject> and is detached from the document, so
    // `Canvas` falls back to the UA default — white. In dark mode that painted
    // white swathes behind a dark card, and since the PNG rasterises the live
    // DOM the export reproduced them faithfully.
    //
    // Sample the element's own painted background first, then walk up to the
    // nearest ancestor that actually paints one. Both are computed against the
    // LIVE document, so the export matches whatever the viewer is looking at.
    const resolveBackground = (node: HTMLElement): string => {
      const transparent = (c: string) =>
        !c || c === 'transparent' || c === 'rgba(0, 0, 0, 0)'
      let cur: HTMLElement | null = node
      while (cur) {
        const bg = getComputedStyle(cur).backgroundColor
        if (!transparent(bg)) return bg
        cur = cur.parentElement
      }
      // Nothing in the chain paints: fall back to the document background.
      const rootBg = getComputedStyle(document.documentElement).backgroundColor
      return transparent(rootBg) ? '#ffffff' : rootBg
    }
    const pageBackground = resolveBackground(el)
    // Text and rule colours come from the live element too, so the footer strip
    // matches the card it is attached to in either theme.
    const liveStyle = getComputedStyle(el)
    const pngTheme = {
      background: pageBackground,
      text: liveStyle.color || '#333333',
      border: liveStyle.borderColor && liveStyle.borderColor !== 'rgba(0, 0, 0, 0)'
        ? liveStyle.borderColor
        : liveStyle.color || '#cccccc',
    }

    const levels = opts?.levels ?? LADDER_LEVELS
    const NS = 'http://www.w3.org/2000/svg'
    const svg = document.createElementNS(NS, 'svg')
    svg.setAttribute('width', String(width))
    svg.setAttribute('height', String(height))
    svg.setAttribute('xmlns', NS)

    const fo = document.createElementNS(NS, 'foreignObject')
    fo.setAttribute('width', '100%')
    fo.setAttribute('height', '100%')

    const wrap = document.createElement('div')
    wrap.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml')
    wrap.style.width = `${width}px`
    wrap.style.background = pageBackground
    wrap.style.boxSizing = 'border-box'
    wrap.appendChild(clone)
    if (withFooter) appendPngFooter(wrap, opts?.asOf, levels, pngTheme)

    fo.appendChild(wrap)
    svg.appendChild(fo)

    const img = new Image()
    img.onload = () => {
      try {
        const cv = document.createElement('canvas')
        const ctx = cv.getContext('2d')
        if (!ctx) {
          reject(new Error('png_no_ctx'))
          return
        }

        if (pageA4) {
          // One A4 portrait sheet @ PNG_SCALE. Content scaled to fit with margin;
          // never crops. White paper background.
          const pageW = A4_PORTRAIT_CSS.width
          const pageH = A4_PORTRAIT_CSS.height
          const fitW = pageW - margin * 2
          const fitH = pageH - margin * 2
          const s = Math.min(fitW / width, fitH / height)
          const drawW = width * s
          const drawH = height * s
          const ox = (pageW - drawW) / 2
          const oy = (pageH - drawH) / 2
          cv.width = pageW * PNG_SCALE
          cv.height = pageH * PNG_SCALE
          ctx.scale(PNG_SCALE, PNG_SCALE)
          ctx.fillStyle = '#ffffff'
          ctx.fillRect(0, 0, pageW, pageH)
          ctx.drawImage(img, 0, 0, width, height, ox, oy, drawW, drawH)
          if (opts?.caption) {
            ctx.font = '500 9px Montserrat, system-ui, sans-serif'
            ctx.fillStyle = pngTheme.text
            ctx.textBaseline = 'bottom'
            ctx.fillText(opts.caption, margin, pageH - 8, pageW - margin * 2)
          }
        } else {
          // Fixed 2x regardless of viewport (ui-flow.md line 42). A tight export goes below 2x
          // only when the canvas would be too big for Safari.
          const scale = opts?.tight ? pngScale(width, height) : PNG_SCALE
          cv.width = Math.floor(width * scale)
          cv.height = Math.floor(height * scale)
          ctx.scale(scale, scale)
          // Flood-fill with the SAME background the wrapper used. Hardcoding
          // white here turned every transparent pixel white, which is how a
          // dark-mode export ended up with white swathes even after the card
          // itself painted dark.
          ctx.fillStyle = pageBackground
          ctx.fillRect(0, 0, width, height)
          ctx.drawImage(img, 0, 0, width, height)
        }

        let out = cv
        if (opts?.tight && !pageA4) {
          const scale = pngScale(width, height), pad = Math.round(TIGHT_PAD * scale)
          out = cropToContent(cv, pad)
          if (opts.caption) out = withCaption(out, opts.caption, pad, scale, pngTheme.text)
          out = fitCanvas(out)
        }
        out.toBlob((blob) => {
          if (!blob) {
            reject(new Error('png_blob_failed'))
            return
          }
          triggerBlobDownload(withExtension(filename, '.png'), blob)
          resolve()
        }, 'image/png')
      } catch (err) {
        reject(err instanceof Error ? err : new Error('png_render_failed'))
      }
    }
    img.onerror = () => reject(new Error('png_image_load_failed'))
    // A tight export carries the page's web fonts. An SVG image cannot reach them, and the
    // fallback font has other metrics, so headings wrap and table rows grow past their box.
    ;(opts?.tight ? embeddedFontCss() : Promise.resolve('')).then(css => {
      try {
        if (css) {
          const style = document.createElement('style')
          style.textContent = css
          wrap.insertBefore(style, wrap.firstChild)
        }
        img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(svg))
      } catch (err) {
        reject(err instanceof Error ? err : new Error('png_serialize_failed'))
      }
    }, reject)
  })
}
