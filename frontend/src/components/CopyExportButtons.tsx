/**
 * // polish-exempt: action primitive; parent owns data loading and error states
 * CopyExportButtons — shared Copy (TSV) + CSV + PNG button group (C25).
 *
 * PRD F7+F11: every table/view gets Copy + CSV (full filtered set).
 * PRD F37: every S1 chart/KPI block gets PNG (client-side 2x canvas).
 * PRD F38: touch targets ≥44px (minHeight/minWidth 44 on each button).
 *
 * Data-driven API (C19 §0.4 locked; extended with 'png' + pngTarget):
 *   <CopyExportButtons
 *     filename="TrainingAcademy-dept-ops"
 *     headers={['Name','Code',...]}
 *     rows={exportRows}
 *     asOf={lastSyncedAt}
 *     modes={['copy','csv']}
 *   />
 *
 * Chart PNG (S1):
 *   <CopyExportButtons
 *     filename="adoption_donut"
 *     modes={['png']}
 *     pngTarget={cardRef}
 *     asOf={lastSyncedAt}
 *   />
 *
 * No fetch. No PII logging. No innerHTML. Named export only (react-refresh).
 * Export mechanics live in ../lib/export-utils — this file is the UI shell.
 */
import {
  useCallback,
  useEffect,
  useState,
  type CSSProperties,
  type RefObject,
} from 'react'

import { Icon } from './Icon'
import {
  copyTsv,
  downloadCsvFile,
  downloadElementAsPng,
  type CellValue,
} from '../lib/export-utils'
import { getLegend, localLegendFallback } from '../lib/academy-api'
import type { LadderLevelDefinition } from '../lib/ladder-levels'

/** Allowed export modes. Default for tables: copy + csv. PNG is opt-in (S1). */
export type ExportMode = 'copy' | 'csv' | 'png'

export interface CopyExportButtonsProps {
  /**
   * Base filename without forcing an extension. CSV appends `.csv`, PNG
   * appends `.png` via export-utils.withExtension. C19 passes e.g.
   * `TrainingAcademy-dept-${deptCode}`.
   */
  filename: string
  /**
   * Column headers for TSV/CSV. Required in practice when modes includes
   * 'copy' or 'csv'; defaults to [] so PNG-only chart buttons typecheck.
   */
  headers?: string[]
  /**
   * Data rows — the **full filtered set**, not just the visible page
   * (PRD F7+F11). Each cell is string|number|null|undefined.
   */
  rows?: CellValue[][]
  /** Wire `last_synced_at` (ISO). Becomes the CSV/PNG "as of" stamp. */
  asOf?: string | null
  /**
   * Which buttons to render. Default `['copy','csv']` (C19 table contract).
   * Pass `['png']` or `['csv','png']` for S1 chart cards.
   */
  modes?: ExportMode[]
  /**
   * DOM node (or React ref) to rasterise for PNG mode. Required when
   * modes includes 'png'; ignored otherwise.
   */
  beforePng?: () => void | Promise<void>
  pngTarget?: HTMLElement | null | RefObject<HTMLElement | null>
  /**
   * Optional live legend levels from GET /v1/TrainingAcademy/legend. Defaults to
   * C15 LADDER_LEVELS inside export-utils when omitted.
   */
  levels?: LadderLevelDefinition[]
  /** Optional extra className on the button-group root. */
  className?: string
  /**
   * Short surface label for aria-label / toast context only
   * (e.g. "individuals", "department agents"). Never logged.
   */
  label?: string
}

const BTN_STYLE: CSSProperties = {
  minHeight: 44,
  minWidth: 44,
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
}

function resolvePngEl(
  target: CopyExportButtonsProps['pngTarget'],
): HTMLElement | null {
  if (target == null) return null
  if (typeof HTMLElement !== 'undefined' && target instanceof HTMLElement) {
    return target
  }
  if (typeof target === 'object' && 'current' in target) {
    return target.current
  }
  return null
}

export function CopyExportButtons({
  filename,
  headers = [],
  rows = [],
  asOf = null,
  modes = ['copy', 'csv'],
  pngTarget,
  beforePng,
  levels,
  className,
  label,
}: CopyExportButtonsProps) {
  const [toast, setToast] = useState<string | null>(null)
  const [resolvedLevels, setResolvedLevels] = useState<LadderLevelDefinition[]>(
    levels ?? localLegendFallback().levels,
  )
  const [legendReady, setLegendReady] = useState(Boolean(levels))

  useEffect(() => {
    if (levels) {
      setResolvedLevels(levels)
      setLegendReady(true)
      return
    }
    setLegendReady(false)
    let mounted = true
    getLegend()
      .then((legend) => {
        if (!mounted) return
        setResolvedLevels(legend.levels)
        setLegendReady(true)
      })
      .catch(() => {
        if (mounted) setLegendReady(false)
      })
    return () => { mounted = false }
  }, [levels])

  const flash = useCallback((msg: string) => {
    setToast(msg)
    if (typeof window !== 'undefined') {
      window.setTimeout(() => setToast(null), 1800)
    }
  }, [])

  const onCopy = useCallback(async () => {
    const ok = await copyTsv(headers, rows)
    flash(ok ? 'Copied' : 'Copy failed')
  }, [headers, rows, flash])

  const onCsv = useCallback(() => {
    if (!legendReady) {
      flash('Live legend unavailable')
      return
    }
    downloadCsvFile(filename, headers, rows, asOf, resolvedLevels)
    flash('CSV downloaded')
  }, [filename, headers, rows, asOf, resolvedLevels, legendReady, flash])

  const onPng = useCallback(async () => {
    if (!legendReady) {
      flash('Live legend unavailable')
      return
    }
    try {
      await beforePng?.()
      const el = resolvePngEl(pngTarget)
      if (!el) {
        flash('PNG target missing')
        return
      }
      await downloadElementAsPng(el, filename, { asOf, levels: resolvedLevels })
      flash('PNG downloaded')
    } catch {
      flash('PNG export failed')
    }
  }, [beforePng, pngTarget, filename, asOf, resolvedLevels, legendReady, flash])

  const rootClass = className ? `gk-export ${className}` : 'gk-export'
  const groupLabel = label ? `Export ${label}` : 'Export'

  return (
    <div
      className={rootClass}
      role="group"
      aria-label={groupLabel}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        flexWrap: 'wrap',
        position: 'relative',
      }}
    >
      {modes.includes('copy') && (
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          style={BTN_STYLE}
          title="Copy as TSV"
          aria-label={label ? `Copy ${label} as TSV` : 'Copy as TSV'}
          onClick={() => {
            void onCopy()
          }}
        >
          <Icon name="clipboard-paste" size={13} /> Copy
        </button>
      )}
      {modes.includes('csv') && (
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          style={BTN_STYLE}
          title="Download CSV"
          aria-label={label ? `Download ${label} as CSV` : 'Download CSV'}
          onClick={onCsv}
          disabled={!legendReady}
        >
          <Icon name="download" size={13} /> CSV
        </button>
      )}
      {modes.includes('png') && (
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          style={BTN_STYLE}
          title="Download as PNG"
          aria-label={label ? `Download ${label} as PNG` : 'Download as PNG'}
          onClick={() => {
            void onPng()
          }}
          disabled={!legendReady}
        >
          <Icon name="download" size={13} /> PNG
        </button>
      )}
      {toast && (
        <span
          role="status"
          aria-live="polite"
          style={{
            position: 'absolute',
            top: '100%',
            right: 0,
            marginTop: 4,
            fontSize: 11,
            fontWeight: 600,
            color: 'var(--brand-green)',
            whiteSpace: 'nowrap',
            zIndex: 2,
          }}
        >
          {toast}
        </span>
      )}
    </div>
  )
}
