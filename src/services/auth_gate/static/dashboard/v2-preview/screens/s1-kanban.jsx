/* global React, Icon, AppShell, CASES, LANES, AGENTS, SourceChip, AgentAvatar, SlaDot, Toast */
const { useState: useS1State, useMemo: useS1Memo, useRef: useS1Ref } = React;

function S1Kanban({ tier = "voc_agent" }) {
  const [cases, setCases] = useS1State(CASES);
  const [dragId, setDragId] = useS1State(null);
  const [hoverLane, setHoverLane] = useS1State(null);
  const [filter, setFilter] = useS1State("all"); // all | mine | unassigned
  const [toast, setToast] = useS1State(null);

  const filtered = useS1Memo(() => {
    if (filter === "mine") return cases.filter((c) => c.assignee === "MN");
    if (filter === "unassigned") return cases.filter((c) => !c.assignee);
    return cases;
  }, [cases, filter]);

  const byLane = useS1Memo(() => {
    const m = {};
    LANES.forEach((l) => (m[l.id] = []));
    filtered.forEach((c) => m[c.lane]?.push(c));
    // sort red → amber → green, then by age
    Object.values(m).forEach((arr) =>
      arr.sort((a, b) => {
        const order = { red: 0, amber: 1, green: 2 };
        return (order[a.sla] ?? 3) - (order[b.sla] ?? 3);
      })
    );
    return m;
  }, [filtered]);

  const popToast = (msg) => {
    setToast(msg);
    setTimeout(() => setToast(null), 2200);
  };

  const onDrop = (laneId) => {
    if (!dragId) return;
    setCases((prev) => prev.map((c) => (c.id === dragId ? { ...c, lane: laneId } : c)));
    const c = cases.find((x) => x.id === dragId);
    if (c) popToast({ title: "Moved", sub: `${c.id} → ${LANES.find((l) => l.id === laneId).title}` });
    setDragId(null);
    setHoverLane(null);
  };

  // Stats rail values
  const stats = [
    { label: "Open cases", value: cases.filter((c) => !["closed"].includes(c.lane)).length },
    { label: "Avg NPS today", value: "3.4", trend: "down" },
    { label: "SLA breach risk", value: cases.filter((c) => c.sla === "red").length, tone: "red" },
  ];

  return (
    <AppShell active="kanban" tier={tier} dense>
      {/* Filter strip */}
      <div style={{
        height: 56, padding: "0 24px", display: "flex", alignItems: "center", gap: 14,
        background: "var(--brand-bg)", borderBottom: "1px solid var(--brand-border)",
      }}>
        <div className="ty-h1" style={{ fontSize: 18 }}>Triage queue</div>
        <span className="chip chip--outline" style={{ height: 24 }}>{cases.length} total</span>

        <div className="spacer" />

        {/* Filter pills */}
        <div style={{ display: "flex", gap: 4, padding: 3, background: "var(--brand-bg-soft)", borderRadius: 8 }}>
          {[
            { id: "all", label: "All" },
            { id: "mine", label: "Mine" },
            { id: "unassigned", label: "Unassigned" },
          ].map((f) => (
            <button key={f.id} onClick={() => setFilter(f.id)}
              style={{
                padding: "5px 12px", borderRadius: 6, border: 0,
                background: filter === f.id ? "#fff" : "transparent",
                color: filter === f.id ? "var(--brand-text)" : "var(--brand-text-soft)",
                font: "600 12px/1 var(--font)",
                boxShadow: filter === f.id ? "var(--sh-1)" : "none",
              }}>
              {f.label}
            </button>
          ))}
        </div>

        <button className="btn btn--ghost btn--sm"><Icon name="filter" size={13} /> Source</button>
        <button className="btn btn--ghost btn--sm"><Icon name="map-pin" size={13} /> Hub</button>
        <button className="btn btn--ghost btn--sm"><Icon name="refresh-cw" size={13} /> Auto-refresh · 60s</button>
      </div>

      {/* Stats rail */}
      <div style={{ padding: "16px 24px 0", display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
        {stats.map((s) => (
          <div key={s.label} className="card" style={{ padding: "12px 16px", display: "flex", alignItems: "center", gap: 12 }}>
            <div>
              <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{s.label}</div>
              <div className="hstack" style={{ alignItems: "baseline", gap: 6, marginTop: 2 }}>
                <div className="ty-display tnum" style={{ fontSize: 22, color: s.tone === "red" ? "var(--sla-red)" : "var(--brand-text)" }}>{s.value}</div>
                {s.trend && <Icon name={s.trend === "down" ? "trending-down" : "trending-up"} size={13} style={{ color: s.trend === "down" ? "var(--sla-red)" : "var(--brand-green)" }} />}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Lanes — state-machine spine: New → Triaged → Investigating → Resolved → Closed → Reopened */}
      <div style={{
        padding: "16px 24px 32px",
        display: "grid",
        gridTemplateColumns: `repeat(${LANES.length}, minmax(0, 1fr))`,
        gap: 12, alignItems: "start",
        minHeight: 600,
      }}>
        {LANES.map((lane, laneIdx) => {
          const items = byLane[lane.id] || [];
          const isHover = hoverLane === lane.id;
          // Tint header dot by lane semantics
          const dotColor = lane.tone === "orange" ? "var(--brand-orange)"
            : lane.tone === "green" ? "var(--brand-green)"
            : lane.tone === "red" ? "var(--sla-red)"
            : "var(--brand-grey)";

          return (
            <div key={lane.id}
              onDragOver={(e) => { e.preventDefault(); setHoverLane(lane.id); }}
              onDragLeave={() => setHoverLane(null)}
              onDrop={() => onDrop(lane.id)}
              style={{ display: "flex", flexDirection: "column", gap: 8, minWidth: 0 }}
            >
              {/* Lane header */}
              <div style={{
                display: "flex", alignItems: "center", gap: 8,
                padding: "4px 4px 10px",
                borderBottom: "1px solid var(--brand-border)",
                marginBottom: 4,
              }}>
                <span style={{
                  width: 8, height: 8, borderRadius: 999, background: dotColor,
                  boxShadow: lane.id === "new" ? "0 0 0 3px rgba(247,148,29,.18)" : "none",
                }} />
                <div className="ty-h3">{lane.title}</div>
                <span className="ty-micro tnum" style={{ color: "var(--brand-text-soft)" }}>{items.length}</span>
                <div className="spacer" />
                <div className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>{laneIdx + 1}</div>
              </div>

              {/* Cards */}
              <div style={{
                display: "flex", flexDirection: "column", gap: 8,
                background: isHover ? "var(--brand-orange-15)" : "transparent",
                borderRadius: 8, padding: isHover ? 6 : 0,
                transition: "background .15s, padding .15s",
                minHeight: 80,
              }}>
                {items.length === 0 && (
                  <div style={{
                    padding: "20px 12px", textAlign: "center",
                    border: "1px dashed var(--brand-border)", borderRadius: 8,
                    color: "var(--brand-text-disabled)", font: "500 11px/1.5 var(--font)",
                  }}>
                    Empty
                  </div>
                )}
                {items.map((c) => (
                  <KanbanCard
                    key={c.id}
                    c={c}
                    dragging={dragId === c.id}
                    onDragStart={() => setDragId(c.id)}
                    onDragEnd={() => { setDragId(null); setHoverLane(null); }}
                    onClaim={() => {
                      setCases((prev) => prev.map((x) => (x.id === c.id ? { ...x, assignee: "MN", lane: "triaged" } : x)));
                      popToast({ title: "Claimed", sub: `${c.id} assigned to you` });
                    }}
                    tier={tier}
                  />
                ))}
              </div>
            </div>
          );
        })}
      </div>

      <Toast show={!!toast} title={toast?.title} sub={toast?.sub} />
    </AppShell>
  );
}

function KanbanCard({ c, dragging, onDragStart, onDragEnd, onClaim, tier }) {
  return (
    <div
      draggable
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      style={{
        background: "#fff", border: "1px solid var(--brand-border)", borderRadius: 10,
        padding: 12,
        boxShadow: "var(--sh-1)",
        cursor: "grab",
        opacity: dragging ? 0.4 : 1,
        transform: dragging ? "scale(.985)" : "none",
        transition: "box-shadow .15s, transform .15s",
        display: "flex", flexDirection: "column", gap: 8,
        userSelect: "none",
      }}
    >
      {/* row 1 — id + sla */}
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <SlaDot sla={c.sla} />
        <span className="ty-mono" style={{ font: "600 11px var(--font-mono)", color: "var(--brand-text-muted)" }}>{c.id}</span>
        <div className="spacer" />
        <span className="ty-caption tnum" style={{ color: c.sla === "red" ? "var(--sla-red)" : c.sla === "amber" ? "var(--brand-orange-deep)" : "var(--brand-text-soft)" }}>
          {c.age}
        </span>
      </div>

      {/* row 2 — source + category */}
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        <SourceChip source={c.source} />
        <span className="chip chip--outline">{(window.CATEGORIES.find((x) => x.id === c.category) || {}).label}</span>
      </div>

      {/* row 3 — BLUF (2-line clamp) */}
      <div style={{
        font: "400 12px/1.45 var(--font)", color: "var(--brand-text)",
        display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical",
        overflow: "hidden",
      }}>
        {c.summary}
      </div>

      {/* row 4 — meta + assignee */}
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}>
          NPS <strong style={{ color: c.nps <= 3 ? "var(--sla-red)" : "var(--brand-text)" }}>{c.nps}</strong> · {c.hub}
        </span>
        <div className="spacer" />
        {c.assignee ? (
          <AgentAvatar id={c.assignee} />
        ) : tier === "voc_agent" ? (
          <button onClick={(e) => { e.stopPropagation(); onClaim(); }}
            style={{
              height: 22, padding: "0 8px", borderRadius: 999,
              background: "var(--brand-orange)", color: "#fff", border: 0,
              font: "700 9px/1 var(--font)", letterSpacing: ".06em", textTransform: "uppercase",
              cursor: "pointer",
            }}>
            Claim
          </button>
        ) : (
          <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>unassigned</span>
        )}
      </div>
    </div>
  );
}

window.S1Kanban = S1Kanban;
