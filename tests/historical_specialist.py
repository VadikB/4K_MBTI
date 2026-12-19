"""Create pre-withdrawal fixtures. No production switch re-enables Specialist 2.3."""
from Api.assessment import retirement


def before_retirement(monkeypatch):
    """Use only for seeding or reproducing historical executions on isolated test DBs."""
    monkeypatch.setattr(retirement, "retired", lambda program: False)
    monkeypatch.setattr(retirement, "retired_sql", lambda alias: "FALSE")
