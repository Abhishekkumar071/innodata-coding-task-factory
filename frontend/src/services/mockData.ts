
import type {
  RunSummary,
  TaskSummary,
  TaskInspector,
  ValidationOutcome,
} from '../types/api'

export const mockRuns: RunSummary[] = [
  {
    run_id: 'run_mock_001',
    repo: 'pallets/click',
    base_commit: '0123456789abcdef0123456789abcdef01234567',
    status: 'completed',
    tasks_generated: 5,
    tasks_accepted: 5,
    tasks_rejected: 0,
    error: null,
    created_at: '2026-11-30T09:00:00Z',
    completed_at: '2026-11-30T09:12:00Z',
  },
]

export const mockTasks: TaskSummary[] = [
  {
    task_id: 'task-mock-001',
    run_id: 'run_mock_001',
    axis: 'parameter-validation',
    title: 'Add configurable validation for command parameters',
    difficulty: 'easy',
    target_files: ['src/click/core.py'],
    status: 'packaged',
    repair_attempts: 1,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 2,
    mutation_total: 3,
  },
  {
    task_id: 'task-mock-002',
    run_id: 'run_mock_001',
    axis: 'command-routing',
    title: 'Support configurable command routing',
    difficulty: 'medium',
    target_files: ['src/click/core.py', 'src/click/decorators.py'],
    status: 'harbor_passed',
    repair_attempts: 2,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 0,
    mutation_total: 0,
  },
  {
    task_id: 'task-mock-003',
    run_id: 'run_mock_001',
    axis: 'formatting-termui',
    title: 'Add configurable terminal formatting behavior',
    difficulty: 'medium',
    target_files: ['src/click/termui.py'],
    status: 'precheck_passed',
    repair_attempts: 1,
    nop_reward: null,
    oracle_reward: null,
    mutation_killed: 0,
    mutation_total: 0,
  },
  {
    task_id: 'task-mock-004',
    run_id: 'run_mock_001',
    axis: 'context-envvar',
    title: 'Add context-aware environment variable handling',
    difficulty: 'hard',
    target_files: ['src/click/core.py'],
    status: 'synthesized',
    repair_attempts: 0,
    nop_reward: null,
    oracle_reward: null,
    mutation_killed: 0,
    mutation_total: 0,
  },
  {
    task_id: 'task-mock-005',
    run_id: 'run_mock_001',
    axis: 'testing-completion',
    title: 'Extend command completion test coverage',
    difficulty: 'easy',
    target_files: ['tests/test_shell_completion.py'],
    status: 'proposed',
    repair_attempts: 0,
    nop_reward: null,
    oracle_reward: null,
    mutation_killed: 0,
    mutation_total: 0,
  },
]

const mockValidations: ValidationOutcome[] = [
  {
    task_id: 'task-mock-001',
    mode: 'stage1_base',
    reward: null,
    passed_feature: 3,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 12.4,
    log_path: 'mock/stage1_attempt_1',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'task-mock-001',
    mode: 'harbor_nop',
    reward: 0,
    passed_feature: 0,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 18.2,
    log_path: 'mock/harbor_nop',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'task-mock-001',
    mode: 'harbor_oracle',
    reward: 1,
    passed_feature: 3,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 20.1,
    log_path: 'mock/harbor_oracle',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
    {
    task_id: 'task-mock-001',
    mode: 'mutant',
    reward: 0.5,
    passed_feature: 3,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 12.4,
    log_path: 'mock/mutant_mutant-001',
    accepted: true,
    status: 'ok',
    mutant_id: 'mutant-001',
  },
  {
    task_id: 'task-mock-001',
    mode: 'mutant',
    reward: 0.7,
    passed_feature: 3,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 11.8,
    log_path: 'mock/mutant_mutant-002',
    accepted: true,
    status: 'ok',
    mutant_id: 'mutant-002',
  },
  {
    task_id: 'task-mock-001',
    mode: 'mutant',
    reward: 1,
    passed_feature: 3,
    total_feature: 3,
    passed_regression: 120,
    total_regression: 120,
    duration_sec: 10.6,
    log_path: 'mock/mutant_mutant-003',
    accepted: false,
    status: 'ok',
    mutant_id: 'mutant-003',
  },
]

export const mockTaskInspector: TaskInspector = {
  task_toml: `[task]
id = "task-mock-001"
title = "Add configurable validation for command parameters"
difficulty = "easy"
`,
  instruction_md: `# Task: Configurable Parameter Validation

Add configurable validation behavior for command parameters.

## Requirements

- Preserve existing default behavior.
- Validate supported parameter values.
- Add focused feature tests.
`,
  solution_patch: `diff --git a/src/click/core.py b/src/click/core.py
index 0000000..1111111 100644
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -1,3 +1,5 @@
+# Mock example patch for frontend preview only.
+# This is not a real upstream patch.
`,
  feature_test_code: `def test_parameter_validation():
    # Mock feature test preview.
    assert True
`,
  fail_to_pass: [
    'tests/test_core.py::test_parameter_validation',
  ],
  pass_to_pass: [
    'tests/test_core.py::test_existing_parameter_behavior',
  ],
  validations: mockValidations,
  package_path: 'mock/artifacts/tasks/task-mock-001',
}

export const mockLogs: Record<string, string> = {
  stage1_attempt_1: `===== collect: collect.log =====
Mock collection completed.

===== oracle: oracle/pytest.log =====
3 passed

===== base: base/pytest.log =====
120 passed
`,
  harbor_nop: `Mock Harbor NOP validation log
Expected reward: 0.0
Feature tests: 0 passed
Regression tests: 120 passed
`,
  harbor_oracle: `Mock Harbor ORACLE validation log
Expected reward: 1.0
Feature tests: 3 passed
Regression tests: 120 passed
`,
    'mutant_mutant-001': `Mutation validation: mutant-001
Status: ok
Result: KILLED
Reward: 0.5
Passed regression tests: 120/120`,

  'mutant_mutant-002': `Mutation validation: mutant-002
Status: ok
Result: KILLED
Reward: 0.7
Passed regression tests: 120/120`,

  'mutant_mutant-003': `Mutation validation: mutant-003
Status: ok
Result: SURVIVED
Reward: 1.0
Passed regression tests: 120/120`,
}

export function getMockTask(taskId: string): TaskInspector {
  if (taskId === 'task-mock-001') {
    return mockTaskInspector
  }

  if (taskId === 'task-mock-002') {
    return {
      task_toml: `[task]
id = "task-mock-002"
title = "Support configurable command routing"
difficulty = "medium"
`,
      instruction_md: `# Task: Configurable Command Routing

Mock demonstration preview for the command-routing task.

Target files:
- src/click/core.py
- src/click/decorators.py

This preview is demonstration data, not an actual implementation specification.
`,
      solution_patch: `# Mock preview only.
# No actual solution patch is recorded for task-mock-002.
`,
      feature_test_code: `# Mock preview only.
# No actual feature test implementation is recorded.
`,
      fail_to_pass: [],
      pass_to_pass: [],
      validations: mockValidations
        .filter((validation) => validation.mode !== 'mutant')
        .map((validation) => ({
          ...validation,
          task_id: 'task-mock-002',
        })),
      package_path: 'mock/artifacts/tasks/task-mock-002',
    }
  }

  if (taskId === 'task-mock-003') {
    return {
      task_toml: `[task]
id = "task-mock-003"
title = "Add configurable terminal formatting behavior"
difficulty = "medium"
`,
      instruction_md: `# Task: Configurable Terminal Formatting

Mock demonstration preview.

Target file:
- src/click/termui.py

This is demonstration data only. Actual task instructions are not available.
`,
      solution_patch: '# No solution patch available in mock data.',
      feature_test_code: '# No feature test implementation available in mock data.',
      fail_to_pass: [],
      pass_to_pass: [],
      validations: [],
      package_path: null,
    }
  }

  const task = mockTasks.find((item) => item.task_id === taskId)

  if (!task) {
    throw new Error(`Mock task not found: ${taskId}`)
  }

  return {
    task_toml: `[task]
id = "${task.task_id}"
title = "${task.title}"
difficulty = "${task.difficulty}"
`,
    instruction_md: `# Task: ${task.title}

Mock preview only. Actual task instructions are not available.

Target files:
${task.target_files.map((file) => `- ${file}`).join('\n')}
`,
    solution_patch: '# No solution patch available in mock data.',
    feature_test_code: '# No feature test implementation available in mock data.',
    fail_to_pass: [],
    pass_to_pass: [],
    validations: [],
    package_path: null,
  }
}