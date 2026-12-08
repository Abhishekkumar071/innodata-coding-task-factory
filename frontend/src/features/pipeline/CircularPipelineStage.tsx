import { useState } from 'react'
import radialCoreImg from '../../assets/3d/radial-pipeline-core-3d.jpg'
import { CheckIcon, ClockIcon, XMarkIcon } from '../../components/Icons'
import { formatDurationSeconds } from '../../utils/taskHelpers'
import {
  ORBIT_STAGES,
  type OrbitStageDefinition,
  type OrbitStageSlug,
} from './orbitStages'

interface CircularPipelineStageProps {
  runKey?: string
  hubCompletedLabel?: string
  visibleStages: OrbitStageDefinition[]
  completedStages: OrbitStageSlug[]
  activeStages: OrbitStageSlug[]
  failedStages: OrbitStageSlug[]
  stageNotes: Partial<Record<OrbitStageSlug, string>>
  isRunning: boolean
  isCompleted: boolean
  hasError: boolean
  progressPercent: number
  elapsedSeconds: number
  latestMessage: string
  baselinePassToPass: number | null
  runHarbor: boolean
}

export default function CircularPipelineStage({
  runKey,
  hubCompletedLabel,
  visibleStages,
  completedStages,
  activeStages,
  failedStages,
  stageNotes,
  isRunning,
  isCompleted,
  hasError,
  progressPercent,
  elapsedSeconds,
  latestMessage,
  baselinePassToPass,
  runHarbor,
}: CircularPipelineStageProps) {
  const selectionScope = `${runKey ?? ''}:${isCompleted ? '1' : '0'}`
  const [manualSelection, setManualSelection] = useState<{
    scope: string
    slug: OrbitStageSlug
  } | null>(null)
  const manualInspectedSlug =
    manualSelection?.scope === selectionScope ? manualSelection.slug : null
  const setManualInspectedSlug = (slug: OrbitStageSlug | null) =>
    setManualSelection(slug ? { scope: selectionScope, slug } : null)

  const currentLiveSlug =
    activeStages[activeStages.length - 1] ??
    completedStages[completedStages.length - 1] ??
    visibleStages[0]?.slug ??
    'analyze'

  const inspectedSlug = manualInspectedSlug ?? currentLiveSlug
  const inspectedStage =
    ORBIT_STAGES.find((s) => s.slug === inspectedSlug) ?? ORBIT_STAGES[0]

  const totalCount = ORBIT_STAGES.length
  const radius = 194
  const circumference = 2 * Math.PI * 144
  const clampedPct = Math.max(0, Math.min(100, progressPercent))
  const dashOffset = circumference - (clampedPct / 100) * circumference

  const getStageState = (slug: OrbitStageSlug) => {
    const enabled = runHarbor || (slug !== 'harbor_nop' && slug !== 'harbor_oracle')
    if (!enabled) return 'skipped' as const
    if (failedStages.includes(slug)) return 'failed' as const
    if (completedStages.includes(slug)) return 'done' as const
    if (isRunning && activeStages.includes(slug)) return 'active' as const
    return 'waiting' as const
  }

  const inspectedState = getStageState(inspectedStage.slug)
  const inspectedNote = stageNotes[inspectedStage.slug]

  const activeLabels = activeStages
    .map((slug) => ORBIT_STAGES.find((s) => s.slug === slug)?.shortLabel)
    .filter((label): label is string => Boolean(label))

  const hubHeadline = isCompleted
    ? hubCompletedLabel || 'Verified Ready'
    : hasError && !isRunning
      ? 'Run Halted'
      : isRunning
        ? activeLabels.join(' · ') || 'Running...'
        : 'Ready to Launch'

  const ringStrokeColor =
    hasError && !isRunning
      ? '#B91C1C'
      : isCompleted
        ? '#15803D'
        : isRunning
          ? '#0F766E'
          : '#0F766E'

  return (
    <div className="stage-well rounded-3xl border border-border p-4 sm:p-6">
      <div className="grid items-center gap-6 lg:grid-cols-[minmax(0,1.08fr)_minmax(290px,0.92fr)]">
        {/* Left: 360-degree Orbital Circle (Desktop/Tablet) + Compact Ring (Mobile) */}
        <div>
          {/* Desktop / Tablet interactive circle */}
          <div className="relative mx-auto hidden aspect-square w-full max-w-[500px] md:block">
            <svg
              viewBox="0 0 500 500"
              className="h-full w-full select-none"
              aria-hidden="true"
            >
              {/* Soft outer halo */}
              <circle
                cx="250"
                cy="250"
                r={radius}
                fill="none"
                stroke="#E4E1DA"
                strokeWidth="1.5"
                strokeDasharray="6 6"
              />

              {/* Radial spokes to all 8 stations */}
              {ORBIT_STAGES.map((stage, index) => {
                const angle = (index / totalCount) * 2 * Math.PI - Math.PI / 2
                const x2 = 250 + radius * Math.cos(angle)
                const y2 = 250 + radius * Math.sin(angle)
                const st = getStageState(stage.slug)
                const spokeColor =
                  st === 'done'
                    ? '#15803D'
                    : st === 'active'
                      ? '#1D4ED8'
                      : st === 'failed'
                        ? '#B91C1C'
                        : '#D6D2C9'

                return (
                  <line
                    key={stage.slug}
                    x1="250"
                    y1="250"
                    x2={x2}
                    y2={y2}
                    stroke={spokeColor}
                    strokeWidth={st === 'active' ? 2.5 : 1.5}
                    strokeDasharray={st === 'waiting' || st === 'skipped' ? '4 5' : undefined}
                    opacity={st === 'skipped' ? 0.35 : 0.85}
                  />
                )
              })}

              {/* Main circular progress track */}
              <circle
                cx="250"
                cy="250"
                r="144"
                fill="none"
                stroke="#E7E4DC"
                strokeWidth="12"
              />
              <circle
                cx="250"
                cy="250"
                r="144"
                fill="none"
                stroke={ringStrokeColor}
                strokeWidth="12"
                strokeLinecap="round"
                strokeDasharray={circumference}
                strokeDashoffset={dashOffset}
                transform="rotate(-90 250 250)"
                style={{ transition: 'stroke-dashoffset 500ms cubic-bezier(0.22, 1, 0.36, 1)' }}
              />
            </svg>

            {/* Center 3D Radial Core Hub */}
            <div className="pointer-events-none absolute left-1/2 top-1/2 flex h-[214px] w-[214px] -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-4 border-white bg-surface shadow-[0_18px_40px_-14px_rgba(15,118,110,0.35)]">
              <img
                src={radialCoreImg}
                alt="3D pipeline turbine core"
                className={`h-full w-full rounded-full object-cover ${
                  isRunning ? 'animate-spin-slow' : ''
                }`}
              />
              <div className="absolute inset-4 flex flex-col items-center justify-center rounded-full bg-slate-950/76 px-3 text-center text-white backdrop-blur-[2px]">
                <span className="text-[13px] font-semibold tracking-wide text-teal-200">
                  {isCompleted
                    ? 'COMPLETE'
                    : hasError && !isRunning
                      ? 'ATTENTION'
                      : isRunning
                        ? 'LIVE STAGE'
                        : 'PIPELINE'}
                </span>
                <span className="mt-0.5 font-mono text-3xl font-bold leading-none">
                  {clampedPct}%
                </span>
                <span className="mt-1.5 line-clamp-1 text-xs font-medium text-white/95">
                  {hubHeadline}
                </span>
                {elapsedSeconds > 0 && (
                  <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-white/15 px-2.5 py-0.5 font-mono text-xs text-teal-100">
                    <ClockIcon className="h-3.5 w-3.5" />
                    {formatDurationSeconds(elapsedSeconds)}
                  </span>
                )}
              </div>
            </div>

            {/* 8 Interactive Nodes positioned cleanly around 360 deg */}
            {ORBIT_STAGES.map((stage, index) => {
              const angle = (index / totalCount) * 2 * Math.PI - Math.PI / 2
              const radiusPct = 39.2
              const leftPct = 50 + radiusPct * Math.cos(angle)
              const topPct = 50 + radiusPct * Math.sin(angle)

              const state = getStageState(stage.slug)
              const isSelected = inspectedStage.slug === stage.slug

              return (
                <button
                  key={stage.slug}
                  type="button"
                  onClick={() => setManualInspectedSlug(stage.slug)}
                  aria-pressed={isSelected}
                  style={{ left: `${leftPct}%`, top: `${topPct}%` }}
                  className={`group absolute -translate-x-1/2 -translate-y-1/2 rounded-2xl border px-2.5 py-2 text-left shadow-sm transition-all duration-150 focus-visible:z-20 ${
                    state === 'active' ? 'z-20 animate-orbit-pulse' : 'z-10'
                  } ${
                    isSelected
                      ? 'scale-105 ring-2 ring-brand ring-offset-2 ring-offset-[#F7F6F3]'
                      : 'hover:scale-105'
                  } ${
                    state === 'done'
                      ? 'border-success/35 bg-white text-text shadow-md'
                      : state === 'active'
                        ? 'border-running bg-running-soft text-running shadow-md'
                        : state === 'failed'
                          ? 'border-error bg-error-soft text-error shadow-md'
                          : state === 'skipped'
                            ? 'border-border/60 bg-surface-muted/75 text-text-muted opacity-55'
                            : 'border-border bg-white/95 text-text'
                  }`}
                >
                  <div className="flex items-center gap-2 whitespace-nowrap">
                    <span
                      className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                        state === 'done'
                          ? 'bg-success text-white'
                          : state === 'active'
                            ? 'bg-running text-white'
                            : state === 'failed'
                              ? 'bg-error text-white'
                              : 'bg-surface-muted text-text-muted'
                      }`}
                    >
                      {state === 'done' ? (
                        <CheckIcon className="h-4 w-4" />
                      ) : state === 'failed' ? (
                        <XMarkIcon className="h-4 w-4" />
                      ) : state === 'active' ? (
                        <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white/30 border-t-white" />
                      ) : (
                        stage.stepNumber
                      )}
                    </span>
                    <span className="text-[13px] font-semibold leading-tight">
                      {stage.shortLabel}
                    </span>
                  </div>
                </button>
              )
            })}
          </div>

          {/* Mobile Compact Hub + Radial List */}
          <div className="space-y-4 md:hidden">
            <div className="flex items-center gap-4 rounded-2xl border border-border bg-white p-4">
              <div className="relative h-20 w-20 shrink-0 overflow-hidden rounded-full border-2 border-brand">
                <img
                  src={radialCoreImg}
                  alt="Pipeline progress hub"
                  className={`h-full w-full object-cover ${isRunning ? 'animate-spin-slow' : ''}`}
                />
                <span className="absolute inset-0 flex items-center justify-center bg-slate-950/65 font-mono text-base font-bold text-white">
                  {clampedPct}%
                </span>
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold text-text">{hubHeadline}</p>
                <p className="mt-1 text-[13px] text-text-muted">
                  {completedStages.length} of {visibleStages.length} steps complete
                </p>
                {elapsedSeconds > 0 && (
                  <p className="mt-1 font-mono text-[13px] text-brand">
                    Elapsed {formatDurationSeconds(elapsedSeconds)}
                  </p>
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              {ORBIT_STAGES.map((stage) => {
                const state = getStageState(stage.slug)
                const isSelected = inspectedStage.slug === stage.slug
                return (
                  <button
                    key={stage.slug}
                    type="button"
                    onClick={() => setManualInspectedSlug(stage.slug)}
                    className={`flex items-center gap-2 rounded-xl border p-3 text-left ${
                      isSelected ? 'border-brand bg-brand-soft/60' : 'border-border bg-white'
                    }`}
                  >
                    <span className="font-mono text-[13px] font-bold text-brand">
                      {stage.stepNumber}
                    </span>
                    <span className="truncate text-[13px] font-semibold text-text">
                      {stage.shortLabel}
                    </span>
                    <span className="ml-auto text-[13px]">
                      {state === 'done'
                        ? '✓'
                        : state === 'active'
                          ? '●'
                          : state === 'failed'
                            ? '✗'
                            : ''}
                    </span>
                  </button>
                )
              })}
            </div>
          </div>
        </div>

        {/* Right: Selected Circle Stage Detail Deck */}
        <div className="surface-3d flex flex-col justify-between rounded-2xl p-5">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-2 rounded-full bg-brand-soft px-3 py-1 text-[13px] font-semibold text-brand">
                Step {inspectedStage.stepNumber} of 08
              </span>

              <span
                className={`rounded-full px-3 py-1 text-[13px] font-semibold ${
                  inspectedState === 'done'
                    ? 'bg-success-soft text-success'
                    : inspectedState === 'active'
                      ? 'bg-running-soft text-running'
                      : inspectedState === 'failed'
                        ? 'bg-error-soft text-error'
                        : inspectedState === 'skipped'
                          ? 'bg-neutral-soft text-neutral'
                          : 'bg-surface-muted text-text-muted'
                }`}
              >
                {inspectedState === 'done'
                  ? 'Completed'
                  : inspectedState === 'active'
                    ? 'In progress'
                    : inspectedState === 'failed'
                      ? 'Needs attention'
                      : inspectedState === 'skipped'
                        ? 'Skipped'
                        : 'Waiting'}
              </span>
            </div>

            {/* 3D Visual Card */}
            <div className="mt-4 overflow-hidden rounded-2xl border border-border bg-surface-muted">
              <div className="grid items-center gap-4 p-4 sm:grid-cols-[112px_minmax(0,1fr)]">
                <img
                  src={inspectedStage.visual}
                  alt={inspectedStage.visualAlt}
                  className="h-28 w-28 rounded-xl border border-border object-cover shadow-sm"
                />
                <div className="min-w-0">
                  <h3 className="text-lg font-bold text-text">
                    {inspectedStage.title}
                  </h3>
                  <p className="mt-1 font-mono text-[13px] text-brand">
                    {inspectedStage.technicalTag}
                  </p>
                  <p className="mt-2 text-[14px] leading-relaxed text-text-muted">
                    {inspectedStage.description}
                  </p>
                </div>
              </div>
            </div>

            {/* Stage Telemetry / Latest Message */}
            <div className="mt-4 space-y-2.5">
              {inspectedStage.slug === 'baseline' && baselinePassToPass !== null && (
                <div className="rounded-xl border border-success/25 bg-success-soft p-3 text-[14px] text-success">
                  Verified{' '}
                  <strong className="font-mono">{baselinePassToPass.toLocaleString()}</strong>{' '}
                  stable click regression tests (`pass_to_pass`).
                </div>
              )}

              {inspectedNote ? (
                <div className="rounded-xl border border-border bg-surface-muted p-3">
                  <p className="text-[13px] font-semibold text-text-muted">
                    Stage telemetry
                  </p>
                  <p className="mt-1 break-words text-[14px] text-text">
                    {inspectedNote}
                  </p>
                </div>
              ) : latestMessage && isRunning && inspectedState === 'active' ? (
                <div className="rounded-xl border border-running/20 bg-running-soft p-3">
                  <p className="text-[13px] font-semibold text-running">
                    Live activity
                  </p>
                  <p className="mt-1 break-words text-[14px] text-text">
                    {latestMessage}
                  </p>
                </div>
              ) : (
                <p className="rounded-xl border border-border bg-surface-muted p-3 text-[13px] text-text-muted">
                  Click any of the 8 stages around the orbital ring to inspect how that stage builds and verifies tasks.
                </p>
              )}
            </div>
          </div>

          {/* Step-around quick navigation */}
          <div className="mt-5 flex items-center justify-between gap-2 border-t border-border pt-4">
            <button
              type="button"
              onClick={() => {
                const idx = ORBIT_STAGES.findIndex((s) => s.slug === inspectedStage.slug)
                const prev = ORBIT_STAGES[(idx - 1 + totalCount) % totalCount]
                setManualInspectedSlug(prev.slug)
              }}
              className="rounded-xl border border-border bg-white px-3.5 py-2 text-[13px] font-semibold text-text transition hover:border-brand/40 hover:bg-brand-soft"
            >
              ← Prev step
            </button>

            {manualInspectedSlug && isRunning && (
              <button
                type="button"
                onClick={() => setManualInspectedSlug(null)}
                className="text-[13px] font-semibold text-brand hover:underline"
              >
                Follow active step
              </button>
            )}

            <button
              type="button"
              onClick={() => {
                const idx = ORBIT_STAGES.findIndex((s) => s.slug === inspectedStage.slug)
                const next = ORBIT_STAGES[(idx + 1) % totalCount]
                setManualInspectedSlug(next.slug)
              }}
              className="rounded-xl border border-border bg-white px-3.5 py-2 text-[13px] font-semibold text-text transition hover:border-brand/40 hover:bg-brand-soft"
            >
              Next step →
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
