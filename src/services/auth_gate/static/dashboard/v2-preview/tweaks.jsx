/* global React, TweaksPanel, useTweaks, TweakSection, TweakRadio, TweakToggle */
const { useEffect: useTwEffect } = React;

const DEFAULTS = /*EDITMODE-BEGIN*/{
  "tier": "agent",
  "journey": "pre-call"
}/*EDITMODE-END*/;

function CTTweaks() {
  const [t, setTweak] = useTweaks(DEFAULTS);

  // Broadcast tweaks so screens that listen can re-render
  useTwEffect(() => {
    window.__vocTweaks = t;
    window.dispatchEvent(new CustomEvent("voc:tweak", { detail: t }));
  }, [t]);

  return (
    <TweaksPanel title="Tweaks · VoC CT v2">
      <TweakSection label="Viewer tier" />
      <TweakRadio
        label="Tier"
        value={t.tier}
        options={["agent", "viewer"]}
        onChange={(v) => setTweak("tier", v)}
      />
      <div style={{ font: "400 11px/1.45 var(--font, sans-serif)", color: "#6E6E6E", marginTop: 2, marginBottom: 8 }}>
        Affects S1 kanban + S2 case page. Viewer masks PII and disables claim/CTA.
      </div>

      <TweakSection label="Case journey stage" />
      <TweakRadio
        label="Active step"
        value={t.journey}
        options={["new", "pre-call", "call", "investigate", "resolve"]}
        onChange={(v) => setTweak("journey", v)}
      />
      <div style={{ font: "400 11px/1.45 var(--font, sans-serif)", color: "#6E6E6E", marginTop: 2 }}>
        Drives the S2 stepper so you can see the journey advance.
      </div>

      <div style={{
        marginTop: 14, padding: "10px 12px",
        background: "rgba(247,148,29,.08)", border: "1px solid rgba(247,148,29,.25)",
        borderRadius: 8, font: "400 11px/1.5 var(--font, sans-serif)", color: "#333",
      }}>
        <strong style={{ fontWeight: 600 }}>Try:</strong> drag kanban cards between lanes · S3 paste pipeline auto-runs · pencil-edit any S4 LLM card.
      </div>
    </TweaksPanel>
  );
}

window.CTTweaks = CTTweaks;
