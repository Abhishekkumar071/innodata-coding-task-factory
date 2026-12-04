
import { useMemo, useState } from 'react'
import type { TaskSummary, TaskAxis } from '../../types/api'

interface VariationsTableProps {
  tasks: TaskSummary[]
  isLoading: boolean
  error: string | null
  onRefresh: () => void
  onSelectTask: (task: TaskSummary) => void
}

const axisLabels: Record<TaskAxis, string> = {
  'parameter-validation': 'Parameter Validation',
  'command-routing': 'Command Routing',
  'formatting-termui': 'Formatting & TermUI',
  'context-envvar': 'Context & Environment',
  'testing-completion': 'Testing & Completion',
}

const taskAxes: { value: TaskAxis; label: string }[] = [
  { value: 'parameter-validation', label: 'Parameter Validation' },
  { value: 'command-routing', label: 'Command Routing' },
  { value: 'formatting-termui', label: 'Formatting & TermUI' },
  { value: 'context-envvar', label: 'Context & Environment' },
  { value: 'testing-completion', label: 'Testing & Completion' },
]

function getDifficultyStyle(difficulty: TaskSummary['difficulty']) {
  switch (difficulty) {
    case 'easy':
      return 'bg-[var(--success-soft)] text-[var(--success)]'
    case 'medium':
      return 'bg-[var(--warning-soft)] text-[var(--warning)]'
    case 'hard':
      return 'bg-[var(--error-soft)] text-[var(--error)]'
    default:
      return 'bg-surface-muted text-text-muted'
  }
}

function getStatusStyle(status: TaskSummary['status']) {
  switch (status) {
    case 'proposed':
    case 'synthesized':
      return 'bg-[var(--running-soft)] text-[var(--running)]'
    case 'precheck_passed':
    case 'packaged':
    case 'harbor_passed':
      return 'bg-[var(--success-soft)] text-[var(--success)]'
    case 'precheck_failed':
    case 'harbor_failed':
    case 'rejected':
      return 'bg-[var(--error-soft)] text-[var(--error)]'
    default:
      return 'bg-surface-muted text-text-muted'
  }
}

function formatStatus(status: TaskSummary['status']) {
  const labels: Partial<Record<TaskSummary['status'], string>> = {
    proposed: 'Proposed',
    synthesized: 'Generated',
    precheck_passed: 'Fast checks passed',
    precheck_failed: 'Fast checks failed',
    packaged: 'Packaged',
    harbor_passed: 'Harbor validated',
    harbor_failed: 'Harbor validation failed',
    rejected: 'Rejected',
  }

  return labels[status] ?? status.replaceAll('_', ' ')
}

function formatReward(reward: number | null) {
  return reward === null ? 'Pending' : `${(reward * 100).toFixed(0)}%`
}

function RewardValue({
  label,
  reward,
}: {
  label: string
  reward: number | null
}) {
  return (
    <div className="rounded-xl border border-border bg-surface-muted p-3">
      <p className="text-xs text-text-muted">{label}</p>
      <p className="mt-1 text-sm font-semibold text-text">
        {formatReward(reward)}
      </p>
    </div>
  )
}

export default function VariationsTable({
  tasks,
  isLoading,
  error,
  onRefresh,
  onSelectTask,
}: VariationsTableProps) {
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<
    TaskSummary['status'] | 'all'
  >('all')
  const [axisFilter, setAxisFilter] = useState<TaskAxis | 'all'>('all')

  const verifiedTasks = tasks.filter(
  (task) => task.status === 'harbor_passed',
).length

const totalAxes = new Set(tasks.map((task) => task.axis)).size

const coveredAxes = new Set(tasks.map((task) => task.axis))

const totalRepairs = tasks.reduce(
  (total, task) => total + task.repair_attempts,
  0,
)

const averageRepairs =
  tasks.length > 0 ? (totalRepairs / tasks.length).toFixed(1) : '0'

const totalMutations = tasks.reduce(
  (total, task) => total + task.mutation_total,
  0,
)

const totalMutationsKilled = tasks.reduce(
  (total, task) => total + task.mutation_killed,
  0,
)

const mutationKillRate =
  totalMutations > 0
    ? `${((totalMutationsKilled / totalMutations) * 100).toFixed(0)}%`
    : 'N/A'

  const statusOptions = useMemo(
    () => [...new Set(tasks.map((task) => task.status))],
    [tasks],
  )

  const filteredTasks = useMemo(() => {
    const query = search.trim().toLowerCase()

    return tasks.filter((task) => {
      const matchesSearch =
        !query ||
        task.title.toLowerCase().includes(query) ||
        task.task_id.toLowerCase().includes(query) ||
        task.run_id.toLowerCase().includes(query) ||
        task.target_files.some((file) =>
          file.toLowerCase().includes(query),
        )

      const matchesStatus =
        statusFilter === 'all' || task.status === statusFilter

      const matchesAxis =
        axisFilter === 'all' || task.axis === axisFilter

      return matchesSearch && matchesStatus && matchesAxis
    })
  }, [tasks, search, statusFilter, axisFilter])

  const summaryCards = [
    {
      label: 'Verified tasks',
      value: verifiedTasks,
      description: 'Tasks that passed Harbor validation',
      icon: 'V',
      iconStyle: 'bg-[var(--success-soft)] text-[var(--success)]',
    },
    {
      label: 'Area coverage',
      value: `${totalAxes}/5`,
      description: 'Different task generation areas covered',
      icon: 'A',
      iconStyle: 'bg-[var(--running-soft)] text-[var(--running)]',
    },
    {
      label: 'Mutation kill rate',
      value: mutationKillRate,
      description: `${totalMutationsKilled} killed out of ${totalMutations} mutants`,
      icon: 'M',
      iconStyle: 'bg-brand-soft text-brand',
    },
    {
      label: 'Average fix attempts',
      value: averageRepairs,
      description: 'Average repair attempts per task',
      icon: 'R',
      iconStyle: 'bg-[var(--warning-soft)] text-[var(--warning)]',
    },
  ]

  const clearFilters = () => {
    setSearch('')
    setStatusFilter('all')
    setAxisFilter('all')
  }

  return (
    <section className="space-y-6">
      {/* Page Introduction */}
      <div>
        <h1 className="text-2xl font-bold text-text">
          Generated tasks
        </h1>
        <p className="mt-2 text-sm leading-6 text-text-muted">
          Review generated coding tasks, their validation status and
          quality results.
        </p>
      </div>

      {/* Summary Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {summaryCards.map((card) => (
          <div
            key={card.label}
            className="rounded-2xl border border-border bg-surface p-5 shadow-sm transition hover:border-brand/30"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-text-muted">
                  {card.label}
                </p>
                <p className="mt-3 font-mono text-3xl font-bold text-text">
                  {card.value}
                </p>
              </div>

              <div
                className={`flex h-11 w-11 items-center justify-center rounded-xl text-sm font-bold ${card.iconStyle}`}
              >
                {card.icon}
              </div>
            </div>

            <p className="mt-4 border-t border-border pt-3 text-xs text-text-muted">
              {card.description}
            </p>
          </div>
        ))}
      </div>
      {/* Axis Coverage */}
      <div className="rounded-2xl border border-border bg-surface p-5 shadow-sm">
        <div>
          <h2 className="text-base font-semibold text-text">
            Five-axis coverage
          </h2>
          <p className="mt-1 text-sm text-text-muted">
            Track which coding areas have generated tasks.
          </p>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {taskAxes.map((axis) => {
            const isCovered = coveredAxes.has(axis.value)

            return (
              <div
                key={axis.value}
                className="flex items-center gap-2 rounded-xl border border-border bg-surface-muted p-3"
              >
                <span
                  className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                    isCovered
                      ? 'bg-[var(--success-soft)] text-[var(--success)]'
                      : 'bg-surface text-text-muted'
                  }`}
                  aria-label={isCovered ? 'Covered' : 'Not covered'}
                >
                  {isCovered ? '✓' : '—'}
                </span>

                <span className="text-xs font-medium text-text">
                  {axis.label}
                </span>
              </div>
            )
          })}
        </div>
      </div>
      {/* Task Collection */}
      <div className="overflow-hidden rounded-2xl border border-border bg-surface shadow-sm">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-5 sm:px-6">
          <div>
            <h2 className="text-lg font-semibold text-text">
              Task collection
            </h2>
            <p className="mt-1 text-sm text-text-muted">
              Browse and inspect tasks generated by the pipeline.
            </p>
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={isLoading}
            className="inline-flex items-center gap-2 rounded-xl border border-border bg-white px-4 py-2.5 text-sm font-medium text-text transition hover:border-brand/40 hover:bg-brand-soft disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span aria-hidden="true">↻</span>
            {isLoading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>

        {/* Search and Filters */}
        <div className="grid gap-3 border-b border-border bg-surface-muted/50 p-5 sm:grid-cols-2 lg:grid-cols-[minmax(220px,1fr)_190px_210px] sm:px-6">
          <div>
            <label
              htmlFor="task-search"
              className="mb-2 block text-xs font-semibold text-text-muted"
            >
              Search tasks
            </label>
            <input
              id="task-search"
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search title, ID or file..."
              className="w-full rounded-xl border border-border bg-white px-3.5 py-2.5 text-sm text-text outline-none transition placeholder:text-text-muted/60 focus:border-brand focus:ring-2 focus:ring-brand/10"
            />
          </div>

          <div>
            <label
              htmlFor="task-status-filter"
              className="mb-2 block text-xs font-semibold text-text-muted"
            >
              Filter by status
            </label>
            <select
              id="task-status-filter"
              value={statusFilter}
              onChange={(event) =>
                setStatusFilter(
                  event.target.value as TaskSummary['status'] | 'all',
                )
              }
              className="w-full rounded-xl border border-border bg-white px-3.5 py-2.5 text-sm text-text outline-none focus:border-brand focus:ring-2 focus:ring-brand/10"
            >
              <option value="all">All statuses</option>
              {statusOptions.map((status) => (
                <option key={status} value={status}>
                  {formatStatus(status)}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="task-axis-filter"
              className="mb-2 block text-xs font-semibold text-text-muted"
            >
              Filter by area
            </label>
            <select
              id="task-axis-filter"
              value={axisFilter}
              onChange={(event) =>
                setAxisFilter(event.target.value as TaskAxis | 'all')
              }
              className="w-full rounded-xl border border-border bg-white px-3.5 py-2.5 text-sm text-text outline-none focus:border-brand focus:ring-2 focus:ring-brand/10"
            >
              <option value="all">All areas</option>
              {taskAxes.map((axis) => (
                <option key={axis.value} value={axis.value}>
                  {axis.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Result Count */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-4 sm:px-6">
          <p className="text-sm text-text-muted">
            Showing{' '}
            <span className="font-semibold text-text">
              {filteredTasks.length}
            </span>{' '}
            of{' '}
            <span className="font-semibold text-text">
              {tasks.length}
            </span>{' '}
            tasks
          </p>

          {(search || statusFilter !== 'all' || axisFilter !== 'all') && (
            <button
              type="button"
              onClick={clearFilters}
              className="text-xs font-semibold text-brand hover:text-brand-hover"
            >
              Clear filters
            </button>
          )}
        </div>

        {/* Loading State */}
        {isLoading ? (
          <div className="grid gap-4 p-5 md:grid-cols-2 sm:p-6">
            {Array.from({ length: 4 }).map((_, index) => (
              <div
                key={index}
                className="animate-pulse rounded-2xl border border-border p-5"
              >
                <div className="h-4 w-2/3 rounded bg-surface-muted" />
                <div className="mt-4 h-3 w-1/3 rounded bg-surface-muted" />
                <div className="mt-7 h-12 rounded-xl bg-surface-muted" />
                <div className="mt-4 h-3 w-1/2 rounded bg-surface-muted" />
              </div>
            ))}
          </div>
        ) : error ? (
          /* Error State */
          <div className="p-10 text-center">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-[var(--error-soft)] text-xl text-[var(--error)]">
              !
            </div>
            <h3 className="mt-4 text-base font-semibold text-text">
              Unable to load tasks
            </h3>
            <p className="mx-auto mt-2 max-w-lg break-words text-sm leading-6 text-text-muted">
              {error}
            </p>
            <button
              type="button"
              onClick={onRefresh}
              className="mt-5 rounded-xl bg-brand px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-brand-hover"
            >
              Try again
            </button>
          </div>
        ) : tasks.length === 0 ? (
          /* Empty State */
          <div className="p-10 text-center">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-brand-soft text-xl font-semibold text-brand">
              +
            </div>
            <h3 className="mt-4 text-base font-semibold text-text">
              No tasks available yet
            </h3>
            <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-text-muted">
              Generated tasks will appear here after a pipeline run.
              Start a new run from the Generate page.
            </p>
          </div>
        ) : filteredTasks.length === 0 ? (
          /* No Filter Results */
          <div className="p-10 text-center">
            <h3 className="text-base font-semibold text-text">
              No matching tasks
            </h3>
            <p className="mt-2 text-sm text-text-muted">
              Try changing your search or selected filters.
            </p>
            <button
              type="button"
              onClick={clearFilters}
              className="mt-4 text-sm font-semibold text-brand hover:text-brand-hover"
            >
              Clear filters
            </button>
          </div>
        ) : (
          /* Task Cards */
          <div className="grid gap-4 p-5 md:grid-cols-2 sm:p-6">
            {filteredTasks.map((task) => (
              <article
                key={task.task_id}
                className="flex min-w-0 flex-col rounded-2xl border border-border bg-white p-5 transition hover:border-brand/40 hover:shadow-sm"
              >
                {/* Card Header */}
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="break-all font-mono text-xs text-text-muted">
                      {task.task_id}
                    </p>
                    <h3 className="mt-2 break-words text-base font-semibold leading-6 text-text">
                      {task.title}
                    </h3>
                  </div>

                  <span
                    className={`shrink-0 rounded-full px-3 py-1 text-xs font-semibold capitalize ${getDifficultyStyle(task.difficulty)}`}
                  >
                    {task.difficulty}
                  </span>
                </div>

                {/* Axis and Status */}
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <span className="rounded-lg bg-brand-soft px-2.5 py-1.5 text-xs font-medium text-brand">
                    {axisLabels[task.axis]}
                  </span>

                  <span
                    className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold ${getStatusStyle(task.status)}`}
                  >
                    {formatStatus(task.status)}
                  </span>
                </div>

                {/* Target Files */}
                <div className="mt-5">
                  <p className="text-xs font-semibold text-text-muted">
                    Target files
                  </p>

                  {task.target_files.length > 0 ? (
                    <ul className="mt-2 space-y-1.5">
                      {task.target_files.map((file) => (
                        <li
                          key={file}
                          className="break-all rounded-lg bg-surface-muted px-3 py-2 font-mono text-xs leading-5 text-text"
                        >
                          {file}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-2 text-sm text-text-muted">
                      No target files provided
                    </p>
                  )}
                </div>

                {/* Quality Information */}
                <div className="mt-5 grid grid-cols-2 gap-2">
                  <RewardValue
                    label="NOP reward"
                    reward={task.nop_reward}
                  />
                  <RewardValue
                    label="Oracle reward"
                    reward={task.oracle_reward}
                  />
                </div>

                {/* Additional Metrics */}
                <div className="mt-4 grid grid-cols-2 gap-3 border-t border-border pt-4">
                  <div>
                    <p className="text-xs text-text-muted">
                      Repair attempts
                    </p>
                    <p className="mt-1 text-sm font-semibold text-text">
                      {task.repair_attempts}
                    </p>
                  </div>

                  <div>
                    <p className="text-xs text-text-muted">
                      Mutations killed
                    </p>
                    <p className="mt-1 text-sm font-semibold text-text">
                      {task.mutation_killed}/{task.mutation_total}
                    </p>
                  </div>
                </div>

                {/* Run ID */}
                <div className="mt-4">
                  <p className="text-xs text-text-muted">Run ID</p>
                  <p
                    className="mt-1 break-all font-mono text-xs text-text-muted"
                    title={task.run_id}
                  >
                    {task.run_id}
                  </p>
                </div>

                {/* Inspect Action */}
                <button
                  type="button"
                  onClick={() => onSelectTask(task)}
                  className="mt-5 flex w-full items-center justify-center gap-2 rounded-xl bg-brand px-4 py-3 text-sm font-semibold text-white transition hover:bg-brand-hover"
                >
                  Inspect task
                  <span aria-hidden="true">→</span>
                </button>
              </article>
            ))}
          </div>
        )}

        {/* Footer */}
        {!isLoading && !error && tasks.length > 0 && (
          <div className="border-t border-border px-5 py-4 sm:px-6">
            <p className="text-xs text-text-muted">
              Task information is displayed from the backend response.
            </p>
          </div>
        )}
      </div>
    </section>
  )
}
