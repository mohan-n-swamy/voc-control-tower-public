/* global React, Icon, AppShell, JourneyStepper, ConfidenceBar, LLM_CARDS, TRANSCRIPT, PencilBtn */
const { useState: useS4State } = React;

function S4Investigation({ confidence = "high" }) {
  const [editing, setEditing] = useS4State(null);
  const [notes, setNotes] = useS4State(
    "Customer reports 3 prick attempts by phlebotomist Ravi Kumar (E-1234). Listened to transcript — customer asked for switch to other arm, request ignored. Aligns with 2 prior CAPAs for same FieldSpecialist. Recommending BIP 7d + ₹500 penalty + refund + replacement collection within 48h."
  );
  const [promises, setPromises] = useS4State([
    { id: "p1", text: "Refund of ₹420", category: "refund", sla: "Same day" },
    { id: "p2", text: "Replacement sample collection", category: "replacement", sla: "48 hours" },
    { id: "p3", text: "Senior HMO call-back", category: "callback", sla: "24 hours" },
  ]);

  const cards = LLM_CARDS[confidence] || LLM_CARDS.high;

  return (
    <AppShell active="kanban" breadcrumbs={["Kanban", "VOC-26-04532", <strong style={{ color: "var(--brand-text)" }}>Investigation · §13</strong>]} dense>
      {/* Mini case strip */}
      <div style={{ padding: "12px 24px", background: "#fff", borderBottom: "1px solid var(--brand-border)", display: "flex", gap: 12, alignItems: "center" }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: "var(--sla-amber)" }} />
        <span className="ty-mono" style={{ font: "600 13px var(--font-mono)" }}>VOC-26-04532</span>
        <span className="chip chip--orange">Behavioural</span>
        <span className="ty-caption">[ANANYA K] · BLR · call 3m42s · 14m ago</span>
        <div className="spacer" />
        <span className="chip chip--green chip--dot" style={{ height: 22 }}>
          <Icon name="save" size={11} /> Saved 2s ago
        </span>
      </div>

      <div style={{ padding: "16px 24px 48px", maxWidth: 1232, margin: "0 auto" }}>
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="investigate" /></div>

        {/* §13a LLM Understanding */}
        <section className="card" style={{ padding: 20, marginBottom: 16, borderLeft: "3px solid var(--brand-orange)" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 4 }}>
            <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>§13a</span>
            <Icon name="sparkles" size={16} style={{ color: "var(--brand-orange)" }} />
            <h2 className="ty-h1" style={{ margin: 0, fontSize: 18 }}>LLM understanding</h2>
            <span className={`chip ${confidence === "high" ? "chip--green" : confidence === "medium" ? "chip--amber" : "chip--red"}`}>
              {confidence.toUpperCase()} CONFIDENCE
            </span>
            <div className="spacer" />
            <button className="btn btn--ghost btn--sm">
              <Icon name="refresh-cw" size={13} /> Re-run with edits
            </button>
            <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>cost · $0.014 · claude-sonnet-4.6</span>
          </div>

          <div style={{
            display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 12, marginTop: 14,
          }}>
            {cards.map((card) => {
              const isEditing = editing === card.key;
              return (
                <div key={card.key} style={{
                  background: "#fff",
                  border: `1px solid ${isEditing ? "var(--brand-orange)" : "var(--brand-border)"}`,
                  borderRadius: 10, padding: 14,
                  boxShadow: isEditing ? "var(--sh-ring-orange)" : "none",
                  transition: "all .15s",
                  display: "flex", flexDirection: "column", gap: 10,
                  minHeight: 116,
                }}>
                  <div className="hstack" style={{ alignItems: "flex-start" }}>
                    <div>
                      <div className="ty-micro" style={{ color: "var(--brand-text-soft)" }}>{card.label}</div>
                      {isEditing ? (
                        <input defaultValue={card.value}
                          style={{ width: "100%", marginTop: 4, padding: "4px 8px", border: "1px solid var(--brand-orange)", borderRadius: 6, font: "600 15px var(--font)" }}
                          autoFocus
                          onBlur={() => setEditing(null)}
                          onKeyDown={(e) => e.key === "Enter" && setEditing(null)}
                        />
                      ) : (
                        <div style={{ font: "700 16px/1.3 var(--font)", marginTop: 4, color: "var(--brand-text)" }}>
                          {card.value}
                        </div>
                      )}
                    </div>
                    <div className="spacer" />
                    <PencilBtn onClick={() => setEditing(isEditing ? null : card.key)} />
                  </div>
                  <div style={{ marginTop: "auto" }}>
                    <ConfidenceBar value={card.conf} />
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* §13b Transcript */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 14 }}>
            <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>§13b</span>
            <Icon name="volume-2" size={16} style={{ color: "var(--brand-text-muted)" }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Transcript</h3>
            <span className="ty-caption">3m 42s · en-IN + kn-IN</span>
            <div className="spacer" />
            <span className="chip chip--outline" style={{ height: 22 }}>Edited · 1 line</span>
          </div>

          {/* Player */}
          <div style={{
            display: "flex", alignItems: "center", gap: 12,
            padding: 12, borderRadius: 10,
            background: "var(--brand-bg-softer)", border: "1px solid var(--brand-border-soft)",
            marginBottom: 14,
          }}>
            <button style={{
              width: 36, height: 36, borderRadius: 999,
              background: "var(--brand-orange)", color: "#fff", border: 0,
              display: "grid", placeItems: "center",
            }}>
              <Icon name="play" size={14} />
            </button>
            <div className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)" }}>01:18</div>
            <div style={{ flex: 1, height: 6, background: "var(--brand-border)", borderRadius: 999, position: "relative", overflow: "hidden" }}>
              <div style={{ position: "absolute", inset: 0, width: "34%", background: "var(--brand-orange)", borderRadius: 999 }} />
              {/* Waveform tick marks */}
              {[0.18, 0.34, 0.41, 0.52, 0.68, 0.74, 0.86].map((p, i) => (
                <div key={i} style={{ position: "absolute", top: -3, left: `${p * 100}%`, width: 1, height: 12, background: p < 0.34 ? "var(--brand-orange-deep)" : "var(--brand-text-disabled)" }} />
              ))}
            </div>
            <div className="ty-mono tnum" style={{ font: "600 12px var(--font-mono)", color: "var(--brand-text-soft)" }}>03:42</div>
            <button className="btn btn--ghost btn--sm" style={{ padding: "0 8px" }}>1.0×</button>
          </div>

          {/* Lines */}
          <div style={{
            background: "var(--brand-bg-softer)", border: "1px solid var(--brand-border-soft)",
            borderRadius: 10, padding: "10px 14px",
            maxHeight: 240, overflowY: "auto",
          }}>
            {TRANSCRIPT.map((line, i) => (
              <div key={i} style={{ display: "flex", gap: 12, padding: "8px 0", borderBottom: i < TRANSCRIPT.length - 1 ? "1px dashed var(--brand-border-soft)" : "none" }}>
                <span className="ty-mono tnum" style={{ font: "500 11px var(--font-mono)", color: "var(--brand-text-disabled)", minWidth: 42, paddingTop: 2 }}>{line.t}</span>
                <span style={{
                  font: "700 11px/1.5 var(--font)", letterSpacing: ".04em", textTransform: "uppercase",
                  color: line.who === "customer" ? "var(--brand-green-deep)" : "var(--brand-orange-deep)",
                  minWidth: 70, paddingTop: 2,
                }}>{line.who}</span>
                <span className="ty-body" style={{ flex: 1, color: "var(--brand-text)" }}>{line.text}
                  {line.edited && <span className="chip chip--amber" style={{ marginLeft: 8, height: 16, fontSize: 9, padding: "0 6px" }}>EDITED</span>}
                </span>
              </div>
            ))}
          </div>
        </section>

        {/* §13c Investigation note */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 12 }}>
            <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>§13c</span>
            <Icon name="edit-3" size={16} style={{ color: "var(--brand-text-muted)" }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Investigation note</h3>
            <div className="spacer" />
            <span className="ty-caption" style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <Icon name="shield-check" size={12} /> visible to reviewer + HMO
            </span>
            <span className="ty-caption tnum" style={{ color: "var(--brand-text-soft)" }}>{notes.length} chars</span>
          </div>
          <textarea
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            style={{
              width: "100%", minHeight: 120,
              border: "1px solid var(--brand-border)", borderRadius: 10,
              padding: "12px 14px",
              font: "400 14px/1.6 var(--font)", color: "var(--brand-text)",
              resize: "vertical",
            }}
          />
          <div className="ty-caption" style={{ marginTop: 6, color: "var(--brand-green-deep)", display: "flex", gap: 6, alignItems: "center" }}>
            <Icon name="check" size={11} stroke={2.5} /> Saved just now · auto-save every 800 ms · audit checkpoint every 60s
          </div>
        </section>

        {/* §13d Customer promise items */}
        <section className="card" style={{ padding: 20, marginBottom: 16 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 12 }}>
            <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>§13d</span>
            <Icon name="list-checks" size={16} style={{ color: "var(--brand-text-muted)" }} />
            <h3 className="ty-h2" style={{ margin: 0 }}>Customer promise</h3>
            <span className="ty-caption">{promises.length} items</span>
            <div className="spacer" />
            <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>delivery tracking · v1.1</span>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {promises.map((p) => (
              <div key={p.id} style={{
                display: "grid", gridTemplateColumns: "1fr 160px 130px 32px",
                gap: 12, alignItems: "center",
                padding: "10px 14px", borderRadius: 10,
                background: "var(--brand-bg-softer)", border: "1px solid var(--brand-border-soft)",
              }}>
                <div className="hstack" style={{ gap: 8 }}>
                  <span style={{ width: 6, height: 6, borderRadius: 999, background: "var(--brand-orange)" }} />
                  <span className="ty-body" style={{ fontWeight: 500 }}>{p.text}</span>
                </div>
                <span className="chip chip--outline">{p.category}</span>
                <span className="ty-caption tnum" style={{ color: "var(--brand-text-muted)", display: "flex", gap: 6, alignItems: "center" }}>
                  <Icon name="clock" size={11} /> SLA · {p.sla}
                </span>
                <button className="btn btn--ghost btn--sm" style={{ padding: 0, width: 28, justifyContent: "center" }} aria-label="Remove">
                  <Icon name="x" size={13} />
                </button>
              </div>
            ))}
          </div>

          <button className="btn btn--ghost btn--sm" style={{ marginTop: 10 }}>
            <Icon name="plus" size={13} /> Add promise item
          </button>
        </section>

        {/* Continue */}
        <div className="hstack" style={{ marginTop: 24, justifyContent: "flex-end", gap: 8 }}>
          <button className="btn btn--ghost">
            <Icon name="arrow-left" size={14} /> Back to call
          </button>
          <button className="btn btn--primary btn--lg">
            Continue to verdict <Icon name="arrow-right" size={14} />
          </button>
        </div>
      </div>
    </AppShell>
  );
}

window.S4Investigation = S4Investigation;
