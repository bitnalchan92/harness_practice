#!/usr/bin/env python3
"""
run_phases.py — Execute a phases.json plan using the Claude CLI.

Each task runs as an isolated Claude sub-agent. Prior task results are
serialised as artifact files and injected into the next sub-agent's
prompt so context flows forward without the parent agent holding it all
in memory.

Artifact files live in .build/artifacts/ (one JSON per task).

Usage:
    python3 run_phases.py .build/phases.json [options]

Options:
    --phase N           Run only phase N (1-indexed)
    --task ID           Run only task with matching id (e.g. "2-3")
    --dry-run           Print augmented prompts without executing
    --from-task ID      Resume from this task id and continue to end
    --artifacts-dir DIR Override artifact directory (default: .build/artifacts)
    --no-artifacts      Disable artifact generation and context passing
"""

import json
import subprocess
import sys
import os
import re
import argparse
import shutil
from datetime import datetime


# ── ANSI colours ──────────────────────────────────────────────────────────────

RESET   = "\033[0m"
BOLD    = "\033[1m"
GREEN   = "\033[32m"
YELLOW  = "\033[33m"
RED     = "\033[31m"
CYAN    = "\033[36m"
MAGENTA = "\033[35m"
DIM     = "\033[2m"


def color(text, code):
    return f"{code}{text}{RESET}" if sys.stdout.isatty() else text


# ── Claude CLI location ────────────────────────────────────────────────────────

def find_claude():
    path = shutil.which("claude")
    if path:
        return path
    for c in [
        os.path.expanduser("~/.claude/local/claude"),
        "/usr/local/bin/claude",
        "/opt/homebrew/bin/claude",
    ]:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


# ── Artifact helpers ───────────────────────────────────────────────────────────

ARTIFACT_TAG   = "ARTIFACT"
ARTIFACT_OPEN  = f"<{ARTIFACT_TAG}>"
ARTIFACT_CLOSE = f"</{ARTIFACT_TAG}>"

# Instructions appended to every sub-agent prompt so it knows how to emit
# a structured artifact at the end of its response.
ARTIFACT_INSTRUCTIONS = f"""

─────────────────────────────────────────────────────────────
ARTIFACT OUTPUT (required)
─────────────────────────────────────────────────────────────
After all implementation work is complete, output a structured
artifact at the very end of your response using this exact format:

{ARTIFACT_OPEN}
{{
  "summary": "One sentence describing what was accomplished",
  "files_created": ["relative/path/to/new/file"],
  "files_modified": ["relative/path/to/changed/file"],
  "decisions": ["Key architectural or implementation decision"],
  "next_context": "Anything the next sub-agent must know to continue"
}}
{ARTIFACT_CLOSE}

Rules:
- The block must be valid JSON inside the {ARTIFACT_OPEN}{ARTIFACT_CLOSE} tags.
- List only files you actually created or modified in this task.
- Keep "next_context" to one or two sentences — it is injected verbatim
  into the next sub-agent's context window.
─────────────────────────────────────────────────────────────
"""


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def load_artifacts(artifacts_dir):
    """Return all saved artifacts sorted by creation order (filename sort)."""
    if not os.path.isdir(artifacts_dir):
        return []
    out = []
    for fname in sorted(os.listdir(artifacts_dir)):
        if fname.endswith(".json"):
            try:
                with open(os.path.join(artifacts_dir, fname)) as f:
                    out.append(json.load(f))
            except Exception:
                pass
    return out


def save_artifact(artifacts_dir, task_id, title, data):
    """Persist an artifact dict to disk. Returns the file path."""
    safe_id = str(task_id).replace("-", "_")
    fpath = os.path.join(artifacts_dir, f"artifact_{safe_id}.json")
    with open(fpath, "w", encoding="utf-8") as f:
        json.dump(
            {"task_id": task_id, "title": title,
             "timestamp": datetime.now().isoformat(), **data},
            f, indent=2, ensure_ascii=False,
        )
    return fpath


def parse_artifact(output):
    """Extract and parse the <ARTIFACT>…</ARTIFACT> block from Claude output."""
    pat = re.compile(
        r"<" + ARTIFACT_TAG + r">(.*?)</" + ARTIFACT_TAG + r">",
        re.DOTALL | re.IGNORECASE,
    )
    m = pat.search(output)
    if not m:
        return None
    raw = m.group(1).strip()
    # Strip optional markdown fences
    raw = re.sub(r"^```(?:json)?\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"summary": raw[:500], "parse_error": True}


def build_context_header(artifacts):
    """Render prior artifacts as a readable context block for injection."""
    if not artifacts:
        return ""
    lines = ["═" * 56,
             "CONTEXT FROM PREVIOUS TASKS (read before implementing)",
             "═" * 56]
    for art in artifacts:
        tid     = art.get("task_id", "?")
        title   = art.get("title", "")
        summary = art.get("summary", "")
        created = art.get("files_created", [])
        modified= art.get("files_modified", [])
        decisions = art.get("decisions", [])
        next_ctx  = art.get("next_context", "")

        lines.append(f"\n▸ Task {tid}: {title}")
        if summary:
            lines.append(f"  Summary    : {summary}")
        if created:
            lines.append(f"  Created    : {', '.join(created)}")
        if modified:
            lines.append(f"  Modified   : {', '.join(modified)}")
        for d in decisions:
            lines.append(f"  Decision   : {d}")
        if next_ctx:
            lines.append(f"  ⚑ Note     : {next_ctx}")
    lines += ["═" * 56, ""]
    return "\n".join(lines)


def build_prompt(task, artifacts, use_artifacts):
    """Assemble the full sub-agent prompt: context + task + artifact instructions."""
    base = task.get("prompt", "")
    artifact_hint = task.get("artifact_hint", "")
    if not use_artifacts:
        return base
    ctx = build_context_header(artifacts)
    hint_block = (
        f"\nArtifact hint for this task: {artifact_hint}\n" if artifact_hint else ""
    )
    return f"{ctx}{base}{hint_block}{ARTIFACT_INSTRUCTIONS}"


# ── Task runner ────────────────────────────────────────────────────────────────

def run_task(task, claude_bin, *, dry_run, artifacts, artifacts_dir, use_artifacts):
    """
    Spawn a Claude sub-agent for one task.
    Returns (success: bool, artifact_data: dict).
    """
    task_id = task.get("id", "?")
    title   = task.get("title", "Untitled")
    print(f"  {color(f'[Task {task_id}]', CYAN)} {title}")

    prompt = build_prompt(task, artifacts, use_artifacts)
    if not prompt.strip():
        print(f"  {color('SKIP', YELLOW)} — no prompt defined")
        return True, {}

    if dry_run:
        print(f"  {color('DRY-RUN', YELLOW)} augmented prompt ({len(prompt)} chars):")
        preview = prompt[:400] + ("…" if len(prompt) > 400 else "")
        for line in preview.splitlines():
            print(f"    {color(line, DIM)}")
        return True, {}

    if not claude_bin:
        print(f"  {color('ERROR', RED)} claude CLI not found — cannot launch sub-agent.")
        print(f"  Implement manually with this prompt:\n  {color(prompt[:400], DIM)}")
        return False, {}

    # ── Launch sub-agent ──────────────────────────────────────────────────────
    try:
        result = subprocess.run(
            [claude_bin, "--print", "--dangerously-skip-permissions", prompt],
            capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        print(f"  {color('TIMEOUT', RED)} — sub-agent exceeded 5 minutes")
        return False, {}
    except Exception as e:
        print(f"  {color('ERROR', RED)} {e}")
        return False, {}

    if result.returncode != 0:
        print(f"  {color('✗', RED)} sub-agent failed (exit {result.returncode})")
        if result.stderr.strip():
            print(f"  {color(result.stderr.strip()[:400], DIM)}")
        return False, {}

    print(f"  {color('✓', GREEN)} sub-agent done")

    # ── Parse & persist artifact ──────────────────────────────────────────────
    art = {}
    if use_artifacts:
        art = parse_artifact(result.stdout) or {}
        if art and artifacts_dir:
            fpath = save_artifact(artifacts_dir, task_id, title, art)
            summary = art.get("summary", "")
            if summary:
                print(f"  {color('artifact :', MAGENTA)} {summary}")
            created = art.get("files_created", [])
            if created:
                print(f"  {color('created  :', DIM)} {', '.join(created[:6])}")
            modified = art.get("files_modified", [])
            if modified:
                print(f"  {color('modified :', DIM)} {', '.join(modified[:6])}")
            print(f"  {color('saved    →', DIM)} {fpath}")
        elif use_artifacts:
            print(f"  {color('warn', YELLOW)} sub-agent emitted no <ARTIFACT> block")

    return True, art


# ── Evaluate step ──────────────────────────────────────────────────────────────

def run_evaluate(evaluate_cfg):
    if not evaluate_cfg or not evaluate_cfg.get("enabled"):
        print(f"\n{color('Evaluate: skipped (disabled in plan)', DIM)}")
        return True

    commands = evaluate_cfg.get("commands", [])
    if not commands:
        print(f"\n{color('Evaluate: no commands defined', DIM)}")
        return True

    print(f"\n{color('═' * 48, DIM)}")
    print(f"{color('EVALUATE', BOLD)}")
    print(f"{color('═' * 48, DIM)}")

    all_passed = True
    for cmd in commands:
        try:
            r = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=120,
            )
            passed = r.returncode == 0
            label  = color("PASS", GREEN) if passed else color("FAIL", RED)
            print(f"  {label}  {cmd}")
            if not passed:
                all_passed = False
                tail = (r.stdout + r.stderr).strip().splitlines()[-20:]
                for line in tail:
                    print(f"       {color(line, DIM)}")
        except subprocess.TimeoutExpired:
            print(f"  {color('TIMEOUT', RED)}  {cmd}")
            all_passed = False
        except Exception as e:
            print(f"  {color('ERROR', RED)}  {cmd} — {e}")
            all_passed = False
    return all_passed


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Execute a phases.json plan — each task runs as a Claude sub-agent "
                    "with artifact context passing between tasks."
    )
    parser.add_argument("plan",           help="Path to phases.json")
    parser.add_argument("--phase",        type=int, help="Run only phase N (1-indexed)")
    parser.add_argument("--task",         help="Run only task with this id")
    parser.add_argument("--from-task",    help="Start from this task id")
    parser.add_argument("--dry-run",      action="store_true",
                        help="Print augmented prompts without executing")
    parser.add_argument("--artifacts-dir", default=".build/artifacts",
                        help="Artifact directory (default: .build/artifacts)")
    parser.add_argument("--no-artifacts", action="store_true",
                        help="Disable artifact generation and context passing")
    args = parser.parse_args()

    use_artifacts = not args.no_artifacts

    # Load plan
    if not os.path.isfile(args.plan):
        print(color(f"Plan file not found: {args.plan}", RED))
        sys.exit(1)
    with open(args.plan) as f:
        plan = json.load(f)

    project      = plan.get("project", "Unnamed Project")
    tech_stack   = plan.get("tech_stack", "")
    phases       = plan.get("phases", [])
    evaluate_cfg = plan.get("evaluate", {})
    artifacts_dir = args.artifacts_dir

    # Ensure artifact directory exists
    if use_artifacts and not args.dry_run:
        ensure_dir(artifacts_dir)

    # ── Header ────────────────────────────────────────────────────────────────
    print(f"\n{color('═' * 52, DIM)}")
    print(f"{color('BUILD', BOLD)}  {project}")
    if tech_stack:
        print(f"{color('Stack    :', DIM)} {tech_stack}")
    print(f"{color('Plan     :', DIM)} {args.plan}")
    print(f"{color('Time     :', DIM)} {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    if use_artifacts:
        print(f"{color('Artifacts:', DIM)} {artifacts_dir}")
    if args.dry_run:
        print(color("Mode: DRY-RUN", YELLOW))
    print(f"{color('═' * 52, DIM)}\n")

    claude_bin = None if args.dry_run else find_claude()
    if not args.dry_run and not claude_bin:
        print(color("Warning: claude CLI not found. Sub-agents cannot be launched.", YELLOW))

    # ── Execute phases ────────────────────────────────────────────────────────
    total_tasks = completed_tasks = 0
    failed_tasks = []
    reached_from_task = args.from_task is None

    for phase in phases:
        phase_id   = phase.get("id", "?")
        phase_name = phase.get("name", f"Phase {phase_id}")
        tasks      = phase.get("tasks", [])

        if args.phase and phase_id != args.phase:
            continue

        print(f"{color(f'[Phase {phase_id}: {phase_name}]', BOLD)}")

        for task in tasks:
            task_id = str(task.get("id", ""))
            total_tasks += 1

            if args.task and task_id != args.task:
                continue

            if args.from_task and not reached_from_task:
                if task_id == args.from_task:
                    reached_from_task = True
                else:
                    continue

            # Load all artifacts produced so far — these become the sub-agent's context
            prior_artifacts = load_artifacts(artifacts_dir) if use_artifacts else []

            success, _ = run_task(
                task, claude_bin,
                dry_run=args.dry_run,
                artifacts=prior_artifacts,
                artifacts_dir=artifacts_dir if use_artifacts else None,
                use_artifacts=use_artifacts,
            )

            if success:
                completed_tasks += 1
            else:
                failed_tasks.append(f"{task_id}: {task.get('title', '')}")
                if not args.dry_run:
                    print(
                        f"\n{color('BLOCKED', RED)} at task {task_id}. "
                        f"Fix and re-run with --from-task {task_id}"
                    )
                    break

        if failed_tasks and not args.dry_run:
            break

        print(f"{color(f'[Phase {phase_id} complete]', GREEN)}\n")

    # ── Evaluate ──────────────────────────────────────────────────────────────
    evaluate_ok = True
    if not failed_tasks:
        evaluate_ok = run_evaluate(evaluate_cfg)

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{color('═' * 52, DIM)}")
    print(f"{color('SUMMARY', BOLD)}")
    print(f"{color('═' * 52, DIM)}")
    print(f"  Tasks completed : {completed_tasks}/{total_tasks}")
    if use_artifacts and not args.dry_run:
        n = len(load_artifacts(artifacts_dir))
        print(f"  Artifacts saved : {n}")

    if failed_tasks:
        print(f"  {color('Failed:', RED)}")
        for t in failed_tasks:
            print(f"    - {t}")
        status = "BLOCKED"
    elif not evaluate_ok:
        status = "DONE_WITH_CONCERNS"
    else:
        status = "DONE"

    sc = GREEN if status == "DONE" else (YELLOW if status == "DONE_WITH_CONCERNS" else RED)
    print(f"  Status          : {color(status, sc)}")
    print(f"{color('═' * 52, DIM)}\n")

    sys.exit(0 if status != "BLOCKED" else 1)


if __name__ == "__main__":
    main()
