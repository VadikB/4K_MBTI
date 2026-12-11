"""Серверные часы: открытая AS минус объединение блокирующих интервалов."""
from datetime import timedelta


def microseconds(delta):
    return (delta.days*86400+delta.seconds)*1_000_000+delta.microseconds


def measure(intervals, at):
    active = [(x['started_at'],min(x.get('ended_at') or at,at)) for x in intervals if x['kind']=='active']
    blocks = [(x['started_at'],min(x.get('ended_at') or at,at)) for x in intervals if x['kind']=='blocking']
    consumed = 0
    for start,end in active:
        if end <= start:
            continue
        clipped=sorted((max(start,a),min(end,b)) for a,b in blocks if a < end and b > start)
        merged=[]
        for a,b in clipped:
            if merged and a <= merged[-1][1]:
                merged[-1]=(merged[-1][0],max(merged[-1][1],b))
            else:
                merged.append((a,b))
        consumed += microseconds(end-start)-sum(microseconds(b-a) for a,b in merged)
    return consumed


def inspect(row, intervals, at):
    timing=row['plan_json']['timing']
    budget=timing['time_budget_seconds']*1_000_000
    offset=row.get('elapsed_offset_seconds',0)*1_000_000
    consumed=offset+measure(intervals,at)
    deadline=(row['started_at']+timedelta(seconds=timing['calendar_window_seconds'])) if row.get('started_at') else None
    cutoff,reason=None,None
    if deadline and at >= deadline:
        cutoff,reason=deadline,'calendar_deadline'
    if consumed >= budget and row.get('started_at'):
        low,high=0,microseconds(at-row['started_at'])
        while low < high:
            middle=(low+high)//2
            instant=row['started_at']+timedelta(microseconds=middle)
            if offset+measure(intervals,instant) >= budget:
                high=middle
            else:
                low=middle+1
        spent_at=row['started_at']+timedelta(microseconds=low)
        if cutoff is None or spent_at < cutoff:
            cutoff,reason=spent_at,'time_budget'
    effective=offset+measure(intervals,cutoff or at)
    effective=max(row.get('elapsed_seconds',0)*1_000_000,effective)
    return {'elapsed_seconds':effective//1_000_000,
            'remaining_seconds':max(0,(budget-effective+999_999)//1_000_000),
            'deadline':deadline,'expired_at':cutoff,'reason':reason}
