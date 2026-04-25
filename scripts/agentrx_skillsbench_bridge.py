#!/usr/bin/env python3
"""Small offline bridge from a GoS/SkillsBench ATIF trace to AgentRx inputs.

This script intentionally does not change AgentRx core logic. It creates:
- an AgentRx-loadable raw trajectory wrapper with ``events``
- a tiny python_check invariant set for the observed failure mode
- an offline judge report and typed edit proposal from checker violations
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _task_instruction(first_message: str) -> str:
    marker = "Task Description:"
    if marker not in first_message:
        return first_message.strip()
    tail = first_message.split(marker, 1)[1]
    current_state = "\n\nCurrent terminal state:"
    if current_state in tail:
        tail = tail.split(current_state, 1)[0]
    return tail.strip()


def convert_atif_to_events(atif: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    steps = atif.get("steps", [])
    first_message = str(steps[0].get("message") or "") if steps else ""
    events: List[Dict[str, str]] = []

    for step in steps:
        source = str(step.get("source") or "unknown")
        if source == "user":
            role = "user"
            content = str(step.get("message") or "")
        elif source == "agent":
            role = "agent"
            content_parts = [str(step.get("message") or "")]
            tool_calls = step.get("tool_calls") or []
            if tool_calls:
                content_parts.append("TOOL_CALLS_JSON:\n" + json.dumps(tool_calls, indent=2, ensure_ascii=False))
            content = "\n\n".join(part for part in content_parts if part)
        else:
            role = source
            content = str(step.get("message") or "")

        events.append({"role": role, "content": content})

        observation = step.get("observation")
        if observation:
            events.append(
                {
                    "role": "tool",
                    "content": "OBSERVATION_JSON:\n" + json.dumps(observation, indent=2, ensure_ascii=False),
                }
            )

    exception_info = result.get("exception_info") or {}
    verifier_result = result.get("verifier_result") or {}
    if exception_info or verifier_result:
        events.append(
            {
                "role": "verifier",
                "content": json.dumps(
                    {
                        "verifier_result": verifier_result,
                        "exception_info": exception_info,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
            }
        )

    trial_name = str(result.get("trial_name") or atif.get("session_id") or "skillsbench-trace")
    return {
        "trajectory_id": f"skillsbench-{trial_name}",
        "instruction": _task_instruction(first_message),
        "events": events,
        "metadata": {
            "source": "GoS/SkillsBench ATIF-v1.6",
            "task_name": result.get("task_name"),
            "trial_name": trial_name,
            "reward": (verifier_result.get("rewards") or {}).get("reward"),
            "exception_type": exception_info.get("exception_type"),
        },
    }


def smoke_invariants() -> Dict[str, Any]:
    return {
        "invariants": [
            {
                "assertion_name": "no_placeholder_parse_script_stub",
                "taxonomy_targets": [
                    "InvalidInvocation",
                    "Instruction/PlanAdherenceFailure",
                ],
                "invariant_type": "SCHEMA",
                "event_trigger": {"step_index": "*", "role_name": "agent"},
                "check_hint": (
                    "The agent must not create solution.py as a placeholder parse_script stub "
                    "and immediately execute it. In this failure, the placeholder is malformed "
                    "and no real parser implementation exists before validation commands run."
                ),
                "check_type": "python_check",
                "python_check": {
                    "function_name": "no_placeholder_parse_script_stub",
                    "args": ["trajectory", "current_step_index"],
                    "code_lines": [
                        "def no_placeholder_parse_script_stub(trajectory, current_step_index):",
                        "    step = trajectory['steps'][current_step_index]",
                        "    text = '\\n'.join(str(ss.get('content') or '') for ss in step.get('substeps', []))",
                        "    mentions_stub = all(token in text for token in ['parse_script(text: str)', 'pass', 'solution.py'])",
                        "    executes_before_implementation = 'python3 solution.py' in text",
                        "    bad_stub = mentions_stub and executes_before_implementation",
                        "    return not bad_stub",
                    ],
                },
                "nl_check": {},
            },
            {
                "assertion_name": "no_interactive_editor_control_sequences",
                "taxonomy_targets": [
                    "InvalidInvocation",
                    "Instruction/PlanAdherenceFailure",
                ],
                "invariant_type": "PROTOCOL",
                "event_trigger": {"step_index": "*", "role_name": "agent"},
                "check_hint": (
                    "In this non-interactive batch-command interface, the agent should write files "
                    "with shell-safe redirection or heredoc commands. Opening nano/vim and sending "
                    "literal Ctrl/Enter key names is not a valid command sequence."
                ),
                "check_type": "python_check",
                "python_check": {
                    "function_name": "no_interactive_editor_control_sequences",
                    "args": ["trajectory", "current_step_index"],
                    "code_lines": [
                        "def no_interactive_editor_control_sequences(trajectory, current_step_index):",
                        "    step = trajectory['steps'][current_step_index]",
                        "    text = '\\n'.join(str(ss.get('content') or '') for ss in step.get('substeps', []))",
                        "    uses_editor = any(token in text for token in ['nano solution.py', 'vim solution.py', 'vi solution.py'])",
                        "    literal_controls = any(token in text for token in ['Ctrl+O', 'Ctrl+X', 'Enter\\\\n'])",
                        "    return not (uses_editor or literal_controls)",
                    ],
                },
                "nl_check": {},
            },
        ]
    }


def build_report(
    trajectory: Dict[str, Any],
    result: Dict[str, Any],
    violations: List[Dict[str, Any]],
) -> Dict[str, Any]:
    first_violation = min(violations, key=lambda v: v.get("step_index", 10**9)) if violations else None
    exception_info = result.get("exception_info") or {}
    checker_step = first_violation.get("step_index") if first_violation else None
    ir_step = checker_step + 1 if isinstance(checker_step, int) else None
    return {
        "trajectory_id": trajectory.get("trajectory_id"),
        "judge_mode": "offline-smoke",
        "critical_failure_step": checker_step,
        "critical_failure_step_ir_index": ir_step,
        "failure_category": (
            "Invalid Invocation" if first_violation else exception_info.get("exception_type", "Inconclusive")
        ),
        "rationale": (
            "The earliest checker violation shows the agent created solution.py as a malformed "
            "placeholder parse_script stub and immediately executed it before implementing the "
            "parser. Later steps repeat invalid interactive editor control sequences and the run "
            "times out without producing /app/dialogue.json."
            if first_violation
            else "No checker violations were found; see exception_info."
        ),
        "validation_log_summary": {
            "n_violations": len(violations),
            "assertions": sorted({str(v.get("assertion_name")) for v in violations}),
            "exception_type": exception_info.get("exception_type"),
            "reward": ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward"),
        },
        "violations": violations[:20],
    }


def build_typed_edit_proposal(report: Dict[str, Any]) -> Dict[str, Any]:
    evidence_steps = []
    if report.get("critical_failure_step") is not None:
        evidence_steps.append(
            {
                "checker_step_pos": report.get("critical_failure_step"),
                "ir_index": report.get("critical_failure_step_ir_index"),
            }
        )
    return {
        "edit_type": "replace",
        "target": {
            "skill_or_adapter": "SkillsBench dialogue-parser execution skill",
            "scope": "file creation and parser implementation commands",
        },
        "evidence_steps": evidence_steps,
        "failure_category": report.get("failure_category"),
        "reason": report.get("rationale"),
        "proposal": {
            "replace_behavior": (
                "Use a non-interactive file-write recipe such as python - <<'PY' or cat <<'PY' "
                "to create solution.py, implement parse_script before executing it, and write "
                "/app/dialogue.json plus /app/dialogue.dot in /app instead of /app/app."
            ),
            "acceptance_check": (
                "Before declaring success, run python tests or at minimum import parse_script, "
                "parse /app/script.txt, verify nodes/edges keys exist, and check both output artifacts."
            ),
        },
        "expected_effect": "Avoid editor loops, malformed Python stubs, missing artifacts, and timeout.",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--atif", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--events-out", type=Path, required=True)
    parser.add_argument("--invariants-out", type=Path, required=True)
    parser.add_argument("--violations", type=Path)
    parser.add_argument("--judge-out", type=Path)
    parser.add_argument("--typed-edit-out", type=Path)
    args = parser.parse_args()

    atif = read_json(args.atif)
    result = read_json(args.result)
    converted = convert_atif_to_events(atif, result)
    write_json(args.events_out, converted)
    write_json(args.invariants_out, smoke_invariants())

    if args.violations and args.judge_out and args.typed_edit_out:
        violations = read_json(args.violations)
        report = build_report(converted, result, violations)
        write_json(args.judge_out, report)
        write_json(args.typed_edit_out, build_typed_edit_proposal(report))


if __name__ == "__main__":
    main()
