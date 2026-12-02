/* global React, Icon, AppShell, JourneyStepper */
const { useState: useS5State } = React;

function S5Resolve() {
  const [clarity, setClarity] = useS5State("clear"); // clear | unclear

  return (
    <AppShell active="kanban" breadcrumbs={["Kanban", "VOC-26-04532", <strong style={{ color: "var(--brand-text)" }}>Verdict · §14</strong>]} dense>
      {/* Mini case strip */}
      <div style={{ padding: "12px 24px", background: "#fff", borderBottom: "1px solid var(--brand-border)", display: "flex", gap: 12, alignItems: "center" }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: "var(--sla-amber)" }} />
        <span className="ty-mono" style={{ font: "600 13px var(--font-mono)" }}>VOC-26-04532</span>
        <span className="chip chip--orange">Behavioural</span>
        <span className="ty-caption">[ANANYA K] · BLR · investigation complete</span>
        <div className="spacer" />
        <span className="ty-caption">All §13 fields saved</span>
      </div>

      <div style={{ padding: "16px 24px 48px", maxWidth: 1100, margin: "0 auto" }}>
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="resolve" /></div>

        {/* Soft summary of what we know */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 20 }}>
          <SummaryCell label="Customer" value="[ANANYA K]" sub="NPS 2 · BLR" />
          <SummaryCell label="FieldSpecialist" value="Ravi Kumar" sub="E-1234 · BLR Hub-2" />
          <SummaryCell label="Verdict (LLM)" value="Multi-prick" sub="confidence 77%" tone="orange" />
          <SummaryCell label="Prior CAPAs" value="3 in 90d" sub="3rd behavioural" tone="red" />
        </div>

        {/* Dark recommended-action hero */}
        <section style={{
          padding: 28, borderRadius: 16,
          background: "linear-gradient(180deg, #14181D 0%, #0B0D10 100%)",
          color: "#E8ECF1",
          border: "1px solid #2F3640",
          boxShadow: "0 24px 60px rgba(0,0,0,.18)",
          position: "relative", overflow: "hidden",
        }}>
          {/* Glow */}
          <div style={{
            position: "absolute", top: -120, right: -120,
            width: 400, height: 400, borderRadius: 999,
            background: "radial-gradient(circle, rgba(247,148,29,.18) 0%, transparent 60%)",
            pointerEvents: "none",
          }} />

          <div className="hstack" style={{ gap: 10, marginBottom: 6, position: "relative" }}>
            <span style={{
              display: "inline-flex", gap: 6, alignItems: "center",
              padding: "5px 9px", borderRadius: 999,
              background: "rgba(247,148,29,.15)", border: "1px solid rgba(247,148,29,.35)",
              color: "#FFB653", font: "700 10px/1 var(--font)", letterSpacing: ".06em", textTransform: "uppercase",
            }}>
              <Icon name="sparkles" size={11} /> Recommended action
            </span>
            <span className="ty-caption" style={{ color: "#9AA3AE" }}>§14 · terminal verdict</span>
          </div>

          <div style={{ position: "relative", marginBottom: 18 }}>
            <h1 style={{
              font: "700 34px/1.2 var(--font)", letterSpacing: "-0.02em",
              margin: 0, color: "#fff", maxWidth: 720,
            }}>
              Issue CAPA · Severity 4<br />
              to <span style={{ color: "#F7941D" }}>Ravi Kumar (E-1234)</span>
            </h1>
            <p style={{ font: "400 15px/1.6 var(--font)", color: "#B7BFC9", marginTop: 14, maxWidth: 680 }}>
              Fatal-tier behaviour (misbehaviour with customer) compounded by 3rd offence inside 90 days.
              Standard playbook: <strong style={{ color: "#fff", fontWeight: 600 }}>BIP 7 days</strong>,
              ₹500 penalty, mandatory re-training. SLA 24h to acknowledge.
            </p>
          </div>

          {/* Clarity radio */}
          <div style={{ position: "relative", marginBottom: 20 }}>
            <div style={{ font: "600 12px/1 var(--font)", color: "#9AA3AE", letterSpacing: ".08em", textTransform: "uppercase", marginBottom: 10 }}>
              How confident are you in the verdict?
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <ClarityOption
                selected={clarity === "clear"}
                onClick={() => setClarity("clear")}
                icon="check-circle"
                title="Clear"
                sub="Fire standard CAPA flow"
                accent="#17A578"
              />
              <ClarityOption
                selected={clarity === "unclear"}
                onClick={() => setClarity("unclear")}
                icon="help-circle"
                title="Unclear"
                sub="Needs root-cause loop · M22 (v1.1)"
                accent="#9AA3AE"
                disabled
              />
            </div>
          </div>

          {/* Routing preview */}
          <div style={{
            position: "relative",
            padding: "12px 14px", borderRadius: 10,
            background: "rgba(247,148,29,.08)", border: "1px solid rgba(247,148,29,.25)",
            display: "flex", gap: 10, alignItems: "flex-start", marginBottom: 18,
          }}>
            <Icon name="alert-octagon" size={16} style={{ color: "#FFB653", marginTop: 2 }} />
            <div style={{ flex: 1 }}>
              <div style={{ font: "700 11px/1 var(--font)", color: "#FFB653", letterSpacing: ".06em", textTransform: "uppercase", marginBottom: 4 }}>
                Pilot mode · routing bypass
              </div>
              <div className="ty-body" style={{ color: "#E8ECF1" }}>
                Will notify <strong style={{ color: "#fff" }}>staff7@ops.example.org</strong>, <strong style={{ color: "#fff" }}>staff8@ops.example.org</strong>.
                Intended target (deferred to v1.1): <strong style={{ color: "#fff" }}>Suresh M. — BLR Hub-2 manager</strong>.
              </div>
            </div>
          </div>

          {/* CTAs */}
          <div className="hstack" style={{ gap: 10, position: "relative" }}>
            <button className="btn btn--ghost" style={{ background: "transparent", borderColor: "rgba(255,255,255,.16)", color: "#E8ECF1" }}>
              <Icon name="arrow-left" size={14} /> Edit verdict
            </button>
            <button className="btn btn--ghost" style={{ background: "transparent", borderColor: "rgba(255,255,255,.16)", color: "#E8ECF1" }}>
              <Icon name="rotate-ccw" size={14} /> Reopen later
            </button>
            <div className="spacer" />
            <button className="btn btn--primary btn--lg" disabled={clarity === "unclear"}>
              <Icon name="check-circle" size={14} /> Issue CAPA & close
              <Icon name="arrow-right" size={14} />
            </button>
          </div>

          {/* Cost footer */}
          <div className="ty-caption" style={{
            position: "relative", marginTop: 22, paddingTop: 14, borderTop: "1px solid rgba(255,255,255,.06)",
            color: "#5C6470", fontSize: 11,
            display: "flex", gap: 16, flexWrap: "wrap",
          }}>
            <span>cost · $0.014</span>
            <span>cache hit</span>
            <span>claude-sonnet-4.6</span>
            <span>synth-v3.1</span>
            <span style={{ marginLeft: "auto" }}>verdict generated 18s ago</span>
          </div>
        </section>
      </div>
    </AppShell>
  );
}

function SummaryCell({ label, value, sub, tone }) {
  const color = tone === "red" ? "var(--sla-red)" : tone === "orange" ? "var(--brand-orange-deep)" : "var(--brand-text)";
  return (
    <div className="card" style={{ padding: "12px 14px" }}>
      <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{label}</div>
      <div style={{ font: "700 17px/1.3 var(--font)", color, marginTop: 4 }}>{value}</div>
      <div className="ty-caption" style={{ marginTop: 2 }}>{sub}</div>
    </div>
  );
}

function ClarityOption({ selected, onClick, icon, title, sub, accent, disabled }) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      style={{
        textAlign: "left",
        padding: "14px 16px", borderRadius: 12,
        background: selected ? "rgba(255,255,255,.06)" : "transparent",
        border: `1px solid ${selected ? accent : "rgba(255,255,255,.1)"}`,
        color: disabled ? "#5C6470" : "#E8ECF1",
        cursor: disabled ? "not-allowed" : "pointer",
        display: "flex", gap: 12, alignItems: "flex-start",
        opacity: disabled ? 0.6 : 1,
      }}>
      <div style={{
        width: 18, height: 18, borderRadius: 999,
        border: `2px solid ${selected ? accent : "rgba(255,255,255,.2)"}`,
        background: selected ? accent : "transparent",
        flexShrink: 0, marginTop: 2,
        display: "grid", placeItems: "center",
      }}>
        {selected && <span style={{ width: 6, height: 6, borderRadius: 999, background: "#fff" }} />}
      </div>
      <div>
        <div className="hstack" style={{ gap: 6 }}>
          <Icon name={icon} size={14} style={{ color: selected ? accent : "#9AA3AE" }} />
          <span style={{ font: "600 14px/1 var(--font)" }}>{title}</span>
        </div>
        <div className="ty-caption" style={{ color: disabled ? "#5C6470" : "#9AA3AE", marginTop: 4 }}>{sub}</div>
      </div>
    </button>
  );
}

window.S5Resolve = S5Resolve;
