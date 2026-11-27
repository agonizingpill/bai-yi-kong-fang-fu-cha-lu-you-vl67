from sqlalchemy import (
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    UniqueConstraint,
)

from core.db import metadata


daily_schedules = Table(
    'daily_schedules', metadata,
    Column('code', String(64), primary_key=True),
    Column('day', String(160), nullable=False, unique=True),
    Column('quota', Integer, nullable=False),
    Column('version', Integer, nullable=False, server_default='1'),
    Column('status', String(32), nullable=False, server_default='已排班'),
    CheckConstraint('quota >= 0', name='ck_daily_schedules_quota_nonnegative'),
)


schedule_entries = Table(
    'schedule_entries', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('schedule_code', String(64), ForeignKey('daily_schedules.code'), nullable=False),
    Column('day', String(160), nullable=False),
    Column('handoff_code', String(64), ForeignKey('key_handoffs.code'), nullable=False, unique=True),
    Column('room_code', String(160), ForeignKey('vacant_rooms.code'), nullable=False),
    Column('forecast_code', String(64), nullable=True),
    Column('rank_no', Integer, nullable=False),
    Column('prediction', Float, nullable=True),
    Column('bucket', String(32), nullable=False),
    Column('state', String(32), nullable=False),
    UniqueConstraint('day', 'rank_no', name='uq_schedule_entries_day_rank'),
    CheckConstraint('rank_no >= 1', name='ck_schedule_entries_rank_positive'),
    CheckConstraint(
        "state IN ('已留位', '已排入', '候补', '同房未排', '授权无效')",
        name='ck_schedule_entries_state',
    ),
)
