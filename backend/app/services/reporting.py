from __future__ import annotations

from app.models.schemas import StepExecution, WorkflowMetrics, WorkflowPlan


def build_markdown_report(plan: WorkflowPlan, steps: list[StepExecution], dry_run: bool, metrics: WorkflowMetrics | None = None) -> str:
    completed = [step for step in steps if step.status == "completed"]
    skipped = [step for step in steps if step.status == "skipped"]
    failed = [step for step in steps if step.status == "failed"]
    conflicts = [step for step in steps if step.status == "conflict"]
    cancelled = [step for step in steps if step.status == "cancelled"]
    lines = [
        "# Completion Report",
        "",
        f"Goal: {plan.goal}",
        f"Mode: {'dry run' if dry_run else 'executed'}",
        "",
        "## Summary",
        "",
        f"- Completed: {len(completed)}",
        f"- Skipped: {len(skipped)}",
        f"- Failed: {len(failed)}",
        f"- Conflicts: {len(conflicts)}",
        f"- Cancelled: {len(cancelled)}",
    ]
    if metrics:
        lines.extend([
            f"- Files moved: {metrics.files_moved}",
            f"- Files renamed: {metrics.files_renamed}",
            f"- Duplicates moved: {metrics.duplicates_moved}",
            f"- Files created: {metrics.files_created}",
            f"- Bytes processed: {metrics.bytes_moved + metrics.bytes_archived}",
            f"- Execution time: {metrics.execution_duration_ms} ms",
        ])
        if metrics.summary_modes:
            lines.append(f"- Summary mode: {', '.join(mode.value for mode in metrics.summary_modes)}")
        if metrics.extraction_warnings:
            lines.append(f"- Document warnings: {'; '.join(dict.fromkeys(metrics.extraction_warnings))}")
    lines.extend([
        "",
        "## Step Results",
        "",
    ])
    for step in steps:
        lines.extend(
            [
                f"### {step.step_id}: {step.description}",
                "",
                f"- Tool: `{step.tool.value}`",
                f"- Status: {step.status}",
                f"- Result: {step.result.message}",
                "",
            ]
        )
        if step.result.error_code:
            lines.extend([f"- Error code: `{step.result.error_code.value}`", ""])
    return "\n".join(lines)
