import { clearAcademyMemos } from '../../lib/academy-api'
// CourseConfig.tsx — TrainingAcademy §4.6 "Course config", admin only.
//
// PORT-SPEC §4.6; mock markup FINAL.html L1096-1170, config model L1766-1793.
// Two tabs (policy · blocks), a configured-progress meter with its three-state
// legend, and a policy table whose rows carry a draft model: edit a row and it
// goes "Unsaved edit" until saved, with per-row save/undo and a Save-all.
//
// Courses are authored in Mple; this screen only supplies POLICY. There is no
// create-course form anywhere, by design.
//
// WIRING
//   GET  /course-config/              → courses[] + role_options + tier_options
//                                       + dept_options (live roster, not an enum)
//   GET  /course-config/unconfigured  → courses Mple assigns with NO policy row
//   POST /course-config/              → attach a policy to one of those
//   PUT  /course-config/{course_name} → edit an existing policy
//   GET  /course-blocks               → blocks incl. inactive + ordered members
//   POST /course-blocks               → create a block (409 duplicate name)
//   PATCH /course-blocks/{id}         → rename / retier / deactivate (no DELETE)
//   PUT  /course-blocks/{id}/members  → replace full membership, list order = position
//
// The unconfigured list is load-bearing, not a nicety: a course with no policy
// row has no completion window, so the compliance report shows 0% overdue for
// every learner on it however long they stay pending — an unlabelled 0% on a
// card that names managers. An empty list is the healthy state.
//
// Wire types, URL builders, exposure ranking and policy validation all live in
// ./courseIntake — this screen imports them rather than restating them. They
// were duplicated here until 2026-07-28, which is exactly how the two copies
// drift apart.
//
// ADMIN: enforced server-side. Every course-config route 403s a non-admin, and
// the rail only offers this screen when useTier() reports isAdmin (which is
// rbac_admin, NOT canMutate — canMutate is true for voc_agent too, and the
// config API rejects them). A hardcoded client-side email allowlist lived here
// until 2026-07-28; it was a second source of truth that could only drift, and
// it would silently lock out a newly-granted admin. Removed: the 403 is the gate,
// and it renders as "Admin access required".

import { apiFetch, apiPost, apiPut, apiPatch, API_REQUEST_TIMEOUT_MS } from '../../api/client'
import { useEffect, useMemo, useRef, useState } from 'react'
import { AcademyShell, GKLoading } from './academyKit'
import { SearchSelect } from './SearchSelect'
import { CopyExportButtons } from '../../components/CopyExportButtons'
import { SummaryBullets } from '../../components/SummaryBullets'
import { useSyncFreshness } from '../../lib/useSyncFreshness'
import { fmtISTDate } from '../../lib/time'
import FreshnessLabel from '../../components/FreshnessLabel'
import './academy-design.css'
import {
  COURSE_TIERS,
  createCoursePolicyUrl,
  daysUnmeasured,
  learnersAffected,
  rankByExposure,
  seedPolicy,
  unconfiguredCoursesUrl,
  validatePolicy,
  type CourseTier,
  type CreateCoursePolicyRequest,
  type UnconfiguredCourseRow,
  type UnconfiguredCoursesResponse,
} from './courseIntake'

interface CoursePolicyRow {
  course_name: string
  completion_window_days: number
  validity_months: number | null
  tier: CourseTier
  dept_mandatory: string[]
  role_mandatory: string[]
  last_edited_by: string
  last_edited_at: string
}

interface ListCourseConfigResponse {
  courses: CoursePolicyRow[]
  role_options: string[]
  tier_options: string[]
  dept_options: string[]
}

interface BlockMemberRow {
  course_name: string
  position: number
}

interface CourseBlockRow {
  block_id: string
  block_name: string
  description: string | null
  audience: string
  tier: string
  active: boolean
  created_by: string
  created_at: string
  last_edited_by: string
  last_edited_at: string
  members: BlockMemberRow[]
}

interface ListCourseBlocksResponse {
  blocks: CourseBlockRow[]
  audience_options: string[]
  tier_options: string[]
}

/** The editable half of a block — what the selected-block editor holds. */
interface BlockDraft {
  block_name: string
  description: string
  audience: string
  tier: string
}

const BLOCK_AUDIENCES = ['At-home', 'ServiceHub', 'Both']

function blockDraftOf(b: CourseBlockRow): BlockDraft {
  return {
    block_name: b.block_name,
    description: b.description ?? '',
    audience: b.audience,
    tier: b.tier,
  }
}

/** The editable half of a policy row — what a draft holds. */
type PolicyDraft = Pick<
  CoursePolicyRow,
  'completion_window_days' | 'validity_months' | 'tier' | 'dept_mandatory' | 'role_mandatory'
>

function draftOf(p: CoursePolicyRow): PolicyDraft {
  return {
    completion_window_days: p.completion_window_days,
    validity_months: p.validity_months,
    tier: p.tier,
    dept_mandatory: [...p.dept_mandatory],
    role_mandatory: [...p.role_mandatory],
  }
}

/** Mock `cfgDirty(i)`: a draft is dirty when it differs from the saved row. */
function isDirty(saved: CoursePolicyRow, draft: PolicyDraft | undefined): boolean {
  if (!draft) return false
  return JSON.stringify(draftOf(saved)) !== JSON.stringify(draft)
}

/** Chip multi-select. A course can be mandatory for several departments/roles. */
export function ChipSet({
  options,
  selected,
  onToggle,
  emptyNote,
  label,
}: {
  options: string[]
  selected: string[]
  onToggle: (value: string) => void
  emptyNote: string
  label: string
}): JSX.Element {
  const unknown = selected.filter((value) => !options.includes(value))
  if (options.length === 0 && unknown.length === 0) {
    return <span className="cfgnote">{emptyNote}</span>
  }
  return (
    <div className="filters" role="group" aria-label={label}>
      {unknown.length > 0 && <span className="cfgnote" role="alert">Configuration correction needed: unrecognized saved selection {unknown.join(", ")}. Remove or replace before saving.</span>}
      {[...options, ...unknown].map((opt) => {
        const on = selected.includes(opt)
        return (
          <button
            key={opt}
            type="button"
            className={`chip${on ? ' on' : ''}`}
            aria-pressed={on}
            onClick={() => onToggle(opt)}
            title={on ? `Mandatory for ${opt} — click to remove` : `Make mandatory for ${opt}`}
          >
            {opt}
          </button>
        )
      })}
    </div>
  )
}

/** One unconfigured course with an inline policy form.
 *
 * The course name is rendered, never typed: it comes from the row, so a typo
 * cannot reach the API. The seeded window and validity are labelled as
 * placeholders until saved — those exact values are what the unconfigured state
 * exists to flag, so they must not look like settled policy.
 */
function IntakeRow({
  course,
  deptOptions,
  roleOptions,
  onAttach,
}: {
  course: UnconfiguredCourseRow
  deptOptions: string[]
  roleOptions: string[]
  onAttach: (policy: CreateCoursePolicyRequest) => Promise<void>
}): JSX.Element {
  const [open, setOpen] = useState(false)
  const [policy, setPolicy] = useState<CreateCoursePolicyRequest>(() => seedPolicy(course.course_name))
  const [saving, setSaving] = useState(false)
  const [problems, setProblems] = useState<string[]>([])

  const days = daysUnmeasured(course)
  const validation = validatePolicy(policy)

  const save = async (): Promise<void> => {
    const check = validatePolicy(policy)
    if (!check.ok) {
      setProblems(check.problems)
      return
    }
    setProblems([])
    setSaving(true)
    try {
      await onAttach(policy)
    } catch (err) {
      setProblems([`Could not save policy: ${String(err)}`])
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="tmc" style={{ ['--c' as string]: '#F7941D', marginBottom: 8 }}>
      <b>{course.course_name}</b>
      <u className="num">
        {course.learner_count} {course.learner_count === 1 ? 'learner' : 'learners'} assigned ·{' '}
        {days === null
          ? 'first assignment date unknown'
          : `unmeasured for ${days} ${days === 1 ? 'day' : 'days'}`}
      </u>
      {!open ? (
        <button type="button" className="btn" onClick={() => setOpen(true)} style={{ marginTop: 6 }}>
          Set a policy
        </button>
      ) : (
        <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div className="cfgbar">
            <div className="fld">
              <label htmlFor={`win-${course.course_name}`}>Completion window</label>
              <div className="ctl">
                <input
                  id={`win-${course.course_name}`}
                  className="num2"
                  type="number"
                  min={1}
                  max={365}
                  value={policy.completion_window_days}
                  onChange={(e) => setPolicy({ ...policy, completion_window_days: Number(e.target.value) })}
                />
                <span className="unit">days from assignment</span>
              </div>
            </div>
            <div className="fld">
              <label htmlFor={`val-${course.course_name}`}>Recertify after</label>
              <div className="ctl">
                <input
                  id={`val-${course.course_name}`}
                  className="num2"
                  type="number"
                  min={1}
                  max={120}
                  value={policy.validity_months ?? ''}
                  placeholder="—"
                  onChange={(e) =>
                    setPolicy({
                      ...policy,
                      validity_months: e.target.value === '' ? null : Number(e.target.value),
                    })
                  }
                />
                <span className="unit">months, blank = permanent</span>
              </div>
            </div>
            <div className="fld">
              <label htmlFor={`tier-${course.course_name}`}>Tier</label>
              <select
                id={`tier-${course.course_name}`}
                value={policy.tier}
                onChange={(e) => setPolicy({ ...policy, tier: e.target.value as CourseTier })}
              >
                {COURSE_TIERS.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </div>
          </div>

          <div className="fld">
            <label>Mandatory for these departments</label>
            <ChipSet
              label="Departments this course is mandatory for"
              options={deptOptions}
              selected={policy.dept_mandatory}
              emptyNote="No departments supplied by the API."
              onToggle={(dept) =>
                setPolicy({
                  ...policy,
                  dept_mandatory: policy.dept_mandatory.includes(dept)
                    ? policy.dept_mandatory.filter((d) => d !== dept)
                    : [...policy.dept_mandatory, dept],
                })
              }
            />
          </div>

          <div className="fld">
            <label>Mandatory for these roles</label>
            <ChipSet
              label="Roles this course is mandatory for"
              options={roleOptions}
              selected={policy.role_mandatory}
              emptyNote="No roles supplied by the API."
              onToggle={(role) =>
                setPolicy({
                  ...policy,
                  role_mandatory: policy.role_mandatory.includes(role)
                    ? policy.role_mandatory.filter((r) => r !== role)
                    : [...policy.role_mandatory, role],
                })
              }
            />
          </div>

          {problems.length > 0 && (
            <div className="cfgnote" role="alert">
              <span>⚠</span>
              <span>{problems.join(' ')}</span>
            </div>
          )}

          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn" onClick={save} disabled={saving || !validation.ok}>
              {saving ? 'Saving…' : 'Save policy'}
            </button>
            <button type="button" className="btn" onClick={() => setOpen(false)} disabled={saving}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

export const CourseConfigScreen = (): JSX.Element => {
  const [tab, setTab] = useState<'policy' | 'blocks'>('policy')
  const [policies, setPolicies] = useState<CoursePolicyRow[]>([])
  const [unconfigured, setUnconfigured] = useState<UnconfiguredCourseRow[]>([])
  const [deptOptions, setDeptOptions] = useState<string[]>([])
  const [roleOptions, setRoleOptions] = useState<string[]>([])
  const [drafts, setDrafts] = useState<Record<string, PolicyDraft>>({})
  const [savingAll, setSavingAll] = useState(false)
  const [query, setQuery] = useState('')
  const [tierFilter, setTierFilter] = useState('')
  const [stateFilter, setStateFilter] = useState('')
  const [blockQuery, setBlockQuery] = useState('')
  const [blockTier, setBlockTier] = useState('')
  const [blockDept, setBlockDept] = useState('')
  const [blocks, setBlocks] = useState<CourseBlockRow[]>([])
  const [audienceOptions, setAudienceOptions] = useState<string[]>(BLOCK_AUDIENCES)
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(null)
  const [blockDraft, setBlockDraft] = useState<BlockDraft | null>(null)
  const [newBlock, setNewBlock] = useState<BlockDraft>({
    block_name: '', description: '', audience: 'Both', tier: 'Specialised',
  })
  const [blockBusy, setBlockBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const { lastSyncedAt, nextSyncEta, partial } = useSyncFreshness()
  // Golden rule 7 — both PNG and CSV on every screen. This screen had no export
  // at all; a live check caught it, no test asserted it.
  const pngTarget = useRef<HTMLDivElement>(null)
  const blocksTableRef = useRef<HTMLDivElement>(null)
  const membersTableRef = useRef<HTMLDivElement>(null)
  const addTableRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const fetchConfig = async (): Promise<void> => {
      try {
        setLoading(true)
        const data = await apiFetch<ListCourseConfigResponse>('/v1/TrainingAcademy/course-config/', AbortSignal.timeout(API_REQUEST_TIMEOUT_MS))
        setPolicies(data.courses)
        setDeptOptions(data.dept_options ?? [])
        setRoleOptions(data.role_options ?? [])

        // Never silently swallow this: an empty unconfigured list and a failed
        // fetch look identical on screen, and the failure mode is a course going
        // unmeasured without anyone noticing.
        const undata = await apiFetch<UnconfiguredCoursesResponse>(unconfiguredCoursesUrl(), AbortSignal.timeout(API_REQUEST_TIMEOUT_MS))
        setUnconfigured(undata.courses ?? [])
        const blkdata = await apiFetch<ListCourseBlocksResponse>('/v1/TrainingAcademy/course-blocks', AbortSignal.timeout(API_REQUEST_TIMEOUT_MS))
        setBlocks(blkdata.blocks ?? [])
        if (blkdata.audience_options?.length) setAudienceOptions(blkdata.audience_options)
      } catch (err) {
        setError(String(err))
      } finally {
        setLoading(false)
      }
    }
    void fetchConfig()
  }, [])

  const attachPolicy = async (policy: CreateCoursePolicyRequest): Promise<void> => {
    const created = await apiPost<CreateCoursePolicyRequest, CoursePolicyRow>(createCoursePolicyUrl(), policy, { timeoutMs: API_REQUEST_TIMEOUT_MS })
    clearAcademyMemos()
    // The row graduates: out of the intake list, into the policy table.
    setPolicies((prev) => [...prev, created].sort((a, b) => a.course_name.localeCompare(b.course_name)))
    setUnconfigured((prev) => prev.filter((c) => c.course_name !== policy.course_name))
    setError(null)
  }

  const saveRow = async (courseName: string): Promise<boolean> => {
    const draft = drafts[courseName]
    if (!draft) return true
    try {
      const updated = await apiPut<PolicyDraft, CoursePolicyRow>(`/v1/TrainingAcademy/course-config/${encodeURIComponent(courseName)}`, draft, { timeoutMs: API_REQUEST_TIMEOUT_MS })
      clearAcademyMemos()
      setPolicies((prev) => prev.map((p) => (p.course_name === courseName ? updated : p)))
      setDrafts((prev) => {
        const next = { ...prev }
        delete next[courseName]
        return next
      })
      return true
    } catch (err) {
      setError(`Could not save ${courseName}: ${String(err)}. Saved rows are retained; remaining edits are still available to retry.`)
      return false
    }
  }

  const dirtyRows = useMemo(
    () => policies.filter((p) => isDirty(p, drafts[p.course_name])),
    [policies, drafts],
  )

  const saveAll = async (): Promise<void> => {
    setSavingAll(true)
    setError(null)
    try {
      for (const row of dirtyRows) {
        const ok = await saveRow(row.course_name)
        if (!ok) break
      }
    } catch (err) {
      setError(`Save stopped: ${String(err)}. Saved rows are retained; remaining edits are still available to retry.`)
    } finally {
      setSavingAll(false)
    }
  }

  const patchDraft = (p: CoursePolicyRow, patch: Partial<PolicyDraft>): void => {
    setDrafts((prev) => ({
      ...prev,
      [p.course_name]: { ...(prev[p.course_name] ?? draftOf(p)), ...patch },
    }))
  }

  const undoRow = (courseName: string): void => {
    setDrafts((prev) => {
      const next = { ...prev }
      delete next[courseName]
      return next
    })
  }

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return policies.filter((p) => {
      if (q && !p.course_name.toLowerCase().includes(q)) return false
      if (tierFilter && p.tier !== tierFilter) return false
      // State filter reads the SAME predicate the row pill renders, so the
      // filter and the badge can never disagree about what "unsaved" means.
      if (stateFilter === 'drft' && !isDirty(p, drafts[p.course_name])) return false
      if (stateFilter === 'set' && isDirty(p, drafts[p.course_name])) return false
      return true
    })
  }, [policies, query, tierFilter, stateFilter, drafts])

  const selectedBlock = useMemo(
    () => blocks.find((b) => b.block_id === selectedBlockId) ?? null,
    [blocks, selectedBlockId],
  )

  /** Insert-or-replace one block row, keeping the list name-sorted. */
  const upsertBlock = (row: CourseBlockRow): void => {
    setBlocks((prev) => {
      const rest = prev.filter((b) => b.block_id !== row.block_id)
      return [...rest, row].sort((a, b) => a.block_name.localeCompare(b.block_name))
    })
  }

  const selectBlock = (b: CourseBlockRow | null): void => {
    setSelectedBlockId(b?.block_id ?? null)
    setBlockDraft(b ? blockDraftOf(b) : null)
  }

  const createBlock = async (): Promise<void> => {
    setBlockBusy(true)
    setError(null)
    try {
      const created = await apiPost<Record<string, unknown>, CourseBlockRow>('/v1/TrainingAcademy/course-blocks', {
        block_name: newBlock.block_name.trim(),
        description: newBlock.description.trim() || null,
        audience: newBlock.audience, tier: newBlock.tier,
      }, { timeoutMs: API_REQUEST_TIMEOUT_MS })
      clearAcademyMemos()
      upsertBlock(created)
      selectBlock(created)
      setNewBlock({ block_name: '', description: '', audience: 'Both', tier: 'Specialised' })
    } catch (err) {
      setError(String(err))
    } finally {
      setBlockBusy(false)
    }
  }

  const patchBlock = async (
    blockId: string,
    patch: { block_name?: string; description?: string | null; audience?: string; tier?: string; active?: boolean },
  ): Promise<void> => {
    setBlockBusy(true)
    setError(null)
    try {
      const updated = await apiPatch<typeof patch, CourseBlockRow>(`/v1/TrainingAcademy/course-blocks/${encodeURIComponent(blockId)}`, patch, { timeoutMs: API_REQUEST_TIMEOUT_MS })
      clearAcademyMemos()
      upsertBlock(updated)
      if (selectedBlockId === updated.block_id) setBlockDraft(blockDraftOf(updated))
    } catch (err) {
      setError(String(err))
    } finally {
      setBlockBusy(false)
    }
  }

  /** Replace the block's full membership; positions are the list order. */
  const saveMembers = async (blockId: string, courseNames: string[]): Promise<void> => {
    setBlockBusy(true)
    setError(null)
    try {
      const updated = await apiPut<{ course_names: string[] }, CourseBlockRow>(`/v1/TrainingAcademy/course-blocks/${encodeURIComponent(blockId)}/members`, { course_names: courseNames }, { timeoutMs: API_REQUEST_TIMEOUT_MS })
      clearAcademyMemos()
      upsertBlock(updated)
    } catch (err) {
      setError(String(err))
    } finally {
      setBlockBusy(false)
    }
  }

  const placeMember = (courseName: string, position: number): void => {
    if (blockBusy || !selectedBlock || !policies.some((p) => p.course_name === courseName)) return
    const names = selectedBlock.members.map((member) => member.course_name)
    const reordered = names.filter((name) => name !== courseName)
    reordered.splice(Math.min(position, reordered.length), 0, courseName)
    if (reordered.every((name, index) => name === names[index]) && reordered.length === names.length) return
    void saveMembers(selectedBlock.block_id, reordered)
  }

  const blockDraftDirty = selectedBlock !== null
    && blockDraft !== null
    && JSON.stringify(blockDraftOf(selectedBlock)) !== JSON.stringify(blockDraft)

  // Blocks tab reads the configured policies — a block groups courses that
  // already carry a policy, so this is the same set, filtered independently.
  const blockVisible = useMemo(() => {
    const q = blockQuery.trim().toLowerCase()
    return policies.filter((p) => {
      if (q && !p.course_name.toLowerCase().includes(q)) return false
      if (blockTier && p.tier !== blockTier) return false
      if (blockDept && !p.dept_mandatory.includes(blockDept)) return false
      return true
    })
  }, [policies, blockQuery, blockTier, blockDept])

  const ranked = useMemo(() => rankByExposure(unconfigured), [unconfigured])
  const affected = learnersAffected(unconfigured)
  const totalCourses = policies.length + unconfigured.length
  const configuredPct = totalCourses > 0 ? Math.round((policies.length / totalCourses) * 100) : 0

  return (
    <AcademyShell view="config" lastSyncedAt={lastSyncedAt}>
      {/* Own <section id> + .head, exactly as design.body.html #config does. */}
      <section id="config">
        <div className="head">
          <div>
            <h1>Course config</h1>
            <SummaryBullets items={[
              'Training policy and course blocks.',
              'Course names come from Mple and are read only.',
              'Learning and Development sets the remaining policy and block fields.',
            ]} />
          </div>
        </div>
      <FreshnessLabel lastSyncedAt={lastSyncedAt} nextSyncEta={nextSyncEta} partial={partial} />

      {error && (
        <div className="cfgnote" role="alert">
          <span>⚠</span>
          <span><b>{error}</b></span>
        </div>
      )}

      <div className="tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'policy'}
          className={`tab${tab === 'policy' ? ' on' : ''}`}
          onClick={() => setTab('policy')}
        >
          Course config
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'blocks'}
          className={`tab${tab === 'blocks' ? ' on' : ''}`}
          onClick={() => setTab('blocks')}
        >
          Course blocks
        </button>
      </div>

      {loading && <GKLoading label="Loading course config" />}

      {!loading && (
        <div className="card cardhead" style={{ marginBottom: 10 }}>
          <div className="cardhead-t">
            <h3>Course policy</h3>
            <div className="cardhint">
              {policies.length} configured · {unconfigured.length} awaiting a policy ·{' '}
              {affected} {affected === 1 ? 'learner' : 'learners'} currently unmeasurable
            </div>
          </div>
          <CopyExportButtons
            filename="TrainingAcademy-course-config"
            headers={['Course', 'State', 'Completion window (days)', 'Recertify (months)', 'Tier', 'Mandatory departments', 'Mandatory roles', 'Last edited by', 'Last edited at', 'Learners affected']}
            rows={[
              ...policies.map((p) => [
                p.course_name, 'Configured', p.completion_window_days,
                p.validity_months ?? 'Permanent', p.tier,
                p.dept_mandatory.join('; '), p.role_mandatory.join('; '),
                p.last_edited_by, p.last_edited_at, '',
              ]),
              ...ranked.map((c) => [
                c.course_name, 'Config pending', '', '', '', '', '', '', '', c.learner_count,
              ]),
            ]}
            asOf={lastSyncedAt}
            label="TrainingAcademy course policy"
            modes={['copy', 'csv', 'png']}
            pngTarget={pngTarget}
          />
        </div>
      )}

      {tab === 'policy' && !loading && (
        <div ref={pngTarget}>
          <div className="cfgprog">
            <div className="cfgpm">
              <div
                className="meter"
                role="progressbar"
                aria-label={`${policies.length} of ${totalCourses} courses configured`}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={configuredPct}
              >
                <i style={{ width: `${configuredPct}%` }} />
              </div>
            </div>
            <div className="bkey">
              <span><i className="sw" style={{ background: '#D32F2F' }} />Config pending — no policy, nothing measurable</span>
              <span><i className="sw" style={{ background: '#F7941D' }} />Unsaved edit</span>
              <span><i className="sw" style={{ background: '#17A578' }} />Configured</span>
              <span>{policies.length} of {totalCourses} courses configured ({configuredPct}%)</span>
            </div>
          </div>

          {unconfigured.length > 0 && (
            <div className="card sec" style={{ borderLeft: '3px solid #F7941D', marginBottom: 10 }}>
              <div className="sech">
                <h2>{unconfigured.length} course{unconfigured.length === 1 ? '' : 's'} not configured yet</h2>
                <em>Worst exposure first</em>
              </div>
              <div className="helper">
                <SummaryBullets items={[
                  `Mple has assigned ${affected} ${affected === 1 ? 'learner' : 'learners'} to ${unconfigured.length === 1 ? 'this course' : 'these courses'}, but ${unconfigured.length === 1 ? 'it has' : 'they have'} no completion window.`,
                  <>The compliance report shows <strong>0% overdue</strong> for everyone on {unconfigured.length === 1 ? 'it' : 'them'}, however long they stay pending.</>,
                  'Give each course a policy to start measuring it.',
                ]} />
              </div>
              <div style={{ padding: '0 15px 12px' }}>
                {ranked.map((course) => (
                  <IntakeRow
                    key={course.course_name}
                    course={course}
                    deptOptions={deptOptions}
                    roleOptions={roleOptions}
                    onAttach={attachPolicy}
                  />
                ))}
              </div>
            </div>
          )}

          <div className="cfgbar">
            <div className="fld">
              <label htmlFor="cfgQ">Search courses</label>
              <input
                id="cfgQ"
                type="search"
                value={query}
                placeholder="Course name"
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <div className="fld">
              <label htmlFor="cfgTier">Tier</label>
              <SearchSelect id="cfgTier" label="Tier" allLabel="All tiers" value={tierFilter} onChange={setTierFilter} options={COURSE_TIERS} />
            </div>
            <div className="fld">
              <label htmlFor="cfgState">Config state</label>
              <SearchSelect
                id="cfgState"
                label="Config state"
                allLabel="All states"
                value={stateFilter}
                onChange={setStateFilter}
                options={[{ value: 'set', label: 'Configured' }, { value: 'drft', label: 'Unsaved edit' }]}
              />
            </div>
            <div className="fld">
              <label htmlFor="cfgReset">&nbsp;</label>
              <button
                id="cfgReset"
                type="button"
                className="btn"
                onClick={() => { setQuery(''); setTierFilter(''); setStateFilter('') }}
                disabled={!query && !tierFilter && !stateFilter}
              >
                Reset filters
              </button>
            </div>
            <div className="fld">
              <label htmlFor="cfgSaveAll">
                {dirtyRows.length} unsaved {dirtyRows.length === 1 ? 'row' : 'rows'}
              </label>
              <button
                id="cfgSaveAll"
                type="button"
                className="btn"
                onClick={saveAll}
                disabled={savingAll || dirtyRows.length === 0}
              >
                {savingAll ? 'Saving…' : 'Save all changes'}
              </button>
            </div>
          </div>

          <div className="card tablewrap">
            <table className="cfgtab">
              <thead>
                <tr>
                  <th className="lft" style={{ width: '22%' }}>Course<u>From Mple, read only</u></th>
                  <th style={{ width: '11%' }}>Status</th>
                  <th style={{ width: '13%' }}>Completion deadline<u>Days from assignment</u></th>
                  <th style={{ width: '12%' }}>Recertify<u>Months, blank = permanent</u></th>
                  <th style={{ width: '12%' }}>Tier</th>
                  <th style={{ width: '18%' }}>Mandatory for</th>
                  <th style={{ width: '12%' }}>Last edited</th>
                </tr>
              </thead>
              <tbody>
                {visible.length === 0 ? (
                  <tr>
                    <td colSpan={7}>
                      <div className="xempty">
                        No course matches{query ? ` “${query}”` : ''}
                        {tierFilter ? ` in tier ${tierFilter}` : ''}
                        {stateFilter ? ` with state ${stateFilter === 'set' ? 'Configured' : 'Unsaved edit'}` : ''}
                        . {policies.length} {policies.length === 1 ? 'course carries' : 'courses carry'} a policy in total.
                      </div>
                    </td>
                  </tr>
                ) : visible.map((p) => {
                  const draft = drafts[p.course_name] ?? draftOf(p)
                  const dirty = isDirty(p, drafts[p.course_name])
                  return (
                    <tr key={p.course_name} className={dirty ? 'dirty' : undefined}>
                      <td style={{ textAlign: 'left' }}>
                        <b style={{ fontSize: 11.5 }}>{p.course_name}</b>
                      </td>
                      <td>
                        <span
                          className={`pill ${dirty ? 'drft' : 'set'}`}
                          title={dirty
                            ? 'Edited on screen and not yet saved to the server'
                            : 'A policy is set, so this course is measurable'}
                        >
                          {dirty ? 'Unsaved edit' : 'Configured'}
                        </span>
                      </td>
                      <td>
                        <div className="fld">
                          <div className="ctl">
                            <input
                              className="num2"
                              type="number"
                              min={1}
                              max={365}
                              aria-label={`Completion window for ${p.course_name}, days`}
                              value={draft.completion_window_days}
                              onChange={(e) => patchDraft(p, { completion_window_days: Number(e.target.value) })}
                            />
                            <span className="unit">days</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div className="fld">
                          <div className="ctl">
                            <input
                              className="num2"
                              type="number"
                              min={1}
                              max={120}
                              placeholder="—"
                              aria-label={`Recertification for ${p.course_name}, months`}
                              value={draft.validity_months ?? ''}
                              onChange={(e) => patchDraft(p, {
                                validity_months: e.target.value === '' ? null : Number(e.target.value),
                              })}
                            />
                            <span className="unit">mo</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div className="fld">
                          <select
                            aria-label={`Tier for ${p.course_name}`}
                            value={draft.tier}
                            onChange={(e) => patchDraft(p, { tier: e.target.value as CourseTier })}
                          >
                            {COURSE_TIERS.map((t) => <option key={t} value={t}>{t}</option>)}
                          </select>
                        </div>
                      </td>
                      <td>
                        <ChipSet
                          label={`Departments ${p.course_name} is mandatory for`}
                          options={deptOptions}
                          selected={draft.dept_mandatory}
                          emptyNote="No departments supplied"
                          onToggle={(dept) => patchDraft(p, {
                            dept_mandatory: draft.dept_mandatory.includes(dept)
                              ? draft.dept_mandatory.filter((d) => d !== dept)
                              : [...draft.dept_mandatory, dept],
                          })}
                        />
                        <ChipSet
                          label={`Roles ${p.course_name} is mandatory for`}
                          options={roleOptions}
                          selected={draft.role_mandatory}
                          emptyNote="No roles supplied"
                          onToggle={(role) => patchDraft(p, {
                            role_mandatory: draft.role_mandatory.includes(role)
                              ? draft.role_mandatory.filter((r) => r !== role)
                              : [...draft.role_mandatory, role],
                          })}
                        />
                      </td>
                      <td>
                        {dirty ? (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                            <button type="button" className="btn" onClick={() => void saveRow(p.course_name)}>Save</button>
                            <button type="button" className="btn" onClick={() => undoRow(p.course_name)}>Undo</button>
                          </div>
                        ) : (
                          <>
                            <div className="num" style={{ fontSize: 10.5, fontWeight: 700 }}>
                              {fmtISTDate(p.last_edited_at)}
                            </div>
                            <div className="cfgnote" style={{ fontSize: 9 }}>{p.last_edited_by}</div>
                          </>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            <div className="helper">
              A course with <b>no policy row</b> has no completion window, so nothing about it is
              measurable — it appears in the intake list above rather than in this table. Saving a
              policy is what starts the clock; the compliance report counts a learner overdue only
              once a completion window exists.
            </div>
          </div>
        </div>
      )}

      {tab === 'blocks' && !loading && (
        <>
          <div className="card sec" style={{ marginBottom: 10 }}>
            <div className="sech">
              <h2>Course blocks ({blocks.length})</h2>
              <em>Reporting only, never policy</em>
            </div>
            <div className="helper">
              <SummaryBullets items={[
                'Blocks group courses for reporting and never override course policy.',
                'A course can sit in several blocks; its completion window comes from the policy table.',
                'Retiring a block deactivates it and keeps its audit trail.',
              ]} />
            </div>
            <div className="cfgbar">
              <div className="fld">
                <label htmlFor="nbName">New block name</label>
                <input
                  id="nbName"
                  type="text"
                  value={newBlock.block_name}
                  placeholder="e.g. Safety Induction Part A"
                  onChange={(e) => setNewBlock({ ...newBlock, block_name: e.target.value })}
                />
              </div>
              <div className="fld">
                <label htmlFor="nbAud">Audience</label>
                <select
                  id="nbAud"
                  value={newBlock.audience}
                  onChange={(e) => setNewBlock({ ...newBlock, audience: e.target.value })}
                >
                  {audienceOptions.map((a) => <option key={a} value={a}>{a}</option>)}
                </select>
              </div>
              <div className="fld">
                <label htmlFor="nbTier">Tier</label>
                <select
                  id="nbTier"
                  value={newBlock.tier}
                  onChange={(e) => setNewBlock({ ...newBlock, tier: e.target.value })}
                >
                  {COURSE_TIERS.map((t) => <option key={t} value={t}>{t}</option>)}
                </select>
              </div>
              <div className="fld">
                <label htmlFor="nbDesc">Description</label>
                <input
                  id="nbDesc"
                  type="text"
                  value={newBlock.description}
                  placeholder="Optional"
                  onChange={(e) => setNewBlock({ ...newBlock, description: e.target.value })}
                />
              </div>
              <div className="fld">
                <label htmlFor="nbCreate">&nbsp;</label>
                <button
                  id="nbCreate"
                  type="button"
                  className="btn"
                  onClick={() => void createBlock()}
                  disabled={blockBusy || !newBlock.block_name.trim()}
                >
                  {blockBusy ? 'Working…' : 'Create block'}
                </button>
              </div>
            </div>
            <div className="exp">
              <CopyExportButtons
                filename="TrainingAcademy-course-blocks"
                headers={['Block', 'Tier', 'Audience', 'Courses', 'Status', 'Description', 'Last edited by', 'Last edited at']}
                rows={blocks.map((b) => [
                  b.block_name, b.tier, b.audience, b.members.length,
                  b.active ? 'Active' : 'Inactive', b.description ?? '',
                  b.last_edited_by, b.last_edited_at,
                ])}
                asOf={lastSyncedAt}
                label="Course blocks"
                modes={['copy', 'csv', 'png']}
                pngTarget={blocksTableRef}
              />
            </div>
            <div className="cdwrap" ref={blocksTableRef}>
              <table className="ctab">
                <thead>
                  <tr>
                    <th style={{ width: '30%' }}>Block</th>
                    <th style={{ width: '14%' }}>Tier</th>
                    <th style={{ width: '14%' }}>Audience</th>
                    <th style={{ width: '12%' }}>Courses</th>
                    <th style={{ width: '14%' }}>Status</th>
                    <th style={{ width: '16%' }} />
                  </tr>
                </thead>
                <tbody>
                  {blocks.length === 0 ? (
                    <tr>
                      <td colSpan={6}>
                        <div className="xempty">
                          No blocks yet. Create the first one above — it starts empty, then add
                          courses from the list below.
                        </div>
                      </td>
                    </tr>
                  ) : blocks.map((b) => (
                    <tr key={b.block_id}>
                      <td>
                        <b style={{ fontSize: 11.5 }}>{b.block_name}</b>
                        {b.description && <div className="cfgnote" style={{ fontSize: 9 }}>{b.description}</div>}
                      </td>
                      <td><span className="lad">{b.tier}</span></td>
                      <td>{b.audience}</td>
                      <td className="num">{b.members.length}</td>
                      <td>
                        <span
                          className={`pill ${b.active ? 'set' : 'drft'}`}
                          title={b.active ? 'Active — appears in reporting' : 'Deactivated — kept for the audit trail'}
                        >
                          {b.active ? 'Active' : 'Inactive'}
                        </span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn"
                          onClick={() => selectBlock(b.block_id === selectedBlockId ? null : b)}
                          disabled={blockBusy}
                        >
                          {b.block_id === selectedBlockId ? 'Close' : 'Manage'}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {selectedBlock && blockDraft && (
            <div className="card sec" style={{ borderLeft: '3px solid #17A578', marginBottom: 10 }}>
              <div className="sech">
                <h2>Editing “{selectedBlock.block_name}”</h2>
                <em>
                  {selectedBlock.members.length}{' '}
                  {selectedBlock.members.length === 1 ? 'course' : 'courses'} · last edited{' '}
                  {fmtISTDate(selectedBlock.last_edited_at)} by {selectedBlock.last_edited_by}
                </em>
              </div>
              <div className="cfgbar">
                <div className="fld">
                  <label htmlFor="ebName">Block name</label>
                  <input
                    id="ebName"
                    type="text"
                    value={blockDraft.block_name}
                    onChange={(e) => setBlockDraft({ ...blockDraft, block_name: e.target.value })}
                  />
                </div>
                <div className="fld">
                  <label htmlFor="ebAud">Audience</label>
                  <select
                    id="ebAud"
                    value={blockDraft.audience}
                    onChange={(e) => setBlockDraft({ ...blockDraft, audience: e.target.value })}
                  >
                    {audienceOptions.map((a) => <option key={a} value={a}>{a}</option>)}
                  </select>
                </div>
                <div className="fld">
                  <label htmlFor="ebTier">Tier</label>
                  <select
                    id="ebTier"
                    value={blockDraft.tier}
                    onChange={(e) => setBlockDraft({ ...blockDraft, tier: e.target.value })}
                  >
                    {COURSE_TIERS.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                </div>
                <div className="fld">
                  <label htmlFor="ebDesc">Description</label>
                  <input
                    id="ebDesc"
                    type="text"
                    value={blockDraft.description}
                    placeholder="Optional"
                    onChange={(e) => setBlockDraft({ ...blockDraft, description: e.target.value })}
                  />
                </div>
                <div className="fld">
                  <label htmlFor="ebSave">&nbsp;</label>
                  <button
                    id="ebSave"
                    type="button"
                    className="btn"
                    onClick={() => void patchBlock(selectedBlock.block_id, {
                      block_name: blockDraft.block_name.trim(),
                      description: blockDraft.description.trim() || null,
                      audience: blockDraft.audience,
                      tier: blockDraft.tier,
                    })}
                    disabled={blockBusy || !blockDraftDirty || !blockDraft.block_name.trim()}
                  >
                    {blockBusy ? 'Saving…' : 'Save changes'}
                  </button>
                </div>
                <div className="fld">
                  <label htmlFor="ebActive">&nbsp;</label>
                  <button
                    id="ebActive"
                    type="button"
                    className="btn"
                    onClick={() => void patchBlock(selectedBlock.block_id, { active: !selectedBlock.active })}
                    disabled={blockBusy}
                    title={selectedBlock.active
                      ? 'Soft-delete: the block drops out of reporting but keeps its history'
                      : 'Bring the block back into reporting'}
                  >
                    {selectedBlock.active ? 'Deactivate' : 'Reactivate'}
                  </button>
                </div>
              </div>
              {selectedBlock.members.length === 0 ? (
                <div className="helper"
                  onDragOver={(event) => { if (!blockBusy) event.preventDefault() }}
                  onDrop={(event) => {
                    event.preventDefault()
                    placeMember(event.dataTransfer.getData('application/x-TrainingAcademy-course'), 0)
                  }}
                >
                  No courses in this block yet. Use <b>Add</b> in the course list below, or drag a course here.
                </div>
              ) : (
                <>
                <div className="exp">
                  <CopyExportButtons
                    filename={`TrainingAcademy-block-${selectedBlock.block_name.replace(/[^A-Za-z0-9]+/g, '-').slice(0, 40)}`}
                    headers={['Position', 'Course', 'Block']}
                    rows={selectedBlock.members.map((m) => [m.position, m.course_name, selectedBlock.block_name])}
                    asOf={lastSyncedAt}
                    label="Block courses"
                    modes={['copy', 'csv', 'png']}
                    pngTarget={membersTableRef}
                  />
                </div>
                <div className="cdwrap" ref={membersTableRef}>
                  <table className="ctab">
                    <thead>
                      <tr>
                        <th style={{ width: '10%' }}>#</th>
                        <th style={{ width: '70%' }}>Course</th>
                        <th style={{ width: '20%' }} />
                      </tr>
                    </thead>
                    <tbody>
                      {selectedBlock.members.map((m, index) => (
                        <tr key={m.course_name}
                          draggable={!blockBusy}
                          onDragStart={(event) => {
                            event.dataTransfer.setData('application/x-TrainingAcademy-course', m.course_name)
                            event.dataTransfer.effectAllowed = 'move'
                          }}
                          onDragOver={(event) => { if (!blockBusy) event.preventDefault() }}
                          onDrop={(event) => {
                            event.preventDefault()
                            placeMember(event.dataTransfer.getData('application/x-TrainingAcademy-course'), index)
                          }}
                        >
                          <td className="num">{m.position}</td>
                          <td><b style={{ fontSize: 11.5 }}>{m.course_name}</b></td>
                          <td>
                            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            <button type="button" className="btn"
                              aria-label={`Move ${m.course_name} up`}
                              onClick={() => placeMember(m.course_name, index - 1)}
                              disabled={blockBusy || index === 0}
                            >↑ Up</button>
                            <button type="button" className="btn"
                              aria-label={`Move ${m.course_name} down`}
                              onClick={() => placeMember(m.course_name, index + 1)}
                              disabled={blockBusy || index === selectedBlock.members.length - 1}
                            >↓ Down</button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => void saveMembers(
                                selectedBlock.block_id,
                                selectedBlock.members.filter((x) => x.course_name !== m.course_name).map((x) => x.course_name),
                              )}
                              disabled={blockBusy}
                            >
                              Remove
                            </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                </>
              )}
            </div>
          )}

          <div className="cfgbar">
            <div className="fld">
              <label htmlFor="blkQ">Search</label>
              <input
                id="blkQ"
                type="search"
                value={blockQuery}
                placeholder="Course name"
                onChange={(e) => setBlockQuery(e.target.value)}
              />
            </div>
            <div className="fld">
              <label htmlFor="blkTier">Tier</label>
              <SearchSelect id="blkTier" label="Tier" allLabel="All tiers" value={blockTier} onChange={setBlockTier} options={COURSE_TIERS} />
            </div>
            <div className="fld">
              <label htmlFor="blkDept">Mandatory for</label>
              <SearchSelect id="blkDept" label="Department" allLabel="All departments" value={blockDept} onChange={setBlockDept} options={deptOptions} />
            </div>
            <div className="fld">
              <label htmlFor="blkReset">&nbsp;</label>
              <button
                id="blkReset"
                type="button"
                className="btn"
                onClick={() => { setBlockQuery(''); setBlockTier(''); setBlockDept('') }}
                disabled={!blockQuery && !blockTier && !blockDept}
              >
                Reset filters
              </button>
            </div>
          </div>

          <div className="card sec">
            <div className="sech">
              <h2>Courses available to group ({blockVisible.length} of {policies.length})</h2>
              <em>Reporting only, never policy</em>
            </div>
            <div className="helper">
              {selectedBlock
                ? <>Adding to <b>{selectedBlock.block_name}</b>. A course can sit in several blocks;
                    its completion window always comes from the policy table.</>
                : <>Select <b>Manage</b> on a block above to add or remove courses. Only courses that
                    already carry a policy can join a block.</>}
            </div>
            <div className="exp">
              <CopyExportButtons
                filename="TrainingAcademy-block-course-list"
                headers={['Course', 'Tier', 'Mandatory departments', 'Mandatory roles', 'In selected block']}
                rows={blockVisible.map((p) => [
                  p.course_name, p.tier, p.dept_mandatory.join('; '), p.role_mandatory.join('; '),
                  selectedBlock?.members.some((m) => m.course_name === p.course_name) ? 'Yes' : 'No',
                ])}
                asOf={lastSyncedAt}
                label="Courses available to blocks"
                modes={['copy', 'csv', 'png']}
                pngTarget={addTableRef}
              />
            </div>
            <div className="cdwrap" ref={addTableRef}>
              <table className="ctab">
                <thead>
                  <tr>
                    <th style={{ width: '40%' }}>Course</th>
                    <th style={{ width: '16%' }}>Tier</th>
                    <th style={{ width: '30%' }}>Mandatory for</th>
                    <th style={{ width: '14%' }} />
                  </tr>
                </thead>
                <tbody>
                  {blockVisible.length === 0 ? (
                    <tr>
                      <td colSpan={4}>
                        <div className="xempty">
                          No course matches{blockQuery ? ` “${blockQuery}”` : ''}
                          {blockTier ? ` in tier ${blockTier}` : ''}
                          {blockDept ? ` mandatory for ${blockDept}` : ''}.
                        </div>
                      </td>
                    </tr>
                  ) : blockVisible.map((p) => {
                    const inBlock = selectedBlock?.members.some((m) => m.course_name === p.course_name) ?? false
                    return (
                      <tr key={p.course_name}
                        draggable={Boolean(selectedBlock) && !blockBusy && !inBlock}
                        onDragStart={(event) => {
                          event.dataTransfer.setData('application/x-TrainingAcademy-course', p.course_name)
                          event.dataTransfer.effectAllowed = 'copy'
                        }}
                      >
                        <td><b style={{ fontSize: 11.5 }}>{p.course_name}</b></td>
                        <td><span className="lad">{p.tier}</span></td>
                        <td>
                          {p.dept_mandatory.length === 0 && p.role_mandatory.length === 0
                            ? <span className="cfgnote">Everyone assigned</span>
                            : [...p.dept_mandatory, ...p.role_mandatory].join(', ')}
                        </td>
                        <td>
                          {selectedBlock && (
                            inBlock
                              ? <span className="cfgnote">In block</span>
                              : (
                                <button
                                  type="button"
                                  className="btn"
                                  onClick={() => void saveMembers(
                                    selectedBlock.block_id,
                                    [...selectedBlock.members.map((m) => m.course_name), p.course_name],
                                  )}
                                  disabled={blockBusy}
                                >
                                  Add
                                </button>
                              )
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      <details className="defs">
        <summary>Definitions</summary>
        <div className="defsbody">
          <div className="defcol">
            <h4>Fields</h4>
            <dl>
              <dt>Completion deadline</dt>
              <dd>Days from assignment to due date. This is what makes a learner overdue.</dd>
              <dt>Recertify</dt>
              <dd>Months after completion until the certificate expires. Blank means permanent.</dd>
              <dt>Tier</dt>
              <dd>Mandatory, Specialised or Mastery.</dd>
            </dl>
          </div>
          <div className="defcol">
            <h4>Row states</h4>
            <ul>
              <li><b>Config pending</b> — Mple assigns the course, no policy exists, nothing is measurable.</li>
              <li><b>Unsaved edit</b> — changed on screen, not yet sent to the server.</li>
              <li><b>Configured</b> — a policy is saved and the course is being measured.</li>
            </ul>
          </div>
          <div className="defcol">
            <h4>Sources</h4>
            <ul>
              <li>Course names come from Mple and cannot be edited here.</li>
              <li>Departments come from the live roster, not a hardcoded list.</li>
              <li>Admin access is enforced by the API; every route 403s a non-admin.</li>
            </ul>
          </div>
        </div>
      </details>
      </section>
    </AcademyShell>
  )
}

export default CourseConfigScreen
