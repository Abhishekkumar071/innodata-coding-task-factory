
import { useEffect, useState } from 'react'
import type {
  TaskInspector as TaskInspectorData,
  TaskSummary,
  ValidationMode,
} from '../../types/api'
import {
  getTask,
  getTaskLogs,
  type TaskLogEvidence,
} from '../../services/api'

interface TaskInspectorProps {
  task: TaskSummary | null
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

export default function TaskInspector({
  task,
}: TaskInspectorProps) {
  const [activeTab, setActiveTab] = useState<InspectorTab>('toml')
  const [loadedTask, setLoadedTask] = useState<LoadedTask | null>(null)
  const [taskError, setTaskError] = useState<TaskError | null>(null)
  const [retryCount, setRetryCount] = useState(0)

  const [logSource, setLogSource] = useState<
    'stage1' | 'harbor_nop' | 'harbor_oracle'
  >('stage1')

  const [attemptNumber, setAttemptNumber] = useState(1)

  const [logResult, setLogResult] = useState<{
    key: string
    content: string
    error: string | null
  } | null>(null)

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
    task?.task_id && activeTab === 'logs' && !invalidStage1Attempt
      ? `${task.task_id}:${activeLogEvidence}`
      : null

  const logLoading =
    currentLogKey !== null && logResult?.key !== currentLogKey

  const logContent =
    logResult?.key === currentLogKey ? logResult.content : ''

  const logError =
    logResult?.key === currentLogKey ? logResult.error : null

  // Load task details
  useEffect(() => {
    const taskId = task?.task_id

    if (!taskId) {
      return
    }

    let isActive = true

    getTask(taskId)
      .then((data) => {
        if (isActive) {
          setLoadedTask({ taskId, data })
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
          })
        }
      })

    return () => {
      isActive = false
    }
  }, [task?.task_id, retryCount])

  // Load trial logs
  useEffect(() => {
    const taskId = task?.task_id

    if (!taskId || activeTab !== 'logs' || invalidStage1Attempt) {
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
  }, [
    task?.task_id,
    activeTab,
    logSource,
    attemptNumber,
    invalidStage1Attempt,
  ])

  if (!task) {
    return (
      <div className="flex min-h-[320px] items-center justify-center rounded-2xl border border-dashed border-[var(--border)] bg-[var(--surface)] p-8 text-center">
        <div className="max-w-sm">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-[var(--brand-soft)] text-xl text-[var(--brand)]">
            ◇
          </div>
          <h3 className="mt-4 text-base font-semibold text-[var(--text)]">
            Select a task to inspect
          </h3>
          <p className="mt-2 text-sm leading-6 text-[var(--text-muted)]">
            Open the Tasks page and choose Inspect on a task to
            explore its instructions, solution, tests and validation
            evidence.
          </p>
        </div>
      </div>
    )
  }

  if (loadedTask?.taskId !== task.task_id) {
    if (taskError?.taskId === task.task_id) {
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

  const hasMutantIds = data.validations.some(
    (validation) => validation.mutant_id !== null,
  )

  const hasValidationLogs = data.validations.some(
    (validation) => validation.log_path,
  )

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
            <p className="mt-2 break-all font-mono text-xs text-[var(--text-muted)]">
              {task.task_id}
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            <span className="rounded-full bg-[var(--surface-muted)] px-3 py-1.5 text-xs font-medium capitalize text-[var(--text)]">
              {task.difficulty}
            </span>
            <span
              className={`rounded-full px-3 py-1.5 text-xs font-medium ${getStatusStyle(task.status)}`}
            >
              {formatStatus(task.status)}
            </span>
          </div>
        </div>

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
                  <p className="text-sm text-[var(--error)]">
                    {logError}
                  </p>
                </div>
              ) : logContent ? (
                <pre className="max-h-[600px] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-[#20252D] p-4 font-mono text-xs leading-6 text-gray-100">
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

              {data.validations.length === 0 ? (
                <div className="rounded-xl bg-[var(--surface-muted)] p-5 text-sm text-[var(--text-muted)]">
                  No validation results are available for this task yet.
                </div>
              ) : (
                <div className="overflow-x-auto rounded-xl border border-[var(--border)]">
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
                      {data.validations.map((validation, index) => (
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
                              {validation.accepted ? 'Accepted' : 'Not accepted'}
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
                    {data.validations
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
              <pre className="max-h-[650px] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] p-4 font-mono text-xs leading-6 text-[var(--text)]">
                {getTabContent(activeTab, data) || 'No content available.'}
              </pre>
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
