// Browser QA only: inject before loading the local dev page. Never imported by the app.
// Synthetic identities and courses; all writes are rejected.
(() => {
  const json = (body, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
  const nativeFetch = window.fetch.bind(window)
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.origin)
    const path = url.pathname
    const api = /^\/(auth|v1|specialist-360|voc-complaints)\//.test(path)
    if (!api) return nativeFetch(input, init)
    if ((init?.method ?? 'GET') !== 'GET') return json({ detail: 'QA fixture rejects writes' }, 405)
    const mode = new URLSearchParams(location.search).get('training-state') ?? 'content'
    if (path === '/auth/whoami') return json({ authed: true, email: 'ui-fixture@example.invalid', tier: 'rbac_admin' })
    if (path === '/v1/people/shell/context') return json({ identity: { name: 'UI fixture', email: 'ui-fixture@example.invalid', role_label: 'Admin', tier: 'rbac_admin', specialist_id: 42 }, scope: { options: ['national', 'city', 'hubs'].map(value => ({ value, label: value === 'national' ? 'All cities' : value === 'city' ? 'My city' : 'My hubs', state: 3220, disabled_reason: null })), resolution: 'national', default: 'national', city: 'BLR' }, landing: { route: 'specialist', scope: 'national' }, no_scope_message: null })
    if (path === '/v1/people/shell/as-of') return json({ as_of: '2026-09-08T06:00:00Z', build_run_state: 3220, run_id: 'ui-fixture', degraded: false })
    if (path.endsWith('/42/record')) return json({ identity: { name: 'Synthetic UI learner', emp_id: 'QA42', specialist_id: 42, hub: 'QA hub', hub_id: 1, city: 'BLR', channel: 'B2C', tenure_months: 12, is_hmo: false, status: 'active' }, badges: [], sentence: { template_id: 'not_enough_data', slots: { name: 'Synthetic UI learner', enough_data: false, before_n: 0, after_n: 0 } }, viewer: { tier: 'rbac_admin', rank: 20, email: 'ui-fixture@example.invalid' }, as_of: '2026-09-08T06:00:00Z', is_provisional: false, blocked_on: [] })
    if (path === '/v1/TrainingAcademy/learner/QA42') {
      if (mode === 'error') return json({ detail: 'Synthetic service failure' }, 503)
      if (mode === 'unmatched') return json({ detail: 'Synthetic missing learner' }, 404)
      const course = { training_id: 'qa-course', training_name: 'Synthetic sample handling course', module_count: 2, ladder_level: 'completed', validity_state: 'Valid', validity_expires_at: '2027-01-01', assigned_at: '2026-08-01', completed_at: '2026-09-01', due_date: null, scores: [{ completed: true, module_type: 'video' }, { completed: true, module_type: 'video' }] }
      return json({ employee_code: 'QA42', specialist_id: 42, last_synced_at: '2026-09-08T06:00:00Z', enrollments_completed: mode === 'empty' ? [] : [course], enrollments_in_progress: [], enrollments_not_started: [] })
    }
    if (/\/42\/(interventions|trainer-requests)$/.test(path)) return json({ rows: [], floor: 100 })
    if (path.endsWith('/42/training-record')) return json({ course_states: [], attempts: [] })
    return json({ detail: 'Unprovided endpoint in UI fixture' }, 503)
  }
})()
