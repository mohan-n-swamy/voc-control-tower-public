/* global React, Icon, AppShell, SPECIALIST_LEADERBOARD, SPECIALIST_SEARCH_RESULTS */
const { useState: useE1State } = React;

function E1Search({ initialQuery = "", showResults = false }) {
  const [q, setQ] = useE1State(initialQuery);
  const [metric, setMetric] = useE1State("vpp_per_1000"); // vpp_per_1000 | nps_p50
  const [window, setWindow] = useE1State("90d"); // 90d | lifetime
  const [count, setCount] = useE1State(10); // 10 | 5
  const [includeInactive, setIncludeInactive] = useE1State(false);
  const [excludeRunners, setExcludeRunners] = useE1State(true);

  const isSearching = !!q && (showResults || q.length > 0);
  const detected = detectQueryType(q);

  const lb = SPECIALIST_LEADERBOARD;
  const bestRows = (metric === "vpp_per_1000" ? lb.best : [...lb.best].reverse()).slice(0, count);
  const worstRows = (metric === "vpp_per_1000" ? lb.worst : [...lb.worst].reverse()).slice(0, count);

  const metricLabel = metric === "vpp_per_1000" ? "VPP /1000" : "Avg NPS";
  const winLabel = window === "90d" ? "90d" : "Lifetime";

  return (
    <AppShell active="specialist" breadcrumbs={["FieldSpecialist 360"]} dense>
      <div style={{ padding: "24px 24px 48px", maxWidth: 1240, margin: "0 auto" }}>
        {/* Page title */}
        <div style={{ marginBottom: 18 }}>
          <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
          <p className="ty-caption" style={{ margin: "4px 0 0", color: "var(--brand-text-soft)" }}>
            Search any FieldSpecialist by name, FieldSpecialist ID, EMP code, request ID, or phone. Default scope: active FieldSpecialist only.
          </p>
        </div>

        {/* Search bar */}
        <div className="card" style={{ padding: 16, marginBottom: 16 }}>
          <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 10, alignItems: "center" }}>
            <div style={{ position: "relative" }}>
              <Icon name="search" size={16} style={{ position: "absolute", left: 12, top: 12, color: "var(--brand-text-soft)" }} />
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Try: Rajesh, E1234, EMP5678, BLR1006919, 98••••3210 or last 4 digits"
                style={{
                  width: "100%", height: 40,
                  padding: "0 12px 0 38px",
                  border: "1px solid var(--brand-border)", borderRadius: 10,
                  background: "#fff",
                  font: "500 14px var(--font)", color: "var(--brand-text)",
                }}
              />
            </div>
            <button className="btn btn--primary"><Icon name="search" size={14} /> Search</button>
          </div>

          {/* Gate toggles */}
          <div className="hstack" style={{ marginTop: 12, gap: 14 }}>
            <GateToggle label="Include inactive" checked={includeInactive} onChange={setIncludeInactive} />
            <GateToggle label="Exclude runners"  checked={excludeRunners}  onChange={setExcludeRunners} />
            <div className="spacer" />
            {/* Auto-detect badge */}
            {q && (
              <span className="chip chip--orange chip--dot">
                Detected: {detected}
              </span>
            )}
          </div>
        </div>

        {/* Leaderboard OR search results — single focus */}
        {isSearching ? (
          <SearchResultsView q={q} detected={detected} />
        ) : (
          <>
            {/* Leaderboard toggle row */}
            <div className="hstack" style={{ marginBottom: 14, padding: "0 4px", gap: 18 }}>
              <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>Best & Worst FieldSpecialist</h2>
              <div className="spacer" />
              <ChipGroup label="Metric"
                value={metric} onChange={setMetric}
                options={[{ id: "vpp_per_1000", label: "VPP /1000" }, { id: "nps_p50", label: "Avg NPS" }]} />
              <ChipGroup label="Window"
                value={window} onChange={setWindow}
                options={[{ id: "90d", label: "90d" }, { id: "lifetime", label: "Lifetime" }]} />
              <ChipGroup label="Count"
                value={count} onChange={setCount}
                options={[{ id: 10, label: "10" }, { id: 5, label: "5" }]} />
            </div>

            {/* Two-column leaderboard */}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, alignItems: "start" }}>
              <LeaderboardColumn
                kind="best"
                metric={metric}
                metricLabel={metricLabel}
                winLabel={winLabel}
                rows={bestRows}
              />
              <LeaderboardColumn
                kind="worst"
                metric={metric}
                metricLabel={metricLabel}
                winLabel={winLabel}
                rows={worstRows}
              />
            </div>

            {/* Sparse-data footnote */}
            <div className="hstack" style={{ marginTop: 12, gap: 6, color: "var(--brand-text-disabled)" }}>
              <Icon name="info" size={11} />
              <span className="ty-caption" style={{ fontSize: 11 }}>
                Leaderboard candidacy requires ≥ 100 completed draws in {winLabel.toLowerCase()} window. Below the floor, FieldSpecialist are excluded — not shown as "—".
              </span>
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}

/* ───────── helpers ───────── */
function detectQueryType(q) {
  if (!q) return "—";
  if (/^[Ee][Mm][Pp]\d+$/.test(q) || /^EH\d+$/i.test(q)) return "Employee code";
  if (/^[Ee]\d+$/.test(q) || /^\d{6,}$/.test(q)) return "FieldSpecialist ID";
  if (/^[A-Za-z]{2,4}\d{4,}$/.test(q) || /^[Rr][Ee][Qq]-?\d+$/.test(q)) return "Request ID · 2-hop";
  if (/^\d{10}$/.test(q)) return "Phone";
  if (/^\d{4}$/.test(q)) return "Phone last-4";
  if (q.length >= 2 && /[a-zA-Z]/.test(q)) return "Name search";
  return "—";
}

function GateToggle({ label, checked, onChange }) {
  return (
    <label style={{ display: "inline-flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
      <span style={{
        width: 16, height: 16, borderRadius: 4,
        border: `1.5px solid ${checked ? "var(--brand-orange)" : "var(--brand-border)"}`,
        background: checked ? "var(--brand-orange)" : "#fff",
        display: "grid", placeItems: "center",
        transition: "all .12s",
      }}>
        {checked && <Icon name="check" size={10} stroke={3} style={{ color: "#fff" }} />}
      </span>
      <span className="ty-caption" style={{ color: "var(--brand-text)", fontWeight: 500 }}>{label}</span>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} style={{ display: "none" }} />
    </label>
  );
}

function ChipGroup({ label, value, onChange, options }) {
  return (
    <div className="hstack" style={{ gap: 8 }}>
      <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}>{label}</span>
      <div style={{ display: "inline-flex", padding: 3, background: "var(--brand-bg-soft)", border: "1px solid var(--brand-border)", borderRadius: 8 }}>
        {options.map((o) => (
          <button key={o.id} onClick={() => onChange(o.id)} style={{
            padding: "4px 10px", border: 0, borderRadius: 5,
            background: value === o.id ? "#fff" : "transparent",
            color: value === o.id ? "var(--brand-text)" : "var(--brand-text-soft)",
            font: "600 12px var(--font)",
            boxShadow: value === o.id ? "var(--sh-1)" : "none",
            cursor: "pointer",
          }}>{o.label}</button>
        ))}
      </div>
    </div>
  );
}

/* ───────── Leaderboard column ───────── */
function LeaderboardColumn({ kind, metric, metricLabel, winLabel, rows }) {
  const isBest = kind === "best";
  const accent = isBest ? "var(--brand-green)" : "var(--sla-red)";
  const lighter = isBest ? "var(--brand-green-15)" : "#FDECEA";

  return (
    <div className="card" style={{ padding: 0, overflow: "hidden", borderLeft: `4px solid ${accent}` }}>
      {/* Header */}
      <div style={{
        padding: "14px 18px",
        borderBottom: "1px solid var(--brand-border-soft)",
        display: "flex", alignItems: "center", gap: 10,
        background: lighter,
      }}>
        <Icon name={isBest ? "check-circle" : "alert-triangle"} size={16} style={{ color: accent }} />
        <div>
          <div style={{ font: "700 14px/1.2 var(--font)", color: accent === "var(--brand-green)" ? "var(--brand-green-deep)" : "var(--sla-red)" }}>
            {isBest ? "Best" : "Worst"} {rows.length} · {winLabel} · {metricLabel}
          </div>
          <div className="ty-caption" style={{ color: "var(--brand-text-muted)", marginTop: 2 }}>
            {isBest
              ? (metric === "vpp_per_1000" ? "Lowest VPP — fewest painful pricks" : "Highest NPS — happiest customers")
              : (metric === "vpp_per_1000" ? "Highest VPP — most painful pricks" : "Lowest NPS — unhappiest customers")}
          </div>
        </div>
      </div>

      {/* Rows */}
      <div>
        {rows.map((r) => (
          <div key={r.emp_id} style={{
            display: "grid",
            gridTemplateColumns: "32px 1fr auto",
            gap: 12, alignItems: "center",
            padding: "12px 18px",
            borderTop: "1px solid var(--brand-border-soft)",
            borderLeft: `2px solid ${accent}`,
            cursor: "pointer",
            transition: "background .12s",
          }}
          onMouseEnter={(e) => e.currentTarget.style.background = "var(--brand-bg-softer)"}
          onMouseLeave={(e) => e.currentTarget.style.background = "transparent"}
          >
            {/* Rank chip */}
            <span style={{
              width: 28, height: 28, borderRadius: 6,
              background: r.rank === 1 ? accent : "var(--brand-bg-soft)",
              color: r.rank === 1 ? "#fff" : "var(--brand-text-muted)",
              display: "grid", placeItems: "center",
              font: "700 13px var(--font-mono)",
              flexShrink: 0,
            }}>{r.rank}</span>

            {/* Name + meta */}
            <div style={{ minWidth: 0 }}>
              <div style={{ font: "700 14px/1.2 var(--font)", color: "var(--brand-text)" }}>{r.name}</div>
              <div className="ty-caption" style={{ marginTop: 2, color: "var(--brand-text-muted)" }}>
                {r.hub} · {r.city}
              </div>
            </div>

            {/* Metric + tenure (right-aligned stack) */}
            <div style={{ textAlign: "right" }}>
              <div style={{ font: "700 14px/1 var(--font-mono)", color: accent === "var(--brand-green)" ? "var(--brand-green-deep)" : "var(--sla-red)" }}>
                {metric === "vpp_per_1000" ? `${r.value} ${r.unit}` : `${r.value}`}
              </div>
              <div className="ty-caption tnum" style={{ marginTop: 2, color: "var(--brand-text-soft)" }}>
                {r.draws} draws · {r.tenure}
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ───────── Search results view (replaces leaderboard when search is active) ───────── */
function SearchResultsView({ q, detected }) {
  const rows = SPECIALIST_SEARCH_RESULTS;
  return (
    <div>
      <div className="hstack" style={{ marginBottom: 12, padding: "0 4px", gap: 10 }}>
        <span style={{ font: "600 14px var(--font)" }}>{rows.length} results for "{q}"</span>
        <span className="chip chip--outline">{detected}</span>
        <div className="spacer" />
        <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>Press Enter or click a row to open</span>
      </div>

      <div className="card" style={{ padding: 0, overflow: "hidden" }}>
        <div style={{
          display: "grid", gridTemplateColumns: "44px 1fr 200px 100px 60px 110px",
          gap: 12, padding: "10px 18px",
          background: "var(--brand-bg-softer)",
          borderBottom: "1px solid var(--brand-border)",
          font: "600 10px var(--font)", letterSpacing: ".08em", textTransform: "uppercase",
          color: "var(--brand-text-soft)",
        }}>
          <span></span>
          <span>Name</span>
          <span>Hub</span>
          <span>City</span>
          <span>Stripe</span>
          <span>Status</span>
        </div>

        {rows.map((r) => (
          <div key={r.emp_id} style={{
            display: "grid",
            gridTemplateColumns: "44px 1fr 200px 100px 60px 110px",
            gap: 12, alignItems: "center",
            padding: "12px 18px",
            borderTop: "1px solid var(--brand-border-soft)",
            cursor: "pointer",
          }}>
            <div className="avatar" style={{ width: 32, height: 32, background: r.status === "exited" ? "var(--brand-grey-50)" : "var(--brand-orange)", fontSize: 11 }}>
              {r.initials}
            </div>
            <div style={{ minWidth: 0 }}>
              <div style={{ font: "700 14px/1.2 var(--font)" }}>{r.name}</div>
              <div className="ty-caption tnum" style={{ marginTop: 2, color: "var(--brand-text-soft)" }}>
                {r.emp_id} · E{r.specialist_id}
              </div>
            </div>
            <span className="ty-body" style={{ fontSize: 13 }}>{r.hub}</span>
            <span className="ty-caption tnum" style={{ fontWeight: 600 }}>{r.city}</span>
            <span className="chip chip--outline" style={{ height: 22 }}>{r.stripe}</span>
            {r.status === "active" ? (
              <span className="chip chip--green chip--dot">ACTIVE</span>
            ) : (
              <span className="chip chip--outline">EXITED</span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

window.E1Search = E1Search;
