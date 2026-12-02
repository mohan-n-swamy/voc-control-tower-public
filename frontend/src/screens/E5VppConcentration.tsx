/**
 * E5VppConcentration — FieldSpecialist VPP Concentration analysis.
 *
 * Synthesis-first BLUF design: VPP is concentrated, not network-wide.
 * Hero shows zero_vpp_pct + top_20_pct_share_pct. Tier-1 FieldSpecialist (critical,
 * retrain this week) linked to E2Profile on click. Geography + scenarios
 * as supporting evidence. Improving cohort acknowledged, low-N appendix.
 *
 * 2026-06-23 Phase 1: hero + worsening tiers + improving + geography.
 * No fixtures, live-only. Window state (30d/60d/90d) in component.
 */
import { useState } from 'react'
import { Icon } from '../components/Icon'
import { AppShell } from '../components/AppShell'
import { SkeletonRows, ErrorBanner, EmptyState } from '../components/UXStates'
import { useApi } from '../api/client'
import type { VppConcentrationResponse, SpecialistInTier } from '../api/concentration_types'

type Window = '30d' | '60d' | '90d'

function fmtNum(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return n.toLocaleString('en-IN', { maximumFractionDigits: 1 })
}

function fmtPct(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return `${(n * 100).toLocaleString('en-IN', { maximumFractionDigits: 1 })}%`
}

function fmtRate(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return `${n.toLocaleString('en-IN', { maximumFractionDigits: 2 })}/1k`
}

/** Open E2 profile for the given FieldSpecialist ID. */
function openSpecialistProfile(specialistId: number) {
  location.hash = `specialist-profile:${specialistId}`
}

/** Tier indicator badge + label. */
function TierBadge({ tier }: { tier: 'critical' | 'high_risk' | 'watch' | 'improving' }) {
  const [icon, color, label] = tier === 'critical'
    ? ['alert-circle', '#DC2626', '🔴 Critical']
    : tier === 'high_risk'
      ? ['alert-triangle', '#EA580C', '🟠 High Risk']
      : tier === 'watch'
        ? ['info', '#EAB308', '🟡 Watch']
        : ['check-circle', '#16A34A', '✓ Improving']

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, font: '500 12px var(--font)' }}>
      <Icon name={icon} size={14} style={{ color }} />
      <span style={{ color }}>{label}</span>
    </span>
  )
}

export function E5VppConcentration() {
  const [window, setWindow] = useState<Window>('90d')
  const { data, loading, error, retry } = useApi<VppConcentrationResponse>(
    `/specialist-360/v2/vpp/concentration?window=${window}`,
  )

  if (loading) {
    return (
      <AppShell active="specialist" dense={false}>
        <div style={{ maxWidth: 1200, margin: '0 auto' }}>
          <SkeletonRows count={8} />
        </div>
      </AppShell>
    )
  }

  if (error || !data) {
    return (
      <AppShell active="specialist" dense={false}>
        <div style={{ maxWidth: 1200, margin: '0 auto' }}>
          <ErrorBanner message={error || 'Failed to load VPP concentration data'} onRetry={retry} />
        </div>
      </AppShell>
    )
  }

  const { distribution, concentration, worsening, improving, geography, isolation_scenarios } = data

  return (
    <AppShell active="specialist" dense={false}>
      <div style={{ maxWidth: 1200, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 32 }}>

        {/* HERO SECTION */}
        <section>
          <div style={{ marginBottom: 20 }}>
            <h1 className="ty-h1" style={{ marginBottom: 8 }}>VPP Concentration</h1>
            <p className="ty-body-sm" style={{ color: 'var(--brand-text-muted)', maxWidth: 600 }}>
              VPP is concentrated, not network-wide. {fmtPct(distribution.zero_vpp_pct)} of FieldSpecialist cause
              zero VPP; the top 20% drive {fmtPct(concentration.top_20_pct_share_pct)} of all painful events.
            </p>
          </div>

          {/* Hero stats badges */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 16, marginBottom: 24 }}>
            <div style={{
              padding: 20, borderRadius: 12, background: 'var(--brand-bg-subtle, rgba(0,0,0,.04))',
              border: '1px solid var(--brand-border)', display: 'flex', flexDirection: 'column', gap: 8,
            }}>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Zero VPP
              </div>
              <div className="ty-display-sm" style={{ color: 'var(--brand-success)' }}>
                {fmtPct(distribution.zero_vpp_pct)}
              </div>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                {distribution.zero_vpp_count} of {data.meta.specialists_with_draws} FieldSpecialist
              </div>
            </div>

            <div style={{
              padding: 20, borderRadius: 12, background: 'var(--brand-bg-subtle, rgba(0,0,0,.04))',
              border: '1px solid var(--brand-border)', display: 'flex', flexDirection: 'column', gap: 8,
            }}>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Top 20% Share
              </div>
              <div className="ty-display-sm" style={{ color: 'var(--brand-warning)' }}>
                {fmtPct(concentration.top_20_pct_share_pct)}
              </div>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                {concentration.top_20_pct_count} FieldSpecialist · {concentration.top_20_pct_painful_events} events
              </div>
            </div>

            <div style={{
              padding: 20, borderRadius: 12, background: 'var(--brand-bg-subtle, rgba(0,0,0,.04))',
              border: '1px solid var(--brand-border)', display: 'flex', flexDirection: 'column', gap: 8,
            }}>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Network Rate
              </div>
              <div className="ty-display-sm" style={{ color: 'var(--brand-info)' }}>
                {fmtRate(distribution.network_vpp_per_1k)}
              </div>
              <div className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>
                {distribution.total_painful_events} painful events
              </div>
            </div>
          </div>

          {/* Window selector */}
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <span className="ty-caption" style={{ color: 'var(--brand-text-muted)' }}>Lookback window:</span>
            {(['30d', '60d', '90d'] as const).map(w => (
              <button
                key={w}
                onClick={() => setWindow(w)}
                style={{
                  padding: '6px 12px', borderRadius: 6, border: '1px solid var(--brand-border)',
                  background: window === w ? 'var(--brand-orange, #F7941D)' : 'transparent',
                  color: window === w ? 'white' : 'var(--brand-text)',
                  cursor: 'pointer', font: '500 12px var(--font)', transition: 'all 0.15s',
                }}
              >
                {w}
              </button>
            ))}
          </div>
        </section>

        {/* ACTIONABLE CORE: Worsening Tiers */}
        <section>
          <h2 className="ty-h2" style={{ marginBottom: 16 }}>Action Required — Worsening Tiers</h2>

          {/* Tier 1: Critical */}
          <div style={{ marginBottom: 24 }}>
            <div style={{
              display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12,
              paddingBottom: 12, borderBottom: '1px solid var(--brand-border)',
            }}>
              <TierBadge tier="critical" />
              <span className="ty-body-sm" style={{ color: 'var(--brand-text-muted)' }}>
                Retrain this week · {worsening.tier_1_critical.count} FieldSpecialist
              </span>
            </div>
            {worsening.tier_1_critical.count > 0 ? (
              <table style={{
                width: '100%', borderCollapse: 'collapse',
                fontSize: '13px', fontFamily: 'var(--font)',
              }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                    <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Name</th>
                    <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>City</th>
                    <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Hub</th>
                    <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>VPP</th>
                    <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>30d</th>
                    <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>60d</th>
                    <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>90d</th>
                  </tr>
                </thead>
                <tbody>
                  {worsening.tier_1_critical.specialist.map((e, i) => (
                    <tr
                      key={i}
                      onClick={() => openSpecialistProfile(e.specialist_id)}
                      style={{
                        borderBottom: '1px solid var(--brand-border)', cursor: 'pointer',
                        transition: 'background 0.15s',
                      }}
                      onMouseEnter={(ev) => { (ev.currentTarget as HTMLTableRowElement).style.background = 'var(--brand-bg-subtle, rgba(0,0,0,.04))' }}
                      onMouseLeave={(ev) => { (ev.currentTarget as HTMLTableRowElement).style.background = 'transparent' }}
                    >
                      <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.name}</td>
                      <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.city}</td>
                      <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.hub}</td>
                      <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-error)', fontWeight: 500 }}>{e.vpp_absolute}</td>
                      <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_30d)}</td>
                      <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_60d)}</td>
                      <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_90d)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <EmptyState title="No critical FieldSpecialist" hint="Great news — no one in Tier 1." />
            )}
          </div>

          {/* Tier 2: High Risk */}
          <div style={{ marginBottom: 24 }}>
            <div style={{
              display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12,
              paddingBottom: 12, borderBottom: '1px solid var(--brand-border)',
            }}>
              <TierBadge tier="high_risk" />
              <span className="ty-body-sm" style={{ color: 'var(--brand-text-muted)' }}>
                Action within 14 days · {worsening.tier_2_high_risk.count} FieldSpecialist
              </span>
            </div>
            {worsening.tier_2_high_risk.count > 0 ? (
              <SpecialistTierTable specialist={worsening.tier_2_high_risk.specialist} />
            ) : (
              <EmptyState title="No high-risk FieldSpecialist" hint="Tier 2 is clear." />
            )}
          </div>

          {/* Tier 3: Watch */}
          <div style={{ marginBottom: 24 }}>
            <div style={{
              display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12,
              paddingBottom: 12, borderBottom: '1px solid var(--brand-border)',
            }}>
              <TierBadge tier="watch" />
              <span className="ty-body-sm" style={{ color: 'var(--brand-text-muted)' }}>
                Monitor · {worsening.tier_3_watch.count} FieldSpecialist
              </span>
            </div>
            {worsening.tier_3_watch.count > 0 ? (
              <SpecialistTierTable specialist={worsening.tier_3_watch.specialist} />
            ) : (
              <EmptyState title="No watch-list FieldSpecialist" hint="Tier 3 is clear." />
            )}
          </div>
        </section>

        {/* Improving Cohort */}
        <section>
          <h2 className="ty-h2" style={{ marginBottom: 16 }}>Acknowledgment — Improving Cohort</h2>
          <div style={{
            padding: 16, background: 'var(--brand-bg-subtle, rgba(0,0,0,.04))', borderRadius: 8,
            border: '1px solid var(--brand-border)',
          }}>
            <div className="ty-body-sm" style={{ color: 'var(--brand-text-muted)', marginBottom: 12 }}>
              {improving.count} FieldSpecialist showing improvement · no retrain needed.
            </div>
            {improving.count > 0 ? (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {improving.specialist.map((e, i) => (
                  <button
                    key={i}
                    onClick={() => openSpecialistProfile(e.specialist_id)}
                    style={{
                      padding: '8px 12px', borderRadius: 6, border: '1px solid var(--brand-border)',
                      background: 'white', cursor: 'pointer', font: '500 12px var(--font)',
                      color: 'var(--brand-text)', transition: 'all 0.15s',
                    }}
                    onMouseEnter={(ev) => {
                      (ev.currentTarget as HTMLButtonElement).style.background = 'var(--brand-success-subtle, rgba(23, 165, 120, 0.12))'
                      ;(ev.currentTarget as HTMLButtonElement).style.borderColor = 'var(--brand-success, #17a578)'
                    }}
                    onMouseLeave={(ev) => {
                      (ev.currentTarget as HTMLButtonElement).style.background = 'white'
                      ;(ev.currentTarget as HTMLButtonElement).style.borderColor = 'var(--brand-border)'
                    }}
                  >
                    {e.name}
                  </button>
                ))}
              </div>
            ) : (
              <p className="ty-body-sm" style={{ color: 'var(--brand-text-muted)' }}>No improving FieldSpecialist yet.</p>
            )}
          </div>
        </section>

        {/* Geography */}
        <section>
          <h2 className="ty-h2" style={{ marginBottom: 16 }}>Geography — VPP by City & Hub</h2>

          <div style={{ marginBottom: 24 }}>
            <h3 className="ty-h3" style={{ marginBottom: 12, color: 'var(--brand-text-muted)' }}>By City</h3>
            <table style={{
              width: '100%', borderCollapse: 'collapse',
              fontSize: '13px', fontFamily: 'var(--font)',
            }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                  <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>City</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>FieldSpecialist</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>VPP Events</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Draws</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Rate/1k</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>% of Network</th>
                </tr>
              </thead>
              <tbody>
                {geography.by_city.map((c, i) => (
                  <tr key={i} style={{ borderBottom: '1px solid var(--brand-border)' }}>
                    <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{c.city}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{c.specialist_count}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{c.vpp_events}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{c.draws}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: getGeoColor(c.rate_per_1k, distribution.network_vpp_per_1k), fontWeight: 500 }}>
                      {fmtRate(c.rate_per_1k)}
                    </td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
                      {fmtPct(c.pct_of_network_vpp)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div>
            <h3 className="ty-h3" style={{ marginBottom: 12, color: 'var(--brand-text-muted)' }}>Hub Hotspots (Top by Rate)</h3>
            <table style={{
              width: '100%', borderCollapse: 'collapse',
              fontSize: '13px', fontFamily: 'var(--font)',
            }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                  <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>City</th>
                  <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Hub</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>FieldSpecialist</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>With VPP</th>
                  <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Rate/1k</th>
                </tr>
              </thead>
              <tbody>
                {geography.hub_hotspots.slice(0, 10).map((h, i) => (
                  <tr key={i} style={{ borderBottom: '1px solid var(--brand-border)' }}>
                    <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{h.city}</td>
                    <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{h.hub}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{h.specialist_count}</td>
                    <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>
                      {h.with_vpp} ({fmtPct(h.pct_with_vpp)})
                    </td>
                    <td style={{ padding: '12px', textAlign: 'center', color: getGeoColor(h.rate_per_1k, distribution.network_vpp_per_1k), fontWeight: 500 }}>
                      {fmtRate(h.rate_per_1k)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Isolation Scenarios */}
        <section>
          <h2 className="ty-h2" style={{ marginBottom: 16 }}>Isolation Scenarios (Illustrative)</h2>
          <p className="ty-body-sm" style={{ color: 'var(--brand-text-muted)', marginBottom: 12 }}>
            What if we removed the top performers from VPP calculation?
          </p>
          <table style={{
            width: '100%', borderCollapse: 'collapse',
            fontSize: '13px', fontFamily: 'var(--font)',
          }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Scenario</th>
                <th style={{ textAlign: 'right', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Rate/1k</th>
                <th style={{ textAlign: 'right', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Reduction</th>
              </tr>
            </thead>
            <tbody>
              <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                <td style={{ padding: '12px', color: 'var(--brand-text)' }}>Baseline (all FieldSpecialist)</td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-text)' }}>
                  {fmtRate(isolation_scenarios.baseline_rate)}
                </td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-text-muted)' }}>—</td>
              </tr>
              <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                <td style={{ padding: '12px', color: 'var(--brand-text)' }}>Remove top 10%</td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-text)' }}>
                  {fmtRate(isolation_scenarios.remove_top_10_pct_rate)}
                </td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-success)' }}>
                  {fmtPct(1 - (isolation_scenarios.remove_top_10_pct_rate / isolation_scenarios.baseline_rate))}
                </td>
              </tr>
              <tr>
                <td style={{ padding: '12px', color: 'var(--brand-text)' }}>Remove top 20%</td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-text)' }}>
                  {fmtRate(isolation_scenarios.remove_top_20_pct_rate)}
                </td>
                <td style={{ padding: '12px', textAlign: 'right', color: 'var(--brand-success)' }}>
                  {fmtPct(1 - (isolation_scenarios.remove_top_20_pct_rate / isolation_scenarios.baseline_rate))}
                </td>
              </tr>
            </tbody>
          </table>
        </section>

        {/* Low-N Appendix */}
        <section style={{ marginBottom: 48 }}>
          <details style={{ marginBottom: 16 }}>
            <summary style={{
              cursor: 'pointer', padding: '12px 0', font: '600 13px var(--font)', color: 'var(--brand-text)',
              userSelect: 'none',
            }}>
              📋 Low-N Exclusions — Statistically Unreliable
            </summary>
            <div style={{ marginTop: 16, padding: 12, background: 'var(--brand-bg-subtle, rgba(0,0,0,.04))', borderRadius: 8 }}>
              <p className="ty-caption" style={{ color: 'var(--brand-text-muted)', marginBottom: 12 }}>
                {data.low_n_exclusions.count} FieldSpecialist with fewer than {data.meta.low_n_threshold_draws} draws.
                Monitor only; 95% Poisson confidence intervals may be wide.
              </p>
              {data.low_n_exclusions.count > 0 ? (
                <table style={{
                  width: '100%', borderCollapse: 'collapse',
                  fontSize: '13px', fontFamily: 'var(--font)',
                }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
                      <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Name</th>
                      <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Draws</th>
                      <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>VPP</th>
                      <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>95% CI</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.low_n_exclusions.specialist.map((e, i) => (
                      <tr key={i} style={{ borderBottom: '1px solid var(--brand-border)' }}>
                        <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.name}</td>
                        <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{e.draws_90d}</td>
                        <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{e.vpp_absolute}</td>
                        <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)', fontSize: '12px' }}>
                          [{fmtNum(e.ci_lower_95)}, {fmtNum(e.ci_upper_95)}]
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="ty-body-sm" style={{ color: 'var(--brand-text-muted)' }}>No low-N exclusions.</p>
              )}
            </div>
          </details>
        </section>

      </div>
    </AppShell>
  )
}

/** Reusable tier table component. */
function SpecialistTierTable({ specialist }: { specialist: SpecialistInTier[] }) {
  return (
    <table style={{
      width: '100%', borderCollapse: 'collapse',
      fontSize: '13px', fontFamily: 'var(--font)',
    }}>
      <thead>
        <tr style={{ borderBottom: '1px solid var(--brand-border)' }}>
          <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Name</th>
          <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>City</th>
          <th style={{ textAlign: 'left', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>Hub</th>
          <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>VPP</th>
          <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>30d</th>
          <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>60d</th>
          <th style={{ textAlign: 'center', padding: '10px 12px', font: '600 11px/1.2 var(--font)', textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--brand-text-muted)' }}>90d</th>
        </tr>
      </thead>
      <tbody>
        {specialist.map((e, i) => (
          <tr
            key={i}
            onClick={() => openSpecialistProfile(e.specialist_id)}
            style={{
              borderBottom: '1px solid var(--brand-border)', cursor: 'pointer',
              transition: 'background 0.15s',
            }}
            onMouseEnter={(ev) => { (ev.currentTarget as HTMLTableRowElement).style.background = 'var(--brand-bg-subtle, rgba(0,0,0,.04))' }}
            onMouseLeave={(ev) => { (ev.currentTarget as HTMLTableRowElement).style.background = 'transparent' }}
          >
            <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.name}</td>
            <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.city}</td>
            <td style={{ padding: '12px', color: 'var(--brand-text)' }}>{e.hub}</td>
            <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-error)', fontWeight: 500 }}>{e.vpp_absolute}</td>
            <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_30d)}</td>
            <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_60d)}</td>
            <td style={{ padding: '12px', textAlign: 'center', color: 'var(--brand-text-muted)' }}>{fmtRate(e.rate_90d)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** RAG color based on rate vs network average. */
function getGeoColor(rate: number, networkAvg: number): string {
  if (rate <= networkAvg * 0.75) return 'var(--brand-success, #17a578)'
  if (rate >= networkAvg * 1.5) return 'var(--brand-error, #DC2626)'
  return 'var(--brand-warning, #EA580C)'
}
