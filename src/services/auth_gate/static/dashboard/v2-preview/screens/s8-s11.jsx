/* global React, Icon, AppShell, SEARCH_RESULTS, Sparkline, KpiCard, METRICS, SEGMENTS, ROUTING_RULES, UNMATCHED, NOTIFICATIONS, SIMILAR_CLUSTER, SourceChip, AgentAvatar */
const { useState: useSXState } = React;

/* ═══════════ S8 — Global search overlay (always-on header search) ═══════════ */
function S8Search() {
  const [q, setQ] = useSXState("BLR1007556");

  return (
    <div style={{ background: "#0B0D10AA", width: "100%", height: "100%", position: "relative" }}>
      {/* Mock app behind */}
      <AppShell active="kanban" dense>
        <div style={{ padding: 24 }}>
          <div className="card" style={{ height: 280, opacity: 0.45 }} />
          <div className="card" style={{ height: 280, opacity: 0.35, marginTop: 12 }} />
        </div>
      </AppShell>

      {/* Search panel */}
      <div style={{
        position: "absolute", top: 64, left: "50%", transform: "translateX(-50%)",
        width: "min(720px, calc(100% - 48px))",
        background: "#fff", borderRadius: 14,
        border: "1px solid var(--brand-border)",
        boxShadow: "0 24px 60px rgba(0,0,0,.18)",
        overflow: "hidden",
      }}>
        {/* Input */}
        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "14px 18px", borderBottom: "1px solid var(--brand-border)" }}>
          <Icon name="search" size={18} style={{ color: "var(--brand-text-muted)" }} />
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Type request_id, mobile last 4, VOC-id, ticket, customer name…"
            style={{ flex: 1, height: 30, border: 0, background: "transparent", outline: 0, font: "500 16px var(--font)", color: "var(--brand-text)" }}
          />
          <kbd style={{ font: "500 11px var(--font-mono)", color: "var(--brand-text-soft)", padding: "3px 8px", background: "var(--brand-bg-soft)", borderRadius: 6, border: "1px solid var(--brand-border)" }}>esc</kbd>
        </div>

        {/* Inferred shape */}
        <div style={{ padding: "10px 18px", background: "var(--brand-bg-softer)", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", gap: 10, alignItems: "center" }}>
          <Icon name="sparkles" size={13} style={{ color: "var(--brand-orange)" }} />
          <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
            Detected <strong>BLR request_id</strong> · routing to <code>/v1/search?type=request_id</code>
          </span>
          <div className="spacer" />
          <span className="ty-caption tnum" style={{ color: "var(--brand-text-soft)" }}>6 matches · 184ms</span>
        </div>

        {/* Results */}
        <div style={{ maxHeight: 440, overflowY: "auto" }}>
          <SearchGroup title="Cases" count={SEARCH_RESULTS.cases.length} icon="layout-grid">
            {SEARCH_RESULTS.cases.map((r, i) => (
              <SearchRow key={r.id} highlight={i === 0}>
                <span className="ty-mono" style={{ font: "600 12px var(--font-mono)" }}>{r.id}</span>
                <SourceChip source={r.source} />
                <span className="ty-body">{r.title}</span>
                <div className="spacer" />
                <span className="ty-caption tnum">{r.t}</span>
              </SearchRow>
            ))}
          </SearchGroup>
          <SearchGroup title="FieldSpecialist" count={SEARCH_RESULTS.specialist.length} icon="stethoscope">
            {SEARCH_RESULTS.specialist.map((r) => (
              <SearchRow key={r.id}>
                <span className="ty-mono" style={{ font: "600 12px var(--font-mono)" }}>{r.id}</span>
                <span className="ty-body" style={{ fontWeight: 600 }}>{r.name}</span>
                <span className="ty-caption">{r.meta}</span>
                <div className="spacer" />
                <Icon name="external-link" size={12} style={{ color: "var(--brand-text-soft)" }} />
              </SearchRow>
            ))}
          </SearchGroup>
          <SearchGroup title="Complaints — legacy" count={SEARCH_RESULTS.legacy.length} icon="history">
            {SEARCH_RESULTS.legacy.map((r) => (
              <SearchRow key={r.id}>
                <span className="ty-mono" style={{ font: "600 12px var(--font-mono)", color: "var(--brand-text-muted)" }}>{r.id}</span>
                <span className="ty-body" style={{ color: "var(--brand-text-muted)" }}>{r.title}</span>
                <div className="spacer" />
                <span className="ty-caption tnum">{r.t}</span>
              </SearchRow>
            ))}
          </SearchGroup>
        </div>

        {/* Footer hints */}
        <div style={{ padding: "10px 18px", borderTop: "1px solid var(--brand-border)", display: "flex", gap: 16, font: "500 11px var(--font)", color: "var(--brand-text-soft)" }}>
          <span><kbd style={{ font: "500 10px var(--font-mono)", padding: "1px 5px", background: "var(--brand-bg-soft)", borderRadius: 3, border: "1px solid var(--brand-border)" }}>↑↓</kbd> navigate</span>
          <span><kbd style={{ font: "500 10px var(--font-mono)", padding: "1px 5px", background: "var(--brand-bg-soft)", borderRadius: 3, border: "1px solid var(--brand-border)" }}>↵</kbd> open</span>
          <span><kbd style={{ font: "500 10px var(--font-mono)", padding: "1px 5px", background: "var(--brand-bg-soft)", borderRadius: 3, border: "1px solid var(--brand-border)" }}>⌘ K</kbd> close</span>
          <div className="spacer" />
          <span>tier-aware · agent sees full PII; viewer sees masked</span>
        </div>
      </div>
    </div>
  );
}

function SearchGroup({ title, count, icon, children }) {
  return (
    <div style={{ padding: "8px 0 12px", borderBottom: "1px solid var(--brand-border-soft)" }}>
      <div style={{ padding: "6px 18px", display: "flex", gap: 8, alignItems: "center" }}>
        <Icon name={icon} size={13} style={{ color: "var(--brand-text-soft)" }} />
        <span className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{title}</span>
        <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>{count}</span>
      </div>
      {children}
    </div>
  );
}

function SearchRow({ children, highlight }) {
  return (
    <div style={{
      padding: "10px 18px", display: "flex", gap: 12, alignItems: "center",
      background: highlight ? "var(--brand-orange-15)" : "transparent",
      cursor: "pointer",
    }}>
      <Icon name="corner-down-right" size={12} style={{ color: "var(--brand-text-disabled)" }} />
      {children}
    </div>
  );
}

/* ═══════════ S9 — Metrics dashboard ═══════════ */
function S9Metrics() {
  const [win, setWin] = useSXState("daily");

  return (
    <AppShell active="metrics" dense>
      <div style={{ padding: "20px 24px 40px" }}>
        <div className="hstack" style={{ marginBottom: 6 }}>
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Metrics</h1>
          <span className="ty-caption">last refresh 3 min ago · M28 rollups</span>
          <div className="spacer" />
          {/* Window toggle */}
          <div style={{ display: "flex", gap: 2, padding: 3, background: "var(--brand-bg)", border: "1px solid var(--brand-border)", borderRadius: 8 }}>
            {[{ id: "daily", l: "Daily" }, { id: "weekly", l: "Weekly" }, { id: "monthly", l: "Monthly" }].map((o) => (
              <button key={o.id} onClick={() => setWin(o.id)} style={{
                padding: "5px 12px", border: 0, borderRadius: 5,
                background: win === o.id ? "var(--brand-orange-15)" : "transparent",
                color: win === o.id ? "var(--brand-orange-deep)" : "var(--brand-text-soft)",
                font: "600 12px var(--font)",
              }}>{o.l}</button>
            ))}
          </div>
          <button className="btn btn--ghost btn--sm"><Icon name="map-pin" size={13} /> Hub · all</button>
          <button className="btn btn--ghost btn--sm"><Icon name="filter" size={13} /> Category</button>
          <button className="btn btn--ghost btn--sm"><Icon name="download" size={13} /> Export CSV</button>
        </div>

        {/* KPI row */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 18 }}>
          <KpiCard label="Volume · 30d" value={METRICS.volume.value.toLocaleString()} delta={METRICS.volume.delta} sparkline={METRICS.volume.sparkline} icon="bar-chart-3" color="var(--brand-orange)" />
          <KpiCard label="Avg NPS · 30d" value={METRICS.nps.value} delta={METRICS.nps.delta} sparkline={METRICS.nps.sparkline} icon="line-chart" color="var(--brand-green)" />
          <KpiCard label="CAPA closure · 30d" value={METRICS.capa.value} unit="%" delta={METRICS.capa.delta} sparkline={METRICS.capa.sparkline} icon="check-circle" color="var(--brand-green)" />
          <KpiCard label="DPMO numerator" value={METRICS.dpmo.value} delta={METRICS.dpmo.delta} sparkline={METRICS.dpmo.sparkline} icon="activity" color="var(--sla-red)" />
        </div>

        {/* Two segment tables */}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <SegmentTable title="By hub" subtitle="cases per hub · 30d" data={SEGMENTS.hub} icon="map-pin" />
          <SegmentTable title="By category" subtitle="cases per VoC category · 30d" data={SEGMENTS.category} icon="layers" />
        </div>
      </div>
    </AppShell>
  );
}

function SegmentTable({ title, subtitle, data, icon }) {
  const max = Math.max(...data.map((d) => d.value));
  return (
    <div className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", display: "flex", alignItems: "center", gap: 8, borderBottom: "1px solid var(--brand-border-soft)" }}>
        <Icon name={icon} size={15} style={{ color: "var(--brand-text-muted)" }} />
        <div>
          <div className="ty-h3">{title}</div>
          <div className="ty-caption">{subtitle}</div>
        </div>
      </div>
      <div>
        {data.map((d, i) => (
          <div key={i} style={{
            padding: "12px 18px", display: "grid",
            gridTemplateColumns: "160px 1fr 60px 50px", gap: 12, alignItems: "center",
            borderTop: i ? "1px solid var(--brand-border-soft)" : "none",
          }}>
            <span className="ty-body" style={{ fontWeight: 500 }}>{d.label}</span>
            <div style={{ height: 8, background: "var(--brand-bg-soft)", borderRadius: 999, overflow: "hidden" }}>
              <div style={{ height: "100%", width: `${(d.value / max) * 100}%`, background: "var(--brand-orange)", borderRadius: 999 }} />
            </div>
            <span className="ty-mono tnum" style={{ font: "600 13px var(--font-mono)", textAlign: "right" }}>{d.value}</span>
            <span className="ty-caption tnum" style={{ textAlign: "right" }}>{d.pct}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ═══════════ S10 — Admin: routing rules ═══════════ */
function S10Admin() {
  const [tab, setTab] = useSXState("rules");

  return (
    <AppShell active="admin" dense>
      <div style={{ padding: "20px 24px 40px" }}>
        <div className="hstack" style={{ marginBottom: 6 }}>
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Admin · routing</h1>
          <span className="ty-caption">M20 stakeholder routing</span>
          <div className="spacer" />
          <button className="btn btn--primary btn--sm"><Icon name="plus" size={13} /> Add rule</button>
        </div>

        {/* Tabs */}
        <div style={{
          display: "flex", gap: 4, padding: 4,
          background: "#fff", border: "1px solid var(--brand-border)",
          borderRadius: 10, marginBottom: 16, width: "fit-content",
        }}>
          <AdminTab id="rules" cur={tab} setCur={setTab} label="Rules" count={5} />
          <AdminTab id="unmatched" cur={tab} setCur={setTab} label="Unmatched" count={3} tone="red" />
          <AdminTab id="notifications" cur={tab} setCur={setTab} label="Notifications" count={48} />
        </div>

        {tab === "rules" && (
          <div className="card" style={{ padding: 0, overflow: "hidden" }}>
            <TableHeader cols={[["ID", 80], ["Category", 180], ["Scope", 140], ["Stakeholder", null], ["Priority", 80], ["Hits", 70], ["Active since", 140], ["", 60]]} />
            {ROUTING_RULES.map((r, i) => (
              <div key={r.id} style={{ display: "grid", gridTemplateColumns: "80px 180px 140px 1fr 80px 70px 140px 60px", gap: 12, alignItems: "center", padding: "12px 18px", borderTop: "1px solid var(--brand-border-soft)" }}>
                <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>{r.id}</span>
                <span className="ty-body">{r.category}</span>
                <span className="chip chip--outline">{r.scope}</span>
                <span className="ty-body" style={{ fontWeight: 500 }}>{r.stakeholder}</span>
                <span className="ty-caption tnum">P{r.priority}</span>
                <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>{r.hits}</span>
                <span className="ty-caption tnum">{r.active}</span>
                <div className="hstack" style={{ gap: 2, justifyContent: "flex-end" }}>
                  <button className="btn btn--ghost btn--sm" style={{ padding: 0, width: 28, justifyContent: "center" }}><Icon name="edit-3" size={12} /></button>
                  <button className="btn btn--ghost btn--sm" style={{ padding: 0, width: 28, justifyContent: "center", color: "var(--sla-red)" }}><Icon name="trash" size={12} /></button>
                </div>
              </div>
            ))}
          </div>
        )}

        {tab === "unmatched" && (
          <div>
            <div style={{ padding: "10px 14px", background: "var(--brand-orange-15)", borderRadius: 8, display: "flex", gap: 8, alignItems: "center", marginBottom: 12 }}>
              <Icon name="alert-triangle" size={14} style={{ color: "var(--brand-orange)" }} />
              <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
                These events landed without a matching routing rule. Add a rule to cover the gap.
              </span>
            </div>
            <div className="card" style={{ padding: 0, overflow: "hidden" }}>
              <TableHeader cols={[["ID", 80], ["When", 110], ["Case", 140], ["Category", 180], ["Scope", 140], ["Status", null], ["", 100]]} />
              {UNMATCHED.map((u) => (
                <div key={u.id} style={{ display: "grid", gridTemplateColumns: "80px 110px 140px 180px 140px 1fr 100px", gap: 12, alignItems: "center", padding: "12px 18px", borderTop: "1px solid var(--brand-border-soft)" }}>
                  <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>{u.id}</span>
                  <span className="ty-caption tnum">{u.at}</span>
                  <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>{u.case}</span>
                  <span className="ty-body">{u.category}</span>
                  <span className="chip chip--outline">{u.scope}</span>
                  <span className="chip chip--red">No routing rule</span>
                  <button className="btn btn--primary btn--sm" style={{ justifySelf: "end" }}>Add rule</button>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "notifications" && (
          <div className="card" style={{ padding: 0, overflow: "hidden" }}>
            <TableHeader cols={[["When", 110], ["Actor", 110], ["Event", null], ["", 60]]} />
            {[
              ...NOTIFICATIONS,
              { id: "n4", t: "2h ago", who: "RK", text: "Closed VOC-26-04388 · BIP 7d issued to E-1102", tone: "green" },
              { id: "n5", t: "3h ago", who: "PR", text: "Routed VOC-26-04344 to BLR-Hub-2 (reopen)", tone: "amber" },
              { id: "n6", t: "5h ago", who: "MN", text: "VOC-26-04486 SLA-breached (15m over)", tone: "red" },
            ].map((n, i) => (
              <div key={n.id} style={{ display: "grid", gridTemplateColumns: "110px 110px 1fr 60px", gap: 12, alignItems: "center", padding: "12px 18px", borderTop: i ? "1px solid var(--brand-border-soft)" : "none" }}>
                <span className="ty-caption tnum">{n.t}</span>
                <div className="hstack" style={{ gap: 6 }}><AgentAvatar id={n.who} /><span className="ty-caption">{n.who}</span></div>
                <span className="ty-body">{n.text}</span>
                <span className={`chip ${n.tone === "green" ? "chip--green" : n.tone === "red" ? "chip--red" : "chip--amber"}`} style={{ justifySelf: "end" }}>{n.tone}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </AppShell>
  );
}

function AdminTab({ id, cur, setCur, label, count, tone }) {
  const active = cur === id;
  return (
    <button onClick={() => setCur(id)}
      style={{
        padding: "8px 14px", border: 0, borderRadius: 7,
        background: active ? "var(--brand-bg-soft)" : "transparent",
        font: "600 13px/1 var(--font)",
        color: active ? "var(--brand-text)" : "var(--brand-text-soft)",
        display: "flex", gap: 8, alignItems: "center",
      }}>
      {label}
      <span className={`chip ${tone === "red" ? "chip--red" : "chip--outline"}`} style={{ height: 18, fontSize: 10, padding: "0 6px" }}>{count}</span>
    </button>
  );
}

function TableHeader({ cols }) {
  return (
    <div style={{
      display: "grid", gridTemplateColumns: cols.map((c) => c[1] === null ? "1fr" : c[1] + "px").join(" "),
      gap: 12, padding: "10px 18px",
      background: "var(--brand-bg-softer)",
      borderBottom: "1px solid var(--brand-border)",
      font: "600 10px/1 var(--font)", letterSpacing: ".08em", textTransform: "uppercase",
      color: "var(--brand-text-soft)",
    }}>
      {cols.map((c, i) => <span key={i}>{c[0]}</span>)}
    </div>
  );
}

/* ═══════════ S11 — Similar cluster ═══════════ */
function S11Similar() {
  return (
    <AppShell active="intel" dense>
      <div style={{ padding: "20px 24px 40px", maxWidth: 1280, margin: "0 auto" }}>
        <div className="hstack" style={{ marginBottom: 4, gap: 10 }}>
          <Icon name="layers" size={18} style={{ color: "var(--brand-text-muted)" }} />
          <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>Cluster · {SIMILAR_CLUSTER.id}</h1>
          <span className="chip chip--amber">Recurrence pattern</span>
          <div className="spacer" />
          <button className="btn btn--ghost btn--sm"><Icon name="download" size={13} /> Export cluster CSV</button>
          <button className="btn btn--ghost btn--sm"><Icon name="flag" size={13} /> Mark as duplicate group</button>
        </div>

        <div className="ty-h3" style={{ marginTop: 4, marginBottom: 18, color: "var(--brand-text-muted)" }}>{SIMILAR_CLUSTER.label}</div>

        {/* Actor + Members + Summary (3-up) */}
        <div style={{ display: "grid", gridTemplateColumns: "1.1fr 1fr 1fr", gap: 12, marginBottom: 18 }}>
          {/* Actor card — the FieldSpecialist */}
          <div className="card" style={{ padding: 18, display: "flex", gap: 14, alignItems: "flex-start" }}>
            <div className="avatar xl avatar--orange" style={{ flexShrink: 0 }}>RK</div>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{SIMILAR_CLUSTER.actor.role} · centre of cluster</div>
              <div style={{ font: "700 17px/1.3 var(--font)", marginTop: 2 }}>{SIMILAR_CLUSTER.actor.name}</div>
              <div className="ty-caption tnum" style={{ color: "var(--brand-text-muted)" }}>
                {SIMILAR_CLUSTER.actor.id} · {SIMILAR_CLUSTER.actor.hub} · {SIMILAR_CLUSTER.actor.tenure}
              </div>
              <div className="hstack" style={{ gap: 14, marginTop: 10 }}>
                <Stat label="Visits 90d" value={SIMILAR_CLUSTER.actor.visits_90d} />
                <Stat label="Avg NPS"   value={SIMILAR_CLUSTER.actor.avg_nps_90d} tone="red" />
                <Stat label="Cases here" value={SIMILAR_CLUSTER.members.length} tone="orange" />
              </div>
            </div>
            <button className="btn btn--ghost btn--sm">FieldSpecialist 360 <Icon name="external-link" size={11} /></button>
          </div>

          {/* People involved — customers affected */}
          <div className="card" style={{ padding: 18 }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", marginBottom: 10 }}>Customers affected</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {SIMILAR_CLUSTER.members.map((m) => (
                <div key={m.id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <div className="avatar sm avatar--grey" style={{ background: "var(--brand-grey-50)" }}>{m.customer_full.split(" ").map((p) => p[0]).join("").slice(0, 2)}</div>
                  <span className="ty-body" style={{ fontWeight: 500, flex: 1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {m.customer}
                  </span>
                  <span className="ty-caption tnum" style={{ color: m.nps <= 2 ? "var(--sla-red)" : "var(--brand-text-soft)", fontWeight: 600 }}>NPS {m.nps}</span>
                </div>
              ))}
            </div>
          </div>

          {/* Pattern strip */}
          <div className="card" style={{ padding: 18 }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>Pattern</div>
            <div className="hstack" style={{ alignItems: "baseline", gap: 8, marginTop: 4 }}>
              <span style={{ font: "700 32px/1 var(--font)" }}>{SIMILAR_CLUSTER.members.length}</span>
              <span className="ty-caption">cases · 90 days</span>
            </div>
            <div className="ty-caption" style={{ marginTop: 4, marginBottom: 12 }}>NPS over time (lower = worse)</div>
            <div style={{ display: "flex", gap: 4, alignItems: "flex-end", height: 60 }}>
              {[...SIMILAR_CLUSTER.members].reverse().map((m) => (
                <div key={m.id} style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
                  <div style={{
                    width: "100%",
                    height: `${(11 - m.nps * 2) * 9}%`,
                    background: m.nps <= 2 ? "var(--sla-red)" : "var(--brand-orange)",
                    borderRadius: "3px 3px 0 0",
                    minHeight: 6,
                  }} title={`${m.id} · NPS ${m.nps}`} />
                  <span className="ty-caption tnum" style={{ font: "500 9px var(--font-mono)", color: "var(--brand-text-disabled)" }}>{m.date}</span>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Member list with named people */}
        <div className="card" style={{ padding: 0, overflow: "hidden" }}>
          <div style={{ padding: "12px 18px", borderBottom: "1px solid var(--brand-border)", display: "flex", gap: 8, alignItems: "center" }}>
            <Icon name="git-merge" size={15} style={{ color: "var(--brand-text-muted)" }} />
            <div className="ty-h3">Members · {SIMILAR_CLUSTER.members.length}</div>
            <div className="spacer" />
            <span className="ty-caption">all same FieldSpecialist · same hub</span>
          </div>
          <TableHeader cols={[["Case", 150], ["Date", 80], ["Customer", 170], ["Complaint", null], ["FieldSpecialist", 150], ["NPS", 60], ["Status", 140], ["CAPA", 70], ["", 120]]} />
          {SIMILAR_CLUSTER.members.map((m) => (
            <div key={m.id} style={{
              display: "grid",
              gridTemplateColumns: "150px 80px 170px 1fr 150px 60px 140px 70px 120px",
              gap: 12, alignItems: "center",
              padding: "12px 18px",
              borderTop: "1px solid var(--brand-border-soft)",
            }}>
              <span className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>{m.id}</span>
              <span className="ty-caption tnum">{m.date}</span>
              <div className="hstack" style={{ gap: 8 }}>
                <div className="avatar sm avatar--grey" style={{ background: "var(--brand-grey-50)", fontSize: 9 }}>
                  {m.customer_full.split(" ").map((p) => p[0]).join("").slice(0, 2)}
                </div>
                <span className="ty-body" style={{ fontWeight: 500 }}>{m.customer}</span>
              </div>
              <span className="ty-body" style={{ color: "var(--brand-text-muted)" }}>{m.complaint}</span>
              <div className="hstack" style={{ gap: 8 }}>
                <div className="avatar sm avatar--orange" style={{ fontSize: 9 }}>RK</div>
                <div style={{ minWidth: 0 }}>
                  <div style={{ font: "600 12px/1.2 var(--font)" }}>{m.specialist}</div>
                  <div className="ty-caption tnum" style={{ fontSize: 10 }}>{m.specialist_id}</div>
                </div>
              </div>
              <span style={{ font: "700 14px var(--font)", color: m.nps <= 3 ? "var(--sla-red)" : "var(--brand-text)" }}>{m.nps}</span>
              <span className={`chip ${m.status === "closed" ? "chip--green" : "chip--amber"}`}>{m.status}</span>
              {m.capa ? (
                <span className="ty-mono tnum" style={{ font: "700 12px var(--font-mono)", color: m.capa >= 4 ? "var(--sla-red)" : "var(--brand-orange-deep)" }}>S{m.capa}</span>
              ) : <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>—</span>}
              <button className="btn btn--ghost btn--sm" style={{ justifySelf: "end" }}>Open <Icon name="arrow-right" size={11} /></button>
            </div>
          ))}
        </div>

        {/* Action suggestion */}
        <div style={{ marginTop: 18, padding: "14px 18px", background: "var(--ink-800)", borderRadius: 12, border: "1px solid var(--ink-line)", display: "flex", gap: 14, alignItems: "center", color: "#E8ECF1" }}>
          <Icon name="sparkles" size={20} style={{ color: "#F7941D" }} />
          <div style={{ flex: 1 }}>
            <div style={{ font: "700 11px/1 var(--font)", color: "#FFB653", letterSpacing: ".06em", textTransform: "uppercase", marginBottom: 4 }}>
              Suggested escalation
            </div>
            <div style={{ font: "500 14px/1.5 var(--font)" }}>
              <strong style={{ color: "#fff" }}>Termination review</strong> for <strong style={{ color: "#F7941D" }}>{SIMILAR_CLUSTER.actor.name} ({SIMILAR_CLUSTER.actor.id})</strong> —
              5 NPS-2 cases in 90 days, same hub, last 3 already at S3+ CAPA. Pattern persists despite BIP.
            </div>
          </div>
          <button className="btn btn--primary">Launch termination review <Icon name="arrow-right" size={14} /></button>
        </div>
      </div>
    </AppShell>
  );
}

function Stat({ label, value, tone }) {
  const color = tone === "red" ? "var(--sla-red)" : tone === "orange" ? "var(--brand-orange-deep)" : "var(--brand-text)";
  return (
    <div>
      <div className="ty-micro" style={{ color: "var(--brand-text-soft)", marginBottom: 2 }}>{label}</div>
      <div style={{ font: "700 16px/1 var(--font)", color }}>{value}</div>
    </div>
  );
}

window.S8Search = S8Search;
window.S9Metrics = S9Metrics;
window.S10Admin = S10Admin;
window.S11Similar = S11Similar;
