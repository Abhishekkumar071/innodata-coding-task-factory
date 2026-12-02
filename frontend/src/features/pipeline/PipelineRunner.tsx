
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import {
  createRun,
  getRun,
  getHealth,
  DEFAULT_BASE_COMMIT,
  subscribeToRunEvents,
} from '../../services/api'
import type {
  PipelineEvent,
  PipelineStage,
  TaskAxis,
} from '../../types/api'

const REPOSITORY = 'pallets/click'

const taskAxes: { value: TaskAxis; label: string }[] = [
  { value: 'parameter-validation', label: 'Parameter Validation' },
  { value: 'command-routing', label: 'Command Routing' },
  { value: 'formatting-termui', label: 'Formatting & TermUI' },
  { value: 'context-envvar', label: 'Context & Environment Variables' },
  { value: 'testing-completion', label: 'Testing & Completion' },
]

type DisplayStage =
  | 'analyze'
  | 'baseline'
  | 'ideate'
  | 'synthesize'
  | 'precheck'
  | 'package'
  | 'harbor_nop'
  | 'harbor_oracle'

const pipelineStages: {
  value: DisplayStage
  label: string
}[] = [
  { value: 'analyze', label: 'Analyze repository' },
  { value: 'baseline', label: 'Check baseline' },
  { value: 'ideate', label: 'Generate task ideas' },
  { value: 'synthesize', label: 'Create coding tasks' },
  { value: 'precheck', label: 'Run fast checks' },
  { value: 'package', label: 'Package tasks' },
  { value: 'harbor_nop', label: 'Harbor NOP validation' },
  { value: 'harbor_oracle', label: 'Harbor Oracle validation' },
]

const cardClass =
  'rounded-2xl border border-border bg-surface p-5 shadow-sm sm:p-6'

const inputClass =
  'w-full rounded-xl border border-border bg-white px-4 py-3 text-sm text-text outline-none transition placeholder:text-text-muted/60 hover:border-brand/40 focus:border-brand focus:ring-2 focus:ring-brand/10 disabled:cursor-not-allowed disabled:bg-surface-muted disabled:opacity-70'

const labelClass =
  'mb-2 block text-sm font-semibold text-text'

function mapPipelineEvent(
  stage: PipelineStage
): DisplayStage | null {
  switch (stage) {
    case 'analyze':
    case 'baseline':
    case 'ideate':
    case 'synthesize':
    case 'precheck':
    case 'package':
    case 'harbor_nop':
    case 'harbor_oracle':
      return stage
    default:
      return null
  }
}

export default function PipelineRunner() {
  const [baseCommit, setBaseCommit] = useState(DEFAULT_BASE_COMMIT)
  const [count, setCount] = useState(5)
  const [axes, setAxes] = useState<TaskAxis[]>(
    taskAxes.map((axis) => axis.value)
  )
  const [runHarbor, setRunHarbor] = useState(true)

  const [isRunning, setIsRunning] = useState(false)
  const [activeStage, setActiveStage] = useState(-1)
  const [completedStages, setCompletedStages] = useState<
    DisplayStage[]
  >([])

  const [error, setError] = useState('')
  const [connectionWarning, setConnectionWarning] = useState('')
  const [isCompleted, setIsCompleted] = useState(false)
  const [runId, setRunId] = useState('')
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [latestMessage, setLatestMessage] = useState('')

  // Load the pinned commit from backend health information.
  useEffect(() => {
    let cancelled = false

    const loadBaseCommit = async () => {
      try {
        const health = await getHealth()

        if (cancelled) return

        const commit = health.base_commit?.trim()

        setBaseCommit((current) =>
          current === DEFAULT_BASE_COMMIT &&
          commit &&
          /^[a-fA-F0-9]{40}$/.test(commit)
            ? commit
            : current
        )
      } catch {
        // Keep the documented fallback commit if health is unavailable.
      }
    }

    void loadBaseCommit()

    return () => {
      cancelled = true
    }
  }, [])

  const visibleStages = pipelineStages.filter(
    (stage) =>
      runHarbor ||
      (stage.value !== 'harbor_nop' &&
        stage.value !== 'harbor_oracle')
  )

  const totalStages = visibleStages.length

  const toggleAxis = (axis: TaskAxis) => {
    setAxes((current) =>
      current.includes(axis)
        ? current.filter((item) => item !== axis)
        : [...current, axis]
    )
  }

  const handleHarborChange = (checked: boolean) => {
    setRunHarbor(checked)
    setActiveStage(-1)
    setCompletedStages([])
    setIsCompleted(false)
    setError('')
    setConnectionWarning('')
    setLatestMessage('')
  }

  // Handle V2 pipeline events, including the final run event.
  const handlePipelineEvent = useCallback(
    (event: PipelineEvent) => {
      setLatestMessage(event.message)
      setConnectionWarning('')

      if (event.stage === 'run') {
        const finalMessage = event.message.toLowerCase()

        if (finalMessage === 'completed') {
          setCompletedStages(
            pipelineStages
              .filter(
                (stage) =>
                  runHarbor ||
                  (stage.value !== 'harbor_nop' &&
                    stage.value !== 'harbor_oracle')
              )
              .map((stage) => stage.value)
          )

          setActiveStage(-1)
          setIsRunning(false)
          setIsCompleted(true)
          setError('')
          setLatestMessage('Pipeline completed.')
          setActiveRunId(null)
        } else if (finalMessage === 'failed') {
          setError(
            'The backend reported that this pipeline run failed.'
          )
          setIsRunning(false)
          setIsCompleted(false)
          setActiveStage(-1)
          setActiveRunId(null)
        }

        return
      }

      const displayStage = mapPipelineEvent(event.stage)

      if (!displayStage) {
        return
      }

      const stageIndex = pipelineStages.findIndex(
        (stage) => stage.value === displayStage
      )

      setActiveStage(stageIndex)

      setCompletedStages((current) =>
        current.includes(displayStage)
          ? current
          : [...current, displayStage]
      )
    },
    [runHarbor]
  )

  // Subscribe to live Server-Sent Events.
  useEffect(() => {
    if (!activeRunId) {
      return
    }

    const eventSource = subscribeToRunEvents(
      activeRunId,
      handlePipelineEvent,
      () => {
        setConnectionWarning(
          'Live connection interrupted. Waiting for reconnection...'
        )
      },
      runHarbor
    )

    return () => {
      eventSource.close()
    }
  }, [activeRunId, handlePipelineEvent, runHarbor])

  // Poll backend for the actual run status.
  useEffect(() => {
    if (!activeRunId) {
      return
    }

    let cancelled = false
    let checking = false

    const checkRunStatus = async () => {
      if (checking || cancelled) {
        return
      }

      checking = true

      try {
        const run = await getRun(activeRunId)

        if (cancelled) {
          return
        }

        if (run.status === 'completed') {
          const finishedStages = pipelineStages
            .filter(
              (stage) =>
                runHarbor ||
                (stage.value !== 'harbor_nop' &&
                  stage.value !== 'harbor_oracle')
            )
            .map((stage) => stage.value)

          setCompletedStages(finishedStages)
          setActiveStage(-1)
          setIsRunning(false)
          setIsCompleted(true)
          setError('')
          setConnectionWarning('')
          setLatestMessage('Pipeline completed.')
          setActiveRunId(null)
        } else if (run.status === 'failed') {
          setError(
            run.error ||
              'The backend reported that this pipeline run failed.'
          )
          setIsRunning(false)
          setIsCompleted(false)
          setActiveStage(-1)
          setActiveRunId(null)
        } else {
          setConnectionWarning('')
        }
      } catch {
        if (!cancelled) {
          setConnectionWarning(
            'Unable to refresh run status. Retrying...'
          )
        }
      } finally {
        checking = false
      }
    }

    void checkRunStatus()

    const intervalId = window.setInterval(() => {
      void checkRunStatus()
    }, 2000)

    return () => {
      cancelled = true
      window.clearInterval(intervalId)
    }
  }, [activeRunId, runHarbor])

  // Start a pipeline run through the V2 backend API.
  const startPipeline = async (
    event: FormEvent<HTMLFormElement>
  ) => {
    event.preventDefault()

    setError('')
    setConnectionWarning('')
    setLatestMessage('')

    if (!/^[a-fA-F0-9]{40}$/.test(baseCommit.trim())) {
      setError('Please enter a valid 40-character Git commit SHA.')
      return
    }

    if (
      !Number.isInteger(count) ||
      count < 1 ||
      count > 15
    ) {
      setError('Task count must be between 1 and 15.')
      return
    }

    if (axes.length === 0) {
      setError('Please select at least one task axis.')
      return
    }

    setIsRunning(true)
    setIsCompleted(false)
    setActiveStage(-1)
    setCompletedStages([])
    setRunId('')
    setActiveRunId(null)

    try {
      const response = await createRun({
        repo: REPOSITORY,
        base_commit: baseCommit.trim(),
        count,
        axes,
        run_harbor: runHarbor,
        run_mutations: false,
      })

      setRunId(response.run_id)
      setActiveRunId(response.run_id)
      setLatestMessage('Pipeline run queued successfully.')
    } catch (err) {
      setIsRunning(false)

      setError(
        err instanceof Error
          ? err.message
          : 'Unable to start the pipeline. Please check the backend connection.'
      )
    }
  }

  const progress = Math.round(
    (completedStages.length / totalStages) * 100
  )

  return (
    <section className="space-y-6">
      {/* Generate Banner */}
      <div className="relative overflow-hidden rounded-2xl border border-border bg-surface p-6 sm:p-8">
        <div className="relative z-10 max-w-2xl">
          <span className="inline-flex rounded-full bg-brand-soft px-3 py-1 text-xs font-semibold text-brand">
            Coding Task Factory
          </span>

          <h2 className="mt-4 text-2xl font-bold leading-tight text-text sm:text-3xl">
            Turn pallets/click into verified coding tasks
          </h2>

          <p className="mt-3 max-w-xl text-sm leading-6 text-text-muted">
            Generate coding tasks from real repository changes, check
            them in a sandbox, and validate their quality with Harbor.
          </p>
        </div>

        {/* Task card illustration */}
        <div
          aria-hidden="true"
          className="relative mt-7 flex h-28 items-center justify-center sm:absolute sm:bottom-5 sm:right-8 sm:mt-0 sm:w-64"
        >
          <div className="absolute h-20 w-36 -rotate-12 rounded-xl border border-border bg-surface-muted shadow-sm" />

          <div className="absolute h-20 w-36 rotate-6 rounded-xl border border-border bg-surface shadow-sm">
            <div className="mt-4 h-2 w-20 rounded bg-brand-soft" />
            <div className="mt-2 h-2 w-12 rounded bg-surface-muted" />
          </div>

          <div className="relative h-20 w-36 -translate-y-1 rounded-xl border border-border bg-surface p-3 shadow-md">
            <div className="h-2 w-16 rounded bg-brand" />
            <div className="mt-3 h-2 w-24 rounded bg-surface-muted" />
            <div className="mt-2 h-2 w-16 rounded bg-surface-muted" />
            <div className="absolute bottom-3 right-3 flex h-6 w-6 items-center justify-center rounded-full bg-brand-soft text-sm font-bold text-brand">
              ✓
            </div>
          </div>
        </div>
      </div>

      {/* Main Grid */}
      <div className="grid items-start gap-6 xl:grid-cols-2">
        {/* Pipeline Configuration */}
        <form onSubmit={startPipeline} className={cardClass}>
          <div className="mb-6 flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
              <svg
                viewBox="0 0 24 24"
                fill="none"
                className="h-5 w-5"
                stroke="currentColor"
                strokeWidth="1.8"
              >
                <path
                  d="M12 3v3m0 12v3M3 12h3m12 0h3M5.64 5.64l2.12 2.12m8.48 8.48 2.12 2.12m0-12.72-2.12 2.12m-8.48 8.48-2.12 2.12"
                  strokeLinecap="round"
                />
                <circle cx="12" cy="12" r="4" />
              </svg>
            </div>
            <div>
              <h2 className="text-lg font-semibold text-text">
                Configure your run
              </h2>
              <p className="mt-1 text-sm text-text-muted">
                Choose what the task factory should generate.
              </p>
            </div>
          </div>

          <div className="space-y-5">
            {/* Repository */}
            <div>
              <label className={labelClass}>
                GitHub repository
              </label>
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-surface-muted px-4 py-3">
                <div>
                  <p className="text-sm font-semibold text-text">
                    {REPOSITORY}
                  </p>
                  <p className="mt-1 text-xs text-text-muted">
                    Version 8.5.1 · Commit cf19179
                  </p>
                </div>
                <span className="rounded-full bg-brand-soft px-2.5 py-1 text-xs font-semibold text-brand">
                  Pinned repository
                </span>
              </div>
            </div>

            {/* Base Commit */}
            <div>
              <label className={labelClass}>
                Base commit SHA
              </label>
              <input
                value={baseCommit}
                onChange={(event) => setBaseCommit(event.target.value)}
                placeholder="Enter the pinned 40-character commit SHA"
                disabled={isRunning}
                className={`${inputClass} font-mono`}
              />
              <p className="mt-2 text-xs leading-5 text-text-muted">
                The full commit SHA identifies the exact repository version
                used for this run.
              </p>
            </div>

            {/* Task Count */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <label className="text-sm font-semibold text-text">
                  Number of tasks
                </label>
                <span className="rounded-lg bg-brand-soft px-3 py-1 text-sm font-bold text-brand">
                  {count} {count === 1 ? 'task' : 'tasks'}
                </span>
              </div>
              <input
                type="range"
                min={1}
                max={15}
                step={1}
                value={count}
                onChange={(event) => setCount(Number(event.target.value))}
                disabled={isRunning}
                className="h-2 w-full cursor-pointer accent-brand disabled:cursor-not-allowed"
              />
              <div className="mt-2 flex justify-between text-xs text-text-muted">
                <span>1 task</span>
                <span>15 tasks</span>
              </div>
            </div>

            {/* Task Axes */}
            <div>
              <div className="mb-3 flex items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold text-text">
                    Task generation areas
                  </h3>
                  <p className="mt-1 text-xs text-text-muted">
                    Select the areas to cover in generated tasks.
                  </p>
                </div>
                <span className="shrink-0 text-xs font-medium text-text-muted">
                  {axes.length}/5 selected
                </span>
              </div>

              <div className="grid gap-2 sm:grid-cols-2">
                {taskAxes.map((axis) => {
                  const selected = axes.includes(axis.value)

                  return (
                    <label
                      key={axis.value}
                      className={`flex items-center gap-3 rounded-xl border p-3 transition ${
                        isRunning
                          ? 'cursor-not-allowed opacity-60'
                          : 'cursor-pointer'
                      } ${
                        selected
                          ? 'border-brand/30 bg-brand-soft/60'
                          : 'border-border bg-white hover:border-brand/30'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={selected}
                        onChange={() => toggleAxis(axis.value)}
                        disabled={isRunning}
                        className="h-4 w-4 shrink-0 accent-brand"
                      />
                      <span
                        className={`text-sm font-medium leading-5 ${
                          selected ? 'text-brand' : 'text-text'
                        }`}
                      >
                        {axis.label}
                      </span>
                    </label>
                  )
                })}
              </div>
            </div>

            {/* Harbor Validation */}
            <label
              className={`flex items-start gap-3 rounded-xl border p-4 transition ${
                isRunning
                  ? 'cursor-not-allowed opacity-60'
                  : 'cursor-pointer'
              } ${
                runHarbor
                  ? 'border-brand/30 bg-brand-soft/40'
                  : 'border-border bg-white'
              }`}
            >
              <input
                type="checkbox"
                checked={runHarbor}
                onChange={(event) =>
                  handleHarborChange(event.target.checked)
                }
                disabled={isRunning}
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand"
              />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-semibold text-text">
                  Run Harbor validation
                </span>
                <span className="mt-1 block text-xs leading-5 text-text-muted">
                  Run NOP and Oracle validation on generated tasks.
                </span>
              </span>
              <span className="rounded-full bg-surface-muted px-2.5 py-1 text-xs font-semibold text-text-muted">
                Optional
              </span>
            </label>

            {/* Error */}
            {error && (
              <div
                role="alert"
                className="rounded-xl border border-red-200 bg-error-soft p-3 text-sm text-error"
              >
                <p className="font-semibold">Unable to continue</p>
                <p className="mt-1 leading-5">{error}</p>
              </div>
            )}

            {/* Submit */}
            <button
              type="submit"
              disabled={isRunning}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-brand px-4 py-3.5 text-sm font-semibold text-white shadow-sm transition hover:bg-brand-hover active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isRunning ? (
                <>
                  <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
                  Generating tasks...
                </>
              ) : (
                <>
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    className="h-4 w-4"
                    stroke="currentColor"
                    strokeWidth="2"
                  >
                    <path
                      d="M5 12h14m-6-6 6 6-6 6"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                  Generate {count} {count === 1 ? 'task' : 'tasks'}
                </>
              )}
            </button>
          </div>
        </form>

        {/* Pipeline Progress */}
        <div className={`${cardClass} xl:sticky xl:top-28`}>
          <div className="mb-6 flex items-start justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  className="h-5 w-5"
                  stroke="currentColor"
                  strokeWidth="1.8"
                >
                  <path
                    d="M4 18V6m5 12V10m5 8V4m5 14v-6"
                    strokeLinecap="round"
                  />
                </svg>
              </div>
              <div>
                <h2 className="text-lg font-semibold text-text">
                  Run progress
                </h2>
                <p className="mt-1 text-sm text-text-muted">
                  Follow task generation and validation.
                </p>
              </div>
            </div>

            <span
              className={`shrink-0 rounded-full px-3 py-1 text-xs font-semibold ${
                isCompleted
                  ? 'bg-success-soft text-success'
                  : error
                    ? 'bg-error-soft text-error'
                    : isRunning
                      ? 'bg-running-soft text-running'
                      : 'bg-neutral-soft text-neutral'
              }`}
            >
              {isCompleted
                ? 'Completed'
                : error
                  ? 'Failed'
                  : isRunning
                    ? 'Running'
                    : 'Waiting'}
            </span>
          </div>

          {/* Run ID */}
          {runId && (
            <div className="mb-4 rounded-xl border border-border bg-surface-muted p-3">
              <p className="text-xs font-semibold text-text-muted">
                Run ID
              </p>
              <p className="mt-1 break-all font-mono text-xs text-text">
                {runId}
              </p>
            </div>
          )}

          {/* Progress Percentage */}
          <div className="rounded-xl border border-border bg-surface-muted p-4">
            <div className="mb-3 flex items-center justify-between">
              <span className="text-sm font-medium text-text">
                Overall progress
              </span>
              <span className="font-mono text-lg font-bold text-brand">
                {progress}%
              </span>
            </div>

            <div
              className="h-2 overflow-hidden rounded-full bg-border"
              role="progressbar"
              aria-valuenow={progress}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div
                className="h-full rounded-full bg-brand transition-all duration-500"
                style={{ width: `${progress}%` }}
              />
            </div>

            <p className="mt-3 text-xs text-text-muted">
              {completedStages.length} of {totalStages} stages completed
            </p>
          </div>

          {/* Connection Warning */}
          {connectionWarning && (
            <div className="mt-4 rounded-xl border border-warning/20 bg-warning-soft p-3 text-sm text-warning">
              {connectionWarning}
            </div>
          )}

          {/* Latest Backend Message */}
          {latestMessage && (
            <div className="mt-4 rounded-xl border border-border bg-white p-3">
              <p className="text-xs font-semibold text-text-muted">
                Latest update
              </p>
              <p className="mt-1 text-sm leading-5 text-text">
                {latestMessage}
              </p>
            </div>
          )}

          {/* Pipeline Stages */}
          <div className="mt-7">
            <h3 className="mb-5 text-sm font-semibold text-text">
              Generation steps
            </h3>

            <div className="space-y-0">
              {visibleStages.map((stage, index) => {
                const isDone = completedStages.includes(stage.value)
                const stageIndex = pipelineStages.findIndex(
                  (item) => item.value === stage.value
                )
                const isActive =
                  isRunning && activeStage === stageIndex
                const isLast = index === visibleStages.length - 1

                return (
                  <div key={stage.value} className="flex gap-4">
                    <div className="flex flex-col items-center">
                      <div
                        className={`z-10 flex h-9 w-9 shrink-0 items-center justify-center rounded-full border text-xs font-bold transition ${
                          isDone
                            ? 'border-success/30 bg-success-soft text-success'
                            : isActive
                              ? 'border-running/30 bg-running-soft text-running'
                              : 'border-border bg-surface-muted text-text-muted'
                        }`}
                      >
                        {isDone ? (
                          '✓'
                        ) : isActive ? (
                          <span className="h-3 w-3 animate-spin rounded-full border-2 border-running/30 border-t-running" />
                        ) : (
                          String(index + 1).padStart(2, '0')
                        )}
                      </div>

                      {!isLast && (
                        <div
                          className={`min-h-8 w-px ${
                            isDone ? 'bg-success/30' : 'bg-border'
                          }`}
                        />
                      )}
                    </div>

                    <div className="min-w-0 flex-1 pb-7">
                      <p
                        className={`text-sm font-semibold ${
                          isDone
                            ? 'text-success'
                            : isActive
                              ? 'text-running'
                              : 'text-text'
                        }`}
                      >
                        {stage.label}
                      </p>

                      <p className="mt-1 text-xs text-text-muted">
                        {isDone
                          ? 'Completed'
                          : isActive
                            ? 'In progress'
                            : 'Waiting'}
                      </p>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>

          {/* Completion Message */}
          {isCompleted && (
            <div className="mt-2 rounded-xl border border-success/20 bg-success-soft p-4">
              <p className="text-sm font-semibold text-success">
                Pipeline completed successfully.
              </p>
              <p className="mt-1 text-xs leading-5 text-success">
                The backend has reported that this run is completed.
                You can review the generated tasks in the Tasks section.
              </p>
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
