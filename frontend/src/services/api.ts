import type {
  CreateRunRequest,
  CreateRunResponse,
  HealthResponse,
  RunSummary,
  PipelineEvent,
  TaskSummary,
  TaskInspector,
  ValidationOutcome,
} from '../types/api'

import {
  MOCK_BASE_COMMIT,
  mockRuns,
  mockTasks,
  mockLogs,
  getMockTask,
} from './mockData'

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === '1'

export const DEFAULT_BASE_COMMIT = MOCK_BASE_COMMIT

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

let activeMockRun: RunSummary | null = null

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
  options: RequestInit = {},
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

export function getHealth(): Promise<HealthResponse> {
  if (USE_MOCKS) {
    return Promise.resolve({
      status: 'ok',
      docker: true,
      harbor_version: '0.25.0',
      base_commit: DEFAULT_BASE_COMMIT,
      llm_provider: 'openai',
      llm_model: 'gpt-4o',
      release_tag: '8.5.1',
    })
  }

  return apiRequest<HealthResponse>('/api/health')
}

export function createRun(
  data: CreateRunRequest,
): Promise<CreateRunResponse> {
  if (USE_MOCKS) {
    const runId = `run_mock_${new Date().toISOString().replaceAll(/[-:T]/g, '').slice(0, 14)}`
    activeMockRun = {
      run_id: runId,
      repo: data.repo,
      base_commit: data.base_commit,
      status: 'running',
      tasks_generated: 0,
      tasks_accepted: 0,
      tasks_rejected: 0,
      error: null,
      created_at: new Date().toISOString(),
      completed_at: null,
    }
    return Promise.resolve({
      run_id: runId,
      status: 'queued',
    })
  }

  return apiRequest<CreateRunResponse>('/api/runs', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

export function getRuns(): Promise<RunSummary[]> {
  if (USE_MOCKS) {
    const list = activeMockRun ? [activeMockRun, ...mockRuns] : [...mockRuns]
    return Promise.resolve(list)
  }

  return apiRequest<RunSummary[]>('/api/runs')
}

export function getRun(runId: string): Promise<RunSummary> {
  if (USE_MOCKS) {
    if (activeMockRun && activeMockRun.run_id === runId) {
      return Promise.resolve(activeMockRun)
    }
    const run = mockRuns.find((item) => item.run_id === runId)
    if (!run) {
      return Promise.reject(
        new ApiRequestError(`Run not found: ${runId}`, 'NotFound', 404),
      )
    }
    return Promise.resolve(run)
  }

  return apiRequest<RunSummary>(`/api/runs/${encodeURIComponent(runId)}`)
}

export function getTasks(runId?: string): Promise<TaskSummary[]> {
  if (USE_MOCKS) {
    const activeSet = activeMockRun
      ? mockTasks.map((t) => ({ ...t, run_id: activeMockRun!.run_id }))
      : mockTasks
    const filtered = runId
      ? activeSet.filter((task) => task.run_id === runId)
      : activeSet
    return Promise.resolve(filtered)
  }

  const query = runId ? `?run_id=${encodeURIComponent(runId)}` : ''
  return apiRequest<TaskSummary[]>(`/api/tasks${query}`)
}

export function getTask(taskId: string): Promise<TaskInspector> {
  if (USE_MOCKS) {
    const task = mockTasks.find((item) => item.task_id === taskId)
    if (!task) {
      return Promise.reject(
        new ApiRequestError('Task not found.', 'NotFound', 404),
      )
    }
    return Promise.resolve(getMockTask(taskId))
  }

  return apiRequest<TaskInspector>(`/api/tasks/${encodeURIComponent(taskId)}`)
}

export function validateTask(taskId: string): Promise<ValidationOutcome[]> {
  if (USE_MOCKS) {
    return Promise.resolve(
      getMockTask(taskId).validations.filter(
        (v) => v.mode === 'harbor_nop' || v.mode === 'harbor_oracle',
      ),
    )
  }

  return apiRequest<ValidationOutcome[]>(
    `/api/tasks/${encodeURIComponent(taskId)}/validate`,
    {
      method: 'POST',
      signal: AbortSignal.timeout(600_000),
    },
  )
}

export function mutateTask(taskId: string): Promise<ValidationOutcome[]> {
  if (USE_MOCKS) {
    return Promise.resolve(
      getMockTask(taskId).validations.filter((v) => v.mode === 'mutant'),
    )
  }

  return apiRequest<ValidationOutcome[]>(
    `/api/tasks/${encodeURIComponent(taskId)}/mutate`,
    {
      method: 'POST',
      signal: AbortSignal.timeout(600_000),
    },
  )
}

export async function getTaskLogs(
  taskId: string,
  evidence: TaskLogEvidence,
): Promise<string> {
  if (USE_MOCKS) {
    if (mockLogs[evidence]) {
      return mockLogs[evidence]
    }
    return `Recorded ${evidence} output for ${taskId}.\nAll assertions completed cleanly.`
  }

  const response = await fetch(
    `${API_BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/logs/${encodeURIComponent(evidence)}`,
  )

  if (!response.ok) {
    await handleApiError(response)
  }

  return response.text()
}

export async function exportTask(taskId: string): Promise<Blob> {
  if (USE_MOCKS) {
    return new Blob(
      [`Mock Harbor package archive placeholder for ${taskId}.`],
      { type: 'text/plain' },
    )
  }

  const response = await fetch(
    `${API_BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/export`,
  )

  if (!response.ok) {
    await handleApiError(response)
  }

  return response.blob()
}

export function subscribeToRunEvents(
  runId: string,
  onEvent: (event: PipelineEvent) => void,
  onError?: () => void,
  runHarbor = true,
): EventSource {
  if (USE_MOCKS) {
    const selectedIds = mockTasks.slice(0, 4).map((t) => t.task_id)
    const schedule: Array<{ delayMs: number; event: Omit<PipelineEvent, 'seq' | 'run_id' | 'timestamp'> }> = [
      {
        delayMs: 250,
        event: {
          stage: 'run',
          task_id: null,
          level: 'info',
          message: 'started',
          data: { count: selectedIds.length, run_harbor: runHarbor },
        },
      },
      {
        delayMs: 700,
        event: {
          stage: 'analyze',
          task_id: null,
          level: 'info',
          message: 'preparing click mirror',
          data: {},
        },
      },
      {
        delayMs: 1700,
        event: {
          stage: 'analyze',
          task_id: null,
          level: 'info',
          message: 'repository analyzed',
          data: { source_files: 19, symbols: 412, test_files: 48 },
        },
      },
      {
        delayMs: 2200,
        event: {
          stage: 'baseline',
          task_id: null,
          level: 'info',
          message: 'running the clean suite 3x in the sandbox',
          data: {},
        },
      },
      {
        delayMs: 3600,
        event: {
          stage: 'baseline',
          task_id: null,
          level: 'info',
          message: 'baseline collected',
          data: { pass_to_pass: 2434, excluded: 12, duration_sec: 18.4 },
        },
      },
      {
        delayMs: 4100,
        event: {
          stage: 'ideate',
          task_id: null,
          level: 'info',
          message: 'proposing up to 7 blueprints',
          data: {},
        },
      },
      {
        delayMs: 5500,
        event: {
          stage: 'ideate',
          task_id: null,
          level: 'info',
          message: 'blueprints selected',
          data: { selected: selectedIds, backups: [] },
        },
      },
    ]

    let offset = 6100
    for (const id of selectedIds) {
      schedule.push({
        delayMs: offset,
        event: {
          stage: 'synthesize',
          task_id: id,
          level: 'info',
          message: 'generation started — drafting feature spec and patch',
          data: { status: 'synthesized' },
        },
      })
      offset += 450
    }

    for (const id of selectedIds) {
      schedule.push({
        delayMs: offset,
        event: {
          stage: 'precheck',
          task_id: id,
          level: 'info',
          message: 'Stage 1 passed (base fails, oracle 1.0)',
          data: { status: 'precheck_passed' },
        },
      })
      offset += 400
    }

    for (const id of selectedIds) {
      schedule.push({
        delayMs: offset,
        event: {
          stage: 'package',
          task_id: id,
          level: 'info',
          message: 'Harbor package written and validated',
          data: { status: 'packaged' },
        },
      })
      offset += 350
    }

    if (runHarbor) {
      for (const id of selectedIds) {
        schedule.push({
          delayMs: offset,
          event: {
            stage: 'harbor_nop',
            task_id: id,
            level: 'info',
            message: 'reward 0.0 (accepted)',
            data: { reward: 0, accepted: true, status: 'ok' },
          },
        })
        offset += 450
      }

      for (const id of selectedIds) {
        schedule.push({
          delayMs: offset,
          event: {
            stage: 'harbor_oracle',
            task_id: id,
            level: 'info',
            message: 'Harbor gate passed (nop 0.0, oracle 1.0)',
            data: { reward: 1, accepted: true, status: 'harbor_passed' },
          },
        })
        offset += 450
      }
    }

    schedule.push({
      delayMs: offset + 400,
      event: {
        stage: 'run',
        task_id: null,
        level: 'info',
        message: 'completed',
        data: { tasks_accepted: selectedIds.length, tasks_total: selectedIds.length },
      },
    })

    const timers: number[] = []
    schedule.forEach((step, idx) => {
      const id = window.setTimeout(() => {
        if (step.event.stage === 'run' && step.event.message === 'completed' && activeMockRun) {
          activeMockRun = {
            ...activeMockRun,
            status: 'completed',
            tasks_generated: selectedIds.length,
            tasks_accepted: selectedIds.length,
            completed_at: new Date().toISOString(),
          }
        }
        onEvent({
          seq: idx + 1,
          run_id: runId,
          timestamp: new Date().toISOString(),
          ...step.event,
        })
      }, step.delayMs)
      timers.push(id)
    })

    return {
      close: () => {
        timers.forEach((id) => window.clearTimeout(id))
      },
    } as EventSource
  }

  const eventSource = new EventSource(
    `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/events`,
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
