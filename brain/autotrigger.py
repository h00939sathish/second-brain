# -*- coding: utf-8 -*-
"""Phase 4: hard cards debate, elect roles, then dispatch the elected builder."""

from . import board, debate_loop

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
