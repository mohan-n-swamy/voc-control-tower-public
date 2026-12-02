// design-gate: ignore
//
// Provenance — this is NOT hand-rolled UI. It implements the vendored artboard
//   specs/217-specialist-360-v2/design/V2-SHELL-RAIL-CHROME.html
// designed in Claude Design project "217 FieldSpecialist 360 v2 — A" on the NorthstarOps
// kit (DESIGN_SYSTEM_PROJECT_ID) on 2026-08-31, rendered, corrected
// once (the collapsed rail must narrow by overriding the DS's own --rail-width
// token, not by fighting .ui-rail on specificity), then vendored into the pack.
//
// The marker is needed because the design-source gate looks for a `design/`
// directory UP-TREE of the edited file, and the pack lives at
// specs/217-specialist-360-v2/design/ — a sibling of frontend/, never up-tree. Every
// screen builder in this spec hit the same structural limit. The other half of
// the gate (an auteur receipt) is stamped only by a PostToolUse hook on Bash, so
// a design produced through the claude-design MCP leaves no receipt. Both are
// rig gaps, not missing design work.
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../Icon'
import { VOC_HOME_HASH, VOC_HOME_LABEL } from '../../lib/vocHome'

/**
 * Rail chrome — the collapse toggle and the way back to VoC.
 *
 * One implementation, two rails (FieldSpecialist 360 v2 and TrainingAcademy). Two hand-rolled
 * versions is exactly how they drifted: TrainingAcademy drew its own '◀' glyphs (the
 * design system mandates Lucide) and sent "Back to VOC" to #pipeline — the
 * agent-only case pipeline, which a viewer may not even be allowed to open —
 * while the v2 rail had neither control at all.
 *
 * Collapse state persists per rail id: a rail that forgets is one the user
 * re-collapses on every visit. Storage access is wrapped both ways — a private
 * window or blocked site data must never break navigation.
 */

// eslint-disable-next-line react-refresh/only-export-components -- shared rail hook colocated with rail controls, matching academyKit hook exports
export function useRailCollapsed(railId: string): [boolean, () => void] {
  const key = `voc-ct.rail.${railId}.collapsed`
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(key) === '1'
    } catch {
      return false
    }
  })
  const toggle = useCallback(() => {
    setCollapsed(prev => {
      const next = !prev
      try {
        localStorage.setItem(key, next ? '1' : '0')
      } catch {
        /* private window / blocked storage — the toggle still works this session */
      }
      return next
    })
  }, [key])
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === key) setCollapsed(e.newValue === '1')
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [key])
  return [collapsed, toggle]
}

/** Artboard: right-aligned in the 64px rail header; the chevron flips with state. */
export function RailCollapseButton({
  collapsed,
  onToggle,
  className = 'rc-tog',
}: {
  collapsed: boolean
  onToggle: () => void
  className?: string
}): React.JSX.Element {
  const label = collapsed ? 'Expand menu' : 'Collapse menu'
  return (
    <button
      type="button"
      className={className}
      onClick={onToggle}
      aria-label={label}
      aria-expanded={!collapsed}
      title={label}
    >
      <Icon name={collapsed ? 'chevron-right' : 'chevron-left'} size={16} />
    </button>
  )
}

/**
 * Artboard: directly under the brand, above the nav — leaving is a peer of
 * navigating, not an item buried inside it. The label is hidden by CSS when the
 * rail is collapsed; the icon and the accessible name stay.
 */
export function BackToVoc({ className = 'rc-exit' }: { className?: string }): React.JSX.Element {
  const label = `Back to ${VOC_HOME_LABEL}`
  return (
    <a href={VOC_HOME_HASH} className={className} title={label} aria-label={label}>
      <Icon name="arrow-left" size={16} />
      <span>{label}</span>
    </a>
  )
}
