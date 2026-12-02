import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

// Dev-only stub for the /auth/* surface that prod's auth_gate provides.
// In prod, nginx auth_request gates every /dashboard/* + /v1/* request and
// auth_gate serves /auth/whoami + /auth/login + /auth/logout. In dev (vite),
// there is no auth_gate — without this stub, the React app calls /auth/whoami,
// gets a 404 from vite, treats it as auth-expired, and redirects back to
// /auth/login which is also 404 → infinite loop / base-URL hint page.
//
// This stub returns a fake whoami so the dev screens render. Any other /auth/*
// path returns 204 so the app moves on (logout becomes a no-op locally).
function devAuthStub(): Plugin {
  return {
    name: 'voc-ct-dev-auth-stub',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = req.url || ''
        if (!url.startsWith('/auth/')) return next()
        if (url.startsWith('/auth/whoami')) {
          res.setHeader('Content-Type', 'application/json')
          res.statusCode = 200
          res.end(JSON.stringify({ email: 'dev.local@ops.example.org', tier: 'voc_agent' }))
          return
        }
        if (url.startsWith('/auth/login')) {
          // After AppShell sign-out, the app navigates to /auth/login. In dev
          // there's no real login page — bounce straight back to the dashboard
          // so the user lands on a rendered surface, not a blank 204 page.
          res.statusCode = 302
          res.setHeader('Location', '/dashboard/v2/')
          res.end()
          return
        }
        // logout / anything else — short-circuit so the app doesn't loop.
        res.statusCode = 204
        res.end()
      })
    },
  }
}

export default defineConfig({
  plugins: [react(), devAuthStub()],
  base: '/dashboard/v2/',
  build: {
    outDir: path.resolve(__dirname, '../src/services/auth_gate/static/dashboard/v2'),
    emptyOutDir: true,
  },
  // Dev-only: proxy browser /voc-complaints/* and /specialist-360/* to local services.
  // In prod, nginx handles routing + injects X-Internal-Key server-side.
  // Dev: if VOC_CT_INTERNAL_API_KEY is set in the shell, the proxy injects it
  // on every forwarded request — matching nginx behavior in prod. Pair with
  // an SSH tunnel forwarding localhost:8006/8019 to the VPS container ports.
  server: {
    proxy: {
      '/voc-complaints': {
        target: 'http://localhost:8019',
        rewrite: (p) => p.replace(/^\/voc-complaints/, ''),
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            const k = process.env.VOC_CT_INTERNAL_API_KEY
            if (k) proxyReq.setHeader('X-Internal-Key', k)
          })
        },
      },
      '/specialist-360': {
        target: 'http://localhost:8006',
        rewrite: (p) => p.replace(/^\/specialist-360/, ''),
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            const k = process.env.VOC_CT_INTERNAL_API_KEY
            if (k) proxyReq.setHeader('X-Internal-Key', k)
          })
        },
      },
      // People API (V2 shell context/as-of + phonebook) — same-origin /v1/people
      // in prod (nginx → people-api on 8025, no path rewrite). Dev: tunnel
      // localhost:8025 to the VPS. (GLM review LOW: was missing, so `vite dev`
      // sent /v1/people/* to the SPA fallback → fake auth-expired banner.)
      '/v1/people': {
        target: 'http://localhost:8025',
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            const k = process.env.VOC_CT_INTERNAL_API_KEY
            if (k) proxyReq.setHeader('X-Internal-Key', k)
          })
        },
      },
      // TrainingAcademy analytics — same-origin /v1/TrainingAcademy in prod (nginx → academy_api
      // on 8024, no path rewrite). Dev: tunnel localhost:8024 to the VPS.
      '/v1/TrainingAcademy': {
        target: 'http://localhost:8024',
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            const k = process.env.VOC_CT_INTERNAL_API_KEY
            if (k) proxyReq.setHeader('X-Internal-Key', k)
          })
        },
      },
    },
  },
})
