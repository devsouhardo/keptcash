"""Read-only agent activity for one case (issue #65).

The case screen shows WHAT the agent did, never HOW it thought: this route
returns only the whitelisted summary fields per run plus the tool step trace
(seq, tool, output_summary). Prompt bodies, tool inputs, rationale and
`external_result` never leave the database through here.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends

from ..auth import CurrentUser, current_user
from ..tenancy import tenant_connection

router = APIRouter()


@router.get("/agent-runs")
def list_agent_runs(
    case_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """The case's agent runs, newest first, each with its step trace."""

    with tenant_connection(user.tenant_id) as conn:
        runs = conn.execute(
            """
            select id, model, prompt_version, action, confidence, tokens_in, tokens_out,
                   cost_estimate_cents, human_intervened, started_at, finished_at
            from agent_runs
            where tenant_id = %s and case_id = %s
            order by started_at desc, id desc
            """,
            (user.tenant_id, case_id),
        ).fetchall()
        actions = conn.execute(
            """
            select agent_run_id, seq, tool, output_summary
            from agent_actions
            where tenant_id = %s and agent_run_id = any(%s)
            order by seq
            """,
            (user.tenant_id, [run[0] for run in runs]),
        ).fetchall()

    trace: dict[UUID, list[dict[str, object]]] = {run[0]: [] for run in runs}
    for run_id, seq, tool, output_summary in actions:
        trace[run_id].append({"seq": seq, "tool": tool, "output_summary": output_summary})
    return {
        "items": [
            {
                "id": str(run_id),
                "model": model,
                "prompt_version": prompt_version,
                "action": action,
                "confidence": confidence,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost_estimate_cents": cost_estimate_cents,
                "human_intervened": human_intervened,
                "started_at": started_at.isoformat(),
                "finished_at": finished_at.isoformat() if finished_at else None,
                "actions": trace[run_id],
            }
            for (
                run_id,
                model,
                prompt_version,
                action,
                confidence,
                tokens_in,
                tokens_out,
                cost_estimate_cents,
                human_intervened,
                started_at,
                finished_at,
            ) in runs
        ]
    }
