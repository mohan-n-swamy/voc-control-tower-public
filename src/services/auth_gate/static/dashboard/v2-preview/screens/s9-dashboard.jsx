/* global React, Icon, WBR_WEEKS, WBR_MONTHS, WBR_GRID, WBR_SUMMARY_KPIS,
   CHANNEL_DPMO_MATRIX, SUBCAT_WEEK_HEATMAP, MBR_KPIS, MBR_CHANNEL_DPMO,
   TOP10_SUBCATS, TOP_BY_CITY, CATEGORY_DONUT, CAPA_FLAGS, VPP_KPIS, VPP_ROWS,
   TRAINING_WBR_GRID */
const { useState: useS9State } = React;

/* ───────────────────────── Helpers ───────────────────────── */

function ragColor(value, green, amber, dir = "low") {
  // dir="low" → green if <= green, amber if <= amber, else red
  // dir="high" → green if >= green, amber if >= amber, else red
  if (dir === "low") {
    if (value <= green) return "var(--brand-green)";
    if (value <= amber) return "var(--brand-orange)";
    return "var(--sla-red)";
  } else {
    if (value >= green) return "var(--brand-green)";
    if (value >= amber) return "var(--brand-orange)";
    return "var(--sla-red)";
  }
}

function fmtNum(v) {
  if (typeof v !== "number") return v;
  if (v >= 1000) return v.toLocaleString();
  if (Number.isInteger(v)) return String(v);
  return v.toFixed(1);
}

/* Line chart — used inside WBR card panels.
   Shows trend line with point markers; target line overlay if target prop set;
   crisp HTML data labels above key points; x-axis labels below. */
function BarGroup({ data, labels, target, rag_dir = "low", green, amber, height = 140, accent }) {
  const max = Math.max(...data, target || 0) * 1.15;
  const min = Math.min(...data, target || Infinity) * 0.88;
  const yMin = Math.max(0, min);
  const range = max - yMin || 1;

  const W = 100;
  const stepX = data.length > 1 ? W / (data.length - 1) : 0;
  const points = data.map((v, i) => ({
    x: i * stepX,
    y: ((max - v) / range) * 100,
    v,
  }));

  const linePath = points.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(2)} ${p.y.toFixed(2)}`).join(" ");
  const areaPath = `${linePath} L${points[points.length - 1].x.toFixed(2)} 100 L0 100 Z`;

  const last = data[data.length - 1];
  const color = (green != null && amber != null)
    ? ragColor(last, green, amber, rag_dir)
    : (accent || "var(--brand-orange)");

  const targetY = target != null ? ((max - target) / range) * 100 : null;
  const gid = React.useMemo(() => "g" + Math.random().toString(36).slice(2, 9), []);

  // Sparser data labels when the series is long
  // ≤6: every point · 7-9: every other · 10+: every 3rd (always include first + last)
  const skip = data.length <= 6 ? 1 : data.length <= 9 ? 2 : 3;
  const showLabel = (i) => i === 0 || i === points.length - 1 || i % skip === 0;
  const showXLabel = (i) => i === 0 || i === labels.length - 1 || i % skip === 0;

  // Chart drawing area pixel height (band for top labels + band for x-axis)
  const topBand = 18;
  const bottomBand = 16;
  const chartH = height - topBand - bottomBand;

  return (
    <div style={{ position: "relative", height, width: "100%" }}>
      <div style={{ position: "absolute", top: topBand, left: 0, right: 0, height: chartH }}>
        <svg
          viewBox={`0 0 ${W} 100`}
          preserveAspectRatio="none"
          width="100%"
          height="100%"
          style={{ display: "block", overflow: "visible", position: "absolute", inset: 0 }}
        >
          <defs>
            <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%"   stopColor={color} stopOpacity="0.18" />
              <stop offset="100%" stopColor={color} stopOpacity="0" />
            </linearGradient>
          </defs>

          {targetY != null && (
            <line
              x1="0" y1={targetY} x2={W} y2={targetY}
              stroke="var(--brand-orange)" strokeWidth="0.4"
              strokeDasharray="1.5 1.5"
              vectorEffect="non-scaling-stroke"
            />
          )}

          <path d={areaPath} fill={`url(#${gid})`} />
          <path
            d={linePath}
            fill="none"
            stroke={color}
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
          />

          {points.map((p, i) => {
            const isLast = i === points.length - 1;
            return (
              <circle
                key={i}
                cx={p.x}
                cy={p.y}
                r={isLast ? 2.4 : 1.6}
                fill={isLast ? color : "#fff"}
                stroke={color}
                strokeWidth={isLast ? 0 : 1.2}
                vectorEffect="non-scaling-stroke"
              />
            );
          })}
        </svg>

        {/* HTML data labels — crisp at native resolution; only on key points */}
        {points.map((p, i) => {
          if (!showLabel(i)) return null;
          const isLast = i === points.length - 1;
          let xAnchor = "translate(-50%, -100%)";
          if (i === 0)                      xAnchor = "translate(0, -100%)";
          else if (i === points.length - 1) xAnchor = "translate(-100%, -100%)";
          return (
            <div
              key={"lbl" + i}
              style={{
                position: "absolute",
                left: `${p.x}%`,
                top: `${p.y}%`,
                transform: `${xAnchor} translateY(-7px)`,
                font: isLast ? "700 11px var(--font-mono)" : "600 10px var(--font-mono)",
                color: isLast ? color : "var(--brand-text-muted)",
                background: "#fff",
                padding: "1px 4px",
                borderRadius: 3,
                whiteSpace: "nowrap",
                pointerEvents: "none",
                lineHeight: 1,
              }}
            >
              {fmtNum(p.v)}
            </div>
          );
        })}

        {/* Target value label */}
        {target != null && targetY != null && (
          <div style={{
            position: "absolute",
            right: 0,
            top: `${targetY}%`,
            transform: "translateY(-50%)",
            font: "600 9px/1 var(--font-mono)",
            color: "var(--brand-orange-deep)",
            background: "#fff", padding: "1px 4px",
            borderRadius: 3,
            pointerEvents: "none",
            border: "1px solid var(--brand-orange-30)",
          }}>
            target {target}
          </div>
        )}
      </div>

      {/* X-axis labels */}
      <div style={{
        position: "absolute", left: 0, right: 0, bottom: 0,
        display: "flex", gap: 0, height: 14,
      }}>
        {labels.map((l, i) => (
          <div key={i} style={{
            flex: 1, textAlign: "center",
            font: "500 9px var(--font-mono)",
            color: i === labels.length - 1 ? "var(--brand-text-muted)" : "var(--brand-text-disabled)",
            fontWeight: i === labels.length - 1 ? 700 : 500,
            whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
          }}>
            {showXLabel(i) ? l : ""}
          </div>
        ))}
      </div>
    </div>
  );
}

/* ───────────────────────── WBR card ───────────────────────── */
function WBRCard({ metric }) {
  const targetNum = (() => {
    const m = String(metric.target).match(/[\d.]+/);
    return m ? parseFloat(m[0]) : null;
  })();
  const lastWeek = metric.weeks[metric.weeks.length - 1];
  const isOnTarget = targetNum
    ? (metric.rag_dir === "low" ? lastWeek <= targetNum : lastWeek >= targetNum)
    : null;

  return (
    <div className="card" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 12 }}>
      {/* Title row */}
      <div className="hstack" style={{ gap: 8 }}>
        <h4 style={{ margin: 0, font: "600 13px/1.3 var(--font)", color: "var(--brand-text)" }}>{metric.name}</h4>
        {metric.target !== "—" && (
          <span className="chip chip--outline" style={{ height: 18, fontSize: 9, padding: "0 6px" }}>
            target {metric.target}
          </span>
        )}
        <div className="spacer" />
        {isOnTarget != null && (
          <Icon name={isOnTarget ? "check-circle" : "alert-octagon"} size={13}
            style={{ color: isOnTarget ? "var(--brand-green)" : "var(--sla-red)" }} />
        )}
        <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>{metric.owner}</span>
      </div>

      {/* Two-panel chart row */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, alignItems: "stretch" }}>
        <div>
          <div style={{ font: "500 10px var(--font-mono)", color: "var(--brand-text-soft)", letterSpacing: ".04em", textTransform: "uppercase", marginBottom: 6 }}>
            Trailing 6 weeks
          </div>
          <BarGroup
            data={metric.weeks}
            labels={WBR_WEEKS}
            target={targetNum}
            rag_dir={metric.rag_dir}
            green={metric.green}
            amber={metric.amber}
            height={150}
          />
        </div>
        <div>
          <div style={{ font: "500 10px var(--font-mono)", color: "var(--brand-text-soft)", letterSpacing: ".04em", textTransform: "uppercase", marginBottom: 6 }}>
            Trailing 12 months
          </div>
          <BarGroup
            data={metric.months}
            labels={WBR_MONTHS.map((m) => m.split("'")[0])}
            target={targetNum}
            rag_dir={metric.rag_dir}
            green={metric.green}
            amber={metric.amber}
            height={150}
          />
        </div>
      </div>
    </div>
  );
}

/* ───────────────────────── Summary KPI cards ───────────────────────── */
function SummaryKpi({ kpi }) {
  return (
    <div className="card" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 8 }}>
      <div className="ty-micro" style={{ color: "var(--brand-text-soft)", fontFamily: "var(--font-mono)", letterSpacing: ".06em" }}>{kpi.label}</div>
      {kpi.value != null ? (
        <div className="hstack" style={{ alignItems: "baseline", gap: 6 }}>
          <span style={{
            font: "700 26px/1 var(--font)",
            color: kpi.tone === "green" ? "var(--brand-green)" : kpi.tone === "red" ? "var(--sla-red)" : kpi.tone === "amber" ? "var(--brand-orange-deep)" : "var(--brand-text)",
          }}>{kpi.value}{kpi.unit}</span>
          {kpi.delta != null && (
            <span style={{ font: "600 11px var(--font-mono)", color: kpi.delta > 0 ? "var(--brand-green)" : "var(--sla-red)", display: "inline-flex", alignItems: "center", gap: 2 }}>
              <Icon name={kpi.delta > 0 ? "trending-up" : "trending-down"} size={11} />
              {kpi.delta > 0 ? "+" : ""}{kpi.delta}
            </span>
          )}
          {kpi.target && (
            <span className="ty-caption" style={{ marginLeft: "auto", color: "var(--brand-text-disabled)" }}>vs {kpi.target}</span>
          )}
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          {kpi.items.map((it, i) => (
            <div key={i} className="hstack" style={{ gap: 8 }}>
              <span style={{
                width: 18, height: 18, borderRadius: 4,
                background: i === 0 ? "var(--brand-orange)" : i === 1 ? "var(--brand-orange-50)" : "var(--brand-orange-15)",
                color: i < 2 ? "#fff" : "var(--brand-orange-deep)",
                display: "grid", placeItems: "center",
                font: "700 10px/1 var(--font-mono)",
              }}>{i + 1}</span>
              <span className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{it}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* ───────────────────────── Dashboard topbar (dark) ───────────────────────── */
function DashboardTopbar() {
  return (
    <div style={{
      height: 60, padding: "0 22px",
      background: "#0A0A0F", color: "#E8ECF1",
      display: "flex", alignItems: "center", gap: 16,
      borderBottom: "1px solid #1F2128",
    }}>
      <div className="hstack" style={{ gap: 10 }}>
        <img src="assets/emblem-brand.png" alt="NorthstarOps" style={{ width: 28, height: 28, display: "block" }} />
        <div>
          <div style={{ font: "700 14px/1 var(--font)" }}>
            <span style={{ color: "#F7941D" }}>Company</span>
            <span style={{ color: "#17A578" }}> Health</span>
            <span style={{ color: "#E8ECF1" }}> — VOC Dashboard</span>
          </div>
          <div style={{ font: "500 10px/1.4 var(--font-mono)", color: "#9AA3AE", marginTop: 3, letterSpacing: ".04em" }}>
            Voice of Customer Analytics · Live DPMO Tracking
          </div>
        </div>
      </div>

      <div className="spacer" />

      <div style={{ font: "500 11px/1 var(--font-mono)", color: "#9AA3AE", textAlign: "right" }}>
        <div><span style={{ color: "#E8ECF1", fontWeight: 600 }}>13,611</span> records</div>
        <div style={{ marginTop: 3 }}>generated 14-May-26 · 06:00 IST</div>
      </div>
    </div>
  );
}

/* ───────────────────────── Tab nav ───────────────────────── */
const TABS = [
  { id: "voc",      label: "VOC WBR",       icon: "bar-chart-3" },
  { id: "training", label: "Training WBR",  icon: "user" },
  { id: "mbr",      label: "MBR",           icon: "calendar-clock" },
  { id: "capa",     label: "CAPA",          icon: "list-checks" },
  { id: "vpp",      label: "VPP Breakdown", icon: "activity" },
];

function TabNav({ active, setActive }) {
  return (
    <div style={{
      display: "flex", gap: 0,
      padding: "0 22px",
      background: "#fff",
      borderBottom: "1px solid var(--brand-border)",
      height: 48,
    }}>
      {TABS.map((t) => {
        const on = active === t.id;
        return (
          <button key={t.id} onClick={() => setActive(t.id)} style={{
            height: 48, padding: "0 16px", border: 0, background: "transparent",
            color: on ? "var(--brand-text)" : "var(--brand-text-soft)",
            font: "600 13px/1 var(--font)",
            display: "inline-flex", alignItems: "center", gap: 8,
            position: "relative", cursor: "pointer",
          }}>
            <Icon name={t.icon} size={14} />
            {t.label}
            {on && <span style={{
              position: "absolute", left: 12, right: 12, bottom: 0,
              height: 2, background: "var(--brand-orange)", borderRadius: 1,
            }} />}
          </button>
        );
      })}
      <div className="spacer" />
      <button className="btn btn--ghost btn--sm" style={{ alignSelf: "center" }}>
        <Icon name="download" size={13} /> Export CSV
      </button>
    </div>
  );
}

/* ───────────────────────── Week stepper ───────────────────────── */
function WeekStepper({ week, setWeek }) {
  const max = 19;
  return (
    <div style={{
      height: 44, padding: "0 22px",
      background: "#fff",
      borderBottom: "1px solid var(--brand-border-soft)",
      display: "flex", alignItems: "center", gap: 12,
    }}>
      <Icon name="calendar-clock" size={14} style={{ color: "var(--brand-text-soft)" }} />
      <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}>Week reference</span>
      <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
        <button onClick={() => setWeek(Math.max(1, week - 1))} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: "center" }} aria-label="Previous">
          <Icon name="chevron-left" size={13} />
        </button>
        <button onClick={() => setWeek(max)} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: "center" }} aria-label="Reset">
          <Icon name="rotate-ccw" size={13} />
        </button>
        <button onClick={() => setWeek(Math.min(max, week + 1))} className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: "center" }} aria-label="Next" disabled={week === max}>
          <Icon name="chevron-right" size={13} />
        </button>
      </div>
      <span className="ty-mono" style={{ font: "600 13px var(--font-mono)" }}>
        Week {week} of 2026 · trailing 6 weeks ending {WBR_WEEKS[5]}'26
      </span>
      <div className="spacer" />
      <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>last sync · 06:00 IST · static · refreshes nightly</span>
    </div>
  );
}

/* ───────────────────────── VOC WBR tab body ───────────────────────── */
function VOCWBRTab() {
  return (
    <div style={{ padding: "20px 22px 32px" }}>
      {/* 4-card summary */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 14, marginBottom: 24 }}>
        {WBR_SUMMARY_KPIS.map((k) => <SummaryKpi key={k.label} kpi={k} />)}
      </div>

      {/* 9-row paired grid */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 14, marginBottom: 24 }}>
        {WBR_GRID.slice(0, 8).map((m, i) => <WBRCard key={i} metric={m} />)}
      </div>

      {/* Divider — DPMO Contribution */}
      <SectionDivider title="DPMO Contribution by Function & Owner"
        subtitle="Per-function DPMO trend; owners accountable for the trailing 6w direction." />

      <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 14, marginBottom: 24 }}>
        {WBR_GRID.slice(8).map((m, i) => <WBRCard key={i + 100} metric={m} />)}
      </div>

      {/* Category × Channel DPMO matrix */}
      <SectionDivider title="Category × Channel DPMO" subtitle="Trailing 6 weeks · cells coloured by DPMO threshold" />
      <CategoryChannelMatrix />

      {/* DPMO Heatmap */}
      <SectionDivider title="DPMO Heatmap — Subcategory × Week" subtitle="Trailing 6 weeks · darker = more defects per million orders" />
      <SubcatHeatmap />

      {/* Appendix */}
      <SectionDivider title="Appendix · metric formulas & sources" />
      <Appendix />
    </div>
  );
}

function SectionDivider({ title, subtitle }) {
  return (
    <div style={{ margin: "8px 0 14px", paddingBottom: 8, borderBottom: "2px solid var(--brand-border)" }}>
      <div className="ty-h2" style={{ margin: 0 }}>{title}</div>
      {subtitle && <div className="ty-caption" style={{ marginTop: 2 }}>{subtitle}</div>}
    </div>
  );
}

/* ───────────────────────── Category × Channel DPMO matrix ───────────────────────── */
function CategoryChannelMatrix() {
  const { categories, rows } = CHANNEL_DPMO_MATRIX;
  return (
    <div className="card" style={{ padding: 0, marginBottom: 24, overflow: "hidden" }}>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", font: "500 12px var(--font-mono)" }}>
          <thead>
            <tr>
              <th style={{ padding: "10px 14px", textAlign: "left", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1 var(--font)", color: "var(--brand-text-soft)", letterSpacing: ".08em", textTransform: "uppercase" }}>Channel</th>
              {categories.map((c) => (
                <th key={c} style={{ padding: "10px 12px", textAlign: "right", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1.2 var(--font)", color: "var(--brand-text-soft)", letterSpacing: ".04em", whiteSpace: "nowrap" }}>{c}</th>
              ))}
              <th style={{ padding: "10px 12px", textAlign: "right", background: "var(--brand-text)", color: "#fff", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1 var(--font)", letterSpacing: ".08em" }}>OVERALL</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.channel} style={{ background: r.overall ? "var(--brand-bg-softer)" : "transparent" }}>
                <td style={{
                  padding: "10px 14px",
                  font: "700 12px/1 var(--font)",
                  color: r.overall ? "var(--brand-text)" : "var(--brand-text)",
                  borderTop: "1px solid var(--brand-border-soft)",
                  background: r.overall ? "var(--brand-text)" : "transparent",
                  color2: r.overall ? "#fff" : undefined,
                  ...(r.overall ? { color: "#fff" } : {}),
                }}>
                  {r.channel}
                </td>
                {r.vals.slice(0, -1).map((v, i) => {
                  const c = ragColor(v, 8, 18, "low");
                  // intensity tinting
                  const bg = v <= 8 ? "rgba(23,165,120,.10)" : v <= 18 ? "rgba(247,148,29,.10)" : "rgba(192,57,43,.10)";
                  return (
                    <td key={i} style={{
                      padding: "10px 12px", textAlign: "right",
                      borderTop: "1px solid var(--brand-border-soft)",
                      background: bg,
                      color: c, fontWeight: 600,
                    }}>{v.toFixed(1)}</td>
                  );
                })}
                <td style={{
                  padding: "10px 12px", textAlign: "right",
                  background: "var(--brand-text)", color: "#fff", fontWeight: 700,
                  borderTop: "1px solid var(--brand-border-soft)",
                }}>
                  {r.vals[r.vals.length - 1].toFixed(1)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ───────────────────────── Subcategory × Week heatmap ───────────────────────── */
function SubcatHeatmap() {
  const { weeks, rows } = SUBCAT_WEEK_HEATMAP;
  const max = Math.max(...rows.flatMap((r) => r.vals));
  return (
    <div className="card" style={{ padding: 0, marginBottom: 24, overflow: "hidden" }}>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", font: "500 12px var(--font-mono)" }}>
          <thead>
            <tr>
              <th style={{ padding: "10px 14px", textAlign: "left", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1 var(--font)", color: "var(--brand-text-soft)", letterSpacing: ".08em", textTransform: "uppercase", minWidth: 200 }}>Subcategory</th>
              {weeks.map((w) => (
                <th key={w} style={{ padding: "10px 12px", textAlign: "center", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1 var(--font)", color: "var(--brand-text-soft)", letterSpacing: ".04em" }}>{w}'26</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.subcat}>
                <td style={{
                  padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)",
                  font: "500 12px var(--font)", color: "var(--brand-text)",
                }}>
                  {r.subcat}
                </td>
                {r.vals.map((v, i) => {
                  const intensity = v / max;
                  const bg = `rgba(232,67,10,${0.06 + intensity * 0.65})`;
                  const fg = intensity > 0.55 ? "#fff" : "var(--brand-text)";
                  return (
                    <td key={i} style={{
                      padding: "10px 12px", textAlign: "center",
                      background: bg, color: fg,
                      borderTop: "1px solid var(--brand-border-soft)",
                      font: "600 12px var(--font-mono)",
                    }}>
                      {v.toFixed(1)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ───────────────────────── Appendix ───────────────────────── */
function Appendix() {
  // Each row mirrors actual backend SQL — NOT canonical industry formulas.
  // Backend canon: src/services/voc_complaints_api/routes_mbr.py + routes_wbr_grid.py.
  const rows = [
    { metric: "DPMO",                       unit: "defects per million order-opportunities", aggregation: "(complaint_numerator × 1,000,000) / (orders × 86)", source: "voc_complaints.case + voc_metrics.daily_rollup(orders_count)", notes: "86 = DPMO_OPPORTUNITIES constant. Excludes voc_category in DPMO_EXCLUDE." },
    { metric: "Avg NPS",                    unit: "0-5 score (NOT 0-100)", aggregation: "AVG(nps.response.nps)", source: "nps.response", notes: "Scale: 0-5 per mig 055. Green ≥4.0 · Amber ≥3.5." },
    { metric: "Painful Prick Rate /1K",     unit: "painful pricks per 1,000 orders", aggregation: "(painful_pricks / orders) × 1,000", source: "nps.response.is_painful + voc_metrics(orders_count)", notes: "Target <2 /1K." },
    { metric: "Google Ratings > 3 /1K",     unit: "reviews per 1,000 orders (NOT a %)", aggregation: "(reviews_with_stars>3 / orders) × 1,000", source: "social.post(Google Business Reviews) + voc_metrics(orders_count)", notes: "Target ≥15 /1K. 1-day lag." },
    { metric: "Negative Ratings ≤3 /1K",    unit: "reviews per 1,000 orders", aggregation: "(reviews_with_stars≤3 / orders) × 1,000", source: "social.post(Google Business Reviews) + voc_metrics(orders_count)", notes: "Target <0.5 /1K." },
    { metric: "TAT P90",                    unit: "hours", aggregation: "percentile_cont(0.90) over case_tat_v.tat_total_lifecycle_h", source: "voc_complaints.case_tat_v", notes: "Closed cases only. Target <6h." },
    { metric: "CAPA closure",               unit: "% of cases with closed CAPA — M22 (deferred)", aggregation: "closed / (closed + open) × 100", source: "workbench.capa_ticket (NOT YET SHIPPED)", notes: "Placeholder — dashboard renders '—' until M22 lands." },
  ];
  return (
    <div className="card" style={{ padding: 0, overflow: "hidden" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", font: "400 12px var(--font)" }}>
        <thead>
          <tr>
            {["Metric", "Unit", "Aggregation", "Source", "Notes"].map((c) => (
              <th key={c} style={{ padding: "10px 14px", textAlign: "left", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px/1 var(--font)", color: "var(--brand-text-soft)", letterSpacing: ".08em", textTransform: "uppercase" }}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.metric}>
              <td style={{ padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)", fontWeight: 600 }}>{r.metric}</td>
              <td style={{ padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)", fontSize: 11, color: "var(--brand-text)" }}>{r.unit}</td>
              <td style={{ padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)", fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--brand-text-muted)" }}>{r.aggregation}</td>
              <td style={{ padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)", fontFamily: "var(--font-mono)", fontSize: 11, color: "var(--brand-text-muted)" }}>{r.source}</td>
              <td style={{ padding: "10px 14px", borderTop: "1px solid var(--brand-border-soft)", color: "var(--brand-text-soft)" }}>{r.notes}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ───────────────────────── MBR tab body ───────────────────────── */
function MBRTab() {
  return (
    <div style={{ padding: "20px 22px 32px" }}>
      {/* Filter strip */}
      <div style={{
        height: 52, padding: "0 16px",
        background: "#fff", border: "1px solid var(--brand-border)", borderRadius: 10,
        display: "flex", alignItems: "center", gap: 10, marginBottom: 18,
      }}>
        <Icon name="filter" size={14} style={{ color: "var(--brand-text-soft)" }} />
        <FilterPill label="From" value="01 Apr 26" />
        <FilterPill label="To" value="30 Apr 26" />
        <FilterPill label="Channel" value="All" hasArrow />
        <FilterPill label="City" value="All" hasArrow />
        <FilterPill label="Category" value="All" hasArrow />
        <FilterPill label="Source" value="All" hasArrow />
        <div className="spacer" />
        <button className="btn btn--ghost btn--sm">Reset</button>
      </div>

      {/* KPI row · 5 cards */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 12, marginBottom: 18 }}>
        {MBR_KPIS.map((k) => (
          <div key={k.label} className="card" style={{ padding: 14 }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", fontFamily: "var(--font-mono)" }}>{k.label}</div>
            <div className="hstack" style={{ alignItems: "baseline", gap: 6, marginTop: 4 }}>
              <span style={{ font: "700 22px/1 var(--font)" }}>{k.value}</span>
              {k.delta != null && (
                <span style={{ font: "600 11px var(--font-mono)", color: k.delta > 0 ? "var(--brand-green)" : "var(--sla-red)", display: "inline-flex", alignItems: "center", gap: 2 }}>
                  <Icon name={k.delta > 0 ? "trending-up" : "trending-down"} size={11} />
                  {k.delta > 0 ? "+" : ""}{k.delta}
                </span>
              )}
            </div>
          </div>
        ))}
      </div>

      {/* DPMO row · 6 cards channel-coloured top border */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 12, marginBottom: 24 }}>
        {MBR_CHANNEL_DPMO.map((d) => (
          <div key={d.ch} className="card" style={{ padding: 14, borderTop: `3px solid ${d.color}` }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", fontFamily: "var(--font-mono)" }}>{d.ch} DPMO</div>
            <div style={{ font: "700 22px/1 var(--font)", marginTop: 4, color: d.color }}>{d.val.toFixed(1)}</div>
          </div>
        ))}
      </div>

      {/* Charts grid: priority 1 — DPMO tables, where to focus */}
      <SectionDivider title="Priority 1 · where to focus" subtitle="DPMO tables · top issues by subcategory and city" />
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, marginBottom: 24 }}>
        <Top10Table />
        <TopIssueByCity />
      </div>

      {/* Priority 2 — DPMO trends */}
      <SectionDivider title="Priority 2 · are we improving?" subtitle="Subcategory × month heatmap · DPMO trajectory" />
      <SubcatHeatmap />

      {/* Priority 3 — distribution */}
      <SectionDivider title="Priority 3 · distribution reference" />
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, marginBottom: 24 }}>
        <CategoryDonut />
        <ChannelDistribution />
      </div>
    </div>
  );
}

function FilterPill({ label, value, hasArrow }) {
  return (
    <button style={{
      height: 32, padding: "0 12px",
      background: "var(--brand-bg-soft)", border: "1px solid var(--brand-border)",
      borderRadius: 8,
      display: "inline-flex", alignItems: "center", gap: 8,
      font: "500 12px var(--font)", color: "var(--brand-text)",
    }}>
      <span style={{ color: "var(--brand-text-soft)" }}>{label}</span>
      <span style={{ fontWeight: 600 }}>{value}</span>
      {hasArrow && <Icon name="chevron-down" size={12} style={{ color: "var(--brand-text-soft)" }} />}
    </button>
  );
}

function Top10Table() {
  return (
    <div className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "12px 16px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", gap: 8, alignItems: "center" }}>
        <Icon name="bar-chart-3" size={14} style={{ color: "var(--brand-text-muted)" }} />
        <div className="ty-h3">Top 10 subcategories</div>
        <div className="spacer" />
        <span className="ty-caption">vs prior month</span>
      </div>
      {TOP10_SUBCATS.map((s, i) => (
        <div key={s.name} style={{
          display: "grid", gridTemplateColumns: "24px 1fr 80px 70px 100px",
          gap: 10, alignItems: "center",
          padding: "10px 16px", borderTop: i ? "1px solid var(--brand-border-soft)" : "none",
        }}>
          <span style={{
            width: 22, height: 22, borderRadius: 6,
            background: i === 0 ? "var(--brand-orange)" : i < 3 ? "var(--brand-orange-50)" : "var(--brand-bg-soft)",
            color: i < 3 ? "#fff" : "var(--brand-text-soft)",
            display: "grid", placeItems: "center",
            font: "700 10px/1 var(--font-mono)",
          }}>{i + 1}</span>
          <span className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{s.name}</span>
          <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)", textAlign: "right" }}>{s.count}</span>
          <span className="ty-mono tnum" style={{ font: "600 11px var(--font-mono)", textAlign: "right", color: s.mom > 0 ? "var(--sla-red)" : "var(--brand-green)" }}>
            {s.mom > 0 ? "+" : ""}{s.mom.toFixed(1)}%
          </span>
          <div style={{ height: 6, background: "var(--brand-bg-soft)", borderRadius: 999, overflow: "hidden" }}>
            <div style={{ height: "100%", width: `${s.share * 6}%`, background: "var(--brand-orange)", borderRadius: 999 }} />
          </div>
        </div>
      ))}
    </div>
  );
}

function TopIssueByCity() {
  return (
    <div className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "12px 16px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", gap: 8, alignItems: "center" }}>
        <Icon name="map-pin" size={14} style={{ color: "var(--brand-text-muted)" }} />
        <div className="ty-h3">Top issue by city</div>
      </div>
      {TOP_BY_CITY.map((c, i) => (
        <div key={c.city} style={{
          display: "grid", gridTemplateColumns: "60px 1fr 70px",
          gap: 10, alignItems: "center",
          padding: "12px 16px", borderTop: i ? "1px solid var(--brand-border-soft)" : "none",
        }}>
          <span className="ty-mono" style={{ font: "700 13px var(--font-mono)" }}>{c.city}</span>
          <div>
            <div className="ty-body" style={{ fontWeight: 500, fontSize: 12 }}>{c.subcat}</div>
            <div style={{ height: 4, background: "var(--brand-bg-soft)", borderRadius: 999, marginTop: 4, overflow: "hidden" }}>
              <div style={{ height: "100%", width: `${Math.min(100, c.count / 8)}%`, background: "var(--brand-orange)" }} />
            </div>
          </div>
          <span className="ty-mono tnum" style={{ font: "600 13px var(--font-mono)", textAlign: "right" }}>{c.count}</span>
        </div>
      ))}
    </div>
  );
}

function CategoryDonut() {
  const total = CATEGORY_DONUT.reduce((s, c) => s + c.count, 0);
  let acc = 0;
  return (
    <div className="card" style={{ padding: 16, display: "flex", gap: 18, alignItems: "center" }}>
      <div style={{ flexShrink: 0 }}>
        <svg width="160" height="160" viewBox="0 0 100 100">
          {CATEGORY_DONUT.map((c, i) => {
            const start = (acc / total) * 360;
            const sweep = (c.count / total) * 360;
            acc += c.count;
            const r = 38, cx = 50, cy = 50;
            const startRad = (start - 90) * Math.PI / 180;
            const endRad = (start + sweep - 90) * Math.PI / 180;
            const x1 = cx + r * Math.cos(startRad);
            const y1 = cy + r * Math.sin(startRad);
            const x2 = cx + r * Math.cos(endRad);
            const y2 = cy + r * Math.sin(endRad);
            const largeArc = sweep > 180 ? 1 : 0;
            return (
              <path key={i}
                d={`M${cx} ${cy} L${x1} ${y1} A${r} ${r} 0 ${largeArc} 1 ${x2} ${y2} Z`}
                fill={c.color}
                stroke="#fff" strokeWidth={0.6}
              />
            );
          })}
          <circle cx="50" cy="50" r="22" fill="#fff" />
          <text x="50" y="48" textAnchor="middle" style={{ font: "700 9px var(--font-mono)", fill: "var(--brand-text)" }}>{total.toLocaleString()}</text>
          <text x="50" y="58" textAnchor="middle" style={{ font: "500 5px var(--font)", fill: "var(--brand-text-soft)" }}>complaints</text>
        </svg>
      </div>
      <div style={{ flex: 1 }}>
        <div className="ty-h3" style={{ marginBottom: 8 }}>Category breakdown</div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
          {CATEGORY_DONUT.map((c) => (
            <div key={c.name} className="hstack" style={{ gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: 2, background: c.color }} />
              <span className="ty-caption" style={{ flex: 1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{c.name}</span>
              <span className="ty-mono tnum" style={{ font: "600 11px var(--font-mono)" }}>{Math.round((c.count / total) * 100)}%</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function ChannelDistribution() {
  const data = [
    { ch: "D2C",     count: 5421 },
    { ch: "B2C",     count: 3812 },
    { ch: "Partner", count: 2241 },
    { ch: "ServiceHub",     count: 1391 },
    { ch: "Amazon",  count: 746 },
  ];
  const max = Math.max(...data.map((d) => d.count));
  return (
    <div className="card" style={{ padding: 16 }}>
      <div className="hstack" style={{ marginBottom: 14, gap: 8 }}>
        <Icon name="bar-chart-3" size={14} style={{ color: "var(--brand-text-muted)" }} />
        <div className="ty-h3">Channel distribution</div>
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        {data.map((d) => (
          <div key={d.ch} style={{ display: "grid", gridTemplateColumns: "70px 1fr 70px", gap: 10, alignItems: "center" }}>
            <span className="ty-mono" style={{ font: "600 12px var(--font-mono)" }}>{d.ch}</span>
            <div style={{ height: 14, background: "var(--brand-bg-soft)", borderRadius: 4, overflow: "hidden" }}>
              <div style={{ height: "100%", width: `${(d.count / max) * 100}%`, background: "var(--brand-orange)", borderRadius: 4 }} />
            </div>
            <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)", textAlign: "right" }}>{d.count}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ───────────────────────── Training WBR tab body ───────────────────────── */
function TrainingTab() {
  return (
    <div style={{ padding: "20px 22px 32px" }}>
      <SectionDivider title="Training metrics · trailing 6 weeks + 12 months" subtitle="22 metrics across VPP · NHT · Retraining · Recertification · Audit. Shown: top 6." />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 14 }}>
        {TRAINING_WBR_GRID.map((m, i) => (
          <WBRCard key={i} metric={{ ...m, owner: "Training", rag_dir: "high", green: parseFloat(m.target.replace(/[^\d.]/g, "")) || 80, amber: (parseFloat(m.target.replace(/[^\d.]/g, "")) || 80) - 8 }} />
        ))}
      </div>
    </div>
  );
}

/* ───────────────────────── CAPA tab body ───────────────────────── */
function CAPATab() {
  return (
    <div style={{ padding: "20px 22px 32px" }}>
      <SectionDivider title="Validation flags summary" />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 24 }}>
        {CAPA_FLAGS.map((f) => (
          <div key={f.label} className="card" style={{ padding: 16, borderLeft: `3px solid ${
            f.tone === "red" ? "var(--sla-red)" : f.tone === "orange" ? "var(--brand-orange)" : f.tone === "amber" ? "var(--brand-orange-deep)" : "var(--brand-green)"
          }` }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", fontFamily: "var(--font-mono)" }}>{f.label}</div>
            <div style={{ font: "700 28px/1 var(--font)", marginTop: 6, color: f.tone === "red" ? "var(--sla-red)" : "var(--brand-text)" }}>{f.value}</div>
          </div>
        ))}
      </div>

      <SectionDivider title="CAPA & Kaizen metrics · trailing 6 weeks" />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 14, marginBottom: 24 }}>
        <WBRCard metric={{
          name: "CAPA closure rate",  owner: "Training", target: "≥75%", rag_dir: "high", green: 75, amber: 65,
          weeks: [68, 71, 70, 72, 74, 73], months: [60, 62, 65, 67, 69, 70, 71, 71, 72, 73, 73, 73],
        }} />
        <WBRCard metric={{
          name: "Avg time-to-close (days)",  owner: "Training", target: "<5", rag_dir: "low", green: 5, amber: 7,
          weeks: [6.4, 5.9, 5.5, 5.2, 4.8, 4.6], months: [8.1, 7.4, 6.8, 6.4, 5.9, 5.6, 5.3, 5.1, 4.9, 4.7, 4.6, 4.6],
        }} />
      </div>

      <SectionDivider title="Validation flag detail · open + overdue" />
      <div className="card" style={{ padding: 0, overflow: "hidden" }}>
        <div style={{ display: "grid", gridTemplateColumns: "100px 140px 1fr 100px 120px 90px", gap: 12, padding: "10px 16px", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px var(--font)", letterSpacing: ".08em", textTransform: "uppercase", color: "var(--brand-text-soft)" }}>
          <span>CAPA</span><span>FieldSpecialist</span><span>Issue</span><span>Severity</span><span>Due</span><span></span>
        </div>
        {[
          { id: "CAPA-26-00231", specialist: "Ravi K. · E-1234",   issue: "Behavioural — 3rd offence", sev: 4, due: "−3d · overdue" },
          { id: "CAPA-26-00229", specialist: "Kiran S. · E-1102",  issue: "Multi-prick · SOP",         sev: 3, due: "−1d · overdue" },
          { id: "CAPA-26-00228", specialist: "Asha P. · E-1340",   issue: "Sample handling",          sev: 3, due: "tomorrow" },
          { id: "CAPA-26-00227", specialist: "Yash D. · E-1521",   issue: "Customer-facing tone",     sev: 2, due: "in 3 days" },
        ].map((r) => (
          <div key={r.id} style={{ display: "grid", gridTemplateColumns: "100px 140px 1fr 100px 120px 90px", gap: 12, padding: "12px 16px", borderTop: "1px solid var(--brand-border-soft)", alignItems: "center" }}>
            <span className="ty-mono tnum" style={{ font: "600 11px var(--font-mono)" }}>{r.id}</span>
            <span className="ty-body" style={{ fontSize: 12 }}>{r.specialist}</span>
            <span className="ty-body" style={{ fontSize: 12 }}>{r.issue}</span>
            <span style={{ font: "700 12px var(--font-mono)", color: r.sev >= 4 ? "var(--sla-red)" : r.sev >= 3 ? "var(--brand-orange-deep)" : "var(--brand-text-soft)" }}>S{r.sev}</span>
            <span className="ty-caption tnum" style={{ color: r.due.includes("overdue") ? "var(--sla-red)" : "var(--brand-text-muted)" }}>{r.due}</span>
            <button className="btn btn--ghost btn--sm" style={{ justifySelf: "end" }}>Open</button>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ───────────────────────── VPP tab body ───────────────────────── */
function VPPTab() {
  return (
    <div style={{ padding: "20px 22px 32px" }}>
      <div style={{
        height: 52, padding: "0 16px",
        background: "#fff", border: "1px solid var(--brand-border)", borderRadius: 10,
        display: "flex", alignItems: "center", gap: 10, marginBottom: 16,
      }}>
        <Icon name="filter" size={14} style={{ color: "var(--brand-text-soft)" }} />
        <FilterPill label="From" value="07 May 26" />
        <FilterPill label="To" value="14 May 26" />
        <FilterPill label="City" value="All" hasArrow />
        <FilterPill label="Issue" value="All" hasArrow />
        <FilterPill label="FieldSpecialist" value="—" />
        <FilterPill label="Request" value="—" />
        <div className="spacer" />
        <button className="btn btn--ghost btn--sm">Reset</button>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 18 }}>
        {VPP_KPIS.map((k) => (
          <div key={k.label} className="card" style={{ padding: 16 }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", fontFamily: "var(--font-mono)" }}>{k.label}</div>
            <div style={{ font: "700 22px/1 var(--font)", marginTop: 4 }}>{k.value}</div>
          </div>
        ))}
      </div>

      <SectionDivider title="Painful prick / Multiple pricks · all entries" subtitle={`${VPP_ROWS.length} entries in the window`} />
      <div className="card" style={{ padding: 0, overflow: "hidden" }}>
        <div style={{ display: "grid", gridTemplateColumns: "80px 120px 60px 120px 1fr 60px 110px 130px", gap: 12, padding: "10px 16px", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border)", font: "600 10px var(--font)", letterSpacing: ".08em", textTransform: "uppercase", color: "var(--brand-text-soft)" }}>
          <span>Date</span><span>Request</span><span>City</span><span>Hub</span><span>FieldSpecialist</span><span>Att.</span><span>Issue</span><span>Customer</span>
        </div>
        {VPP_ROWS.map((r, i) => (
          <div key={i} style={{ display: "grid", gridTemplateColumns: "80px 120px 60px 120px 1fr 60px 110px 130px", gap: 12, padding: "12px 16px", borderTop: "1px solid var(--brand-border-soft)", alignItems: "center" }}>
            <span className="ty-caption tnum">{r.date}</span>
            <span className="ty-mono tnum" style={{ font: "600 11px var(--font-mono)" }}>{r.req}</span>
            <span className="chip chip--outline" style={{ height: 18, fontSize: 9, padding: "0 6px" }}>{r.city}</span>
            <span className="ty-caption tnum">{r.hub}</span>
            <span className="ty-body" style={{ fontSize: 12, fontWeight: 500 }}>{r.specialist}</span>
            <span style={{ font: "700 13px var(--font-mono)", color: r.attempts >= 3 ? "var(--sla-red)" : "var(--brand-orange-deep)" }}>{r.attempts}×</span>
            <span className={`chip ${r.attempts >= 3 ? "chip--red" : "chip--amber"}`} style={{ height: 18, fontSize: 9, padding: "0 6px" }}>{r.issue}</span>
            <span className="ty-mono" style={{ font: "500 11px var(--font-mono)", color: "var(--brand-text-soft)" }}>{r.customer}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ───────────────────────── Main S9 dashboard ───────────────────────── */
function S9Dashboard({ initialTab = "voc" }) {
  const [tab, setTab] = useS9State(initialTab);
  const [week, setWeek] = useS9State(19);

  return (
    <div style={{ background: "var(--brand-bg-soft)", minHeight: "100%" }}>
      <DashboardTopbar />
      <TabNav active={tab} setActive={setTab} />
      {(tab === "voc" || tab === "training") && <WeekStepper week={week} setWeek={setWeek} />}
      {tab === "voc"      && <VOCWBRTab />}
      {tab === "training" && <TrainingTab />}
      {tab === "mbr"      && <MBRTab />}
      {tab === "capa"     && <CAPATab />}
      {tab === "vpp"      && <VPPTab />}
    </div>
  );
}

window.S9Dashboard = S9Dashboard;
