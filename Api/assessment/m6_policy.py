"""Порядок запуска из закреплённого плана, включая прежние режимы."""
from Api.assessment import addressing, research, retirement, submission


AFTER_AS = 'after_as_closed'
AFTER_COLLECTION = 'after_collection_closed'


def starts_after_as(plan):
    return submission.enabled(plan) and plan['execution'].get('m6_start') == AFTER_AS


def waiting(row):
    plan = row['plan_json']
    return row['status'] != 'collection_closed' and (
        retirement.unavailable(row) or research.marked(row)
        or (not starts_after_as(plan) and (
            addressing.one_reply(plan) or plan.get('execution', {}).get('m6_start') == AFTER_COLLECTION)))


def deferred_sql(alias):
    plan = f"{alias}.plan_json"
    contract = f"{plan}->'execution'->>'contract'"
    policy = f"{plan}->'execution'->>'m6_start'"
    return f"""(COALESCE({plan}->>'test_research'='{research.ASSIGNMENT_REF}', FALSE)
        OR COALESCE({policy}='{AFTER_COLLECTION}', FALSE)
        OR (COALESCE({contract}='{addressing.ONE_REPLY}', FALSE) AND NOT (
            COALESCE({policy}='{AFTER_AS}', FALSE)
            AND COALESCE({plan}->>'submission_contract'='{submission.CONTRACT}', FALSE))))"""
