# Temporary Unlock Design

## Goal

When a child PC is locked because of a daily usage limit or bedtime rule, the parent panel should not clear the saved policy to unlock it. Instead, it should grant a one-time unlock window for the current local day. The original daily limit and bedtime settings remain unchanged and apply again after the temporary window expires or on the next day.

## User Flow

On the locked control page, the `Unlock Computer` button opens a small choice layer instead of sending `clear_all`. The choices are:

- 30 minutes
- 1 hour
- 2 hours
- 3 hours
- Until bedtime
- All day

Choosing a duration sends a temporary unlock command to the child service. The page refreshes after success so the parent sees the updated client state.

## State Model

The child service stores the one-time unlock in daily agent state, not in policy:

- `temporary_unlock_until`: ISO datetime string or `None`

This state rolls over with the existing daily state reset. On a new local date, usage counters, active lock reason, and temporary unlock state are cleared. Policy fields such as `daily_limit_minutes` and `bedtime_windows` are not modified.

## Enforcement Rules

The enforcement priority is:

1. Manual lock wins over every temporary unlock.
2. A valid temporary unlock suppresses daily-limit and bedtime locks until its deadline.
3. If no temporary unlock is active, existing daily-limit and bedtime rules apply.

When the temporary window expires, the next enforcement tick evaluates the unchanged policy. If the user is still in bedtime or has already exhausted daily time, the service locks again.

## Manual Lock Behavior

If the parent clicks `Lock Computer Now`, the child service clears `temporary_unlock_until`, sets `active_lock_reason` to `manual`, and requests an immediate lock. While `active_lock_reason` is `manual`, the service keeps enforcing the manual lock until the parent sends another temporary unlock.

## Until Bedtime

`Until bedtime` resolves on the child service using the current local time and configured bedtime windows. It unlocks until the next bedtime start later today. If no bedtime remains today, it falls back to the end of the current day. This keeps the command useful even after the normal bedtime start has passed.

## All Day

`All day` resolves to the end of the current local day. The next day's state reset removes the temporary unlock, so the saved daily limit and bedtime rules resume normally.

## Offline And Pending Behavior

Temporary unlock is an immediate child-side state command. If the child is offline, the parent panel should report failure rather than storing it as a pending policy change, because the requested unlock duration is time-sensitive and should not be applied later out of context.

## Testing

Automated tests should cover:

- State persistence and daily rollover for `temporary_unlock_until`.
- Enforcement ignoring bedtime and daily-limit locks during a temporary unlock.
- Expired temporary unlocks allowing normal lock decisions again.
- Manual lock clearing temporary unlock and taking priority.
- Child command handling for fixed-minute, until-bedtime, and all-day unlock requests.
- Web panel locked page rendering the unlock choices and sending a temporary unlock action instead of `clear_all`.
