import { useEffect, useState } from 'react'
import type {
  TaskInspector as TaskInspectorData,
  TaskSummary,
  ValidationMode,
  ValidationOutcome,
} from '../../types/api'
import {
  ApiRequestError,
  getTask,
  getTaskLogs,
  validateTask,
  mutateTask,
  exportTask,
  type TaskLogEvidence,
} from '../../services/api'
import ReactMarkdown from 'react-markdown'
import DiffViewer from 'react-diff-viewer-continued'
import remarkGfm from 'remark-gfm'

interface TaskInspectorProps {
  task: TaskSummary | null
  tasks: TaskSummary[]
  isLoading: boolean
  error: string | null
  onRefresh: () => void
  onSelectTask: (task: TaskSummary) => void
}

type InspectorTab =
  | 'toml'
  | 'instructions'
  | 'solution'
  | 'tests'
  | 'validation'
  | 'logs'

interface LoadedTask {
  taskId: string
  data: TaskInspectorData
}

interface TaskError {
  taskId: string
  message: string
  statusCode: number | null
}

const tabs: { value: InspectorTab; label: string }[] = [
  { value: 'toml', label: 'Task TOML' },
  { value: 'instructions', label: 'Instructions' },
  { value: 'solution', label: 'Solution Patch' },
  { value: 'tests', label: 'Feature Tests' },
  { value: 'validation', label: 'Validation Results' },
  { value: 'logs', label: 'Trial Logs' },
]

const modeLabels: Record<ValidationMode, string> = {
  stage1_base: 'Stage 1 Base',
  stage1_oracle: 'Stage 1 Oracle',
  harbor_nop: 'Harbor NOP',
  harbor_oracle: 'Harbor Oracle',
  mutant: 'Mutant',
}

function formatStatus(status: string): string {
  const labels: Record<string, string> = {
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

function getStatusStyle(status: string): string {
  if (
    ['precheck_passed', 'packaged', 'harbor_passed'].includes(status)
  ) {
    return 'bg-[var(--success-soft)] text-[var(--success)]'
  }

  if (
    ['precheck_failed', 'harbor_failed', 'rejected'].includes(status)
  ) {
    return 'bg-[var(--error-soft)] text-[var(--error)]'
  }

  if (['proposed', 'synthesized'].includes(status)) {
    return 'bg-[var(--running-soft)] text-[var(--running)]'
  }

  return 'bg-[var(--surface-muted)] text-[var(--text-muted)]'
}



type ParsedPatch = {
  oldValue: string
  newValue: string
}

function parseUnifiedPatch(patch: string): ParsedPatch | null {
  if (!patch.trim()) return null

  const lines = patch.split(/\r?\n/)

  // Remove the empty item caused by a trailing newline.
  if (lines[lines.length - 1] === '') {
    lines.pop()
  }

  // Avoid combining unrelated files into one diff.
  const fileHeaders = lines.filter((line) =>
    line.startsWith('diff --git '),
  )
  if (fileHeaders.length > 1) return null

  const oldLines: string[] = []
  const newLines: string[] = []

  let insideHunk = false
  let hasHunk = false
  let hasChange = false

  for (const line of lines) {
    if (line.startsWith('diff --git ')) {
      if (insideHunk) break
      continue
    }

    if (line.startsWith('@@')) {
      insideHunk = true
      hasHunk = true
      continue
    }

    if (!insideHunk) continue

    if (line.startsWith('\\ No newline')) continue

    if (line.startsWith('+')) {
      newLines.push(line.slice(1))
      hasChange = true
    } else if (line.startsWith('-')) {
      oldLines.push(line.slice(1))
      hasChange = true
    } else if (line.startsWith(' ')) {
      const content = line.slice(1)
      oldLines.push(content)
      newLines.push(content)
    } else {
      return null
    }
  }

  if (!hasHunk || !hasChange) return null

  return {
    oldValue: oldLines.join('\n'),
    newValue: newLines.join('\n'),
  }
}


function getTabContent(
  tab: InspectorTab,
  data: TaskInspectorData,
): string {
  switch (tab) {
    case 'toml':
      return data.task_toml
    case 'instructions':
      return data.instruction_md
    case 'solution':
      return data.solution_patch
    case 'tests':
      return data.feature_test_code
    case 'validation':
    case 'logs':
      return ''
  }
}

function InfoItem({
  label,
  value,
}: {
  label: string
  value: string | number
}) {
  return (
    <div className="min-w-0">
      <p className="text-xs text-[var(--text-muted)]">{label}</p>
      <p className="mt-1 break-words text-sm font-medium text-[var(--text)]">
        {value}
      </p>
    </div>
  )
}

function RewardValue({ value }: { value: number | null }) {
  return (
    <p className="mt-1 text-lg font-semibold text-[var(--text)]">
      {value === null ? 'Pending' : value}
    </p>
  )
}

function LoadingState() {
  return (
    <div className="space-y-5 animate-pulse">
      <div className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-6">
        <div className="h-5 w-48 rounded bg-[var(--surface-muted)]" />
        <div className="mt-3 h-3 w-64 rounded bg-[var(--surface-muted)]" />
        <div className="mt-7 grid grid-cols-2 gap-6 sm:grid-cols-3">
          {Array.from({ length: 6 }).map((_, index) => (
            <div key={index}>
              <div className="h-3 w-20 rounded bg-[var(--surface-muted)]" />
              <div className="mt-2 h-4 w-28 rounded bg-[var(--surface-muted)]" />
            </div>
          ))}
        </div>
      </div>
      <div className="h-64 rounded-2xl border border-[var(--border)] bg-[var(--surface)]" />
    </div>
  )
}

function TaskInspectorContent({ task }: { task: TaskSummary }) {
  const [activeTab, setActiveTab] = useState<InspectorTab>('toml')
  const [loadedTask, setLoadedTask] = useState<LoadedTask | null>(null)
  const [taskError, setTaskError] = useState<TaskError | null>(null)
  const [retryCount, setRetryCount] = useState(0)

  const [isValidating, setIsValidating] = useState(false)
  const [isMutating, setIsMutating] = useState(false)
  const [isExporting, setIsExporting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [actionMessage, setActionMessage] = useState<string | null>(null)
  const [validationResult, setValidationResult] =
    useState<ValidationOutcome[] | null>(null)

  const [logSource, setLogSource] = useState<
    'stage1' | 'harbor_nop' | 'harbor_oracle' | `mutant_${string}`
  >('stage1')

  const [attemptNumber, setAttemptNumber] = useState(1)

  const [logResult, setLogResult] = useState<{
    key: string
    content: string
    error: string | null
  } | null>(null)

  const taskId = task.task_id

  const invalidStage1Attempt =
    logSource === 'stage1' &&
    (!Number.isInteger(attemptNumber) ||
      attemptNumber < 1 ||
      attemptNumber > 999)

  const activeLogEvidence: TaskLogEvidence =
    logSource === 'stage1'
      ? `stage1_attempt_${attemptNumber}`
      : logSource

  const currentLogKey =
    activeTab === 'logs' && !invalidStage1Attempt
      ? `${taskId}:${activeLogEvidence}`
      : null

  const logLoading =
    currentLogKey !== null && logResult?.key !== currentLogKey

  const logContent =
    logResult?.key === currentLogKey ? logResult.content : ''

  const logError =
    logResult?.key === currentLogKey ? logResult.error : null

  // Load task details
  useEffect(() => {
    let isActive = true

    getTask(taskId)
      .then((data) => {
        if (isActive) {
          setLoadedTask({ taskId, data })
          setTaskError(null)
        }
      })
      .catch((error: unknown) => {
        if (isActive) {
          setTaskError({
            taskId,
            message:
              error instanceof Error
                ? error.message
                : 'Failed to load task details.',
            statusCode:
              error instanceof ApiRequestError
                ? error.statusCode
                : null,
          })
        }
      })

    return () => {
      isActive = false
    }
  }, [taskId, retryCount])

  // Load trial logs
  useEffect(() => {
    if (activeTab !== 'logs' || invalidStage1Attempt) {
      return
    }

    const evidence: TaskLogEvidence =
      logSource === 'stage1'
        ? `stage1_attempt_${attemptNumber}`
        : logSource

    const requestKey = `${taskId}:${evidence}`
    let isActive = true

    getTaskLogs(taskId, evidence)
      .then((content) => {
        if (isActive) {
          setLogResult({
            key: requestKey,
            content,
            error: null,
          })
        }
      })
      .catch((error: unknown) => {
        if (isActive) {
          setLogResult({
            key: requestKey,
            content: '',
            error:
              error instanceof Error
                ? error.message
                : 'Failed to load trial logs.',
          })
        }
      })

    return () => {
      isActive = false
    }
  }, [taskId, activeTab, logSource, attemptNumber, invalidStage1Attempt])

  // Copy task ID
  const handleCopyTaskId = async () => {
    setActionError(null)
    setActionMessage(null)

    try {
      await navigator.clipboard.writeText(taskId)
      setActionMessage('Task ID copied.')
    } catch {
      setActionError('Unable to copy Task ID.')
    }
  }

  // Export task package
  const handleExportTask = async () => {
    setIsExporting(true)
    setActionError(null)
    setActionMessage(null)

    try {
      const blob = await exportTask(taskId)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')

      link.href = url
      link.download =
        blob.type === 'text/plain'
          ? `task-${taskId}-mock-preview.txt`
          : `task-${taskId}.zip`

      document.body.appendChild(link)
      link.click()
      link.remove()

      window.setTimeout(() => URL.revokeObjectURL(url), 1000)

      if (blob.type === 'text/plain') {
        setActionMessage(
          'Mock preview downloaded; this is not a real ZIP package.',
        )
      } else {
        setActionMessage('Task ZIP downloaded.')
      }
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : 'Unable to export task.',
      )
    } finally {
      setIsExporting(false)
    }
  }

  // Re-run validation
  const handleRerunValidation = async () => {
    const confirmed = window.confirm(
      'Re-run Harbor validation for this task?',
    )

    if (!confirmed) return

    setIsValidating(true)
    setActionError(null)
    setActionMessage(null)
    setValidationResult(null)

    try {
      const result = await validateTask(taskId)
      setValidationResult(result)
      setActiveTab('validation')

      if (result.length === 0) {
        setActionMessage(
          'Validation request completed. No outcomes were returned.',
        )
      } else {
        setActionMessage('Validation results received.')
      }
    } catch (error) {
      setActionError(
        error instanceof Error
          ? error.message
          : 'Harbor validation failed.',
      )
    } finally {
      setIsValidating(false)
    }
  }
  // Run mutation tests
  const handleRunMutations = async () => {
    const confirmed = window.confirm(
      'Run mutation tests for this task? This may take several minutes.',
    )

    if (!confirmed) return

    setIsMutating(true)
    setActionError(null)
    setActionMessage(null)

    try {
      const result = await mutateTask(taskId)
      setValidationResult((previous) => {
        const existing =
          previous ??
          (loadedTask?.taskId === taskId ? loadedTask.data.validations : [])
        const updated = result.filter((mutation) => mutation.mode === 'mutant')

        const merged = [
          ...existing.filter((validation) => validation.mode !== 'mutant'),
          ...updated,
        ]

        return merged
      })
      setActiveTab('validation')

      if (result.length === 0) {
        setActionMessage(
          'Mutation request completed. No mutant outcomes were returned.',
        )
      } else {
        setActionMessage(
          `Mutation testing completed. ${result.length} mutant outcomes received.`,
        )
      }
    } catch (error) {
      setActionError(
        error instanceof Error
          ? error.message
          : 'Mutation testing failed.',
      )
    } finally {
      setIsMutating(false)
    }
  }

  if (loadedTask?.taskId !== taskId) {
    const isNotPackaged404 =
      taskError?.taskId === taskId &&
      taskError.statusCode === 404 &&
      ['proposed', 'synthesized', 'precheck_failed', 'rejected'].includes(
        task.status,
      )

    if (isNotPackaged404) {
      const hasFailedSandboxCheck = [
        'precheck_failed',
        'rejected',
      ].includes(task.status)

      return (
        <div className="space-y-5">
          <section className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5 sm:p-6">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="min-w-0">
                <p className="text-xs font-semibold uppercase tracking-wide text-[var(--text-muted)]">
                  Task details
                </p>

                <h2 className="mt-2 text-xl font-semibold text-[var(--text)]">
                  {task.title}
                </h2>

                <p className="mt-2 break-all font-mono text-xs text-[var(--text-muted)]">
                  {taskId}
                </p>
              </div>

              <span
                className={`rounded-full px-3 py-1.5 text-xs font-medium ${getStatusStyle(task.status)}`}
              >
                {formatStatus(task.status)}
              </span>
            </div>

            <div className="my-5 border-t border-[var(--border)]" />

            <div className="grid grid-cols-2 gap-5 sm:grid-cols-3">
              <InfoItem label="Axis" value={task.axis} />
              <InfoItem label="Difficulty" value={task.difficulty} />
              <InfoItem
                label="Repair attempts"
                value={task.repair_attempts}
              />
            </div>

            {task.target_files.length > 0 && (
              <div className="mt-5">
                <p className="text-xs font-semibold text-[var(--text-muted)]">
                  Target files
                </p>

                <div className="mt-3 flex flex-wrap gap-2">
                  {task.target_files.map((file) => (
                    <span
                      key={file}
                      className="max-w-full break-all rounded-lg border border-[var(--border)] bg-[var(--surface-muted)] px-3 py-1.5 font-mono text-xs text-[var(--text)]"
                    >
                      {file}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </section>

          <section className="rounded-2xl border border-[var(--error)]/20 bg-[var(--error-soft)] p-5">
            <h3 className="font-semibold text-[var(--error)]">
              {hasFailedSandboxCheck
                ? 'This task did not pass the sandbox check'
                : 'Task package is not available yet'}
            </h3>

            <p className="mt-2 text-sm text-[var(--text)]">
              {hasFailedSandboxCheck
                ? 'The task could not complete the sandbox validation. You can inspect the recorded attempt log to understand what happened.'
                : 'This task does not have a packaged task detail available yet.'}
            </p>

            <button
              type="button"
              onClick={() => setActiveTab('logs')}
              className="mt-4 rounded-lg bg-[var(--error)] px-4 py-2 text-sm font-medium text-white transition hover:opacity-90"
            >
              View sandbox log
            </button>
          </section>

          {activeTab === 'logs' && (
            <section className="space-y-4 rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5">
              <div>
                <h3 className="font-semibold text-[var(--text)]">
                  Sandbox attempt log
                </h3>
                <p className="mt-1 text-sm text-[var(--text-muted)]">
                  Inspect the recorded Stage 1 attempt.
                </p>
              </div>

              <div className="w-36">
                <label
                  htmlFor="fallback-attempt-number"
                  className="mb-2 block text-xs font-medium text-[var(--text-muted)]"
                >
                  Attempt number
                </label>

                <input
                  id="fallback-attempt-number"
                  type="number"
                  min={1}
                  max={999}
                  step={1}
                  value={attemptNumber}
                onChange={(event) =>
                  setAttemptNumber(
                    event.target.value === ''
                      ? 0
                      : Number(event.target.value),
                  )
                }
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-2.5 text-sm text-[var(--text)] outline-none focus:border-[var(--brand)]"
                />
              </div>

              {invalidStage1Attempt ? (
                <p className="rounded-lg bg-[var(--error-soft)] p-3 text-sm text-[var(--error)]">
                  Enter a valid attempt number between 1 and 999.
                </p>
              ) : logLoading ? (
                <p className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  Loading sandbox log...
                </p>
              ) : logError ? (
                <p className="rounded-xl bg-[var(--error-soft)] p-4 text-sm text-[var(--error)]">
                  {logError}
                </p>
              ) : logContent ? (
                <pre className="max-h-[600px] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-[#20252D] p-4 font-mono text-xs leading-6 text-gray-100">
                  {logContent}
                </pre>
              ) : (
                <p className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  No log content is available for this attempt.
                </p>
              )}
            </section>
          )}

          <button
            type="button"
            onClick={() => setActiveTab('toml')}
            className="text-sm font-medium text-[var(--brand)] hover:underline"
          >
            Back to task summary
          </button>
        </div>
      )
    }

    if (taskError?.taskId === taskId) {
      return (
        <div className="rounded-2xl border border-[var(--error)]/20 bg-[var(--error-soft)] p-5">
          <h3 className="font-semibold text-[var(--error)]">
            Unable to load task details
          </h3>
          <p className="mt-2 text-sm text-[var(--text)]">
            {taskError.message}
          </p>
          <button
            type="button"
            onClick={() => {
              setTaskError(null)
              setRetryCount((count) => count + 1)
            }}
            className="mt-4 rounded-lg bg-[var(--error)] px-4 py-2 text-sm font-medium text-white transition hover:opacity-90"
          >
            Try again
          </button>
        </div>
      )
    }

    return <LoadingState />
  }

  const data = loadedTask.data
  const hasPackage = Boolean(data.package_path)
  const displayedValidations = validationResult ?? data.validations
  const mutantIds = [
    ...new Set(
      displayedValidations
        .filter(
          (validation) =>
            validation.mode === 'mutant' && validation.mutant_id !== null,
        )
        .map((validation) => validation.mutant_id as string),
    ),
  ]
  const mutantValidations = displayedValidations.filter(
    (validation) => validation.mode === 'mutant',
  )

  const killedMutants = mutantValidations.filter(
    (validation) => validation.accepted,
  ).length

  const meaningfulKills = mutantValidations.filter(
    (validation) =>
      validation.accepted &&
      validation.passed_regression === validation.total_regression,
  ).length

  const mutationKillRate =
    mutantValidations.length > 0
      ? `${((killedMutants / mutantValidations.length) * 100).toFixed(0)}%`
      : 'N/A'
  const hasMutantIds = displayedValidations.some(
    (validation) => validation.mutant_id !== null,
  )

  const hasValidationLogs = displayedValidations.some(
    (validation) => validation.log_path,
  )

  const acceptedCount =
    validationResult?.filter((validation) => validation.accepted).length ?? 0

  return (
    <div className="space-y-5">
      {/* Task Overview */}
      <section className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <p className="text-xs font-semibold uppercase tracking-wide text-[var(--text-muted)]">
              Task details
            </p>

            <h2 className="mt-2 text-xl font-semibold text-[var(--text)]">
              {task.title}
            </h2>

            <div className="mt-2 flex flex-wrap items-center gap-2">
              <p className="break-all font-mono text-xs text-[var(--text-muted)]">
                {taskId}
              </p>

              <button
                type="button"
                onClick={handleCopyTaskId}
                className="rounded-lg border border-[var(--border)] px-3 py-1 text-xs font-medium text-[var(--text)] hover:bg-[var(--surface-muted)]"
              >
                Copy ID
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full bg-[var(--surface-muted)] px-3 py-1.5 text-xs font-medium capitalize text-[var(--text)]">
              {task.difficulty}
            </span>

            <span
              className={`rounded-full px-3 py-1.5 text-xs font-medium ${getStatusStyle(task.status)}`}
            >
              {formatStatus(task.status)}
            </span>

            <button
              type="button"
              onClick={handleExportTask}
              disabled={isExporting || !hasPackage}
              title={!hasPackage ? 'Package not available for unpackaged tasks' : undefined}
              className="rounded-lg border border-[var(--border)] px-3 py-2 text-sm font-medium text-[var(--text)] hover:bg-[var(--surface-muted)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isExporting ? 'Exporting...' : 'Download ZIP'}
            </button>

            <button
              type="button"
              onClick={handleRerunValidation}
              disabled={isValidating || isMutating || !hasPackage}
              title={!hasPackage ? 'Package not available for unpackaged tasks' : undefined}
              className="rounded-lg bg-[var(--brand)] px-3 py-2 text-sm font-medium text-white hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isValidating ? 'Running...' : 'Re-run Harbor'}
            </button>
            <button
              type="button"
              onClick={handleRunMutations}
              disabled={isMutating || isValidating || !hasPackage}
              title={!hasPackage ? 'Package not available for unpackaged tasks' : undefined}
              className="rounded-lg border border-[var(--border)] px-3 py-2 text-sm font-medium text-[var(--text)] hover:bg-[var(--surface-muted)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isMutating ? 'Running Mutations...' : 'Run Mutations'}
            </button>
          </div>
        </div>

        {actionError && (
          <p className="mt-4 rounded-lg bg-[var(--error-soft)] p-3 text-sm text-[var(--error)]">
            {actionError}
          </p>
        )}

        {actionMessage && (
          <p className="mt-4 rounded-lg bg-[var(--success-soft)] p-3 text-sm text-[var(--success)]">
            {actionMessage}
          </p>
        )}

        {validationResult !== null && (
          <div className="mt-4 rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] p-4">
            <h3 className="font-semibold text-[var(--text)]">
              Latest validation run
            </h3>

            {validationResult.length === 0 ? (
              <p className="mt-2 text-sm text-[var(--text-muted)]">
                The request completed, but no validation outcomes were returned.
              </p>
            ) : (
              <div className="mt-3 flex flex-wrap gap-4 text-sm">
                <p className="text-[var(--text)]">
                  Total outcomes: <strong>{validationResult.length}</strong>
                </p>
                <p className="text-[var(--success)]">
                  Accepted: <strong>{acceptedCount}</strong>
                </p>
                <p className="text-[var(--error)]">
                  Not accepted:{' '}
                  <strong>{validationResult.length - acceptedCount}</strong>
                </p>
              </div>
            )}
          </div>
        )}

        <div className="my-5 border-t border-[var(--border)]" />

        <div className="grid grid-cols-2 gap-x-5 gap-y-5 sm:grid-cols-3 lg:grid-cols-4">
          <InfoItem label="Axis" value={task.axis} />
          <InfoItem label="Repair attempts" value={task.repair_attempts} />
          <InfoItem
            label="Mutations killed"
            value={`${task.mutation_killed}/${task.mutation_total}`}
          />
          <InfoItem label="Run ID" value={task.run_id || '—'} />
        </div>

        <div className="mt-6 grid grid-cols-2 gap-3">
          <div className="rounded-xl bg-[var(--surface-muted)] p-4">
            <p className="text-xs font-medium text-[var(--text-muted)]">
              NOP reward
            </p>
            <RewardValue value={task.nop_reward} />
          </div>
          <div className="rounded-xl bg-[var(--surface-muted)] p-4">
            <p className="text-xs font-medium text-[var(--text-muted)]">
              Oracle reward
            </p>
            <RewardValue value={task.oracle_reward} />
          </div>
        </div>

        {task.target_files.length > 0 && (
          <div className="mt-5 border-t border-[var(--border)] pt-4">
            <p className="text-xs font-semibold text-[var(--text-muted)]">
              Target files
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {task.target_files.map((file) => (
                <span
                  key={file}
                  className="max-w-full break-all rounded-lg border border-[var(--border)] bg-[var(--surface-muted)] px-3 py-1.5 font-mono text-xs text-[var(--text)]"
                >
                  {file}
                </span>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* Inspector Content */}
      <section className="overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--surface)]">
        <div className="border-b border-[var(--border)] p-3">
          <div className="flex gap-1 overflow-x-auto">
            {tabs.map((tab) => (
              <button
                key={tab.value}
                type="button"
                onClick={() => setActiveTab(tab.value)}
                className={`shrink-0 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors ${
                  activeTab === tab.value
                    ? 'bg-[var(--brand-soft)] text-[var(--brand)]'
                    : 'text-[var(--text-muted)] hover:bg-[var(--surface-muted)] hover:text-[var(--text)]'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <div className="p-4 sm:p-5">
          {activeTab === 'logs' ? (
            <div className="space-y-5">
              <div>
                <h3 className="font-semibold text-[var(--text)]">
                  Trial logs
                </h3>
                <p className="mt-1 text-sm text-[var(--text-muted)]">
                  Inspect the evidence recorded during task validation.
                </p>
              </div>

              <div className="flex flex-wrap items-end gap-4">
                <div className="min-w-[200px] flex-1">
                  <label
                    htmlFor="log-source"
                    className="mb-2 block text-xs font-medium text-[var(--text-muted)]"
                  >
                    Evidence source
                  </label>
                  <select
                    id="log-source"
                    value={logSource}
                    onChange={(event) =>
                      setLogSource(
                        event.target.value as
                          | 'stage1'
                          | 'harbor_nop'
                          | 'harbor_oracle',
                      )
                    }
                    className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-2.5 text-sm text-[var(--text)] outline-none focus:border-[var(--brand)]"
                  >
                    <option value="stage1">Stage 1 attempt</option>
                    <option value="harbor_nop">Harbor NOP</option>
                    <option value="harbor_oracle">Harbor Oracle</option>
                    {mutantIds.map((mutantId) => (
                      <option key={mutantId} value={`mutant_${mutantId}`}>
                        Mutant: {mutantId}
                      </option>
                    ))}
                  </select>
                </div>

                {logSource === 'stage1' && (
                  <div className="w-36">
                    <label
                      htmlFor="attempt-number"
                      className="mb-2 block text-xs font-medium text-[var(--text-muted)]"
                    >
                      Attempt number
                    </label>
                    <input
                      id="attempt-number"
                      type="number"
                      min={1}
                      max={999}
                      step={1}
                      value={attemptNumber}
                      onChange={(event) =>
                        setAttemptNumber(
                          event.target.value === ''
                            ? 0
                            : Number(event.target.value),
                        )
                      }
                      className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-2.5 text-sm text-[var(--text)] outline-none focus:border-[var(--brand)]"
                    />
                  </div>
                )}
              </div>

              {invalidStage1Attempt ? (
                <p className="rounded-lg bg-[var(--error-soft)] p-3 text-sm text-[var(--error)]">
                  Enter a valid Stage 1 attempt number between 1 and 999.
                </p>
              ) : logLoading ? (
                <div className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  Loading trial logs...
                </div>
              ) : logError ? (
                <div className="rounded-xl border border-[var(--error)]/20 bg-[var(--error-soft)] p-4">
                  <p className="text-sm text-[var(--error)]">{logError}</p>
                </div>
              ) : logContent ? (
                <pre className="max-h-[650px] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] p-4 font-mono text-xs leading-6 text-[var(--text)]">
                  {logContent}
                </pre>
              ) : (
                <p className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  No log content is available for this evidence.
                </p>
              )}
            </div>
          ) : activeTab === 'validation' ? (
            <div className="space-y-5">
              <div>
                <h3 className="font-semibold text-[var(--text)]">
                  Validation results
                </h3>
                <p className="mt-1 text-sm text-[var(--text-muted)]">
                  Review the recorded validation outcomes and rewards.
                </p>
              </div>

              {displayedValidations.length === 0 ? (
                <div className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  No validation results are available for this task yet.
                </div>
              ) : (
                <div className="overflow-x-auto rounded-xl border border-[var(--border)]">
                  {mutantValidations.length > 0 && (
                    <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
                      <div className="rounded-xl border border-border bg-surface-muted p-4">
                        <p className="text-xs text-text-muted">Mutants killed</p>
                        <p className="mt-1 text-xl font-bold text-text">
                          {killedMutants}/{mutantValidations.length}
                        </p>
                      </div>

                      <div className="rounded-xl border border-border bg-surface-muted p-4">
                        <p className="text-xs text-text-muted">Mutation kill rate</p>
                        <p className="mt-1 text-xl font-bold text-text">
                          {mutationKillRate}
                        </p>
                      </div>

                      <div className="rounded-xl border border-border bg-surface-muted p-4">
                        <p className="text-xs text-text-muted">Meaningful kills</p>
                        <p className="mt-1 text-xl font-bold text-text">
                          {meaningfulKills}/{mutantValidations.length}
                        </p>
                      </div>
                    </div>
                  )}
                  <table className="w-full min-w-[760px] text-left text-sm">
                    <thead className="bg-[var(--surface-muted)] text-xs text-[var(--text-muted)]">
                      <tr>
                        <th className="px-3 py-3 font-semibold">Mode</th>
                        <th className="px-3 py-3 font-semibold">Reward</th>
                        <th className="px-3 py-3 font-semibold">Feature tests</th>
                        <th className="px-3 py-3 font-semibold">Regression tests</th>
                        <th className="px-3 py-3 font-semibold">Duration</th>
                        <th className="px-3 py-3 font-semibold">Status</th>
                        {hasMutantIds && (
                          <th className="px-3 py-3 font-semibold">Mutant ID</th>
                        )}
                        <th className="px-3 py-3 font-semibold">Accepted</th>
                      </tr>
                    </thead>

                    <tbody className="divide-y divide-[var(--border)]">
                      {displayedValidations.map((validation, index) => (
                        <tr
                          key={`${validation.mode}-${validation.mutant_id ?? index}`}
                          className="text-[var(--text)]"
                        >
                          <td className="px-3 py-3 font-medium">
                            {modeLabels[validation.mode]}
                          </td>
                          <td className="px-3 py-3">
                            {validation.reward ?? '—'}
                          </td>
                          <td className="px-3 py-3">
                            {validation.passed_feature}/
                            {validation.total_feature}
                          </td>
                          <td className="px-3 py-3">
                            {validation.passed_regression}/
                            {validation.total_regression}
                          </td>
                          <td className="px-3 py-3">
                            {validation.duration_sec}s
                          </td>
                          <td className="px-3 py-3">
                            {validation.status ?? 'Not reported'}
                          </td>
                          {hasMutantIds && (
                            <td className="px-3 py-3 font-mono text-xs">
                              {validation.mutant_id ?? '—'}
                            </td>
                          )}
                          <td className="px-3 py-3">
                            <span
                              className={`inline-flex rounded-full px-2.5 py-1 text-xs font-medium ${
                                validation.accepted
                                  ? 'bg-[var(--success-soft)] text-[var(--success)]'
                                  : 'bg-[var(--error-soft)] text-[var(--error)]'
                              }`}
                            >
                              {validation.mode === 'mutant'
                                ? validation.accepted
                                  ? 'Killed'
                                  : 'Survived'
                                : validation.accepted
                                  ? 'Accepted'
                                  : 'Not accepted'}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {hasValidationLogs && (
                <div>
                  <h4 className="mb-3 text-sm font-semibold text-[var(--text)]">
                    Validation log paths
                  </h4>
                  <div className="space-y-2">
                    {displayedValidations
                      .filter((validation) => validation.log_path)
                      .map((validation, index) => (
                        <div
                          key={`${validation.mode}-log-${index}`}
                          className="rounded-xl bg-[var(--surface-muted)] p-3"
                        >
                          <p className="text-xs font-medium text-[var(--text-muted)]">
                            {modeLabels[validation.mode]}
                          </p>
                          <code className="mt-2 block break-all text-xs text-[var(--text)]">
                            {validation.log_path}
                          </code>
                        </div>
                      ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div>
              <div className="mb-3">
                <h3 className="font-semibold text-[var(--text)]">
                  {tabs.find((tab) => tab.value === activeTab)?.label}
                </h3>
                <p className="mt-1 text-sm text-[var(--text-muted)]">
                  Task content provided by the Task Factory.
                </p>
              </div>
              {activeTab === 'instructions' ? (
                <div className="prose prose-invert max-w-none text-sm">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>
                    {data.instruction_md || 'No instructions available.'}
                  </ReactMarkdown>
                </div>
              ) : activeTab === 'solution' ? (
                (() => {
                  const parsedPatch = parseUnifiedPatch(data.solution_patch)

                  return parsedPatch ? (
                    <div className="max-h-[650px] overflow-auto rounded-lg border border-slate-700">
                      <DiffViewer
                        oldValue={parsedPatch.oldValue}
                        newValue={parsedPatch.newValue}
                        splitView={true}
                        showDiffOnly={false}
                      />
                    </div>
                  ) : (
                    <pre className="max-h-[650px] overflow-auto whitespace-pre-wrap break-words">
                      {getTabContent(activeTab, data) || 'No content available.'}
                    </pre>
                  )
                })()
              ) : (
                <pre className="max-h-[650px] overflow-auto whitespace-pre-wrap break-words">
                  {getTabContent(activeTab, data) || 'No content available.'}
                </pre>
              )}

            </div>
          )}
        </div>
      </section>

      {/* Fail-to-Pass and Pass-to-Pass */}
      <div className="grid gap-5 lg:grid-cols-2">
        <section className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5">
          <h3 className="font-semibold text-[var(--text)]">
            Fail-to-Pass tests
          </h3>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            Tests expected to fail before the solution and pass after it.
          </p>

          {data.fail_to_pass.length === 0 ? (
            <p className="mt-4 rounded-lg bg-[var(--surface-muted)] p-3 text-sm text-[var(--text-muted)]">
              No Fail-to-Pass tests available.
            </p>
          ) : (
            <ul className="mt-4 space-y-2">
              {data.fail_to_pass.map((test, index) => (
                <li
                  key={`${test}-${index}`}
                  className="break-all rounded-lg bg-[var(--surface-muted)] px-3 py-2 font-mono text-xs leading-5 text-[var(--text)]"
                >
                  {test}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5">
          <h3 className="font-semibold text-[var(--text)]">
            Pass-to-Pass tests
          </h3>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            Existing behavior that should continue to pass.
          </p>

          {data.pass_to_pass.length === 0 ? (
            <p className="mt-4 rounded-lg bg-[var(--surface-muted)] p-3 text-sm text-[var(--text-muted)]">
              No Pass-to-Pass tests available.
            </p>
          ) : (
            <ul className="mt-4 space-y-2">
              {data.pass_to_pass.map((test, index) => (
                <li
                  key={`${test}-${index}`}
                  className="break-all rounded-lg bg-[var(--surface-muted)] px-3 py-2 font-mono text-xs leading-5 text-[var(--text)]"
                >
                  {test}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Package Information */}
      <section className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5">
        <h3 className="font-semibold text-[var(--text)]">
          Package information
        </h3>
        <p className="mt-1 text-xs text-[var(--text-muted)]">
          Generated task package location.
        </p>
        <p className="mt-3 break-all rounded-lg bg-[var(--surface-muted)] p-3 font-mono text-xs leading-5 text-[var(--text)]">
          {data.package_path ?? 'No package available.'}
        </p>
      </section>
    </div>
  )
}

export default function TaskInspector({
  task,
  tasks,
  isLoading,
  error,
  onRefresh,
  onSelectTask,
}: TaskInspectorProps) {
  return (
    <div className="grid min-w-0 gap-5 lg:grid-cols-[280px_minmax(0,1fr)]">
      {/* Left: Task List */}
      <aside className="h-fit overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--surface)]">
        <div className="flex items-center justify-between gap-2 border-b border-[var(--border)] p-4">
          <div>
            <h2 className="font-semibold text-[var(--text)]">
              Tasks
            </h2>
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              {tasks.length} tasks available
            </p>
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={isLoading}
            className="rounded-lg border border-[var(--border)] px-3 py-2 text-xs font-medium text-[var(--text)] hover:bg-[var(--surface-muted)] disabled:opacity-50"
          >
            {isLoading ? 'Loading...' : 'Refresh'}
          </button>
        </div>

        {isLoading && tasks.length === 0 ? (
          <div className="space-y-3 p-4">
            {Array.from({ length: 3 }).map((_, index) => (
              <div
                key={index}
                className="animate-pulse rounded-xl bg-[var(--surface-muted)] p-4"
              >
                <div className="h-3 w-2/3 rounded bg-[var(--border)]" />
                <div className="mt-3 h-3 w-1/3 rounded bg-[var(--border)]" />
              </div>
            ))}
          </div>
        ) : error && tasks.length === 0 ? (
          <div className="p-4">
            <p className="text-sm text-[var(--error)]">{error}</p>
            <button
              type="button"
              onClick={onRefresh}
              className="mt-3 text-sm font-semibold text-[var(--brand)] hover:underline"
            >
              Try again
            </button>
          </div>
        ) : tasks.length === 0 ? (
          <p className="p-4 text-sm leading-6 text-[var(--text-muted)]">
            No tasks are available yet. Tasks will appear here after a
            pipeline run.
          </p>
        ) : (
          <div className="max-h-[680px] space-y-2 overflow-y-auto p-3">
            {tasks.map((item) => {
              const isSelected = item.task_id === task?.task_id

              return (
                <button
                  key={item.task_id}
                  type="button"
                  onClick={() => onSelectTask(item)}
                  aria-pressed={isSelected}
                  className={`w-full rounded-xl border p-3 text-left transition ${
                    isSelected
                      ? 'border-[var(--brand)] bg-[var(--brand-soft)]'
                      : 'border-[var(--border)] hover:border-[var(--brand)]/50 hover:bg-[var(--surface-muted)]'
                  }`}
                >
                  <p className="break-all font-mono text-[11px] text-[var(--text-muted)]">
                    {item.task_id}
                  </p>

                  <p className="mt-2 line-clamp-2 text-sm font-semibold text-[var(--text)]">
                    {item.title}
                  </p>

                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <span className="rounded-md bg-[var(--surface-muted)] px-2 py-1 text-[11px] text-[var(--text-muted)]">
                      {item.axis}
                    </span>

                    <span
                      className={`rounded-md px-2 py-1 text-[11px] font-medium ${getStatusStyle(item.status)}`}
                    >
                      {formatStatus(item.status)}
                    </span>
                  </div>
                </button>
              )
            })}
          </div>
        )}
      </aside>

      {/* Right: Selected Task Details */}
      <main className="min-w-0">
        {error && tasks.length > 0 && (
          <p className="mb-4 rounded-xl bg-[var(--error-soft)] p-3 text-sm text-[var(--error)]">
            Could not refresh the task list: {error}
          </p>
        )}

        {task ? (
          <TaskInspectorContent key={task.task_id} task={task} />
        ) : (
          <div className="flex min-h-[320px] items-center justify-center rounded-2xl border border-dashed border-[var(--border)] bg-[var(--surface)] p-8 text-center">
            <div className="max-w-sm">
              <h3 className="text-base font-semibold text-[var(--text)]">
                No task selected
              </h3>
              <p className="mt-2 text-sm leading-6 text-[var(--text-muted)]">
                Select a task from the list to view its details and
                validation evidence.
              </p>
            </div>
          </div>
        )}
      </main>
    </div>
  )
}
