# -*- coding: utf-8 -*-
"""Phase 4: hard cards debate, elect roles, then dispatch the elected builder."""

from . import board, debate_loop, deliberation, grants, topology

WIDENED_RISK = ("high", "critical")


def classify(task: dict) -> tuple:
    """(is_hard, score, signals) for a task card, title plus brief."""
    fm = task.get("fm") or {}
    text = f"{fm.get('title') or ''}\n{task.get('body') or ''}"
    return board.complexity(text)


def council_risk(task: dict) -> str:
    fm = task.get("fm") or {}
    return str(fm.get("risk") or "normal").strip().lower() or "normal"


def run_council(task_id: str, slug: str, caller: str, risk: str) -> dict:
    """Debate the card; widened councils add the caller and take an extra round."""
    widened = risk in WIDENED_RISK
    return debate_loop.run_for_task(
        task_id, workspace=slug,
        rounds=3 if widened else 2,
        extra_participants=[caller] if (widened and caller) else None,
    )


def ensure_authority(task_id: str, slug: str, caller: str, default_target: str) -> dict:
    """The decision + route authority this dispatch needs, or an honest refusal.

    Never spends a mandate — the burn belongs to dispatch.
    """
    found = board.get_task(task_id, slug)
    if not found:
        return {"ok": False, "blocked": True, "detail": f"task {task_id} not found"}
    slug, task = found

    decision = deliberation.decision_for_task(task_id, slug)
    if not decision or decision.get("status") != "AUTHORIZED":
        debate = run_council(task_id, slug, caller, council_risk(task))
        if debate.get("status") != "DEBATED":
            return {"ok": False, "blocked": True,
                    "detail": f"debate blocked: {debate.get('reason') or debate.get('status')}"}
        adjudicated = deliberation.adjudicate(task_id, slug, actor=caller or "control-plane")
        if not adjudicated.get("ok"):
            return {"ok": False, "blocked": True,
                    "detail": (f"adjudication blocked: "
                               f"{adjudicated.get('reason') or adjudicated.get('status')}")}
        decision = adjudicated.get("decision") or {}

    target = deliberation.elected_seat(decision, "builder") or default_target
    role = str((decision.get("elected_roles") or {}).get(caller) or "")
    decision_id = str(decision.get("decision_id") or "")

    static_ok, _why = topology.can_route(caller, target, workspace=slug)
    if static_ok:
        return {"ok": True, "target": target, "role": role,
                "decision_id": decision_id, "path": "static"}

    if not role:
        return {"ok": False, "blocked": True,
                "detail": (f"caller {caller or '(none)'} holds no elected role in "
                           f"{decision_id or 'the council'}; cannot mint a route mandate")}

    found_mandate, _path = grants.find_mandate(caller, caller, target, task_id, role, slug)
    if found_mandate:
        return {"ok": True, "target": target, "role": role,
                "decision_id": decision_id, "path": "mandate-reused"}

    minted, why = grants.mint_council_mandate(decision_id, caller, role,
                                              caller, target, workspace=slug)
    if not minted:
        return {"ok": False, "blocked": True,
                "detail": f"council mandate refused: {why}"}
    return {"ok": True, "target": target, "role": role,
            "decision_id": decision_id, "path": "mandate-minted"}
