"""Контракт ручного открытия готовых письменных ситуаций."""

from Api.assessment import submission


FIELD = 'participant_opening'
CONTRACT = 'explicit-ready/1'


def enabled(plan):
    return submission.enabled(plan) and plan.get(FIELD) == CONTRACT
