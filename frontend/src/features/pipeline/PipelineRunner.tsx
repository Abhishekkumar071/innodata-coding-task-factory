import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  createRun,
  getRun,
  getRuns,
  getHealth,
  getTasks,
  DEFAULT_BASE_COMMIT,
  subscribeToRunEvents,
  ApiRequestError,
} from '../../services/api'
import type {
  PipelineEvent,
  PipelineStage,
  TaskAxis,
  TaskSummary,
  RunSummary,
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

type TaskLaneProgress = {
  stage: DisplayStage | null
  message: string
  status: string
  error: string
  accepted: boolean | null
  reward: number | null
}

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

    type PipelineRunnerProps = {
      onRunComplete?: () => void
    }

    export default function PipelineRunner({
      onRunComplete,
    }: PipelineRunnerProps) {
  const [baseCommit, setBaseCommit] = useState(DEFAULT_BASE_COMMIT)
  const [count, setCount] = useState(5)
  const [axes, setAxes] = useState<TaskAxis[]>(
    taskAxes.map((axis) => axis.value)
  )
  const [runHarbor, setRunHarbor] = useState(true)

  const [isRunning, setIsRunning] = useState(false)
  const [runStartedAt, setRunStartedAt] = useState<string | null>(null)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const [isRestoringRun, setIsRestoringRun] = useState(true)
  const [activeStage, setActiveStage] = useState(-1)
  const [completedStages, setCompletedStages] = useState<
    DisplayStage[]
  >([])
  const [baselinePassToPass, setBaselinePassToPass] =
    useState<number | null>(null)
  const [baselineExcluded, setBaselineExcluded] =
  useState<string | null>(null)
  const [error, setError] = useState('')
  const [connectionWarning, setConnectionWarning] = useState('')
  const [isCompleted, setIsCompleted] = useState(false)
  const [runId, setRunId] = useState('')
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [latestMessage, setLatestMessage] = useState('')
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [selectedTaskIds, setSelectedTaskIds] = useState<string[]>([])
  const [isLoadingTasks, setIsLoadingTasks] = useState(false)
  const [taskProgress, setTaskProgress] = useState<Record<string, TaskLaneProgress>>({})
  const [activityEvents, setActivityEvents] = useState<PipelineEvent[]>([])
  const [isActivityFeedOpen, setIsActivityFeedOpen] = useState(false)
  const [recentRuns, setRecentRuns] = useState<RunSummary[]>([])
  const [isLoadingRecentRuns, setIsLoadingRecentRuns] = useState(true)
  const isRunTerminalRef = useRef(false)


  // Calculate elapsed time while a pipeline is running.
  useEffect(() => {
    if (!isRunning || !runStartedAt) {
      return
    }

    const updateElapsedTime = () => {
      const elapsed = Math.floor(
        (Date.now() - new Date(runStartedAt).getTime()) / 1000
      )

      setElapsedSeconds(Math.max(0, elapsed))
    }

    updateElapsedTime()

    const intervalId = window.setInterval(updateElapsedTime, 1000)

    return () => {
      window.clearInterval(intervalId)
    }
  }, [isRunning, runStartedAt])

  // Restore an existing queued or running pipeline.
  const restoreActiveRun = useCallback(async () => {
    const runs = await getRuns()

    const activeRun = runs
      .filter(
        (run) =>
          run.status === 'queued' || run.status === 'running'
      )
      .sort(
        (a, b) =>
          new Date(b.created_at).getTime() -
          new Date(a.created_at).getTime()
      )[0]

    if (!activeRun) {
      return false
    }

    setRunId(activeRun.run_id)
    setActiveRunId(activeRun.run_id)
    setRunStartedAt(activeRun.created_at)
    setElapsedSeconds(0)
    isRunTerminalRef.current = false
    setIsRunning(true)
    setIsCompleted(false)
    setActiveStage(-1)
    setCompletedStages([])
    setError('')
    setConnectionWarning('')
    setLatestMessage('Reconnected to your active pipeline run.')
        // Restore tasks belonging to the active run.
    try {
      const runTasks = await getTasks(activeRun.run_id)

      setTasks(runTasks)
      setSelectedTaskIds(
        runTasks.map((task) => task.task_id)
      )
    } catch {
      setTasks([])
      setSelectedTaskIds([])
    }
    return true
  }, [])

  // Load tasks belonging to the current pipeline run.
  const loadRunTasks = useCallback(async (currentRunId: string) => {
    setIsLoadingTasks(true)

    try {
      const runTasks = await getTasks(currentRunId)
      setTasks(runTasks)
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Unable to load generated tasks.'
      )
    } finally {
      setIsLoadingTasks(false)
    }
  }, [])

  // Load recent pipeline runs.
  const loadRecentRuns = useCallback(async () => {
    setIsLoadingRecentRuns(true)
    try {
      const runs = await getRuns()

      const sortedRuns = [...runs].sort(
        (a, b) =>
          new Date(b.created_at).getTime() -
          new Date(a.created_at).getTime()
      )

      setRecentRuns(sortedRuns.slice(0, 5))
    } catch {
      setRecentRuns([])
    } finally {
      setIsLoadingRecentRuns(false)
    }
  }, [])

  // Load recent runs when the Pipeline Runner opens.
  useEffect(() => {
    void Promise.resolve().then(() => loadRecentRuns())
  }, [loadRecentRuns])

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

  // Check for an active run when the page loads.
  useEffect(() => {
    let cancelled = false

    const checkForActiveRun = async () => {
      try {
        await restoreActiveRun()
        } catch {
          if (!cancelled) {
            setConnectionWarning(
              'Unable to check for an active run. You can retry by refreshing the page.'
            )
          }
        } finally {
        if (!cancelled) {
          setIsRestoringRun(false)
        }
      }
    }

    void checkForActiveRun()

    return () => {
      cancelled = true
    }
  }, [restoreActiveRun])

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
// Handle V2 pipeline events using documented SSE messages.
const handlePipelineEvent = useCallback(
  (event: PipelineEvent) => {
    setActivityEvents((current) => {
      if (
        current.some(
          (item) =>
            item.run_id === event.run_id &&
            item.seq === event.seq
        )
      ) {
        return current
      }

      return [...current, event].slice(-100)
    })

    setLatestMessage(event.message)
    setConnectionWarning('')
    const message = event.message.toLowerCase()
    const eventStatus =
      typeof event.data.status === 'string'
        ? event.data.status.toLowerCase()
        : ''

    if (event.stage === 'run') {
      if (message === 'started') {
        setIsRunning(true)
        setIsCompleted(false)
        setError('')
        return
      }

      if (message === 'using backup blueprints') {
        const backups = event.data.backups

        if (Array.isArray(backups)) {
          const backupIds = backups.filter(
            (item): item is string => typeof item === 'string'
          )

          setSelectedTaskIds((current) =>
            [...new Set([...current, ...backupIds])]
          )

          void loadRunTasks(event.run_id)
        }

        return
      }

      if (message === 'completed') {
        isRunTerminalRef.current = true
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
        onRunComplete?.()
        void loadRecentRuns()
      } else if (message === 'failed') {
        isRunTerminalRef.current = true
        const eventError = event.data.error
        setError(
          typeof eventError === 'string'
            ? eventError
            : 'The backend reported that this pipeline run failed.'
        )
        setConnectionWarning('')
        setIsRunning(false)
        setIsCompleted(false)
        setActiveStage(-1)
        setActiveRunId(null)
        void loadRecentRuns()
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

    // Track task-specific events independently.
    if (event.task_id) {
      const eventError = event.data.error
      const isTaskError =
        event.level === 'error' ||
        eventStatus === 'failed' ||
        eventStatus === 'error'

      const statusFromEvent =
        typeof event.data.status === 'string'
          ? event.data.status
          : ''

      const acceptedFromEvent =
        typeof event.data.accepted === 'boolean'
          ? event.data.accepted
          : null

      const rewardFromEvent =
        typeof event.data.reward === 'number'
          ? event.data.reward
          : null

      setTaskProgress((current) => {
        const previous = current[event.task_id!] ?? {
          stage: null,
          message: '',
          status: '',
          error: '',
          accepted: null,
          reward: null,
        }

        return {
          ...current,
          [event.task_id!]: {
            stage: displayStage,
            message: event.message,
            status: isTaskError
              ? statusFromEvent || 'failed'
              : statusFromEvent || previous.status,
            error: isTaskError
              ? typeof eventError === 'string'
                ? eventError
                : event.message
              : previous.error,
            accepted:
              acceptedFromEvent ?? previous.accepted,
            reward: rewardFromEvent ?? previous.reward,
          },
        }
      })

      return
    }

    // Shared pipeline errors remain separate from task errors.
    if (
      event.level === 'error' ||
      eventStatus === 'failed' ||
      eventStatus === 'error'
    ) {
      const eventError = event.data.error
      setError(
        typeof eventError === 'string'
          ? eventError
          : event.message
      )
      return
    }

    // Shared steps have specific documented completion messages.
    const sharedStepCompleted =
      (event.stage === 'analyze' &&
        message === 'repository analyzed') ||
      (event.stage === 'baseline' &&
        message === 'baseline collected') ||
      (event.stage === 'ideate' &&
        message === 'blueprints selected')

    if (sharedStepCompleted) {
      setCompletedStages((current) =>
        current.includes(displayStage)
          ? current
          : [...current, displayStage]
      )
    }

        if (
      event.stage === 'baseline' &&
      message === 'baseline collected'
    ) {
      const passToPass = event.data.pass_to_pass

      if (typeof passToPass === 'number') {
        setBaselinePassToPass(passToPass)
      }

      const excluded = event.data.excluded

      if (excluded !== undefined) {
        setBaselineExcluded(
          typeof excluded === 'string'
            ? excluded
            : JSON.stringify(excluded)
        )
      }
    }

    // Load tasks after the backend selects blueprints.
    if (
      event.stage === 'ideate' &&
      message === 'blueprints selected'
    ) {
      const selected = event.data.selected

      if (Array.isArray(selected)) {
        const taskIds = selected.filter(
          (item): item is string => typeof item === 'string'
        )

        setSelectedTaskIds(taskIds)
        void loadRunTasks(event.run_id)
      }
    }
  },
  [runHarbor, loadRunTasks, loadRecentRuns, onRunComplete]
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
      if (!isRunTerminalRef.current) {
        setConnectionWarning(
          'Live connection interrupted. Waiting for reconnection...'
          )
        }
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
          isRunTerminalRef.current = true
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
          void loadRecentRuns()
          onRunComplete?.()
        } else if (run.status === 'failed') {
          isRunTerminalRef.current = true
          setError(
            run.error ||
              'The backend reported that this pipeline run failed.'
          )
          setConnectionWarning('')
          setIsRunning(false)
          setIsCompleted(false)
          setActiveStage(-1)
          setActiveRunId(null)
          void loadRecentRuns()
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
  }, [activeRunId, runHarbor, onRunComplete, loadRecentRuns])

  // Start a pipeline run through the V2 backend API.
  const startPipeline = async (
    event: FormEvent<HTMLFormElement>
  ) => {
    event.preventDefault()

    setError('')
    setConnectionWarning('')
    setLatestMessage('')

    if (isRestoringRun || isRunning) {
      return
    }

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

    isRunTerminalRef.current = false
    setIsRunning(true)
    setRunStartedAt(new Date().toISOString())
    setElapsedSeconds(0)
    setIsCompleted(false)
    setActiveStage(-1)
    setCompletedStages([])
    setRunId('')
    setActiveRunId(null)
    setTasks([])
    setSelectedTaskIds([])
    setIsLoadingTasks(false)
    setActivityEvents([])
    setTaskProgress({})
    setBaselinePassToPass(null)
    setBaselineExcluded(null)

    try {
      const response = await createRun({
        repo: REPOSITORY,
        base_commit: baseCommit.trim().toLowerCase(),
        count,
        axes,
        run_harbor: runHarbor,
        run_mutations: false,
      })

      setRunId(response.run_id)
      setActiveRunId(response.run_id)
      setLatestMessage('Pipeline run queued successfully.')
    } catch (err) {
      // If the backend reports an existing active run (409),
      // attach to that run instead of leaving the form blocked.
      if (
        err instanceof ApiRequestError &&
        err.statusCode === 409
      ) {
        try {
          const attached = await restoreActiveRun()

          if (attached) {
            return
          }

          setError(
            'An active run already exists, but it could not be found. Please refresh and try again.'
          )
        } catch {
          setError(
            'An active run already exists, but its status could not be loaded. Please refresh and try again.'
          )
        }

        setIsRunning(false)
        return
      }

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

  const formDisabled = isRunning || isRestoringRun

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

          {isRestoringRun && (
            <div
              role="status"
              className="mb-4 rounded-xl border border-border bg-surface-muted p-3 text-sm text-text-muted"
            >
              Checking for an active pipeline run...
            </div>
          )}

          {isRunning && activeRunId && (
            <div
              role="status"
              className="mb-4 rounded-xl border border-running/20 bg-running-soft p-3 text-sm text-running"
            >
              An active run is connected. Its progress is shown here.
            </div>
          )}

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
                disabled={formDisabled}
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
                disabled={formDisabled}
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
                        formDisabled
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
                        disabled={formDisabled}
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
                formDisabled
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
                disabled={formDisabled}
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
              disabled={formDisabled}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-brand px-4 py-3.5 text-sm font-semibold text-white shadow-sm transition hover:bg-brand-hover active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isRestoringRun ? (
                'Checking for an active run...'
              ) : isRunning ? (
                <>
                  <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
                  Run in progress...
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
        <div
          className={`${cardClass} xl:sticky xl:top-28`}
          aria-live="polite"
        >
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
            {runStartedAt && (
              <div className="mt-3 flex items-center justify-between border-t border-border pt-3">
                <span className="text-sm font-medium text-text">
                  Elapsed time
                </span>
                <span className="font-mono text-sm font-semibold text-text">
                  {String(Math.floor(elapsedSeconds / 3600)).padStart(2, '0')}:
                  {String(Math.floor((elapsedSeconds % 3600) / 60)).padStart(2, '0')}:
                  {String(elapsedSeconds % 60).padStart(2, '0')}
                </span>
              </div>
            )}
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

          {/* Activity Feed */}
          <div className="mt-6 rounded-xl border border-border">
            <button
              type="button"
              onClick={() => setIsActivityFeedOpen((current) => !current)}
              aria-expanded={isActivityFeedOpen}
              className="flex w-full items-center justify-between gap-3 p-4 text-left"
            >
              <div>
                <h3 className="text-sm font-semibold text-text">
                  Activity Feed
                </h3>
                <p className="mt-1 text-xs text-text-muted">
                  Live pipeline events and updates
                </p>
              </div>

              <span className="flex items-center gap-2 text-xs text-text-muted">
                {activityEvents.length} events
                <span aria-hidden="true">
                  {isActivityFeedOpen ? '−' : '+'}
                </span>
              </span>
            </button>

            {isActivityFeedOpen && (
              <div className="max-h-80 space-y-3 overflow-y-auto border-t border-border p-4">
                {activityEvents.length === 0 ? (
                  <p className="text-xs text-text-muted">
                    No activity events yet. Events will appear here when the pipeline starts.
                  </p>
                ) : (
                  [...activityEvents].reverse().map((event) => (
                    <div
                      key={`${event.run_id}-${event.seq}`}
                      className="flex gap-3 border-b border-border pb-3 last:border-0 last:pb-0"
                    >
                      <span
                        className={`mt-1 h-2 w-2 shrink-0 rounded-full ${
                          event.level === 'error'
                            ? 'bg-error'
                            : event.level === 'warn'
                              ? 'bg-warning'
                              : 'bg-brand'
                        }`}
                      />

                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold text-text">
                            {event.stage}
                          </span>
                          <span className="text-xs text-text-muted">
                            {event.level}
                          </span>
                          <span className="ml-auto text-xs text-text-muted">
                            {new Date(event.timestamp).toLocaleTimeString()}
                          </span>
                        </div>

                        <p className="mt-1 break-words text-xs leading-5 text-text-muted">
                          {event.message}
                        </p>
                        {event.level === 'error' && (
                          <div className="mt-2 rounded-lg border border-error/20 bg-error-soft p-2">
                            {typeof event.data.error === 'string' && (
                              <p className="break-words text-xs font-medium text-error">
                                Error: {event.data.error}
                              </p>
                            )}

                            {typeof event.data.status === 'string' && (
                              <p className="mt-1 text-xs text-error">
                                Status: {event.data.status}
                              </p>
                            )}
                          </div>
                        )}
                        {event.task_id && (
                          <p className="mt-1 break-all font-mono text-xs text-text-muted">
                            Task: {event.task_id}
                          </p>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>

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
                        {stage.value === 'baseline' &&
                          isDone &&
                          (baselinePassToPass !== null ||
                            baselineExcluded !== null) && (
                            <div className="mt-3 rounded-lg border border-border bg-surface-muted p-3">
                              {baselinePassToPass !== null && (
                                <p className="text-xs text-text">
                                  Pass-to-pass tests: {' '}
                                  <span className="font-semibold">
                                    {baselinePassToPass}
                                  </span>
                                </p>
                              )}

                              {baselineExcluded !== null && (
                                <p className="mt-1 break-words text-xs text-text-muted">
                                  Excluded: {baselineExcluded}
                                </p>
                              )}
                            </div>
                          )}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
          {/* Task Swimlanes */}
          {(selectedTaskIds.length > 0 || isLoadingTasks) && (
            <div className="mt-7">
              <div className="mb-4 flex items-center justify-between">
                <h3 className="text-sm font-semibold text-text">
                  Generated Tasks
                </h3>
                <span className="text-xs text-text-muted">
                  {selectedTaskIds.length} selected
                </span>
              </div>
              {isLoadingTasks && (
                <p className="mb-3 text-xs text-text-muted">
                  Loading task details...
                </p>
              )}
              <div className="space-y-3">
                {selectedTaskIds.map((taskId) => {
                  const task = tasks.find(
                    (item) => item.task_id === taskId
                  )
                  const progress = taskProgress[taskId]
                  return (
                  <div
                    key={taskId}
                    className={`rounded-xl border p-4 ${
                      progress?.error
                        ? 'border-error/40 bg-error-soft'
                        : 'border-border bg-surface-muted'
                    }`}
                  >
                    <p className="break-all font-mono text-xs font-semibold text-text">
                      {taskId}
                    </p>
                    <div className="mt-2 flex items-center justify-between gap-2">
                      <span className="text-xs text-text-muted">
                        Task status
                      </span>
                      <span className="rounded-full bg-neutral-soft px-2.5 py-1 text-xs font-semibold text-neutral">
                        {progress?.status || task?.status || 'Awaiting task details'}
                      </span>
                    </div>

                    {progress && (
                      <div className="mt-3 space-y-2 border-t border-border pt-3">
                        {progress.stage && (
                          <p className="text-xs text-text-muted">
                            Current stage: <span className="font-medium text-text">{progress.stage}</span>
                          </p>
                        )}

                        {progress.message && (
                          <>
                            {(progress.message.startsWith('generation ') ||
                              progress.message.startsWith('LLM reply') ||
                              progress.message.startsWith('host guards') ||
                              progress.message.startsWith('revising instruction only') ||
                              progress.message.startsWith('instruction revision') ||
                              progress.message.startsWith('instruction/package guards')) && (
                              <span className="inline-flex rounded-full bg-brand-soft px-2.5 py-1 text-xs font-semibold text-brand">
                                Write task
                              </span>
                            )}

                            {(progress.message.startsWith('Stage 1 attempt') ||
                              progress.message.startsWith('Stage 1 failed') ||
                              progress.message.startsWith('Stage 1 passed')) && (
                              <span className="inline-flex rounded-full bg-success-soft px-2.5 py-1 text-xs font-semibold text-success">
                                Sandbox check
                              </span>
                            )}
                          </>
                        )}

                        {progress.message && (
                          <p className="text-xs text-text-muted">
                            {progress.message}
                          </p>
                        )}

                        {progress.error && (
                          <p className="text-xs text-red-500">
                            Error: {progress.error}
                          </p>
                        )}

                        {progress.accepted !== null && (
                          <p className="text-xs text-text-muted">
                            Accepted: {progress.accepted ? 'Yes' : 'No'}
                          </p>
                        )}

                        {progress.reward !== null && (
                          <p className="text-xs text-text-muted">
                            Reward: {progress.reward}
                          </p>
                        )}
                      </div>
                    )}

                    {!progress && task && (
                      <div className="mt-3 border-t border-border pt-3 text-xs text-text-muted">
                        Target files: {task.target_files.length}
                        {task.nop_reward !== null && (
                          <span className="ml-3">No-op reward: {task.nop_reward}</span>
                        )}
                        {task.oracle_reward !== null && (
                          <span className="ml-3">Oracle reward: {task.oracle_reward}</span>
                        )}
                      </div>
                    )}
                  </div>
                  )
                })}
              </div>
            </div>
          )}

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
              {/* Recent Runs */}
              <div className="mt-7 border-t border-border pt-6">
                <div className="mb-4 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-text">
                    Recent Runs
                  </h3>

                  <button
                    type="button"
                    onClick={() => void loadRecentRuns()}
                    disabled={isLoadingRecentRuns}
                    className="text-xs font-medium text-brand hover:underline disabled:opacity-50"
                  >
                    Refresh
                  </button>
                </div>

                {isLoadingRecentRuns ? (
                  <p className="text-xs text-text-muted">
                    Loading recent runs...
                  </p>
                ) : recentRuns.length === 0 ? (
                  <p className="rounded-xl bg-surface-muted p-4 text-xs text-text-muted">
                    No previous runs available.
                  </p>
                ) : (
                  <div className="space-y-3">
                    {recentRuns.map((run) => (
                      <div
                        key={run.run_id}
                        className="rounded-xl border border-border bg-surface-muted p-4"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono text-xs font-semibold text-text">
                            {run.run_id}
                          </span>

                          <span className="rounded-full bg-neutral-soft px-2.5 py-1 text-xs font-semibold text-neutral">
                            {run.status}
                          </span>
                        </div>

                        <div className="mt-3 grid grid-cols-2 gap-3 text-xs text-text-muted sm:grid-cols-3">
                          <p>
                            Tasks generated: {run.tasks_generated}
                          </p>
                          <p>
                            Accepted: {run.tasks_accepted}
                          </p>
                          <p>
                            Rejected: {run.tasks_rejected}
                          </p>
                        </div>

                        <div className="mt-3 border-t border-border pt-3 text-xs text-text-muted">
                          <p>Repository: {run.repo}</p>
                          <p className="mt-1">
                            Commit: {run.base_commit.slice(0, 12)}
                          </p>
                          <p className="mt-1">
                            Created: {new Date(run.created_at).toLocaleString()}
                          </p>
                        </div>

                        {run.error && (
                          <p className="mt-2 break-words text-xs text-red-500">
                            Error: {run.error}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
        </div>
    </section>
  )
}
