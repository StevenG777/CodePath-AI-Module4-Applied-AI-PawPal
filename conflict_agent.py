"""
conflict_agent.py — Agentic conflict-resolution workflow for PawPal+.

Pipeline layers (matching README architecture diagram):
  INPUT GUARDRAIL  — skip immediately if no conflicts exist
  PLANNER          — Gemini LLM reasons about which task is safer to move
  EXECUTOR         — deterministic tools apply the move to real Task objects
  EVALUATOR        — re-runs get_conflicts() after each agent session
  EXECUTION GUARD  — stops after MAX_RETRIES sessions to prevent infinite loops
  OUTPUT           — AgentReport returned to caller; app.py owns the persist/revert decision
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from pawpal_system import Scheduler

logger = logging.getLogger("pawpal.agent")

MAX_RETRIES = 3        # execution guardrail: max agent sessions before giving up
_MODEL = "gemini-2.5-flash"

_SYSTEM_PROMPT = (
    "You are a scheduling assistant for PawPal+, a daily pet care planner. "
    "Your job is to resolve time conflicts in the owner's schedule by rescheduling tasks.\n\n"
    "Rules:\n"
    "1. Call find_slot BEFORE reschedule_task — confirm the slot exists first.\n"
    "2. Prefer moving 'as-needed' tasks over 'daily' or 'weekly' (less recurrence disruption).\n"
    "3. When priorities differ, prefer moving the lower-priority task.\n"
    "4. After all moves, call get_current_conflicts to verify the schedule is clean.\n"
    "5. If find_slot returns no slot, mark that conflict unresolvable and move on.\n"
    "6. Be decisive — pick one task per conflict, act, then verify. Don't ask for permission."
)


# ---------------------------------------------------------------------------
# Report dataclass — returned to app.py (output guardrail lives there)
# ---------------------------------------------------------------------------

@dataclass
class AgentReport:
    """Returned by run_conflict_resolution(). Caller decides whether to persist or revert."""
    resolved: list[str] = field(default_factory=list)    # plain-English fix descriptions
    unresolved: list[str] = field(default_factory=list)  # conflicts the agent could not fix
    moves: list[dict] = field(default_factory=list)      # structured records for undo support
    log: list[str] = field(default_factory=list)         # trace log (UI + debugging)
    error: str | None = None                             # set if agent could not run at all

    def to_markdown(self) -> str:
        """Render a human-readable Markdown summary for the Streamlit output guardrail UI."""
        lines: list[str] = []

        if self.error:
            lines.append(f"❌ **Error:** {self.error}")
            return "\n".join(lines)

        if not self.resolved and not self.unresolved:
            lines.append("✅ No conflicts were found — schedule is already clean.")
            return "\n".join(lines)

        if self.resolved:
            lines.append(f"### ✅ Resolved ({len(self.resolved)})")
            for item in self.resolved:
                lines.append(f"- {item}")

        if self.unresolved:
            lines.append(f"\n### ⚠️ Could Not Resolve ({len(self.unresolved)})")
            for item in self.unresolved:
                lines.append(f"- {item}")

        if self.log:
            lines.append("\n### 📋 Agent Log")
            for entry in self.log:
                lines.append(f"- {entry}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helper: minutes → "HH:MM"  (mirrors pawpal_system._mins_to_hhmm)
# ---------------------------------------------------------------------------

def _hhmm(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}"


# ---------------------------------------------------------------------------
# Tool implementations — deterministic, testable without any LLM
# ---------------------------------------------------------------------------

def tool_find_slot(
    scheduler: Scheduler,
    duration: int,
    start_after_minutes: int = 360,
    end_by_minutes: int = 1320,
) -> dict[str, Any]:
    """
    EXECUTOR tool: find the earliest free gap of `duration` minutes.

    Wraps Scheduler.find_next_available_slot() and returns a JSON-safe dict
    so the result can be sent back to Gemini as a function response.
    """
    if duration <= 0:
        return {"found": False, "message": "duration must be > 0."}

    slot = scheduler.find_next_available_slot(
        duration=duration,
        start_after=start_after_minutes,
        end_by=end_by_minutes,
    )
    if slot is None:
        return {
            "found": False,
            "message": (
                f"No {duration}-minute slot available between "
                f"{_hhmm(start_after_minutes)} and {_hhmm(end_by_minutes)}."
            ),
        }
    return {
        "found": True,
        "slot_minutes": slot,
        "slot_str": _hhmm(slot),
        "end_str": _hhmm(slot + duration),
    }


def tool_reschedule_task(
    scheduler: Scheduler,
    pet_name: str,
    task_name: str,
    new_start_minutes: int,
) -> dict[str, Any]:
    """
    EXECUTOR tool: move a task to a new start time.

    Directly calls Task.edit_task(start_time=…) on the live object so the
    change is immediately reflected in the Scheduler's conflict detection.
    Returns the old start time so app.py can revert if the user dismisses.
    """
    pet = scheduler.owner.get_pet(pet_name)
    if pet is None:
        return {"success": False, "message": f"Pet '{pet_name}' not found."}
    task = pet.get_task(task_name)
    if task is None:
        return {"success": False, "message": f"Task '{task_name}' not found on '{pet_name}'."}

    old_start_str = task.start_time_str or "unscheduled"
    old_start_minutes = task.start_time  # may be None

    task.edit_task(start_time=new_start_minutes)
    new_str = _hhmm(new_start_minutes)

    msg = f"Moved [{pet_name}] '{task_name}' {old_start_str} → {new_str}."
    logger.info(msg)
    return {
        "success": True,
        "message": msg,
        "old_start_minutes": old_start_minutes,
        "new_start_minutes": new_start_minutes,
    }


def tool_get_current_conflicts(scheduler: Scheduler) -> dict[str, Any]:
    """
    EVALUATOR tool: return a JSON-safe snapshot of all current conflicts.

    The LLM calls this after making moves to verify the schedule is clean.
    """
    conflicts = scheduler.get_conflicts()
    items: list[dict] = []
    for (p1, t1), (p2, t2) in conflicts:
        assert t1.start_time is not None and t2.start_time is not None
        overlap_start = max(t1.start_time, t2.start_time)
        overlap_end = min(t1.start_time + t1.duration, t2.start_time + t2.duration)
        items.append({
            "pet1": p1.name, "task1": t1.task_name,
            "start1": t1.start_time_str, "duration1": t1.duration,
            "priority1": t1.priority, "frequency1": t1.frequency,
            "pet2": p2.name, "task2": t2.task_name,
            "start2": t2.start_time_str, "duration2": t2.duration,
            "priority2": t2.priority, "frequency2": t2.frequency,
            "overlap_minutes": overlap_end - overlap_start,
        })
    return {"count": len(conflicts), "conflicts": items}


# ---------------------------------------------------------------------------
# Prompt helpers
# ---------------------------------------------------------------------------

def _format_conflict_list(scheduler: Scheduler) -> str:
    """Render current conflicts as numbered plain-text for the LLM system prompt."""
    conflicts = scheduler.get_conflicts()
    if not conflicts:
        return "(none)"
    lines: list[str] = []
    for i, ((p1, t1), (p2, t2)) in enumerate(conflicts, 1):
        assert t1.start_time is not None and t2.start_time is not None
        overlap = (
            min(t1.start_time + t1.duration, t2.start_time + t2.duration)
            - max(t1.start_time, t2.start_time)
        )
        lines.append(
            f"{i}. [{p1.name}] {t1.task_name} "
            f"({t1.start_time_str}–{_hhmm(t1.start_time + t1.duration)}, "
            f"{t1.duration} min, {t1.priority}, {t1.frequency})"
            f"  overlaps  "
            f"[{p2.name}] {t2.task_name} "
            f"({t2.start_time_str}–{_hhmm(t2.start_time + t2.duration)}, "
            f"{t2.duration} min, {t2.priority}, {t2.frequency})"
            f"  by {overlap} min"
        )
    return "\n".join(lines)


def _format_task_context(scheduler: Scheduler) -> str:
    """List all incomplete timed tasks so the LLM has full time-window awareness."""
    lines: list[str] = []
    for pet, task in scheduler.get_all_tasks():
        if task.start_time is not None and not task.completed:
            lines.append(
                f"  [{pet.name}] {task.task_name}: "
                f"{task.start_time_str}–{_hhmm(task.start_time + task.duration)}"
                f" ({task.priority}, {task.frequency})"
            )
    return "\n".join(lines) if lines else "  (no timed tasks)"


# ---------------------------------------------------------------------------
# Gemini tool declarations
# ---------------------------------------------------------------------------

def _build_gemini_tools(types: Any) -> list:
    """Construct the list of Gemini FunctionDeclaration objects for all three tools."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="find_slot",
                    description=(
                        "Find the earliest available time gap that can fit a task of the given "
                        "duration. Always call this before reschedule_task."
                    ),
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={
                            "duration": types.Schema(
                                type=types.Type.INTEGER,
                                description="Required gap size in minutes.",
                            ),
                            "start_after_minutes": types.Schema(
                                type=types.Type.INTEGER,
                                description="Earliest start in minutes from midnight (default 360 = 06:00).",
                            ),
                            "end_by_minutes": types.Schema(
                                type=types.Type.INTEGER,
                                description="Latest finish in minutes from midnight (default 1320 = 22:00).",
                            ),
                        },
                        required=["duration"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="reschedule_task",
                    description="Move a task to a new start time. Use the slot_minutes returned by find_slot.",
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={
                            "pet_name": types.Schema(
                                type=types.Type.STRING,
                                description="Exact name of the pet that owns the task.",
                            ),
                            "task_name": types.Schema(
                                type=types.Type.STRING,
                                description="Exact name of the task to move.",
                            ),
                            "new_start_minutes": types.Schema(
                                type=types.Type.INTEGER,
                                description="New start time in minutes from midnight.",
                            ),
                        },
                        required=["pet_name", "task_name", "new_start_minutes"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_current_conflicts",
                    description=(
                        "Return all current scheduling conflicts. "
                        "Call after making moves to verify the schedule is clean."
                    ),
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={},
                    ),
                ),
            ]
        )
    ]


# ---------------------------------------------------------------------------
# Tool dispatcher — routes Gemini function-call names to Python implementations
# ---------------------------------------------------------------------------

def _dispatch_tool(
    name: str,
    args: dict,
    scheduler: Scheduler,
    report: AgentReport,
) -> dict:
    """
    Execute the named tool and update the report in place.

    Also records every reschedule_task call in report.moves so app.py can
    revert all changes if the user dismisses the output guardrail.
    """
    if name == "find_slot":
        result = tool_find_slot(
            scheduler,
            duration=int(args.get("duration", 30)),
            start_after_minutes=int(args.get("start_after_minutes", 360)),
            end_by_minutes=int(args.get("end_by_minutes", 1320)),
        )
        if result["found"]:
            report.log.append(
                f"find_slot({args.get('duration')} min) → "
                f"{result['slot_str']}–{result['end_str']}"
            )
        else:
            report.log.append(f"find_slot({args.get('duration')} min) → no slot: {result['message']}")
        return result

    elif name == "reschedule_task":
        pet_name = str(args.get("pet_name", ""))
        task_name = str(args.get("task_name", ""))
        new_start = int(args.get("new_start_minutes", 0))

        # Snapshot old start BEFORE the move (needed for undo in app.py)
        old_start: int | None = None
        pet = scheduler.owner.get_pet(pet_name)
        if pet:
            task = pet.get_task(task_name)
            if task:
                old_start = task.start_time

        result = tool_reschedule_task(scheduler, pet_name, task_name, new_start)

        if result["success"]:
            report.resolved.append(result["message"])
            report.moves.append(
                {
                    "pet_name": pet_name,
                    "task_name": task_name,
                    "old_start": old_start,        # None if was unscheduled before
                    "new_start": new_start,
                }
            )
        else:
            report.log.append(f"reschedule failed: {result['message']}")
        return result

    elif name == "get_current_conflicts":
        result = tool_get_current_conflicts(scheduler)
        report.log.append(f"Verification: {result['count']} conflict(s) remaining.")
        return result

    else:
        logger.warning("Unknown tool called by LLM: %s", name)
        return {"error": f"Unknown tool: {name}"}


# ---------------------------------------------------------------------------
# Single Gemini session  (PLANNER + EXECUTOR inner loop)
# ---------------------------------------------------------------------------

def _run_agent_session(
    client: Any,
    types: Any,
    scheduler: Scheduler,
    report: AgentReport,
    session_num: int,
) -> None:
    """
    Run one multi-turn Gemini tool-use conversation.

    The LLM acts as PLANNER: it reasons about which task to move and emits
    function calls. We act as EXECUTOR: dispatch each call, send results back.
    The loop ends when the LLM emits a text-only response (no more tool calls)
    or the MAX_TOOL_ROUNDS safety cap is hit.
    """
    tools = _build_gemini_tools(types)
    conflict_text = _format_conflict_list(scheduler)
    task_context = _format_task_context(scheduler)

    user_message = (
        f"Session {session_num}: resolve these scheduling conflicts.\n\n"
        f"Conflicts:\n{conflict_text}\n\n"
        f"Current timed tasks:\n{task_context}\n\n"
        "Use find_slot then reschedule_task for each conflict. "
        "Finish by calling get_current_conflicts to verify the result."
    )

    contents: list = [
        types.Content(role="user", parts=[types.Part(text=user_message)])
    ]

    report.log.append(
        f"Session {session_num}: {len(scheduler.get_conflicts())} conflict(s) sent to agent."
    )
    logger.info("Session %d: starting Gemini tool-use loop.", session_num)

    MAX_TOOL_ROUNDS = 20  # practical inner guard — prevents runaway API usage
    for round_num in range(1, MAX_TOOL_ROUNDS + 1):
        logger.debug("Session %d, round %d.", session_num, round_num)

        response = client.models.generate_content(
            model=_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=_SYSTEM_PROMPT,
                tools=tools,
            ),
        )

        candidate = response.candidates[0]
        contents.append(candidate.content)

        # Collect any function calls from this response
        func_calls = [
            part.function_call
            for part in candidate.content.parts
            if hasattr(part, "function_call") and part.function_call is not None
        ]

        if not func_calls:
            # PLANNER finished — extract summary text and end the session
            final_text = "".join(
                part.text
                for part in candidate.content.parts
                if hasattr(part, "text") and part.text
            ).strip()
            if final_text:
                report.log.append(f"Agent summary: {final_text}")
            logger.info("Session %d complete — no more tool calls.", session_num)
            return

        # EXECUTOR: run each tool call and collect responses
        tool_response_parts: list = []
        for fc in func_calls:
            name = fc.name
            args = dict(fc.args) if fc.args else {}
            logger.info("Tool call: %s(%s)", name, args)
            result = _dispatch_tool(name, args, scheduler, report)
            logger.info("Tool result: %s", result)
            tool_response_parts.append(
                types.Part.from_function_response(name=name, response=result)
            )

        contents.append(types.Content(role="user", parts=tool_response_parts))

    report.log.append(
        f"Session {session_num}: reached {MAX_TOOL_ROUNDS} tool rounds — stopping inner loop."
    )
    logger.warning("Session %d: max tool rounds (%d) reached.", session_num, MAX_TOOL_ROUNDS)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run_conflict_resolution(scheduler: Scheduler) -> AgentReport:
    """
    Run the full agentic conflict-resolution pipeline for PawPal+.

    Layer summary
    ─────────────
    INPUT GUARDRAIL   Returns immediately if scheduler.get_conflicts() is empty.
                      Prevents unnecessary API calls and unwanted LLM runs.

    PLANNER           Gemini LLM receives conflict list + full task context and
                      decides which task is safest to move (weighs priority,
                      frequency, duration). Emits tool calls.

    EXECUTOR          tool_find_slot() and tool_reschedule_task() implement the
                      actual schedule changes on the live Task objects.

    EVALUATOR         After each agent session, get_conflicts() is re-run.
                      A clean result breaks the outer loop early.

    EXECUTION GUARD   Outer loop runs at most MAX_RETRIES sessions. If conflicts
                      remain after all retries, they are added to report.unresolved
                      and the function returns a partial result.

    OUTPUT GUARDRAIL  This function returns an AgentReport but does NOT persist
                      anything. app.py presents the report to the owner and saves
                      (or reverts) based on their Accept / Dismiss choice.

    Args:
        scheduler: The active Scheduler whose Task objects may be mutated.

    Returns:
        AgentReport with resolved/unresolved/moves/log fields populated.
        Task objects in scheduler are already modified; caller decides fate.
    """
    report = AgentReport()

    # ── INPUT GUARDRAIL ────────────────────────────────────────────────────
    initial_conflicts = scheduler.get_conflicts()
    if not initial_conflicts:
        msg = "Input guardrail: no conflicts detected — agent not needed."
        logger.info(msg)
        report.log.append(msg)
        return report

    n_initial = len(initial_conflicts)
    logger.info("Input guardrail passed: %d conflict(s). Starting agent.", n_initial)
    report.log.append(f"Detected {n_initial} conflict(s). Starting conflict-resolution agent.")

    # ── Prerequisite checks ────────────────────────────────────────────────
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        msg = "GEMINI_API_KEY is not set. Export it with: export GEMINI_API_KEY=your_key"
        logger.error(msg)
        report.error = msg
        for (p1, t1), (p2, t2) in initial_conflicts:
            report.unresolved.append(f"[{p1.name}] {t1.task_name} ↔ [{p2.name}] {t2.task_name}")
        return report

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        msg = "google-genai is not installed. Run: pip install 'google-genai>=1.0'"
        logger.error(msg)
        report.error = msg
        for (p1, t1), (p2, t2) in initial_conflicts:
            report.unresolved.append(f"[{p1.name}] {t1.task_name} ↔ [{p2.name}] {t2.task_name}")
        return report

    client = genai.Client(api_key=api_key)

    # ── AGENT LOOP (PLANNER → EXECUTOR → EVALUATOR → EXECUTION GUARDRAIL) ─
    for attempt in range(1, MAX_RETRIES + 1):
        current_conflicts = scheduler.get_conflicts()

        # EVALUATOR: check before spending another session
        if not current_conflicts:
            report.log.append("Verification: Schedule is now conflict-free. ✅")
            logger.info("All conflicts resolved after %d session(s).", attempt - 1)
            break

        logger.info(
            "Agent session %d/%d: %d conflict(s) remaining.",
            attempt, MAX_RETRIES, len(current_conflicts),
        )
        report.log.append(
            f"Session {attempt}/{MAX_RETRIES}: {len(current_conflicts)} conflict(s) to address."
        )

        try:
            _run_agent_session(client, types, scheduler, report, session_num=attempt)
        except Exception as exc:
            exc_str = str(exc)
            logger.exception("Session %d failed: %s", attempt, exc)
            if "429" in exc_str or "RESOURCE_EXHAUSTED" in exc_str:
                report.error = (
                    "Rate limit hit (429 RESOURCE_EXHAUSTED). "
                    "The Gemini free-tier quota for this minute was exceeded. "
                    "Wait ~1 minute and try again, or check your usage at https://ai.dev/rate-limit"
                )
            else:
                report.error = f"Agent error in session {attempt}: {exc}"
            break

        # EVALUATOR: check after session
        remaining = scheduler.get_conflicts()
        if not remaining:
            report.log.append("Verification: Schedule is now conflict-free. ✅")
            logger.info("All conflicts resolved.")
            break

        if attempt == MAX_RETRIES:
            # ── EXECUTION GUARDRAIL ────────────────────────────────────────
            msg = (
                f"Execution guardrail: {MAX_RETRIES} sessions exhausted — "
                f"{len(remaining)} conflict(s) could not be resolved."
            )
            logger.warning(msg)
            report.log.append(f"⚠️ {msg}")
            for (p1, t1), (p2, t2) in remaining:
                key = f"[{p1.name}] {t1.task_name} ↔ [{p2.name}] {t2.task_name}"
                if key not in report.unresolved:
                    report.unresolved.append(key)

    return report
