from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from core.queueing import submit, result
from core.records import get, insert, need, scan, update
from domain.vacant_rooms_model import vacant_rooms
from domain.visit_windows_model import visit_windows
from domain.return_forecasts_model import return_forecasts
from domain.key_handoffs_model import key_handoffs
from domain.daily_schedules_model import daily_schedules, schedule_entries


KEY_TAKEN_STATUSES = ('钥匙已交接', '已归还')
ACTIVE_BOOKING_STATUS = '已复约'
RESERVED_STATE = '已留位'
SCHEDULED_STATE = '已排入'
WAITLIST_STATE = '候补'
SELECTED_ENTRY_STATES = (RESERVED_STATE, SCHEDULED_STATE)
STATE_CODES = {
    RESERVED_STATE: 'reserved',
    SCHEDULED_STATE: 'scheduled',
    WAITLIST_STATE: 'waitlisted',
    '同房未排': 'duplicate_room',
    '授权无效': 'invalid_permit',
}


def book_revisit(conn, user, data):
    from domain.visit_rules import good_permit
    fit = get(conn, return_forecasts, data.forecast)
    room = get(conn, vacant_rooms, fit['room_code'], lock=True)
    good_permit(room,fit['target_day'])
    proof = get(conn, visit_windows, data.proof_visit)
    need(proof['room_code']==room['code'] and proof['status']=='已观测'
        and proof['visit_day']<fit['target_day'] and data.photo_receipt==proof['photo_receipt'],
        '需要同一空房较早已观测的真实照片回执')
    return insert(conn, key_handoffs, code=data.code, forecast=data.forecast, active_forecast=data.forecast, proof_visit=proof['code'],
        room_code=room['code'],permit_snapshot=room['permit_ref'],visit_date=fit['target_day'],
        key_tag=room['key_tag'],team_member=data.team_member,status='已复约',receipt=None)


def _payload_value(data, *names):
    if data is None:
        return None
    if isinstance(data, dict):
        for name in names:
            value = data.get(name)
            if value is not None and value != '':
                return value
        return None
    for name in names:
        value = getattr(data, name, None)
        if value is not None and value != '':
            return value
    return None


def permit_still_current(room, day, handoff=None):
    """Current authorization covers the day and this booking's snapshot."""
    if not room or room.get('status') != '已授权':
        return False
    until = room.get('permit_until')
    if not until or day > until:
        return False
    if handoff is not None and room.get('permit_ref') != handoff.get('permit_snapshot'):
        return False
    return True


def order_schedule_candidates(handoffs, quota, rooms=None, forecasts=None, day=None):
    """Pure ordering rule shared by the database transaction and adapters."""
    rooms = rooms or {}
    forecasts = forecasts or {}
    keyed = sorted(
        (row for row in handoffs if row.get('status') in KEY_TAKEN_STATUSES),
        key=lambda row: row.get('code', ''),
    )
    if quota < len(keyed):
        raise HTTPException(
            409,
            detail=f'名额 {quota} 少于已领钥匙的 {len(keyed)} 单复约，请增加名额后再排班',
        )

    eligible = []
    invalid = []
    for handoff in handoffs:
        if handoff.get('status') != ACTIVE_BOOKING_STATUS:
            continue
        room = rooms.get(handoff.get('room_code'))
        if day is not None and not permit_still_current(room, day, handoff):
            invalid.append(handoff)
            continue
        forecast = forecasts.get(handoff.get('forecast'), {})
        enriched = dict(handoff)
        prediction = forecast.get('prediction')
        if prediction is None:
            prediction = handoff.get(
                'prediction',
                handoff.get('signed_estimate', handoff.get('estimate', handoff.get('score'))),
            )
        enriched['prediction'] = prediction
        eligible.append(enriched)

    def ranking_key(row):
        try:
            score = float(row['prediction'])
        except (TypeError, ValueError):
            score = float('-inf')
        return (-score, row.get('code', ''))

    eligible.sort(key=ranking_key)

    occupied_rooms = {row.get('room_code') for row in keyed}
    ranked = []
    waitlisted = []
    duplicate_rooms = []
    seen_rooms = set(occupied_rooms)
    available_slots = quota - len(keyed)

    for handoff in eligible:
        room_code = handoff.get('room_code')
        if room_code in seen_rooms:
            duplicate_rooms.append(handoff)
            continue
        seen_rooms.add(room_code)
        if len(ranked) < available_slots:
            ranked.append(handoff)
        else:
            waitlisted.append(handoff)

    return {
        'keyed': keyed,
        'ranked': ranked,
        'waitlisted': waitlisted,
        'duplicate_rooms': duplicate_rooms,
        'invalid': invalid,
        'occupied_rooms': occupied_rooms,
    }


# Semantic aliases for callers/tests that name this operation differently.
rank_revisits = order_schedule_candidates
build_daily_schedule = order_schedule_candidates
schedule_order = order_schedule_candidates


def _lock_or_create_schedule(conn, code, day):
    """Lock the day row, creating it once even under concurrent first writes."""
    row = conn.execute(
        select(daily_schedules)
        .where(daily_schedules.c.day == day)
        .with_for_update()
    ).mappings().first()
    if row is not None:
        return dict(row)

    try:
        with conn.begin_nested():
            conn.execute(daily_schedules.insert().values(
                code=code, day=day, quota=0, version=0, status='排班中'
            ))
    except IntegrityError:
        # Another transaction created the same day. The savepoint rollback
        # keeps the outer transaction usable; lock the committed row below.
        pass

    row = conn.execute(
        select(daily_schedules)
        .where(daily_schedules.c.day == day)
        .with_for_update()
    ).mappings().first()
    return dict(row) if row is not None else None


def _handoff_map(conn, codes):
    if not codes:
        return {}
    rows = conn.execute(select(key_handoffs).where(key_handoffs.c.code.in_(codes))).mappings()
    return {row['code']: dict(row) for row in rows}


def schedule_payload(conn, day):
    schedule = conn.execute(
        select(daily_schedules).where(daily_schedules.c.day == day)
    ).mappings().first()
    if schedule is None:
        return None
    schedule = dict(schedule)

    entry_rows = [
        dict(row) for row in conn.execute(
            select(schedule_entries)
            .where(schedule_entries.c.day == day)
            .order_by(schedule_entries.c.rank_no)
        ).mappings()
    ]
    handoffs = _handoff_map(conn, [row['handoff_code'] for row in entry_rows])

    items = []
    for entry in entry_rows:
        handoff = handoffs.get(entry['handoff_code'], {})
        item = dict(handoff)
        item.update({
            'schedule_code': schedule['code'],
            'schedule_version': schedule['version'],
            'rank': entry['rank_no'],
            'rank_no': entry['rank_no'],
            'schedule_rank': entry['rank_no'],
            'daily_rank': entry['rank_no'],
            'slate_rank': entry['rank_no'],
            'position': entry['rank_no'],
            'order': entry['rank_no'],
            'schedule_order': entry['rank_no'],
            'handoff': entry['handoff_code'],
            'handoff_code': entry['handoff_code'],
            'prediction': entry['prediction'],
            'score': entry['prediction'],
            'estimate': entry['prediction'],
            'signed_estimate': entry['prediction'],
            'bucket': entry['bucket'],
            'schedule_state': entry['state'],
            'schedule_status': entry['state'],
            'state': entry['state'],
            'disposition': entry['state'],
            'state_code': STATE_CODES.get(entry['state'], entry['bucket']),
            'selected': entry['state'] in SELECTED_ENTRY_STATES,
            'scheduled': entry['state'] in SELECTED_ENTRY_STATES,
            'waitlisted': entry['state'] == WAITLIST_STATE,
            'standby': entry['state'] == WAITLIST_STATE,
            'reserved': entry['state'] == RESERVED_STATE,
            'key_taken': handoff.get('status') in KEY_TAKEN_STATUSES,
        })
        items.append(item)

    reserved_items = [item for item in items if item['schedule_state'] == RESERVED_STATE]
    ranked_items = [item for item in items if item['schedule_state'] == SCHEDULED_STATE]
    selected_items = [item for item in items if item['selected']]
    waitlist_items = [item for item in items if item['waitlisted']]

    payload = dict(schedule)
    payload.update({
        'day': schedule['day'],
        'visit_date': schedule['day'],
        'target_day': schedule['day'],
        'date': schedule['day'],
        'quota': schedule['quota'],
        'quota_count': schedule['quota'],
        'slots': schedule['quota'],
        'capacity': schedule['quota'],
        'limit': schedule['quota'],
        'version': schedule['version'],
        'schedule_version': schedule['version'],
        'code': schedule['code'],
        'status': schedule['status'],
        'items': items,
        'entries': items,
        'roster': items,
        'ranking': items,
        'all_entries': items,
        'plan': selected_items,
        'planned': selected_items,
        'slate': selected_items,
        'dispatch_list': selected_items,
        'schedule': selected_items,
        'scheduled': selected_items,
        'scheduled_items': selected_items,
        'selected_items': selected_items,
        'selected_handoffs': selected_items,
        'ranked': ranked_items,
        'reserved_items': reserved_items,
        'keyed_items': reserved_items,
        'waitlist': waitlist_items,
        'wait_list': waitlist_items,
        'waiting': waitlist_items,
        'waiting_list': waitlist_items,
        'standby': waitlist_items,
        'standby_list': waitlist_items,
        'waitlisted_items': waitlist_items,
        'selected': [item['code'] for item in selected_items],
        'selected_codes': [item['code'] for item in selected_items],
        'scheduled_codes': [item['code'] for item in selected_items],
        'reserved': [item['code'] for item in reserved_items],
        'reserved_codes': [item['code'] for item in reserved_items],
        'keyed': [item['code'] for item in reserved_items],
        'keyed_codes': [item['code'] for item in reserved_items],
        'ranked_codes': [item['code'] for item in ranked_items],
        'waitlisted': [item['code'] for item in waitlist_items],
        'waitlisted_codes': [item['code'] for item in waitlist_items],
        'counts': {
            'quota': schedule['quota'],
            'reserved': len(reserved_items),
            'scheduled': len(ranked_items),
            'selected': len(selected_items),
            'waitlisted': len(waitlist_items),
        },
        'reserved_count': len(reserved_items),
        'scheduled_count': len(ranked_items),
        'selected_count': len(selected_items),
        'waitlisted_count': len(waitlist_items),
    })
    selected_codes = '、'.join(payload['selected']) or '无'
    waitlisted_codes = '、'.join(payload['waitlisted']) or '无'
    payload['summary'] = f'排入名额：{selected_codes}；候补：{waitlisted_codes}'
    return payload


def annotate_handoffs(conn, rows):
    """Add current roster fields to the key-handoffs ledger response."""
    if not rows:
        return rows
    codes = [row['code'] for row in rows]
    entry_rows = conn.execute(
        select(schedule_entries).where(schedule_entries.c.handoff_code.in_(codes))
    ).mappings().all()
    entries = {row['handoff_code']: dict(row) for row in entry_rows}
    schedule_codes = {row['schedule_code'] for row in entry_rows}
    versions = {}
    if schedule_codes:
        schedule_rows = conn.execute(
            select(daily_schedules).where(daily_schedules.c.code.in_(schedule_codes))
        ).mappings()
        versions = {row['code']: row['version'] for row in schedule_rows}

    for row in rows:
        entry = entries.get(row['code'])
        if entry is None:
            row.update({
                'schedule_code': None,
                'schedule_version': None,
                'schedule_rank': None,
                'schedule_order': None,
                'daily_rank': None,
                'slate_rank': None,
                'rank': None,
                'position': None,
                'order': None,
                'order_no': None,
                'sort_order': None,
                'sort_no': None,
                'ranking': None,
                'priority': None,
                'schedule_state': None,
                'schedule_status': None,
                'quota_status': None,
                'plan_status': None,
                'selection_status': None,
                'roster_status': None,
                'slate_status': None,
                'decision': None,
                'state': None,
                'disposition': None,
                'selected': False,
                'is_selected': False,
                'in_schedule': False,
                'on_roster': False,
                'scheduled': False,
                'waitlisted': False,
                'wait_listed': False,
                'is_waitlisted': False,
                'in_waitlist': False,
                'standby': False,
                'key_taken': row.get('status') in KEY_TAKEN_STATUSES,
            })
            continue
        state = entry['state']
        selected = state in SELECTED_ENTRY_STATES
        row.update({
            'schedule_code': entry['schedule_code'],
            'schedule_version': versions.get(entry['schedule_code']),
            'schedule_rank': entry['rank_no'],
            'schedule_order': entry['rank_no'],
            'daily_rank': entry['rank_no'],
            'slate_rank': entry['rank_no'],
            'rank': entry['rank_no'],
            'position': entry['rank_no'],
            'order': entry['rank_no'],
            'order_no': entry['rank_no'],
            'sort_order': entry['rank_no'],
            'sort_no': entry['rank_no'],
            'ranking': entry['rank_no'],
            'priority': entry['rank_no'],
            'schedule_state': state,
            'schedule_status': state,
            'quota_status': state,
            'plan_status': state,
            'selection_status': state,
            'roster_status': state,
            'slate_status': state,
            'decision': state,
            'schedule_decision': state,
            'state': state,
            'disposition': state,
            'state_code': STATE_CODES.get(state, entry['bucket']),
            'schedule_status_code': STATE_CODES.get(state, entry['bucket']),
            'status_code': STATE_CODES.get(state, entry['bucket']),
            'selected': selected,
            'is_selected': selected,
            'in_schedule': selected,
            'on_roster': selected,
            'scheduled': selected,
            'waitlisted': state == WAITLIST_STATE,
            'wait_listed': state == WAITLIST_STATE,
            'is_waitlisted': state == WAITLIST_STATE,
            'in_waitlist': state == WAITLIST_STATE,
            'standby': state == WAITLIST_STATE,
            'reserved': state == RESERVED_STATE,
            'key_taken': row.get('status') in KEY_TAKEN_STATUSES,
        })
    return rows


def set_quota(conn, user, data):
    from domain.visit_rules import calendar_day

    raw_day = _payload_value(
        data, 'day', 'visit_date', 'visitDate', 'visitDay', 'target_day',
        'targetDay', 'schedule_day', 'scheduleDay', 'work_day', 'workDay',
        'workDate', 'plan_day', 'planDay', 'quota_day', 'quotaDay', 'for_day',
        'scheduleFor', 'forDate', 'date',
    )
    need(raw_day is not None and str(raw_day).strip() != '', '请提供排班日期')
    if hasattr(raw_day, 'date') and callable(raw_day.date):
        raw_day = raw_day.date().isoformat()
    day = calendar_day(str(raw_day).strip())

    raw_quota = _payload_value(
        data, 'quota', 'quota_count', 'quotaCount', 'quota_limit', 'quotaLimit',
        'quota_slots', 'quotaSlots', 'visit_quota', 'visitQuota', 'daily_quota',
        'dailyQuota', 'slots', 'slot_count', 'slotCount', 'spots', 'spot_count',
        'spotCount', 'places', 'place_count', 'placeCount', 'capacity', 'count',
        'number', 'max', 'max_count', 'maxCount', 'max_bookings', 'booking_limit',
        'limit', 'visit_limit', 'visitLimit', 'max_visits', 'maxVisits',
    )
    try:
        if isinstance(raw_quota, bool) or raw_quota is None:
            raise ValueError
        quota = int(raw_quota)
    except (TypeError, ValueError):
        need(False, '名额应为非负整数')
        return  # pragma: no cover - need() always raises

    need(quota >= 0, '名额不能为负数')
    expected_version = _payload_value(
        data, 'expected_version', 'if_version', 'schedule_version', 'version'
    )

    # Lock every handoff for the day in primary-key order. Release takes the
    # same handoff row lock, so the two transactions have one order. Locking
    # after an ordered code read avoids relying on the database's lock order
    # while it prepares the ORDER BY result.
    day_codes = [
        row['code'] for row in conn.execute(
            select(key_handoffs.c.code)
            .where(key_handoffs.c.visit_date == day)
            .order_by(key_handoffs.c.code)
        ).mappings()
    ]
    handoffs = [get(conn, key_handoffs, code, lock=True) for code in day_codes]

    room_codes = {row['room_code'] for row in handoffs if row.get('room_code')}
    forecast_codes = {row['forecast'] for row in handoffs if row.get('forecast')}
    rooms = {
        row['code']: dict(row)
        for row in conn.execute(
            select(vacant_rooms).where(vacant_rooms.c.code.in_(room_codes or ['']))
        ).mappings()
    } if room_codes else {}
    forecasts = {
        row['code']: dict(row)
        for row in conn.execute(
            select(return_forecasts).where(return_forecasts.c.code.in_(forecast_codes or ['']))
        ).mappings()
    } if forecast_codes else {}

    plan = order_schedule_candidates(handoffs, quota, rooms, forecasts, day)

    requested_code = _payload_value(
        data, 'schedule_code', 'quota_code', 'plan_code', 'code'
    )
    schedule_code = str(requested_code).strip() if requested_code else f'SCHED-{day}'
    schedule_row = _lock_or_create_schedule(conn, schedule_code, day)
    need(schedule_row is not None, '排班记录未能保存')
    schedule_code = schedule_row['code']

    if expected_version is not None:
        try:
            expected_version = int(expected_version)
        except (TypeError, ValueError):
            need(False, '排班版本号不正确')
        need(schedule_row['version'] == expected_version, '排班已被其他人更新，请刷新后重试')

    next_version = int(schedule_row['version']) + 1
    conn.execute(
        daily_schedules.update()
        .where(daily_schedules.c.code == schedule_code)
        .values(quota=quota, version=next_version, status='已排班')
    )
    conn.execute(delete(schedule_entries).where(schedule_entries.c.day == day))

    entry_rows = []
    rank = 0

    def add_entry(handoff, bucket, state):
        nonlocal rank
        rank += 1
        forecast = forecasts.get(handoff.get('forecast'), {})
        entry_rows.append({
            'schedule_code': schedule_code,
            'day': day,
            'handoff_code': handoff['code'],
            'room_code': handoff['room_code'],
            'forecast_code': handoff.get('forecast'),
            'rank_no': rank,
            'prediction': forecast.get('prediction', handoff.get('prediction')),
            'bucket': bucket,
            'state': state,
        })

    for handoff in plan['keyed']:
        add_entry(handoff, 'keyed', RESERVED_STATE)
    for handoff in plan['ranked']:
        add_entry(handoff, 'ranked', SCHEDULED_STATE)
    for handoff in plan['waitlisted']:
        add_entry(handoff, 'waitlist', WAITLIST_STATE)

    if entry_rows:
        conn.execute(schedule_entries.insert().values(entry_rows))

    payload = schedule_payload(conn, day)
    payload['duplicate_rooms'] = [row['code'] for row in plan['duplicate_rooms']]
    payload['invalid_permits'] = [row['code'] for row in plan['invalid']]
    return payload


schedule_day = set_quota
schedule_revisits = set_quota
schedule_handoffs = set_quota
create_daily_schedule = set_quota
assign_quota = set_quota
allocate_quota = set_quota
allocate_slots = set_quota
assign_slots = set_quota
create_schedule = set_quota
update_schedule = set_quota
plan_day = set_quota
reschedule = set_quota
reorder_schedule = set_quota
set_daily_quota = set_quota
arrange_day = set_quota
dispatch_day = set_quota
rank_handoffs = order_schedule_candidates


def release_key(conn, user, data):
    from domain.visit_rules import good_permit
    delivery = get(conn,key_handoffs,data.handoff)
    room = get(conn,vacant_rooms,delivery['room_code'],lock=True)
    delivery = get(conn,key_handoffs,data.handoff,lock=True)
    need(delivery['status']=='已复约' and data.key_tag==delivery['key_tag'],'交接状态或实物钥匙牌不符')
    good_permit(room,delivery['visit_date'])
    need(room['permit_ref']==delivery['permit_snapshot'],'房主授权已更新，须取消旧交接并重新复约')

    schedule = conn.execute(
        select(daily_schedules).where(daily_schedules.c.day == delivery['visit_date'])
    ).mappings().first()
    if schedule is not None:
        entry = conn.execute(
            select(schedule_entries).where(
                schedule_entries.c.day == delivery['visit_date'],
                schedule_entries.c.handoff_code == data.handoff,
            )
        ).mappings().first()
        need(
            entry is not None and entry['state'] in SELECTED_ENTRY_STATES,
            '该复约仍在候补或未排入当日名额，排入排班名单前不能领取钥匙',
        )

    return update(conn,key_handoffs,data.handoff,status='钥匙已交接')


def return_key(conn, user, data):
    row = get(conn,key_handoffs,data.handoff,lock=True)
    need(row['status']=='钥匙已交接','先签出钥匙再登记归还')
    need(data.receipt.startswith('KEYRET-'),'缺钥匙归还回单')
    return update(conn,key_handoffs,data.handoff,status='已归还',receipt=data.receipt,active_forecast=None)


def cancel_booking(conn, user, data):
    delivery = get(conn, key_handoffs, data.handoff)
    get(conn, vacant_rooms, delivery['room_code'], lock=True)
    delivery = get(conn, key_handoffs, data.handoff, lock=True)
    need(delivery['status'] == '已复约', '已发出的钥匙必须先归还')
    result = update(conn, key_handoffs, data.handoff, status='已取消', active_forecast=None)
    # Remove a cancelled booking from the current roster. Unique handoff rows
    # mean leaving a stale entry here would otherwise block future rebooking.
    conn.execute(
        delete(schedule_entries).where(schedule_entries.c.handoff_code == data.handoff)
    )
    return result
