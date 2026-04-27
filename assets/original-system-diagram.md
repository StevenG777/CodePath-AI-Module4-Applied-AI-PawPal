# PawPal+ Original System Diagram (Module 2)

Rule-based only — no AI, no agent loop.

```
USER INPUT (Streamlit UI — app.py)
Owner name │ Pet name │ Task details │ Available minutes
          │
          ▼
┌─────────────────────────────────────────────────────────────┐
│  DATA MODEL  (pawpal_system.py)                             │
│                                                             │
│  Owner ──owns──▶ Pet ──owns──▶ Task                         │
│                               • task_name                   │
│                               • duration                    │
│                               • priority (high/med/low)     │
│                               • frequency (daily/weekly/    │
│                                           as-needed)        │
│                               • start_time (optional)       │
│                               • completed / next_due_date   │
└──────────────────────────────┬──────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────┐
│  SCHEDULER  (rule-based, no AI)                             │
│                                                             │
│  generate_schedule()                                        │
│  • filter: incomplete tasks that are due today              │
│  • sort:   high → medium → low priority                     │
│  • greedy: add tasks until available_minutes exhausted      │
│                                                             │
│  get_conflicts()                                            │
│  • compare every pair of timed tasks                        │
│  • flag overlaps using interval math: s1 < e2 AND s2 < e1   │
│                                                             │
│  find_next_available_slot()                                 │
│  • scan timed tasks sorted by start_time                    │
│  • return first gap that fits requested duration            │
│                                                             │
│  advance_day()                                              │
│  • reset tasks whose next_due_date has arrived              │
└──────────────┬───────────────────────────┬──────────────────┘
               │                           │
               ▼                           ▼
┌──────────────────────────┐   ┌───────────────────────────┐
│  SCHEDULE DISPLAY (UI)   │   │  CONFLICT WARNING (UI)    │
│  Cards grouped by        │   │  Lists overlapping pairs  │
│  priority — high first   │   │  with overlap duration    │
│  Time used / budget      │   │                           │
└──────────────────────────┘   │  ⛔ Stops here.           |
                               │  No automatic fix.        │
                               │  Human must resolve       │
                               │  manually.                │
                               └───────────────────────────┘
               │
               ▼
┌─────────────────────────────────────────────────────────────┐
│  PERSISTENCE  (data/data.json)                              │
│  Owner.save_to_json() / Owner.load_from_json()              │
│  Full state restored on next Streamlit session              │
└─────────────────────────────────────────────────────────────┘
               │
               ▼
┌─────────────────────────────────────────────────────────────┐
│  TESTING  (pytest  test/)                                   │
│  test_task.py      — validation, recurrence, edge cases     │
│  test_pet.py       — add/remove/get task                    │
│  test_owner.py     — pet management, JSON round-trip        │
│  test_scheduler.py — schedule gen, sort, filter, conflicts  │
│  conftest.py       — shared fixtures                        │
│                                                             │
│  Human reviews test results — no automated CI configured    │
└─────────────────────────────────────────────────────────────┘
```

## What this diagram shows

- **No AI component** — every decision is a coded rule
- **Human is the only evaluator** — conflict warnings surface information but take no action
- **Data flows one direction**: input → model → scheduler → display → persistence
- **No feedback loop** — the scheduler runs once and stops; there is no retry or self-correction
- **Testing is the only automated check** on system correctness
