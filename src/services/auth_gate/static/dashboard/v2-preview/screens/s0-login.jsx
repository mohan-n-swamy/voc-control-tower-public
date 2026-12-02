/* global React, Icon */

function S0Login() {
  return (
    <div style={{
      width: "100%", height: "100%", position: "relative", overflow: "hidden",
      background: "#0B0D10", color: "#E8ECF1",
      fontFamily: "var(--font)",
    }}>
      {/* Hero painting */}
      <img
        src="assets/lighthouse.png"
        alt=""
        style={{
          position: "absolute", inset: 0,
          width: "100%", height: "100%",
          objectFit: "cover",
          opacity: 0.95,
        }}
      />

      {/* Atmospheric overlay — soft vignette only, no aggressive gradient */}
      <div style={{
        position: "absolute", inset: 0,
        background: `
          radial-gradient(circle at 30% 38%, rgba(247,148,29,.10) 0%, transparent 45%),
          linear-gradient(180deg, rgba(11,13,16,0) 40%, rgba(11,13,16,.55) 100%)
        `,
      }} />

      {/* Top brand bar — single line, very quiet */}
      <header style={{
        position: "absolute", top: 0, left: 0, right: 0,
        padding: "28px 40px",
        display: "flex", alignItems: "center", justifyContent: "space-between",
        zIndex: 4,
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <img src="assets/emblem-brand.png" alt="NorthstarOps" style={{ width: 30, height: 30, display: "block" }} />
          <div style={{ font: "600 13px/1 var(--font)", color: "#E8ECF1", letterSpacing: ".01em" }}>
            VoC Control Tower
          </div>
        </div>
        <div style={{
          font: "500 11px/1 var(--font-mono)", color: "#6E7682",
          letterSpacing: ".04em",
        }}>
          ops.example.org
        </div>
      </header>

      {/* Centred sign-in — minimal */}
      <div style={{
        position: "absolute", inset: 0,
        display: "grid", placeItems: "center",
        padding: 40, zIndex: 4,
      }}>
        <div style={{
          display: "flex", flexDirection: "column", alignItems: "center", gap: 36,
          maxWidth: 520, textAlign: "center",
        }}>
          <h1 style={{
            font: "600 52px/1.05 var(--font)",
            letterSpacing: "-0.025em",
            margin: 0, color: "#fff",
          }}>
            Voice of customer.<br />
            <span style={{ color: "#F7941D", fontWeight: 700 }}>Heard.</span>
          </h1>

          {/* Quiet glass sign-in button */}
          <button style={{
            display: "inline-flex", alignItems: "center", gap: 12,
            height: 48, padding: "0 22px",
            borderRadius: 999,
            background: "rgba(20,24,29,.6)",
            border: "1px solid rgba(255,255,255,.14)",
            color: "#E8ECF1",
            font: "500 14px/1 var(--font)",
            cursor: "pointer",
            backdropFilter: "blur(12px)",
            transition: "background .2s, border-color .2s",
          }}
            onMouseEnter={(e) => { e.currentTarget.style.background = "rgba(20,24,29,.78)"; e.currentTarget.style.borderColor = "rgba(255,255,255,.22)"; }}
            onMouseLeave={(e) => { e.currentTarget.style.background = "rgba(20,24,29,.6)"; e.currentTarget.style.borderColor = "rgba(255,255,255,.14)"; }}
          >
            <svg width="16" height="16" viewBox="0 0 48 48">
              <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9 3.5l6.7-6.7C35.5 2.2 30.1 0 24 0 14.6 0 6.5 5.4 2.6 13.2l7.8 6c1.8-5.4 6.9-9.7 13.6-9.7z"/>
              <path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.2-.4-4.7H24v9h12.7c-.6 3-2.3 5.5-4.9 7.2l7.7 6c4.5-4.2 7-10.3 7-17.5z"/>
              <path fill="#FBBC05" d="M10.4 28.7c-.5-1.4-.8-2.9-.8-4.7s.3-3.3.8-4.7l-7.8-6C.9 16.7 0 20.3 0 24s.9 7.3 2.6 10.7l7.8-6z"/>
              <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.7-6c-2.1 1.4-4.8 2.3-8.2 2.3-6.7 0-12.3-4.3-14.1-10.1l-7.8 6C6.5 42.6 14.6 48 24 48z"/>
            </svg>
            Continue with Google
          </button>
        </div>
      </div>

      {/* Footer — single line, build id only */}
      <div style={{
        position: "absolute", left: 40, bottom: 24,
        font: "500 10px/1 var(--font-mono)",
        color: "#5C6470", letterSpacing: ".04em",
        zIndex: 5,
      }}>
        v1.0.0 · 2b42027
      </div>

      <div style={{
        position: "absolute", right: 40, bottom: 24,
        font: "500 10px/1 var(--font-mono)",
        color: "#5C6470", letterSpacing: ".04em",
        zIndex: 5,
        display: "flex", gap: 6, alignItems: "center",
      }}>
        <span style={{ width: 5, height: 5, borderRadius: 999, background: "#17A578", boxShadow: "0 0 6px rgba(23,165,120,.7)" }} />
        all systems operational
      </div>
    </div>
  );
}

window.S0Login = S0Login;
