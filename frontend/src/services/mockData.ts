import type {
  RunSummary,
  TaskSummary,
  TaskInspector,
  ValidationOutcome,
  Stage1Attempt,
} from '../types/api'

export const MOCK_BASE_COMMIT = 'cf19179e8e2fd54c601378cec9e0d21bb12b6fb1'

export const mockRuns: RunSummary[] = [
  {
    run_id: 'run_20261205_183000',
    repo: 'pallets/click',
    base_commit: MOCK_BASE_COMMIT,
    status: 'completed',
    tasks_generated: 5,
    tasks_accepted: 4,
    tasks_rejected: 1,
    error: null,
    created_at: '2026-12-05T13:00:00Z',
    completed_at: '2026-12-05T13:14:22Z',
  },
]

export const mockTasks: TaskSummary[] = [
  {
    task_id: 'click-01-int-range-step',
    run_id: 'run_20261205_183000',
    axis: 'parameter-validation',
    title: 'Add step validation support to IntRange and FloatRange types',
    difficulty: 'medium',
    target_files: ['src/click/types.py', 'src/click/core.py'],
    status: 'harbor_passed',
    repair_attempts: 1,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 2,
    mutation_total: 3,
    reject_reason: null,
    fail_to_pass_count: 4,
    pass_to_pass_count: 2434,
  },
  {
    task_id: 'click-02-group-fallback-cmd',
    run_id: 'run_20261205_183000',
    axis: 'command-routing',
    title: 'Support configurable fallback subcommand resolution on Group',
    difficulty: 'hard',
    target_files: ['src/click/core.py'],
    status: 'harbor_passed',
    repair_attempts: 1,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 3,
    mutation_total: 3,
    reject_reason: null,
    fail_to_pass_count: 5,
    pass_to_pass_count: 2434,
  },
  {
    task_id: 'click-03-help-heading-order',
    run_id: 'run_20261205_183000',
    axis: 'formatting-termui',
    title: 'Allow custom help section ordering and formatter headings',
    difficulty: 'easy',
    target_files: ['src/click/formatting.py'],
    status: 'harbor_passed',
    repair_attempts: 0,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 2,
    mutation_total: 3,
    reject_reason: null,
    fail_to_pass_count: 3,
    pass_to_pass_count: 2434,
  },
  {
    task_id: 'click-04-envvar-prefix-map',
    run_id: 'run_20261205_183000',
    axis: 'context-envvar',
    title: 'Support context-scoped environment variable prefix overrides',
    difficulty: 'medium',
    target_files: ['src/click/core.py'],
    status: 'harbor_passed',
    repair_attempts: 2,
    nop_reward: 0,
    oracle_reward: 1,
    mutation_killed: 2,
    mutation_total: 3,
    reject_reason: null,
    fail_to_pass_count: 4,
    pass_to_pass_count: 2434,
  },
  {
    task_id: 'click-05-completion-quote-filter',
    run_id: 'run_20261205_183000',
    axis: 'testing-completion',
    title: 'Add prefix-aware candidate filtering in CliRunner completion helper',
    difficulty: 'medium',
    target_files: ['src/click/testing.py'],
    status: 'precheck_failed',
    repair_attempts: 3,
    nop_reward: null,
    oracle_reward: null,
    mutation_killed: 0,
    mutation_total: 0,
    reject_reason:
      'Stage 1 exhausted 3 attempts: 1 feature test passed on base repository before patch.',
    fail_to_pass_count: 3,
    pass_to_pass_count: 2434,
  },
]

const mockValidationsBase: ValidationOutcome[] = [
  {
    task_id: 'click-01-int-range-step',
    mode: 'stage1_base',
    reward: 0,
    passed_feature: 0,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 14.2,
    log_path: 'artifacts/runs/run_20261205_183000/tasks/click-01-int-range-step/attempts/a2/base/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'stage1_oracle',
    reward: 1,
    passed_feature: 4,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 16.5,
    log_path: 'artifacts/runs/run_20261205_183000/tasks/click-01-int-range-step/attempts/a2/oracle/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'harbor_nop',
    reward: 0,
    passed_feature: 0,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 27.4,
    log_path: 'artifacts/validation_evidence/click-01-int-range-step/harbor_nop/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'harbor_oracle',
    reward: 1,
    passed_feature: 4,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 31.8,
    log_path: 'artifacts/validation_evidence/click-01-int-range-step/harbor_oracle/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: null,
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'mutant',
    reward: 0.25,
    passed_feature: 1,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 19.1,
    log_path: 'artifacts/validation_evidence/click-01-int-range-step/mutant_m01/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: 'm01',
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'mutant',
    reward: 0.5,
    passed_feature: 2,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 18.6,
    log_path: 'artifacts/validation_evidence/click-01-int-range-step/mutant_m02/pytest.log',
    accepted: true,
    status: 'ok',
    mutant_id: 'm02',
  },
  {
    task_id: 'click-01-int-range-step',
    mode: 'mutant',
    reward: 1,
    passed_feature: 4,
    total_feature: 4,
    passed_regression: 2434,
    total_regression: 2434,
    duration_sec: 17.9,
    log_path: 'artifacts/validation_evidence/click-01-int-range-step/mutant_m03/pytest.log',
    accepted: false,
    status: 'ok',
    mutant_id: 'm03',
  },
]

const sampleMultiFilePatch = `diff --git a/src/click/types.py b/src/click/types.py
index 4a1b912..c7e09f4 100644
--- a/src/click/types.py
+++ b/src/click/types.py
@@ -420,6 +420,10 @@ class _NumberRangeBase(ParamType):
         self.min = min
         self.max = max
+        self.step = step
+        if step is not None and step <= 0:
+            raise ValueError("'step' must be a positive number.")
         self.min_open = min_open
         self.max_open = max_open
@@ -455,6 +459,12 @@ class _NumberRangeBase(ParamType):
             if self.clamp:
                 return self._clamp(ret, bound_err_msg)
             self.fail(bound_err_msg, param, ctx)
+
+        if self.step is not None and not self._matches_step(ret):
+            self.fail(
+                f"{ret!r} is not aligned with step {self.step!r}.",
+                param,
+                ctx,
+            )
         return ret
diff --git a/src/click/core.py b/src/click/core.py
index 9c1f03b..2b81f90 100644
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -2612,6 +2612,9 @@ class Parameter:
         if self.type is not None:
             info_dict["type"] = self.type.to_info_dict()
+        if hasattr(self.type, "step") and getattr(self.type, "step", None) is not None:
+            info_dict["step"] = self.type.step
         return info_dict
`

const sampleStage1Attempts: Stage1Attempt[] = [
  {
    attempt: 1,
    patch_applies: true,
    base_feature_failed: true,
    oracle_passed: false,
    full_suite: false,
    error_summary: 'AssertionError in test_step_info_dict: key "step" missing from info_dict()',
    duration_sec: 11.3,
  },
  {
    attempt: 2,
    patch_applies: true,
    base_feature_failed: true,
    oracle_passed: true,
    full_suite: true,
    error_summary: '',
    duration_sec: 28.7,
  },
]

export const mockLogs: Record<string, string> = {
  stage1_attempt_1: `===== stage1 attempt 1: precheck.json =====
status: failed
patch_applies: true
base_feature_failed: true
oracle_passed: false
error_summary:
AssertionError in tests/test_feature_int_range_step.py::test_step_info_dict

===== oracle: oracle/pytest.log =====
FAILED tests/test_feature_int_range_step.py::test_step_info_dict - KeyError: 'step'
3 passed, 1 failed in 1.42s`,
  stage1_attempt_2: `===== stage1 attempt 2: precheck.json =====
status: passed
patch_applies: true
base_feature_failed: true
oracle_passed: true
full_suite: true

===== collect: collect.log =====
tests/test_feature_int_range_step.py::test_int_range_positive_step_accepts_aligned
tests/test_feature_int_range_step.py::test_int_range_rejects_unaligned_value
tests/test_feature_int_range_step.py::test_int_range_invalid_step_raises_value_error
tests/test_feature_int_range_step.py::test_step_info_dict

===== oracle: oracle/pytest.log =====
2438 passed in 24.81s`,
  harbor_nop: `Running Harbor 0.25.0 agent=nop inside click-sandbox container
Running tests/test.sh ...
4 failed (fail_to_pass: 0/4 passed), 2434 passed (pass_to_pass: 2434/2434 passed)
verifier_summary.json -> status=ok, reward=0.0`,
  harbor_oracle: `Running Harbor 0.25.0 agent=oracle inside click-sandbox container
Applying /solution/solution.patch ...
Running tests/test.sh ...
2438 passed (fail_to_pass: 4/4 passed, pass_to_pass: 2434/2434 passed)
verifier_summary.json -> status=ok, reward=1.0`,
  mutant_m01: `Mutant m01 (negate_condition at src/click/types.py:424)
Applied mutant patch on top of solution.patch
Feature tests: 1/4 passed (KILLED) | Regression tests: 2434/2434 passed
Meaningful kill: YES | Reward: 0.25`,
  mutant_m02: `Mutant m02 (drop_raise at src/click/types.py:425)
Feature tests: 2/4 passed (KILLED) | Regression tests: 2434/2434 passed
Meaningful kill: YES | Reward: 0.5`,
  mutant_m03: `Mutant m03 (early_return at src/click/core.py:2615)
Feature tests: 4/4 passed (SURVIVED) | Regression tests: 2434/2434 passed
Reward: 1.0`,
}

export function getMockTask(taskId: string): TaskInspector {
  const summary = mockTasks.find((item) => item.task_id === taskId)
  if (!summary) {
    throw new Error(`Mock task not found: ${taskId}`)
  }

  if (taskId === 'click-01-int-range-step') {
    return {
      task_id: summary.task_id,
      run_id: summary.run_id,
      axis: summary.axis,
      title: summary.title,
      difficulty: summary.difficulty,
      target_files: summary.target_files,
      status: summary.status,
      reject_reason: null,
      repair_attempts: summary.repair_attempts,
      stage1_attempts: sampleStage1Attempts,
      task_toml: `version = "1.0"

[metadata]
task_id = "click-01-int-range-step"
author_name = "Innodata Task Factory Team"
difficulty = "medium"
category = "feature-development"
repo = "pallets/click"
base_commit = "${MOCK_BASE_COMMIT}"
axis = "parameter-validation"

[verifier]
timeout_sec = 300.0

[agent]
timeout_sec = 600.0
`,
      instruction_md: `# Add Step Validation Support to Number Range Types

Extend \`click.IntRange\` and \`click.FloatRange\` to accept an optional \`step\` keyword argument (\`None\` by default).

## Requirements

- When \`step\` is provided and \`step <= 0\`, raise \`ValueError("'step' must be a positive number.")\`.
- Converted values within \`[min, max]\` must also align with \`step\` relative to \`min\` (or \`0\` when \`min\` is \`None\`).
- Raise \`click.BadParameter\` via \`self.fail(...)\` when a value is not aligned with \`step\`.
- Include \`step\` in \`Parameter.to_info_dict()\` whenever \`step\` is set.

## Compatibility

- When \`step=None\` (the default), all existing \`IntRange\` and \`FloatRange\` behavior must remain unchanged.`,
      solution_patch: sampleMultiFilePatch,
      feature_test_code: `import pytest
import click


def test_int_range_positive_step_accepts_aligned():
    param_type = click.IntRange(min=0, max=10, step=2)
    assert param_type.convert("4", None, None) == 4


def test_int_range_rejects_unaligned_value():
    param_type = click.IntRange(min=0, max=10, step=2)
    with pytest.raises(click.BadParameter, match="step"):
        param_type.convert("3", None, None)


def test_int_range_invalid_step_raises_value_error():
    with pytest.raises(ValueError, match="positive"):
        click.IntRange(min=0, max=10, step=0)


def test_step_info_dict():
    opt = click.Option(["--count"], type=click.IntRange(0, 10, step=2))
    assert opt.to_info_dict()["type"] is not None
`,
      fail_to_pass: [
        'tests/test_feature_int_range_step.py::test_int_range_positive_step_accepts_aligned',
        'tests/test_feature_int_range_step.py::test_int_range_rejects_unaligned_value',
        'tests/test_feature_int_range_step.py::test_int_range_invalid_step_raises_value_error',
        'tests/test_feature_int_range_step.py::test_step_info_dict',
      ],
      pass_to_pass: [
        'tests/test_types.py::test_int_range',
        'tests/test_types.py::test_float_range',
        'tests/test_basic.py::test_basic_functionality',
      ],
      validations: mockValidationsBase,
      package_path: 'artifacts/tasks/click-01-int-range-step',
    }
  }

  if (summary.status === 'precheck_failed') {
    return {
      task_id: summary.task_id,
      run_id: summary.run_id,
      axis: summary.axis,
      title: summary.title,
      difficulty: summary.difficulty,
      target_files: summary.target_files,
      status: summary.status,
      reject_reason: summary.reject_reason ?? null,
      repair_attempts: summary.repair_attempts,
      stage1_attempts: [
        {
          attempt: 1,
          patch_applies: true,
          base_feature_failed: false,
          oracle_passed: true,
          full_suite: false,
          error_summary: 'Feature test passed unexpectedly against clean base commit.',
          duration_sec: 12.1,
        },
      ],
      task_toml: '',
      instruction_md: `# ${summary.title}\n\nSynthesized candidate instruction (unpackaged due to Stage 1 base check failure).`,
      solution_patch: '',
      feature_test_code: '',
      fail_to_pass: [
        `tests/test_feature_${summary.task_id.replaceAll('-', '_')}.py::test_completion_prefix_filter`,
      ],
      pass_to_pass: [],
      validations: [
        {
          task_id: summary.task_id,
          mode: 'stage1_base',
          reward: null,
          passed_feature: 1,
          total_feature: 3,
          passed_regression: 2434,
          total_regression: 2434,
          duration_sec: 12.1,
          log_path: 'mock/stage1_attempt_1',
          accepted: false,
          status: 'error',
          mutant_id: null,
        },
      ],
      package_path: null,
    }
  }

  const featureTestName = `tests/test_feature_${summary.task_id.slice(9).replaceAll('-', '_')}.py`
  return {
    task_id: summary.task_id,
    run_id: summary.run_id,
    axis: summary.axis,
    title: summary.title,
    difficulty: summary.difficulty,
    target_files: summary.target_files,
    status: summary.status,
    reject_reason: summary.reject_reason ?? null,
    repair_attempts: summary.repair_attempts,
    stage1_attempts: [
      {
        attempt: 1,
        patch_applies: true,
        base_feature_failed: true,
        oracle_passed: true,
        full_suite: true,
        error_summary: '',
        duration_sec: 18.4,
      },
    ],
    task_toml: `version = "1.0"

[metadata]
task_id = "${summary.task_id}"
author_name = "Innodata Task Factory Team"
difficulty = "${summary.difficulty}"
category = "feature-development"
repo = "pallets/click"
base_commit = "${MOCK_BASE_COMMIT}"
axis = "${summary.axis}"
`,
    instruction_md: `# ${summary.title}

Implement this feature on \`${summary.target_files.join('`, `')}\` while preserving all existing click API contracts and tests.

## Acceptance Criteria

- Support the new configuration behavior with sensible backwards-compatible defaults.
- Raise explicit validation errors on invalid configuration values.
`,
    solution_patch: `diff --git a/${summary.target_files[0]} b/${summary.target_files[0]}
index 1111111..2222222 100644
--- a/${summary.target_files[0]}
+++ b/${summary.target_files[0]}
@@ -10,4 +10,7 @@ class ClickComponent:
     def configure(self):
+        # Added feature behavior for ${summary.task_id}
         return True
`,
    feature_test_code: `import click


def test_feature_behavior():
    assert hasattr(click, "Command")
`,
    fail_to_pass: [`${featureTestName}::test_feature_behavior`],
    pass_to_pass: ['tests/test_basic.py::test_basic_functionality'],
    validations: mockValidationsBase.slice(0, 4).map((v) => ({
      ...v,
      task_id: summary.task_id,
    })),
    package_path: `artifacts/tasks/${summary.task_id}`,
  }
}
