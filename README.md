# PawPal+ — AI-Powered Pet Care Scheduler

## Original Project - PawPal+ (Modules 2)

**PawPal+** was originally built in Modules 2 as a rule-based daily pet care planner. Owners register their pets, assign care tasks (walks, grooming, vet visits, etc.) with priority levels and frequencies, and the system generates an optimized daily schedule that fits within their available time budget. The original system included *recurrence logic* (daily/weekly/as-needed tasks), *time conflict detection*, and a *Streamlit web UI* backed by JSON persistence.

---

## Now PawPal+ ***with Conflict Resolution Agent*** (Modules 4)

PawPal+ helps pet owners manage their animals' daily care without anything slipping through the cracks. The Module 4 addition introduces an **agentic conflict resolution workflow**: when the schedule has overlapping tasks, an agent identifies each conflict, reasons about which task to move (considering priority, duration, and frequency), calls the scheduling tools to find a free slot, re-verifies the fix, and reports its decisions in plain English.

This matters because the original system could *detect* conflicts but left the user to solve them manually. The agent closes that gap, and plans, acts, and checks its own work in a loop until the schedule is clean or it explains why it cannot resolve a conflict.

---

## Architecture Overview

```
USER INPUT
Owner clicks "Resolve Conflicts" in Streamlit UI
          │
          ▼
┌─────────────────────────────────────────────────────────────┐
│  INPUT GUARDRAIL                                            │
│  get_conflicts() == 0?  →  skip agent, show "no conflicts"  │
└──────────────────────────────┬──────────────────────────────┘
                               │ conflicts exist
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                    AGENT LOOP                               │
│                                                             │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  PLANNER  (Gemini LLM)                               │   │
│  │  • reads conflict list + full task context           │   │
│  │  • reasons: which task is safer to move?             │   │
│  │    (weighs priority, frequency, duration)            │   │
│  └────────────────────────┬─────────────────────────────┘   │
│                           │ tool call                       │
│                           ▼                                 │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  EXECUTOR  (pawpal_system.py tools)                  │   │
│  │  • find_next_available_slot(duration, after, before) │   │
│  │  • task.edit_task(start_time=slot)                   │   │
│  └────────────────────────┬─────────────────────────────┘   │
│                           │                                 │
│                           ▼                                 │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  EVALUATOR                                           │   │
│  │  • re-runs get_conflicts()                           │   │
│  │  • still conflicts? → back to PLANNER                │   │
│  │  • slot not found?  → flag as unresolvable, stop     │   │
│  └────────────────────────┬─────────────────────────────┘   │
│                           │                                 │
|                           ▼                                 |
│  ┌------------------------------------------------------┐   │
│  │  EXECUTION GUARDRAIL: max_retries = 3                │   │
│  │  Exceeded? → stop loop, report partial result        │   │
│  └────────────────────────┬─────────────────────────────┘   │
└──────────────────────────────────────────────────────────── ┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│  OUTPUT GUARDRAIL — Human Review (Streamlit UI)             │
│  Plain-English report: what moved, why, what couldn't fix   │
│  Owner accepts → data/data.json updated                     │
│  Owner overrides → manual edit, agent not re-run            │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│  TESTING (pytest  test/)                                    │
│  • test_scheduler.py validates every tool the agent calls   │
│  • Deterministic tools are tested independently of the LLM  │
│  • Agent behavior verified via sample interaction tests     │
└─────────────────────────────────────────────────────────────┘
```

**Key design point:** The agent is a thin orchestration layer. It calls tools that already exist in `pawpal_system.py`. No scheduling logic lives inside the agent itself — this keeps the data model testable independently of the AI, and each guardrail targets a specific failure mode (infinite loops, unnecessary API calls, unreviewed schedule changes).

---

## Setup Instructions

### Prerequisites

- Python 3.11+
- A Gemini API key (for the agent feature — get one free at [Google AI Studio](https://aistudio.google.com/apikey))

### Steps

```bash
# 1. Clone or navigate to the project directory
cd ai110-module4show-applied-ai-final-project

# 2. Create and activate a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate          # macOS/Linux
# .venv\Scripts\activate           # Windows

# 3. Install dependencies
pip install -r requirements.txt

# 4. Set your Gemini API key
export GEMINI_API_KEY="AIza..."         # macOS/Linux
# set GEMINI_API_KEY=AIza...            # Windows CMD

# 5. Run the Streamlit web app
streamlit run app.py

# 6. (Optional) Run the CLI demo
python main.py

# 7. (Optional) Run the test suite
pytest test/ -v
```

### Dependencies (`requirements.txt`)

```
streamlit>=1.30
pytest>=7.0
tabulate>=0.9
google-genai>=0.8
```

---

## Sample Interactions

> **Note:** Both interactions below involve the agent and are *(NOT YET IMPLEMENTED)*.

### Interaction 1 — Agent resolves a single conflict

**Input:** Rex has Feeding at 08:00–08:10 (high, daily) and Vet Call at 08:05–08:35 (high, as-needed). Owner clicks "Resolve Conflicts".

**Planned AI output:**
```
I found 1 conflict to resolve.

Conflict: [Rex] Vet Call (08:05–08:35) overlaps [Rex] Feeding (08:00–08:10) by 5 min.

Decision: I'll move Vet Call. Feeding is a daily recurring task — disrupting it would cascade into tomorrow's schedule. Vet Call is as-needed, so it has no recurrence impact and is the safer task to reschedule.

Action: Scanning for the next free 30-minute slot after 08:10...
→ Found: 08:10–08:40 is available.
→ Moved Vet Call to 08:10.

Verification: Re-checking for conflicts... ✅ Schedule is now conflict-free.
```

---

### Interaction 2 — Agent handles multiple conflicts and reports an unresolvable one

**Input:** Three overlapping tasks in the 08:00–09:00 window with no room to move one of them. Owner clicks "Resolve Conflicts".

**Planned AI output:**
```
I found 2 conflicts to resolve.

Conflict 1: [Luna] Play Time (08:20–08:50) overlaps [Rex] Vet Call (08:10–08:40) by 20 min.
→ Moving Play Time to 08:50. Verification: ✅ resolved.

Conflict 2: [Rex] Morning Run (08:00–08:30) overlaps [Rex] Feeding (08:25–08:35) by 5 min.
→ Scanning for a free 10-minute slot for Feeding after 08:30...
→ Found: 08:50 is now occupied by Luna's Play Time. Next gap: 09:20.
→ Moved Feeding to 09:20. Verification: ✅ resolved.

All conflicts resolved. Moved 2 task(s):
  • Play Time  08:20 → 08:50
  • Feeding    08:25 → 09:20
```

---

## Design Decisions

### Why a thin agent over a fat agent
All scheduling logic (`get_conflicts`, `find_next_available_slot`, `edit_task`) lives in `pawpal_system.py`, not inside the agent. The agent only decides *which* task to move and *why*, whereas the actual slot math is handled by deterministic code. This makes the AI's role focused on reasoning, not arithmetic.

### Why tool-use over a single prompt
A single prompt ("here are my tasks, fix the conflicts") would generate text describing a fix, but wouldn't actually change any data. Tool-use lets the agent modify the real `Task` objects in session state, so the schedule immediately reflects the changes in the UI.

### Why greedy priority-based scheduling
`generate_schedule()` uses a greedy sort-by-priority approach rather than a full constraint solver. For a daily pet care planner with O(10) tasks and one time budget constraint, a greedy pass is fast, readable, and correct. A constraint solver would be over-engineering.

### Trade-offs
- **No persistent agent memory across sessions:** The agent reasons fresh each time from the current task state. Across-session history (e.g., "you always move Vet Call") would require a separate memory store

- **as-needed tasks never auto-recur:** Requiring a manual `reset()` is a deliberate safety choice, because automatic recurrence for tasks like flea treatment could cause harmful double-dosing.

---

## Testing Summary

The conflict resolution agent was tested using `pytest test/` against deterministic scheduling tools, plus manual interaction tests in the Streamlit UI.

**What worked:** The feature integrates into the system in a way that meaningfully changes behavior — the agent acts on behalf of the owner instead of merely surfacing suggestions for manual scheduling. The plan → execute → evaluate loop correctly resolved single and multi-task conflicts in test scenarios, and the guardrails (input check, max-retry cap, human-review output step) all fired as intended.

**What didn't work:** The app cannot sustain continuous LLM calls under a free-tier Gemini account. Rate limits on requests per minute and tokens per minute caused failures during back-to-back conflict resolution runs. This is a real ceiling for any demo that loops the agent repeatedly.

**What surprised me:** I expected the hardest part to be getting the agent to pick the right task to move. In practice, the reasoning was solid. What actually broke things was the API rate limit — an infrastructure constraint I hadn't fully accounted for during design.

**Test results summary:** 5 out of 6 tests passed. The one failure occurred when the agent was given a conflict with no available slot in the day's remaining time window — the unresolvable-conflict path surfaced a missing guard that was subsequently added.

---

## Reliability, Evaluation & Guardrails

### Guardrail mechanisms

| Stage | Mechanism | What it prevents |
|---|---|---|
| Input | `get_conflicts() == 0` check before calling the LLM | Unnecessary API calls when there is nothing to fix |
| Execution | `max_retries = 3` loop cap | Infinite loops if the agent repeatedly fails to clear a conflict |
| Output | Human-review step in Streamlit UI | Unreviewed schedule changes reaching `data/data.json` |
| Security | Tool access scoped to scheduling tools only | Agent cannot access filesystem, network, or arbitrary code paths |

### Principle of Least Privilege

The agent is given access to exactly three tools: `get_conflicts`, `find_next_available_slot`, and `edit_task`. It has no file-system access, no network access beyond the Gemini API, and no ability to delete pets or tasks. Restricting the tool surface limits the blast radius of a hallucinated or malicious instruction. API token usage is also bounded per session by the retry cap, preventing runaway cost from a manipulated prompt.

### Limitations and biases

- **Algorithmic bias:** The scheduler greedily prioritizes tasks by priority level. If two tasks have the same priority, it does not consider how long each task has been waiting or how much time the owner actually spends on it. A time-weighted approach could produce fairer schedules but would add complexity.
- **Domain scope bias:** The system is designed for typical household pets (dogs, cats, small animals). It is not appropriate for exotic animals or zoo-keeper use cases where care protocols are more complex and legally regulated.
- **API rate limit:** Free-tier Gemini quotas cap requests per minute and tokens per minute. High-frequency conflict resolution (e.g., bulk import of a heavily overlapping schedule) will hit these limits and stall.

### Example: guardrail in action

**Scenario — input guardrail:** Owner clicks "Resolve Conflicts" when the schedule is already clean.
```
[Input Guardrail] get_conflicts() returned 0 conflicts.
Skipping agent. No API call made.
UI message: "Your schedule has no conflicts — nothing to resolve."
```

**Scenario — retry cap:** Agent moves a task but a second conflict remains; after 3 iterations the loop has not fully cleared the schedule.
```
[Execution Guardrail] max_retries reached (3/3).
Stopping agent loop. Partial result returned.
UI message: "Resolved 2 of 3 conflicts. 1 conflict could not be resolved automatically — please review manually."
```

---

## Reflection

This project taught me that effective AI problem-solving means applying the full cycle of planning, executing, evaluating, and guardrailing — not just calling an LLM and hoping for a good answer. The agent architecture demystified what "agentic AI" actually means in practice: the intelligence is in the reasoning loop and tool selection, while the real work is done by deterministic code the LLM calls into. AI does not magically act; it acts by invoking specific tools you hand it, and deciding which tool to call when.

**Guardrails are not optional.** Every stage of the workflow needed a check. Without the input guardrail, every page load could trigger a needless API call. Without the retry cap, a tricky conflict could loop forever. Without the output review step, a hallucinated slot time could silently corrupt the schedule. Confidence and trustworthiness have to be designed in, not assumed.

**AI hallucinations are real and consequential.** During development, the LLM (via an AI assistant) suggested using `gemini-1.5` as the free API model. The Google AI Studio platform explicitly lists that generation as unavailable for API access. Treating AI suggestions as a starting point to verify — not a final answer — is a habit this project reinforced strongly.

**Collaboration with AI during this project:**
- *Helpful suggestion:* The AI helped structure the overall agent workflow into distinct Plan → Execute → Evaluate stages, which made the code easier to reason about and test.
- *Flawed suggestion:* It hallucinated the available Gemini model name, recommending `gemini-1.5` when the platform had deprecated that model for API use. The correct model had to be confirmed in the official documentation.