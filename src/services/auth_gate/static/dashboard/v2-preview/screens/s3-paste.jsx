/* global React, Icon, AppShell, JourneyStepper */
const { useState: useS3State, useEffect: useS3Effect } = React;

function S3Paste({ stage = "running", autoPlay = true }) {
  const [url, setUrl] = useS3State("https://s3.ap-south-1.amazonaws.com/3m-pu.TelephonyProvider.com/NorthstarOps/2026-05-15/BLR1007556-call-001.mp3");
  const [phase, setPhase] = useS3State(stage); // "idle" | "fetching" | "transcribing" | "paraphrasing" | "done"
  const [submitted, setSubmitted] = useS3State(stage !== "idle");

  useS3Effect(() => {
    if (!autoPlay || !submitted) return;
    const sequence = ["fetching", "transcribing", "paraphrasing", "done"];
    let i = sequence.indexOf(phase);
    if (i === -1) i = 0;
    const timer = setInterval(() => {
      i++;
      if (i < sequence.length) setPhase(sequence[i]);
      else clearInterval(timer);
    }, 2200);
    return () => clearInterval(timer);
  }, [submitted]);

  return (
    <AppShell active="kanban" breadcrumbs={["Kanban", "VOC-26-04532", <strong style={{ color: "var(--brand-text)" }}>Post-call · §12</strong>]} dense>
      {/* Mini case strip */}
      <div style={{
        padding: "12px 24px", background: "#fff", borderBottom: "1px solid var(--brand-border)",
        display: "flex", gap: 12, alignItems: "center",
      }}>
        <span style={{ width: 8, height: 8, borderRadius: 999, background: "var(--sla-amber)" }} />
        <span className="ty-mono" style={{ font: "600 13px var(--font-mono)" }}>VOC-26-04532</span>
        <span className="chip chip--orange">Behavioural</span>
        <span className="ty-caption">[ANANYA K] · BLR · 14m</span>
      </div>

      <div style={{ padding: "16px 24px", maxWidth: 1100, margin: "0 auto" }}>
        <div style={{ marginBottom: 16 }}><JourneyStepper activeId="call" /></div>

        <div className="card" style={{ padding: 24, borderLeft: "3px solid var(--brand-orange)" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 4 }}>
            <span className="ty-micro tnum" style={{ color: "var(--brand-text-disabled)" }}>§12</span>
            <h2 className="ty-h1" style={{ margin: 0, fontSize: 20 }}>Post customer call · attach recording</h2>
          </div>
          <div className="ty-caption" style={{ marginBottom: 20 }}>
            Customer call complete. Paste the TelephonyProvider S3 recording URL — backend fetches, transcribes, and paraphrases.
          </div>

          {/* Input */}
          <div className="field-label">TelephonyProvider S3 URL</div>
          <div style={{ position: "relative" }}>
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              disabled={submitted}
              style={{
                width: "100%", height: 44,
                padding: "0 110px 0 40px",
                border: "1px solid " + (submitted ? "var(--brand-green)" : "var(--brand-border)"),
                borderRadius: 10,
                background: submitted ? "var(--brand-green-15)" : "#fff",
                font: "500 13px/1 var(--font-mono)",
                color: "var(--brand-text)",
                opacity: submitted ? 0.85 : 1,
              }}
            />
            <Icon name="clipboard-paste" size={16} style={{ position: "absolute", left: 14, top: 14, color: "var(--brand-text-soft)" }} />
            {submitted ? (
              <span style={{
                position: "absolute", right: 12, top: 11, height: 22, padding: "0 8px",
                background: "var(--brand-green)", color: "#fff", borderRadius: 999,
                display: "flex", alignItems: "center", gap: 4,
                font: "700 10px/1 var(--font)", textTransform: "uppercase", letterSpacing: ".04em",
              }}>
                <Icon name="check" size={11} stroke={3} /> Valid
              </span>
            ) : (
              <span className="ty-caption tnum" style={{ position: "absolute", right: 14, top: 14, color: "var(--brand-text-soft)" }}>
                regex · *.mp3
              </span>
            )}
          </div>

          {/* Action */}
          <div style={{ marginTop: 14, display: "flex", gap: 8 }}>
            <button
              className="btn btn--primary"
              onClick={() => { setSubmitted(true); setPhase("fetching"); }}
              disabled={submitted}>
              <Icon name="send" size={14} /> Attach & transcribe
            </button>
            <button className="btn btn--ghost" disabled={!submitted || phase === "done"} onClick={() => { setSubmitted(false); setPhase("idle"); }}>
              Cancel
            </button>
          </div>

          {/* Pipeline */}
          {submitted && (
            <div style={{ marginTop: 24, padding: 16, background: "var(--brand-bg-softer)", borderRadius: 10, border: "1px solid var(--brand-border-soft)" }}>
              <div className="field-label" style={{ marginBottom: 12 }}>Pipeline</div>
              <PipelineStep
                icon="download"
                label="Fetching audio"
                detail="3m42s · 3.6 MB · ap-south-1"
                state={phaseFor(phase, "fetching")}
              />
              <PipelineStep
                icon="mic"
                label="Transcribing"
                detail="en-IN + kn-IN · speaker-diarised"
                state={phaseFor(phase, "transcribing")}
              />
              <PipelineStep
                icon="sparkles"
                label="Paraphrasing"
                detail="claude-sonnet-4.6 · 6-card synthesis"
                state={phaseFor(phase, "paraphrasing")}
                last
              />
            </div>
          )}

          {/* Result preview when done */}
          {phase === "done" && (
            <div style={{
              marginTop: 16, padding: 14,
              background: "var(--brand-green-15)", border: "1px solid var(--brand-green)",
              borderRadius: 10, display: "flex", gap: 12, alignItems: "flex-start",
            }}>
              <Icon name="check-circle" size={20} style={{ color: "var(--brand-green)" }} />
              <div style={{ flex: 1 }}>
                <div className="ty-micro" style={{ color: "var(--brand-green-deep)" }}>Pipeline complete</div>
                <div className="ty-body" style={{ marginTop: 4 }}>Transcript attached. §13 Investigation revealed below.</div>
              </div>
              <button className="btn btn--green btn--sm">Continue to §13 <Icon name="arrow-right" size={12} /></button>
            </div>
          )}
        </div>
      </div>
    </AppShell>
  );
}

function phaseFor(currentPhase, stepPhase) {
  const order = ["idle", "fetching", "transcribing", "paraphrasing", "done"];
  const cur = order.indexOf(currentPhase);
  const step = order.indexOf(stepPhase);
  if (cur > step) return "done";
  if (cur === step) return "running";
  return "pending";
}

function PipelineStep({ icon, label, detail, state, last }) {
  const isDone = state === "done";
  const isRun = state === "running";
  return (
    <div style={{ display: "flex", gap: 14, alignItems: "flex-start", paddingBottom: last ? 0 : 14, position: "relative" }}>
      {/* dot + connector */}
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", flexShrink: 0 }}>
        <div style={{
          width: 32, height: 32, borderRadius: 999,
          background: isDone ? "var(--brand-green)" : isRun ? "var(--brand-orange)" : "var(--brand-bg-soft)",
          color: isDone || isRun ? "#fff" : "var(--brand-text-soft)",
          display: "grid", placeItems: "center",
          border: `2px solid ${isDone ? "var(--brand-green-15)" : isRun ? "var(--brand-orange-15)" : "var(--brand-border)"}`,
          boxShadow: isRun ? "0 0 0 4px var(--brand-orange-15)" : "none",
          transition: "all .3s",
        }}>
          {isDone ? <Icon name="check" size={14} stroke={2.5} /> : <Icon name={icon} size={14} />}
        </div>
        {!last && <div style={{ width: 2, flex: 1, background: isDone ? "var(--brand-green)" : "var(--brand-border)", marginTop: 4, minHeight: 24 }} />}
      </div>

      <div style={{ flex: 1, paddingTop: 4 }}>
        <div className="hstack" style={{ gap: 8 }}>
          <div className="ty-h3" style={{ fontSize: 14, color: isRun ? "var(--brand-orange-deep)" : isDone ? "var(--brand-text)" : "var(--brand-text-soft)" }}>{label}</div>
          {isRun && (
            <span style={{
              display: "inline-flex", alignItems: "center", gap: 4,
              font: "600 10px/1 var(--font)", color: "var(--brand-orange)",
              letterSpacing: ".06em", textTransform: "uppercase",
            }}>
              <span style={{ width: 5, height: 5, borderRadius: 999, background: "var(--brand-orange)", animation: "pulse 1.4s ease-out infinite" }} />
              In progress
            </span>
          )}
          {isDone && <span className="chip chip--green" style={{ height: 18, fontSize: 9, padding: "0 6px" }}>Done</span>}
        </div>
        <div className="ty-caption" style={{ marginTop: 2 }}>{detail}</div>

        {/* Progress bar when running */}
        {isRun && (
          <div style={{ marginTop: 8, height: 4, background: "var(--brand-border-soft)", borderRadius: 999, overflow: "hidden" }}>
            <div style={{
              height: "100%", background: "linear-gradient(90deg, var(--brand-orange-50), var(--brand-orange))",
              borderRadius: 999, width: "40%",
              animation: "indet 1.6s ease-in-out infinite",
            }} />
          </div>
        )}
      </div>
    </div>
  );
}

window.S3Paste = S3Paste;
