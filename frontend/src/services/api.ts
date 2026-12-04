
import type {
  CreateRunRequest,
  CreateRunResponse,
  RunSummary,
  PipelineEvent,
  PipelineStage,
  TaskSummary,
  TaskInspector,
  ValidationOutcome,
} from '../types/api'

import {
  mockRuns,
  mockTasks,
  mockLogs,
  getMockTask,
} from './mockData'

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === '1'

export const DEFAULT_BASE_COMMIT =
  'cf19179e8e2fd54c601378cec9e0d21bb12b6fb1'

export interface HealthResponse {
  base_commit?: string
}

export type TaskLogEvidence =
  | `stage1_attempt_${number}`
  | 'harbor_nop'
  | 'harbor_oracle'
  | `mutant_${string}`

interface ApiErrorBody {
  error?: {
    type?: string
    message?: string
  }
}

export class ApiRequestError extends Error {
  type: string
  statusCode: number

  constructor(message: string, type: string, statusCode: number) {
    super(message)
    this.name = 'ApiRequestError'
    this.type = type
    this.statusCode = statusCode
  }
}

async function handleApiError(response: Response): Promise<never> {
  const responseText = await response.text()

  let message = `API Error: ${response.status}`
  let type = 'HTTPError'

  if (responseText) {
    try {
      const body = JSON.parse(responseText) as ApiErrorBody
      message = body.error?.message || message
      type = body.error?.type || type
    } catch {
      message = responseText
    }
  }

  throw new ApiRequestError(message, type, response.status)
}

async function apiRequest<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options.headers,
    },
  })

  if (!response.ok) {
    await handleApiError(response)
  }

  return response.json() as Promise<T>
}

// Get backend health information
export function getHealth(): Promise<HealthResponse> {
  if (USE_MOCKS) {
    return Promise.resolve({
      base_commit: DEFAULT_BASE_COMMIT,
    })
  }

  return apiRequest<HealthResponse>('/api/health')
}

// Create a pipeline run
export function createRun(
  data: CreateRunRequest
): Promise<CreateRunResponse> {
  if (USE_MOCKS) {
    void data
    return Promise.resolve({
      run_id: mockRuns[0].run_id,
      status: 'queued',
    })
  }

  return apiRequest<CreateRunResponse>('/api/runs', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

// Get all pipeline runs
export function getRuns(): Promise<RunSummary[]> {
  if (USE_MOCKS) {
    return Promise.resolve(mockRuns)
  }

  return apiRequest<RunSummary[]>('/api/runs')
}

// Get pipeline run details
export function getRun(runId: string): Promise<RunSummary> {
  if (USE_MOCKS) {
    const run = mockRuns.find((item) => item.run_id === runId)

    if (!run) {
      return Promise.reject(new Error(`Mock run not found: ${runId}`))
    }

    return Promise.resolve(run)
  }

  return apiRequest<RunSummary>(
    `/api/runs/${encodeURIComponent(runId)}`
  )
}

// Get generated tasks, optionally filtered by run
export function getTasks(runId?: string): Promise<TaskSummary[]> {
  if (USE_MOCKS) {
    const tasks = runId
      ? mockTasks.filter((task) => task.run_id === runId)
      : mockTasks

    return Promise.resolve(tasks)
  }

  const query = runId
    ? `?run_id=${encodeURIComponent(runId)}`
    : ''

  return apiRequest<TaskSummary[]>(`/api/tasks${query}`)
}

// Get individual task details
export function getTask(taskId: string): Promise<TaskInspector> {
  if (USE_MOCKS) {
    const task = mockTasks.find((item) => item.task_id === taskId)

    if (!task) {
      return Promise.reject(
        new ApiRequestError('Task not found.', 'NotFound', 404),
      )
    }

    const unpackagedStatuses = [
      'proposed',
      'synthesized',
      'precheck_failed',
      'rejected',
    ]

    if (unpackagedStatuses.includes(task.status)) {
      return Promise.reject(
        new ApiRequestError(
          'Task details are not available because this task is not packaged.',
          'NotFound',
          404,
        ),
      )
    }

    return Promise.resolve(getMockTask(taskId))
  }

  return apiRequest<TaskInspector>(
    `/api/tasks/${encodeURIComponent(taskId)}`
  )
}

// Validate a generated task
export function validateTask(
  taskId: string
): Promise<ValidationOutcome[]> {
  if (USE_MOCKS) {
    return Promise.resolve(getMockTask(taskId).validations)
  }

  return apiRequest<ValidationOutcome[]>(
    `/api/tasks/${encodeURIComponent(taskId)}/validate`,
    {
      method: 'POST',
      signal: AbortSignal.timeout(600_000),
    }
  )
}


// Run mutation tests for a generated task
export function mutateTask(
  taskId: string
): Promise<ValidationOutcome[]> {
  if (USE_MOCKS) {
    return Promise.resolve(
      getMockTask(taskId).validations.filter(
        (validation) => validation.mode === 'mutant',
      ),
    )
  }

  return apiRequest<ValidationOutcome[]>(
    `/api/tasks/${encodeURIComponent(taskId)}/mutate`,
    {
      method: 'POST',
      signal: AbortSignal.timeout(600_000),
    }
  )
}

// Get raw trial or Harbor validation logs
export async function getTaskLogs(
  taskId: string,
  evidence: TaskLogEvidence
): Promise<string> {
  if (USE_MOCKS) {
    if (taskId === 'task-mock-005' && evidence.startsWith('stage1_attempt_')) {
      return `Mock Stage 1 sandbox log
    Task ID: task-mock-005
    Status: proposed
    Package: not created

    This is demonstration data for the frontend mock flow.
    No actual sandbox output is recorded for this task.
    `
    }

    if (taskId !== 'task-mock-001') {
      return 'No mock log is available for this task.'
    }

    return mockLogs[evidence] || 'No mock log is available for this evidence.'
  }

  const response = await fetch(
    `${API_BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/logs/${encodeURIComponent(evidence)}`
  )

  if (!response.ok) {
    await handleApiError(response)
  }

  return response.text()
}

// Export a task as ZIP
export async function exportTask(taskId: string): Promise<Blob> {
  if (USE_MOCKS) {
    return new Blob(
      [`Mock export preview for ${taskId}. This is not a real task package.`],
      { type: 'text/plain' }
    )
  }

  const response = await fetch(
    `${API_BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/export`
  )

  if (!response.ok) {
    await handleApiError(response)
  }

  return response.blob()
}


// Subscribe to live pipeline events using SSE
export function subscribeToRunEvents(
  runId: string,
  onEvent: (event: PipelineEvent) => void,
  onError?: () => void,
  runHarbor = true
): EventSource {
  if (USE_MOCKS) {
    const stages: PipelineStage[] = [
      'analyze',
      'baseline',
      'ideate',
      'synthesize',
      'precheck',
      'package',
      ...(runHarbor ? ['harbor_nop', 'harbor_oracle'] as PipelineStage[] : []),
      'run',
    ]

    stages.forEach((stage, index) => {
      onEvent({
        seq: index + 1,
        run_id: runId,
        stage,
        task_id: stage === 'run' ? null : 'task-mock-001',
        level: 'info',
        message: stage === 'run' ? 'completed' : `${stage} completed`,
        timestamp: new Date().toISOString(),
        data: {},
      })
    })

    return {
      close: () => undefined,
    } as EventSource
  }

  const eventSource = new EventSource(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/events`
  )

  eventSource.onmessage = (message: MessageEvent) => {
    try {
      const event = JSON.parse(message.data) as PipelineEvent
      onEvent(event)
    } catch (error) {
      console.error('Failed to parse pipeline event:', error)
    }
  }

  eventSource.onerror = () => {
    onError?.()
  }

  return eventSource
}
