import { useCallback, useEffect, useState } from 'react'
import { getHealth, getRuns, getTasks, DEFAULT_BASE_COMMIT } from './services/api'
import PipelineRunner, {
  type LiveRunBannerState,
} from './features/pipeline/PipelineRunner'
import VariationsTable from './features/variations/VariationsTable'
import TaskInspector from './features/task-inspector/TaskInspector'
import type { HealthResponse, RunSummary, TaskSummary } from './types/api'
import brandLogo3d from './assets/3d/brand-logo-3d.jpg'
import dockerCubeImg from './assets/3d/docker-sandbox-cube-3d.jpg'
import harborTrophyImg from './assets/3d/harbor-verified-trophy-3d.jpg'
import {
  CheckIcon,
  CopyIcon,
  CpuIcon,
  ExternalLinkIcon,
  HelpIcon,
  LayersIcon,
  MenuIcon,
  PlayIcon,
  ShieldCheckIcon,
  XMarkIcon,
} from './components/Icons'
import { formatDurationSeconds, GLOSSARY_ENTRIES } from './utils/taskHelpers'

type ActivePage = 'pipeline' | 'variations' | 'inspector'

interface ToastItem {
  id: number
  message: string
  tone: 'success' | 'error' | 'info'
}

const isMockMode = import.meta.env.VITE_USE_MOCKS === '1'

function pickInitialTask(items: TaskSummary[]): TaskSummary | null {
  return items.find((item) => item.status === 'harbor_passed') ?? items[0] ?? null
}

function App() {
  const [activePage, setActivePage] = useState<ActivePage>('pipeline')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [selectedTask, setSelectedTask] = useState<TaskSummary | null>(null)
  const [selectedRunFilter, setSelectedRunFilter] = useState<string>('all')

  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [tasksLoading, setTasksLoading] = useState(true)
  const [tasksError, setTasksError] = useState<string | null>(null)
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [healthError, setHealthError] = useState(false)

  const [healthPopover, setHealthPopover] = useState<
    'docker' | 'harbor' | 'llm' | null
  >(null)
  const [glossaryOpen, setGlossaryOpen] = useState(false)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const [liveRunState, setLiveRunState] = useState<LiveRunBannerState>({
    runId: '',
    isRunning: false,
    elapsedSeconds: 0,
    progressPercent: 0,
    activeLabel: 'Running',
  })

  const notify = useCallback(
    (message: string, tone: 'success' | 'error' | 'info' = 'info') => {
      const id = Date.now() + Math.floor(Math.random() * 1000)
      setToasts((curr) => [...curr.slice(-2), { id, message, tone }])
      window.setTimeout(() => {
        setToasts((curr) => curr.filter((t) => t.id !== id))
      }, 3500)
    },
    [],
  )

  const syncWorkspaceData = useCallback(async (focusTaskId?: string) => {
    setTasksLoading(true)
    setTasksError(null)
    try {
      const [taskData, runData] = await Promise.all([getTasks(), getRuns()])
      setTasks(taskData)
      setRuns(runData)
      if (focusTaskId) {
        const focused = taskData.find((t) => t.task_id === focusTaskId)
        if (focused) {
          if (focused.run_id) setSelectedRunFilter(focused.run_id)
          setSelectedTask(focused)
          return
        }
      }
      setSelectedTask((current) => {
        if (!current) return pickInitialTask(taskData)
        return (
          taskData.find((t) => t.task_id === current.task_id) ??
          pickInitialTask(taskData)
        )
      })
    } catch (err) {
      setTasksError(
        err instanceof Error ? err.message : 'Unable to load workspace tasks.',
      )
    } finally {
      setTasksLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true

    Promise.all([getTasks(), getRuns()])
      .then(([taskData, runData]) => {
        if (!active) return
        setTasks(taskData)
        setRuns(runData)
        const latestRunWithTasks = [...runData]
          .sort((a, b) =>
            (b.created_at || b.run_id).localeCompare(a.created_at || a.run_id),
          )
          .find((r) => taskData.some((t) => t.run_id === r.run_id))
        if (latestRunWithTasks) {
          setSelectedRunFilter((curr) =>
            curr === 'all' ? latestRunWithTasks.run_id : curr,
          )
        }
        setSelectedTask((current) =>
          current
            ? taskData.find((t) => t.task_id === current.task_id) ??
              pickInitialTask(taskData)
            : pickInitialTask(taskData),
        )
      })
      .catch((err: unknown) => {
        if (!active) return
        setTasksError(
          err instanceof Error ? err.message : 'Unable to load workspace tasks.',
        )
      })
      .finally(() => {
        if (active) setTasksLoading(false)
      })

    getHealth()
      .then((h) => {
        if (active) {
          setHealth(h)
          setHealthError(false)
        }
      })
      .catch(() => {
        if (active) setHealthError(true)
      })

    return () => {
      active = false
    }
  }, [])

  const handleSelectTask = useCallback((task: TaskSummary) => {
    setSelectedTask(task)
    setActivePage('inspector')
  }, [])

  const handleInspectTaskById = useCallback(
    (taskId: string) => {
      const found = tasks.find((t) => t.task_id === taskId)
      if (found) {
        if (found.run_id) setSelectedRunFilter(found.run_id)
        setSelectedTask(found)
        setActivePage('inspector')
        return
      }
      void syncWorkspaceData(taskId).then(() => {
        setActivePage('inspector')
      })
    },
    [syncWorkspaceData, tasks],
  )

  const handleOpenTasksForRun = useCallback((runId?: string) => {
    if (runId) setSelectedRunFilter(runId)
    setActivePage('variations')
  }, [])

  const scopedTaskCount =
    selectedRunFilter === 'all'
      ? tasks.length
      : tasks.filter((t) => t.run_id === selectedRunFilter).length

  const commitSha = health?.base_commit?.trim() || DEFAULT_BASE_COMMIT
  const releaseTag = health?.release_tag || '8.5.1'

  const navItems: Array<{
    id: ActivePage
    label: string
    caption: string
    badge?: number
  }> = [
    {
      id: 'pipeline',
      label: 'Generate',
      caption: 'Run 3D circular pipeline',
    },
    {
      id: 'variations',
      label: 'Tasks',
      caption: 'Browse & filter dataset',
      badge: scopedTaskCount,
    },
    {
      id: 'inspector',
      label: 'Details',
      caption: 'Diff, tests & Harbor logs',
    },
  ]

  const currentNav = navItems.find((n) => n.id === activePage)!

  const copyCommit = async () => {
    try {
      await navigator.clipboard.writeText(commitSha)
      notify('Base commit SHA copied', 'success')
    } catch {
      notify('Unable to copy commit SHA', 'error')
    }
  }

  return (
    <div className="min-h-screen bg-bg text-text">
      <div className="flex min-h-screen">
        {/* Sidebar */}
        <aside
          className={`hidden shrink-0 flex-col border-r border-border bg-surface transition-all duration-200 lg:flex ${
            sidebarCollapsed ? 'w-[84px]' : 'w-[252px]'
          }`}
        >
          <div className="flex items-center justify-between border-b border-border px-4 py-4">
            <div className="flex min-w-0 items-center gap-3">
              <img
                src={brandLogo3d}
                alt="Task Factory 3D logo"
                className="h-11 w-11 shrink-0 rounded-xl border border-border object-cover shadow-xs"
              />
              {!sidebarCollapsed && (
                <div className="min-w-0">
                  <h1 className="truncate text-base font-bold text-text">
                    Task Factory
                  </h1>
                  <p className="truncate text-[13px] text-text-muted">
                    Track 1 · Control Room
                  </p>
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={() => setSidebarCollapsed((c) => !c)}
              aria-label={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              className="rounded-lg p-1.5 text-text-muted hover:bg-surface-muted hover:text-text"
            >
              <MenuIcon className="h-4 w-4" />
            </button>
          </div>

          <nav aria-label="Primary navigation" className="flex-1 px-3 py-5">
            <div className="space-y-1.5">
              {navItems.map((item) => {
                const active = activePage === item.id
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setActivePage(item.id)}
                    aria-current={active ? 'page' : undefined}
                    title={sidebarCollapsed ? item.label : undefined}
                    className={`flex w-full items-center gap-3 rounded-2xl px-3 py-3 text-left transition ${
                      active
                        ? 'bg-brand-soft text-brand shadow-2xs'
                        : 'text-text-muted hover:bg-surface-muted hover:text-text'
                    }`}
                  >
                    <span
                      className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${
                        active
                          ? 'bg-brand text-white'
                          : 'bg-surface-muted text-text-muted'
                      }`}
                    >
                      {item.id === 'pipeline' ? (
                        <PlayIcon className="h-4 w-4" />
                      ) : item.id === 'variations' ? (
                        <LayersIcon className="h-4 w-4" />
                      ) : (
                        <ShieldCheckIcon className="h-4 w-4" />
                      )}
                    </span>

                    {!sidebarCollapsed && (
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center justify-between gap-2">
                          <span className="text-[14px] font-bold">
                            {item.label}
                          </span>
                          {typeof item.badge === 'number' && (
                            <span
                              className={`rounded-full px-2 py-0.5 font-mono text-[13px] font-semibold ${
                                active
                                  ? 'bg-brand text-white'
                                  : 'bg-surface-muted text-text-muted'
                              }`}
                            >
                              {item.badge}
                            </span>
                          )}
                        </span>
                        <span className="mt-0.5 block truncate text-[13px] text-text-muted">
                          {item.caption}
                        </span>
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </nav>

          {/* Pinned Click Target Card */}
          {!sidebarCollapsed && (
            <div className="border-t border-border p-4">
              <div className="rounded-2xl border border-border bg-surface-muted/80 p-3.5">
                <p className="text-[13px] font-bold text-text">
                  Target repository
                </p>
                <div className="mt-1.5 flex items-center justify-between gap-1">
                  <span className="font-mono text-[13px] font-semibold text-brand">
                    pallets/click
                  </span>
                  <span className="rounded-md bg-white px-2 py-0.5 font-mono text-[13px] text-text-muted">
                    {releaseTag}
                  </span>
                </div>

                <div className="mt-2.5 flex items-center justify-between gap-2">
                  <span className="font-mono text-[13px] text-text-muted">
                    {commitSha.slice(0, 7)}
                  </span>
                  <button
                    type="button"
                    onClick={() => void copyCommit()}
                    className="inline-flex items-center gap-1 rounded-lg border border-border bg-white px-2 py-1 text-[13px] font-medium text-text hover:border-brand/40"
                  >
                    <CopyIcon className="h-3.5 w-3.5" />
                    SHA
                  </button>
                </div>

                <a
                  href={`https://github.com/pallets/click/commit/${commitSha}`}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-2.5 inline-flex items-center gap-1 text-[13px] font-semibold text-brand hover:underline"
                >
                  View commit on GitHub
                  <ExternalLinkIcon className="h-3.5 w-3.5" />
                </a>
              </div>
            </div>
          )}
        </aside>

        {/* Main Shell */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Header */}
          <header className="sticky top-0 z-30 flex min-h-16 flex-wrap items-center justify-between gap-3 border-b border-border bg-surface/95 px-4 py-2 backdrop-blur-sm sm:px-8">
            <div className="flex min-w-0 items-center gap-3">
              <img
                src={brandLogo3d}
                alt=""
                className="h-9 w-9 rounded-xl border border-border object-cover lg:hidden"
              />
              <div className="min-w-0">
                <p className="truncate text-[14px] text-text-muted">
                  Task Factory
                  <span className="mx-1.5">/</span>
                  <strong className="font-semibold text-text">
                    {currentNav.label}
                  </strong>
                  {activePage === 'inspector' && selectedTask && (
                    <>
                      <span className="mx-1.5">/</span>
                      <span className="font-mono text-[13px] text-brand">
                        {selectedTask.task_id}
                      </span>
                    </>
                  )}
                </p>
              </div>
            </div>

            {/* Center Live Active Run Pill */}
            {liveRunState.isRunning && (
              <button
                type="button"
                onClick={() => setActivePage('pipeline')}
                className="inline-flex items-center gap-2 rounded-full border border-running/30 bg-running-soft px-3.5 py-1.5 text-[13px] font-semibold text-running transition hover:bg-running hover:text-white"
              >
                <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-current" />
                <span>
                  {liveRunState.activeLabel} · {liveRunState.progressPercent}% ·{' '}
                  <span className="font-mono">
                    {formatDurationSeconds(liveRunState.elapsedSeconds)}
                  </span>
                </span>
              </button>
            )}

            {/* Right: Real Health Chips + Glossary Button */}
            <div className="relative flex flex-wrap items-center gap-2 text-[13px]">
              {isMockMode && (
                <span className="rounded-full border border-warning/30 bg-warning-soft px-3 py-1 font-semibold text-warning">
                  Demo Mocks
                </span>
              )}

              {/* Docker Chip */}
              <button
                type="button"
                onClick={() =>
                  setHealthPopover((c) => (c === 'docker' ? null : 'docker'))
                }
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-semibold transition ${
                  healthError
                    ? 'border-error/30 bg-error-soft text-error'
                    : health?.docker
                      ? 'border-success/25 bg-success-soft text-success'
                      : 'border-error/25 bg-error-soft text-error'
                }`}
              >
                <span
                  className={`h-2 w-2 rounded-full ${
                    health?.docker ? 'bg-success' : 'bg-error'
                  }`}
                />
                Docker {health?.docker ? '✓' : '✗'}
              </button>

              {/* Harbor Chip */}
              <button
                type="button"
                onClick={() =>
                  setHealthPopover((c) => (c === 'harbor' ? null : 'harbor'))
                }
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-semibold transition ${
                  health?.harbor_version
                    ? 'border-success/25 bg-success-soft text-success'
                    : 'border-border bg-surface-muted text-text-muted'
                }`}
              >
                Harbor {health?.harbor_version ?? '—'}
              </button>

              {/* LLM Model Chip (only shown when backend reports llm_model) */}
              {health?.llm_model && (
                <button
                  type="button"
                  onClick={() =>
                    setHealthPopover((c) => (c === 'llm' ? null : 'llm'))
                  }
                  className="hidden items-center gap-1.5 rounded-full border border-border bg-white px-3 py-1 font-mono text-[13px] font-medium text-text sm:inline-flex"
                >
                  <CpuIcon className="h-3.5 w-3.5 text-brand" />
                  {health.llm_model}
                </button>
              )}

              {/* Glossary Drawer Button */}
              <button
                type="button"
                onClick={() => setGlossaryOpen(true)}
                aria-label="Open terminology glossary"
                className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-border bg-white text-text-muted hover:border-brand hover:text-brand"
              >
                <HelpIcon className="h-4 w-4" />
              </button>

              {/* Interactive Health Details Popover */}
              {healthPopover && (
                <div className="surface-3d absolute right-0 top-12 z-40 w-80 rounded-2xl p-4 shadow-lg">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-3">
                      <img
                        src={
                          healthPopover === 'harbor'
                            ? harborTrophyImg
                            : dockerCubeImg
                        }
                        alt=""
                        className="h-11 w-11 rounded-xl border border-border object-cover"
                      />
                      <div>
                        <p className="text-[14px] font-bold text-text">
                          {healthPopover === 'docker'
                            ? 'Docker Engine'
                            : healthPopover === 'harbor'
                              ? 'Harbor Verifier CLI'
                              : 'Configured LLM Engine'}
                        </p>
                        <p className="text-[13px] text-text-muted">
                          {healthPopover === 'docker'
                            ? health?.docker
                              ? 'Connected and isolating sandboxes'
                              : 'Start Docker Desktop to enable checks'
                            : healthPopover === 'harbor'
                              ? health?.harbor_version
                                ? `Version ${health.harbor_version} active`
                                : 'Install harbor==0.25.* in tool venv'
                              : `${health?.llm_provider || 'provider'} / ${health?.llm_model || 'unset'}`}
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setHealthPopover(null)}
                      aria-label="Close popover"
                      className="rounded-lg p-1 text-text-muted hover:bg-surface-muted"
                    >
                      <XMarkIcon className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              )}
            </div>
          </header>

          {/* Mobile Tabs */}
          <nav
            aria-label="Mobile navigation"
            className="flex gap-2 overflow-x-auto border-b border-border bg-surface px-4 py-2.5 lg:hidden"
          >
            {navItems.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setActivePage(item.id)}
                className={`shrink-0 rounded-xl px-4 py-2 text-[14px] font-semibold ${
                  activePage === item.id
                    ? 'bg-brand text-white'
                    : 'bg-surface-muted text-text-muted'
                }`}
              >
                {item.label}
                {typeof item.badge === 'number' ? ` (${item.badge})` : ''}
              </button>
            ))}
          </nav>

          {/* Page Container */}
          <div className="mx-auto w-full max-w-[1280px] flex-1 px-4 py-6 sm:px-8 sm:py-8">
            <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
              <div>
                <h2 className="text-2xl font-bold tracking-tight text-text">
                  {currentNav.label}
                </h2>
                <p className="mt-1 text-[15px] text-text-muted">
                  {currentNav.caption}
                </p>
              </div>
            </div>

            {/* Keep PipelineRunner mounted so SSE telemetry continues seamlessly while browsing tabs */}
            <div className={activePage === 'pipeline' ? 'block' : 'hidden'}>
              <PipelineRunner
                health={health}
                onRunComplete={() => void syncWorkspaceData()}
                onOpenTasks={handleOpenTasksForRun}
                onInspectTaskById={handleInspectTaskById}
                onLiveStateChange={setLiveRunState}
                onNotify={notify}
              />
            </div>

            {activePage === 'variations' && (
              <VariationsTable
                tasks={tasks}
                runs={runs}
                selectedRunId={selectedRunFilter}
                onRunFilterChange={setSelectedRunFilter}
                isLoading={tasksLoading}
                error={tasksError}
                onRefresh={() => void syncWorkspaceData()}
                onSelectTask={handleSelectTask}
                onGoToGenerate={() => setActivePage('pipeline')}
                onNotify={notify}
              />
            )}

            {activePage === 'inspector' && (
              <TaskInspector
                task={selectedTask}
                tasks={tasks}
                runs={runs}
                selectedRunId={selectedRunFilter}
                onRunFilterChange={setSelectedRunFilter}
                isLoading={tasksLoading}
                error={tasksError}
                onRefresh={() => void syncWorkspaceData()}
                onSelectTask={handleSelectTask}
                onGoToGenerate={() => setActivePage('pipeline')}
                onNotify={notify}
              />
            )}

            <footer className="mt-12 border-t border-border py-5">
              <div className="flex flex-wrap items-center justify-between gap-3 text-[13px] text-text-muted">
                <p>
                  Innodata AI Hackathon 2026 · Track 1 · pallets/click{' '}
                  {releaseTag} · Harbor {health?.harbor_version ?? '0.25.0'}
                </p>
                <div className="flex items-center gap-4">
                  <a
                    href="https://github.com/Abhishekkumar071/innodata-coding-task-factory"
                    target="_blank"
                    rel="noreferrer"
                    className="font-medium hover:text-brand"
                  >
                    GitHub Repository
                  </a>
                  <button
                    type="button"
                    onClick={() => setGlossaryOpen(true)}
                    className="font-medium hover:text-brand"
                  >
                    Terminology Guide
                  </button>
                </div>
              </div>
            </footer>
          </div>
        </main>
      </div>

      {/* Plain-Language Glossary Slide-Over Drawer */}
      {glossaryOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Task Factory terminology glossary"
          className="fixed inset-0 z-50 flex justify-end bg-slate-950/35 backdrop-blur-[1px]"
          onClick={() => setGlossaryOpen(false)}
        >
          <div
            className="h-full w-full max-w-md overflow-y-auto bg-surface p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-border pb-4">
              <div>
                <h2 className="text-lg font-bold text-text">
                  Plain-Language Glossary
                </h2>
                <p className="text-[13px] text-text-muted">
                  Benchmark verification terms explained clearly
                </p>
              </div>
              <button
                type="button"
                onClick={() => setGlossaryOpen(false)}
                aria-label="Close glossary"
                className="rounded-xl p-2 text-text-muted hover:bg-surface-muted hover:text-text"
              >
                <XMarkIcon className="h-5 w-5" />
              </button>
            </div>

            <div className="mt-5 space-y-4">
              {GLOSSARY_ENTRIES.map((entry) => (
                <div
                  key={entry.term}
                  className="rounded-2xl border border-border bg-surface-muted/70 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-[13px] font-bold text-brand">
                      {entry.term}
                    </span>
                    <span className="rounded-full bg-white px-2.5 py-0.5 text-[13px] font-semibold text-text">
                      {entry.uiLabel}
                    </span>
                  </div>
                  <p className="mt-2 text-[14px] leading-relaxed text-text-muted">
                    {entry.explanation}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Toasts */}
      {toasts.length > 0 && (
        <div
          aria-live="polite"
          className="fixed bottom-5 right-5 z-50 flex flex-col gap-2"
        >
          {toasts.map((toast) => (
            <div
              key={toast.id}
              className={`flex items-center gap-2 rounded-2xl border px-4 py-3 text-[13px] font-semibold shadow-lg ${
                toast.tone === 'success'
                  ? 'border-success/30 bg-success text-white'
                  : toast.tone === 'error'
                    ? 'border-error/30 bg-error text-white'
                    : 'border-border bg-slate-900 text-white'
              }`}
            >
              {toast.tone === 'success' && <CheckIcon className="h-4 w-4" />}
              <span>{toast.message}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export default App
