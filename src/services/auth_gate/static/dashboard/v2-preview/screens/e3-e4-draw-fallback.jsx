/* global React, Icon, AppShell, DRAW_DETAIL */

/* ──────────────────────────── E3 — Draw drill-down ──────────────────────────── */
function E3Draw() {
  const d = DRAW_DETAIL;

  return (
    <AppShell active="specialist" breadcrumbs={["FieldSpecialist 360", d.specialist_name, <strong style={{ color: "var(--brand-text)" }}>Draw {d.request_id}</strong>]} dense>
      <div style={{ padding: "24px", maxWidth: 1100, margin: "0 auto" }}>
        {/* Top hero card */}
        <div className="card" style={{ padding: 28, borderLeft: "4px solid var(--sla-red)", marginBottom: 16 }}>
          {/* Top meta row */}
          <div className="hstack" style={{ marginBottom: 18, gap: 12, flexWrap: "wrap" }}>
            <span className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>Draw</span>
            <span className="ty-mono" style={{ font: "700 18px/1 var(--font-mono)", color: "var(--brand-text)" }}>{d.request_id}</span>
            <button className="btn btn--ghost btn--sm" style={{ padding: "0 8px", height: 22 }} aria-label="Copy"><Icon name="copy" size={11} /></button>
            <div className="spacer" />
            <span className="ty-caption">Scheduled <strong>{d.scheduled_at}</strong></span>
            <span style={{ color: "var(--brand-text-disabled)" }}>·</span>
            <span className="ty-caption">Arrived {d.arrived_time} <span style={{ color: "var(--sla-red)", fontWeight: 600 }}>(+{d.minutes_late} min late)</span></span>
          </div>

          {/* Headline row: NPS · VPP pill · FieldSpecialist */}
          <div style={{ display: "grid", gridTemplateColumns: "180px 220px 1fr", gap: 24, alignItems: "center", marginBottom: 20 }}>
            {/* NPS hero */}
            <div style={{
              padding: "16px 22px",
              borderRadius: 12,
              background: "linear-gradient(180deg, #FDECEA 0%, #FACBC4 100%)",
              border: "1px solid #F5B4AC",
              display: "flex", flexDirection: "column", alignItems: "center", gap: 4,
            }}>
              <div className="ty-micro" style={{ color: "var(--sla-red)" }}>NPS</div>
              <div style={{ font: "700 48px/1 var(--font)", color: "var(--sla-red)", letterSpacing: "-0.04em" }}>
                {d.nps}<span style={{ font: "500 18px/1 var(--font)", color: "var(--sla-red)", opacity: 0.6 }}> / {d.nps_max}</span>
              </div>
              <div className="ty-caption" style={{ color: "var(--sla-red)" }}>detractor</div>
            </div>

            {/* VPP pill */}
            <div style={{
              padding: "12px 16px",
              borderRadius: 12,
              background: d.vpp_painful ? "#FDECEA" : "var(--brand-green-15)",
              border: `1px solid ${d.vpp_painful ? "#F5B4AC" : "var(--brand-green-15)"}`,
              display: "flex", flexDirection: "column", gap: 6,
            }}>
              <div className="ty-micro" style={{ color: d.vpp_painful ? "var(--sla-red)" : "var(--brand-green-deep)" }}>
                VPP painful pricks
              </div>
              <div className="hstack" style={{ gap: 6, alignItems: "center" }}>
                <span style={{
                  display: "inline-flex", padding: "4px 10px", borderRadius: 999,
                  background: d.vpp_painful ? "var(--sla-red)" : "var(--brand-green)",
                  color: "#fff", font: "700 11px/1 var(--font)", letterSpacing: ".06em", textTransform: "uppercase",
                  gap: 4, alignItems: "center",
                }}>
                  {d.vpp_painful ? <><Icon name="alert-triangle" size={11} stroke={2.5} /> Painful</> : <><Icon name="check" size={11} stroke={2.5} /> OK</>}
                </span>
              </div>
              <div className="hstack" style={{ gap: 10, alignItems: "baseline" }}>
                <span className="ty-caption">scale <strong style={{ color: d.vpp_painful ? "var(--sla-red)" : "var(--brand-green-deep)" }}>{d.vpp_scale}/10</strong></span>
                <span className="ty-caption">attempts <strong style={{ color: "var(--sla-red)" }}>{d.attempts}</strong></span>
              </div>
            </div>

            {/* FieldSpecialist */}
            <div>
              <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>FieldSpecialist</div>
              <div className="hstack" style={{ gap: 12, marginTop: 8 }}>
                <div className="avatar lg avatar--orange">RK</div>
                <div>
                  <div style={{ font: "700 16px/1.2 var(--font)" }}>{d.specialist_name}</div>
                  <div className="ty-mono tnum" style={{ font: "500 12px var(--font-mono)", marginTop: 4, color: "var(--brand-text-muted)" }}>
                    {d.specialist_emp} · E{d.specialist_id}
                  </div>
                  <div className="ty-caption" style={{ marginTop: 4 }}>{d.specialist_hub}</div>
                </div>
                <div className="spacer" />
                <button className="btn btn--ghost btn--sm">FieldSpecialist 360 <Icon name="arrow-right" size={12} /></button>
              </div>
            </div>
          </div>

          {/* NPS comment */}
          <div style={{
            padding: "14px 18px",
            borderLeft: "3px solid var(--brand-border)",
            background: "var(--brand-bg-softer)",
            borderRadius: "0 8px 8px 0",
            marginBottom: 18,
          }}>
            <div className="ty-micro" style={{ color: "var(--brand-text-soft)", marginBottom: 6 }}>NPS comment</div>
            <div style={{ font: "italic 400 15px/1.6 var(--font)", color: "var(--brand-text)" }}>
              "{d.nps_comment}"
            </div>
          </div>

          {/* Patient row */}
          <div className="hstack" style={{ gap: 16, paddingTop: 14, borderTop: "1px solid var(--brand-border-soft)" }}>
            <div>
              <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>Patient</div>
              <div style={{ font: "600 14px/1 var(--font)", marginTop: 4 }}>{d.patient_name}</div>
            </div>
            <div>
              <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>Mobile</div>
              <div className="hstack" style={{ gap: 8, marginTop: 4 }}>
                <span className="ty-mono tnum" style={{ font: "600 14px var(--font-mono)", color: "var(--brand-text-muted)" }}>
                  •••••• {d.patient_mobile_last4}
                </span>
                <button className="btn btn--ghost btn--sm" style={{ padding: "0 8px", height: 22, fontSize: 11 }}>
                  <Icon name="eye" size={11} /> Reveal <span style={{ color: "var(--brand-text-disabled)" }}>(logged)</span>
                </button>
              </div>
            </div>
            <div className="spacer" />
            {d.voc_complaint_count > 0 && (
              <div style={{
                padding: "10px 14px",
                background: "var(--brand-orange-15)", border: "1px solid var(--brand-orange-30)",
                borderRadius: 8, display: "flex", gap: 10, alignItems: "center",
              }}>
                <Icon name="link" size={14} style={{ color: "var(--brand-orange)" }} />
                <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
                  Linked VoC case · <strong>{d.voc_case_id}</strong>
                </span>
                <button className="btn btn--ghost btn--sm" style={{ height: 26 }}>Open in workbench <Icon name="arrow-right" size={11} /></button>
              </div>
            )}
          </div>
        </div>
      </div>
    </AppShell>
  );
}

/* ──────────────────────────── E4 — Error / fallback states ──────────────────────────── */
function E4Fallback({ kind = "no_resolve" }) {
  // kinds: "no_resolve" | "not_found" | "sparse_leaderboard"
  if (kind === "sparse_leaderboard") {
    return (
      <AppShell active="specialist" breadcrumbs={["FieldSpecialist 360"]} dense>
        <div style={{ padding: 24, maxWidth: 1240, margin: "0 auto" }}>
          {/* mini-version of E1 header */}
          <div style={{ marginBottom: 18 }}>
            <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
            <p className="ty-caption" style={{ margin: "4px 0 0", color: "var(--brand-text-soft)" }}>
              Showing leaderboard for a low-activity window (e.g. holiday or new hub).
            </p>
          </div>

          {/* Search card stub */}
          <div className="card" style={{ padding: 16, marginBottom: 16 }}>
            <div style={{ height: 40, background: "var(--brand-bg-soft)", borderRadius: 10 }} />
          </div>

          {/* Sparse leaderboard — empty state, both columns */}
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
            <SparseColumn kind="best" />
            <SparseColumn kind="worst" />
          </div>
        </div>
      </AppShell>
    );
  }

  if (kind === "no_resolve") {
    return (
      <AppShell active="specialist" breadcrumbs={["FieldSpecialist 360"]} dense>
        <div style={{ padding: 24, maxWidth: 1240, margin: "0 auto" }}>
          <h1 className="ty-display" style={{ fontSize: 28, margin: 0 }}>FieldSpecialist 360</h1>
          <p className="ty-caption" style={{ margin: "4px 0 18px", color: "var(--brand-text-soft)" }}>
            Search with the unresolved token pre-populated · widest net cast.
          </p>

          {/* Search card with pre-populated value */}
          <div className="card" style={{ padding: 16, marginBottom: 16 }}>
            <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 10, alignItems: "center" }}>
              <div style={{ position: "relative" }}>
                <Icon name="search" size={16} style={{ position: "absolute", left: 12, top: 12, color: "var(--brand-text-soft)" }} />
                <input value="EH99999" readOnly
                  style={{ width: "100%", height: 40, padding: "0 12px 0 38px", border: "1px solid var(--brand-border)", borderRadius: 10, background: "#fff", font: "500 14px var(--font-mono)", color: "var(--brand-text)" }} />
              </div>
              <button className="btn btn--primary"><Icon name="search" size={14} /> Search</button>
            </div>
            <div className="hstack" style={{ marginTop: 12, gap: 14 }}>
              <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}><span style={{ color: "var(--brand-orange)" }}>✓</span> Include inactive</span>
              <span className="ty-caption" style={{ color: "var(--brand-text-soft)" }}>☐ Exclude runners</span>
            </div>
          </div>

          {/* Hint banner */}
          <div style={{
            padding: "14px 18px", marginBottom: 16,
            background: "var(--brand-orange-15)", border: "1px solid var(--brand-orange-30)",
            borderRadius: 10, display: "flex", gap: 12, alignItems: "flex-start",
          }}>
            <Icon name="alert-triangle" size={18} style={{ color: "var(--brand-orange)", marginTop: 2 }} />
            <div style={{ flex: 1 }}>
              <div className="ty-micro" style={{ color: "var(--brand-orange-deep)" }}>Couldn't resolve EH99999</div>
              <div className="ty-body" style={{ marginTop: 4 }}>
                Showing search results so you can pick the right person. Filters widened — includes inactive, runners included.
              </div>
            </div>
          </div>

          {/* Empty results */}
          <div className="card" style={{ padding: 36, textAlign: "center" }}>
            <Icon name="inbox" size={32} style={{ color: "var(--brand-text-disabled)" }} />
            <div className="ty-h2" style={{ marginTop: 12, color: "var(--brand-text-muted)" }}>0 results for "EH99999"</div>
            <div className="ty-caption" style={{ marginTop: 6 }}>
              No FieldSpecialist matched. Try a different query, or check the case-page deep-link.
            </div>
            <button className="btn btn--ghost btn--sm" style={{ marginTop: 16 }}>
              <Icon name="rotate-ccw" size={13} /> Clear and try again
            </button>
          </div>
        </div>
      </AppShell>
    );
  }

  // Not found (404)
  return (
    <AppShell active="specialist" breadcrumbs={["FieldSpecialist 360"]} dense>
      <div style={{ padding: "80px 24px", maxWidth: 600, margin: "0 auto", textAlign: "center" }}>
        <div style={{
          width: 64, height: 64, borderRadius: 999,
          background: "#FDECEA", color: "var(--sla-red)",
          display: "grid", placeItems: "center", margin: "0 auto 18px",
        }}>
          <Icon name="x-circle" size={28} />
        </div>
        <h1 className="ty-display" style={{ fontSize: 24, margin: 0 }}>FieldSpecialist not found</h1>
        <p className="ty-caption" style={{ margin: "8px 0 24px", color: "var(--brand-text-soft)" }}>
          The FieldSpecialist ID you followed has no matching record. They may have been deleted or never existed.
        </p>
        <div className="hstack" style={{ justifyContent: "center", gap: 10 }}>
          <button className="btn btn--ghost"><Icon name="arrow-left" size={13} /> Back to queue</button>
          <button className="btn btn--primary"><Icon name="search" size={13} /> Try a different query</button>
        </div>
      </div>
    </AppShell>
  );
}

function SparseColumn({ kind }) {
  const isBest = kind === "best";
  const accent = isBest ? "var(--brand-green)" : "var(--sla-red)";
  const lighter = isBest ? "var(--brand-green-15)" : "#FDECEA";

  return (
    <div className="card" style={{ padding: 0, overflow: "hidden", borderLeft: `4px solid ${accent}` }}>
      <div style={{
        padding: "14px 18px",
        borderBottom: "1px solid var(--brand-border-soft)",
        display: "flex", alignItems: "center", gap: 10,
        background: lighter,
      }}>
        <Icon name={isBest ? "check-circle" : "alert-triangle"} size={16} style={{ color: accent }} />
        <div className="ty-h3" style={{ color: isBest ? "var(--brand-green-deep)" : "var(--sla-red)" }}>
          {isBest ? "Best" : "Worst"} 10 · 90d · VPP /1000
        </div>
      </div>
      <div style={{ padding: 32, textAlign: "center" }}>
        <Icon name="inbox" size={28} style={{ color: "var(--brand-text-disabled)" }} />
        <div className="ty-h3" style={{ marginTop: 10, color: "var(--brand-text-muted)" }}>Not enough draws yet</div>
        <p className="ty-caption" style={{ margin: "6px 24px 0", color: "var(--brand-text-soft)" }}>
          Leaderboard needs ≥ 100 completed draws per FieldSpecialist in window. Check back when data accumulates.
        </p>
      </div>
    </div>
  );
}

window.E3Draw = E3Draw;
window.E4Fallback = E4Fallback;
