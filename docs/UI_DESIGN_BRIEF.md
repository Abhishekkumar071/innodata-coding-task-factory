# Control Room UI — Design Brief (v1.1, 1 Dec 2026 — verified against backend & SSE contracts)

**For:** Subhasree (frontend) and her AI coding agent · **From:** Abhishek · **Scope:** `frontend/` only
**Goal:** make the Control Room feel *human, clear and interactive* — like a product a judge enjoys using in the demo video — not a generic dark "AI dashboard".

> **Agent instructions:** Follow this brief section by section. Do **not** change the backend API contract (`docs/IMPLEMENTATION.md` §5) or field names. Keep `VITE_USE_MOCKS=1` working. Only the dependencies listed in §9 are approved. Work in priority order (§10) and check every item in §11 before opening the PR.

---

## 1. What is wrong today (from the current screenshots)

| # | Problem | Why it hurts |
| :-: | :--- | :--- |
| 1 | Very dark navy everywhere, glowing gradients, tiny grey text (10–11 px), UPPERCASE tracking labels | Looks auto-generated; hard to read in a screen recording |
| 2 | Header shows a meaningless **"API INTEGRATION"** badge and a **"CT"** avatar | Noise; tells the user nothing |
| 3 | "Backend Integration" / "Backend Data" info boxes on every page | Developer notes, not product copy |
| 4 | **Base Commit SHA is empty** — the user must paste a 40-char hash | Every run starts with friction; easy to get wrong |
| 5 | Variations is an 11-column table with horizontal scroll; every cell says "Pending" | Overwhelming; hides the important result |
| 6 | Status "Precheck Failed" with no reason or next step | User cannot act on it |
| 7 | Task Inspector opens empty ("No Task Selected") | Dead end; forces navigation |
| 8 | 8 pipeline stages all saying "Waiting", no time estimate | Feels frozen during a 10-minute run |
| 9 | Jargon everywhere: NOP, Oracle, fail_to_pass, precheck | Judges and new users don't know these terms |

---

## 2. Design principles ("humanized")

1. **Speak like a person.** Plain sentences that say what is happening and why: *"Reading pallets/click and mapping its code…"* instead of `analyze`.
2. **Always show progress and time.** Elapsed timer, "task 2 of 5", rough ETA. Nothing should look frozen.
3. **Every failure has a reason and a next step.** "Couldn't validate in the sandbox — the new tests passed before the feature existed. Try regenerating."
4. **No dead ends.** Empty states explain what to do and offer the button to do it.
5. **Explain jargon on hover.** Keep technical terms for credibility, but every one has a tooltip (glossary in §8).
6. **Calm, light, readable.** Light theme by default (dark mode optional), generous spacing, 15–16 px body text, real contrast.
7. **Celebrate success quietly.** A green check animation and "5 of 5 tasks verified 🎉" — no confetti storms.

---

## 3. Brand: name, logo, banner

**Product name:** **Task Factory** — small subtitle *"by Team Innodata · Track 1"*.
**Tagline:** *Verified coding tasks, generated from real code.*

**Logo concept:** code brackets `< >` with a check mark between them = "code, verified". Use this SVG as the starting logo (or replace with a designed one later — keep the idea):

```svg
<svg width="40" height="40" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" aria-label="Task Factory">
  <rect width="64" height="64" rx="16" fill="#0F766E"/>
  <path d="M22 20 L13 32 L22 44" stroke="#FFFFFF" stroke-width="4.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M42 20 L51 32 L42 44" stroke="#FFFFFF" stroke-width="4.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M25 33 L30 38.5 L39.5 27" stroke="#F59E0B" stroke-width="5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
```

- Save as `frontend/src/assets/logo.svg`, also use it as `favicon.svg`. Remove the default Vite/React logos and `hero.png`.
- **Banner (Generate page only):** a soft card at the top — left: headline *"Turn pallets/click into verified coding tasks"* + one sentence; right: a small CSS illustration of 5 overlapping task cards, each with its axis colour stripe (§4.3). No stock images, no gradients-on-black.

---

## 4. Colour system (design tokens)

Put these in `src/index.css` as CSS variables and map them in Tailwind (`@theme`). Never hard-code hex values inside components.

### 4.1 Light theme (default)

| Token | Hex | Use |
| :--- | :--- | :--- |
| `--bg` | `#F7F6F3` | Page background (warm paper, not pure white) |
| `--surface` | `#FFFFFF` | Cards, panels |
| `--surface-muted` | `#F1EFEA` | Table headers, code blocks, hover |
| `--border` | `#E4E1DA` | Card borders, dividers |
| `--text` | `#1F2328` | Main text |
| `--text-muted` | `#5B6270` | Secondary text (min 13 px) |
| `--brand` | `#0F766E` | Primary buttons, links, active nav (teal) |
| `--brand-hover` | `#115E59` | Button hover |
| `--brand-soft` | `#E6F4F2` | Selected rows, active nav background |
| `--accent` | `#F59E0B` | Logo check, highlights, "new" badges (use sparingly) |

### 4.2 Status colours (always paired with an icon + word, never colour alone)

| Status | Hex | Soft background |
| :--- | :--- | :--- |
| Success / verified | `#15803D` | `#E8F5EC` |
| Error / failed | `#B91C1C` | `#FCEBEB` |
| Warning / needs attention | `#B45309` | `#FDF3E3` |
| Running / info | `#1D4ED8` | `#E8EEFC` |
| Neutral / planned | `#6B7280` | `#F1F2F4` |

### 4.3 Axis colours (one per variation axis — use everywhere: chips, card stripes, charts)

| Axis slug | Label in UI | Hex | Icon idea |
| :--- | :--- | :--- | :--- |
| `parameter-validation` | Parameters & Types | `#2563EB` | sliders |
| `command-routing` | Commands & Routing | `#7C3AED` | git-branch |
| `formatting-termui` | Help & Terminal Output | `#DB2777` | terminal |
| `context-envvar` | Context & Env Vars | `#D97706` | settings / variable |
| `testing-completion` | Testing & Completion | `#059669` | flask / check-circle |

### 4.4 Dark theme (optional toggle, P2)

`--bg #0F1419`, `--surface #171D24`, `--surface-muted #1E252E`, `--border #2A323C`, `--text #E6E8EB`, `--text-muted #9AA3AE`, `--brand #2DD4BF`. Keep the same status/axis hues.

### 4.5 Typography & spacing

- **Fonts:** Inter (UI) and JetBrains Mono (task IDs, SHAs, code) via Google Fonts.
- **Sizes:** page title 28 px / 600 · section title 18 px / 600 · body 15 px · small 13 px (minimum). No 10–11 px text anywhere.
- Sentence case everywhere (no ALL-CAPS labels except tiny status pills).
- Spacing on an 8 px grid; cards `rounded-2xl`, `p-6`, soft shadow `0 1px 2px rgba(0,0,0,.05)`; max content width 1280 px.

---

## 5. App shell: header, sidebar, footer

```text
┌──────────────────────────────────────────────────────────────────────┐
│ [logo] Task Factory  Generate / Run #12   ● Docker ● Harbor 0.25  ?  │  header: 64px, white
├──────────────┬───────────────────────────────────────────────────────┤
│ ▸ Generate   │                                                       │
│   Tasks  (5) │                 page content                          │
│   Details    │                                                       │
│              │                                                       │
│ ──────────── │                                                       │
│ pallets/click│                                                       │
│ 8.5.1 · cf19…│                                                       │
├──────────────┴───────────────────────────────────────────────────────┤
│ Innodata AI Hackathon 2026 · Track 1 · click 8.5.1 · Harbor 0.25.0   │  footer: 40px, muted
└──────────────────────────────────────────────────────────────────────┘
```

**Header**
- Left: logo + "Task Factory"; breadcrumb (*Generate*, *Tasks*, *Task click-04-…*).
- Centre (only while a run is active): a live pill — *"● Generating · task 2 of 5 · 04:12"*; click → jumps to the Generate page.
- Right: **system health chips** from `GET /api/health` — today it returns only `status`, `docker`, `harbor_version`, `base_commit`, so show **Docker ✓/✗ and Harbor version** now. Add an **LLM model** chip only once the backend adds `llm_provider`/`llm_model` (§9) — never hard-code a model name. Click a chip → small popover with details and a fix hint ("Start Docker Desktop"). A **?** button opens the glossary drawer (§8).
- Remove "API INTEGRATION" and the "CT" avatar.

**Sidebar** (240 px, collapsible to icons; on < 1024 px becomes a top tab bar)
- 3 items with icons and plain names: **Generate** (was Pipeline Runner), **Tasks** (was Variations, show a count badge), **Details** (was Task Inspector).
- Bottom card: *Target repository* — `pallets/click` · `8.5.1` · `cf19179` (copy button) · link "View on GitHub". The SHA comes from `/api/health`; the tag `8.5.1` is a UI constant until the backend exposes `release_tag` (§9).

**Footer:** one muted line — event name, repo + tag, Harbor version, app version, links to GitHub repo and docs. Not sticky.

---

## 6. Page by page

### 6.1 Generate (Pipeline Runner)

**Before a run — a friendly form:**
- Banner (§3) at the top.
- **Repository:** locked chip `pallets/click` with a lock icon and tooltip "Track 1 uses one fixed repository".
- **Commit:** pre-filled from `GET /api/health → base_commit` (fallback constant `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`). Show as *"click 8.5.1 · cf19179"* with copy icon; an **"Edit"** link reveals the raw input (validated: 40 hex chars, inline error message).
- **How many tasks:** slider or stepper 1–15 (default 5) with hint *"≈ 2–4 minutes per task"*.
- **Which areas of click:** 5 selectable **axis cards** (colour stripe + icon + label + one-line description + tiny example). "Select all" link. Show *"5 areas selected — tasks will be spread evenly"*.
- **Verify with Harbor:** toggle with explanation *"Runs every task in Docker twice: once unchanged (must fail) and once with the reference solution (must pass)."*
- **Primary button:** *"Generate 5 tasks"* (label updates live). Disabled state always says why ("Docker is not running").

**During a run — a live, human timeline (replace the 8 static stages):**
- Top: run card — *"Run #12 · started 2 min ago · 04:12 elapsed · about 9 min left"* with an overall progress bar.
- **Shared steps** (once per run): *Reading click's code → Running the existing test suite (N tests) → Inventing feature ideas.* Each with icon, state (waiting / running spinner / done ✓ / failed ✗) and duration. Read **N** from the `baseline` event `"baseline collected"` → `data.pass_to_pass` (a number) — never hard-code 2,434.
- **One swim-lane card per task** (appears after ideation): axis colour stripe, task title, and a horizontal chip row: *Write task → Sandbox check → Package → Baseline (must fail) → Reference (must pass)*. Current chip pulses; failed chip turns red with a one-line reason.
- **Activity feed** (collapsible drawer at the bottom): human-readable messages from SSE events with relative time; a toggle "Show raw log" for the technical text.
- **Auto-attach to an active run:** on page load call `GET /api/runs`; if a run is `queued` or `running` (or `POST /api/runs` answers `409`), attach to that run's SSE timeline instead of showing a blocked form. Refreshing the browser mid-run must never lose the timeline.

**Real SSE event shapes (build the timeline from these; do not guess):**

| `stage` | `message` / `data` | UI meaning |
| :--- | :--- | :--- |
| `run` | `"started"` | run card appears |
| `analyze` | `"preparing click mirror"`, `"repository analyzed"` | step 1 running → done |
| `baseline` | `"running the clean suite 3x…"`, `"baseline collected"` with `data.pass_to_pass` (int), `data.excluded` | step 2; show the test count |
| `ideate` | `"blueprints selected"` with `data.selected` (task IDs) and `data.backups` | **create one swim-lane per `data.selected` ID** |
| `ideate` | `"blueprint rejected by <guard> guard"` (`level: warn`) | small note in the feed |
| `run` | `"using backup blueprints"` with `data.backups` | **add swim-lanes for these backup IDs** |
| `synthesize` | per task (`task_id` set): generation messages **and** Stage 1 attempt messages (both use `stage: "synthesize"`; tell them apart by the message text) | chips *Write task* / *Sandbox check* running |
| `precheck` / `package` | pass/fail summary for the task (`data.status`) | *Sandbox check* / *Package* done or failed |
| `harbor_nop` / `harbor_oracle` | `data.reward`, `data.accepted`, `data.status` | *Baseline* / *Reference* chips |
| any | `level: "error"` with `data.error` / `data.status` | swim-lane turns red with the message |
| `run` | `"completed"` / `"failed"` (terminal) | finish card; **the server then closes the SSE stream — this is normal, not a disconnect** |
- Errors: inline red card with message + suggested action; never only a toast.

**After a run:** a result card — *"4 of 5 tasks verified ✓ · 1 needs attention"* with buttons **View tasks** and **Run again**. Below: **Recent runs** list from `GET /api/runs` (date, count, verified, duration, status).

### 6.2 Tasks (Variations)

- **Summary strip (4 cards):** Verified tasks (e.g. *4 / 5*), Areas covered (5 coloured dots, filled = covered), Bugs caught by tests (mutation kill rate, e.g. *11 / 14*), Average fix attempts.
- **Filters row:** run selector (default: latest run), axis chips (multi-select, coloured), status segmented control *All · Verified · Needs attention · In progress*, search box (title / task ID).
- **Default view = card grid** (3 columns desktop, 1 on mobile); keep a **table view toggle** for power users (no horizontal scroll — max 7 columns).
- **Task card:**
    - left colour stripe (axis) + axis icon & label;
    - title (2 lines max) and task ID in mono with copy icon;
    - difficulty pill (Easy / Medium / Hard);
    - **verdict line** with icons: ✓ *Baseline fails as expected* · ✓ *Reference solution passes* — or ✗ with reason;
    - small meta: files touched (chips), *"7 new tests · 2,434 existing"* (only once `fail_to_pass_count` / `pass_to_pass_count` are in `TaskSummary`, §9 — hide this part until then), *"2 of 3 injected bugs caught"*, *"1 fix attempt"*;
    - whole card clickable → opens **Details** for that task (hover lift + focus ring).
- **Status wording** (replace raw enum values):

| API `status` | Show as | Colour |
| :--- | :--- | :--- |
| `proposed` | Planned | neutral |
| `synthesized` | Written | info |
| `precheck_passed` | Passed sandbox check | info |
| `precheck_failed` | Couldn't pass sandbox check | error |
| `packaged` | Packaged, awaiting Harbor | info |
| `harbor_passed` | Verified ✓ | success |
| `harbor_failed` | Failed Harbor check | error |
| `rejected` | Rejected | error |

- **Empty state:** small illustration + *"No tasks yet. Generate your first batch from pallets/click."* + button **Go to Generate**.

### 6.3 Details (Task Inspector)

- **Never empty:** if no task is selected, show a left **task list** (master–detail) and auto-select the latest verified task.
- **Tasks without a package (important):** today `GET /api/tasks/{id}` returns **404** for any task that never got packaged (`proposed`, `synthesized`, `precheck_failed`, `rejected`). Do **not** turn that into a full-screen error. Show the task's summary from the list (title, axis, status, fix attempts), a red banner *"This task did not pass the sandbox check"*, and a **"View sandbox log"** button that loads `GET /api/tasks/{id}/logs/stage1_attempt_1` (this endpoint already works for unpackaged tasks; offer attempts 1…N). Hide the Solution/Tests/Package tabs for these tasks. Once the backend returns details for failed tasks (§9), show the real reason there.
- **Header:** axis chip, difficulty, status; title; task ID (copy); buttons **Download package (.zip)** (`/export`) and **Re-run Harbor check** (`/validate`, with confirm dialog + progress).
- **Verdict banner:** green *"Verified — the unchanged repo fails all 7 new tests, and the reference solution passes all 7 new tests and all 2,434 existing tests."* (red version lists what failed).
- **Tabs (in this order):**
    1. **Overview** — what the AI agent is asked to build (first paragraph of the instruction), files touched, validation cards (Baseline, Reference, Bug-injection) each with reward, duration, ✓/✗.
    2. **Instructions** — render `instruction_md` as formatted Markdown (headings, code blocks, tables), not raw text.
    3. **Solution** — side-by-side diff (`react-diff-viewer-continued`, already installed) with file names. **Note:** that component needs `oldValue` and `newValue` strings, but the API sends one unified diff (`solution_patch`). Parse it per file (`diff --git` headers, `@@` hunks) and rebuild before/after text from context (` `), removed (`-`) and added (`+`) lines; render one viewer per file, and keep a **"Show raw diff"** toggle as fallback. Passing the raw patch directly would show the whole patch as one green block.
    4. **Tests** — feature test code with line numbers; list of new tests as readable names (`test_only_newline_separates_lines` → "Only newline separates lines").
    5. **Validation** — timeline of Harbor runs (baseline, reference, each injected bug) with reward, time, status; **"View log"** opens a drawer fetching `GET /api/tasks/{id}/logs/{evidence}`.
    6. **Package** — `task.toml` and a file tree of the package. The API does not send a file list: when `package_path` is present, render the standard Harbor layout from `docs/TASK_INTERFACE.md` §1 (10 fixed files + the feature test, whose name is the part of `fail_to_pass[0]` before `::`).

---

## 7. Interaction & feedback details

- **Loading:** skeleton cards (not spinners) for lists and panels.
- **Toasts** (bottom-right, 4 s) for copy, download started, re-validation finished.
- **Copy buttons** on every SHA, task ID and code block.
- **Relative time** ("2 min ago") with exact time on hover.
- **Hover/focus:** cards lift 2 px; visible focus ring (`--brand`, 2 px) for keyboard users; every action reachable by Tab.
- **Motion:** 150–200 ms ease-out transitions; respect `prefers-reduced-motion`.
- **Live updates:** keep SSE; show a calm "Reconnecting…" pill if the stream drops (no red error unless it fails > 30 s). After the terminal `run` event (`completed`/`failed`) the server closes the stream on purpose — close the `EventSource` and do **not** show "Reconnecting…".
- **Responsive:** design for 1366×768 first (demo laptop), then 1920 wide and mobile.
- **Accessibility:** WCAG AA contrast, `aria-live="polite"` on the run progress area, icons have labels.

---

## 8. Plain-language glossary (tooltips + "?" drawer)

| Technical term | Say in the UI | Tooltip |
| :--- | :--- | :--- |
| Harbor `nop` run | Baseline check | "Runs the tests on the unchanged repository. New feature tests must fail (reward 0.0)." |
| Harbor `oracle` run | Reference solution check | "Applies our reference solution. All tests must pass (reward 1.0)." |
| reward | Score | "0.0 = no new tests pass, 1.0 = all pass and nothing existing broke." |
| `fail_to_pass` | New feature tests | "Tests written for the new feature; they fail before it exists." |
| `pass_to_pass` | Existing tests | "click's own tests; they must keep passing." |
| mutation / mutant | Injected bug check | "We break the solution on purpose; good tests must catch it." |
| precheck / Stage 1 | Sandbox check | "Fast check in a local Docker sandbox before the official Harbor run." |
| repair attempts | Fix attempts | "How many times the AI corrected its own work after a failed check." |
| axis | Area of click | "Which part of click the feature changes." |

---

## 9. Technical constraints for the agent

- **API contract is frozen** (`docs/IMPLEMENTATION.md` §5). Map labels in the UI layer only; never rename API fields.
- **Needs from backend** (Mrityunjay, additive fields only — the UI must work without them and must **not** fake them):
    1. `TaskSummary` (`GET /api/tasks`): add `reject_reason`, `fail_to_pass_count`, `pass_to_pass_count` — already stored in SQLite (`backend/models.py`), just not returned. Until then show *"Needs attention — open details"* and hide test counts.
    2. `GET /api/tasks/{id}`: for tasks without a package, return what exists (status, `reject_reason`, Stage 1 attempts/validations, `package_path: null`) instead of `404`. Until then use the §6.3 fallback.
    3. `GET /api/health`: add `llm_provider`, `llm_model`, `release_tag` (`8.5.1`). Until then show Docker + Harbor chips only.
- Keep `VITE_USE_MOCKS=1` working; update mock data so every state above (running, verified, failed, empty) can be demoed without the backend.
- **Approved new dependencies only:** `lucide-react` (icons), `react-markdown` + `remark-gfm` (render `instruction.md`). Fonts via Google Fonts `<link>`. Anything else → ask first. Install with `npm install` inside `frontend/` and **commit both `package.json` and `package-lock.json`** — CI runs `npm ci`, which fails if they disagree.
- **Tailwind is v4** (`@tailwindcss/vite`): there is no `tailwind.config.js`. Define the §4 tokens as CSS variables and map them in an `@theme` block in `src/index.css`.
- No login/auth UI. No external images/CDNs besides Google Fonts.
- `npm run lint` and `npm run build` must pass; TypeScript strict, no `any`.

---

## 10. Priorities & timeline

| Priority | Due | Items |
| :-: | :--- | :--- |
| **P0** | **Wed 3 Dec, 12:00** | Tokens + fonts + light theme (§4) · logo, header (Docker + Harbor chips), simple sidebar, footer (§3, §5) · pre-filled commit + auto-attach to an active run (§6.1) · remove dev info boxes and jargon (§1, §8) · Tasks card grid + clickable cards + status wording (§6.2) · Details never empty, including the 404 fallback for unpackaged tasks + verdict banner + rendered Markdown (§6.3) |
| **P1** | **Thu 4 Dec, 18:00** | Live run timeline with per-task swim-lanes built from the real SSE events + activity feed (§6.1) · recent runs · summary strip + filters (§6.2) · per-file diff + Validation tab with log drawer, Download and Re-run buttons (§6.3) · skeletons, toasts, copy buttons (§7) · collapsible icon-only sidebar and the banner card-stack illustration (§3, §5) |
| **P2** | if time | Dark-mode toggle · glossary drawer · table view toggle · keyboard shortcuts |

Screen recording for the demo video happens **Sat 5 Dec** — the UI must be stable by then.

---

## 11. Done checklist (verify before the PR)

- [ ] No text smaller than 13 px; contrast AA on all text.
- [ ] No "API INTEGRATION", "CT", or "Backend …" developer boxes remain.
- [ ] Commit is pre-filled; a run can be started with one click.
- [ ] During a run, something visibly changes at least every few seconds (timer, current step).
- [ ] Every failed state shows a reason and a next action.
- [ ] Clicking any task opens its details; Details is never blank.
- [ ] All technical terms have tooltips; status labels use §6.2 wording.
- [ ] Works with mocks (`VITE_USE_MOCKS=1`) and with the real backend.
- [ ] A `precheck_failed` task opens a useful Details view (summary + sandbox log), not an error screen.
- [ ] Refreshing the browser during a run re-attaches to the live timeline.
- [ ] The solution diff shows red/green per file (not one green block).
- [ ] `package.json` and `package-lock.json` are committed together.
- [ ] `npm run lint` and `npm run build` pass.
