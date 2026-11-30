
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
  { value: 'logs', label: 'Raw Trial Logs' },
]

const modeLabels: Record<ValidationMode, string> = {
  stage1_base: 'Stage 1 Base',
  stage1_oracle: 'Stage 1 Oracle',
  harbor_nop: 'Harbor NOP',
  harbor_oracle: 'Harbor Oracle',
  mutant: 'Mutant',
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

export default function TaskInspector({
  task,
}: TaskInspectorProps) {
  const [activeTab, setActiveTab] =
    useState<InspectorTab>('toml')

  const [loadedTask, setLoadedTask] =
    useState<LoadedTask | null>(null)

  const [taskError, setTaskError] =
    useState<TaskError | null>(null)

  const [logSource, setLogSource] = useState<
    'stage1' | 'harbor_nop' | 'harbor_oracle'
  >('stage1')

  const [attemptNumber, setAttemptNumber] = useState(1)
  const [logContent, setLogContent] = useState('')
  const [logLoading, setLogLoading] = useState(false)
  const [logError, setLogError] = useState<string | null>(null)

  const invalidStage1Attempt =
    logSource === 'stage1' &&
    (!Number.isInteger(attemptNumber) ||
      attemptNumber < 1 ||
      attemptNumber > 999)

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
          })
        }
      })

    return () => {
      isActive = false
    }
  }, [task?.task_id])

  useEffect(() => {
    const taskId = task?.task_id

    if (!taskId || activeTab !== 'logs') {
      return
    }

    if (
      logSource === 'stage1' &&
      (!Number.isInteger(attemptNumber) ||
        attemptNumber < 1 ||
        attemptNumber > 999)
    ) {
      return
    }

    const evidence: TaskLogEvidence =
      logSource === 'stage1'
        ? `stage1_attempt_${attemptNumber}`
        : logSource

    let isActive = true

    Promise.resolve()
      .then(() => {
        if (!isActive) {
          return undefined
        }

        setLogLoading(true)
        setLogContent('')
        setLogError(null)

        return getTaskLogs(taskId, evidence)
      })
      .then((content) => {
        if (isActive && content !== undefined) {
          setLogContent(content)
        }
      })
      .catch((error: unknown) => {
        if (isActive) {
          setLogError(
            error instanceof Error
              ? error.message
              : 'Failed to load trial logs.',
          )
        }
      })
      .finally(() => {
        if (isActive) {
          setLogLoading(false)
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
  ])

  if (!task) {
    return (
      <div className="flex min-h-[300px] items-center justify-center rounded-lg border border-dashed border-gray-300 p-8 text-center dark:border-gray-700">
        <div>
          <h3 className="text-lg font-semibold text-gray-700 dark:text-gray-200">
            No Task Selected
          </h3>
          <p className="mt-2 text-sm text-gray-500 dark:text-gray-400">
            Open Variations and select a task using Inspect
            to view its details.
          </p>
        </div>
      </div>
    )
  }

  if (loadedTask?.taskId !== task.task_id) {
    if (taskError?.taskId === task.task_id) {
      return (
        <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          Failed to load task: {taskError.message}
        </div>
      )
    }

    return (
      <div className="flex min-h-[300px] items-center justify-center text-sm text-gray-500 dark:text-gray-400">
        Loading task details...
      </div>
    )
  }

  const data = loadedTask.data

  const hasMutantIds = data.validations.some(
    (validation) => validation.mutant_id !== null,
  )

  return (
    <div className="space-y-5">
      {/* Task Overview */}
      <section className="rounded-lg border border-gray-200 bg-white p-4 dark:border-gray-700 dark:bg-gray-900">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-gray-900 dark:text-gray-100">
              {task.title}
            </h2>
            <p className="mt-1 text-xs text-gray-500 dark:text-gray-400">
              Task ID: {task.task_id}
            </p>
          </div>

          <span className="rounded-md bg-gray-100 px-2 py-1 text-xs font-medium text-gray-700 dark:bg-gray-800 dark:text-gray-300">
            {task.difficulty}
          </span>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Axis
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.axis}
            </p>
          </div>

          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Status
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.status}
            </p>
          </div>

          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Repair Attempts
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.repair_attempts}
            </p>
          </div>

          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Mutation Killed
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.mutation_killed}/{task.mutation_total}
            </p>
          </div>

          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              NOP Reward
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.nop_reward ?? '—'}
            </p>
          </div>

          <div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Oracle Reward
            </p>
            <p className="mt-1 font-medium text-gray-800 dark:text-gray-200">
              {task.oracle_reward ?? '—'}
            </p>
          </div>
        </div>

        {task.target_files.length > 0 && (
          <div className="mt-4 border-t border-gray-100 pt-3 dark:border-gray-800">
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Target Files
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {task.target_files.map((file) => (
                <span
                  key={file}
                  className="rounded-md bg-gray-100 px-2 py-1 font-mono text-xs text-gray-700 dark:bg-gray-800 dark:text-gray-300"
                >
                  {file}
                </span>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* Inspector Tabs */}
      <section className="overflow-hidden rounded-lg border border-gray-200 bg-white dark:border-gray-700 dark:bg-gray-900">
        <div className="flex flex-wrap gap-1 border-b border-gray-200 p-2 dark:border-gray-700">
          {tabs.map((tab) => (
            <button
              key={tab.value}
              type="button"
              onClick={() => setActiveTab(tab.value)}
              className={`rounded-md px-3 py-2 text-sm font-medium transition-colors ${
                activeTab === tab.value
                  ? 'bg-blue-600 text-white'
                  : 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="p-4">
          {activeTab === 'logs' ? (
            <div className="space-y-4">
              <div>
                <h3 className="text-sm font-semibold text-gray-900 dark:text-gray-100">
                  Raw Trial Logs
                </h3>
                <p className="mt-1 text-xs text-gray-500 dark:text-gray-400">
                  Select the evidence log you want to inspect.
                </p>
              </div>

              <div className="flex flex-wrap items-end gap-4">
                <div className="min-w-[200px]">
                  <label
                    htmlFor="log-source"
                    className="mb-1 block text-xs font-medium text-gray-600 dark:text-gray-300"
                  >
                    Evidence Source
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
                    className="w-full rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-800 dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200"
                  >
                    <option value="stage1">
                      Stage 1 Attempt
                    </option>
                    <option value="harbor_nop">
                      Harbor NOP
                    </option>
                    <option value="harbor_oracle">
                      Harbor Oracle
                    </option>
                  </select>
                </div>

                {logSource === 'stage1' && (
                  <div className="w-36">
                    <label
                      htmlFor="attempt-number"
                      className="mb-1 block text-xs font-medium text-gray-600 dark:text-gray-300"
                    >
                      Attempt Number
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
                      className="w-full rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-800 dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200"
                    />
                  </div>
                )}
              </div>

              {invalidStage1Attempt ? (
                <p className="text-sm text-red-600 dark:text-red-400">
                  Enter a valid Stage 1 attempt number (1–999).
                </p>
              ) : logLoading ? (
                <p className="text-sm text-gray-500 dark:text-gray-400">
                  Loading trial logs...
                </p>
              ) : logError ? (
                <div className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
                  {logError}
                </div>
              ) : logContent ? (
                <pre className="max-h-[600px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-gray-950 p-4 font-mono text-xs leading-5 text-gray-100">
                  {logContent}
                </pre>
              ) : (
                <p className="rounded-md bg-gray-50 p-4 text-sm text-gray-500 dark:bg-gray-800 dark:text-gray-400">
                  No log content available for this evidence.
                </p>
              )}
            </div>
          ) : activeTab === 'validation' ? (
            <div className="space-y-4">
              <div>
                <h3 className="mb-3 text-sm font-semibold text-gray-900 dark:text-gray-100">
                  Validation Results
                </h3>

                {data.validations.length === 0 ? (
                  <p className="text-sm text-gray-500 dark:text-gray-400">
                    No validation results available.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="border-b border-gray-200 text-xs text-gray-500 dark:border-gray-700 dark:text-gray-400">
                        <tr>
                          <th className="px-3 py-2">Mode</th>
                          <th className="px-3 py-2">Reward</th>
                          <th className="px-3 py-2">Feature Tests</th>
                          <th className="px-3 py-2">Regression Tests</th>
                          <th className="px-3 py-2">Duration</th>
                          <th className="px-3 py-2">Status</th>
                          {hasMutantIds && (
                            <th className="px-3 py-2">Mutant ID</th>
                          )}
                          <th className="px-3 py-2">Accepted</th>
                        </tr>
                      </thead>

                      <tbody>
                        {data.validations.map((validation, index) => (
                          <tr
                            key={`${validation.mode}-${validation.mutant_id ?? index}`}
                            className="border-b border-gray-100 last:border-0 dark:border-gray-800"
                          >
                            <td className="px-3 py-3 font-medium text-gray-800 dark:text-gray-200">
                              {modeLabels[validation.mode]}
                            </td>

                            <td className="px-3 py-3 text-gray-600 dark:text-gray-300">
                              {validation.reward ?? '—'}
                            </td>

                            <td className="px-3 py-3 text-gray-600 dark:text-gray-300">
                              {validation.passed_feature}/
                              {validation.total_feature}
                            </td>

                            <td className="px-3 py-3 text-gray-600 dark:text-gray-300">
                              {validation.passed_regression}/
                              {validation.total_regression}
                            </td>

                            <td className="px-3 py-3 text-gray-600 dark:text-gray-300">
                              {validation.duration_sec}s
                            </td>

                            <td className="px-3 py-3 text-gray-600 dark:text-gray-300">
                              {validation.status ?? 'Not reported'}
                            </td>

                            {hasMutantIds && (
                              <td className="px-3 py-3 font-mono text-xs text-gray-600 dark:text-gray-300">
                                {validation.mutant_id ?? '—'}
                              </td>
                            )}

                            <td className="px-3 py-3">
                              <span
                                className={`rounded px-2 py-1 text-xs font-medium ${
                                  validation.accepted
                                    ? 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-300'
                                    : 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300'
                                }`}
                              >
                                {validation.accepted ? 'Yes' : 'No'}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {data.validations.some(
                (validation) => validation.log_path,
              ) && (
                <div>
                  <h4 className="mb-2 text-sm font-semibold text-gray-900 dark:text-gray-100">
                    Validation Log Paths
                  </h4>

                  <div className="space-y-2">
                    {data.validations
                      .filter((validation) => validation.log_path)
                      .map((validation, index) => (
                        <div
                          key={`${validation.mode}-log-${index}`}
                          className="rounded-md bg-gray-50 p-3 dark:bg-gray-800"
                        >
                          <p className="text-xs font-medium text-gray-600 dark:text-gray-300">
                            {modeLabels[validation.mode]}
                          </p>
                          <code className="mt-1 block break-all text-xs text-gray-700 dark:text-gray-300">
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
              <pre className="max-h-[600px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-gray-950 p-4 font-mono text-xs leading-5 text-gray-100">
                {getTabContent(activeTab, data) || 'No content available.'}
              </pre>
            </div>
          )}
        </div>
      </section>

      {/* Fail-to-Pass Tests */}
      <section className="rounded-lg border border-gray-200 bg-white p-4 dark:border-gray-700 dark:bg-gray-900">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-gray-100">
          Fail-to-Pass Tests
        </h3>

        {data.fail_to_pass.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500 dark:text-gray-400">
            No Fail-to-Pass tests available.
          </p>
        ) : (
          <ul className="mt-2 list-inside list-disc space-y-1 text-sm text-gray-700 dark:text-gray-300">
            {data.fail_to_pass.map((test, index) => (
              <li key={`${test}-${index}`} className="break-all">
                {test}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Pass-to-Pass Tests */}
      <section className="rounded-lg border border-gray-200 bg-white p-4 dark:border-gray-700 dark:bg-gray-900">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-gray-100">
          Pass-to-Pass Tests
        </h3>

        {data.pass_to_pass.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500 dark:text-gray-400">
            No Pass-to-Pass tests available.
          </p>
        ) : (
          <ul className="mt-2 list-inside list-disc space-y-1 text-sm text-gray-700 dark:text-gray-300">
            {data.pass_to_pass.map((test, index) => (
              <li key={`${test}-${index}`} className="break-all">
                {test}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Package Path */}
      <section className="rounded-lg border border-gray-200 bg-white p-4 dark:border-gray-700 dark:bg-gray-900">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-gray-100">
          Package Path
        </h3>

        <p className="mt-2 break-all font-mono text-xs text-gray-600 dark:text-gray-300">
          {data.package_path ?? 'No package available.'}
        </p>
      </section>
    </div>
  )
}
