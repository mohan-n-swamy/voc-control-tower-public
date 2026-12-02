/* global React, Icon, STAKEHOLDERS */
const { useState: useS67State } = React;

/* S6 — Customer promise list (input-only in v1; standalone tracking surface is v1.1) */
function S6Promise() {
  const [items, setItems] = useS67State([
    { id: 1, text: "Refund of ₹420 to original payment method", category: "refund",      sla: "Same day",  status: "pending" },
    { id: 2, text: "Replacement sample collection at home",      category: "replacement", sla: "48 hours",  status: "pending" },
    { id: 3, text: "Senior HMO call-back to apologise",          category: "callback",    sla: "24 hours",  status: "pending" },
    { id: 4, text: "Coupon ₹200 toward next test",               category: "escalation",  sla: "Issued at close", status: "pending" },
  ]);

  return (
    <div style={{ background: "var(--brand-bg-soft)", minHeight: "100%", padding: 24 }}>
      <div className="card" style={{ padding: 22, maxWidth: 980, margin: "0 auto" }}>
        <div className="hstack" style={{ marginBottom: 4 }}>
          <Icon name="list-checks" size={18} style={{ color: "var(--brand-text-muted)" }} />
          <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>Customer promise · VOC-26-04532</h2>
          <span className="chip chip--outline">Input only · v1</span>
          <div className="spacer" />
          <span className="ty-caption">Delivery tracking ships in v1.1</span>
        </div>
        <div className="ty-caption" style={{ marginBottom: 16, color: "var(--brand-text-muted)" }}>
          Promises emerge from the call. They're persisted as JSONB on the case for downstream worker pickup.
          SLA shown beside text to encourage realistic deadlines.
        </div>

        {/* Header row */}
        <div style={{
          display: "grid", gridTemplateColumns: "minmax(0, 1fr) 160px 130px 100px 40px",
          gap: 12, padding: "8px 14px",
          font: "600 10px/1 var(--font)", letterSpacing: ".08em", textTransform: "uppercase",
          color: "var(--brand-text-soft)",
        }}>
          <span>Promise text</span><span>Category</span><span>SLA</span><span>Status</span><span></span>
        </div>

        {items.map((p) => (
          <div key={p.id} style={{
            display: "grid", gridTemplateColumns: "minmax(0, 1fr) 160px 130px 100px 40px",
            gap: 12, alignItems: "center",
            padding: "12px 14px",
            background: "#fff",
            borderTop: "1px solid var(--brand-border-soft)",
          }}>
            <div className="hstack" style={{ gap: 8 }}>
              <span style={{ width: 6, height: 6, borderRadius: 999, background: "var(--brand-orange)" }} />
              <span className="ty-body" style={{ fontWeight: 500 }}>{p.text}</span>
            </div>
            <span className={`chip ${p.category === "refund" ? "chip--green" : p.category === "escalation" ? "chip--red" : "chip--amber"}`}>{p.category}</span>
            <span className="ty-caption tnum" style={{ color: "var(--brand-text-muted)" }}><Icon name="clock" size={11} /> {p.sla}</span>
            <span className="chip chip--outline" style={{ height: 22 }}>{p.status}</span>
            <button className="btn btn--ghost btn--sm" style={{ padding: 0, width: 28, justifyContent: "center" }}><Icon name="x" size={13} /></button>
          </div>
        ))}

        <div style={{ padding: "12px 14px", borderTop: "1px solid var(--brand-border-soft)", background: "var(--brand-bg-softer)" }}>
          <button className="btn btn--ghost btn--sm"><Icon name="plus" size={13} /> Add promise item</button>
        </div>

        <div style={{ marginTop: 14, padding: "10px 14px", background: "var(--brand-green-15)", borderRadius: 8, display: "flex", gap: 8, alignItems: "center" }}>
          <Icon name="info" size={14} style={{ color: "var(--brand-green)" }} />
          <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
            Promises persist as <code>customer_promise_items</code> JSONB on case-close. Downstream worker (v1.1) sets delivered / breach.
          </span>
        </div>
      </div>
    </div>
  );
}

/* S7 — Launch CAPA modal (shown on dim'd kanban backdrop) */
function S7CapaModal() {
  const [stake, setStake] = useS67State(STAKEHOLDERS[0].id);
  const stakeholder = STAKEHOLDERS.find((s) => s.id === stake);

  return (
    <div style={{
      width: "100%", height: "100%", position: "relative",
      background: "rgba(20,24,29,.55)",
      backdropFilter: "blur(6px)",
      display: "grid", placeItems: "center",
      padding: 24,
    }}>
      {/* Fake page behind modal (just for atmosphere) */}
      <div style={{ position: "absolute", inset: 0, opacity: 0.06, pointerEvents: "none",
        background: "repeating-linear-gradient(0deg, transparent 0, transparent 16px, #fff 16px, #fff 17px)" }} />

      <div style={{
        width: "min(720px, 100%)",
        background: "#fff", borderRadius: 16,
        border: "1px solid var(--brand-border)",
        boxShadow: "var(--sh-3)",
        overflow: "hidden",
        position: "relative",
      }}>
        {/* Pilot-mode banner */}
        <div style={{
          padding: "12px 18px",
          background: "var(--brand-orange-15)",
          borderBottom: "1px solid var(--brand-orange-30)",
          display: "flex", gap: 10, alignItems: "flex-start",
        }}>
          <Icon name="alert-octagon" size={16} style={{ color: "var(--brand-orange)", marginTop: 2 }} />
          <div style={{ flex: 1 }}>
            <div className="ty-micro" style={{ color: "var(--brand-orange-deep)" }}>Pilot mode</div>
            <div className="ty-caption" style={{ color: "var(--brand-text)", marginTop: 2 }}>
              Routing bypassed — will email <strong>operator@</strong> + <strong>QualityLead@</strong>, not the named stakeholder. v1.1 turns on real routing.
            </div>
          </div>
        </div>

        {/* Header */}
        <div style={{ padding: "18px 24px 12px", display: "flex", alignItems: "flex-start", gap: 12 }}>
          <div style={{
            width: 36, height: 36, borderRadius: 10,
            background: "var(--brand-orange-15)", color: "var(--brand-orange)",
            display: "grid", placeItems: "center",
          }}>
            <Icon name="send" size={16} />
          </div>
          <div style={{ flex: 1 }}>
            <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>Launch CAPA · Severity 4</h2>
            <div className="ty-caption">VOC-26-04532 closed · 2 min ago. Pick the stakeholder for handoff.</div>
          </div>
          <button className="btn btn--ghost btn--sm" style={{ width: 28, padding: 0, justifyContent: "center" }}><Icon name="x" size={14} /></button>
        </div>

        <div style={{ padding: "8px 24px 24px" }}>
          {/* Stakeholder dropdown */}
          <div className="field-label">Stakeholder · most-specific first</div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 16 }}>
            {STAKEHOLDERS.map((s) => (
              <button key={s.id} onClick={() => setStake(s.id)}
                style={{
                  background: stake === s.id ? "var(--brand-orange-15)" : "#fff",
                  border: `1px solid ${stake === s.id ? "var(--brand-orange)" : "var(--brand-border)"}`,
                  borderRadius: 10, padding: "10px 14px",
                  display: "flex", gap: 12, alignItems: "center",
                  cursor: "pointer", textAlign: "left",
                }}>
                <span style={{
                  width: 18, height: 18, borderRadius: 999,
                  border: `2px solid ${stake === s.id ? "var(--brand-orange)" : "var(--brand-border)"}`,
                  background: stake === s.id ? "var(--brand-orange)" : "transparent",
                  display: "grid", placeItems: "center", flexShrink: 0,
                }}>
                  {stake === s.id && <span style={{ width: 6, height: 6, borderRadius: 999, background: "#fff" }} />}
                </span>
                <div>
                  <div style={{ font: "600 13px/1.3 var(--font)" }}>{s.name}</div>
                  <div className="ty-caption">{s.level} · {s.email}</div>
                </div>
              </button>
            ))}
          </div>

          {/* Email preview */}
          <div className="field-label">Email preview</div>
          <div style={{
            background: "var(--brand-bg-softer)", border: "1px solid var(--brand-border-soft)",
            borderRadius: 10, padding: "14px 16px",
            font: "400 13px/1.6 var(--font)", color: "var(--brand-text)",
          }}>
            <div style={{ display: "flex", gap: 16, paddingBottom: 8, borderBottom: "1px dashed var(--brand-border)", marginBottom: 10 }}>
              <div style={{ flex: 1 }}>
                <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>To</div>
                <div style={{ font: "500 13px var(--font-mono)" }}>{stakeholder.email}</div>
              </div>
              <div style={{ flex: 1 }}>
                <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>Subject</div>
                <div style={{ fontWeight: 600 }}>CAPA · VOC-26-04532 · Severity 4 · {stakeholder.level}</div>
              </div>
            </div>
            <div style={{ color: "var(--brand-text-muted)" }}>
              Hi {stakeholder.name.split(" ")[0]},<br /><br />
              We've closed VOC-26-04532 (Behavioural · BLR Hub-2). The investigation found multi-prick by Ravi Kumar (E-1234),
              3rd offence in 90 days. Recommended action: <strong>BIP 7 days + ₹500 penalty + mandatory re-training</strong>.<br /><br />
              Action required: acknowledge in 24h and confirm action plan.<br /><br />
              — VoC Control Tower
            </div>
          </div>
        </div>

        {/* Footer */}
        <div style={{
          padding: "14px 24px",
          borderTop: "1px solid var(--brand-border)",
          display: "flex", gap: 8, alignItems: "center",
          background: "var(--brand-bg-softer)",
        }}>
          <button className="btn btn--ghost btn--sm"><Icon name="rotate-ccw" size={13} /> Skip — already informed</button>
          <div className="spacer" />
          <button className="btn btn--ghost">Cancel</button>
          <button className="btn btn--primary">
            <Icon name="send" size={14} /> Launch CAPA
          </button>
        </div>
      </div>
    </div>
  );
}

window.S6Promise = S6Promise;
window.S7CapaModal = S7CapaModal;
