import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { LADDER_LEVELS } from '../ladder-levels'
import {
  PNG_SCALE,
  buildAsOfFooterLine,
  buildCsvDocument,
  buildLegendFooterLines,
  buildTsvDocument,
  captureWidth,
  contentBounds,
  fitCanvasSize,
  csvCell,
  latinFontFaces,
  pngScale,
  wrapLines,
  toCsv,
  toTsv,
  withExtension,
} from '../export-utils'

describe('PNG_SCALE (ui-flow.md fixed 2x)', () => {
  it('locks the PNG scale factor at 2', () => {
    expect(PNG_SCALE).toBe(2)
  })
})

describe('contentBounds (T-26 tight crop)', () => {
  // w×h RGBA image in the background colour, with the given pixels painted dark.
  const image = (w: number, h: number, dark: [number, number][]) => {
    const d = new Uint8ClampedArray(w * h * 4).fill(255)
    for (const [x, y] of dark) d.set([20, 20, 20, 255], (y * w + x) * 4)
    return d
  }
  it('returns the box of the pixels that differ from the background', () => {
    expect(contentBounds(image(10, 8, [[3, 2], [7, 5], [4, 6]]), 10, 8)).toEqual({ left: 3, top: 2, right: 7, bottom: 6 })
  })
  it('ignores differences within the tolerance (antialiasing on the background)', () => {
    const d = image(4, 4, [[1, 1]])
    d.set([250, 250, 250, 255], (3 * 4 + 3) * 4)
    expect(contentBounds(d, 4, 4)).toEqual({ left: 1, top: 1, right: 1, bottom: 1 })
  })
  it('is null for a blank image', () => {
    expect(contentBounds(image(5, 5, []), 5, 5)).toBeNull()
  })
})

describe('latinFontFaces (T-26 fonts in the image)', () => {
  it('keeps only the Latin faces of a Google Fonts stylesheet', () => {
    const css = `/* cyrillic */
@font-face { font-family: 'Montserrat'; src: url(https://g/c.woff2) format('woff2'); }
/* latin-ext */
@font-face { font-family: 'Montserrat'; src: url(https://g/le.woff2) format('woff2'); }
/* latin */
@font-face { font-family: 'Montserrat'; src: url(https://g/l.woff2) format('woff2'); }
`
    expect(latinFontFaces(css)).toEqual([`@font-face { font-family: 'Montserrat'; src: url(https://g/l.woff2) format('woff2'); }`])
  })
})

describe('wrapLines (T-26 caption)', () => {
  const measure = (t: string) => t.length * 10
  it('packs words into lines no wider than the limit', () => {
    expect(wrapLines('Golden Flow · Path to 91% · Sep 2026', 130, measure)).toEqual(['Golden Flow ·', 'Path to 91% ·', 'Sep 2026'])
  })
  it('keeps a short caption on one line and never drops an over-long word', () => {
    expect(wrapLines('Golden Flow', 500, measure)).toEqual(['Golden Flow'])
    expect(wrapLines('supercalifragilistic word', 50, measure)).toEqual(['supercalifragilistic', 'word'])
  })
})

describe('captureWidth (T-26 wide tables)', () => {
  it('adds the largest horizontal overflow so every column is captured', () => {
    expect(captureWidth(1100, [{ scrollWidth: 1272, clientWidth: 1068 }, { scrollWidth: 300, clientWidth: 280 }])).toBe(1304)
  })
  it('keeps the width when nothing overflows', () => {
    expect(captureWidth(1100.4, [])).toBe(1100)
    expect(captureWidth(900, [{ scrollWidth: 500, clientWidth: 500 }])).toBe(900)
  })
})

describe('fitCanvasSize (T-26 final image within Safari limits)', () => {
  it('leaves an image that fits unchanged', () => {
    expect(fitCanvasSize(2796, 1010)).toEqual({ w: 2796, h: 1010 })
  })
  it('shrinks the final image, crop pad and caption included, to the area and side limits', () => {
    // Grok pass 2: a 3-line caption on the 570x7867 page, and a 360x11500 panel.
    for (const [w, h] of [[1120, 14984], [754, 22694], [4000, 4500]]) {
      const f = fitCanvasSize(w, h)
      expect(f.w * f.h, `${w}x${h}`).toBeLessThanOrEqual(16_777_216)
      expect(Math.max(f.w, f.h), `${w}x${h}`).toBeLessThanOrEqual(8192)
      expect(Math.abs(f.w / f.h - w / h), `${w}x${h} aspect`).toBeLessThan(0.01)
    }
  })
})

describe('pngScale (T-26 Safari canvas limit)', () => {
  it('stays at PNG_SCALE for a normal panel', () => {
    expect(pngScale(1300, 600)).toBe(PNG_SCALE)
  })
  it('keeps the rounded canvas, crop pad and caption within 16,777,216 pixels', () => {
    // 570×7867 is the case Grok found: rounding each side pushed the old cap over the limit.
    for (const [w, h] of [[570, 7867], [1300, 4000], [2633 / 2, 6375 / 2], [1408, 12000]]) {
      const s = pngScale(w, h)
      expect(s, `${w}x${h}`).toBeLessThan(PNG_SCALE)
      const pad = Math.round(12 * s), captionBand = 2 * Math.round(15 * s) + pad
      expect(Math.floor(w * s + 2 * pad) * Math.floor(h * s + 2 * pad + captionBand), `${w}x${h}`).toBeLessThanOrEqual(16_777_216)
    }
  })
})

describe('csvCell', () => {
  it('renders null/undefined as empty string', () => {
    expect(csvCell(null)).toBe('')
    expect(csvCell(undefined)).toBe('')
    expect(csvCell(0)).toBe('0')
    expect(csvCell('ok')).toBe('ok')
  })

  it('quotes cells that contain comma, quote, or newline', () => {
    expect(csvCell('a,b')).toBe('"a,b"')
    expect(csvCell('say "hi"')).toBe('"say ""hi"""')
    expect(csvCell('line1\nline2')).toBe('"line1\nline2"')
  })
})

describe('toCsv / toTsv', () => {
  it('joins CSV with commas and CRLF', () => {
    expect(
      toCsv([
        ['Name', 'Code'],
        ['Ada', 'E1'],
      ]),
    ).toBe('Name,Code\r\nAda,E1')
  })

  it('joins TSV with tabs and LF (paste-clean)', () => {
    expect(
      toTsv([
        ['Name', 'Code'],
        ['Ada', 'E1'],
      ]),
    ).toBe('Name\tCode\nAda\tE1')
  })

  it('replaces tabs and line breaks inside TSV cells', () => {
    expect(toTsv([['Name', 'Note'], ['Ada', 'line1\nline2\tend']])).toBe(
      'Name\tNote\nAda\tline1 line2 end',
    )
  })
})

describe('buildLegendFooterLines (F18 / C15 LADDER_LEVELS)', () => {
  it('emits header + one line per ladder rung in sort_order', () => {
    const lines = buildLegendFooterLines()
    expect(lines[0]).toBe('# TrainingAcademy ladder legend')
    expect(lines).toHaveLength(1 + LADDER_LEVELS.length)
    expect(lines[1]).toContain('expert_certified')
    expect(lines[1]).toContain(LADDER_LEVELS[0].description)
    expect(lines[lines.length - 1]).toContain('not_started')
  })
})

describe('buildAsOfFooterLine (C16 formatLastSynced)', () => {
  it('formats a known UTC instant to IST', () => {
    // 2026-07-17T12:00:00Z == 17:30 IST
    expect(buildAsOfFooterLine('2026-07-17T12:00:00Z')).toBe(
      '# as of 17 Jul 2026, 17:30 IST',
    )
  })

  it('uses em-dash when sync is missing', () => {
    expect(buildAsOfFooterLine(null)).toBe('# as of Not available')
    expect(buildAsOfFooterLine(undefined)).toBe('# as of Not available')
    expect(buildAsOfFooterLine('')).toBe('# as of Not available')
  })
})

describe('buildCsvDocument (F7+F11 legend footer + as-of)', () => {
  it('appends blank line + legend + as-of after the data matrix', () => {
    const doc = buildCsvDocument(
      ['Name', 'Code'],
      [['Ada', 'E1']],
      '2026-07-17T12:00:00Z',
    )
    expect(doc.startsWith('Name,Code\r\nAda,E1\r\n')).toBe(true)
    expect(doc).toContain('# TrainingAcademy ladder legend')
    expect(doc).toContain('# expert_certified:')
    expect(doc).toContain('# as of 17 Jul 2026, 17:30 IST')
    expect(doc.endsWith('\r\n')).toBe(true)
  })
})

describe('buildTsvDocument (copy = data only)', () => {
  it('is headers + rows only — no legend, no as-of', () => {
    const doc = buildTsvDocument(
      ['Name', 'Code'],
      [['Ada', 'E1']],
    )
    expect(doc).toBe('Name\tCode\nAda\tE1')
    expect(doc).not.toContain('legend')
    expect(doc).not.toContain('as of')
  })
})

describe('withExtension', () => {
  it('appends the extension only when missing', () => {
    expect(withExtension('TrainingAcademy-dept-ops', '.csv')).toBe(
      'TrainingAcademy-dept-ops.csv',
    )
    expect(withExtension('TrainingAcademy-dept-ops.csv', '.csv')).toBe(
      'TrainingAcademy-dept-ops.csv',
    )
    expect(withExtension('adoption_donut', 'png')).toBe('adoption_donut.png')
  })
})

describe('PNG export theme fidelity (dark-mode white-swathe regression)', () => {
  // The PNG rasterises the live DOM into a serialised <foreignObject>. That DOM
  // is DETACHED, so the CSS system colours (Canvas / CanvasText / GrayText)
  // resolve to UA defaults — white background, black text — no matter what the
  // viewer's theme is. The export used to set `wrap.style.background='Canvas'`
  // and flood-fill the canvas with '#ffffff', which is why a dark-mode export
  // came out with white background swathes behind a correctly-dark card.
  //
  // These pin the source: no system colour keywords, and no hardcoded white
  // fill, on the screen-PNG path.
  const source = readFileSync(
    new URL('../export-utils.ts', import.meta.url),
    'utf8',
  )

  it('does not paint the export wrapper with the Canvas system colour', () => {
    expect(source).not.toMatch(/background\s*=\s*['"]Canvas['"]/)
    expect(source).not.toMatch(/background:Canvas/)
  })

  it('does not hardcode CanvasText / GrayText in the footer strip', () => {
    expect(source).not.toMatch(/color:CanvasText/)
    expect(source).not.toMatch(/border-top:1px solid GrayText/)
  })

  it('resolves the page background from the live document before serialising', () => {
    expect(source).toContain('resolveBackground')
    expect(source).toContain('getComputedStyle(document.documentElement)')
    expect(source).toContain('wrap.style.background = pageBackground')
  })

  it('flood-fills the screen PNG with the resolved background, not white', () => {
    // The A4 path keeps a white paper fill deliberately — that is print stock,
    // not the screen. Only the screen path must follow the theme.
    expect(source).toContain('ctx.fillStyle = pageBackground')
  })
})
