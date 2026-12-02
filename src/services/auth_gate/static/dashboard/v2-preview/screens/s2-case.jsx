/* global React, Icon, AppShell, JourneyStepper, SourceChip, AgentAvatar, ConfidenceBar, Sparkline, ORDER_TIMELINE, PEER_PERCENTILES, PRIOR_CAPAS, NPS_HISTORY */
const { useState: useS2State } = React;

// Pick one demo case to drive S2/S3/S4/S5 across the deck
const DEMO_CASE = {
  id: "VOC-26-04532",
  source: "nps",
  category: "Behavioural",
  hub: "BLR-Hub-2",
  city: "Bengaluru",
  customer: "[ANANYA K]",
  customerFull: "Ananya Krishnan",
  mobile_last4: "4488",
  mobile_full: "+91 98765 44488",
  request_id: "BLR1007556",
  nps: 2,
  verbatim:
    "3 baar suiya lagayi, vein bhi galat chuni. Mainne dusra haath karne ko bola lekin sun nahi rahi thi. Bahut bura experience.",
  llm_insight:
    "Repeat multi-prick by same FieldSpecialist (E-1234) at BLR-Hub-2 inside 30 days. Suggests behavioural + SOP cluster.",
  llm_confidence: 0.77,
  age: "14 minutes",
  agent: "MN",
};

function S2CasePage({ variant = "single", journeyAt = "pre_call", tier = "voc_agent" }) {
  const [piiRevealed, setPiiRevealed] = useS2State(false);
  const [activeSection, setActiveSection] = useS2State("signal");

  const breadcrumbs = ["Kanban", "All open", <strong style={{ color: "var(--brand-text)" }}>{DEMO_CASE.id}</strong>];

  return (
    <AppShell active="kanban" tier={tier} breadcrumbs={breadcrumbs} dense>
      {/* Case header strip — sticky identity */}
      <CaseHeaderStrip c={DEMO_CASE} piiRevealed={piiRevealed} onRevealPii={() => setPiiRevealed(true)} tier={tier} />

      {/* Body: variant decides layout */}
      <div style={{ padding: "16px 24px 48px", maxWidth: variant === "single" ? 1100 : 1232, margin: "0 auto" }}>
        {/* Journey stepper — always visible at top of body */}
        <div style={{ marginBottom: 16 }}>
          <JourneyStepper activeId={journeyAt} />
        </div>

        {variant === "single" ? (
          <SingleColumnBody piiRevealed={piiRevealed} onRevealPii={() => setPiiRevealed(true)} tier={tier} active={activeSection} setActive={setActiveSection} />
        ) : (
          <TwoColumnBody piiRevealed={piiRevealed} onRevealPii={() => setPiiRevealed(true)} tier={tier} />
        )}
      </div>
    </AppShell>
  );
}

/* ─────────── Case Header Strip ─────────── */
function CaseHeaderStrip({ c, piiRevealed, onRevealPii, tier }) {
  return (
    <div style={{
      padding: "16px 24px", background: "#fff",
      borderBottom: "1px solid var(--brand-border)",
      position: "sticky", top: 56, zIndex: 5,
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: "var(--sla-amber)" }} />
        <span className="ty-mono" style={{ font: "600 13px var(--font-mono)", color: "var(--brand-text-muted)" }}>{c.id}</span>
        <span style={{ color: "var(--brand-text-disabled)" }}>·</span>

        <div className="hstack" style={{ gap: 8, alignItems: "center" }}>
          <SourceChip source={c.source} />
          <span className="chip chip--outline">{c.category}</span>
          <span className="chip chip--amber chip--dot">SLA · 28m left</span>
        </div>

        <div className="spacer" />

        {/* Identity (masked unless revealed) */}
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <div className="avatar avatar--orange">{piiRevealed ? "AK" : "··"}</div>
          <div>
            <div style={{ font: "600 14px/1.2 var(--font)" }}>
              {piiRevealed && tier === "voc_agent" ? c.customerFull : c.customer}
            </div>
            <div className="ty-caption tnum" style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <Icon name="phone" size={11} />
              {piiRevealed && tier === "voc_agent" ? c.mobile_full : `••• ••• ${c.mobile_last4}`}
              <span style={{ color: "var(--brand-text-disabled)" }}>·</span>
              <Icon name="map-pin" size={11} /> {c.city}
              <span style={{ color: "var(--brand-text-disabled)" }}>·</span>
              <span style={{ color: "var(--brand-text-soft)" }}>{c.hub}</span>
            </div>
          </div>
        </div>

        {tier === "voc_agent" && !piiRevealed && (
          <button className="btn btn--ghost btn--sm" onClick={onRevealPii}>
            <Icon name="eye" size={13} /> Reveal PII <span className="ty-caption" style={{ color: "var(--brand-text-disabled)" }}>(logged)</span>
          </button>
        )}

        <div className="divider-v" style={{ height: 24 }} />

        <div className="hstack" style={{ gap: 6 }}>
          <span className="ty-caption">Owner</span>
          <AgentAvatar id={c.agent} />
        </div>

        <button className="btn btn--ghost btn--sm" aria-label="More"><Icon name="more-vertical" size={14} /></button>
      </div>
    </div>
  );
}

/* ─────────── Section heading ─────────── */
function SectionHead({ id, num, title, hint, active, setActive, action }) {
  const isActive = active === id;
  return (
    <div
      onClick={() => setActive && setActive(id)}
      style={{
        display: "flex", alignItems: "center", gap: 12,
        padding: "0 0 10px",
        borderBottom: "1px solid var(--brand-border-soft)",
        marginBottom: 14,
        cursor: setActive ? "pointer" : "default",
      }}
    >
      <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)", minWidth: 22 }}>{num}</span>
      <h3 className="ty-h2" style={{ margin: 0, color: isActive ? "var(--brand-orange-deep)" : "var(--brand-text)" }}>{title}</h3>
      {hint && <span className="ty-caption">{hint}</span>}
      <div className="spacer" />
      {action}
    </div>
  );
}

function Section({ id, accent, children, sticky = false }) {
  return (
    <section
      id={id}
      className="card"
      style={{
        padding: 20,
        marginBottom: 16,
        borderLeft: accent ? "3px solid var(--brand-orange)" : "1px solid var(--brand-border)",
      }}
    >
      {children}
    </section>
  );
}

/* ─────────── Variant A: single-column long scroll ─────────── */
function SingleColumnBody({ piiRevealed, onRevealPii, tier, active, setActive }) {
  return (
    <>
      {/* §5 BLUF — Customer Signal (the synthesis) */}
      <Section id="signal" accent>
        <SectionHead id="signal" num="§5" title="Customer Signal" hint="BLUF · pre-call synthesis" active={active} setActive={setActive}
          action={<span className="ty-caption">received 14m ago</span>} />
        <BlufPanel />
      </Section>

      {/* §6 Prior FD */}
      <Section id="fd">
        <SectionHead id="fd" num="§6" title="Prior FreshDesk threads" hint="2 in last 90 days" active={active} setActive={setActive} />
        <FdPanel />
      </Section>

      {/* §7 Order timeline */}
      <Section id="timeline">
        <SectionHead id="timeline" num="§7" title="Order timeline" hint="BLR1007556 · May 14" active={active} setActive={setActive} />
        <OrderTimeline />
      </Section>

      {/* §8 Tests ordered */}
      <Section id="tests">
        <SectionHead id="tests" num="§8" title="Tests ordered" hint="5 ordered · 4 reported" active={active} setActive={setActive}
          action={tier === "voc_agent" && !piiRevealed ? (
            <button className="btn btn--ghost btn--sm" onClick={onRevealPii}>
              <Icon name="eye" size={13} /> Reveal masked
            </button>
          ) : null} />
        <TestsPanel piiRevealed={piiRevealed} />
      </Section>

      {/* §9 Customer record */}
      <Section id="customer">
        <SectionHead id="customer" num="§9" title="Customer record" hint="11 prior orders · low risk" active={active} setActive={setActive} />
        <CustomerRecord />
      </Section>

      {/* §10 FieldSpecialist profile */}
      <Section id="specialist">
        <SectionHead id="specialist" num="§10" title="FieldSpecialist profile · Ravi Kumar (E-1234)" hint="BLR Hub-2 · 18 visits / 90d" active={active} setActive={setActive}
          action={<button className="btn btn--ghost btn--sm">Open in FieldSpecialist 360 <Icon name="external-link" size={12} /></button>} />
        <SpecialistProfile />
      </Section>

      {/* §11 Ready-to-call gate */}
      <Section id="ready" accent>
        <ReadyToCallGate tier={tier} />
      </Section>
    </>
  );
}

/* ─────────── Variant B: two-column workbench ─────────── */
function TwoColumnBody({ piiRevealed, onRevealPii, tier }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 400px", gap: 16, alignItems: "start" }}>
      {/* Left — worksheet */}
      <div>
        <Section id="signal" accent>
          <SectionHead num="§5" title="Customer Signal" hint="BLUF · pre-call synthesis" />
          <BlufPanel />
        </Section>

        <Section id="timeline">
          <SectionHead num="§7" title="Order timeline" hint="BLR1007556 · May 14" />
          <OrderTimeline />
        </Section>

        <Section id="tests">
          <SectionHead num="§8" title="Tests ordered" hint="5 ordered · 4 reported"
            action={tier === "voc_agent" && !piiRevealed ? (
              <button className="btn btn--ghost btn--sm" onClick={onRevealPii}>
                <Icon name="eye" size={13} /> Reveal
              </button>
            ) : null} />
          <TestsPanel piiRevealed={piiRevealed} />
        </Section>

        <Section id="ready" accent>
          <ReadyToCallGate tier={tier} />
        </Section>
      </div>

      {/* Right — context rail */}
      <div style={{ position: "sticky", top: 188 }}>
        <Section id="customer">
          <SectionHead num="§9" title="Customer" hint="11 prior · low risk" />
          <CustomerRecord compact />
        </Section>

        <Section id="specialist">
          <SectionHead num="§10" title="FieldSpecialist" hint="E-1234"
            action={<button className="btn btn--ghost btn--sm" style={{ height: 24, padding: "0 8px" }}><Icon name="external-link" size={11} /></button>} />
          <SpecialistProfile compact />
        </Section>

        <Section id="fd">
          <SectionHead num="§6" title="Prior FD" hint="2 in 90d" />
          <FdPanel compact />
        </Section>
      </div>
    </div>
  );
}

/* ═════════ Panels ═════════ */

function BlufPanel() {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: 24, alignItems: "start" }}>
      {/* NPS hero */}
      <div style={{
        padding: "16px 22px",
        borderRadius: 12,
        background: "linear-gradient(180deg, #FFF6E8 0%, #FFEACE 100%)",
        border: "1px solid #FFDFB5",
        display: "flex", flexDirection: "column", alignItems: "center", gap: 4,
        minWidth: 140,
      }}>
        <div className="ty-micro" style={{ color: "var(--brand-orange-deep)" }}>NPS</div>
        <div style={{ font: "700 56px/1 var(--font)", color: "var(--brand-orange-deep)", letterSpacing: "-0.04em" }}>2</div>
        <div className="ty-caption" style={{ color: "var(--brand-orange-deep)" }}>/ 5 · detractor</div>
      </div>

      <div>
        {/* Verbatim quote */}
        <div className="field-label">Verbatim</div>
        <blockquote style={{
          margin: 0, padding: "12px 16px",
          borderLeft: "2px solid var(--brand-border)",
          background: "var(--brand-bg-softer)",
          font: "italic 400 14px/1.6 var(--font)", color: "var(--brand-text-muted)",
          borderRadius: "0 8px 8px 0",
        }}>
          "{DEMO_CASE.verbatim}"
        </blockquote>

        {/* LLM signal */}
        <div style={{
          marginTop: 14, padding: "12px 14px",
          background: "var(--brand-orange-15)",
          border: "1px solid var(--brand-orange-30)",
          borderRadius: 10,
          display: "flex", gap: 12, alignItems: "flex-start",
        }}>
          <Icon name="sparkles" size={18} style={{ color: "var(--brand-orange)", marginTop: 1 }} />
          <div style={{ flex: 1 }}>
            <div className="ty-micro" style={{ color: "var(--brand-orange-deep)", marginBottom: 4 }}>LLM signal · {Math.round(DEMO_CASE.llm_confidence * 100)}% confidence</div>
            <div className="ty-body" style={{ color: "var(--brand-text)" }}>{DEMO_CASE.llm_insight}</div>
          </div>
          <ConfidenceBar value={DEMO_CASE.llm_confidence} showPct={false} />
        </div>
      </div>
    </div>
  );
}

function FdPanel({ compact = false }) {
  const threads = [
    { id: "TKT-3411", date: "Mar 18", subject: "Refund request — March 02 booking", gist: "Customer asked for partial refund on duplicate test charge. Resolved via credit note.", status: "resolved" },
    { id: "TKT-3022", date: "Feb 02", subject: "Delayed report query", gist: "Vitamin D delayed by 6h. Closed after call-back; no compensation.", status: "resolved" },
  ];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {threads.map((t) => (
        <div key={t.id} style={{
          padding: 12, borderRadius: 8,
          background: "var(--brand-bg-softer)",
          border: "1px solid var(--brand-border-soft)",
          display: "flex", flexDirection: "column", gap: 4,
        }}>
          <div className="hstack" style={{ gap: 8 }}>
            <span className="ty-mono" style={{ font: "600 11px var(--font-mono)", color: "var(--brand-text-muted)" }}>{t.id}</span>
            <span className="ty-caption">{t.date}</span>
            <span className="chip chip--green" style={{ height: 18, fontSize: 9, padding: "0 6px" }}>{t.status}</span>
            <div className="spacer" />
            <Icon name="external-link" size={12} style={{ color: "var(--brand-text-soft)" }} />
          </div>
          <div className="ty-h3" style={{ fontSize: 13 }}>{t.subject}</div>
          {!compact && <div className="ty-caption" style={{ color: "var(--brand-text-muted)" }}>{t.gist}</div>}
        </div>
      ))}
    </div>
  );
}

function OrderTimeline() {
  // Format a duration (in minutes) compactly: "13m", "1h 15m", "11h", "2d", "2d 4h"
  const fmtDur = (m) => {
    if (m == null) return "";
    if (m < 60) return `${m}m`;
    const totalH = m / 60;
    if (totalH < 24) {
      const h = Math.floor(totalH);
      const r = m % 60;
      return r === 0 ? `${h}h` : `${h}h ${r}m`;
    }
    const d = Math.floor(totalH / 24);
    const remH = Math.floor(totalH - d * 24);
    return remH === 0 ? `${d}d` : `${d}d ${remH}h`;
  };

  // Delay state for a step's connector to the PREVIOUS step
  const delayState = (s) => {
    if (s.actual_min == null || s.sla_min == null) return "none";
    if (s.actual_min <= s.sla_min) return "ok";
    if (s.actual_min <= s.sla_min * 2) return "amber";
    return "red";
  };

  return (
    <div>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 0, paddingBottom: 4, overflowX: "auto" }}>
        {ORDER_TIMELINE.map((s, i) => {
          const isFlag = !!s.note;
          const showDate = i === 0 || ORDER_TIMELINE[i - 1].d !== s.d;
          return (
            <div key={s.id} style={{ display: "flex", alignItems: "flex-start", gap: 0, flex: "1 1 0", minWidth: 0 }}>
              <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4, minWidth: 0, flex: 1 }}>
                {/* Date label — date-change marker */}
                <div style={{
                  font: showDate ? "700 10px var(--font)" : "400 10px var(--font)",
                  color: showDate ? "var(--brand-orange-deep)" : "transparent",
                  letterSpacing: ".02em",
                  height: 14, display: "flex", alignItems: "center",
                }}>
                  {showDate ? s.d : "·"}
                </div>

                {/* Circle */}
                <div style={{
                  width: 22, height: 22, borderRadius: 999,
                  background: isFlag ? "var(--brand-orange)" : "var(--brand-green)",
                  color: "#fff",
                  display: "grid", placeItems: "center",
                  border: `2px solid ${isFlag ? "var(--brand-orange-15)" : "var(--brand-green-15)"}`,
                  boxShadow: isFlag ? "0 0 0 4px var(--brand-orange-15)" : "none",
                }}>
                  {isFlag
                    ? <Icon name="alert-triangle" size={11} stroke={2.5} />
                    : <Icon name="check" size={11} stroke={2.5} />}
                </div>

                {/* Time */}
                <div className="ty-caption tnum" style={{ font: "600 10px var(--font-mono)", color: "var(--brand-text-muted)" }}>{s.t}</div>

                {/* Label */}
                <div className="ty-caption" style={{ textAlign: "center", color: isFlag ? "var(--brand-orange-deep)" : "var(--brand-text-soft)", font: isFlag ? "600 10px var(--font)" : "500 10px var(--font)", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", padding: "0 4px" }}>
                  {s.label}
                </div>
              </div>

              {/* Connector to next step — coloured + annotated by NEXT step's delay state */}
              {i < ORDER_TIMELINE.length - 1 && (() => {
                const next = ORDER_TIMELINE[i + 1];
                const state = delayState(next);
                const tintLine = state === "red" ? "var(--sla-red)"
                              : state === "amber" ? "var(--brand-orange)"
                              : "var(--brand-border)";
                const tintBg = state === "red" ? "#FDECEA"
                             : state === "amber" ? "var(--brand-orange-15)"
                             : "transparent";
                const tintFg = state === "red" ? "var(--sla-red)"
                             : state === "amber" ? "var(--brand-orange-deep)"
                             : "var(--brand-text-disabled)";

                return (
                  <div style={{ flex: 1, position: "relative", alignSelf: "stretch", minWidth: 14 }}>
                    {/* Connector line — aligns with circle vertical center (date 14 + gap 4 + half-circle 11 = 29) */}
                    <div style={{
                      position: "absolute", left: -2, right: -2, top: 29,
                      height: state === "none" || state === "ok" ? 1 : 2,
                      background: tintLine,
                      borderRadius: 1,
                    }} />

                    {/* Delay annotation chip — sits ABOVE the line so it never collides with the time/label below */}
                    {state !== "none" && state !== "ok" && (
                      <div style={{
                        position: "absolute", left: "50%", top: 13,
                        transform: "translate(-50%, -50%)",
                        background: tintBg, color: tintFg,
                        border: `1px solid ${tintLine}`,
                        borderRadius: 4,
                        padding: "1px 5px",
                        font: "700 9px/1.3 var(--font-mono)",
                        whiteSpace: "nowrap",
                        letterSpacing: ".02em",
                      }}>
                        +{fmtDur(next.actual_min - next.sla_min)}
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>
          );
        })}
      </div>

      {/* Annotations */}
      <div style={{ marginTop: 24, display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ padding: "10px 12px", background: "var(--brand-orange-15)", borderRadius: 8, display: "flex", gap: 8, alignItems: "center" }}>
          <Icon name="alert-triangle" size={14} style={{ color: "var(--brand-orange)" }} />
          <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
            <strong>Sample taken · May 13 · 08:21</strong> — 3 prick attempts (SLA 5m, actual 13m). Likely root cause.
          </span>
        </div>
        <div style={{ padding: "10px 12px", background: "#FDECEA", borderRadius: 8, display: "flex", gap: 8, alignItems: "center" }}>
          <Icon name="clock" size={14} style={{ color: "var(--sla-red)" }} />
          <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
            <strong>Lab received · May 13 · 11:55</strong> — transit took 3h 15m vs 1h 30m SLA. Contributory.
          </span>
        </div>
      </div>
    </div>
  );
}

function TestsPanel({ piiRevealed }) {
  const tests = [
    { name: "Vitamin D, 25 ORG", reported: true },
    { name: "Vitamin B12", reported: true },
    { name: "Lipid profile", reported: true },
    { name: "TSH ultra-sensitive", reported: true },
    { name: "Complete blood count", reported: false },
  ];
  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
      {tests.map((t, i) => (
        <div key={i} style={{
          padding: "10px 12px", borderRadius: 8,
          background: "var(--brand-bg-softer)",
          border: "1px solid var(--brand-border-soft)",
          display: "flex", alignItems: "center", gap: 8,
        }}>
          <Icon name="flask" size={14} style={{ color: "var(--brand-text-soft)" }} />
          <span className="ty-body" style={{
            color: piiRevealed ? "var(--brand-text)" : "var(--brand-text-disabled)",
            filter: piiRevealed ? "none" : "blur(4px)",
            transition: "all .25s",
            fontWeight: 500,
          }}>
            {t.name}
          </span>
          <div className="spacer" />
          <span className={"chip " + (t.reported ? "chip--green" : "chip--amber")} style={{ height: 18, fontSize: 9, padding: "0 6px" }}>
            {t.reported ? "Reported" : "Pending"}
          </span>
        </div>
      ))}
    </div>
  );
}

function CustomerRecord({ compact = false }) {
  const max = Math.max(...NPS_HISTORY.map((x) => x.v));
  return (
    <div style={{ display: "grid", gridTemplateColumns: compact ? "1fr" : "180px 1fr", gap: 16 }}>
      <div>
        <div className="field-label">Avg NPS · 12mo</div>
        <div className="hstack" style={{ alignItems: "baseline", gap: 6 }}>
          <span style={{ font: "700 28px/1 var(--font)" }}>4.2</span>
          <span className="ty-caption">/ 5</span>
        </div>
        <div className="ty-caption" style={{ marginTop: 6 }}>11 prior orders</div>
        <span className="chip chip--green" style={{ marginTop: 8 }}><Icon name="shield-check" size={11} /> LOW RISK</span>
      </div>
      <div>
        <div className="field-label">NPS history</div>
        <div style={{ display: "flex", alignItems: "flex-end", gap: 4, height: 64 }}>
          {NPS_HISTORY.map((p, i) => {
            const isLow = p.v <= 3;
            const h = (p.v / max) * 100;
            return (
              <div key={i} style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
                <div style={{
                  width: "100%", height: `${h}%`,
                  background: isLow ? "var(--sla-red)" : "var(--brand-green)",
                  borderRadius: "3px 3px 0 0",
                  opacity: isLow ? 1 : 0.5,
                }} />
              </div>
            );
          })}
        </div>
        <div className="hstack" style={{ justifyContent: "space-between", marginTop: 4 }}>
          <span className="ty-caption tnum">{NPS_HISTORY[0].d}</span>
          <span className="ty-caption tnum" style={{ color: "var(--sla-red)", fontWeight: 600 }}>{NPS_HISTORY[NPS_HISTORY.length - 1].d}</span>
        </div>
      </div>
    </div>
  );
}

function SpecialistProfile({ compact = false }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: compact ? "1fr" : "1fr 1fr", gap: 16 }}>
      {/* Peer percentiles */}
      <div>
        <div className="field-label">Peer percentile · BLR Hub-2 (90d)</div>
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {PEER_PERCENTILES.map((p, i) => (
            <div key={i}>
              <div className="hstack" style={{ justifyContent: "space-between", marginBottom: 4 }}>
                <span className="ty-caption">{p.label}</span>
                <span className="ty-mono" style={{ font: "600 11px var(--font-mono)", color: p.worse ? "var(--sla-red)" : "var(--brand-green)" }}>
                  {(p.value * 100).toFixed(1)}% <span style={{ color: "var(--brand-text-disabled)" }}>vs {(p.peer * 100).toFixed(1)}%</span>
                </span>
              </div>
              <div style={{ height: 6, background: "var(--brand-bg-soft)", borderRadius: 999, position: "relative", overflow: "hidden" }}>
                <div style={{ position: "absolute", left: 0, top: 0, height: "100%", width: `${p.peer * 100 * 4}%`, background: "var(--brand-green)", opacity: 0.35 }} />
                <div style={{ position: "absolute", left: 0, top: 0, height: "100%", width: `${p.value * 100 * 4}%`, background: p.worse ? "var(--sla-red)" : "var(--brand-green)" }} />
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Prior CAPAs */}
      <div>
        <div className="field-label">Prior CAPAs · last 90d</div>
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {PRIOR_CAPAS.slice(0, compact ? 2 : 3).map((c) => (
            <div key={c.id} style={{
              padding: "8px 10px", borderRadius: 6,
              background: "var(--brand-bg-softer)",
              border: "1px solid var(--brand-border-soft)",
              display: "flex", alignItems: "center", gap: 8,
            }}>
              <span style={{
                width: 22, height: 22, borderRadius: 6,
                background: c.severity >= 4 ? "var(--sla-red)" : c.severity >= 3 ? "var(--brand-orange)" : "var(--brand-grey-50)",
                color: "#fff", display: "grid", placeItems: "center",
                font: "700 11px/1 var(--font)",
              }}>S{c.severity}</span>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div className="ty-caption tnum" style={{ color: "var(--brand-text-muted)", fontWeight: 600 }}>{c.id} <span style={{ color: "var(--brand-text-disabled)", fontWeight: 400 }}>· {c.date}</span></div>
                <div className="ty-caption" style={{ color: "var(--brand-text)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{c.label}</div>
              </div>
            </div>
          ))}
        </div>
        {!compact && (
          <div style={{ marginTop: 12, padding: "10px 12px", background: "var(--brand-orange-15)", borderRadius: 8, display: "flex", gap: 8, alignItems: "center" }}>
            <Icon name="alert-triangle" size={14} style={{ color: "var(--brand-orange)" }} />
            <span className="ty-caption" style={{ color: "var(--brand-text)" }}>
              <strong>3 prior CAPAs in 90 days.</strong> 3rd behavioural — escalation candidate.
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

function ReadyToCallGate({ tier }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 16, padding: 4 }}>
      <div style={{
        width: 44, height: 44, borderRadius: 12,
        background: "var(--brand-orange-15)", border: "1px solid var(--brand-orange-30)",
        color: "var(--brand-orange)", display: "grid", placeItems: "center",
      }}>
        <Icon name="phone" size={20} />
      </div>
      <div style={{ flex: 1 }}>
        <div className="ty-h2" style={{ fontSize: 16 }}>Pre-call enrichment complete</div>
        <div className="ty-caption">Ready to dial. Paste the TelephonyProvider S3 URL after the call.</div>
      </div>
      <button className="btn btn--ghost btn--sm">Skip — already called</button>
      <button className="btn btn--primary btn--lg" disabled={tier !== "voc_agent"}>
        <Icon name="play" size={14} /> Ready to call customer
      </button>
    </div>
  );
}

window.S2CasePage = S2CasePage;
