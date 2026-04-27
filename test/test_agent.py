"""
test_agent.py — Tests for conflict_agent.py.

Strategy: test every deterministic layer independently of the LLM.
  - tool_find_slot       → pure Scheduler math, no API call needed
  - tool_reschedule_task → direct Task mutation, no API call needed
  - tool_get_current_conflicts → wraps Scheduler.get_conflicts(), no API call
  - _format_conflict_list / _format_task_context → string helpers
  - run_conflict_resolution INPUT GUARDRAIL → returns early when no conflicts (no API call)
  - run_conflict_resolution missing key → returns error report (no API call)
  - AgentReport.to_markdown() → rendering logic
  - move-undo logic → verify old_start is captured correctly in report.moves

LLM-dependent behavior (Planner session, Evaluator after real moves) is
validated in the README sample interactions and not stubbed here.
"""
import os
import pytest
from pawpal_system import Task, Pet, Owner, Scheduler
from conflict_agent import (
    AgentReport,
    tool_find_slot,
    tool_reschedule_task,
    tool_get_current_conflicts,
    _format_conflict_list,
    _format_task_context,
    run_conflict_resolution,
    _dispatch_tool,
)


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def clean_scheduler():
    """Two pets, two tasks each, no overlapping start times."""
    owner = Owner("TestOwner")
    rex = Pet("Rex", "TestOwner")
    luna = Pet("Luna", "TestOwner")
    rex.add_task(Task("Feeding",     duration=10, priority="high",   frequency="daily",     start_time=480))  # 08:00–08:10
    rex.add_task(Task("Morning Run", duration=30, priority="high",   frequency="daily",     start_time=420))  # 07:00–07:30
    luna.add_task(Task("Brushing",   duration=15, priority="medium", frequency="daily",     start_time=510))  # 08:30–08:45
    luna.add_task(Task("Playtime",   duration=20, priority="low",    frequency="as-needed", start_time=600))  # 10:00–10:20
    owner.add_pet(rex)
    owner.add_pet(luna)
    return Scheduler(owner, available_minutes=120)


@pytest.fixture
def conflicting_scheduler():
    """
    Rex: Feeding 08:00–08:10, Vet Call 08:05–08:35  → 5 min overlap
    Luna: Playtime 08:20–08:50  overlaps Vet Call 08:05–08:35  → 15 min overlap
    """
    owner = Owner("TestOwner")
    rex = Pet("Rex", "TestOwner")
    luna = Pet("Luna", "TestOwner")
    rex.add_task(Task("Feeding",  duration=10, priority="high",   frequency="daily",     start_time=480))   # 08:00–08:10
    rex.add_task(Task("Vet Call", duration=30, priority="high",   frequency="as-needed", start_time=485))   # 08:05–08:35
    luna.add_task(Task("Playtime",duration=30, priority="medium", frequency="daily",     start_time=500))   # 08:20–08:50
    owner.add_pet(rex)
    owner.add_pet(luna)
    return Scheduler(owner, available_minutes=120)


# ---------------------------------------------------------------------------
# tool_find_slot
# ---------------------------------------------------------------------------

class TestToolFindSlot:
    def test_empty_schedule_returns_start_after(self, clean_scheduler):
        # Remove all timed tasks to get a completely open day
        owner = Owner("Sam")
        owner.add_pet(Pet("Cleo", "Sam"))
        sched = Scheduler(owner)
        result = tool_find_slot(sched, duration=30, start_after_minutes=360)
        assert result["found"] is True
        assert result["slot_minutes"] == 360
        assert result["slot_str"] == "06:00"

    def test_finds_gap_after_blocking_task(self, clean_scheduler):
        # Rex has Morning Run 07:00–07:30 (420–450).
        # start_after=430 falls inside the run, so the first free slot is 450 (07:30).
        result = tool_find_slot(clean_scheduler, duration=30, start_after_minutes=430, end_by_minutes=480)
        assert result["found"] is True
        assert result["slot_minutes"] == 450  # 07:30

    def test_returns_none_when_no_gap(self, clean_scheduler):
        # Ask for a 1000-minute slot — never fits in a day
        result = tool_find_slot(clean_scheduler, duration=1000)
        assert result["found"] is False
        assert "No" in result["message"]

    def test_zero_duration_returns_not_found(self, clean_scheduler):
        result = tool_find_slot(clean_scheduler, duration=0)
        assert result["found"] is False

    def test_found_result_has_slot_str_and_end_str(self, clean_scheduler):
        owner = Owner("Sam")
        owner.add_pet(Pet("Cleo", "Sam"))
        sched = Scheduler(owner)
        result = tool_find_slot(sched, duration=60, start_after_minutes=480)
        assert result["found"] is True
        assert "slot_str" in result
        assert "end_str" in result
        # slot_str and end_str should be HH:MM formatted
        assert ":" in result["slot_str"]
        assert ":" in result["end_str"]

    def test_respects_end_by_limit(self, clean_scheduler):
        owner = Owner("Sam")
        owner.add_pet(Pet("Cleo", "Sam"))
        sched = Scheduler(owner)
        # Ask for 30 min, but end_by=400 and start_after=390 → only 10 min window
        result = tool_find_slot(sched, duration=30, start_after_minutes=390, end_by_minutes=400)
        assert result["found"] is False

    def test_ignores_completed_tasks(self, clean_scheduler):
        # Complete Rex's Morning Run — it should no longer block
        rex = clean_scheduler.owner.get_pet("Rex")
        rex.get_task("Morning Run").mark_complete()
        # Now 06:00–08:00 should be fully open
        result = tool_find_slot(clean_scheduler, duration=30, start_after_minutes=360, end_by_minutes=480)
        assert result["found"] is True
        assert result["slot_minutes"] == 360


# ---------------------------------------------------------------------------
# tool_reschedule_task
# ---------------------------------------------------------------------------

class TestToolRescheduleTask:
    def test_success_moves_task(self, clean_scheduler):
        result = tool_reschedule_task(clean_scheduler, "Rex", "Feeding", 600)
        assert result["success"] is True
        assert clean_scheduler.owner.get_pet("Rex").get_task("Feeding").start_time == 600

    def test_records_old_and_new_start(self, clean_scheduler):
        result = tool_reschedule_task(clean_scheduler, "Rex", "Feeding", 600)
        assert result["old_start_minutes"] == 480
        assert result["new_start_minutes"] == 600

    def test_unknown_pet_returns_failure(self, clean_scheduler):
        result = tool_reschedule_task(clean_scheduler, "Ghost", "Feeding", 600)
        assert result["success"] is False
        assert "Ghost" in result["message"]

    def test_unknown_task_returns_failure(self, clean_scheduler):
        result = tool_reschedule_task(clean_scheduler, "Rex", "NoSuchTask", 600)
        assert result["success"] is False
        assert "NoSuchTask" in result["message"]

    def test_message_contains_old_and_new_time(self, clean_scheduler):
        result = tool_reschedule_task(clean_scheduler, "Rex", "Feeding", 540)
        assert "08:00" in result["message"]   # old start
        assert "09:00" in result["message"]   # new start (540 min = 09:00)

    def test_original_task_unscheduled_then_moved(self):
        """task.start_time is None before move — should succeed."""
        owner = Owner("Sam")
        pet = Pet("Cleo", "Sam")
        pet.add_task(Task("Walk", duration=30, priority="high"))  # no start_time
        owner.add_pet(pet)
        sched = Scheduler(owner)
        result = tool_reschedule_task(sched, "Cleo", "Walk", 480)
        assert result["success"] is True
        assert result["old_start_minutes"] is None
        assert pet.get_task("Walk").start_time == 480


# ---------------------------------------------------------------------------
# tool_get_current_conflicts
# ---------------------------------------------------------------------------

class TestToolGetCurrentConflicts:
    def test_clean_schedule_returns_zero(self, clean_scheduler):
        result = tool_get_current_conflicts(clean_scheduler)
        assert result["count"] == 0
        assert result["conflicts"] == []

    def test_conflicting_schedule_returns_correct_count(self, conflicting_scheduler):
        result = tool_get_current_conflicts(conflicting_scheduler)
        assert result["count"] >= 1

    def test_conflict_dict_has_expected_keys(self, conflicting_scheduler):
        result = tool_get_current_conflicts(conflicting_scheduler)
        assert result["count"] > 0
        conflict = result["conflicts"][0]
        for key in ("pet1", "task1", "start1", "pet2", "task2", "start2", "overlap_minutes"):
            assert key in conflict, f"Missing key: {key}"

    def test_overlap_minutes_is_positive(self, conflicting_scheduler):
        result = tool_get_current_conflicts(conflicting_scheduler)
        for c in result["conflicts"]:
            assert c["overlap_minutes"] > 0

    def test_resolving_conflict_reduces_count(self, conflicting_scheduler):
        before = tool_get_current_conflicts(conflicting_scheduler)["count"]
        # Move Vet Call to 09:00 (540) — well clear of all other tasks
        tool_reschedule_task(conflicting_scheduler, "Rex", "Vet Call", 540)
        after = tool_get_current_conflicts(conflicting_scheduler)["count"]
        assert after < before


# ---------------------------------------------------------------------------
# Prompt-format helpers
# ---------------------------------------------------------------------------

class TestFormatHelpers:
    def test_format_conflict_list_none_when_clean(self, clean_scheduler):
        text = _format_conflict_list(clean_scheduler)
        assert text == "(none)"

    def test_format_conflict_list_numbered_entries(self, conflicting_scheduler):
        text = _format_conflict_list(conflicting_scheduler)
        assert "1." in text
        assert "overlaps" in text
        assert "min" in text

    def test_format_conflict_list_contains_pet_and_task_names(self, conflicting_scheduler):
        text = _format_conflict_list(conflicting_scheduler)
        assert "Rex" in text
        assert "Feeding" in text or "Vet Call" in text

    def test_format_task_context_empty_when_no_timed_tasks(self):
        owner = Owner("Sam")
        pet = Pet("Cleo", "Sam")
        pet.add_task(Task("Walk", duration=30, priority="high"))  # no start_time
        owner.add_pet(pet)
        sched = Scheduler(owner)
        assert "(no timed tasks)" in _format_task_context(sched)

    def test_format_task_context_lists_timed_tasks(self, clean_scheduler):
        text = _format_task_context(clean_scheduler)
        assert "Rex" in text
        assert "08:00" in text or "07:00" in text


# ---------------------------------------------------------------------------
# AgentReport.to_markdown()
# ---------------------------------------------------------------------------

class TestAgentReportMarkdown:
    def test_no_conflicts_message(self):
        report = AgentReport()
        md = report.to_markdown()
        assert "No conflicts" in md

    def test_error_shown_prominently(self):
        report = AgentReport(error="GEMINI_API_KEY is not set.")
        md = report.to_markdown()
        assert "Error" in md
        assert "GEMINI_API_KEY" in md

    def test_resolved_section_appears(self):
        report = AgentReport(resolved=["Moved [Rex] Vet Call 08:05 → 09:00."])
        md = report.to_markdown()
        assert "Resolved" in md
        assert "Vet Call" in md

    def test_unresolved_section_appears(self):
        report = AgentReport(unresolved=["[Rex] Feeding ↔ [Rex] Vet Call"])
        md = report.to_markdown()
        assert "Could Not Resolve" in md or "Resolve" in md

    def test_log_entries_appear(self):
        report = AgentReport(log=["Session 1: 2 conflict(s) to resolve."])
        report.resolved.append("Moved something.")
        md = report.to_markdown()
        assert "Agent Log" in md
        assert "Session 1" in md


# ---------------------------------------------------------------------------
# run_conflict_resolution — INPUT GUARDRAIL (no LLM needed)
# ---------------------------------------------------------------------------

class TestInputGuardrail:
    def test_returns_early_when_no_conflicts(self, clean_scheduler):
        """Input guardrail: no API call when schedule is already clean."""
        report = run_conflict_resolution(clean_scheduler)
        assert report.error is None
        assert report.resolved == []
        assert report.unresolved == []
        assert any("guardrail" in entry.lower() or "no conflicts" in entry.lower()
                   for entry in report.log)

    def test_returns_error_when_api_key_missing(self, conflicting_scheduler, monkeypatch):
        """Input guardrail passes, but missing API key sets report.error."""
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        report = run_conflict_resolution(conflicting_scheduler)
        assert report.error is not None
        assert "GEMINI_API_KEY" in report.error
        # Conflicts are listed as unresolved so the caller knows what was skipped
        assert len(report.unresolved) > 0

    def test_unresolved_lists_all_conflicts_on_missing_key(self, conflicting_scheduler, monkeypatch):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        n_conflicts = len(conflicting_scheduler.get_conflicts())
        report = run_conflict_resolution(conflicting_scheduler)
        assert len(report.unresolved) == n_conflicts


# ---------------------------------------------------------------------------
# _dispatch_tool — move recording for undo support
# ---------------------------------------------------------------------------

class TestDispatchTool:
    def test_reschedule_records_move(self, clean_scheduler):
        report = AgentReport()
        _dispatch_tool(
            "reschedule_task",
            {"pet_name": "Rex", "task_name": "Feeding", "new_start_minutes": 600},
            clean_scheduler,
            report,
        )
        assert len(report.moves) == 1
        move = report.moves[0]
        assert move["pet_name"] == "Rex"
        assert move["task_name"] == "Feeding"
        assert move["old_start"] == 480
        assert move["new_start"] == 600

    def test_failed_reschedule_does_not_record_move(self, clean_scheduler):
        report = AgentReport()
        _dispatch_tool(
            "reschedule_task",
            {"pet_name": "Ghost", "task_name": "Walk", "new_start_minutes": 600},
            clean_scheduler,
            report,
        )
        assert len(report.moves) == 0

    def test_find_slot_logs_result(self, clean_scheduler):
        report = AgentReport()
        owner = Owner("Sam")
        owner.add_pet(Pet("Cleo", "Sam"))
        sched = Scheduler(owner)
        _dispatch_tool("find_slot", {"duration": 30}, sched, report)
        assert len(report.log) == 1
        assert "find_slot" in report.log[0]

    def test_get_current_conflicts_logs_count(self, conflicting_scheduler):
        report = AgentReport()
        _dispatch_tool("get_current_conflicts", {}, conflicting_scheduler, report)
        assert any("Verification" in entry for entry in report.log)

    def test_unknown_tool_returns_error_dict(self, clean_scheduler):
        report = AgentReport()
        result = _dispatch_tool("nonexistent_tool", {}, clean_scheduler, report)
        assert "error" in result


# ---------------------------------------------------------------------------
# End-to-end undo logic (no LLM — simulate what app.py does on Dismiss)
# ---------------------------------------------------------------------------

class TestUndoLogic:
    def test_moves_can_be_reverted(self, conflicting_scheduler):
        """Simulate Accept then Dismiss: moves recorded by _dispatch_tool can restore state."""
        rex = conflicting_scheduler.owner.get_pet("Rex")
        original_start = rex.get_task("Vet Call").start_time  # 485

        # Simulate agent moving Vet Call to 540
        report = AgentReport()
        _dispatch_tool(
            "reschedule_task",
            {"pet_name": "Rex", "task_name": "Vet Call", "new_start_minutes": 540},
            conflicting_scheduler,
            report,
        )
        assert rex.get_task("Vet Call").start_time == 540

        # Simulate Dismiss — restore old start times (what app.py does)
        for move in reversed(report.moves):
            pet_obj = conflicting_scheduler.owner.get_pet(move["pet_name"])
            if pet_obj:
                task_obj = pet_obj.get_task(move["task_name"])
                if task_obj:
                    task_obj.start_time = move["old_start"]

        assert rex.get_task("Vet Call").start_time == original_start

    def test_multiple_moves_reverted_in_reverse_order(self, conflicting_scheduler):
        """All moves in a session can be undone independently."""
        report = AgentReport()
        owner = conflicting_scheduler.owner

        _dispatch_tool(
            "reschedule_task",
            {"pet_name": "Rex", "task_name": "Vet Call", "new_start_minutes": 540},
            conflicting_scheduler, report,
        )
        _dispatch_tool(
            "reschedule_task",
            {"pet_name": "Luna", "task_name": "Playtime", "new_start_minutes": 600},
            conflicting_scheduler, report,
        )

        assert len(report.moves) == 2

        for move in reversed(report.moves):
            pet_obj = owner.get_pet(move["pet_name"])
            if pet_obj:
                task_obj = pet_obj.get_task(move["task_name"])
                if task_obj:
                    task_obj.start_time = move["old_start"]

        assert owner.get_pet("Rex").get_task("Vet Call").start_time == 485
        assert owner.get_pet("Luna").get_task("Playtime").start_time == 500
