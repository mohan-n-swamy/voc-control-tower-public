import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles/tokens.css'
import './index.css'
import App from './App.tsx'

// Top-level auth-expired guard. apiFetch fires this when nginx auth_request
// returns 302 to /auth/login (session expired / cookie missing). Without this
// guard, screens would silently fall back to fixtures forever. With it, the
// user is bounced to the sign-in page with a `next=` that returns them home.
//
// Debounce: many in-flight requests can fire the event simultaneously; we
// only act once per page lifetime.
if (typeof window !== 'undefined') {
  let handled = false
  window.addEventListener('voc-ct-auth-expired', () => {
    if (handled) return
    handled = true
    const next = window.location.pathname + window.location.search + window.location.hash
    // Brief visual cue before the redirect — most users won't see it because
    // the redirect fires immediately, but if the auth-gate is slow to respond
    // they see "Session expired — signing in again..." instead of a blank page.
    try {
      const banner = document.createElement('div')
      banner.setAttribute('role', 'alert')
      banner.style.cssText =
        'position:fixed;top:0;left:0;right:0;background:#fff7ed;border-bottom:1px solid #fed7aa;' +
        'color:#9a3412;padding:12px 16px;font-family:system-ui,-apple-system,sans-serif;' +
        'font-size:14px;text-align:center;z-index:99999;'
      banner.textContent = 'Session expired — signing in again...'
      document.body.appendChild(banner)
    } catch {
      /* no DOM yet — silently redirect */
    }
    // Defer redirect one tick so the banner can paint.
    setTimeout(() => {
      window.location.href = '/auth/login?next=' + encodeURIComponent(next)
    }, 250)
  })
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
