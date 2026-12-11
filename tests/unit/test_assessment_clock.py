from datetime import datetime, timedelta, timezone

from Api.assessment.clock import inspect, measure

BASE=datetime(2026,12,11,tzinfo=timezone.utc)


def interval(a,b=None,kind='active'):
    return {'kind':kind,'started_at':BASE+timedelta(seconds=a),
            'ended_at':None if b is None else BASE+timedelta(seconds=b)}


def row(budget=7200,window=259200):
    return {'started_at':BASE,'elapsed_seconds':0,
            'plan_json':{'timing':{'time_budget_seconds':budget,'calendar_window_seconds':window}}}


def test_absence_ten_minutes_is_chargeable_and_return_does_not_replace_as():
    state=inspect(row(),[interval(0)],BASE+timedelta(seconds=600))
    assert state['elapsed_seconds']==600
    assert state['remaining_seconds']==6600
    assert state['reason'] is None


def test_breaks_and_union_of_overlapping_system_waits_not_background_work():
    spans=[interval(0,100),interval(200),interval(20,50,'blocking'),interval(40,70,'blocking')]
    assert measure(spans,BASE+timedelta(seconds=300))==150_000_000
    state=inspect(row(),spans,BASE+timedelta(seconds=300))
    assert state['elapsed_seconds']==150
    # Фон не создаёт blocking interval: все последние 100 секунд учитываются.
    assert state['remaining_seconds']==7050


def test_expiration_while_absent_closes_at_budget_boundary():
    state=inspect(row(budget=100),[interval(0)],BASE+timedelta(seconds=600))
    assert state['expired_at']==BASE+timedelta(seconds=100)
    assert state['reason']=='time_budget'
    assert state['elapsed_seconds']==100
    assert state['remaining_seconds']==0


def test_calendar_closes_during_intercase_pause_and_earliest_limit_wins():
    state=inspect(row(budget=100,window=50),[interval(0,20)],BASE+timedelta(seconds=600))
    assert state['expired_at']==BASE+timedelta(seconds=50)
    assert state['reason']=='calendar_deadline'
    assert state['elapsed_seconds']==20


def test_subsecond_precision_is_not_reset_by_repeated_read():
    spans=[interval(0)]
    a=inspect(row(budget=1),spans,BASE+timedelta(microseconds=999999))
    b=inspect(row(budget=1),spans,BASE+timedelta(seconds=1))
    assert a['reason'] is None and a['remaining_seconds']==1
    assert b['reason']=='time_budget' and b['remaining_seconds']==0
