import { useCallback, useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import DiffViewer from 'react-diff-viewer-continued'
import remarkGfm from 'remark-gfm'
import harborTrophyImg from '../../assets/3d/harbor-verified-trophy-3d.jpg'
import dockerCubeImg from '../../assets/3d/docker-sandbox-cube-3d.jpg'
import teamReviewImg from '../../assets/3d/engineer-team-review-3d.jpg'
import type {
  RunSummary,
  TaskInspector as TaskInspectorData,
  TaskSummary,
  ValidationMode,
  ValidationOutcome,
} from '../../types/api'
import {
  ApiRequestError,
  exportTask,
  getTask,
  getTaskLogs,
  mutateTask,
  validateTask,
  type TaskLogEvidence,
} from '../../services/api'
import {
  AlertIcon,
  CheckIcon,
  CopyIcon,
  DownloadIcon,
  FlaskIcon,
  RefreshIcon,
  SearchIcon,
  ShieldCheckIcon,
  XMarkIcon,
} from '../../components/Icons'
import {
  buildHarborPackageTree,
  extractInstructionSummary,
  formatDifficultyLabel,
  formatReadableTestName,
  formatTaskStatus,
  formatValidationMode,
  getAxisMeta,
  getDifficultyTone,
  getTaskStatusTone,
  getToneClasses,
  parseMultiFilePatch,
} from '../../utils/taskHelpers'

interface TaskInspectorProps {
  task: TaskSummary | null
  tasks: TaskSummary[]
  runs?: RunSummary[]
  selectedRunId?: string
  onRunFilterChange?: (runId: string) => void
  isLoading: boolean
  error: string | null
  onRefresh: () => void
  onSelectTask: (task: TaskSummary) => void
  onGoToGenerate?: () => void
  onNotify?: (message: string, tone?: 'success' | 'error' | 'info') => void
}

type InspectorTab =
  | 'overview'
  | 'instructions'
  | 'solution'
  | 'tests'
  | 'validation'
  | 'package'

interface TaskLoadState {
  taskId: string
  data: TaskInspectorData | null
  errorMessage: string | null
  statusCode: number | null
}

function getLogEvidenceKey(
  mode: ValidationMode,
  mutantId: string | null,
): TaskLogEvidence | null {
  if (mode === 'harbor_nop') return 'harbor_nop'
  if (mode === 'harbor_oracle') return 'harbor_oracle'
  if (mode === 'mutant' && mutantId) return `mutant_${mutantId}`
  if (mode === 'stage1_base' || mode === 'stage1_oracle') return 'stage1_attempt_1'
  return null
}

function TaskInspectorContent({
  task,
  onRefresh,
  onNotify,
}: {
  task: TaskSummary
  onRefresh: () => void
  onNotify?: (message: string, tone?: 'success' | 'error' | 'info') => void
}) {
  const [activeTab, setActiveTab] = useState<InspectorTab>('overview')
  const [loadState, setLoadState] = useState<TaskLoadState>({
    taskId: '',
    data: null,
    errorMessage: null,
    statusCode: null,
  })
  const [reloadNonce, setReloadNonce] = useState(0)

  const [isValidating, setIsValidating] = useState(false)
  const [isMutating, setIsMutating] = useState(false)
  const [isExporting, setIsExporting] = useState(false)
  const [confirmAction, setConfirmAction] = useState<'validate' | 'mutate' | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [validationOverride, setValidationOverride] = useState<
    ValidationOutcome[] | null
  >(null)

  const [showRawPatch, setShowRawPatch] = useState(false)
  const [splitDiffView, setSplitDiffView] = useState(true)
  const [regressionSearch, setRegressionSearch] = useState('')
  const [showRegressionList, setShowRegressionList] = useState(false)

  // Evidence log viewer state
  const [selectedEvidence, setSelectedEvidence] =
    useState<TaskLogEvidence | ''>('harbor_oracle')
  const [logCache, setLogCache] = useState<{
    key: string
    content: string
    error: string | null
  } | null>(null)

  const taskId = task.task_id

  useEffect(() => {
    let active = true
    getTask(taskId)
      .then((data) => {
        if (!active) return
        setLoadState({
          taskId,
          data,
          errorMessage: null,
          statusCode: 200,
        })
        if (!data.package_path) {
          const firstAttempt = data.stage1_attempts?.[0]
          setSelectedEvidence(
            firstAttempt
              ? (`stage1_attempt_${firstAttempt.attempt}` as TaskLogEvidence)
              : '',
          )
        } else {
          setSelectedEvidence('harbor_oracle')
        }
      })
      .catch((err: unknown) => {
        if (!active) return
        setLoadState({
          taskId,
          data: null,
          errorMessage:
            err instanceof Error ? err.message : 'Failed to load task details.',
          statusCode: err instanceof ApiRequestError ? err.statusCode : null,
        })
        setSelectedEvidence('')
      })
    return () => {
      active = false
    }
  }, [taskId, reloadNonce])

  const loadedDetail = loadState.taskId === taskId ? loadState.data : null
  const hasLoadableEvidence = Boolean(
    selectedEvidence &&
      loadedDetail &&
      (Boolean(loadedDetail.package_path) ||
        (loadedDetail.stage1_attempts && loadedDetail.stage1_attempts.length > 0)),
  )

  const logKey = `${taskId}:${selectedEvidence}`
  const logLoading =
    activeTab === 'validation' && hasLoadableEvidence && logCache?.key !== logKey
  const logContent = logCache?.key === logKey ? logCache.content : ''
  const logError = logCache?.key === logKey ? logCache.error : null

  useEffect(() => {
    if (activeTab !== 'validation' || !hasLoadableEvidence || !selectedEvidence) {
      return
    }
    let active = true

    getTaskLogs(taskId, selectedEvidence)
      .then((content) => {
        if (active) {
          setLogCache({ key: logKey, content, error: null })
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setLogCache({
            key: logKey,
            content: '',
            error:
              err instanceof Error ? err.message : 'Log file not available.',
          })
        }
      })

    return () => {
      active = false
    }
  }, [activeTab, hasLoadableEvidence, logKey, selectedEvidence, taskId])

  const copyText = useCallback(
    async (value: string, label: string) => {
      try {
        await navigator.clipboard.writeText(value)
        onNotify?.(`${label} copied`, 'success')
      } catch {
        onNotify?.(`Could not copy ${label}`, 'error')
      }
    },
    [onNotify],
  )

  const handleExport = async () => {
    setIsExporting(true)
    setActionError(null)
    try {
      const blob = await exportTask(taskId)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download =
        blob.type === 'text/plain'
          ? `task-${taskId}-mock-preview.txt`
          : `${taskId}.zip`
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      onNotify?.(
        blob.type === 'text/plain'
          ? 'Mock preview exported'
          : `Downloaded ${taskId}.zip`,
        'success',
      )
    } catch (err) {
      setActionError(
        err instanceof Error ? err.message : 'Unable to download ZIP package.',
      )
    } finally {
      setIsExporting(false)
    }
  }

  const runValidationAction = async () => {
    setConfirmAction(null)
    setIsValidating(true)
    setActionError(null)
    try {
      const result = await validateTask(taskId)
      setValidationOverride(result)
      setActiveTab('validation')
      setReloadNonce((n) => n + 1)
      onRefresh()
      onNotify?.('Harbor validation finished', 'success')
    } catch (err) {
      setActionError(
        err instanceof Error ? err.message : 'Harbor validation failed.',
      )
    } finally {
      setIsValidating(false)
    }
  }

  const runMutationAction = async () => {
    setConfirmAction(null)
    setIsMutating(true)
    setActionError(null)
    try {
      const result = await mutateTask(taskId)
      setValidationOverride((prev) => {
        const existing = prev ?? loadState.data?.validations ?? []
        return [
          ...existing.filter((v) => v.mode !== 'mutant'),
          ...result.filter((v) => v.mode === 'mutant'),
        ]
      })
      setActiveTab('validation')
      setReloadNonce((n) => n + 1)
      onRefresh()
      onNotify?.(`Mutation check finished (${result.length} outcomes)`, 'success')
    } catch (err) {
      setActionError(
        err instanceof Error ? err.message : 'Mutation testing failed.',
      )
    } finally {
      setIsMutating(false)
    }
  }

  const openStageLog = (attempt: number) => {
    setSelectedEvidence(`stage1_attempt_${attempt}`)
    setActiveTab('validation')
  }

  // Loading skeleton while switching task
  if (loadState.taskId !== taskId) {
    return (
      <div className="space-y-4">
        <div className="h-44 animate-pulse rounded-3xl border border-border bg-white" />
        <div className="h-80 animate-pulse rounded-3xl border border-border bg-white" />
      </div>
    )
  }

  // Legacy 404 fallback ONLY if backend returned 404
  const data = loadState.data
  if (!data) {
    const isUnpackaged404 =
      loadState.statusCode === 404 &&
      ['proposed', 'synthesized', 'precheck_failed', 'rejected'].includes(
        task.status,
      )

    return (
      <div className="space-y-5">
        <div className="surface-3d rounded-3xl p-6">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-xl font-bold text-text">{task.title}</h2>
              <p className="mt-1 font-mono text-[13px] text-text-muted">
                {task.task_id}
              </p>
            </div>
            <span
              className={`rounded-full px-3 py-1 text-[13px] font-semibold ${getToneClasses(
                getTaskStatusTone(task.status),
              )}`}
            >
              {formatTaskStatus(task.status)}
            </span>
          </div>

          <div className="mt-5 rounded-2xl border border-error/25 bg-error-soft p-4">
            <p className="font-semibold text-error">
              {isUnpackaged404
                ? 'This task did not produce a Harbor package'
                : 'Unable to load task details'}
            </p>
            <p className="mt-1 text-[14px] text-text">
              {task.reject_reason || loadState.errorMessage}
            </p>
          </div>
        </div>
      </div>
    )
  }

  const effectiveStatus = (data.status || task.status) as TaskSummary['status']
  const effectiveAxis = getAxisMeta((data.axis as string) || task.axis)
  const effectiveDifficulty = (data.difficulty as string) || task.difficulty
  const effectiveTitle = data.title || task.title
  const effectiveTargetFiles =
    data.target_files && data.target_files.length > 0
      ? data.target_files
      : task.target_files
  const effectiveRejectReason = data.reject_reason || task.reject_reason || null
  const stage1Attempts = data.stage1_attempts ?? []
  const hasPackage = Boolean(data.package_path)

  const displayedValidations = validationOverride ?? data.validations
  const mutantValidations = displayedValidations.filter(
    (v) => v.mode === 'mutant',
  )
  const killedMutants = mutantValidations.filter((v) => v.accepted).length
  const meaningfulKills = mutantValidations.filter(
    (v) => v.accepted && v.passed_regression === v.total_regression,
  ).length

  const mutantIds = [
    ...new Set(
      displayedValidations
        .filter((v) => v.mode === 'mutant' && v.mutant_id)
        .map((v) => v.mutant_id as string),
    ),
  ]

  const evidenceOptions: Array<{ value: TaskLogEvidence; label: string }> = [
    ...stage1Attempts.map((att) => ({
      value: `stage1_attempt_${att.attempt}` as TaskLogEvidence,
      label: `Sandbox Attempt ${att.attempt}`,
    })),
    ...(hasPackage
      ? [
          { value: 'harbor_nop' as TaskLogEvidence, label: 'Harbor Baseline (NOP)' },
          { value: 'harbor_oracle' as TaskLogEvidence, label: 'Harbor Reference (Oracle)' },
        ]
      : []),
    ...mutantIds.map((mId) => ({
      value: `mutant_${mId}` as TaskLogEvidence,
      label: `Mutant ${mId}`,
    })),
  ]

  const parsedFileDiffs = parseMultiFilePatch(data.solution_patch)
  const instructionSummary = extractInstructionSummary(data.instruction_md)
  const packageTree = buildHarborPackageTree(data.fail_to_pass)

  const filteredRegressionTests = regressionSearch.trim()
    ? data.pass_to_pass.filter((node) =>
        node.toLowerCase().includes(regressionSearch.trim().toLowerCase()),
      )
    : data.pass_to_pass

  const availableTabs: Array<{ id: InspectorTab; label: string }> = [
    { id: 'overview', label: 'Overview' },
    { id: 'instructions', label: 'Instructions' },
    { id: 'solution', label: `Solution (${parsedFileDiffs.length})` },
    { id: 'tests', label: `Tests (${data.fail_to_pass.length})` },
    { id: 'validation', label: 'Validation & Logs' },
    ...(hasPackage ? [{ id: 'package' as const, label: 'Package' }] : []),
  ]

  return (
    <div className="space-y-5">
      {/* Header Card */}
      <section className="surface-3d rounded-3xl p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className="rounded-lg px-2.5 py-1 text-[13px] font-semibold"
                style={{
                  backgroundColor: effectiveAxis.bgSoft,
                  color: effectiveAxis.color,
                }}
              >
                {effectiveAxis.label}
              </span>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[13px] font-semibold ${getDifficultyTone(
                  effectiveDifficulty,
                )}`}
              >
                {formatDifficultyLabel(effectiveDifficulty)}
              </span>
              <span
                className={`rounded-full px-3 py-0.5 text-[13px] font-semibold ${getToneClasses(
                  getTaskStatusTone(effectiveStatus),
                )}`}
              >
                {formatTaskStatus(effectiveStatus)}
              </span>
            </div>

            <h2 className="mt-3 text-xl font-bold text-text">
              {effectiveTitle}
            </h2>

            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="break-all font-mono text-[13px] text-text-muted">
                {taskId}
              </span>
              <button
                type="button"
                onClick={() => void copyText(taskId, 'Task ID')}
                className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface-muted px-2.5 py-1 text-[13px] font-medium text-text hover:border-brand/40"
              >
                <CopyIcon className="h-3.5 w-3.5" />
                Copy
              </button>
            </div>
          </div>

          {/* Actions */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleExport}
              disabled={isExporting || !hasPackage}
              title={
                !hasPackage
                  ? 'Available only once packaged'
                  : 'Download Harbor package archive'
              }
              className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3.5 py-2 text-[13px] font-semibold text-text hover:bg-surface-muted disabled:opacity-45"
            >
              <DownloadIcon className="h-4 w-4" />
              {isExporting ? 'Exporting...' : 'Download ZIP'}
            </button>

            <button
              type="button"
              onClick={() => setConfirmAction('validate')}
              disabled={isValidating || isMutating || !hasPackage}
              title={
                !hasPackage
                  ? 'Available only once packaged'
                  : 'Re-run Harbor NOP and Oracle checks'
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-brand px-3.5 py-2 text-[13px] font-semibold text-white hover:bg-brand-hover disabled:opacity-45"
            >
              <ShieldCheckIcon className="h-4 w-4" />
              {isValidating ? 'Running Harbor...' : 'Re-run Harbor'}
            </button>

            <button
              type="button"
              onClick={() => setConfirmAction('mutate')}
              disabled={isMutating || isValidating || !hasPackage}
              title={
                !hasPackage
                  ? 'Available only once packaged'
                  : 'Run AST mutation tests'
              }
              className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3.5 py-2 text-[13px] font-semibold text-text hover:bg-surface-muted disabled:opacity-45"
            >
              <FlaskIcon className="h-4 w-4" />
              {isMutating ? 'Mutating...' : 'Run Mutations'}
            </button>
          </div>
        </div>

        {/* Inline Confirm Prompt */}
        {confirmAction && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand/30 bg-brand-soft p-4">
            <p className="text-[14px] font-medium text-text">
              {confirmAction === 'validate'
                ? 'Run full Harbor Baseline (0.0) and Reference (1.0) verification in Docker? This takes 1-3 minutes.'
                : 'Inject AST mutants and run tests to measure kill rate? This may take several minutes.'}
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setConfirmAction(null)}
                className="rounded-xl border border-border bg-white px-3.5 py-1.5 text-[13px] font-semibold text-text"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() =>
                  void (confirmAction === 'validate'
                    ? runValidationAction()
                    : runMutationAction())
                }
                className="rounded-xl bg-brand px-4 py-1.5 text-[13px] font-semibold text-white hover:bg-brand-hover"
              >
                Start now
              </button>
            </div>
          </div>
        )}

        {actionError && (
          <p className="mt-4 rounded-xl border border-error/25 bg-error-soft p-3 text-[13px] text-error">
            {actionError}
          </p>
        )}

        {/* Verdict Banner (Works for BOTH verified AND unpackaged failed tasks!) */}
        <div className="mt-5">
          {effectiveStatus === 'harbor_passed' ? (
            <div className="flex flex-wrap items-center gap-4 rounded-2xl border border-success/25 bg-success-soft p-4">
              <img
                src={harborTrophyImg}
                alt="Verified badge"
                className="h-14 w-14 rounded-xl border border-success/25 object-cover"
              />
              <div className="min-w-0 flex-1">
                <p className="text-[15px] font-bold text-success">
                  Harbor Verified — Baseline fails (0.0) & Reference passes (1.0)
                </p>
                <p className="mt-0.5 text-[13px] text-text">
                  Unchanged click fails all {data.fail_to_pass.length} feature tests;
                  solution.patch passes all {data.fail_to_pass.length} feature tests
                  {data.pass_to_pass.length > 0
                    ? ` and ${data.pass_to_pass.length.toLocaleString()} existing regression tests`
                    : ''}.
                </p>
              </div>
            </div>
          ) : !hasPackage ||
            effectiveStatus === 'precheck_failed' ||
            effectiveStatus === 'rejected' ||
            effectiveStatus === 'harbor_failed' ? (
            <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-error/25 bg-error-soft p-4">
              <div className="flex items-start gap-3">
                <img
                  src={dockerCubeImg}
                  alt="Sandbox check"
                  className="h-12 w-12 shrink-0 rounded-xl border border-error/20 object-cover"
                />
                <div>
                  <p className="text-[15px] font-bold text-error">
                    {!hasPackage
                      ? 'Not packaged — stopped before Harbor creation'
                      : 'Harbor validation did not pass acceptance rules'}
                  </p>
                  <p className="mt-1 break-words text-[14px] text-text">
                    {effectiveRejectReason ||
                      'Review the Stage 1 attempt or Harbor trial logs below for root-cause tracebacks.'}
                  </p>
                </div>
              </div>
              {(stage1Attempts.length > 0 || hasPackage) && (
                <button
                  type="button"
                  onClick={() =>
                    openStageLog(
                      stage1Attempts.length > 0
                        ? stage1Attempts[stage1Attempts.length - 1].attempt
                        : 1,
                    )
                  }
                  className="shrink-0 rounded-xl bg-error px-4 py-2 text-[13px] font-semibold text-white hover:opacity-90"
                >
                  Inspect sandbox log
                </button>
              )}
            </div>
          ) : (
            <div className="rounded-2xl border border-running/20 bg-running-soft p-4 text-[14px] text-running">
              Packaged and ready for Harbor verification. Click{' '}
              <strong>Re-run Harbor</strong> above to run NOP & Oracle.
            </div>
          )}
        </div>
      </section>

      {/* Tabs Card */}
      <section className="surface-3d overflow-hidden rounded-3xl">
        <div className="border-b border-border bg-surface-muted/45 px-4 py-3">
          <div className="flex gap-1.5 overflow-x-auto">
            {availableTabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`shrink-0 rounded-xl px-4 py-2 text-[13px] font-semibold transition ${
                  activeTab === tab.id
                    ? 'bg-brand text-white shadow-2xs'
                    : 'text-text-muted hover:bg-white hover:text-text'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <div className="p-5 sm:p-6">
          {/* OVERVIEW */}
          {activeTab === 'overview' && (
            <div className="space-y-6">
              <div>
                <h3 className="text-base font-bold text-text">Feature summary</h3>
                <p className="mt-2 rounded-2xl border border-border bg-surface-muted/70 p-4 text-[14px] leading-relaxed text-text">
                  {instructionSummary || effectiveTitle}
                </p>
              </div>

              <div className="grid gap-4 sm:grid-cols-3">
                <div className="rounded-2xl border border-border bg-white p-4">
                  <p className="text-[13px] font-semibold text-text-muted">
                    Baseline (Harbor NOP)
                  </p>
                  <p className="mt-2 font-mono text-2xl font-bold text-text">
                    {task.nop_reward !== null ? task.nop_reward : '—'}
                  </p>
                  <p className="mt-1 text-[13px] text-text-muted">
                    Must equal 0.0 (unpatched fails new tests)
                  </p>
                </div>

                <div className="rounded-2xl border border-border bg-white p-4">
                  <p className="text-[13px] font-semibold text-text-muted">
                    Reference (Harbor Oracle)
                  </p>
                  <p className="mt-2 font-mono text-2xl font-bold text-text">
                    {task.oracle_reward !== null ? task.oracle_reward : '—'}
                  </p>
                  <p className="mt-1 text-[13px] text-text-muted">
                    Must equal 1.0 (patch passes all tests)
                  </p>
                </div>

                <div className="rounded-2xl border border-border bg-white p-4">
                  <p className="text-[13px] font-semibold text-text-muted">
                    Mutation kill score
                  </p>
                  <p className="mt-2 font-mono text-2xl font-bold text-text">
                    {mutantValidations.length > 0
                      ? `${killedMutants}/${mutantValidations.length}`
                      : task.mutation_total > 0
                        ? `${task.mutation_killed}/${task.mutation_total}`
                        : '—'}
                  </p>
                  <p className="mt-1 text-[13px] text-text-muted">
                    AST bugs detected by feature test suite
                  </p>
                </div>
              </div>

              {/* Stage 1 Repair Attempts History */}
              {stage1Attempts.length > 0 && (
                <div>
                  <h3 className="text-base font-bold text-text">
                    Stage 1 Docker sandbox attempts ({stage1Attempts.length})
                  </h3>
                  <div className="mt-3 space-y-2.5">
                    {stage1Attempts.map((att) => (
                      <div
                        key={att.attempt}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-surface-muted/60 p-4"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono text-[13px] font-bold text-text">
                              Attempt #{att.attempt}
                            </span>
                            <span
                              className={`rounded-full px-2.5 py-0.5 text-[13px] font-semibold ${
                                att.patch_applies &&
                                att.base_feature_failed &&
                                att.oracle_passed
                                  ? 'bg-success-soft text-success'
                                  : 'bg-error-soft text-error'
                              }`}
                            >
                              {att.patch_applies &&
                              att.base_feature_failed &&
                              att.oracle_passed
                                ? 'Passed'
                                : 'Repaired / Failed'}
                            </span>
                            <span className="font-mono text-[13px] text-text-muted">
                              {att.duration_sec.toFixed(1)}s
                            </span>
                          </div>
                          {att.error_summary && (
                            <p className="mt-1 break-words text-[13px] text-error">
                              {att.error_summary}
                            </p>
                          )}
                        </div>
                        <button
                          type="button"
                          onClick={() => openStageLog(att.attempt)}
                          className="rounded-xl border border-border bg-white px-3 py-1.5 text-[13px] font-semibold text-brand hover:bg-brand-soft"
                        >
                          View log →
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Target files */}
              <div>
                <h3 className="text-base font-bold text-text">Target files</h3>
                {effectiveTargetFiles.length === 0 ? (
                  <p className="mt-2 text-[14px] text-text-muted">
                    No target files recorded.
                  </p>
                ) : (
                  <div className="mt-2 flex flex-wrap gap-2">
                    {effectiveTargetFiles.map((file) => (
                      <span
                        key={file}
                        className="rounded-xl border border-border bg-surface-muted px-3 py-1.5 font-mono text-[13px] text-text"
                      >
                        {file}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* INSTRUCTIONS */}
          {activeTab === 'instructions' && (
            <div className="space-y-4">
              <div className="flex items-center justify-between gap-2">
                <p className="text-[13px] text-text-muted">
                  Rendered <span className="font-mono">instruction.md</span>{' '}
                  exactly as seen by evaluated AI coding agents.
                </p>
                {data.instruction_md && (
                  <button
                    type="button"
                    onClick={() =>
                      void copyText(data.instruction_md, 'Instructions')
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text"
                  >
                    <CopyIcon className="h-3.5 w-3.5" />
                    Copy Markdown
                  </button>
                )}
              </div>

              <div className="markdown-body rounded-2xl border border-border bg-white p-5 sm:p-6">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {data.instruction_md || 'No instructions recorded.'}
                </ReactMarkdown>
              </div>
            </div>
          )}

          {/* SOLUTION PATCH (MULTI-FILE SUPPORT!) */}
          {activeTab === 'solution' && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-[13px] text-text-muted">
                  Reference patch strictly confined to{' '}
                  <span className="font-mono">src/click/**</span>
                </p>

                <div className="flex flex-wrap items-center gap-2">
                  {!showRawPatch && (
                    <button
                      type="button"
                      onClick={() => setSplitDiffView((s) => !s)}
                      className="rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text hover:bg-white"
                    >
                      {splitDiffView ? 'Unified view' : 'Side-by-side view'}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setShowRawPatch((r) => !r)}
                    className="rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text hover:bg-white"
                  >
                    {showRawPatch ? 'Visual diff' : 'Show raw diff'}
                  </button>
                  {data.solution_patch && (
                    <button
                      type="button"
                      onClick={() =>
                        void copyText(data.solution_patch, 'Solution patch')
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3 py-1.5 text-[13px] font-semibold text-text"
                    >
                      <CopyIcon className="h-3.5 w-3.5" />
                      Copy patch
                    </button>
                  )}
                </div>
              </div>

              {!data.solution_patch.trim() ? (
                <p className="rounded-2xl bg-surface-muted p-6 text-[14px] text-text-muted">
                  No solution patch recorded for this task.
                </p>
              ) : showRawPatch || parsedFileDiffs.every((d) => !d.parseable) ? (
                <pre className="max-h-[650px] overflow-auto rounded-2xl border border-border bg-[#1b222c] p-4 font-mono text-[13px] leading-relaxed text-gray-100">
                  {data.solution_patch}
                </pre>
              ) : (
                <div className="space-y-4">
                  {parsedFileDiffs.map((diff) => (
                    <div
                      key={diff.filePath}
                      className="overflow-hidden rounded-2xl border border-border bg-white"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface-muted px-4 py-2.5">
                        <span className="font-mono text-[13px] font-semibold text-text">
                          {diff.filePath}
                        </span>
                        <div className="flex gap-2 font-mono text-[13px]">
                          <span className="font-semibold text-success">
                            +{diff.additions}
                          </span>
                          <span className="font-semibold text-error">
                            -{diff.deletions}
                          </span>
                        </div>
                      </div>
                      <div className="max-h-[540px] overflow-auto">
                        <DiffViewer
                          oldValue={diff.oldValue}
                          newValue={diff.newValue}
                          splitView={splitDiffView}
                          showDiffOnly={false}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* FEATURE TESTS */}
          {activeTab === 'tests' && (
            <div className="space-y-6">
              <div>
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-base font-bold text-text">
                      New feature tests ({data.fail_to_pass.length})
                    </h3>
                    <p className="text-[13px] text-text-muted">
                      Tests expected to fail on base commit and pass after the solution patch
                    </p>
                  </div>
                </div>

                {data.fail_to_pass.length === 0 ? (
                  <p className="rounded-xl bg-surface-muted p-4 text-[13px] text-text-muted">
                    No fail_to_pass node IDs collected.
                  </p>
                ) : (
                  <div className="grid gap-2.5 sm:grid-cols-2">
                    {data.fail_to_pass.map((node) => (
                      <div
                        key={node}
                        className="rounded-xl border border-border bg-surface-muted/70 p-3"
                      >
                        <p className="text-[14px] font-semibold text-text">
                          {formatReadableTestName(node)}
                        </p>
                        <p className="mt-1 break-all font-mono text-[13px] text-text-muted">
                          {node}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div>
                <div className="mb-3 flex items-center justify-between gap-2">
                  <h3 className="text-base font-bold text-text">
                    Feature test module source
                  </h3>
                  {data.feature_test_code && (
                    <button
                      type="button"
                      onClick={() =>
                        void copyText(data.feature_test_code, 'Test code')
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text"
                    >
                      <CopyIcon className="h-3.5 w-3.5" />
                      Copy code
                    </button>
                  )}
                </div>

                {data.feature_test_code ? (
                  <div className="max-h-[520px] overflow-auto rounded-2xl border border-border bg-[#1b222c] p-4 font-mono text-[13px] leading-relaxed text-gray-100">
                    {data.feature_test_code.split(/\r?\n/).map((line, idx) => (
                      <div key={idx} className="grid grid-cols-[40px_1fr] gap-3">
                        <span className="select-none text-right text-gray-500">
                          {idx + 1}
                        </span>
                        <span className="whitespace-pre-wrap break-all">
                          {line || ' '}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="rounded-xl bg-surface-muted p-4 text-[13px] text-text-muted">
                    No feature test code saved.
                  </p>
                )}
              </div>

              {/* Regression pass_to_pass (collapsible so 2400+ rows never lag) */}
              <div className="rounded-2xl border border-border p-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h4 className="font-semibold text-text">
                      Existing regression suite ({data.pass_to_pass.length.toLocaleString()} tests)
                    </h4>
                    <p className="text-[13px] text-text-muted">
                      Collected from pallets/click clean baseline runs
                    </p>
                  </div>
                  {data.pass_to_pass.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowRegressionList((s) => !s)}
                      className="rounded-xl border border-border bg-surface-muted px-3.5 py-1.5 text-[13px] font-semibold text-text"
                    >
                      {showRegressionList ? 'Hide list' : 'Browse node IDs'}
                    </button>
                  )}
                </div>

                {showRegressionList && (
                  <div className="mt-4 space-y-3">
                    <div className="relative">
                      <SearchIcon className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" />
                      <input
                        type="search"
                        value={regressionSearch}
                        onChange={(e) => setRegressionSearch(e.target.value)}
                        placeholder="Filter pass_to_pass node IDs..."
                        className="w-full rounded-xl border border-border bg-white py-2 pl-9 pr-3 font-mono text-[13px] outline-none focus:border-brand"
                      />
                    </div>
                    <ul className="max-h-64 space-y-1 overflow-y-auto font-mono text-[13px] text-text-muted">
                      {filteredRegressionTests.slice(0, 100).map((node) => (
                        <li
                          key={node}
                          className="truncate rounded bg-surface-muted px-2.5 py-1 text-text"
                        >
                          {node}
                        </li>
                      ))}
                    </ul>
                    {filteredRegressionTests.length > 100 && (
                      <p className="text-[13px] text-text-muted">
                        Showing first 100 of {filteredRegressionTests.length.toLocaleString()} matches.
                      </p>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* VALIDATION & LOGS COMBINED */}
          {activeTab === 'validation' && (
            <div className="space-y-6">
              {mutantValidations.length > 0 && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div className="rounded-2xl border border-border bg-surface-muted/70 p-4">
                    <p className="text-[13px] text-text-muted">Mutants killed</p>
                    <p className="mt-1 font-mono text-2xl font-bold text-text">
                      {killedMutants}/{mutantValidations.length}
                    </p>
                  </div>
                  <div className="rounded-2xl border border-border bg-surface-muted/70 p-4">
                    <p className="text-[13px] text-text-muted">Kill rate</p>
                    <p className="mt-1 font-mono text-2xl font-bold text-text">
                      {Math.round((killedMutants / mutantValidations.length) * 100)}%
                    </p>
                  </div>
                  <div className="rounded-2xl border border-border bg-surface-muted/70 p-4">
                    <p className="text-[13px] text-text-muted">Meaningful kills</p>
                    <p className="mt-1 font-mono text-2xl font-bold text-text">
                      {meaningfulKills}/{mutantValidations.length}
                    </p>
                  </div>
                </div>
              )}

              {displayedValidations.length > 0 && (
                <div className="overflow-x-auto rounded-2xl border border-border">
                  <table className="w-full min-w-[720px] text-left text-[13px]">
                    <thead className="bg-surface-muted font-semibold text-text-muted">
                      <tr>
                        <th className="px-3.5 py-3">Mode</th>
                        <th className="px-3.5 py-3">Reward</th>
                        <th className="px-3.5 py-3">New Tests</th>
                        <th className="px-3.5 py-3">Existing</th>
                        <th className="px-3.5 py-3">Duration</th>
                        <th className="px-3.5 py-3">Outcome</th>
                        <th className="px-3.5 py-3 text-right">Log</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border bg-white">
                      {displayedValidations.map((val, i) => {
                        const logEv = getLogEvidenceKey(
                          val.mode,
                          val.mutant_id,
                        )
                        return (
                          <tr key={`${val.mode}-${val.mutant_id ?? i}`}>
                            <td className="px-3.5 py-3 font-semibold text-text">
                              {formatValidationMode(val.mode)}
                              {val.mutant_id ? ` (${val.mutant_id})` : ''}
                            </td>
                            <td className="px-3.5 py-3 font-mono text-text">
                              {val.reward ?? '—'}
                            </td>
                            <td className="px-3.5 py-3 font-mono text-text">
                              {val.passed_feature}/{val.total_feature}
                            </td>
                            <td className="px-3.5 py-3 font-mono text-text">
                              {val.passed_regression}/{val.total_regression}
                            </td>
                            <td className="px-3.5 py-3 font-mono text-text-muted">
                              {val.duration_sec.toFixed(1)}s
                            </td>
                            <td className="px-3.5 py-3">
                              <span
                                className={`inline-flex rounded-full px-2.5 py-0.5 text-[13px] font-semibold ${
                                  val.accepted
                                    ? 'bg-success-soft text-success'
                                    : 'bg-error-soft text-error'
                                }`}
                              >
                                {val.mode === 'mutant'
                                  ? val.accepted
                                    ? 'Killed'
                                    : 'Survived'
                                  : val.accepted
                                    ? 'Accepted'
                                    : 'Failed'}
                              </span>
                            </td>
                            <td className="px-3.5 py-3 text-right">
                              {logEv ? (
                                <button
                                  type="button"
                                  onClick={() => setSelectedEvidence(logEv)}
                                  className="font-semibold text-brand hover:underline"
                                >
                                  Load log
                                </button>
                              ) : (
                                '—'
                              )}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {/* Log Viewer */}
              <div className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap gap-1.5">
                    {evidenceOptions.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setSelectedEvidence(opt.value)}
                        className={`rounded-xl px-3 py-1.5 text-[13px] font-semibold transition ${
                          selectedEvidence === opt.value
                            ? 'bg-brand text-white'
                            : 'border border-border bg-white text-text-muted hover:text-text'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  {logContent && (
                    <button
                      type="button"
                      onClick={() => void copyText(logContent, 'Trial log')}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-surface-muted px-3 py-1.5 text-[13px] font-semibold text-text"
                    >
                      <CopyIcon className="h-3.5 w-3.5" />
                      Copy log
                    </button>
                  )}
                </div>

                {evidenceOptions.length === 0 ? (
                  <div className="rounded-2xl border border-border bg-surface-muted p-4 text-[13px] text-text-muted">
                    No Docker sandbox or Harbor logs were recorded for this task (it failed host validation guards before running inside Docker).
                  </div>
                ) : logLoading ? (
                  <div className="h-44 animate-pulse rounded-2xl bg-surface-muted" />
                ) : logError ? (
                  <div className="rounded-2xl border border-warning/30 bg-warning-soft p-4 text-[13px] text-warning">
                    <AlertIcon className="mr-1.5 inline h-4 w-4" />
                    {logError}
                  </div>
                ) : (
                  <pre className="max-h-[540px] overflow-auto whitespace-pre-wrap break-words rounded-2xl bg-[#1b222c] p-4 font-mono text-[13px] leading-relaxed text-gray-100">
                    {logContent || 'No log output found for this source.'}
                  </pre>
                )}
              </div>
            </div>
          )}

          {/* HARBOR PACKAGE TREE */}
          {activeTab === 'package' && hasPackage && (
            <div className="space-y-6">
              <div>
                <h3 className="text-base font-bold text-text">
                  Harbor 0.25.x package layout
                </h3>
                <p className="mt-1 font-mono text-[13px] text-text-muted">
                  {data.package_path}
                </p>

                <div className="mt-4 divide-y divide-border overflow-hidden rounded-2xl border border-border bg-white">
                  {packageTree.map((entry) => (
                    <div
                      key={entry.path}
                      className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[13px]"
                    >
                      <span className="font-mono font-semibold text-text">
                        {entry.path}
                      </span>
                      <span className="text-text-muted">{entry.role}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <div className="mb-2 flex items-center justify-between">
                  <h4 className="font-semibold text-text">task.toml</h4>
                  <button
                    type="button"
                    onClick={() => void copyText(data.task_toml, 'task.toml')}
                    className="inline-flex items-center gap-1 rounded-xl border border-border bg-surface-muted px-3 py-1 text-[13px] font-semibold text-text"
                  >
                    <CopyIcon className="h-3.5 w-3.5" />
                    Copy
                  </button>
                </div>
                <pre className="max-h-80 overflow-auto rounded-2xl border border-border bg-[#1b222c] p-4 font-mono text-[13px] leading-relaxed text-gray-100">
                  {data.task_toml || 'No task.toml content available.'}
                </pre>
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  )
}

export default function TaskInspector({
  task,
  tasks,
  runs = [],
  selectedRunId = 'all',
  onRunFilterChange,
  isLoading,
  error,
  onRefresh,
  onSelectTask,
  onGoToGenerate,
  onNotify,
}: TaskInspectorProps) {
  const [listSearch, setListSearch] = useState('')

  const scopedTasks = useMemo(() => {
    if (!selectedRunId || selectedRunId === 'all') return tasks
    return tasks.filter((item) => item.run_id === selectedRunId)
  }, [selectedRunId, tasks])

  const filteredSidebarTasks = useMemo(() => {
    const q = listSearch.trim().toLowerCase()
    if (!q) return scopedTasks
    return scopedTasks.filter(
      (item) =>
        item.title.toLowerCase().includes(q) ||
        item.task_id.toLowerCase().includes(q),
    )
  }, [listSearch, scopedTasks])

  return (
    <div className="grid min-w-0 gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
      {/* Left Master List */}
      <aside className="surface-3d h-fit overflow-hidden rounded-3xl">
        <div className="border-b border-border p-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-bold text-text">Tasks</h2>
              <p className="text-[13px] text-text-muted">
                {selectedRunId !== 'all' && scopedTasks.length !== tasks.length
                  ? `${scopedTasks.length} in run (${tasks.length} total)`
                  : `${scopedTasks.length} generated`}
              </p>
            </div>
            <button
              type="button"
              onClick={onRefresh}
              disabled={isLoading}
              className="inline-flex items-center gap-1 rounded-xl border border-border bg-white px-3 py-1.5 text-[13px] font-semibold text-text hover:bg-surface-muted disabled:opacity-50"
            >
              <RefreshIcon className="h-3.5 w-3.5" />
              {isLoading ? '...' : 'Refresh'}
            </button>
          </div>

          {runs.length > 0 && onRunFilterChange && (
            <select
              aria-label="Filter inspector by run"
              value={selectedRunId}
              onChange={(e) => {
                const nextRun = e.target.value
                onRunFilterChange(nextRun)
                if (nextRun !== 'all') {
                  const firstInRun =
                    tasks.find(
                      (t) => t.run_id === nextRun && t.status === 'harbor_passed',
                    ) ?? tasks.find((t) => t.run_id === nextRun)
                  if (firstInRun) onSelectTask(firstInRun)
                }
              }}
              className="mt-3 w-full rounded-xl border border-border bg-white px-2.5 py-1.5 font-mono text-[12px] text-text outline-none focus:border-brand"
            >
              <option value="all">All runs ({tasks.length})</option>
              {[...runs]
                .sort((a, b) =>
                  (b.created_at || b.run_id).localeCompare(a.created_at || a.run_id),
                )
                .map((run) => (
                  <option key={run.run_id} value={run.run_id}>
                    {run.run_id} ({run.tasks_accepted}/{tasks.filter((t) => t.run_id === run.run_id).length})
                  </option>
                ))}
            </select>
          )}

          {scopedTasks.length > 0 && (
            <div className="relative mt-3">
              <SearchIcon className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted" />
              <input
                type="search"
                value={listSearch}
                onChange={(e) => setListSearch(e.target.value)}
                placeholder="Filter task list..."
                className="w-full rounded-xl border border-border bg-white py-2 pl-9 pr-3 text-[13px] text-text outline-none focus:border-brand"
              />
            </div>
          )}
        </div>

        {isLoading && tasks.length === 0 ? (
          <div className="space-y-3 p-4">
            {[1, 2, 3].map((i) => (
              <div
                key={i}
                className="h-20 animate-pulse rounded-2xl bg-surface-muted"
              />
            ))}
          </div>
        ) : error && tasks.length === 0 ? (
          <div className="p-4 text-[13px] text-error">
            <p>{error}</p>
            <button
              type="button"
              onClick={onRefresh}
              className="mt-2 font-semibold text-brand hover:underline"
            >
              Retry
            </button>
          </div>
        ) : tasks.length === 0 ? (
          <div className="p-5 text-center">
            <img
              src={teamReviewImg}
              alt="No tasks yet"
              className="mx-auto h-28 w-32 rounded-2xl border border-border object-cover"
            />
            <p className="mt-3 text-[13px] text-text-muted">
              No tasks yet. Generate your first batch to inspect packages and trials.
            </p>
            {onGoToGenerate && (
              <button
                type="button"
                onClick={onGoToGenerate}
                className="mt-3 rounded-xl bg-brand px-3.5 py-2 text-[13px] font-semibold text-white"
              >
                Go to Generate
              </button>
            )}
          </div>
        ) : (
          <div className="max-h-[700px] space-y-2 overflow-y-auto p-3">
            {filteredSidebarTasks.map((item) => {
              const selected = item.task_id === task?.task_id
              const ax = getAxisMeta(item.axis)
              const tone = getTaskStatusTone(item.status)

              return (
                <button
                  key={item.task_id}
                  type="button"
                  onClick={() => onSelectTask(item)}
                  aria-pressed={selected}
                  className={`w-full rounded-2xl border p-3.5 text-left transition ${
                    selected
                      ? 'border-brand bg-brand-soft/80 shadow-xs'
                      : 'border-border bg-white hover:border-brand/40'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-1.5 text-[13px] font-semibold text-text-muted">
                      <span
                        className="h-2.5 w-2.5 rounded-full"
                        style={{ backgroundColor: ax.color }}
                      />
                      {ax.shortLabel}
                    </span>
                    <span
                      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[13px] font-semibold ${getToneClasses(
                        tone,
                      )}`}
                    >
                      {tone === 'success' ? (
                        <CheckIcon className="h-3.5 w-3.5" />
                      ) : tone === 'error' ? (
                        <XMarkIcon className="h-3.5 w-3.5" />
                      ) : (
                        '•'
                      )}
                    </span>
                  </div>

                  <p className="mt-1.5 line-clamp-2 text-[14px] font-semibold text-text">
                    {item.title}
                  </p>

                  <p className="mt-1 truncate font-mono text-[13px] text-text-muted">
                    {item.task_id}
                  </p>
                </button>
              )
            })}
          </div>
        )}
      </aside>

      {/* Right Content */}
      <div className="min-w-0">
        {task ? (
          <TaskInspectorContent
            key={task.task_id}
            task={task}
            onRefresh={onRefresh}
            onNotify={onNotify}
          />
        ) : (
          <div className="surface-3d flex min-h-[360px] flex-col items-center justify-center rounded-3xl p-8 text-center">
            <img
              src={teamReviewImg}
              alt="Select a task to inspect"
              className="h-40 w-44 rounded-2xl border border-border object-cover shadow-sm"
            />
            <h3 className="mt-4 text-lg font-bold text-text">
              Select a task to inspect
            </h3>
            <p className="mt-2 max-w-md text-[14px] text-text-muted">
              Choose any generated task from the list on the left to examine its
              instructions, multi-file diff, feature tests, and Harbor trial logs.
            </p>
          </div>
        )}
      </div>
    </div>
  )
}
