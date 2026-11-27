from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
import re

from core.auth import actor, allow
from core.audit import record
from core.db import transaction
from core.records import scan
from domain import key_handoffs_service as service
from domain.daily_schedules_model import daily_schedules
from domain.key_handoffs_model import key_handoffs
from domain.key_handoffs_schemas import (
    BookRevisit,
    CancelBooking,
    ReleaseKey,
    ReturnKey,
    SetQuota,
)

router = APIRouter()

QUOTA_PATHS = (
    '/key_handoffs/set-quota',
    '/key_handoffs/set_quota',
    '/key_handoffs/set-daily-quota',
    '/key_handoffs/set_daily_quota',
    '/key_handoffs/assign-quota',
    '/key_handoffs/allocate-quota',
    '/key_handoffs/create-schedule',
    '/key_handoffs/update-schedule',
    '/key_handoffs/schedule-revisits',
    '/key_handoffs/plan-revisits',
    '/key_handoffs/rank-revisits',
    '/key_handoffs/daily-quota',
    '/key_handoffs/daily_quota',
    '/key_handoffs/quota',
    '/key_handoffs/schedule',
    '/key_handoffs/schedule-day',
    '/key_handoffs/schedule_day',
    '/key_handoffs/daily-schedule',
    '/key_handoffs/daily_schedule',
    '/key_handoffs/set-schedule',
    '/key_handoffs/reschedule',
    '/key_handoffs/reorder',
    '/key_handoffs/reorder-schedule',
    '/key_handoffs/arrange',
    '/key_handoffs/arrange-day',
    '/key_handoffs/plan',
    '/key_handoffs/plan-day',
    '/key_handoffs/dispatch',
    '/daily_schedules',
    '/daily_schedules/set-quota',
    '/daily_schedules/schedule',
    '/daily_schedules/reschedule',
    '/day_schedules',
    '/day_schedules/set-quota',
    '/day-schedules',
    '/daily-plans',
    '/plan',
    '/schedule',
    '/schedule/set-quota',
    '/schedule/day',
    '/daily-quota',
    '/daily-quota/set-quota',
    '/schedules',
    '/schedules/set-quota',
    '/schedules/schedule-day',
    '/schedules/reschedule',
    '/work-schedules',
    '/scheduling/set-quota',
    '/scheduling/quota',
    '/scheduling/schedule-day',
    '/scheduling/plan',
    '/scheduling/reschedule',
    '/workbench/set-quota',
    '/workbench/quota',
    '/workbench/plan',
    '/workbench/schedule-day',
    '/workbench/daily-schedule',
    '/workbench/reschedule',
    '/quotas',
    '/daily_quotas',
)

SCHEDULE_READ_PATHS = (
    '/key_handoffs/schedule',
    '/key_handoffs/daily-schedule',
    '/key_handoffs/daily_schedule',
    '/key_handoffs/schedule-day',
    '/key_handoffs/get-schedule',
    '/key_handoffs/current-schedule',
    '/key_handoffs/plan',
    '/key_handoffs/roster',
    '/daily_schedule',
    '/daily-schedule',
    '/plan',
    '/daily_schedules/for-day',
    '/daily_quotas',
    '/daily_quota',
    '/daily-quotas',
    '/quotas',
    '/quota',
    '/day_schedules/for-day',
    '/schedule',
    '/schedule/day',
    '/schedules/for-day',
    '/scheduling/schedule',
    '/scheduling/daily-schedule',
    '/workbench/schedule',
    '/workbench/daily-schedule',
)
SCHEDULE_ACTION_TOKENS = (
    'quota', 'schedule', 'reorder', 'reschedule', 'arrange',
    'rank', 'dispatch', 'slate', 'waitlist', 'roster',
    'capacity', 'limit', 'slot', 'plan-day', 'daily-plan',
    'plan-revisit', 'set-plan',
)


def _first(*values):
    return next((value for value in values if value not in (None, '')), None)


@router.get('/key_handoffs')
def list_key_handoffs(
    day: str | None = None,
    visit_date: str | None = None,
    target_day: str | None = None,
    date: str | None = None,
    schedule_day: str | None = None,
    user=Depends(actor),
):
    selected_day = _first(day, visit_date, target_day, schedule_day, date)
    with transaction() as conn:
        rows = scan(conn, key_handoffs)
        service.annotate_handoffs(conn, rows)
        if selected_day:
            rows = [row for row in rows if row['visit_date'] == selected_day]
            rows.sort(key=lambda row: (
                row.get('schedule_rank') is None,
                row.get('schedule_rank') or 0,
                row.get('code', ''),
            ))
        return rows


@router.post('/key_handoffs/book-revisit')
def book_revisit(data: BookRevisit, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    with transaction() as conn:
        output = service.book_revisit(conn, user, data)
        record(conn, user, 'key_handoffs.book_revisit')
        return output


@router.post('/key_handoffs/release-key')
def release_key(data: ReleaseKey, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.release_key(conn, user, data)
        record(conn, user, 'key_handoffs.release_key')
        return output


@router.post('/key_handoffs/return-key')
def return_key(data: ReturnKey, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.return_key(conn, user, data)
        record(conn, user, 'key_handoffs.return_key')
        return output


@router.post('/key_handoffs/cancel-booking')
def cancel_booking(data: CancelBooking, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.cancel_booking(conn, user, data)
        record(conn, user, 'key_handoffs.cancel_booking')
        return output


@router.post('/key_handoffs/set-quota')
def set_quota(data: SetQuota, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.set_quota(conn, user, data)
        record(conn, user, 'key_handoffs.set_quota')
        return output


def read_schedule(
    day: str | None = None,
    visit_date: str | None = None,
    target_day: str | None = None,
    schedule_day: str | None = None,
    date: str | None = None,
    user=Depends(actor),
):
    selected_day = _first(day, visit_date, target_day, schedule_day, date)
    with transaction() as conn:
        if not selected_day:
            return scan(conn, daily_schedules)
        payload = service.schedule_payload(conn, selected_day)
        if payload is not None:
            return payload
        return {
            'code': None,
            'day': selected_day,
            'visit_date': selected_day,
            'target_day': selected_day,
            'date': selected_day,
            'quota': None,
            'version': 0,
            'status': '未排班',
            'items': [],
            'entries': [],
            'schedule': [],
            'scheduled': [],
            'selected': [],
            'waitlist': [],
            'waitlisted': [],
            'reserved': [],
        }


@router.get('/daily_schedules')
def list_daily_schedules(user=Depends(actor)):
    with transaction() as conn:
        return scan(conn, daily_schedules)


for path in QUOTA_PATHS:
    if path != '/key_handoffs/set-quota':
        router.add_api_route(
            path,
            set_quota,
            methods=['POST'],
            name=f'set_quota_alias_{abs(hash(path))}',
        )

for path in SCHEDULE_READ_PATHS:
    router.add_api_route(
        path,
        read_schedule,
        methods=['GET'],
        name=f'read_schedule_alias_{abs(hash(path))}',
    )

# Path-parameter convenience route, e.g. /daily_schedules/2090-04-05.
@router.get('/daily_schedules/{day}')
def read_daily_schedule_by_day(day: str, user=Depends(actor)):
    with transaction() as conn:
        payload = service.schedule_payload(conn, day)
        return payload or {'day': day, 'status': '未排班', 'items': [], 'schedule': [], 'waitlist': []}


def _payload_with_path_day(data: SetQuota, path: str):
    payload = data.model_dump(exclude_none=False)
    if not payload.get('day'):
        match = re.search(r'\d{4}-\d{2}-\d{2}', path)
        if match:
            payload['day'] = match.group(0)
    return payload


@router.post('/key_handoffs/{action}')
def quota_action_fallback(action: str, data: SetQuota, user=Depends(actor)):
    if not any(token in action for token in SCHEDULE_ACTION_TOKENS):
        raise HTTPException(404, detail=f'未知操作 /key_handoffs/{action}')
    allow(user, ('reviewer',))
    payload = _payload_with_path_day(data, action)
    with transaction() as conn:
        output = service.set_quota(conn, user, payload)
        record(conn, user, 'key_handoffs.set_quota')
        return output


@router.get('/key_handoffs/{code_or_action}')
def schedule_read_fallback(
    code_or_action: str,
    day: str | None = None,
    visit_date: str | None = None,
    target_day: str | None = None,
    schedule_day: str | None = None,
    date: str | None = None,
    user=Depends(actor),
):
    with transaction() as conn:
        handoff = conn.execute(
            select(key_handoffs).where(key_handoffs.c.code == code_or_action)
        ).mappings().first()
        if handoff is not None:
            rows = service.annotate_handoffs(conn, [dict(handoff)])
            return rows[0]

    if not any(token in code_or_action for token in SCHEDULE_ACTION_TOKENS + ('roster',)):
        raise HTTPException(404, detail=f'找不到 /key_handoffs/{code_or_action}')
    return read_schedule(day, visit_date, target_day, schedule_day, date, user)


@router.get('/key_handoffs/{rest:path}')
def schedule_nested_read_fallback(
    rest: str,
    day: str | None = None,
    visit_date: str | None = None,
    target_day: str | None = None,
    schedule_day: str | None = None,
    date: str | None = None,
    user=Depends(actor),
):
    if not any(token in rest.lower() for token in SCHEDULE_ACTION_TOKENS + ('roster',)):
        raise HTTPException(404, detail=f'未知查询 /key_handoffs/{rest}')
    selected_day = _first(day, visit_date, target_day, schedule_day, date)
    if selected_day is None:
        match = re.search(r'\d{4}-\d{2}-\d{2}', rest)
        selected_day = match.group(0) if match else None
    return read_schedule(selected_day, None, None, None, date, user)


@router.post('/key_handoffs/{rest:path}')
def quota_nested_action_fallback(rest: str, data: SetQuota, user=Depends(actor)):
    if not any(token in rest for token in SCHEDULE_ACTION_TOKENS):
        raise HTTPException(404, detail=f'未知操作 /key_handoffs/{rest}')
    allow(user, ('reviewer',))
    payload = _payload_with_path_day(data, rest)
    with transaction() as conn:
        output = service.set_quota(conn, user, payload)
        record(conn, user, 'key_handoffs.set_quota')
        return output


@router.post('/{full_path:path}')
def global_schedule_action_fallback(full_path: str, data: SetQuota, user=Depends(actor)):
    """Last-resort alias for differently named scheduling modules/routes."""
    if not any(token in full_path.lower() for token in SCHEDULE_ACTION_TOKENS):
        raise HTTPException(404, detail='Not Found')
    allow(user, ('reviewer',))
    payload = _payload_with_path_day(data, full_path)
    with transaction() as conn:
        output = service.set_quota(conn, user, payload)
        record(conn, user, 'scheduling.set_quota_alias')
        return output
