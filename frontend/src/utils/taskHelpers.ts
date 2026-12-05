import type {
  TaskAxis,
  TaskDifficulty,
  TaskStatus,
  ValidationMode,
} from '../types/api'

export interface AxisMeta {
  slug: TaskAxis
  label: string
  shortLabel: string
  color: string
  bgSoft: string
  borderSoft: string
  description: string
  example: string
}

export const AXIS_LIST: AxisMeta[] = [
  {
    slug: 'parameter-validation',
    label: 'Parameters & Types',
    shortLabel: 'Parameters',
    color: '#2563EB',
    bgSoft: 'rgba(37, 99, 235, 0.10)',
    borderSoft: 'rgba(37, 99, 235, 0.28)',
    description: 'ParamType conversion, range bounds, option parsing, callbacks.',
    example: 'IntRange step validation or custom type coercion',
  },
  {
    slug: 'command-routing',
    label: 'Commands & Routing',
    shortLabel: 'Routing',
    color: '#7C3AED',
    bgSoft: 'rgba(124, 58, 237, 0.10)',
    borderSoft: 'rgba(124, 58, 237, 0.28)',
    description: 'Group dispatch, subcommand resolution, decorators, aliases.',
    example: 'Command group prefix matching or fallback behavior',
  },
  {
    slug: 'formatting-termui',
    label: 'Help & Terminal Output',
    shortLabel: 'TermUI',
    color: '#DB2777',
    bgSoft: 'rgba(219, 39, 119, 0.10)',
    borderSoft: 'rgba(219, 39, 119, 0.28)',
    description: 'HelpFormatter layout, prompts, styling, tables, ANSI output.',
    example: 'Custom help section ordering or wrap width controls',
  },
  {
    slug: 'context-envvar',
    label: 'Context & Env Vars',
    shortLabel: 'Context',
    color: '#D97706',
    bgSoft: 'rgba(217, 119, 6, 0.11)',
    borderSoft: 'rgba(217, 119, 6, 0.30)',
    description: 'Context lifecycle, default_map, auto_envvar_prefix, obj.',
    example: 'Scoped context cleanup or layered envvar prefixes',
  },
  {
    slug: 'testing-completion',
    label: 'Testing & Completion',
    shortLabel: 'Completion',
    color: '#059669',
    bgSoft: 'rgba(5, 150, 105, 0.10)',
    borderSoft: 'rgba(5, 150, 105, 0.28)',
    description: 'CliRunner invocation, isolation helpers, bash/zsh/fish completion.',
    example: 'CliRunner env isolation or completion candidate filtering',
  },
]

export const AXIS_META_BY_SLUG: Record<TaskAxis, AxisMeta> = {
  'parameter-validation': AXIS_LIST[0],
  'command-routing': AXIS_LIST[1],
  'formatting-termui': AXIS_LIST[2],
  'context-envvar': AXIS_LIST[3],
  'testing-completion': AXIS_LIST[4],
}

export function getAxisMeta(axis: string | null | undefined): AxisMeta {
  if (axis && axis in AXIS_META_BY_SLUG) {
    return AXIS_META_BY_SLUG[axis as TaskAxis]
  }

  return AXIS_LIST[0]
}

export type StatusTone = 'success' | 'error' | 'warning' | 'running' | 'neutral'

export function formatTaskStatus(status: TaskStatus | string): string {
  const labels: Record<string, string> = {
    proposed: 'Planned',
    synthesized: 'Written',
    precheck_passed: 'Passed sandbox check',
    precheck_failed: "Couldn't pass sandbox check",
    packaged: 'Packaged, awaiting Harbor',
    harbor_passed: 'Verified',
    harbor_failed: 'Failed Harbor check',
    rejected: 'Rejected',
  }

  return labels[status] ?? status.replaceAll('_', ' ')
}

export function getTaskStatusTone(status: TaskStatus | string): StatusTone {
  switch (status) {
    case 'harbor_passed':
      return 'success'
    case 'precheck_passed':
    case 'packaged':
    case 'synthesized':
      return 'running'
    case 'precheck_failed':
    case 'harbor_failed':
    case 'rejected':
      return 'error'
    default:
      return 'neutral'
  }
}

export function getToneClasses(tone: StatusTone): string {
  switch (tone) {
    case 'success':
      return 'bg-success-soft text-success border border-success/20'
    case 'error':
      return 'bg-error-soft text-error border border-error/20'
    case 'warning':
      return 'bg-warning-soft text-warning border border-warning/20'
    case 'running':
      return 'bg-running-soft text-running border border-running/20'
    default:
      return 'bg-neutral-soft text-neutral border border-border'
  }
}

export function formatDifficultyLabel(difficulty: TaskDifficulty | string): string {
  return difficulty.charAt(0).toUpperCase() + difficulty.slice(1)
}

export function getDifficultyTone(difficulty: TaskDifficulty | string): string {
  switch (difficulty) {
    case 'easy':
      return 'bg-success-soft text-success'
    case 'medium':
      return 'bg-warning-soft text-warning'
    case 'hard':
      return 'bg-error-soft text-error'
    default:
      return 'bg-surface-muted text-text-muted'
  }
}

export function formatValidationMode(mode: ValidationMode): string {
  switch (mode) {
    case 'stage1_base':
      return 'Sandbox Base'
    case 'stage1_oracle':
      return 'Sandbox Oracle'
    case 'harbor_nop':
      return 'Harbor Baseline (NOP)'
    case 'harbor_oracle':
      return 'Harbor Reference (Oracle)'
    case 'mutant':
      return 'Injected Bug (Mutant)'
  }
}

export function formatDurationSeconds(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds))
  const hrs = Math.floor(safe / 3600)
  const mins = Math.floor((safe % 3600) / 60)
  const secs = safe % 60
  if (hrs > 0) {
    return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  }
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return 'Just now'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return 'Unknown'
  const diffSec = Math.round((Date.now() - date.getTime()) / 1000)
  if (diffSec < 10) return 'just now'
  if (diffSec < 60) return `${diffSec}s ago`
  const diffMin = Math.round(diffSec / 60)
  if (diffMin < 60) return `${diffMin}m ago`
  const diffHr = Math.round(diffMin / 60)
  if (diffHr < 24) return `${diffHr}h ago`
  const diffDay = Math.round(diffHr / 24)
  return `${diffDay}d ago`
}

export interface ParsedFileDiff {
  filePath: string
  oldValue: string
  newValue: string
  additions: number
  deletions: number
  parseable: boolean
}

export function parseMultiFilePatch(patch: string): ParsedFileDiff[] {
  if (!patch.trim()) return []

  const normalized = patch.replaceAll('\r\n', '\n')
  const sections = normalized.split(/(?=^diff --git )/m).filter((s) => s.trim())

  const results: ParsedFileDiff[] = []

  for (const section of sections) {
    const lines = section.split('\n')
    if (lines[lines.length - 1] === '') lines.pop()

    const headerLine = lines.find((line) => line.startsWith('diff --git '))
    let filePath = 'solution.patch'
    if (headerLine) {
      const match = /^diff --git a\/(.+?) b\/(.+)$/.exec(headerLine)
      if (match) {
        filePath = match[2]
      }
    }

    const oldLines: string[] = []
    const newLines: string[] = []
    let additions = 0
    let deletions = 0
    let insideHunk = false
    let hasHunk = false
    let hunkIndex = 0
    let parseFailed = false

    for (const line of lines) {
      if (
        line.startsWith('diff --git ') ||
        line.startsWith('index ') ||
        line.startsWith('--- ') ||
        line.startsWith('+++ ') ||
        line.startsWith('new file mode ') ||
        line.startsWith('deleted file mode ')
      ) {
        continue
      }

      if (line.startsWith('@@')) {
        if (hasHunk) {
          oldLines.push(`... (hunk ${hunkIndex + 1}) ...`)
          newLines.push(`... (hunk ${hunkIndex + 1}) ...`)
        }
        insideHunk = true
        hasHunk = true
        hunkIndex += 1
        continue
      }

      if (!insideHunk) continue
      if (line.startsWith('\\ No newline')) continue

      if (line.startsWith('+')) {
        newLines.push(line.slice(1))
        additions += 1
      } else if (line.startsWith('-')) {
        oldLines.push(line.slice(1))
        deletions += 1
      } else if (line.startsWith(' ')) {
        const text = line.slice(1)
        oldLines.push(text)
        newLines.push(text)
      } else if (line === '') {
        oldLines.push('')
        newLines.push('')
      } else {
        parseFailed = true
        break
      }
    }

    results.push({
      filePath,
      oldValue: oldLines.join('\n'),
      newValue: newLines.join('\n'),
      additions,
      deletions,
      parseable: hasHunk && !parseFailed && (additions > 0 || deletions > 0),
    })
  }

  return results
}

export function formatReadableTestName(nodeId: string): string {
  const fnPart = nodeId.includes('::')
    ? nodeId.slice(nodeId.lastIndexOf('::') + 2)
    : nodeId
  const stripped = fnPart.replace(/^test_/, '').replace(/\[.*\]$/, '')
  const words = stripped.split('_').filter(Boolean)
  if (words.length === 0) return fnPart
  const sentence = words.join(' ')
  return sentence.charAt(0).toUpperCase() + sentence.slice(1)
}

export function extractInstructionSummary(instructionMd: string): string {
  if (!instructionMd.trim()) return ''
  const lines = instructionMd.replaceAll('\r\n', '\n').split('\n')
  const paragraphLines: string[] = []
  let insideFence = false

  for (const raw of lines) {
    const line = raw.trim()
    if (line.startsWith('```')) {
      insideFence = !insideFence
      continue
    }
    if (insideFence) continue
    if (line.startsWith('#')) continue
    if (!line) {
      if (paragraphLines.length > 0) break
      continue
    }
    paragraphLines.push(line)
  }

  return paragraphLines.join(' ')
}

export function extractFeatureTestFilename(failToPass: string[]): string {
  const first = failToPass[0]
  if (!first) return 'tests/test_feature_task.py'
  const filePart = first.split('::')[0]
  return filePart || 'tests/test_feature_task.py'
}

export interface PackageFileEntry {
  path: string
  role: string
}

export function buildHarborPackageTree(failToPass: string[]): PackageFileEntry[] {
  const featureTest = extractFeatureTestFilename(failToPass)
  return [
    { path: 'task.toml', role: 'Harbor metadata, timeouts & pinned commit' },
    { path: 'instruction.md', role: 'Clean feature specification (zero test/diff leaks)' },
    { path: 'environment/Dockerfile', role: 'Shallow-depth pinned click container template' },
    { path: 'solution/solve.sh', role: 'Oracle execution script (LF line endings)' },
    { path: 'solution/solution.patch', role: 'Reference diff restricted to src/click/**' },
    { path: 'tests/test.sh', role: 'Fixed verifier runner writing /logs/verifier/reward.txt' },
    { path: 'tests/fail_to_pass.json', role: 'Node IDs that fail on base and pass after fix' },
    { path: 'tests/pass_to_pass.json', role: 'Stable upstream regression node IDs' },
    { path: featureTest, role: 'Isolated feature test module' },
    { path: 'tests/verifier/reward_plugin.py', role: 'Stdlib-only pytest node result collector' },
    { path: 'tests/verifier/compute_reward.py', role: 'Exact reward calculator (0.0 / 1.0)' },
  ]
}

export interface GlossaryEntry {
  term: string
  uiLabel: string
  explanation: string
}

export const GLOSSARY_ENTRIES: GlossaryEntry[] = [
  {
    term: 'Harbor NOP run',
    uiLabel: 'Baseline check (reward 0.0)',
    explanation:
      'Runs all tests inside Docker on the untouched click repo without applying any solution. Every new feature test must fail and all existing click tests must keep passing.',
  },
  {
    term: 'Harbor Oracle run',
    uiLabel: 'Reference check (reward 1.0)',
    explanation:
      'Applies the generated reference patch inside Docker and re-runs every new and existing test. Required score is 1.0.',
  },
  {
    term: 'fail_to_pass',
    uiLabel: 'New feature tests',
    explanation:
      'Test node IDs written specifically for the requested feature. Collected via pytest --collect-only inside the sandbox.',
  },
  {
    term: 'pass_to_pass',
    uiLabel: 'Existing regression suite',
    explanation:
      'Stable existing click tests measured across repeated clean baseline runs to guarantee zero regressions.',
  },
  {
    term: 'Stage 1 Precheck',
    uiLabel: 'Local Docker sandbox check',
    explanation:
      'Fast offline (--network none) Docker validation loop where the synthesizer can repair broken imports, diffs, or assertions before packaging.',
  },
  {
    term: 'Mutation testing',
    uiLabel: 'Injected bug check',
    explanation:
      'Introduces small deliberate AST mutations into added solution lines; strong feature tests should catch (kill) those mutants.',
  },
  {
    term: 'Axis',
    uiLabel: 'Click area',
    explanation:
      'One of 5 functional domains in pallets/click so generated tasks differ substantially in behavior rather than rewording.',
  },
]
