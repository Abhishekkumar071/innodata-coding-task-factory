
export type TaskAxis =
  | 'parameter-validation'
  | 'command-routing'
  | 'formatting-termui'
  | 'context-envvar'
  | 'testing-completion'

export type TaskDifficulty = 'easy' | 'medium' | 'hard'

export type RunStatus = 'queued' | 'running' | 'completed' | 'failed'

export type TaskStatus =
  | 'proposed'
  | 'rejected'
  | 'synthesized'
  | 'precheck_failed'
  | 'precheck_passed'
  | 'packaged'
  | 'harbor_failed'
  | 'harbor_passed'

export type PipelineStage =
  | 'run'
  | 'analyze'
  | 'baseline'
  | 'ideate'
  | 'synthesize'
  | 'precheck'
  | 'package'
  | 'harbor_nop'
  | 'harbor_oracle'
  | 'mutate'

export interface CreateRunRequest {
  repo: 'pallets/click'
  base_commit: string
  count: number
  axes?: TaskAxis[]
  run_harbor: boolean
  run_mutations?: boolean
}

export interface CreateRunResponse {
  run_id: string
  status: 'queued'
}

export interface RunSummary {
  run_id: string
  repo: string
  base_commit: string
  status: RunStatus
  tasks_generated: number
  tasks_accepted: number
  tasks_rejected: number
  error: string | null
  created_at: string
  completed_at: string | null
}

export interface PipelineEvent {
  seq: number
  run_id: string
  stage: PipelineStage
  task_id: string | null
  level: 'info' | 'warn' | 'error'
  message: string
  timestamp: string
  data: Record<string, unknown>
}

export interface TaskSummary {
  task_id: string
  run_id: string
  axis: TaskAxis
  title: string
  difficulty: TaskDifficulty
  target_files: string[]
  status: TaskStatus
  repair_attempts: number
  nop_reward: number | null
  oracle_reward: number | null
  mutation_killed: number
  mutation_total: number
}

export type ValidationMode =
  | 'stage1_base'
  | 'stage1_oracle'
  | 'harbor_nop'
  | 'harbor_oracle'
  | 'mutant'

export interface ValidationOutcome {
  task_id: string
  mode: ValidationMode
  reward: number | null
  passed_feature: number
  total_feature: number
  passed_regression: number
  total_regression: number
  duration_sec: number
  log_path: string
  accepted: boolean
  status: 'ok' | 'error' | null
  mutant_id: string | null
}

export interface TaskInspector {
  task_toml: string
  instruction_md: string
  solution_patch: string
  feature_test_code: string
  fail_to_pass: string[]
  pass_to_pass: string[]
  validations: ValidationOutcome[]
  package_path: string | null
}
