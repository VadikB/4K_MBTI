from __future__ import annotations

import json

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.legacy_execution.assessment_shadow_repository import AssessmentShadowRepository
from Api.snapshot_integrity import bind_execution_snapshot, snapshot_checksum


@pytest.mark.integration
def test_shadow_comparison_aggregate_uses_sanitized_counts(test_database_url) -> None:
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        connection.execute("DROP TABLE IF EXISTS assessment_shadow_evaluation_runs")
        connection.execute(
            """
            CREATE TABLE assessment_shadow_evaluation_runs (
                id BIGSERIAL PRIMARY KEY,
                session_id BIGINT NOT NULL,
                competency_code TEXT NOT NULL,
                official_agent_code TEXT NOT NULL,
                official_agent_version INTEGER NOT NULL,
                official_agent_checksum TEXT NOT NULL,
                shadow_agent_code TEXT NOT NULL,
                shadow_agent_version INTEGER NOT NULL,
                shadow_agent_checksum TEXT NOT NULL,
                status TEXT NOT NULL,
                official_summary_json JSONB NOT NULL,
                shadow_summary_json JSONB,
                comparison_json JSONB,
                error_code TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                completed_at TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO assessment_shadow_evaluation_runs (
                session_id, competency_code,
                official_agent_code, official_agent_version, official_agent_checksum,
                shadow_agent_code, shadow_agent_version, shadow_agent_checksum,
                status, official_summary_json, shadow_summary_json, comparison_json, completed_at
            ) VALUES
                (1, 'communication', 'communication', 1, 'official',
                 'communication_shadow', 2, 'shadow', 'completed', '{}', '{}',
                 '{"compared_skill_count": 2, "exact_level_match_count": 1}', NOW()),
                (2, 'communication', 'communication', 1, 'official',
                 'communication_shadow', 2, 'shadow', 'completed', '{}', '{}',
                 '{"compared_skill_count": 1, "exact_level_match_count": 1}', NOW()),
                (3, 'communication', 'communication', 1, 'official',
                 'communication_shadow', 2, 'shadow', 'failed', '{}', NULL, NULL, NOW())
            """
        )

        result = AssessmentShadowRepository().aggregate_comparisons(connection=connection)

        assert result["totals"]["run_count"] == 3
        assert result["totals"]["completed_count"] == 2
        assert result["totals"]["failed_count"] == 1
        assert result["totals"]["exact_level_match_percent"] == 66.67
        assert len(result["groups"]) == 1
        assert result["groups"][0]["shadow_agent_version"] == 2

        connection.execute("DROP TABLE assessment_shadow_evaluation_runs")
