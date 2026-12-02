import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { AppShell } from '../components/AppShell'
import { Icon } from '../components/Icon'
import { useTier } from '../lib/tier'
import './QualitySignal.css'

type Issue = {
  id: string
  month: string
  week: string
  title: string
  kicker: string
  href?: string
}

const FALLBACK_ISSUES: Issue[] = [
  {
    id: '2026-06-29',
    month: 'July 2026',
    week: 'Jun 29 - Jul 5',
    title: 'NSO Quality Signal - Issue 26',
    kicker: 'Current weekly quality newsletter',
    href: 'newsletters/NSO-Quality-Signal-2026-06-29.html',
  },
  {
    id: '2026-06-22',
    month: 'June 2026',
    week: 'Jun 22 - Jun 28',
    title: 'NSO Quality Signal - Issue 25',
    kicker: 'Old edition',
    href: 'newsletters/NSO-Quality-Signal-2026-06-22.html',
  },
  {
    id: '2026-06-15',
    month: 'June 2026',
    week: 'Jun 15 - Jun 21',
    title: 'Quality Signal archive slot',
    kicker: 'Add published HTML to enable',
  },
]

function groupByMonth(issues: Issue[]): Array<[string, Issue[]]> {
  const groups = new Map<string, Issue[]>()
  issues.forEach(issue => {
    groups.set(issue.month, [...(groups.get(issue.month) ?? []), issue])
  })
  return Array.from(groups.entries())
}

export function QualitySignal() {
  const base = import.meta.env.BASE_URL
  const { canMutate } = useTier()
  const [issues, setIssues] = useState<Issue[]>(FALLBACK_ISSUES)
  const [selectedId, setSelectedId] = useState(FALLBACK_ISSUES[0].id)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const selected = issues.find(issue => issue.id === selectedId) ?? issues[0]
  const groups = useMemo(() => groupByMonth(issues.slice(0, 3)), [issues])
  const src = selected.href ? `${base}${selected.href}` : null

  useEffect(() => {
    let cancelled = false
    fetch('/admin/quality-signal/manifest', { credentials: 'same-origin' })
      .then(res => res.ok ? res.json() : Promise.reject(new Error(`Manifest ${res.status}`)))
      .then((data: { issues?: Issue[] }) => {
        if (cancelled || !Array.isArray(data.issues) || data.issues.length === 0) return
        setIssues(data.issues)
        setSelectedId(data.issues[0].id)
      })
      .catch(() => {
        if (!cancelled) setIssues(FALLBACK_ISSUES)
      })
    return () => { cancelled = true }
  }, [])

  async function handleUpload(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    // capture before any await — React nulls e.currentTarget after the
    // synchronous dispatch, so touching it post-fetch throws
    // "Cannot read properties of null (reading 'reset')" on a SUCCESSFUL upload
    const formEl = e.currentTarget
    setUploading(true)
    setUploadError(null)
    try {
      const form = new FormData(formEl)
      const res = await fetch('/admin/quality-signal/upload', {
        method: 'POST',
        credentials: 'same-origin',
        body: form,
      })
      if (!res.ok) {
        let detail = `Upload failed (${res.status})`
        try {
          const body = await res.json()
          if (body?.detail) detail = String(body.detail)
        } catch {
          // ignore non-JSON errors
        }
        throw new Error(detail)
      }
      const issue = await res.json() as Issue
      setIssues(prev => [issue, ...prev.filter(i => i.id !== issue.id)])
      setSelectedId(issue.id)
      formEl.reset()
    } catch (err) {
      setUploadError((err as Error).message)
    } finally {
      setUploading(false)
    }
  }

  return (
    <AppShell active="quality-signal" dense={false}>
      <main className="quality-signal">
        <header className="quality-signal__header">
          <div>
            <div className="ty-micro quality-signal__eyebrow">NSO Quality Signal</div>
            <h1 className="ty-h1">Weekly quality newsletter archive</h1>
            <p className="ty-body">
              Current issue first, recent weeks on the left, older issues under archive as the back-catalog grows.
            </p>
          </div>
          {src && (
            <a className="btn btn--ghost quality-signal__open" href={src} target="_blank" rel="noreferrer">
              <Icon name="arrow-up-right" size={15} />
              Open issue
            </a>
          )}
        </header>

        <div className="quality-signal__layout">
          <aside className="card quality-signal__side">
            {canMutate && (
              <form onSubmit={handleUpload} className="quality-signal__upload">
                <div className="ty-micro">Upload next edition</div>
                <input name="issue_id" type="date" required aria-label="Issue start date" />
                <input name="month" required placeholder="July 2026" aria-label="Issue month" />
                <input name="week" required placeholder="Jul 6 - Jul 12" aria-label="Issue week" />
                <input name="title" required placeholder="NSO Quality Signal - Issue 27" aria-label="Issue title" />
                <input name="kicker" placeholder="Current weekly quality newsletter" aria-label="Issue note" />
                <input name="file" type="file" accept=".html,text/html" required aria-label="Newsletter HTML file" />
                <button className="btn btn--primary" type="submit" disabled={uploading}>
                  {uploading ? 'Uploading...' : 'Upload HTML'}
                </button>
                {uploadError && <div className="ty-caption quality-signal__error">{uploadError}</div>}
              </form>
            )}

            <div className="ty-micro quality-signal__nav-title">Last 3 newsletters</div>
            <div className="quality-signal__months">
              {groups.map(([month, monthIssues]) => (
                <section key={month} className="quality-signal__month">
                  <div className="ty-caption quality-signal__month-title">{month}</div>
                  <div className="quality-signal__weeks">
                    {monthIssues.map(issue => {
                      const active = issue.id === selected.id
                      return (
                        <button
                          key={issue.id}
                          type="button"
                          className={`quality-signal__week${active ? ' is-active' : ''}`}
                          onClick={() => setSelectedId(issue.id)}
                        >
                          <span>{issue.week}</span>
                          <small>{issue.kicker}</small>
                        </button>
                      )
                    })}
                  </div>
                </section>
              ))}
            </div>

            <div className="quality-signal__archive">
              <button type="button" className="quality-signal__archive-button">
                <span>Archive</span>
                <small>Coming soon</small>
              </button>
            </div>
          </aside>

          <section className="card quality-signal__reader">
            <div className="quality-signal__reader-head">
              <Icon name="newspaper" size={18} />
              <div>
                <div className="quality-signal__reader-title">{selected.title}</div>
                <div className="ty-caption">{selected.month} / {selected.week}</div>
              </div>
            </div>
            {src ? (
              <iframe title={selected.title} src={src} className="quality-signal__frame" />
            ) : (
              <div className="quality-signal__empty">
                <div>
                  <div className="ty-h2">Issue not loaded yet</div>
                  <p className="ty-body">
                    Add the published HTML under <code>frontend/public/newsletters/</code> and set its href in QualitySignal.tsx.
                  </p>
                </div>
              </div>
            )}
          </section>
        </div>
      </main>
    </AppShell>
  )
}
