import { readFileSync } from 'node:fs'

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  clubChip,
  copyText,
  fmtDateLong,
  fmtMonthYear,
  initialsOf,
  isApiNotFound,
  normalisePlate,
  normalizedQuery,
  parsePhoneBookRoute,
  profileHref,
  shouldSearch,
  tierOf,
} from './phonebookHelpers'

describe('parsePhoneBookRoute', () => {
  it("'' → me", () => {
    expect(parsePhoneBookRoute('')).toEqual({ kind: 'me' })
  })
  it("'/' → me", () => {
    expect(parsePhoneBookRoute('/')).toEqual({ kind: 'me' })
  })
  it("'/4128' → person 4128", () => {
    expect(parsePhoneBookRoute('/4128')).toEqual({ kind: 'person', personId: 4128 })
  })
    it("'/12/reports' → invalid (no nested segments)", () => {
    expect(parsePhoneBookRoute('/12/reports')).toEqual({ kind: 'invalid' })
  })
  it("'/badges' is reserved, not a handle", () => {
    expect(parsePhoneBookRoute('/badges')).toEqual({ kind: 'badges' })
  })
  it("'/badges/request' is the request form", () => {
    expect(parsePhoneBookRoute('/badges/request')).toEqual({ kind: 'badges-request' })
  })
})

describe('initialsOf', () => {
  it('two names → two letters', () => {
    expect(initialsOf('Priya Sharma')).toBe('PS')
  })
  it('single name → one letter', () => {
    expect(initialsOf('Priya')).toBe('P')
  })
  it('three names → first two words only', () => {
    expect(initialsOf('Anil Kumar Rao')).toBe('AK')
  })
  it('blank → ?', () => {
    expect(initialsOf('   ')).toBe('?')
  })
})

describe('fmtMonthYear', () => {
  it('date → Mon YYYY', () => {
    expect(fmtMonthYear('2024-04-01')).toBe('Apr 2024')
  })
  it('timestamp → Mon YYYY', () => {
    expect(fmtMonthYear('2021-08-02T00:00:00')).toBe('Aug 2021')
  })
  it('garbage echoes back', () => {
    expect(fmtMonthYear('x')).toBe('x')
  })
})

describe('fmtDateLong', () => {
  it('date → D Month YYYY (no zero-pad)', () => {
    expect(fmtDateLong('2021-08-02')).toBe('2 August 2021')
  })
  it('null → Not available', () => {
    expect(fmtDateLong(null)).toBe('Not available')
  })
  it('garbage echoes back', () => {
    expect(fmtDateLong('not-a-date')).toBe('not-a-date')
  })
})

describe('search query gates', () => {
  it('shouldSearch false under 3 chars after trim', () => {
    expect(shouldSearch(' ab ')).toBe(false)
  })
  it('shouldSearch true at 3 chars after trim', () => {
    expect(shouldSearch('  abc ')).toBe(true)
  })
  it('normalizedQuery collapses inner whitespace', () => {
    expect(normalizedQuery(' a   b ')).toBe('a b')
  })
})

describe('isApiNotFound', () => {
  it('matches the apiFetch 404 message shape', () => {
    expect(isApiNotFound('API 404: /v1/people/me')).toBe(true)
  })
  it('other statuses and null are false', () => {
    expect(isApiNotFound('API 500: /v1/people/7')).toBe(false)
    expect(isApiNotFound(null)).toBe(false)
  })
})

describe('tierOf', () => {
  // design/pack/README.md §1 + app.js:19. The boundaries are NOT symmetric:
  // years < 5 → green, years <= 10 → gold. Ten is GOLD.
  it.each([
    [null, 'green'],
    [undefined, 'green'],
    [0, 'green'],
    [1, 'green'],
    [4, 'green'],
    [5, 'gold'],
    [9, 'gold'],
    [10, 'gold'],   // the boundary that risks.md R16 exists for
    [11, 'red'],
    [30, 'red'],
  ])('tierOf(%s) === %s', (years, expected) => {
    expect(tierOf(years as number | null)).toBe(expected)
  })
})

describe('clubChip', () => {
  it.each([
    [null, null],
    [0, '0 YEARS IN'],
    [1, '1 YEAR IN'],      // singular
    [2, '2 YEARS IN'],
    [4, '4 YEARS IN'],
    [5, '5 YEAR CLUB'],
    [10, '5 YEAR CLUB'],
    [11, '10 YEAR CLUB'],
  ])('clubChip(%s) === %s', (years, expected) => {
    expect(clubChip(years as number | null)).toBe(expected)
  })
})

describe('normalisePlate', () => {
  // SHARED FIXTURE LIST — the same four cases are asserted server-side in
  // tests/people_api/test_write.py::test_plate_normalisation, and they are the
  // four probe-verified plate shapes from the real people_profile.vehicle rows.
  // If these two lists ever diverge, a plate the user can see becomes
  // unsearchable (invariant I8). Change both or neither.
  it.each([
    ['ka 01 ab 1234', 'KA01AB1234'],
    ['KA-05 MH 7788', 'KA05MH7788'],
    ['  ka05mh7788  ', 'KA05MH7788'],
    ['ka.05.mh.7788', 'KA05MH7788'],
  ])('normalisePlate(%s) === %s', (input, expected) => {
    expect(normalisePlate(input)).toBe(expected)
  })

  it('is idempotent', () => {
    expect(normalisePlate(normalisePlate('ka 01 ab 1234'))).toBe('KA01AB1234')
  })
})

// The suite runs in vitest's default node environment (no jsdom dependency in
// frontend/package.json), so the textarea fallback needs a document stub. This
// fake carries only what copyText touches, and a fresh one is built per case so
// no node survives into the next test.
function fakeDocument(execCommand: () => boolean) {
  const attached: unknown[] = []
  return {
    createElement: () => ({
      value: '',
      style: {} as Record<string, string>,
      setAttribute: () => {},
      select: () => {},
    }),
    body: {
      appendChild: (el: unknown) => {
        attached.push(el)
        return el
      },
      removeChild: (el: unknown) => {
        const i = attached.indexOf(el)
        if (i >= 0) attached.splice(i, 1)
        return el
      },
    },
    execCommand,
    querySelectorAll: (sel: string) => (sel === 'textarea' ? attached.slice() : []),
  }
}

describe('copyText', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('uses the async clipboard when available', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    await expect(copyText('hello')).resolves.toBe(true)
    expect(writeText).toHaveBeenCalledWith('hello')
  })

  it('falls back to a textarea when navigator.clipboard is absent', async () => {
    // Non-secure context. Without the fallback the page's headline
    // interaction silently does nothing on any http origin (risks.md R24).
    vi.stubGlobal('navigator', {})
    const exec = vi.fn().mockReturnValue(true)
    vi.stubGlobal('document', fakeDocument(exec))
    await expect(copyText('hello')).resolves.toBe(true)
    expect(exec).toHaveBeenCalledWith('copy')
  })

  it('falls back when the async clipboard rejects', async () => {
    vi.stubGlobal('navigator', {
      clipboard: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    })
    const exec = vi.fn().mockReturnValue(true)
    vi.stubGlobal('document', fakeDocument(exec))
    await expect(copyText('hello')).resolves.toBe(true)
    expect(exec).toHaveBeenCalledWith('copy')
  })

  it('resolves false rather than throwing when both paths fail', async () => {
    vi.stubGlobal('navigator', {})
    vi.stubGlobal('document', fakeDocument(() => {
      throw new Error('nope')
    }))
    await expect(copyText('hello')).resolves.toBe(false)
  })

  it('leaves no textarea in the document after a fallback copy', async () => {
    vi.stubGlobal('navigator', {})
    const doc = fakeDocument(() => true)
    vi.stubGlobal('document', doc)
    await copyText('hello')
    expect(doc.querySelectorAll('textarea')).toHaveLength(0)
  })
})

// ---------------------------------------------------------------------------
// R25 regression: the global .rail collision (2026-08-13)
// ---------------------------------------------------------------------------
describe('phonebook.css rail reset', () => {
  const css = readFileSync(
    new URL('./phonebook.css', import.meta.url),
    'utf8',
  )

  it('neutralises the global .rail height, not just its chrome', () => {
    // academy-design.css ships `.rail{...height:100vh;overflow-y:auto}` for its
    // own sidebar. The phone-book reset overrode position/display/gap/
    // background/border/padding/width/overflow but NOT height, so the rail was
    // pinned to one viewport; the badge (a flex child) shrank to fit and
    // .badge{overflow:hidden} silently ate the perforation, both contact rows
    // and the ISO certification footer. It scaled with content, so a profile
    // with a photo lost more than one with a monogram.
    const rule = css.split('\n').find((l) => l.startsWith('.pb .rail{'))
    expect(rule).toBeDefined()
    expect(rule).toContain('height:auto')
    expect(rule).toContain('max-height:none')
  })

  it('stops rail children shrinking below their content height', () => {
    expect(css).toContain('.pb .rail>*{flex:none}')
  })
})

// ---------------------------------------------------------------------------
// specs/213b — email local-part as the profile URL
// ---------------------------------------------------------------------------
describe('profileHref + handle routing', () => {
  it('builds the canonical href from the handle, stripping the wire @', () => {
    // routes_org.py / routes_read.py both send handle already ending in '@'.
    expect(profileHref({ person_id: 391, handle: 'alex.r@' })).toBe('#phonebook/alex.r')
  })

  it('falls back to person_id when a person has no handle', () => {
    expect(profileHref({ person_id: 391, handle: null })).toBe('#phonebook/391')
    expect(profileHref({ person_id: 391 })).toBe('#phonebook/391')
  })

  it('percent-encodes a handle so it cannot break the hash', () => {
    expect(profileHref({ person_id: 1, handle: 'a+b@' })).toBe('#phonebook/a%2Bb')
  })

  it('routes a handle URL to the handle branch', () => {
    expect(parsePhoneBookRoute('/alex.r')).toEqual({ kind: 'handle', handle: 'alex.r' })
  })

  it('KEEPS numeric URLs working, so old bookmarks do not rot', () => {
    expect(parsePhoneBookRoute('/391')).toEqual({ kind: 'person', personId: 391 })
  })

  it('tolerates a handle written with a leading or trailing @', () => {
    expect(parsePhoneBookRoute('/@alex.r')).toEqual({ kind: 'handle', handle: 'alex.r' })
    expect(parsePhoneBookRoute('/alex.r@')).toEqual({ kind: 'handle', handle: 'alex.r' })
  })

  it('decodes a percent-encoded handle back to its literal form', () => {
    expect(parsePhoneBookRoute('/a%2Bb')).toEqual({ kind: 'handle', handle: 'a+b' })
  })

  it('rejects junk rather than turning a stray hash into a lookup', () => {
    for (const junk of ['/../etc', '/a b', '/<script>', '/a/b']) {
      expect(parsePhoneBookRoute(junk)).toEqual({ kind: 'invalid' })
    }
  })

  it('round-trips: a href built from a person parses back to that handle', () => {
    const href = profileHref({ person_id: 391, handle: 'alex.r@' })
    expect(parsePhoneBookRoute(href.replace('#phonebook', ''))).toEqual({
      kind: 'handle',
      handle: 'alex.r',
    })
  })
})
