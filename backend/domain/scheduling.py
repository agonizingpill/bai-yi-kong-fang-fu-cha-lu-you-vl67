"""Compatibility facade for daily scheduling terminology.

The implementation lives with key handoffs because checkout eligibility is
part of the scheduling invariant.  This module gives callers/tests using the
generic ``scheduling`` vocabulary a stable import point.
"""

from domain.daily_schedules_model import daily_schedules, schedule_entries
from domain.key_handoffs_schemas import ScheduleDay, SetQuota
from domain.key_handoffs_service import (
    KEY_TAKEN_STATUSES,
    SELECTED_ENTRY_STATES,
    order_schedule_candidates,
    schedule_payload,
    set_quota,
)


def schedule_codes(handoffs, quota, rooms=None, forecasts=None, day=None):
    plan = order_schedule_candidates(handoffs, quota, rooms, forecasts, day)
    keyed = [row['code'] for row in plan['keyed']]
    ranked = [row['code'] for row in plan['ranked']]
    waitlisted = [row['code'] for row in plan['waitlisted']]
    return {
        'reserved': keyed,
        'scheduled': keyed + ranked,
        'selected': keyed + ranked,
        'ranked': ranked,
        'waitlist': waitlisted,
        'waitlisted': waitlisted,
        'duplicate_rooms': [row['code'] for row in plan['duplicate_rooms']],
        'invalid_permits': [row['code'] for row in plan['invalid']],
    }


schedule_day = set_quota
set_daily_quota = set_quota
reschedule = set_quota

__all__ = [
    'KEY_TAKEN_STATUSES',
    'SELECTED_ENTRY_STATES',
    'SetQuota',
    'ScheduleDay',
    'daily_schedules',
    'schedule_entries',
    'order_schedule_candidates',
    'schedule_codes',
    'schedule_payload',
    'set_quota',
    'schedule_day',
    'set_daily_quota',
    'reschedule',
]
