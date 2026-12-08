"""Расчёт свободного времени по расписанию и уже занятым записям."""
from datetime import date, datetime, timedelta

import config


def free_slots(day: date, duration_min: int, busy, now: datetime):
    """Список datetime начала свободных слотов на день."""
    if day.weekday() not in config.WORK_DAYS:
        return []
    step = timedelta(minutes=config.SLOT_STEP_MIN)
    dur = timedelta(minutes=duration_min)
    t = datetime.combine(day, config.OPEN_TIME)
    close = datetime.combine(day, config.CLOSE_TIME)
    earliest = now + timedelta(minutes=config.MIN_LEAD_MIN)
    result = []
    while t + dur <= close:
        if t >= earliest and not any(t < be and bs < t + dur for bs, be in busy):
            result.append(t)
        t += step
    return result


def available_days(now: datetime, duration_min: int, busy_for_day, limit: int):
    """Ближайшие дни (до limit штук), в которых есть хотя бы один свободный слот."""
    days = []
    for i in range(config.BOOKING_DAYS_AHEAD + 1):
        d = now.date() + timedelta(days=i)
        if free_slots(d, duration_min, busy_for_day(d), now):
            days.append(d)
            if len(days) >= limit:
                break
    return days
