import { useMemo, useState } from 'react'
import type { RunSummary, TaskAxis, TaskSummary } from '../../types/api'
import teamReviewImg from '../../assets/3d/engineer-team-review-3d.jpg'
import {
  ArrowRightIcon,
  CheckIcon,
  CopyIcon,
  FlaskIcon,
  GridIcon,
  LayersIcon,
  RefreshIcon,
  SearchIcon,
  ShieldCheckIcon,
  TableIcon,
  XMarkIcon,
} from '../../components/Icons'
import {
  AXIS_LIST,
  formatDifficultyLabel,
  formatTaskStatus,
  getAxisMeta,
  getDifficultyTone,
  getTaskStatusTone,
  getToneClasses,
} from '../../utils/taskHelpers'

interface VariationsTableProps {
  tasks: TaskSummary[]
  runs: RunSummary[]
  selectedRunId: string
  onRunFilterChange: (runId: string) => void
  isLoading: boolean
  error: string | null
  onRefresh: () => void
  onSelectTask: (task: TaskSummary) => void
  onGoToGenerate: () => void
  onNotify?: (message: string, tone?: 'success' | 'error' | 'info') => void
}

type StatusCategory = 'all' | 'verified' | 'attention' | 'progress'
type ViewMode = 'grid' | 'table'

export default function VariationsTable({
  tasks,
  runs,
  selectedRunId,
  onRunFilterChange,
  isLoading,
  error,
  onRefresh,
  onSelectTask,
  onGoToGenerate,
  onNotify,
}: VariationsTableProps) {
  const [search, setSearch] = useState('')
  const [statusCategory, setStatusCategory] = useState<StatusCategory>('all')
  const [axisFilter, setAxisFilter] = useState<TaskAxis | 'all'>('all')
  const [viewMode, setViewMode] = useState<ViewMode>('grid')

  const scopedTasks = useMemo(() => {
    if (selectedRunId === 'all') return tasks
    return tasks.filter((t) => t.run_id === selectedRunId)
  }, [selectedRunId, tasks])

  const verifiedCount = scopedTasks.filter(
    (t) => t.status === 'harbor_passed',
  ).length
  const coveredAxes = useMemo(
    () => new Set(scopedTasks.map((t) => t.axis)),
    [scopedTasks],
  )
  const totalMutations = scopedTasks.reduce((s, t) => s + t.mutation_total, 0)
  const killedMutations = scopedTasks.reduce(
    (s, t) => s + t.mutation_killed,
    0,
  )
  const mutationRate =
    totalMutations > 0
      ? `${Math.round((killedMutations / totalMutations) * 100)}%`
      : '—'
  const avgRepairs =
    scopedTasks.length > 0
      ? (
          scopedTasks.reduce((s, t) => s + t.repair_attempts, 0) /
          scopedTasks.length
        ).toFixed(1)
      : '0.0'

  const filteredTasks = useMemo(() => {
    const q = search.trim().toLowerCase()

    return scopedTasks.filter((task) => {
      const matchesSearch =
        !q ||
        task.title.toLowerCase().includes(q) ||
        task.task_id.toLowerCase().includes(q) ||
        (task.run_id ?? '').toLowerCase().includes(q) ||
        (task.reject_reason ?? '').toLowerCase().includes(q) ||
        task.target_files.some((f) => f.toLowerCase().includes(q))

      const matchesAxis = axisFilter === 'all' || task.axis === axisFilter

      let matchesStatus = true
      if (statusCategory === 'verified') {
        matchesStatus = task.status === 'harbor_passed'
      } else if (statusCategory === 'attention') {
        matchesStatus =
          task.status === 'precheck_failed' ||
          task.status === 'harbor_failed' ||
          task.status === 'rejected'
      } else if (statusCategory === 'progress') {
        matchesStatus =
          task.status === 'proposed' ||
          task.status === 'synthesized' ||
          task.status === 'precheck_passed' ||
          task.status === 'packaged'
      }

      return matchesSearch && matchesAxis && matchesStatus
    })
  }, [axisFilter, scopedTasks, search, statusCategory])

  const copyId = async (
    event: React.MouseEvent,
    taskId: string,
  ) => {
    event.stopPropagation()
    try {
      await navigator.clipboard.writeText(taskId)
      onNotify?.(`Copied ${taskId}`, 'success')
    } catch {
      onNotify?.('Clipboard permission denied', 'error')
    }
  }

  const clearFilters = () => {
    setSearch('')
    setStatusCategory('all')
    setAxisFilter('all')
    if (selectedRunId !== 'all') onRunFilterChange('all')
  }

  return (
    <section className="space-y-6">
      {/* Summary Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <div className="surface-3d surface-3d-interactive rounded-2xl p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-[13px] font-semibold text-text-muted">
                Verified tasks
              </p>
              <p className="mt-2 font-mono text-3xl font-bold text-text">
                {verifiedCount}
                <span className="text-lg font-medium text-text-muted">
                  /{scopedTasks.length}
                </span>
              </p>
            </div>
            <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-success-soft text-success">
              <ShieldCheckIcon className="h-5 w-5" />
            </span>
          </div>
          <p className="mt-3 text-[13px] text-text-muted">
            Passed Harbor Baseline 0.0 & Reference 1.0
          </p>
        </div>

        <div className="surface-3d surface-3d-interactive rounded-2xl p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-[13px] font-semibold text-text-muted">
                Click areas covered
              </p>
              <p className="mt-2 font-mono text-3xl font-bold text-text">
                {coveredAxes.size}
                <span className="text-lg font-medium text-text-muted">/5</span>
              </p>
            </div>
            <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-brand-soft text-brand">
              <LayersIcon className="h-5 w-5" />
            </span>
          </div>
          <div className="mt-3 flex items-center gap-2">
            {AXIS_LIST.map((ax) => {
              const active = coveredAxes.has(ax.slug)
              return (
                <span
                  key={ax.slug}
                  title={`${ax.label}: ${active ? 'covered' : 'not covered'}`}
                  className="h-3 w-3 rounded-full border"
                  style={{
                    backgroundColor: active ? ax.color : 'transparent',
                    borderColor: ax.color,
                    opacity: active ? 1 : 0.35,
                  }}
                />
              )
            })}
            <span className="ml-1 text-[13px] text-text-muted">
              5-axis distribution
            </span>
          </div>
        </div>

        <div className="surface-3d surface-3d-interactive rounded-2xl p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-[13px] font-semibold text-text-muted">
                Injected bugs caught
              </p>
              <p className="mt-2 font-mono text-3xl font-bold text-text">
                {mutationRate}
              </p>
            </div>
            <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-running-soft text-running">
              <FlaskIcon className="h-5 w-5" />
            </span>
          </div>
          <p className="mt-3 text-[13px] text-text-muted">
            {totalMutations > 0
              ? `${killedMutations} of ${totalMutations} AST mutants killed`
              : 'Run mutations in Details to measure'}
          </p>
        </div>

        <div className="surface-3d surface-3d-interactive rounded-2xl p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-[13px] font-semibold text-text-muted">
                Avg fix attempts
              </p>
              <p className="mt-2 font-mono text-3xl font-bold text-text">
                {avgRepairs}
              </p>
            </div>
            <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-warning-soft text-warning">
              <RefreshIcon className="h-5 w-5" />
            </span>
          </div>
          <p className="mt-3 text-[13px] text-text-muted">
            Automated Stage 1 sandbox repairs per task
          </p>
        </div>
      </div>

      {/* Clickable 5-Axis Coverage Filter Strip */}
      <div className="surface-3d rounded-2xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-text">
              Click area breakdown
            </h2>
            <p className="text-[13px] text-text-muted">
              Click an area card to filter tasks by behavior axis
            </p>
          </div>
          {axisFilter !== 'all' && (
            <button
              type="button"
              onClick={() => setAxisFilter('all')}
              className="text-[13px] font-semibold text-brand hover:underline"
            >
              Show all areas
            </button>
          )}
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {AXIS_LIST.map((axis) => {
            const countInAxis = scopedTasks.filter(
              (t) => t.axis === axis.slug,
            ).length
            const selected = axisFilter === axis.slug

            return (
              <button
                key={axis.slug}
                type="button"
                onClick={() =>
                  setAxisFilter((curr) =>
                    curr === axis.slug ? 'all' : axis.slug,
                  )
                }
                aria-pressed={selected}
                className={`rounded-2xl border p-3.5 text-left transition ${
                  selected
                    ? 'bg-white shadow-md ring-2 ring-offset-1'
                    : 'border-border bg-surface-muted/75 hover:bg-white'
                }`}
                style={{
                  borderColor: selected ? axis.color : undefined,
                  borderTopWidth: '3px',
                  borderTopColor: axis.color,
                }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-bold text-text">
                    {axis.shortLabel}
                  </span>
                  <span
                    className="rounded-full px-2 py-0.5 font-mono text-[13px] font-semibold"
                    style={{
                      backgroundColor: axis.bgSoft,
                      color: axis.color,
                    }}
                  >
                    {countInAxis}
                  </span>
                </div>
                <p className="mt-1 line-clamp-1 text-[13px] text-text-muted">
                  {axis.label}
                </p>
              </button>
            )
          })}
        </div>
      </div>

      {/* Main Collection Container */}
      <div className="surface-3d overflow-hidden rounded-3xl">
        {/* Toolbar */}
        <div className="border-b border-border p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              {(
                [
                  { id: 'all', label: 'All' },
                  { id: 'verified', label: 'Verified' },
                  { id: 'attention', label: 'Needs attention' },
                  { id: 'progress', label: 'In progress' },
                ] as const
              ).map((seg) => (
                <button
                  key={seg.id}
                  type="button"
                  onClick={() => setStatusCategory(seg.id)}
                  className={`rounded-xl px-3.5 py-2 text-[13px] font-semibold transition ${
                    statusCategory === seg.id
                      ? 'bg-brand text-white shadow-xs'
                      : 'bg-surface-muted text-text-muted hover:text-text'
                  }`}
                >
                  {seg.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div
                role="group"
                aria-label="View layout"
                className="flex rounded-xl border border-border bg-surface-muted p-0.5"
              >
                <button
                  type="button"
                  onClick={() => setViewMode('grid')}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-semibold ${
                    viewMode === 'grid'
                      ? 'bg-white text-text shadow-2xs'
                      : 'text-text-muted hover:text-text'
                  }`}
                >
                  <GridIcon className="h-4 w-4" />
                  Cards
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode('table')}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-semibold ${
                    viewMode === 'table'
                      ? 'bg-white text-text shadow-2xs'
                      : 'text-text-muted hover:text-text'
                  }`}
                >
                  <TableIcon className="h-4 w-4" />
                  Table
                </button>
              </div>

              <button
                type="button"
                onClick={onRefresh}
                disabled={isLoading}
                className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3.5 py-2 text-[13px] font-semibold text-text hover:bg-surface-muted disabled:opacity-50"
              >
                <RefreshIcon className="h-4 w-4" />
                {isLoading ? 'Refreshing...' : 'Refresh'}
              </button>
            </div>
          </div>

          <div className="mt-4 grid gap-3 sm:grid-cols-[minmax(220px,1fr)_240px]">
            <div className="relative">
              <SearchIcon className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" />
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search title, task ID, file, or error..."
                className="w-full rounded-xl border border-border bg-white py-2.5 pl-10 pr-4 text-[14px] text-text outline-none focus:border-brand"
              />
            </div>

            <select
              aria-label="Filter by run"
              value={selectedRunId}
              onChange={(e) => onRunFilterChange(e.target.value)}
              className="w-full rounded-xl border border-border bg-white px-3.5 py-2.5 font-mono text-[13px] text-text outline-none focus:border-brand"
            >
              <option value="all">All runs ({tasks.length} tasks)</option>
              {runs.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {run.run_id} ({run.tasks_accepted} verified)
                </option>
              ))}
            </select>
          </div>

          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[13px] text-text-muted">
            <span>
              Showing <strong className="text-text">{filteredTasks.length}</strong> of{' '}
              <strong className="text-text">{scopedTasks.length}</strong> tasks
            </span>
            {(search ||
              statusCategory !== 'all' ||
              axisFilter !== 'all' ||
              selectedRunId !== 'all') && (
              <button
                type="button"
                onClick={clearFilters}
                className="font-semibold text-brand hover:underline"
              >
                Reset all filters
              </button>
            )}
          </div>
        </div>

        {/* Body */}
        {isLoading ? (
          <div className="grid gap-4 p-5 md:grid-cols-2 xl:grid-cols-3">
            {[1, 2, 3, 4, 5, 6].map((i) => (
              <div
                key={i}
                className="h-64 animate-pulse rounded-2xl border border-border bg-surface-muted"
              />
            ))}
          </div>
        ) : error ? (
          <div className="p-10 text-center">
            <p className="text-base font-bold text-error">Unable to load tasks</p>
            <p className="mx-auto mt-2 max-w-md text-[14px] text-text-muted">
              {error}
            </p>
            <button
              type="button"
              onClick={onRefresh}
              className="mt-4 rounded-xl bg-brand px-4 py-2 text-[14px] font-semibold text-white hover:bg-brand-hover"
            >
              Retry
            </button>
          </div>
        ) : tasks.length === 0 ? (
          <div className="grid items-center gap-6 p-8 sm:grid-cols-[200px_1fr]">
            <img
              src={teamReviewImg}
              alt="3D team reviewing task packages"
              className="mx-auto h-44 w-48 rounded-2xl border border-border object-cover shadow-sm"
            />
            <div>
              <h3 className="text-lg font-bold text-text">
                No tasks generated yet
              </h3>
              <p className="mt-2 max-w-md text-[14px] leading-relaxed text-text-muted">
                Launch a generation run on the Generate page to analyze
                pallets/click, run the Docker sandbox, and create verified Harbor packages.
              </p>
              <button
                type="button"
                onClick={onGoToGenerate}
                className="mt-4 inline-flex items-center gap-2 rounded-xl bg-brand px-4 py-2.5 text-[14px] font-semibold text-white hover:bg-brand-hover"
              >
                Go to Generate
                <ArrowRightIcon className="h-4 w-4" />
              </button>
            </div>
          </div>
        ) : filteredTasks.length === 0 ? (
          <div className="p-10 text-center">
            <h3 className="text-base font-bold text-text">No matching tasks</h3>
            <p className="mt-1 text-[14px] text-text-muted">
              Adjust your search text or clear filters to inspect all tasks.
            </p>
            <button
              type="button"
              onClick={clearFilters}
              className="mt-4 rounded-xl bg-brand-soft px-4 py-2 text-[13px] font-semibold text-brand"
            >
              Clear filters
            </button>
          </div>
        ) : viewMode === 'table' ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[780px] text-left text-[14px]">
              <thead className="bg-surface-muted text-[13px] font-semibold text-text-muted">
                <tr>
                  <th className="px-4 py-3">Task</th>
                  <th className="px-4 py-3">Area</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3">Baseline / Reference</th>
                  <th className="px-4 py-3">Bugs Caught</th>
                  <th className="px-4 py-3">Fixes</th>
                  <th className="px-4 py-3 text-right">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border bg-white">
                {filteredTasks.map((task) => {
                  const ax = getAxisMeta(task.axis)
                  return (
                    <tr
                      key={task.task_id}
                      onClick={() => onSelectTask(task)}
                      className="cursor-pointer transition hover:bg-brand-soft/35"
                    >
                      <td className="px-4 py-3.5">
                        <p className="font-semibold text-text">{task.title}</p>
                        <p className="mt-0.5 font-mono text-[13px] text-text-muted">
                          {task.task_id}
                        </p>
                      </td>
                      <td className="px-4 py-3.5">
                        <span
                          className="inline-flex rounded-lg px-2.5 py-1 text-[13px] font-semibold"
                          style={{ backgroundColor: ax.bgSoft, color: ax.color }}
                        >
                          {ax.shortLabel}
                        </span>
                      </td>
                      <td className="px-4 py-3.5">
                        <span
                          className={`inline-flex rounded-full px-2.5 py-1 text-[13px] font-semibold ${getToneClasses(
                            getTaskStatusTone(task.status),
                          )}`}
                        >
                          {formatTaskStatus(task.status)}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 font-mono text-[13px] text-text">
                        {task.nop_reward === null
                          ? '—'
                          : `${task.nop_reward.toFixed(1)} / ${task.oracle_reward !== null ? task.oracle_reward.toFixed(1) : '—'}`}
                      </td>
                      <td className="px-4 py-3.5 font-mono text-[13px] text-text">
                        {task.mutation_total > 0
                          ? `${task.mutation_killed}/${task.mutation_total}`
                          : '—'}
                      </td>
                      <td className="px-4 py-3.5 font-mono text-[13px] text-text">
                        {task.repair_attempts}
                      </td>
                      <td className="px-4 py-3.5 text-right">
                        <span className="inline-flex items-center gap-1 text-[13px] font-semibold text-brand">
                          Inspect <ArrowRightIcon className="h-3.5 w-3.5" />
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="grid gap-4 p-5 md:grid-cols-2 xl:grid-cols-3">
            {filteredTasks.map((task) => {
              const axisMeta = getAxisMeta(task.axis)
              const statusTone = getTaskStatusTone(task.status)
              const hasHarborPair =
                task.nop_reward !== null && task.oracle_reward !== null

              return (
                <article
                  key={task.task_id}
                  onClick={() => onSelectTask(task)}
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      onSelectTask(task)
                    }
                  }}
                  className="surface-3d surface-3d-interactive flex cursor-pointer flex-col justify-between rounded-2xl p-5"
                  style={{
                    borderLeftWidth: '4px',
                    borderLeftColor: axisMeta.color,
                  }}
                >
                  <div>
                    {/* Axis & Difficulty */}
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span
                        className="rounded-lg px-2.5 py-1 text-[13px] font-semibold"
                        style={{
                          backgroundColor: axisMeta.bgSoft,
                          color: axisMeta.color,
                        }}
                      >
                        {axisMeta.label}
                      </span>
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-[13px] font-semibold ${getDifficultyTone(
                          task.difficulty,
                        )}`}
                      >
                        {formatDifficultyLabel(task.difficulty)}
                      </span>
                    </div>

                    {/* Title + ID */}
                    <h3 className="mt-3 line-clamp-2 text-[16px] font-bold leading-snug text-text">
                      {task.title}
                    </h3>

                    <div className="mt-2 flex items-center gap-1.5">
                      <span className="truncate font-mono text-[13px] text-text-muted">
                        {task.task_id}
                      </span>
                      <button
                        type="button"
                        aria-label={`Copy ${task.task_id}`}
                        onClick={(e) => void copyId(e, task.task_id)}
                        className="rounded-md p-1 text-text-muted hover:bg-surface-muted hover:text-text"
                      >
                        <CopyIcon className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    {/* Status + Plain Verdict */}
                    <div className="mt-3">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[13px] font-semibold ${getToneClasses(
                          statusTone,
                        )}`}
                      >
                        {statusTone === 'success' ? (
                          <CheckIcon className="h-3.5 w-3.5" />
                        ) : statusTone === 'error' ? (
                          <XMarkIcon className="h-3.5 w-3.5" />
                        ) : null}
                        {formatTaskStatus(task.status)}
                      </span>
                    </div>

                    <div className="mt-3 rounded-xl border border-border bg-surface-muted/75 p-3 text-[13px]">
                      {task.status === 'harbor_passed' ? (
                        <p className="font-medium text-success">
                          Baseline fails (0.0) · Reference passes (1.0)
                        </p>
                      ) : task.reject_reason ? (
                        <p className="line-clamp-2 text-error">
                          {task.reject_reason}
                        </p>
                      ) : hasHarborPair ? (
                        <p className="text-text">
                          Baseline: {task.nop_reward} · Reference:{' '}
                          {task.oracle_reward}
                        </p>
                      ) : (
                        <p className="text-text-muted">
                          {statusTone === 'error'
                            ? 'Needs attention — open Details for logs'
                            : 'Awaiting Harbor verification'}
                        </p>
                      )}
                    </div>

                    {/* Files + Meta */}
                    {task.target_files.length > 0 && (
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {task.target_files.slice(0, 3).map((file) => (
                          <span
                            key={file}
                            className="max-w-full truncate rounded-lg bg-surface-muted px-2.5 py-1 font-mono text-[13px] text-text"
                          >
                            {file}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-[13px] text-text-muted">
                    <div className="flex flex-wrap gap-3">
                      {typeof task.fail_to_pass_count === 'number' &&
                        task.fail_to_pass_count > 0 && (
                          <span>
                            <strong className="text-text">
                              {task.fail_to_pass_count}
                            </strong>{' '}
                            new tests
                          </span>
                        )}
                      {task.mutation_total > 0 && (
                        <span>
                          <strong className="text-text">
                            {task.mutation_killed}/{task.mutation_total}
                          </strong>{' '}
                          bugs caught
                        </span>
                      )}
                      <span>
                        <strong className="text-text">
                          {task.repair_attempts}
                        </strong>{' '}
                        {task.repair_attempts === 1 ? 'fix' : 'fixes'}
                      </span>
                    </div>

                    <span className="inline-flex items-center gap-1 font-semibold text-brand">
                      Details
                      <ArrowRightIcon className="h-3.5 w-3.5" />
                    </span>
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}
