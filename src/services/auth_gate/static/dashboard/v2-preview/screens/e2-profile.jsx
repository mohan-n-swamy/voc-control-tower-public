/* global React, Icon, AppShell, SPECIALIST_PROFILE */
const { useState: useE2State } = React;

function E2Profile({ sparse = false }) {
  const p = sparse ? { ...SPECIALIST_PROFILE, sparse: true, chips: SPECIALIST_PROFILE.chips.map((c, i) => i === 3 ? { ...c, k90: 7 } : { ...c, k90: "—" }) } : SPECIALIST_PROFILE;

  const breadcrumbs = [
    "FieldSpecialist 360",
    <strong style={{ color: "var(--brand-text)" }}>{p.name}</strong>,
  ];

  return (
    <AppShell active="specialist" breadcrumbs={breadcrumbs} dense>
      {/* Sub-header */}
      <div style={{
        padding: "14px 24px", background: "#fff",
        borderBottom: "1px solid var(--brand-border)",
        display: "flex", alignItems: "center", gap: 12, position: "sticky", top: 56, zIndex: 5,
      }}>
        <button className="btn btn--ghost btn--sm"><Icon name="arrow-left" size={13} /> Back to queue</button>
        <span style={{ color: "var(--brand-text-disabled)" }}>·</span>
        <span className="ty-mono" style={{ font: "600 13px var(--font-mono)", color: "var(--brand-text-muted)" }}>
          {p.emp_id} · E{p.specialist_id}
        </span>
        <div className="spacer" />
        <button className="btn btn--ghost btn--sm"><Icon name="search" size={13} /> Back to search</button>
      </div>

      <div style={{
        display: "grid", gridTemplateColumns: "320px 1fr", gap: 24,
        padding: "24px", maxWidth: 1240, margin: "0 auto", alignItems: "start",
      }}>
        {/* Identity sidebar — sticky */}
        <IdentitySidebar p={p} />

        {/* Main column */}
        <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          <ChipStrip p={p} />
          <ViolationsSection violations={p.violations} />
          <TrainingSection training={p.training} />
          <FeedbackSection best={p.feedback_best} worst={p.feedback_worst} />
        </div>
      </div>
    </AppShell>
  );
}

/* ───────── Identity sidebar ───────── */
function IdentitySidebar({ p }) {
  return (
    <div className="card" style={{ padding: 22, position: "sticky", top: 128 }}>
      {/* Photo / initials */}
      <div style={{
        width: 88, height: 88, borderRadius: 999,
        background: "var(--brand-orange)", color: "#fff",
        display: "grid", placeItems: "center",
        font: "700 32px/1 var(--font)",
        margin: "0 auto 14px",
        boxShadow: "inset 0 0 0 1px rgba(255,255,255,.18)",
      }}>{p.initials}</div>

      {/* Name + IDs */}
      <div style={{ textAlign: "center", marginBottom: 12 }}>
        <div style={{ font: "700 18px/1.2 var(--font)", color: "var(--brand-text)" }}>{p.name}</div>
        <div className="ty-mono" style={{ font: "500 12px var(--font-mono)", color: "var(--brand-text-muted)", marginTop: 4 }}>
          {p.emp_id} · E{p.specialist_id}
        </div>
        <div className="hstack" style={{ justifyContent: "center", gap: 6, marginTop: 10 }}>
          <span className="chip chip--outline">{p.stripe}</span>
          {p.status === "active" ? (
            <span className="chip chip--green chip--dot">ACTIVE</span>
          ) : (
            <span className="chip chip--red chip--dot">EXITED</span>
          )}
        </div>
      </div>

      <div className="divider" style={{ margin: "16px 0" }} />

      {/* Fields */}
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <SidebarField k="Hub"   v={p.hub} />
        <SidebarField k="City"  v={p.city} />
        <SidebarField k="Shift" v={p.shift} />
        <SidebarField k="DOJ"   v={`${p.doj} · ${p.tenure}`} />
        <SidebarField k="DOB"   v={p.dob_year} />
        <SidebarField k="Phone" v={`•••••• ${p.phone_last4}`} reveal />
        <SidebarField k="HMO"   v={p.hmo_name} />
        <SidebarField k="HMO email" v={p.hmo_email} />
      </div>
    </div>
  );
}

function SidebarField({ k, v, reveal }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "82px 1fr", gap: 10, alignItems: "flex-start" }}>
      <span className="ty-micro" style={{ color: "var(--brand-text-soft)", letterSpacing: ".06em" }}>{k}</span>
      <div className="hstack" style={{ gap: 6, justifyContent: "space-between" }}>
        <span className="ty-body" style={{ fontSize: 13, fontWeight: 500, color: "var(--brand-text)" }}>{v}</span>
        {reveal && (
          <button aria-label="Reveal"
            style={{
              background: "transparent", border: 0, padding: 0, cursor: "pointer",
              color: "var(--brand-text-soft)",
            }}>
            <Icon name="eye" size={13} />
          </button>
        )}
      </div>
    </div>
  );
}

/* ───────── Chip strip ───────── */
function ChipStrip({ p }) {
  return (
    <section className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", alignItems: "center", gap: 8 }}>
        <Icon name="activity" size={15} style={{ color: "var(--brand-text-muted)" }} />
        <h3 className="ty-h2" style={{ margin: 0 }}>FieldSpecialist stats</h3>
        <span className="ty-caption">90d + lifetime · own distribution</span>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", borderTop: "1px solid var(--brand-border-soft)" }}>
        {p.chips.map((c, i) => (
          <div key={c.key} style={{
            padding: "16px 18px",
            borderRight: i < p.chips.length - 1 ? "1px solid var(--brand-border-soft)" : "none",
          }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{c.label}</div>
            <div className="hstack" style={{ marginTop: 8, alignItems: "baseline", gap: 6 }}>
              <span style={{ font: "700 24px/1 var(--font)", color: c.k90 === "—" ? "var(--brand-text-disabled)" : "var(--brand-text)" }}>
                {c.k90}{c.unit && c.k90 !== "—" ? ` ${c.unit}` : ""}
              </span>
              <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>90d</span>
            </div>
            <div className="hstack" style={{ marginTop: 4, alignItems: "baseline", gap: 6 }}>
              <span style={{ font: "500 14px/1 var(--font)", color: "var(--brand-text-soft)" }}>{c.lifetime}{c.unit ? ` ${c.unit}` : ""}</span>
              <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>lifetime</span>
            </div>
          </div>
        ))}
      </div>

      {/* Sparse-data explainer */}
      {p.sparse && (
        <div style={{ padding: "12px 18px", background: "var(--brand-bg-softer)", borderTop: "1px solid var(--brand-border-soft)", display: "flex", gap: 8, alignItems: "center" }}>
          <Icon name="info" size={13} style={{ color: "var(--brand-text-soft)" }} />
          <span className="ty-caption" style={{ font: "italic 400 12px var(--font)", color: "var(--brand-text-muted)" }}>
            This FieldSpecialist has fewer than 10 completed orders in the 90-day window — percentiles not computed.
          </span>
        </div>
      )}
    </section>
  );
}

/* ───────── Violations ───────── */
function ViolationsSection({ violations }) {
  return (
    <section className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", alignItems: "center", gap: 8 }}>
        <Icon name="alert-triangle" size={15} style={{ color: "var(--brand-text-muted)" }} />
        <h3 className="ty-h2" style={{ margin: 0 }}>Latest violations</h3>
        <span className="ty-caption">5 most recent</span>
        <div className="spacer" />
        <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>click row → draw drill-down</span>
      </div>

      {/* Header row */}
      <div style={{
        display: "grid", gridTemplateColumns: "80px 1fr 140px 110px 60px",
        gap: 12, padding: "10px 18px",
        background: "var(--brand-bg-softer)",
        font: "600 10px var(--font)", letterSpacing: ".08em", textTransform: "uppercase",
        color: "var(--brand-text-soft)",
      }}>
        <span>Date</span><span>Reason</span><span>Category</span><span>Issue</span><span style={{ textAlign: "right" }}>Δ</span>
      </div>

      {violations.map((v, i) => (
        <div key={i} style={{
          display: "grid", gridTemplateColumns: "80px 1fr 140px 110px 60px",
          gap: 12, alignItems: "center",
          padding: "12px 18px",
          borderTop: "1px solid var(--brand-border-soft)",
          cursor: "pointer",
        }}>
          <span className="ty-caption tnum" style={{ color: "var(--brand-text-muted)" }}>{v.date}</span>
          <span className="ty-body" style={{ fontSize: 13, fontWeight: 500 }}>{v.reason}</span>
          <span className="ty-caption" style={{ fontWeight: 600 }}>{v.category}</span>
          <span className={`chip ${v.issue === "fatal" ? "chip--red" : v.issue === "major" ? "chip--amber" : "chip--outline"}`}>
            {v.issue}
          </span>
          <span className="ty-mono tnum" style={{ font: "700 13px var(--font-mono)", color: "var(--sla-red)", textAlign: "right" }}>
            {v.points}
          </span>
        </div>
      ))}
    </section>
  );
}

/* ───────── Training ───────── */
function TrainingSection({ training }) {
  return (
    <section className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", alignItems: "center", gap: 8 }}>
        <Icon name="list-checks" size={15} style={{ color: "var(--brand-text-muted)" }} />
        <h3 className="ty-h2" style={{ margin: 0 }}>Training</h3>
        <span className="ty-caption">5 most recent</span>
      </div>

      <div style={{
        display: "grid", gridTemplateColumns: "1fr 90px 120px 80px 90px",
        gap: 12, padding: "10px 18px",
        background: "var(--brand-bg-softer)",
        font: "600 10px var(--font)", letterSpacing: ".08em", textTransform: "uppercase",
        color: "var(--brand-text-soft)",
      }}>
        <span>Course</span><span>Kind</span><span>Status</span><span style={{ textAlign: "right" }}>Score</span><span style={{ textAlign: "right" }}>When</span>
      </div>

      {training.map((t, i) => (
        <div key={i} style={{
          display: "grid", gridTemplateColumns: "1fr 90px 120px 80px 90px",
          gap: 12, alignItems: "center",
          padding: "12px 18px",
          borderTop: "1px solid var(--brand-border-soft)",
        }}>
          <span className="ty-body" style={{ fontSize: 13, fontWeight: 500 }}>{t.name}</span>
          <span className="ty-caption">{t.kind}</span>
          <span className={`chip ${t.status === "completed" ? "chip--green chip--dot" : t.status === "overdue" ? "chip--red chip--dot" : "chip--amber chip--dot"}`}>
            {t.status}
          </span>
          <span className="ty-mono tnum" style={{ font: "600 13px var(--font-mono)", textAlign: "right", color: t.score == null ? "var(--brand-text-disabled)" : "var(--brand-text)" }}>
            {t.score == null ? "—" : t.score}
          </span>
          <span className="ty-caption tnum" style={{ textAlign: "right", color: "var(--brand-text-muted)" }}>{t.date}</span>
        </div>
      ))}
    </section>
  );
}

/* ───────── Feedback picks ───────── */
function FeedbackSection({ best, worst }) {
  return (
    <section className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--brand-border-soft)", display: "flex", alignItems: "center", gap: 8 }}>
        <Icon name="message-square" size={15} style={{ color: "var(--brand-text-muted)" }} />
        <h3 className="ty-h2" style={{ margin: 0 }}>Feedback picks</h3>
        <span className="ty-caption">3 best · 3 worst · click quote → draw drill-down</span>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", padding: 18, gap: 14 }}>
        <FeedbackColumn kind="best" quotes={best} />
        <FeedbackColumn kind="worst" quotes={worst} />
      </div>
    </section>
  );
}

function FeedbackColumn({ kind, quotes }) {
  const isBest = kind === "best";
  const accent = isBest ? "var(--brand-green)" : "var(--sla-red)";
  return (
    <div>
      <div className="hstack" style={{ gap: 8, marginBottom: 8 }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: accent }} />
        <span className="ty-micro" style={{ color: isBest ? "var(--brand-green-deep)" : "var(--sla-red)" }}>
          {isBest ? "BEST 3" : "WORST 3"}
        </span>
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {quotes.map((q, i) => (
          <div key={i} style={{
            padding: "10px 12px 10px 14px",
            borderLeft: `3px solid ${accent}`,
            background: "var(--brand-bg-softer)",
            borderRadius: "0 8px 8px 0",
            cursor: "pointer",
          }}>
            <div style={{ font: "italic 400 13px/1.5 var(--font)", color: "var(--brand-text)" }}>
              "{q.quote}"
            </div>
            <div className="hstack" style={{ marginTop: 6, gap: 10 }}>
              <span className="ty-mono tnum" style={{ font: "600 11px var(--font-mono)", color: "var(--brand-text-muted)" }}>{q.request_id}</span>
              <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}>{q.date}</span>
              <div className="spacer" />
              <span style={{ font: "700 12px var(--font)", color: q.nps <= 2 ? "var(--sla-red)" : "var(--brand-green-deep)" }}>
                NPS {q.nps}/5
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

window.E2Profile = E2Profile;
