from Api import routes
from Api.org_access import AdminScope


class DashboardConnection:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        assert "FROM assessments a" in sql and "m8_reports" in sql
        assert "registered.assessment_id=a.assessment_id" in sql
        assert "m5_cycles" not in sql and "m10_pipeline_runs" not in sql
        self.params = params
        return self

    def fetchall(self):
        return self.rows


def test_admin_dashboard_uses_assessment_counts_and_scopes_organizations():
    connection = DashboardConnection([{"started": 3, "closed": 2, "published_reports": 1}])
    dashboard = routes._build_admin_dashboard(
        connection, AdminScope(organization_ids=(23,), actor_user_id=7), "30d",
    )
    assert connection.params == ([23],)
    metrics = {item.label: (item.value, item.delta) for item in dashboard.metrics}
    assert metrics == {
        "Опубликованные отчёты": ("1", "За всё время"),
        "Прохождение оценки": ("Завершено 2 из 3", "Активные организации и назначения"),
    }
    assert dashboard.competency_average == dashboard.insights == dashboard.activity_points == []


def test_admin_dashboard_without_assessments_has_no_fake_percentage_or_score():
    connection = DashboardConnection([])
    dashboard = routes._build_admin_dashboard(connection, AdminScope(is_superadmin=True), "30d")
    assert connection.params == ()
    assert [item.value for item in dashboard.metrics] == ["0", "Оценки ещё не начинались"]
