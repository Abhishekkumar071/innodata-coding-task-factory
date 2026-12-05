import coderLaptopImg from '../../assets/3d/coder-at-laptop-3d.jpg'
import dockerCubeImg from '../../assets/3d/docker-sandbox-cube-3d.jpg'
import harborTrophyImg from '../../assets/3d/harbor-verified-trophy-3d.jpg'
import teamReviewImg from '../../assets/3d/engineer-team-review-3d.jpg'

export type OrbitStageSlug =
  | 'analyze'
  | 'baseline'
  | 'ideate'
  | 'synthesize'
  | 'precheck'
  | 'package'
  | 'harbor_nop'
  | 'harbor_oracle'

export interface OrbitStageDefinition {
  slug: OrbitStageSlug
  stepNumber: string
  shortLabel: string
  title: string
  technicalTag: string
  description: string
  visual: string
  visualAlt: string
}

export const ORBIT_STAGES: OrbitStageDefinition[] = [
  {
    slug: 'analyze',
    stepNumber: '01',
    shortLabel: 'Analyze',
    title: 'Analyze repository',
    technicalTag: 'repo_analyzer',
    description:
      'Clones pinned pallets/click commit, indexes Python AST symbols, and loads upstream CHANGELOG guardrails.',
    visual: coderLaptopImg,
    visualAlt: '3D developer indexing click repository AST',
  },
  {
    slug: 'baseline',
    stepNumber: '02',
    shortLabel: 'Baseline',
    title: 'Check clean baseline',
    technicalTag: 'collect_baseline (3x)',
    description:
      'Runs the existing click pytest suite 3 times inside offline Docker to verify 100% stable pass_to_pass tests.',
    visual: dockerCubeImg,
    visualAlt: '3D isolated Docker cube running baseline suite',
  },
  {
    slug: 'ideate',
    stepNumber: '03',
    shortLabel: 'Ideate',
    title: 'Generate feature ideas',
    technicalTag: 'variation_engine',
    description:
      'Proposes distinct new-feature blueprints across selected axes and rejects bug-fixes, overlaps, or upstream repeats.',
    visual: coderLaptopImg,
    visualAlt: '3D engineer ideating novel feature blueprints',
  },
  {
    slug: 'synthesize',
    stepNumber: '04',
    shortLabel: 'Synthesize',
    title: 'Create task code & spec',
    technicalTag: 'synthesizer + AST',
    description:
      'Writes clean instruction.md specs, isolated feature tests, and source diffs restricted to src/click/**.',
    visual: teamReviewImg,
    visualAlt: '3D engineers reviewing generated solution patch and tests',
  },
  {
    slug: 'precheck',
    stepNumber: '05',
    shortLabel: 'Sandbox',
    title: 'Stage 1 fast sandbox check',
    technicalTag: 'docker --network none',
    description:
      'Runs base fail + oracle pass verification in a locked container with up to 3 automated self-repair iterations.',
    visual: dockerCubeImg,
    visualAlt: '3D locked sandbox cube verifying candidate task',
  },
  {
    slug: 'package',
    stepNumber: '06',
    shortLabel: 'Package',
    title: 'Write Harbor package',
    technicalTag: 'harbor_writer',
    description:
      'Renders LF-normalized Harbor 0.25.x bundle templates and verifies zero instruction/Dockerfile leakage.',
    visual: teamReviewImg,
    visualAlt: '3D package assembly and verification checks',
  },
  {
    slug: 'harbor_nop',
    stepNumber: '07',
    shortLabel: 'Harbor NOP',
    title: 'Harbor baseline verification',
    technicalTag: 'harbor run -a nop (0.0)',
    description:
      'Executes official Harbor runner on unchanged repo to prove every new test fails while existing tests pass.',
    visual: harborTrophyImg,
    visualAlt: '3D Harbor verification shield checking baseline fail',
  },
  {
    slug: 'harbor_oracle',
    stepNumber: '08',
    shortLabel: 'Oracle 1.0',
    title: 'Harbor reference verification',
    technicalTag: 'harbor run -a oracle (1.0)',
    description:
      'Executes official Harbor runner with solution.patch applied to prove all new and existing tests score 1.0.',
    visual: harborTrophyImg,
    visualAlt: '3D Harbor emerald verification badge scoring 1.0',
  },
]
