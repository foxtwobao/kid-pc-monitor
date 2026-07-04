# Temporary Unlock Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add one-time same-day unlock windows that do not clear saved daily limit or bedtime policy, while preserving manual lock priority.

**Architecture:** Store temporary unlock state on the child in `AgentState`, not `Policy`. Enforcement checks manual lock first, then active temporary unlock, then existing bedtime and daily-limit rules. The parent web panel sends an immediate signed command for temporary unlock choices and does not queue offline temporary unlocks as pending policy changes.

**Tech Stack:** Python 3, Flask, pytest, existing signed command server and inline Flask templates.

---

## File Structure

- Modify `src/state_store.py`: add `temporary_unlock_until` to `AgentState`, JSON load/save, defaults, and daily rollover.
- Modify `src/enforcement.py`: add temporary-unlock helpers and enforce priority rules.
- Modify `src/kid_service.py`: add temporary unlock command handling, deadline resolution, manual-lock clearing, and status exposure through state.
- Modify `src/web_panel.py`: map legacy/action commands, add `/action` handling, render the unlock choice layer, and add browser-side JavaScript.
- Modify `tests/test_state_store.py`: cover persistence and rollover.
- Modify `tests/test_enforcement.py`: cover active/expired temporary unlocks, manual priority, and service command behavior.
- Modify `tests/test_web_panel_status.py`: cover non-pending action behavior and locked-page UI.

---

### Task 1: Agent State Persistence

**Files:**
- Modify: `src/state_store.py`
- Test: `tests/test_state_store.py`

- [ ] **Step 1: Write failing state tests**

Add tests that construct `AgentState(..., temporary_unlock_until="2026-06-27T22:00:00+08:00")`, save/load it, and assert the value round-trips. Add rollover coverage asserting `for_today(today="2026-06-28")` clears `temporary_unlock_until`.

- [ ] **Step 2: Run red tests**

Run: `.venv/bin/python -m pytest tests/test_state_store.py -v`

Expected: FAIL because `AgentState` does not accept or expose `temporary_unlock_until`.

- [ ] **Step 3: Implement minimal state field**

Add `temporary_unlock_until: str | None` to `AgentState`, default it to `None`, load it with `data.get("temporary_unlock_until")`, and include it as `None` on date rollover.

- [ ] **Step 4: Run green tests**

Run: `.venv/bin/python -m pytest tests/test_state_store.py -v`

Expected: PASS.

---

### Task 2: Enforcement Priority

**Files:**
- Modify: `src/enforcement.py`
- Test: `tests/test_enforcement.py`

- [ ] **Step 1: Write failing enforcement tests**

Add tests that show:

- An active `temporary_unlock_until` suppresses a daily-limit lock.
- An active `temporary_unlock_until` suppresses a bedtime lock.
- An expired `temporary_unlock_until` allows normal locking.
- `active_lock_reason == "manual"` locks even when `temporary_unlock_until` is still in the future.

- [ ] **Step 2: Run red tests**

Run: `.venv/bin/python -m pytest tests/test_enforcement.py -v`

Expected: FAIL because enforcement ignores `temporary_unlock_until`.

- [ ] **Step 3: Implement minimal enforcement**

Parse `state.temporary_unlock_until` using `datetime.fromisoformat`. In `evaluate_policy`, return manual lock first when `state.active_lock_reason == "manual"`, then return unlocked when `now < temporary_unlock_until`, then run existing monitored-user, bedtime, daily-limit, and warning logic.

- [ ] **Step 4: Run green tests**

Run: `.venv/bin/python -m pytest tests/test_enforcement.py -v`

Expected: PASS.

---

### Task 3: Child Temporary Unlock Command

**Files:**
- Modify: `src/kid_service.py`
- Test: `tests/test_enforcement.py`

- [ ] **Step 1: Write failing service tests**

Add tests showing:

- `handle_temporary_unlock({"minutes": 30})` stores a deadline 30 minutes from `now_provider`, clears `active_lock_reason`, calls `helper_clearer`, and does not change policy.
- `handle_temporary_unlock({"until": "bedtime"})` resolves to the next bedtime start later today.
- `handle_temporary_unlock({"until": "end_of_day"})` resolves to `23:59:59` for the current local day.
- `handle_lock({"reason": "manual"})` clears `temporary_unlock_until`.

- [ ] **Step 2: Run red tests**

Run: `.venv/bin/python -m pytest tests/test_enforcement.py -v`

Expected: FAIL because the handler and state updates do not exist.

- [ ] **Step 3: Implement minimal command handling**

Add `handle_temporary_unlock`, helper methods to resolve deadlines, and register `"temporary_unlock"` in `handlers()`. Preserve the existing policy file. Update `handle_lock` and any state reconstruction in `tick`, `account_usage`, `accept_policy`, and clear paths to carry or clear `temporary_unlock_until` as required.

- [ ] **Step 4: Run green tests**

Run: `.venv/bin/python -m pytest tests/test_enforcement.py -v`

Expected: PASS.

---

### Task 4: Parent Panel Action And UI

**Files:**
- Modify: `src/web_panel.py`
- Test: `tests/test_web_panel_status.py`

- [ ] **Step 1: Write failing web panel tests**

Add tests showing:

- Locked control page contains `unlock-options`, `Until bedtime`, `All day`, and no locked-page `performAction('clear_all')` unlock call.
- Posting `/action` with `{"action": "temporary_unlock", "minutes": 30}` sends `{"command": "temporary_unlock", "minutes": 30}`.
- Posting `/action` with `{"action": "temporary_unlock", "until": "bedtime"}` sends `{"command": "temporary_unlock", "until": "bedtime"}`.
- Offline temporary unlock returns `success: false` and does not add a pending policy command.

- [ ] **Step 2: Run red tests**

Run: `.venv/bin/python -m pytest tests/test_web_panel_status.py -v`

Expected: FAIL because the UI and action do not exist.

- [ ] **Step 3: Implement minimal panel behavior**

Add a `/action` branch for `temporary_unlock` that calls `send_signed_body` directly and does not use `apply_policy_command`. Add modal/layer markup and JavaScript to show choices and send either `minutes` or `until`.

- [ ] **Step 4: Run green tests**

Run: `.venv/bin/python -m pytest tests/test_web_panel_status.py -v`

Expected: PASS.

---

### Task 5: Full Verification

**Files:**
- Verify all changed files.

- [ ] **Step 1: Run targeted tests**

Run:

```bash
.venv/bin/python -m pytest tests/test_state_store.py tests/test_enforcement.py tests/test_web_panel_status.py -v
```

Expected: PASS.

- [ ] **Step 2: Run full suite**

Run:

```bash
.venv/bin/python -m pytest
```

Expected: PASS.

- [ ] **Step 3: Inspect git diff**

Run:

```bash
git diff -- src/state_store.py src/enforcement.py src/kid_service.py src/web_panel.py tests/test_state_store.py tests/test_enforcement.py tests/test_web_panel_status.py
```

Expected: Diff only contains temporary unlock implementation and tests.
