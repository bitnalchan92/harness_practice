#!/usr/bin/env python3
"""
run_phases.py — Execute a phases.json plan using the Claude CLI.

Usage:
    python3 run_phases.py .build/phases.json [--phase N] [--task ID] [--dry-run]

Options:
    --phase N      Run only phase N (1-indexed)
    --task ID      Run only task with matching id (e.g. "2-3")
    --dry-run      Print prompts without executing
    --from-task ID Start from this task id and continue to end
"""

import json
import subprocess
import sys
import os
import argparse
import shutil
from datetime import datetime


RESET = "\033[0m"
BOLD = "\033[1m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
DIM = "\033[2m"


def color(text, code):
    return f"{code}{text}{RESET}" if sys.stdout.isatty() else text


def find_claude():
    """Locate the claude CLI binary."""
    path = shutil.which("claude")
    if path:
        return path
    candidates = [
        os.path.expanduser("~/.claude/local/claude"),
        "/usr/local/bin/claude",
        "/opt/homebrew/bin/claude",
    ]
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def run_task(task, claude_bin, dry_run=False):
    """Run a single task via Claude CLI. Returns (success, output)."""
    task_id = task.get("id", "?")
    title = task.get("title", "Untitled")
    prompt = task.get("prompt", "")

    print(f"  {color(f'[Task {task_id}]', CYAN)} {title}")

    if not prompt:
        print(f"  {color('SKIP', YELLOW)} — no prompt defined")
        return True, ""

    if dry_run:
        print(f"  {color('DRY-RUN', YELLOW)} prompt ({len(prompt)} chars):")
        # Print first 200 chars of prompt
        preview = prompt[:200] + ("..." if len(prompt) > 200 else "")
        for line in preview.splitlines():
            print(f"    {color(line, DIM)}")
        return True, ""

    if not claude_bin:
        print(f"  {color('ERROR', RED)} claude CLI not found. Cannot execute tasks automatically.")
        print(f"  Implement manually using this prompt:")
        print(f"  {color(prompt[:300], DIM)}")
        return False, ""

    try:
        result = subprocess.run(
            [claude_bin, "--print", "--dangerously-skip-permissions", prompt],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode == 0:
            print(f"  {color('✓', GREEN)} done")
            return True, result.stdout
        else:
            print(f"  {color('✗', RED)} failed (exit {result.returncode})")
            stderr = result.stderr.strip()
            if stderr:
                print(f"  {color(stderr[:400], DIM)}")
            return False, result.stderr
    except subprocess.TimeoutExpired:
        print(f"  {color('TIMEOUT', RED)} — task exceeded 5 minutes")
        return False, "timeout"
    except Exception as e:
        print(f"  {color('ERROR', RED)} {e}")
        return False, str(e)


def run_evaluate(evaluate_cfg):
    """Run evaluate commands and report results."""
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
    results = []

    for cmd in commands:
        try:
            r = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=120
            )
            passed = r.returncode == 0
            status = color("PASS", GREEN) if passed else color("FAIL", RED)
            print(f"  {status}  {cmd}")
            if not passed:
                all_passed = False
                tail = (r.stdout + r.stderr).strip().splitlines()[-20:]
                for line in tail:
                    print(f"       {color(line, DIM)}")
            results.append((cmd, passed))
        except subprocess.TimeoutExpired:
            print(f"  {color('TIMEOUT', RED)}  {cmd}")
            all_passed = False
            results.append((cmd, False))
        except Exception as e:
            print(f"  {color('ERROR', RED)}  {cmd} — {e}")
            all_passed = False
            results.append((cmd, False))

    return all_passed


def main():
    parser = argparse.ArgumentParser(description="Execute a phases.json build plan")
    parser.add_argument("plan", help="Path to phases.json")
    parser.add_argument("--phase", type=int, help="Run only phase N (1-indexed)")
    parser.add_argument("--task", help="Run only task with this id")
    parser.add_argument("--from-task", help="Start from this task id")
    parser.add_argument("--dry-run", action="store_true", help="Print prompts, don't execute")
    args = parser.parse_args()

    # Load plan
    plan_path = args.plan
    if not os.path.isfile(plan_path):
        print(color(f"Plan file not found: {plan_path}", RED))
        sys.exit(1)

    with open(plan_path) as f:
        plan = json.load(f)

    project = plan.get("project", "Unnamed Project")
    tech_stack = plan.get("tech_stack", "")
    phases = plan.get("phases", [])
    evaluate_cfg = plan.get("evaluate", {})

    # Header
    print(f"\n{color('═' * 48, DIM)}")
    print(f"{color('BUILD', BOLD)}  {project}")
    if tech_stack:
        print(f"{color('Stack:', DIM)} {tech_stack}")
    print(f"{color('Plan:', DIM)}  {plan_path}")
    print(f"{color('Time:', DIM)}  {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    if args.dry_run:
        print(color("Mode: DRY-RUN", YELLOW))
    print(f"{color('═' * 48, DIM)}\n")

    # Locate claude
    claude_bin = None if args.dry_run else find_claude()
    if not args.dry_run and not claude_bin:
        print(color("Warning: claude CLI not found. Tasks will be printed but not executed.", YELLOW))

    # Track progress
    total_tasks = 0
    completed_tasks = 0
    failed_tasks = []
    reached_from_task = args.from_task is None

    for phase in phases:
        phase_id = phase.get("id", "?")
        phase_name = phase.get("name", f"Phase {phase_id}")
        tasks = phase.get("tasks", [])

        # Phase filter
        if args.phase and phase_id != args.phase:
            continue

        print(f"{color(f'[Phase {phase_id}: {phase_name}]', BOLD)}")

        for task in tasks:
            task_id = str(task.get("id", ""))
            total_tasks += 1

            # Task filter
            if args.task and task_id != args.task:
                continue

            # From-task filter
            if args.from_task and not reached_from_task:
                if task_id == args.from_task:
                    reached_from_task = True
                else:
                    continue

            success, output = run_task(task, claude_bin, dry_run=args.dry_run)
            if success:
                completed_tasks += 1
            else:
                failed_tasks.append(f"{task_id}: {task.get('title', '')}")
                # Stop on first failure unless dry-run
                if not args.dry_run:
                    print(f"\n{color('BLOCKED', RED)} at task {task_id}. Fix and re-run with --from-task {task_id}")
                    break

        if failed_tasks and not args.dry_run:
            break

        print(f"{color(f'[Phase {phase_id} complete]', GREEN)}\n")

    # Evaluate
    evaluate_ok = True
    if not failed_tasks:
        evaluate_ok = run_evaluate(evaluate_cfg)

    # Summary
    print(f"\n{color('═' * 48, DIM)}")
    print(f"{color('SUMMARY', BOLD)}")
    print(f"{color('═' * 48, DIM)}")
    print(f"  Tasks completed: {completed_tasks}/{total_tasks}")
    if failed_tasks:
        print(f"  {color('Failed:', RED)}")
        for t in failed_tasks:
            print(f"    - {t}")
        status = "BLOCKED"
    elif not evaluate_ok:
        status = "DONE_WITH_CONCERNS"
    else:
        status = "DONE"

    status_color = GREEN if status == "DONE" else (YELLOW if status == "DONE_WITH_CONCERNS" else RED)
    print(f"  Status: {color(status, status_color)}")
    print(f"{color('═' * 48, DIM)}\n")

    sys.exit(0 if status != "BLOCKED" else 1)


if __name__ == "__main__":
    main()
