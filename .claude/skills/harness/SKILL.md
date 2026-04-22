---
name: harness
version: 2.0.0
description: |
  5-phase project generation workflow: Clarify requirements (UX/DB/feasibility),
  skip context gathering for empty codebases, create a phases.json plan file,
  execute each phase via run_phases.py (each task runs as an isolated Claude
  sub-agent; results are persisted as artifact files in .build/artifacts/ and
  injected as context into subsequent sub-agents), then optionally evaluate
  with typecheck/lint/build.
  Use when asked to "build this", "scaffold this", "generate a project",
  "create from scratch", or "빌드해줘", "만들어줘", "생성해줘".
triggers:
  - build this
  - scaffold this
  - generate a project
  - create from scratch
  - 빌드해줘
  - 만들어줘
  - 생성해줘
  - start a new project
allowed-tools:
  - Agent
  - Bash
  - Read
  - Write
  - Edit
  - Glob
  - Grep
  - AskUserQuestion
---

# /harness — Project Generation Workflow

5-phase pipeline: **Clarify → Context Gather → Plan → Generate (sub-agents + artifacts) → Evaluate**

---

## Phase 1: Clarify

Before writing a single file, surface the decisions that are expensive to undo later.

Ask the user ONE batched question via AskUserQuestion covering these axes. Tailor to what's actually relevant for their stated tech stack. Skip axes that obviously don't apply (e.g. no DB questions for a CLI tool).

**Clarification axes:**

1. **Implementability**
   - What is the core feature scope? (MVP boundary)
   - Any third-party APIs, auth providers, or external services?
   - Target runtime / framework version constraints?

2. **UX**
   - Who is the primary user? (developer tool vs. end-user product)
   - Web / mobile / CLI / API-only?
   - Any specific UI framework or design system preference?

3. **Database**
   - Relational (MySQL/PostgreSQL) or NoSQL (MongoDB/Redis)?
   - ORM preference? (JPA/Hibernate for Spring, TypeORM for Node, etc.)
   - Any existing schema constraints or migration requirements?

4. **Architecture**
   - Monolith or module separation? (e.g., multi-module Maven, domain packages)
   - Async or sync? (WebFlux vs. MVC for Spring)
   - Deployment target? (Docker, k8s, serverless, plain JAR)

5. **Evaluate step preferences**
   - Should the skill run typecheck, lint, and build after generation?
   - Which tools? (e.g., `./gradlew build`, `tsc --noEmit`, `eslint`, `mvn verify`)

Collect answers. If the user's initial message already answers some axes, skip those.

**STOP — wait for user answers before proceeding to Phase 2.**

---

## Phase 2: Context Gather

For an **empty codebase**, skip this phase entirely. There is nothing to read.

If the working directory already contains files (check with `ls -A | head -20`), read:

- `README.md` or `CLAUDE.md` for project intent
- `pom.xml`, `build.gradle`, `package.json`, `pyproject.toml` for existing stack

Then proceed.

---

## Phase 3: Plan — Create phases.json

Based on the clarification answers, create a structured plan file at `.build/phases.json`.

**File format:**

```json
{
  "project": "<project name>",
  "tech_stack": "<e.g., Spring Boot 3.x + React + PostgreSQL>",
  "created_at": "<ISO date>",
  "phases": [
    {
      "id": 1,
      "name": "<Phase name, e.g., Project Scaffold>",
      "description": "<What this phase accomplishes>",
      "tasks": [
        {
          "id": "1-1",
          "title": "<Task title>",
          "prompt": "<Exact sub-agent prompt. Be specific: file names, class names, exact behaviour.>",
          "artifact_hint": "<Optional: what the sub-agent should highlight in its artifact output>"
        }
      ]
    }
  ],
  "evaluate": {
    "enabled": true,
    "commands": ["./gradlew build", "eslint src/"]
  }
}
```

**Key fields:**

| Field           | Purpose                                                                                                                                                                                     |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `prompt`        | The full instruction handed to the Claude sub-agent for this task. Be precise about file paths, class names, and expected behaviour.                                                        |
| `artifact_hint` | Optional guidance on what to record in the artifact (e.g., "document the DB schema decided here"). The sub-agent is always instructed to emit an `<ARTIFACT>` block; this hint sharpens it. |

**Phase breakdown guidelines:**

| Phase           | Content                                             |
| --------------- | --------------------------------------------------- |
| 1 — Scaffold    | Directory structure, config files, build tool setup |
| 2 — Domain      | Core entities, DB schema, migrations                |
| 3 — Application | Business logic, services, use cases                 |
| 4 — API / UI    | Controllers/endpoints or frontend components        |
| 5 — Tests       | Unit + integration tests for critical paths         |

Adjust phase count to match actual scope. A small CLI tool may need 2 phases. A full-stack app may need 6.

Create the directory and file:

```bash
mkdir -p .build
```

Then write `.build/phases.json` with the full plan.

After writing, print a summary:

```
Plan created: .build/phases.json
  Phases: <N>
  Tasks:  <total task count>
  Evaluate: <enabled/disabled>
```

**STOP — show the plan to the user and ask for confirmation before generating.**

Use AskUserQuestion:

- A) Looks good — start generating
- B) Edit the plan first — I'll modify .build/phases.json and tell you when ready
- C) Abort

Wait for answer. If B, wait. If C, stop.

---

## Phase 4: Generate — Sub-agent execution with artifact passing

Once the user confirms the plan, run it:

```bash
python3 .claude/skills/harness/run_phases.py .build/phases.json
```

### How sub-agent artifact passing works

`run_phases.py` implements a **sub-agent pipeline**:

```
Task 1-1 sub-agent
  ├─ input : task prompt (no prior context yet)
  └─ output: implements code + emits <ARTIFACT> block
       ↓ saved to .build/artifacts/artifact_1_1.json

Task 1-2 sub-agent
  ├─ input : prior artifact context (from 1-1) + task prompt
  └─ output: implements code + emits <ARTIFACT> block
       ↓ saved to .build/artifacts/artifact_1_2.json

Task 2-1 sub-agent
  ├─ input : prior artifact context (from 1-1, 1-2) + task prompt
  └─ output: implements code + emits <ARTIFACT> block
       ...
```

Each `<ARTIFACT>` block carries:

```json
{
  "summary": "What was accomplished",
  "files_created": ["src/main/java/..."],
  "files_modified": ["build.gradle"],
  "decisions": ["Used Spring Boot 3.2", "PostgreSQL driver: org.postgresql"],
  "next_context": "DB connection string is in application.yml under spring.datasource"
}
```

The script reads all previously saved artifacts before launching the next sub-agent and injects them as a structured context header. This means each sub-agent knows exactly what exists on disk and why — without the orchestrator needing to hold that state itself.

### Useful flags

| Flag                  | Effect                                               |
| --------------------- | ---------------------------------------------------- |
| `--dry-run`           | Print augmented prompts without executing sub-agents |
| `--phase N`           | Run only phase N                                     |
| `--task ID`           | Run only a specific task (e.g. `--task 2-3`)         |
| `--from-task ID`      | Resume after a failure: start from task ID           |
| `--artifacts-dir DIR` | Override artifact directory                          |
| `--no-artifacts`      | Disable artifact system (plain sequential execution) |

### Inline fallback (if run_phases.py is unavailable)

For each phase:

1. Print: `[Phase N: <name>]`
2. For each task in the phase:
   - Spawn a sub-agent via the **Agent** tool with the task's prompt augmented by prior artifacts
   - Wait for the agent to complete and collect its output
   - Extract the `<ARTIFACT>` block from the output and save to `.build/artifacts/artifact_<id>.json`
   - Print: `  ✓ <title>`
3. Print: `[Phase N complete]`

Do not skip tasks. Do not reorder tasks. If a task fails, stop and report:

```
BLOCKED at Task <id>: <title>
Reason: <what failed>
Fix needed: <what to do>
```

---

## Phase 5: Evaluate

If evaluate is enabled in `phases.json`, run each command:

```bash
# Example — run the actual commands from phases.json
./gradlew build 2>&1 | tail -20
```

For each command:

- If it exits 0: print `PASS: <command>`
- If it exits non-zero: print `FAIL: <command>` and the last 20 lines of output

After all checks:

```
EVALUATE REPORT
═══════════════════════════════════
PASS  ./gradlew build
FAIL  eslint src/        (12 warnings, 0 errors — non-blocking)
═══════════════════════════════════
Status: DONE | DONE_WITH_CONCERNS | BLOCKED
```

Use `DONE_WITH_CONCERNS` if warnings exist but nothing is broken. Use `BLOCKED` if a required build step fails.

---

## Completion

Output a final summary:

```
BUILD COMPLETE
═══════════════════════════════════════════
Project:    <name>
Stack:      <tech stack>
Phases:     <N> completed
Tasks:      <total> completed
Artifacts:  .build/artifacts/ (<N> files)
Plan file:  .build/phases.json
Evaluate:   PASS / FAIL / SKIPPED
═══════════════════════════════════════════
Next steps:
  1. <most useful next action>
  2. <second most useful next action>
```
