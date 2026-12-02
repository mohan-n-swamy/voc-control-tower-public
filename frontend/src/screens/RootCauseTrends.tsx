/**
 * design-gate: ignore — visual is the hosted heatmap HTML pack
 * (frontend/public/root-cause-trends.html), not new SPA UI.
 *
 * Quality nav: Root cause trends in DPMO. Hash #root-cause-trends.
 * Tickets vs DPMO (tickets / (86 × P0/P1 complete orders) × 1e6),
 * category → subcategory collapse, status pills. Same grid for both views.
 */
import { AppShell } from '../components/AppShell'

const SRC = 'root-cause-trends.html'

export function RootCauseTrends() {
  const base = import.meta.env.BASE_URL
  const src = `${base}${SRC}`
  return (
    <AppShell active="root-cause-trends" dense>
      <iframe
        title="Root cause trends in DPMO"
        src={src}
        style={{
          display: 'block',
          width: '100%',
          height: 'calc(100vh - 56px)',
          border: 0,
          background: '#fff',
        }}
      />
    </AppShell>
  )
}
