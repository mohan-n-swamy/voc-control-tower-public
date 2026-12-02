/* global React, Icon, LANES, AGENTS, CASES, NOTIFICATIONS */
const { useState, useMemo, useEffect, useRef } = React;

/* ───────── AppShell — sticky top bar with brand, search, nav, tier ───────── */
function AppShell({ children, active = "kanban", tier = "voc_agent", caseId = null, breadcrumbs = null, dense = false }) {
  return (
    <div className="app" style={{ minHeight: "100%", display: "flex", flexDirection: "column" }}>
      <header className="topbar">
        <div className="topbar__brand">
          <img src="assets/emblem-brand.png" alt="NorthstarOps" style={{ width: 28, height: 28, display: "block" }} />
          <div>
            <div className="topbar__title">VoC Control Tower<em>v2</em></div>
            {breadcrumbs && (
              <div className="ty-caption" style={{ marginTop: 1 }}>
                {breadcrumbs.map((b, i) => (
                  <span key={i}>
                    {i > 0 && <span style={{ color: "var(--brand-text-disabled)", margin: "0 6px" }}>/</span>}
                    {b}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>

        <nav className="topbar__nav">
          <a className={active === "kanban" ? "is-active" : ""}><Icon name="layout-grid" size={15} />Kanban</a>
          <a className={active === "intel" ? "is-active" : ""}><Icon name="layers" size={15} />Intel</a>
          <a className={active === "specialist" ? "is-active" : ""}><Icon name="stethoscope" size={15} />FieldSpecialist 360</a>
          <a className={active === "metrics" ? "is-active" : ""}><Icon name="bar-chart-3" size={15} />Metrics</a>
          <a className={active === "admin" ? "is-active" : ""}><Icon name="settings-2" size={15} />Admin</a>
        </nav>

        <div className="topbar__search">
          <Icon name="search" size={15} />
          <input placeholder="Search case, request, mobile, FieldSpecialist…" defaultValue={caseId ? "" : ""} />
          <kbd>⌘K</kbd>
        </div>

        <div className="topbar__me">
          <span className={"topbar__tier" + (tier === "org_viewer" ? " is-viewer" : "")}>
            {tier === "org_viewer" ? "Viewer" : "Agent"}
          </span>
          <button className="btn btn--ghost btn--sm" style={{ width: 32, padding: 0, justifyContent: "center" }}>
            <Icon name="bell" size={15} />
          </button>
          <div className="avatar avatar--ink">MN</div>
        </div>
      </header>

      <main style={{ flex: 1, padding: dense ? 0 : 24 }}>{children}</main>
    </div>
  );
}

/* ───────── JourneyStepper — the spine of "where am I" ───────── */
function JourneyStepper({ activeId = "new", journey, compact = false }) {
  const J = journey || window.JOURNEY;
  const idx = J.findIndex((s) => s.id === activeId);
  return (
    <div className={"journey" + (compact ? " journey--compact" : "")}>
      {J.map((step, i) => {
        const state = i < idx ? "is-done" : i === idx ? "is-active" : "is-pending";
        return (
          <div key={step.id} className={"journey__step " + state}>
            <div className="journey__dot">
              {i < idx ? <Icon name="check" size={12} stroke={2.5} /> : i + 1}
            </div>
            <div className="journey__label">
              <div className="ttl">{step.label}</div>
              {!compact && <div className="sub">{step.sub}</div>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/* ───────── SourceChip ───────── */
function SourceChip({ source }) {
  const tones = { nps: "orange", social: "red", fd: "amber", sleuth: "outline", webhook: "outline" };
  const labels = { nps: "NPS", social: "Social", fd: "FreshDesk", sleuth: "Sleuth", webhook: "Webhook" };
  return <span className={`chip chip--${tones[source]} chip--dot`}>{labels[source]}</span>;
}

/* ───────── Avatar from initials ───────── */
function AgentAvatar({ id, size = "sm" }) {
  const a = (window.AGENTS || []).find((x) => x.id === id);
  if (!a) return <span className={`avatar ${size === "sm" ? "sm" : ""} avatar--grey`}>?</span>;
  return (
    <span className={`avatar ${size === "sm" ? "sm" : ""}`} style={{ background: a.color }} title={a.name}>
      {a.id}
    </span>
  );
}

/* ───────── SlaDot with optional age tooltip ───────── */
function SlaDot({ sla = "green", age, withAge = false }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <span className={"sla-dot " + sla} />
      {withAge && <span className="ty-caption" style={{ color: sla === "red" ? "var(--sla-red)" : sla === "amber" ? "var(--brand-orange-deep)" : "var(--brand-text-soft)" }}>{age}</span>}
    </span>
  );
}

/* ───────── ConfidenceBar ───────── */
function ConfidenceBar({ value, showPct = true }) {
  const level = value >= 0.7 ? "high" : value >= 0.5 ? "med" : "low";
  return (
    <div className={"confbar " + level}>
      <div className="confbar__track">
        <div className="confbar__fill" style={{ width: `${Math.round(value * 100)}%` }} />
      </div>
      {showPct && <div className="confbar__pct">{Math.round(value * 100)}%</div>}
    </div>
  );
}

/* ───────── Sparkline (SVG, 80×24 default) ───────── */
function Sparkline({ data, w = 100, h = 28, color = "var(--brand-orange)", fill = true }) {
  const min = Math.min(...data); const max = Math.max(...data);
  const range = max - min || 1;
  const step = w / (data.length - 1);
  const points = data.map((v, i) => [i * step, h - ((v - min) / range) * (h - 4) - 2]);
  const d = points.map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
  const dArea = `M0 ${h} L${d.slice(1)} L${w} ${h} Z`;
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} style={{ overflow: "visible" }}>
      {fill && <path d={dArea} fill={color} opacity={0.12} />}
      <path d={d} fill="none" stroke={color} strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={points[points.length - 1][0]} cy={points[points.length - 1][1]} r={2.5} fill={color} />
    </svg>
  );
}

/* ───────── KPI Card ───────── */
function KpiCard({ label, value, unit, delta, sparkline, icon, color = "var(--brand-orange)" }) {
  const dn = (typeof delta === "number" && delta < 0);
  const deltaColor = dn
    ? (label.toLowerCase().includes("dpmo") ? "var(--brand-green)" : "var(--sla-red)")
    : (label.toLowerCase().includes("dpmo") ? "var(--sla-red)" : "var(--brand-green)");
  return (
    <div className="card card--pad">
      <div className="hstack" style={{ marginBottom: 8 }}>
        <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{label}</div>
        <div className="spacer" />
        <span style={{ color: "var(--brand-text-soft)" }}><Icon name={icon} size={14} /></span>
      </div>
      <div className="hstack" style={{ alignItems: "baseline", gap: 8, marginBottom: 6 }}>
        <div className="ty-display tnum" style={{ fontSize: 30 }}>{value}</div>
        {unit && <div className="ty-caption">{unit}</div>}
        <div className="spacer" />
        <div className="hstack" style={{ gap: 4 }}>
          <Icon name={dn ? "trending-down" : "trending-up"} size={14} style={{ color: deltaColor }} />
          <span className="tnum" style={{ font: "600 12px var(--font-mono)", color: deltaColor }}>
            {delta > 0 ? "+" : ""}{delta}
          </span>
        </div>
      </div>
      {sparkline && <Sparkline data={sparkline} w={260} h={36} color={color} />}
    </div>
  );
}

/* ───────── Pencil button ───────── */
function PencilBtn({ onClick }) {
  return (
    <button onClick={onClick} aria-label="Edit"
      style={{
        background: "transparent", border: "1px solid var(--brand-border)", borderRadius: 6,
        width: 26, height: 26, display: "grid", placeItems: "center", color: "var(--brand-text-soft)"
      }}>
      <Icon name="edit-3" size={13} />
    </button>
  );
}

/* ───────── Toast ───────── */
function Toast({ tone = "green", title, sub, show }) {
  const color = tone === "red" ? "var(--sla-red)" : tone === "amber" ? "var(--brand-orange)" : "var(--brand-green)";
  return (
    <div
      style={{
        position: "absolute", left: "50%", bottom: 24, transform: `translate(-50%, ${show ? 0 : 16}px)`,
        opacity: show ? 1 : 0, pointerEvents: show ? "auto" : "none",
        background: "#fff", border: "1px solid var(--brand-border)", borderLeft: `3px solid ${color}`,
        borderRadius: "var(--r-md)", padding: "10px 14px",
        boxShadow: "var(--sh-3)", minWidth: 260,
        display: "flex", gap: 10, alignItems: "center",
        transition: "all .25s ease",
        zIndex: 20,
      }}
    >
      <Icon name="check-circle" size={18} style={{ color }} />
      <div>
        <div className="ty-micro" style={{ color }}>{title}</div>
        {sub && <div className="ty-caption" style={{ color: "var(--brand-text)" }}>{sub}</div>}
      </div>
    </div>
  );
}

/* ───────── Frame — the outer container we drop into each artboard ───────── */
function Frame({ children, height, background = "var(--brand-bg-soft)", style }) {
  return (
    <div style={{
      width: "100%", height: height || "100%",
      background, overflow: "hidden", position: "relative",
      ...style,
    }}>
      {children}
    </div>
  );
}

Object.assign(window, {
  AppShell, JourneyStepper, SourceChip, AgentAvatar, SlaDot, ConfidenceBar,
  Sparkline, KpiCard, PencilBtn, Toast, Frame,
});
