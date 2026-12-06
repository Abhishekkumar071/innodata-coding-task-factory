import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  createRun,
  getRun,
  getRuns,
  getTasks,
  DEFAULT_BASE_COMMIT,
  subscribeToRunEvents,
  ApiRequestError,
} from '../../services/api'
import type {
  HealthResponse,
  PipelineEvent,
  RunSummary,
  TaskAxis,
  TaskSummary,
} from '../../types/api'
import heroBannerImg from '../../assets/3d/hero-control-room-banner.jpg'
import harborTrophyImg from '../../assets/3d/harbor-verified-trophy-3d.jpg'
import dockerCubeImg from '../../assets/3d/docker-sandbox-cube-3d.jpg'
import CircularPipelineStage from './CircularPipelineStage'
import { ORBIT_STAGES, type OrbitStageSlug } from './orbitStages'
import {
  AlertIcon,
  ArrowRightIcon,
  CheckIcon,
  ChevronDownIcon,
  ClockIcon,
  CopyIcon,
  EditIcon,
  LockIcon,
  PlayIcon,
  RefreshIcon,
} from '../../components/Icons'
import {
  AXIS_LIST,
  formatDurationSeconds,
  formatRelativeTime,
  formatTaskStatus,
  getAxisMeta,
  getTaskStatusTone,
  getToneClasses,
} from '../../utils/taskHelpers'

const REPOSITORY = 'pallets/click' as const

export interface LiveRunBannerState {
  runId: string
  isRunning: boolean
  elapsedSeconds: number
  progressPercent: number
  activeLabel: string
}

type StepStatus = 'idle' | 'running' | 'done' | 'failed'

interface TaskLaneProgress {
  steps: {
    synthesize: StepStatus
    precheck: StepStatus
    package: StepStatus
    harbor_nop: StepStatus
    harbor_oracle: StepStatus
  }
  message: string
  status: string
  error: string
  nopReward: number | null
  oracleReward: number | null
  nopAccepted: boolean | null
  oracleAccepted: boolean | null
}

function emptyLane(): TaskLaneProgress {
  return {
    steps: {
      synthesize: 'idle',
      precheck: 'idle',
      package: 'idle',
      harbor_nop: 'idle',
      harbor_oracle: 'idle',
    },
    message: '',
    status: '',
    error: '',
    nopReward: null,
    oracleReward: null,
    nopAccepted: null,
    oracleAccepted: null,
  }
}

function summarizeLaneError(raw: string): string {
  const text = raw.trim()
  if (!text) return ''
  const errLineMatch = text.match(/^\s*E\s+(.+)$/m)
  const strippedPrefix = text
    .replace(
      /^[a-z0-9-]+:\s*no candidate passed Stage 1 and the package guards after \d+ generation\(s\)\s*-\s*/i,
      '',
    )
    .trim()
  const withoutTrace = strippedPrefix.split(/\n?---\s*failure of\b/i)[0].trim()
  const cleanFirst = withoutTrace.replace(/\s+/g, ' ')
  const summary = errLineMatch
    ? `${cleanFirst.slice(0, 125)}${cleanFirst.length > 125 ? '...' : ''} (${errLineMatch[1].trim()})`
    : cleanFirst
  return summary.length > 195 ? `${summary.slice(0, 192)}...` : summary
}

interface PipelineRunnerProps {
  health: HealthResponse | null
  onRunComplete?: () => void
  onOpenTasks?: (runId?: string) => void
  onInspectTaskById?: (taskId: string) => void
  onLiveStateChange?: (state: LiveRunBannerState) => void
  onNotify?: (message: string, tone?: 'success' | 'error' | 'info') => void
}

const LANE_CHIPS: Array<{
  key: keyof TaskLaneProgress['steps']
  label: string
  requiresHarbor?: boolean
}> = [
  { key: 'synthesize', label: 'Write task' },
  { key: 'precheck', label: 'Sandbox check' },
  { key: 'package', label: 'Package' },
  { key: 'harbor_nop', label: 'Baseline 0.0', requiresHarbor: true },
  { key: 'harbor_oracle', label: 'Reference 1.0', requiresHarbor: true },
]

export default function PipelineRunner({
  health,
  onRunComplete,
  onOpenTasks,
  onInspectTaskById,
  onLiveStateChange,
  onNotify,
}: PipelineRunnerProps) {
  const pinnedCommit = health?.base_commit?.trim() || DEFAULT_BASE_COMMIT
  const releaseTag = health?.release_tag || '8.5.1'

  const [customCommit, setCustomCommit] = useState<string | null>(null)
  const baseCommit = customCommit ?? pinnedCommit
  const [editingCommit, setEditingCommit] = useState(false)
  const [count, setCount] = useState(5)
  const [axes, setAxes] = useState<TaskAxis[]>(AXIS_LIST.map((a) => a.slug))
  const [runHarbor, setRunHarbor] = useState(true)
  const [runMutations, setRunMutations] = useState(false)

  // Live view opens automatically when generation starts or resumes
  const [viewMode, setViewMode] = useState<'setup' | 'cockpit'>('setup')

  const [isRunning, setIsRunning] = useState(false)
  const [runStartedAt, setRunStartedAt] = useState<string | null>(null)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const [isRestoringRun, setIsRestoringRun] = useState(true)

  const [sharedCompleted, setSharedCompleted] = useState<
    Partial<Record<'analyze' | 'baseline' | 'ideate', boolean>>
  >({})
  const [sharedActive, setSharedActive] = useState<
    Partial<Record<'analyze' | 'baseline' | 'ideate', boolean>>
  >({})
  const [sharedFailed, setSharedFailed] = useState<
    Partial<Record<'analyze' | 'baseline' | 'ideate', boolean>>
  >({})
  const [stageNotes, setStageNotes] = useState<
    Partial<Record<OrbitStageSlug, string>>
  >({})

  const [baselinePassToPass, setBaselinePassToPass] = useState<number | null>(
    null,
  )
  const [baselineExcluded, setBaselineExcluded] = useState<number | null>(null)

  const [error, setError] = useState('')
  const [connectionWarning, setConnectionWarning] = useState('')
  const [isCompleted, setIsCompleted] = useState(false)
  const [runId, setRunId] = useState('')
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [latestMessage, setLatestMessage] = useState('')
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [selectedTaskIds, setSelectedTaskIds] = useState<string[]>([])
  const [isLoadingTasks, setIsLoadingTasks] = useState(false)
  const [taskProgress, setTaskProgress] = useState<
    Record<string, TaskLaneProgress>
  >({})
  const [activityEvents, setActivityEvents] = useState<PipelineEvent[]>([])
  const [isActivityFeedOpen, setIsActivityFeedOpen] = useState(false)
  const [onlyIssuesInFeed, setOnlyIssuesInFeed] = useState(false)
  const [recentRuns, setRecentRuns] = useState<RunSummary[]>([])
  const [isLoadingRecentRuns, setIsLoadingRecentRuns] = useState(true)

  const isRunTerminalRef = useRef(false)
  const cockpitRef = useRef<HTMLDivElement | null>(null)

  // Elapsed timer during active run
  useEffect(() => {
    if (!isRunning || !runStartedAt) return

    const tick = () => {
      const elapsed = Math.floor(
        (Date.now() - new Date(runStartedAt).getTime()) / 1000,
      )
      setElapsedSeconds(Math.max(0, elapsed))
    }

    tick()
    const id = window.setInterval(tick, 1000)
    return () => window.clearInterval(id)
  }, [isRunning, runStartedAt])

  const loadRunTasks = async (targetRunId: string) => {
    setIsLoadingTasks(true)
    try {
      const runTasks = await getTasks(targetRunId)
      setTasks(runTasks)
    } catch {
      // Non-fatal mid-run: SSE remains primary
    } finally {
      setIsLoadingTasks(false)
    }
  }

  const loadRecentRuns = async () => {
    setIsLoadingRecentRuns(true)
    try {
      const runs = await getRuns()
      const sorted = [...runs].sort(
        (a, b) =>
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
      )
      setRecentRuns(sorted.slice(0, 6))
    } catch {
      setRecentRuns([])
    } finally {
      setIsLoadingRecentRuns(false)
    }
  }

  const applyActiveRun = async (
    runs: RunSummary[],
    cancelledRef?: { cancelled: boolean },
  ) => {
    const activeRun = runs
      .filter((run) => run.status === 'queued' || run.status === 'running')
      .sort(
        (a, b) =>
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
      )[0]

    if (!activeRun || cancelledRef?.cancelled) return false

    isRunTerminalRef.current = false
    setRunId(activeRun.run_id)
    setActiveRunId(activeRun.run_id)
    setRunStartedAt(activeRun.created_at)
    setIsRunning(true)
    setIsCompleted(false)
    setError('')
    setConnectionWarning('')
    setLatestMessage('Connected to active pipeline run.')
    setViewMode('cockpit')

    try {
      const runTasks = await getTasks(activeRun.run_id)
      if (!cancelledRef?.cancelled) {
        setTasks(runTasks)
        if (runTasks.length > 0) {
          setSelectedTaskIds(runTasks.map((t) => t.task_id))
        }
      }
    } catch {
      if (!cancelledRef?.cancelled) setTasks([])
    }

    return true
  }

  const restoreActiveRun = async () => {
    const runs = await getRuns()
    return applyActiveRun(runs)
  }

  const applyActiveRunRef = useRef(applyActiveRun)
  useEffect(() => {
    applyActiveRunRef.current = applyActiveRun
  })

  useEffect(() => {
    const state = { cancelled: false }

    getRuns()
      .then((runs) => {
        if (state.cancelled) return
        const sorted = [...runs].sort(
          (a, b) =>
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
        )
        setRecentRuns(sorted.slice(0, 6))
        return applyActiveRunRef.current(runs, state)
      })
      .catch(() => {
        if (!state.cancelled) {
          setRecentRuns([])
          setConnectionWarning(
            'Unable to reach backend to check for an active run.',
          )
        }
      })
      .finally(() => {
        if (!state.cancelled) {
          setIsLoadingRecentRuns(false)
          setIsRestoringRun(false)
        }
      })

    return () => {
      state.cancelled = true
    }
  }, [])

  const visibleStages = useMemo(
    () =>
      ORBIT_STAGES.filter(
        (stage) =>
          runHarbor ||
          (stage.slug !== 'harbor_nop' && stage.slug !== 'harbor_oracle'),
      ),
    [runHarbor],
  )

  const handlePipelineEvent = (event: PipelineEvent) => {
      setActivityEvents((current) => {
        if (
          current.some(
            (item) => item.run_id === event.run_id && item.seq === event.seq,
          )
        ) {
          return current
        }
        return [...current, event].slice(-150)
      })

      setLatestMessage(event.message)
      setConnectionWarning('')
      const msg = event.message.toLowerCase()
      const dataStatus =
        typeof event.data.status === 'string'
          ? event.data.status.toLowerCase()
          : ''

      if (event.stage === 'run') {
        if (msg === 'started' || msg === 'resumed') {
          setIsRunning(true)
          setIsCompleted(false)
          setError('')
          return
        }

        if (msg === 'using backup blueprints') {
          const backups = event.data.backups
          if (Array.isArray(backups)) {
            const ids = backups.filter((x): x is string => typeof x === 'string')
            setSelectedTaskIds((curr) => [...new Set([...curr, ...ids])])
            void loadRunTasks(event.run_id)
          }
          return
        }

        if (msg === 'completed') {
          isRunTerminalRef.current = true
          setSharedCompleted({
            analyze: true,
            baseline: true,
            ideate: true,
          })
          setSharedActive({})
          setIsRunning(false)
          setIsCompleted(true)
          setError('')
          setLatestMessage('Pipeline run completed.')
          setActiveRunId(null)
          void loadRunTasks(event.run_id)
          onRunComplete?.()
          void loadRecentRuns()
          return
        }

        if (msg === 'failed') {
          isRunTerminalRef.current = true
          const eventError = event.data.error
          setError(
            typeof eventError === 'string'
              ? eventError
              : 'The backend reported that this pipeline run failed.',
          )
          setConnectionWarning('')
          setIsRunning(false)
          setIsCompleted(false)
          setSharedActive({})
          setActiveRunId(null)
          void loadRunTasks(event.run_id)
          void loadRecentRuns()
          return
        }

        return
      }

      // Update per-stage descriptive note
      if (event.stage !== 'mutate') {
        setStageNotes((prev) => ({
          ...prev,
          [event.stage as OrbitStageSlug]: event.task_id
            ? `${event.task_id}: ${event.message}`
            : event.message,
        }))
      }

      // Shared run-level stages (1..3)
      if (!event.task_id) {
        if (
          event.level === 'error' ||
          dataStatus === 'failed' ||
          dataStatus === 'error'
        ) {
          if (
            event.stage === 'analyze' ||
            event.stage === 'baseline' ||
            event.stage === 'ideate'
          ) {
            const sharedKey = event.stage
            setSharedFailed((prev) => ({ ...prev, [sharedKey]: true }))
            setSharedActive((prev) => ({ ...prev, [sharedKey]: false }))
          }
          const eventError = event.data.error
          setError(
            typeof eventError === 'string' ? eventError : event.message,
          )
          return
        }

        if (event.stage === 'analyze') {
          if (msg === 'repository analyzed') {
            setSharedActive((p) => ({ ...p, analyze: false }))
            setSharedCompleted((p) => ({ ...p, analyze: true }))
          } else {
            setSharedActive((p) => ({ ...p, analyze: true }))
          }
          return
        }

        if (event.stage === 'baseline') {
          if (
            msg === 'baseline collected' ||
            msg.startsWith('baseline reused')
          ) {
            setSharedActive((p) => ({ ...p, analyze: false, baseline: false }))
            setSharedCompleted((p) => ({
              ...p,
              analyze: true,
              baseline: true,
            }))
            if (typeof event.data.pass_to_pass === 'number') {
              setBaselinePassToPass(event.data.pass_to_pass)
            }
            if (typeof event.data.excluded === 'number') {
              setBaselineExcluded(event.data.excluded)
            }
          } else {
            setSharedActive((p) => ({ ...p, analyze: false, baseline: true }))
            setSharedCompleted((p) => ({ ...p, analyze: true }))
          }
          return
        }

        if (event.stage === 'ideate') {
          if (
            msg === 'blueprints selected' ||
            msg === 'blueprints accepted' ||
            msg === 'blueprints reused from checkpoint'
          ) {
            setSharedActive((p) => ({
              ...p,
              analyze: false,
              baseline: false,
              ideate: false,
            }))
            setSharedCompleted({
              analyze: true,
              baseline: true,
              ideate: true,
            })

            if (Array.isArray(event.data.selected)) {
              const ids = event.data.selected.filter(
                (item): item is string => typeof item === 'string',
              )
              if (ids.length > 0) {
                setSelectedTaskIds((curr) => [...new Set([...curr, ...ids])])
                void loadRunTasks(event.run_id)
              }
            }
          } else {
            setSharedActive((p) => ({
              ...p,
              analyze: false,
              baseline: false,
              ideate: true,
            }))
            setSharedCompleted((p) => ({
              ...p,
              analyze: true,
              baseline: true,
            }))
          }
          return
        }
        return
      }

      // Per-task stages (4..8 + mutate)
      const taskId = event.task_id
      const eventError = event.data.error
      const isTaskError =
        event.level === 'error' ||
        dataStatus === 'failed' ||
        dataStatus === 'error' ||
        dataStatus === 'precheck_failed' ||
        dataStatus === 'harbor_failed' ||
        dataStatus === 'rejected'

      setSelectedTaskIds((curr) =>
        curr.includes(taskId) ? curr : [...curr, taskId],
      )

      setTaskProgress((current) => {
        const prev = current[taskId] ?? emptyLane()
        const steps = { ...prev.steps }
        let nopReward = prev.nopReward
        let oracleReward = prev.oracleReward
        let nopAccepted = prev.nopAccepted
        let oracleAccepted = prev.oracleAccepted

        if (event.stage === 'synthesize') {
          if (isTaskError) {
            if (steps.precheck === 'failed') {
              steps.precheck = 'failed'
            } else if (steps.precheck === 'done') {
              steps.synthesize = 'failed'
            } else if (steps.precheck === 'running') {
              steps.synthesize = 'done'
              steps.precheck = 'failed'
            } else {
              steps.synthesize = 'failed'
            }
          } else if (
            msg.includes('revising instruction') ||
            msg.includes('instruction/package guards')
          ) {
            steps.synthesize = 'running'
            steps.precheck = 'done'
          } else if (dataStatus === 'precheck_passed') {
            steps.synthesize = 'done'
            steps.precheck = 'done'
          } else if (msg.includes('repairing')) {
            steps.synthesize = 'running'
            steps.precheck = 'running'
          } else if (msg.includes('stage 1') || msg.includes('docker')) {
            steps.synthesize = 'done'
            steps.precheck = 'running'
          } else {
            steps.synthesize = 'running'
          }
        } else if (event.stage === 'precheck') {
          steps.synthesize = 'done'
          if (isTaskError || dataStatus === 'precheck_failed') {
            steps.precheck = 'failed'
          } else if (dataStatus === 'precheck_passed' || msg.includes('passed')) {
            steps.precheck = 'done'
          } else {
            steps.precheck = 'running'
          }
        } else if (event.stage === 'package') {
          steps.synthesize = 'done'
          if (steps.precheck === 'idle' || steps.precheck === 'running') {
            steps.precheck = 'done'
          }
          if (isTaskError) {
            steps.package = 'failed'
          } else if (
            dataStatus === 'packaged' ||
            msg.includes('written and validated')
          ) {
            steps.package = 'done'
            if (runHarbor) {
              steps.harbor_nop =
                steps.harbor_nop === 'idle' ? 'running' : steps.harbor_nop
            }
          } else {
            steps.package = 'running'
          }
        } else if (event.stage === 'harbor_nop') {
          steps.synthesize = 'done'
          steps.precheck = 'done'
          steps.package = 'done'
          if (typeof event.data.reward === 'number') {
            nopReward = event.data.reward
          }
          if (typeof event.data.accepted === 'boolean') {
            nopAccepted = event.data.accepted
            steps.harbor_nop = event.data.accepted ? 'done' : 'failed'
            if (event.data.accepted && steps.harbor_oracle === 'idle') {
              steps.harbor_oracle = 'running'
            }
          } else {
            steps.harbor_nop = isTaskError ? 'failed' : 'running'
          }
        } else if (event.stage === 'harbor_oracle') {
          steps.synthesize = 'done'
          steps.precheck = 'done'
          steps.package = 'done'
          if (steps.harbor_nop === 'idle' || steps.harbor_nop === 'running') {
            steps.harbor_nop = 'done'
          }
          if (typeof event.data.reward === 'number') {
            oracleReward = event.data.reward
          }
          if (typeof event.data.accepted === 'boolean') {
            oracleAccepted = event.data.accepted
            steps.harbor_oracle = event.data.accepted ? 'done' : 'failed'
          } else if (dataStatus === 'harbor_passed') {
            steps.harbor_oracle = 'done'
          } else if (isTaskError || dataStatus === 'harbor_failed') {
            steps.harbor_oracle = 'failed'
          } else {
            steps.harbor_oracle = 'running'
          }
        }

        return {
          ...current,
          [taskId]: {
            steps,
            message: event.message,
            status: isTaskError
              ? typeof event.data.status === 'string'
                ? event.data.status
                : 'failed'
              : typeof event.data.status === 'string'
                ? event.data.status
                : prev.status,
            error: isTaskError
              ? typeof eventError === 'string'
                ? eventError
                : event.message
              : prev.error,
            nopReward,
            oracleReward,
            nopAccepted,
            oracleAccepted,
          },
        }
      })

      if (
        dataStatus === 'packaged' ||
        dataStatus === 'harbor_passed' ||
        dataStatus === 'harbor_failed' ||
        dataStatus === 'precheck_failed'
      ) {
        void loadRunTasks(event.run_id)
      }
  }

  const eventHandlerRef = useRef(handlePipelineEvent)
  const pollCallbacksRef = useRef({ loadRunTasks, loadRecentRuns, onRunComplete })
  useEffect(() => {
    eventHandlerRef.current = handlePipelineEvent
    pollCallbacksRef.current = { loadRunTasks, loadRecentRuns, onRunComplete }
  })

  // SSE subscription
  useEffect(() => {
    if (!activeRunId) return

    const eventSource = subscribeToRunEvents(
      activeRunId,
      (event) => eventHandlerRef.current(event),
      () => {
        if (!isRunTerminalRef.current) {
          setConnectionWarning(
            'Live stream interrupted — waiting for automatic reconnect...',
          )
        }
      },
      runHarbor,
    )

    return () => {
      eventSource.close()
    }
  }, [activeRunId, runHarbor])

  // Authoritative run status poll
  useEffect(() => {
    if (!activeRunId) return
    let cancelled = false
    let checking = false

    const poll = async () => {
      if (checking || cancelled) return
      checking = true
      try {
        const run = await getRun(activeRunId)
        if (cancelled) return

        if (run.status === 'completed') {
          isRunTerminalRef.current = true
          setSharedCompleted({
            analyze: true,
            baseline: true,
            ideate: true,
          })
          setSharedActive({})
          setIsRunning(false)
          setIsCompleted(true)
          setError('')
          setConnectionWarning('')
          setLatestMessage('Pipeline run completed.')
          setActiveRunId(null)
          void pollCallbacksRef.current.loadRunTasks(activeRunId)
          void pollCallbacksRef.current.loadRecentRuns()
          pollCallbacksRef.current.onRunComplete?.()
        } else if (run.status === 'failed') {
          isRunTerminalRef.current = true
          setError(
            run.error || 'The backend reported that this pipeline run failed.',
          )
          setConnectionWarning('')
          setIsRunning(false)
          setIsCompleted(false)
          setSharedActive({})
          setActiveRunId(null)
          void pollCallbacksRef.current.loadRunTasks(activeRunId)
          void pollCallbacksRef.current.loadRecentRuns()
        }
      } catch {
        if (!cancelled) {
          setConnectionWarning('Refreshing run telemetry...')
        }
      } finally {
        checking = false
      }
    }

    const intervalId = window.setInterval(() => void poll(), 10000)
    return () => {
      cancelled = true
      window.clearInterval(intervalId)
    }
  }, [activeRunId])

  // Derive accurate orbital completed/active/failed stage arrays
  const { completedStages, activeStages, failedStages } = useMemo(() => {
    const completed: OrbitStageSlug[] = []
    const active: OrbitStageSlug[] = []
    const failed: OrbitStageSlug[] = []

    const sharedKeys: Array<'analyze' | 'baseline' | 'ideate'> = [
      'analyze',
      'baseline',
      'ideate',
    ]
    for (const k of sharedKeys) {
      if (sharedFailed[k]) failed.push(k)
      else if (sharedCompleted[k] || isCompleted) completed.push(k)
      else if (sharedActive[k] && isRunning) active.push(k)
    }

    const lanes = selectedTaskIds.map((id) => taskProgress[id] ?? emptyLane())
    const perTaskStages: Array<{
      slug: OrbitStageSlug
      stepKey: keyof TaskLaneProgress['steps']
    }> = [
      { slug: 'synthesize', stepKey: 'synthesize' },
      { slug: 'precheck', stepKey: 'precheck' },
      { slug: 'package', stepKey: 'package' },
      ...(runHarbor
        ? ([
            { slug: 'harbor_nop', stepKey: 'harbor_nop' },
            { slug: 'harbor_oracle', stepKey: 'harbor_oracle' },
          ] as const)
        : []),
    ]

    for (const { slug, stepKey } of perTaskStages) {
      if (lanes.length === 0) {
        if (isCompleted) completed.push(slug)
        continue
      }

      const statuses = lanes.map((l) => l.steps[stepKey])
      const anyRunning = statuses.some((s) => s === 'running')
      const anyDone = statuses.some((s) => s === 'done')
      const anyIdle = statuses.some((s) => s === 'idle')
      const anyFailed = statuses.some((s) => s === 'failed')

      if (anyRunning && !isCompleted) {
        active.push(slug)
      } else if (isCompleted) {
        if (anyDone) completed.push(slug)
        else if (anyFailed) failed.push(slug)
      } else if (!anyIdle && (anyDone || anyFailed)) {
        if (anyFailed && !anyDone) failed.push(slug)
        else completed.push(slug)
      }
    }

    return {
      completedStages: completed,
      activeStages: active,
      failedStages: failed,
    }
  }, [
    isCompleted,
    isRunning,
    runHarbor,
    selectedTaskIds,
    sharedActive,
    sharedCompleted,
    sharedFailed,
    taskProgress,
  ])

  const totalStages = visibleStages.length
  const progressPercent = isCompleted
    ? 100
    : Math.min(
        98,
        Math.round(
          ((completedStages.length + activeStages.length * 0.45) / totalStages) *
            100,
        ),
      )

  useEffect(() => {
    if (!onLiveStateChange) return
    const activeSlug = activeStages[0]
    const activeObj = ORBIT_STAGES.find((s) => s.slug === activeSlug)
    onLiveStateChange({
      runId,
      isRunning,
      elapsedSeconds,
      progressPercent,
      activeLabel: activeObj?.shortLabel ?? 'Running',
    })
  }, [
    activeStages,
    elapsedSeconds,
    isRunning,
    onLiveStateChange,
    progressPercent,
    runId,
  ])

  const commitDiffersFromPinned =
    /^[a-fA-F0-9]{40}$/.test(baseCommit.trim()) &&
    baseCommit.trim().toLowerCase() !== pinnedCommit.toLowerCase()

  const dockerOffline = health?.docker === false

  const toggleAxis = (axis: TaskAxis) => {
    setAxes((curr) =>
      curr.includes(axis) ? curr.filter((x) => x !== axis) : [...curr, axis],
    )
  }

  const startPipeline = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError('')
    setConnectionWarning('')

    if (isRestoringRun || isRunning) return

    if (!/^[a-fA-F0-9]{40}$/.test(baseCommit.trim())) {
      setError('Please enter a valid 40-character hexadecimal Git commit SHA.')
      return
    }

    if (!Number.isInteger(count) || count < 1 || count > 15) {
      setError('Task count must be between 1 and 15.')
      return
    }

    if (axes.length === 0) {
      setError('Please select at least one click area (axis).')
      return
    }

    isRunTerminalRef.current = false
    setIsRunning(true)
    setRunStartedAt(new Date().toISOString())
    setElapsedSeconds(0)
    setIsCompleted(false)
    setSharedCompleted({})
    setSharedActive({ analyze: true })
    setSharedFailed({})
    setStageNotes({})
    setRunId('')
    setActiveRunId(null)
    setTasks([])
    setSelectedTaskIds([])
    setActivityEvents([])
    setTaskProgress({})
    setBaselinePassToPass(null)
    setBaselineExcluded(null)
    setViewMode('cockpit')
    setLatestMessage('Submitting pipeline run...')

    window.setTimeout(() => {
      cockpitRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 80)

    try {
      const response = await createRun({
        repo: REPOSITORY,
        base_commit: baseCommit.trim().toLowerCase(),
        count,
        axes,
        run_harbor: runHarbor,
        run_mutations: runHarbor ? runMutations : false,
      })

      setRunId(response.run_id)
      setActiveRunId(response.run_id)
      setLatestMessage('Pipeline queued — preparing repository mirror...')
      onNotify?.(`Run ${response.run_id} started`, 'info')
    } catch (err) {
      if (err instanceof ApiRequestError && err.statusCode === 409) {
        const attached = await restoreActiveRun().catch(() => false)
        if (attached) {
          onNotify?.('Attached to currently running job', 'info')
          return
        }
      }
      setIsRunning(false)
      setSharedActive({})
      setError(
        err instanceof Error
          ? err.message
          : 'Unable to start pipeline run. Check backend connection.',
      )
    }
  }

  const resetToSetup = () => {
    if (isRunning) return
    setViewMode('setup')
    setError('')
  }

  const copyText = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value)
      onNotify?.(`${label} copied`, 'success')
    } catch {
      onNotify?.(`Could not copy ${label}`, 'error')
    }
  }

  const filteredEvents = useMemo(() => {
    const rev = [...activityEvents].reverse()
    if (!onlyIssuesInFeed) return rev
    return rev.filter((e) => e.level === 'warn' || e.level === 'error')
  }, [activityEvents, onlyIssuesInFeed])

  const verifiedLaneCount = tasks.filter(
    (t) => t.status === 'harbor_passed',
  ).length
  const failedLaneCount = tasks.filter(
    (t) =>
      t.status === 'precheck_failed' ||
      t.status === 'harbor_failed' ||
      t.status === 'rejected',
  ).length

  const showCockpit = viewMode === 'cockpit' || isRunning

  return (
    <section className="space-y-6">
      {/* 3D Interactive Hero Banner (shown on setup mode) */}
      {!showCockpit && (
        <div className="surface-3d relative overflow-hidden rounded-3xl">
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-cover bg-right opacity-95"
            style={{ backgroundImage: `url(${heroBannerImg})` }}
          />
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-gradient-to-r from-[#FDFCFA] via-[#FDFCFA]/95 via-55% to-[#FDFCFA]/15"
          />

          <div className="relative z-10 grid gap-6 p-6 sm:p-8 lg:grid-cols-[1.15fr_0.85fr]">
            <div className="max-w-xl">
              <div className="inline-flex items-center gap-2 rounded-full border border-brand/25 bg-brand-soft px-3.5 py-1 text-[13px] font-semibold text-brand">
                <span className="h-2 w-2 rounded-full bg-brand" />
                Automated Benchmark Control Room
              </div>

              <h1 className="mt-4 text-2xl font-bold tracking-tight text-text sm:text-3xl">
                Turn <span className="text-brand">pallets/click</span> into
                Harbor-verified coding tasks
              </h1>

              <p className="mt-3 text-[15px] leading-relaxed text-text-muted">
                Every run analyzes the pinned click commit, verifies a clean
                baseline in Docker, generates self-repaired feature patches and
                tests, and grades both <strong className="text-text">NOP 0.0</strong>{' '}
                and <strong className="text-text">Oracle 1.0</strong>.
              </p>

              <div className="mt-5 flex flex-wrap items-center gap-3">
                <div className="flex items-center gap-2 rounded-xl border border-border bg-white/90 px-3.5 py-2 text-[13px] shadow-xs">
                  <img
                    src={dockerCubeImg}
                    alt=""
                    className="h-6 w-6 rounded-md object-cover"
                  />
                  <span className="font-medium text-text">
                    Sandbox:{' '}
                    <strong className={dockerOffline ? 'text-error' : 'text-success'}>
                      {dockerOffline ? 'Docker offline' : 'Network isolated'}
                    </strong>
                  </span>
                </div>

                {recentRuns.length > 0 && (
                  <button
                    type="button"
                    onClick={() => onOpenTasks?.(recentRuns[0].run_id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white/95 px-3.5 py-2 text-[13px] font-semibold text-text shadow-xs transition hover:border-brand hover:bg-brand-soft"
                  >
                    Inspect latest batch ({recentRuns[0].tasks_accepted} verified)
                    <ArrowRightIcon className="h-4 w-4 text-brand" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* LIVE CIRCULAR COCKPIT MODE */}
      {showCockpit ? (
        <div ref={cockpitRef} className="space-y-6">
          {/* Top Telemetry Strip */}
          <div className="surface-3d flex flex-wrap items-center justify-between gap-4 rounded-2xl p-4 sm:px-6">
            <div className="flex flex-wrap items-center gap-3">
              <span
                className={`inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-[13px] font-semibold ${
                  isCompleted
                    ? 'bg-success-soft text-success'
                    : error && !isRunning
                      ? 'bg-error-soft text-error'
                      : 'bg-running-soft text-running'
                }`}
              >
                {isRunning ? (
                  <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-running" />
                ) : isCompleted ? (
                  <CheckIcon className="h-4 w-4" />
                ) : (
                  <AlertIcon className="h-4 w-4" />
                )}
                {isCompleted
                  ? failedLaneCount > 0 && verifiedLaneCount === 0
                    ? 'Completed with failures'
                    : failedLaneCount > 0
                      ? `${verifiedLaneCount} of ${tasks.length} verified`
                      : 'Pipeline verified'
                  : error && !isRunning
                    ? 'Run stopped with error'
                    : 'Generating & verifying live'}
              </span>

              {runId && (
                <button
                  type="button"
                  onClick={() => void copyText(runId, 'Run ID')}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-surface-muted px-3 py-1.5 font-mono text-[13px] text-text hover:border-brand/40"
                >
                  {runId}
                  <CopyIcon className="h-3.5 w-3.5 text-text-muted" />
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {runStartedAt && (
                <span className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3.5 py-1.5 font-mono text-[13px] font-semibold text-text">
                  <ClockIcon className="h-4 w-4 text-brand" />
                  {formatDurationSeconds(elapsedSeconds)}
                </span>
              )}

              {baselinePassToPass !== null && (
                <span className="rounded-xl border border-border bg-white px-3.5 py-1.5 text-[13px] font-medium text-text">
                  Suite:{' '}
                  <strong className="font-mono text-brand">
                    {baselinePassToPass.toLocaleString()}
                  </strong>{' '}
                  pass_to_pass
                  {baselineExcluded !== null && baselineExcluded > 0
                    ? ` · ${baselineExcluded} excluded`
                    : ''}
                </span>
              )}

              {!isRunning && (
                <button
                  type="button"
                  onClick={resetToSetup}
                  className="rounded-xl border border-border bg-white px-4 py-2 text-[13px] font-semibold text-text transition hover:border-brand hover:bg-brand-soft"
                >
                  ← New Run Config
                </button>
              )}
            </div>
          </div>

          {connectionWarning && (
            <div
              role="status"
              className="rounded-2xl border border-warning/30 bg-warning-soft px-4 py-3 text-[14px] text-warning"
            >
              {connectionWarning}
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="rounded-2xl border border-error/30 bg-error-soft p-4 text-[14px] text-error"
            >
              <p className="font-semibold">Pipeline error reported</p>
              <p className="mt-1 break-words text-text">{error}</p>
            </div>
          )}

          {/* Completion Summary Card */}
          {isCompleted && (
            <div className="surface-3d flex flex-wrap items-center justify-between gap-4 rounded-2xl border-success/30 bg-gradient-to-r from-[#E8F5EC] via-white to-white p-5">
              <div className="flex items-center gap-4">
                <img
                  src={harborTrophyImg}
                  alt="Harbor verified badge"
                  className="h-16 w-16 rounded-2xl border border-success/25 object-cover shadow-sm"
                />
                <div>
                  <h2 className="text-lg font-bold text-text">
                    {verifiedLaneCount > 0
                      ? `${verifiedLaneCount} of ${tasks.length} tasks passed Harbor verification`
                      : 'Pipeline run finished cleanly'}
                  </h2>
                  <p className="mt-1 text-[14px] text-text-muted">
                    {failedLaneCount > 0
                      ? `${failedLaneCount} task${failedLaneCount > 1 ? 's' : ''} need attention. Open Tasks or Details to inspect validation evidence.`
                      : 'All generated Harbor packages and evidence logs are ready for inspection.'}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  onClick={() => onOpenTasks?.(runId)}
                  className="inline-flex items-center gap-2 rounded-xl bg-brand px-4 py-2.5 text-[14px] font-semibold text-white transition hover:bg-brand-hover"
                >
                  Browse Tasks
                  <ArrowRightIcon className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={resetToSetup}
                  className="rounded-xl border border-border bg-white px-4 py-2.5 text-[14px] font-semibold text-text hover:bg-surface-muted"
                >
                  Configure Another Run
                </button>
              </div>
            </div>
          )}

          {/* Centerpiece: 3D 360-degree Circular Pipeline Orbit */}
          <CircularPipelineStage
            runKey={runId}
            hubCompletedLabel={
              tasks.length > 0 && failedLaneCount > 0
                ? `${verifiedLaneCount}/${tasks.length} Verified`
                : 'Verified Ready'
            }
            visibleStages={visibleStages}
            completedStages={completedStages}
            activeStages={activeStages}
            failedStages={failedStages}
            stageNotes={stageNotes}
            isRunning={isRunning}
            isCompleted={isCompleted}
            hasError={Boolean(error)}
            progressPercent={progressPercent}
            elapsedSeconds={elapsedSeconds}
            latestMessage={latestMessage}
            baselinePassToPass={baselinePassToPass}
            runHarbor={runHarbor}
          />

          {/* Per-Task Swimlanes */}
          {(selectedTaskIds.length > 0 || isLoadingTasks) && (
            <div className="surface-3d rounded-2xl p-5 sm:p-6">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-bold text-text">
                    Task generation lanes
                  </h2>
                  <p className="mt-0.5 text-[13px] text-text-muted">
                    Real-time progress for each proposed feature task inside{' '}
                    <span className="font-mono">{runId || 'current run'}</span>
                  </p>
                </div>
                <span className="rounded-full bg-brand-soft px-3 py-1 text-[13px] font-semibold text-brand">
                  {selectedTaskIds.length} active tasks
                </span>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                {selectedTaskIds.map((id) => {
                  const task = tasks.find((t) => t.task_id === id)
                  const lane = taskProgress[id]
                  const axisMeta = getAxisMeta(task?.axis)
                  const statusTone = task
                    ? getTaskStatusTone(task.status)
                    : lane?.error
                      ? 'error'
                      : 'running'

                  return (
                    <div
                      key={id}
                      className="rounded-2xl border border-border bg-white p-4 shadow-xs transition hover:border-brand/35"
                      style={{ borderLeftWidth: '4px', borderLeftColor: axisMeta.color }}
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <span
                            className="inline-flex rounded-md px-2 py-0.5 text-[13px] font-semibold"
                            style={{
                              backgroundColor: axisMeta.bgSoft,
                              color: axisMeta.color,
                            }}
                          >
                            {axisMeta.shortLabel}
                          </span>
                          <h3 className="mt-1.5 line-clamp-1 text-[15px] font-semibold text-text">
                            {task?.title || id}
                          </h3>
                          <p className="mt-0.5 break-all font-mono text-[13px] text-text-muted">
                            {id}
                          </p>
                        </div>

                        <span
                          className={`shrink-0 rounded-full px-2.5 py-1 text-[13px] font-semibold ${getToneClasses(
                            statusTone,
                          )}`}
                        >
                          {task
                            ? formatTaskStatus(task.status)
                            : lane?.status
                              ? formatTaskStatus(lane.status)
                              : 'Working'}
                        </span>
                      </div>

                      {/* Horizontal 5-milestone chip strip */}
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {LANE_CHIPS.filter(
                          (c) => !c.requiresHarbor || runHarbor,
                        ).map((chip) => {
                          let st: StepStatus = lane?.steps[chip.key] ?? 'idle'
                          if (task?.status === 'harbor_passed') st = 'done'
                          else if (
                            task?.status === 'packaged' &&
                            (chip.key === 'synthesize' ||
                              chip.key === 'precheck' ||
                              chip.key === 'package')
                          ) {
                            st = 'done'
                          }

                          return (
                            <span
                              key={chip.key}
                              className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[13px] font-medium ${
                                st === 'done'
                                  ? 'bg-success-soft text-success'
                                  : st === 'running'
                                    ? 'animate-pulse bg-running-soft text-running'
                                    : st === 'failed'
                                      ? 'bg-error-soft text-error'
                                      : 'bg-surface-muted text-text-muted'
                              }`}
                            >
                              {st === 'done'
                                ? '✓'
                                : st === 'failed'
                                  ? '✗'
                                  : st === 'running'
                                    ? '●'
                                    : '○'}{' '}
                              {chip.label}
                            </span>
                          )
                        })}
                      </div>

                      {(lane?.message || lane?.error || task?.reject_reason) && (
                        <p
                          title={task?.reject_reason || lane?.error || lane?.message}
                          className={`mt-2.5 break-words text-[13px] ${
                            lane?.error || task?.reject_reason
                              ? 'text-error'
                              : 'text-text-muted'
                          }`}
                        >
                          {task?.reject_reason || lane?.error
                            ? summarizeLaneError(
                                task?.reject_reason || lane?.error || '',
                              )
                            : lane?.message}
                        </p>
                      )}

                      {task && onInspectTaskById && (
                        <div className="mt-3 flex items-center justify-between border-t border-border pt-2.5">
                          <span className="text-[13px] text-text-muted">
                            {task.nop_reward !== null &&
                            task.oracle_reward !== null
                              ? `Baseline ${task.nop_reward} · Reference ${task.oracle_reward}`
                              : `${task.target_files.length} target file${task.target_files.length === 1 ? '' : 's'}`}
                          </span>
                          <button
                            type="button"
                            onClick={() => onInspectTaskById(task.task_id)}
                            className="inline-flex items-center gap-1 text-[13px] font-semibold text-brand hover:underline"
                          >
                            Open Details
                            <ArrowRightIcon className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* Live Activity Feed Drawer */}
          <div className="surface-3d rounded-2xl">
            <div className="flex flex-wrap items-center justify-between gap-2 p-4 sm:px-5">
              <button
                type="button"
                onClick={() => setIsActivityFeedOpen((c) => !c)}
                aria-expanded={isActivityFeedOpen}
                className="flex flex-1 items-center gap-3 text-left"
              >
                <span className="font-semibold text-text">
                  Live SSE Activity Feed
                </span>
                <span className="rounded-full bg-surface-muted px-2.5 py-0.5 text-[13px] font-medium text-text-muted">
                  {activityEvents.length} events
                </span>
                <ChevronDownIcon
                  className={`ml-auto h-4 w-4 text-text-muted transition-transform ${
                    isActivityFeedOpen ? 'rotate-180' : ''
                  }`}
                />
              </button>

              {isActivityFeedOpen && (
                <label className="flex cursor-pointer items-center gap-2 text-[13px] text-text-muted">
                  <input
                    type="checkbox"
                    checked={onlyIssuesInFeed}
                    onChange={(e) => setOnlyIssuesInFeed(e.target.checked)}
                    className="h-4 w-4 accent-brand"
                  />
                  Warnings & errors only
                </label>
              )}
            </div>

            {isActivityFeedOpen && (
              <div className="max-h-80 space-y-2.5 overflow-y-auto border-t border-border p-4 sm:px-5">
                {filteredEvents.length === 0 ? (
                  <p className="text-[13px] text-text-muted">
                    No matching events recorded yet.
                  </p>
                ) : (
                  filteredEvents.map((ev) => (
                    <div
                      key={`${ev.run_id}-${ev.seq}`}
                      className="flex gap-3 border-b border-border/70 pb-2.5 last:border-0 last:pb-0"
                    >
                      <span
                        className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${
                          ev.level === 'error'
                            ? 'bg-error'
                            : ev.level === 'warn'
                              ? 'bg-warning'
                              : 'bg-brand'
                        }`}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2 text-[13px]">
                          <span className="font-semibold text-text">
                            {ev.stage}
                          </span>
                          {ev.task_id && (
                            <span className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[13px] text-text-muted">
                              {ev.task_id}
                            </span>
                          )}
                          <span
                            className="ml-auto text-[13px] text-text-muted"
                            title={new Date(ev.timestamp).toLocaleString()}
                          >
                            {new Date(ev.timestamp).toLocaleTimeString()}
                          </span>
                        </div>
                        <p className="mt-0.5 break-words text-[13px] text-text-muted" title={ev.message}>
                          {ev.message.length > 240
                            ? `${ev.message.slice(0, 237)}...`
                            : ev.message}
                        </p>
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </div>
      ) : (
        /* SETUP VIEW: CONFIG FORM + 3D CIRCULAR PREVIEW & RECENT RUNS */
        <div className="grid items-start gap-6 xl:grid-cols-[1.06fr_0.94fr]">
          {/* Left: Run Configuration Form */}
          <form onSubmit={startPipeline} className="surface-3d rounded-3xl p-5 sm:p-6">
            <div className="mb-5 flex items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-bold text-text">
                  Configure generation run
                </h2>
                <p className="mt-1 text-[13px] text-text-muted">
                  Pinned commit is pre-loaded from the backend. Ready in one click.
                </p>
              </div>
              {runId && (
                <button
                  type="button"
                  onClick={() => setViewMode('cockpit')}
                  className="rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-brand hover:bg-brand-soft"
                >
                  View last cockpit →
                </button>
              )}
            </div>

            {isRestoringRun && (
              <div
                role="status"
                className="mb-4 rounded-xl border border-border bg-surface-muted p-3 text-[13px] text-text-muted"
              >
                Checking backend for an active run...
              </div>
            )}

            <div className="space-y-5">
              {/* Repository + Pre-filled Commit */}
              <div className="rounded-2xl border border-border bg-surface-muted/75 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <LockIcon className="h-4 w-4 text-brand" />
                    <span className="font-mono text-[14px] font-semibold text-text">
                      {REPOSITORY}
                    </span>
                    <span className="rounded-full bg-white px-2.5 py-0.5 font-mono text-[13px] font-medium text-text-muted shadow-2xs">
                      v{releaseTag}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() =>
                        void copyText(baseCommit, 'Base commit SHA')
                      }
                      className="inline-flex items-center gap-1 rounded-lg border border-border bg-white px-2.5 py-1 font-mono text-[13px] text-text hover:border-brand/40"
                    >
                      {baseCommit.slice(0, 7)}
                      <CopyIcon className="h-3.5 w-3.5 text-text-muted" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingCommit((e) => !e)}
                      className="inline-flex items-center gap-1 rounded-lg border border-border bg-white px-2.5 py-1 text-[13px] font-medium text-text hover:border-brand/40"
                    >
                      <EditIcon className="h-3.5 w-3.5" />
                      {editingCommit ? 'Done' : 'Edit'}
                    </button>
                  </div>
                </div>

                {editingCommit && (
                  <div className="mt-3">
                    <input
                      value={baseCommit}
                      onChange={(e) => setCustomCommit(e.target.value)}
                      placeholder="40-character commit SHA"
                      disabled={isRunning || isRestoringRun}
                      className="w-full rounded-xl border border-border bg-white px-3.5 py-2.5 font-mono text-[13px] text-text outline-none focus:border-brand"
                    />
                    {commitDiffersFromPinned && (
                      <p className="mt-1.5 text-[13px] text-warning">
                        Differs from backend pinned commit ({pinnedCommit.slice(0, 12)}). Backend validates strict SHA equality.
                      </p>
                    )}
                  </div>
                )}
              </div>

              {/* Count */}
              <div>
                <div className="mb-2 flex items-center justify-between gap-2">
                  <label
                    htmlFor="task-count-range"
                    className="text-[14px] font-semibold text-text"
                  >
                    How many tasks
                  </label>
                  <div className="flex items-center gap-1.5">
                    {[3, 5, 10].map((preset) => (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => setCount(preset)}
                        className={`rounded-lg px-2.5 py-1 text-[13px] font-semibold transition ${
                          count === preset
                            ? 'bg-brand text-white'
                            : 'bg-surface-muted text-text-muted hover:text-text'
                        }`}
                      >
                        {preset}
                      </button>
                    ))}
                    <span className="ml-1 rounded-lg bg-brand-soft px-3 py-1 font-mono text-[14px] font-bold text-brand">
                      {count}
                    </span>
                  </div>
                </div>

                <input
                  id="task-count-range"
                  type="range"
                  min={1}
                  max={15}
                  step={1}
                  value={count}
                  onChange={(e) => setCount(Number(e.target.value))}
                  disabled={isRunning || isRestoringRun}
                  className="h-2 w-full cursor-pointer accent-brand"
                />
                <div className="mt-1.5 flex justify-between text-[13px] text-text-muted">
                  <span>1 task total</span>
                  <span>
                    {count < axes.length
                      ? `Tip: pick ${axes.length}+ to cover all selected areas`
                      : `Est. ~${count * 2}-${count * 3} min with Harbor`}
                  </span>
                  <span>15 tasks</span>
                </div>
              </div>

              {/* 5 Colored Axes */}
              <div>
                <div className="mb-2.5 flex items-center justify-between gap-2">
                  <div>
                    <h3 className="text-[14px] font-semibold text-text">
                      Areas of click to cover
                    </h3>
                    <p className="text-[13px] text-text-muted">
                      {axes.length === 5
                        ? 'All 5 areas selected — tasks distribute evenly across behaviors'
                        : `${axes.length} of 5 areas selected`}
                    </p>
                  </div>
                  {axes.length < 5 && (
                    <button
                      type="button"
                      onClick={() => setAxes(AXIS_LIST.map((a) => a.slug))}
                      className="text-[13px] font-semibold text-brand hover:underline"
                    >
                      Select all
                    </button>
                  )}
                </div>

                <div className="grid gap-2.5 sm:grid-cols-2">
                  {AXIS_LIST.map((axis) => {
                    const selected = axes.includes(axis.slug)
                    return (
                      <label
                        key={axis.slug}
                        className={`flex cursor-pointer items-start gap-3 rounded-2xl border p-3 transition ${
                          selected
                            ? 'bg-white shadow-xs'
                            : 'border-border bg-surface-muted/55 opacity-75 hover:opacity-100'
                        }`}
                        style={{
                          borderColor: selected ? axis.color : undefined,
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={selected}
                          onChange={() => toggleAxis(axis.slug)}
                          disabled={isRunning || isRestoringRun}
                          className="mt-0.5 h-4 w-4 shrink-0 accent-brand"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-2 text-[14px] font-semibold text-text">
                            <span
                              className="h-2.5 w-2.5 shrink-0 rounded-full"
                              style={{ backgroundColor: axis.color }}
                            />
                            {axis.label}
                          </span>
                          <span className="mt-1 block text-[13px] leading-snug text-text-muted">
                            {axis.description}
                          </span>
                        </span>
                      </label>
                    )
                  })}
                </div>
              </div>

              {/* Verification Toggles */}
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="flex cursor-pointer items-start gap-3 rounded-2xl border border-border bg-white p-3.5 transition hover:border-brand/40">
                  <input
                    type="checkbox"
                    checked={runHarbor}
                    onChange={(e) => setRunHarbor(e.target.checked)}
                    disabled={isRunning || isRestoringRun}
                    className="mt-1 h-4 w-4 shrink-0 accent-brand"
                  />
                  <span className="min-w-0">
                    <span className="block text-[14px] font-semibold text-text">
                      Verify with Harbor 0.25
                    </span>
                    <span className="mt-0.5 block text-[13px] text-text-muted">
                      Checks Baseline (0.0) & Reference (1.0) in Docker.
                    </span>
                  </span>
                </label>

                <label
                  className={`flex items-start gap-3 rounded-2xl border border-border bg-white p-3.5 transition ${
                    runHarbor ? 'cursor-pointer hover:border-brand/40' : 'opacity-50'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={runHarbor && runMutations}
                    onChange={(e) => setRunMutations(e.target.checked)}
                    disabled={!runHarbor || isRunning || isRestoringRun}
                    className="mt-1 h-4 w-4 shrink-0 accent-brand"
                  />
                  <span className="min-w-0">
                    <span className="block text-[14px] font-semibold text-text">
                      Injected bug tests (P1)
                    </span>
                    <span className="mt-0.5 block text-[13px] text-text-muted">
                      Runs AST mutants to prove feature tests catch bugs.
                    </span>
                  </span>
                </label>
              </div>

              {error && (
                <div
                  role="alert"
                  className="rounded-xl border border-error/25 bg-error-soft p-3 text-[13px] text-error"
                >
                  <strong>Unable to start run:</strong> {error}
                </div>
              )}

              <button
                type="submit"
                disabled={isRunning || isRestoringRun}
                className="flex w-full items-center justify-center gap-2.5 rounded-2xl bg-brand px-5 py-3.5 text-[15px] font-semibold text-white shadow-sm transition hover:bg-brand-hover active:scale-[0.99] disabled:opacity-60"
              >
                <PlayIcon className="h-4 w-4" />
                Generate {count} {count === 1 ? 'task' : 'tasks'} & open live orbital view
              </button>

              {dockerOffline && (
                <p className="text-center text-[13px] text-warning">
                  Docker reports offline — start Docker Desktop before starting a live run.
                </p>
              )}
            </div>
          </form>

          {/* Right: Interactive Circular Preview + Recent Runs */}
          <div className="space-y-6">
            <CircularPipelineStage
              visibleStages={visibleStages}
              completedStages={completedStages}
              activeStages={activeStages}
              failedStages={failedStages}
              stageNotes={stageNotes}
              isRunning={isRunning}
              isCompleted={isCompleted}
              hasError={Boolean(error)}
              progressPercent={progressPercent}
              elapsedSeconds={elapsedSeconds}
              latestMessage={latestMessage}
              baselinePassToPass={baselinePassToPass}
              runHarbor={runHarbor}
            />

            {/* Recent Runs */}
            <div className="surface-3d rounded-3xl p-5">
              <div className="mb-4 flex items-center justify-between gap-2">
                <div>
                  <h3 className="text-base font-bold text-text">Recent runs</h3>
                  <p className="text-[13px] text-text-muted">
                    Select any completed run to review its tasks
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void loadRecentRuns()}
                  disabled={isLoadingRecentRuns}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3 py-1.5 text-[13px] font-semibold text-text hover:bg-surface-muted"
                >
                  <RefreshIcon className="h-3.5 w-3.5" />
                  Refresh
                </button>
              </div>

              {isLoadingRecentRuns ? (
                <div className="space-y-2.5">
                  {[1, 2].map((i) => (
                    <div
                      key={i}
                      className="h-16 animate-pulse rounded-xl bg-surface-muted"
                    />
                  ))}
                </div>
              ) : recentRuns.length === 0 ? (
                <p className="rounded-xl bg-surface-muted p-4 text-[13px] text-text-muted">
                  No runs recorded yet. Launch your first batch on the left.
                </p>
              ) : (
                <div className="space-y-2.5">
                  {recentRuns.map((run) => (
                    <div
                      key={run.run_id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-white p-3.5 transition hover:border-brand/35"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-[13px] font-semibold text-text">
                            {run.run_id}
                          </span>
                          <span
                            className={`rounded-full px-2.5 py-0.5 text-[13px] font-semibold ${
                              run.status === 'completed'
                                ? 'bg-success-soft text-success'
                                : run.status === 'failed'
                                  ? 'bg-error-soft text-error'
                                  : 'bg-running-soft text-running'
                            }`}
                          >
                            {run.status}
                          </span>
                        </div>
                        <p
                          className="mt-1 text-[13px] text-text-muted"
                          title={new Date(run.created_at).toLocaleString()}
                        >
                          {run.tasks_accepted} verified · {run.tasks_generated}{' '}
                          packaged · {formatRelativeTime(run.created_at)}
                        </p>
                      </div>

                      {onOpenTasks && (
                        <button
                          type="button"
                          onClick={() => onOpenTasks(run.run_id)}
                          className="inline-flex items-center gap-1 rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text hover:border-brand hover:bg-brand-soft hover:text-brand"
                        >
                          Tasks
                          <ArrowRightIcon className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
