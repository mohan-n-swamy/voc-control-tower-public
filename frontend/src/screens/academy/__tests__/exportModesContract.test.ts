/**
 * G-guard for golden rule 7: "Export is always PNG and CSV, never one."
 *
 * Why this file exists. The spec-075 rebuild shipped three screens with broken
 * exports and every one of the 311 existing tests passed:
 *   · Learner profile offered Copy + CSV and no PNG.
 *   · My team lost export entirely — its roster had been a GKTable, which
 *     carries its own Copy/CSV, and the rebuild replaced it with the mock's
 *     expandable table.
 *   · Course config never had an export at all.
 * All three were found by opening the screens in a browser and counting the
 * buttons. Nothing in the suite asserted export modes per screen, so nothing
 * failed. This test is that missing assertion.
 *
 * It reads source text, which is weak evidence for behaviour in general — but
 * the thing being guarded IS a source-level declaration (`modes={[...]}`), so
 * for this contract the source is the right surface. A screen that renders
 * CopyExportButtons must name all three modes and hand it a PNG target.
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

/** Every TrainingAcademy screen that renders data a user would want to take away. */
const EXPORTING_SCREENS = [
  'Dashboard.tsx',
  'Departments.tsx',
  'Course.tsx',
  'LearnerProfile.tsx',
  'CourseConfig.tsx',
  'ComplianceReport.tsx',
  'MyTeam.tsx',
  'PeopleMovements.tsx',
] as const

function source(file: string): string {
  return readFileSync(new URL(`../${file}`, import.meta.url), 'utf8')
}

describe('export contract (golden rule 7)', () => {
  for (const file of EXPORTING_SCREENS) {
    it(`${file} exports both PNG and CSV`, () => {
      const src = source(file)

      // The screen must actually offer an export.
      expect(
        src.includes('CopyExportButtons'),
        `${file} renders no CopyExportButtons — every data screen must offer an export`,
      ).toBe(true)

      // Modes must be declared, and must include BOTH png and csv. The order
      // varies by screen (ComplianceReport leads with png), so assert on
      // membership rather than on one literal spelling.
      const allModes = [...src.matchAll(/modes=\{\[([^\]]*)\]\}/g)]
      expect(allModes.length, `${file} passes no explicit modes= to CopyExportButtons`).toBeGreaterThan(0)

      // Every export on the screen (a screen may carry one per table) must
      // offer both, not just the first one found.
      for (const match of allModes) {
        const modes = match[1]
          .split(',')
          .map((m) => m.trim().replace(/['"]/g, ''))
          .filter(Boolean)
        expect(modes, `${file} must export PNG on every export`).toContain('png')
        expect(modes, `${file} must export CSV on every export`).toContain('csv')
      }

      // A png mode with no target silently renders a dead button.
      expect(
        src.includes('pngTarget='),
        `${file} declares a png mode but passes no pngTarget — the button would do nothing`,
      ).toBe(true)
    })
  }
})
