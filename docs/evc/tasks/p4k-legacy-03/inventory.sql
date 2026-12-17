-- Диагностика происхождения общих M8 строк и перекрёстных ссылок L01 §07.
-- Только SELECT. Запускать на изолированной копии в READ ONLY транзакции.
WITH result_source AS (
    SELECT r.id, r.assessment_id, r.cycle_db_id, c.cycle_id,
           a.owner_user_id, assignment.organization_id, a.profile_id, a.plan_json, a.plan_checksum,
           a.collection_json, a.collection_checksum,
           md5(to_jsonb(r)::text) AS fingerprint,
           CASE
               WHEN r.assessment_id IS NOT NULL AND r.cycle_db_id IS NULL
                    AND a.owner_user_id = assignment.recipient_user_id
                    AND program.status IN ('published', 'retired')
                    AND program.assignment_ref = assignment.assignment_ref
                    AND program.catalog_version_id = a.catalog_version_id
                    AND program.definition_checksum = a.program_checksum
                    AND a.plan_json->'program'->>'id' = program.id::text
                    AND a.plan_json->'program'->>'checksum' = a.program_checksum
                    AND a.plan_json->'program'->>'version' = program.version
                    AND a.plan_json->'program'->>'code' = program.code
                    AND a.plan_json->'catalog'->>'db_id' = a.catalog_version_id::text
                    AND a.plan_json->'profile'->>'id' = profile.id::text
                    AND a.plan_json->'profile'->>'checksum' = profile.checksum
                    AND profile.user_id = a.owner_user_id AND profile.organization_id = assignment.organization_id
                    AND profile.frozen_at IS NOT NULL THEN 'KEEP'
               WHEN r.cycle_db_id IS NOT NULL AND r.assessment_id IS NULL AND c.id IS NOT NULL THEN 'LEGACY'
               ELSE 'UNKNOWN'
           END AS ownership
    FROM m8_results r
    LEFT JOIN m5_cycles c ON c.id = r.cycle_db_id
    LEFT JOIN assessments a ON a.assessment_id = r.assessment_id
    LEFT JOIN organization_assessment_assignments assignment ON assignment.id = a.assignment_id
    LEFT JOIN assessment_program_definitions program ON program.id = a.program_definition_id
    LEFT JOIN assessment_personalized_profiles profile ON profile.id = a.profile_id
), revision_source AS (
    SELECT v.id, r.id AS results_id, v.revision_no, r.assessment_id, r.cycle_db_id, r.cycle_id,
           v.payload_json->'profile_ref' AS profile_ref, v.payload_json->'role_ref' AS role_ref,
           v.payload_json->'result_ref' AS result_ref, v.composition_checksum,
           md5(to_jsonb(v)::text) AS fingerprint,
           CASE
               WHEN r.ownership = 'KEEP' AND v.calculation_id IS NULL AND v.c46_revision_id IS NULL
                    AND v.payload_json->>'results_version' = 'assessment-results/1.0.0'
                    AND v.payload_json->>'assessment_id' = r.assessment_id::text
                    AND v.payload_json->>'subject_user_id' = r.owner_user_id::text
                    AND v.payload_json->>'organization_id' = r.organization_id::text
                    AND jsonb_typeof(r.plan_json->'profile'->'checksum') = 'string'
                    AND v.payload_json->'profile_ref' = jsonb_build_object(
                        'id', r.profile_id, 'checksum', r.plan_json->'profile'->'checksum')
                    AND v.payload_json->'personalized_profile_snapshot'->'ref' = v.payload_json->'profile_ref'
                    AND v.payload_json->'personalized_profile_snapshot'->'content' = r.plan_json->'profile'->'content'
                    AND jsonb_typeof(r.plan_json->'role') = 'object'
                    AND v.payload_json->'role_ref' = r.plan_json->'role'
                    AND v.payload_json->'plan' = r.plan_json
                    AND v.payload_json->>'plan_checksum' = r.plan_checksum
                    AND v.payload_json->'collection_snapshot' = r.collection_json
                    AND r.collection_json->'plan' = r.plan_json
                    AND r.collection_json->>'plan_checksum' = r.plan_checksum
                    AND v.payload_json->>'composition_checksum' = v.composition_checksum
                    AND v.composition_checksum = r.collection_checksum
                    AND v.payload_json->'processing'->>'status' = 'completed'
                    AND v.payload_json->'result_ref'->>'assessment_id' = r.assessment_id::text
                    AND v.payload_json->'result_ref'->>'id' = v.id::text THEN 'KEEP'
               WHEN r.ownership = 'LEGACY' AND calc.cycle_db_id = r.cycle_db_id
                    AND c46.cycle_db_id = r.cycle_db_id
                    AND NOT (v.payload_json ? 'assessment_id') THEN 'LEGACY'
               ELSE 'UNKNOWN'
           END AS ownership
    FROM m8_result_revisions v
    LEFT JOIN result_source r ON r.id = v.results_id
    LEFT JOIN m6_cycle_calculations calc ON calc.id = v.calculation_id
    LEFT JOIN m7_c46_revisions c46 ON c46.id = v.c46_revision_id
), report_source AS (
    SELECT p.id, v.cycle_db_id, md5(to_jsonb(p)::text) AS fingerprint,
           CASE
               WHEN v.ownership IN ('KEEP', 'LEGACY')
                    AND p.c67_json->>'cycle_id' = COALESCE(v.assessment_id, v.cycle_id)::text
                    AND p.c67_json->>'report_id' = p.id::text
                    AND p.c67_json->>'report_revision_no' = p.revision_no::text
                    AND p.c67_json->>'results_id' = v.results_id::text
                    AND p.c67_json->>'results_revision_id' = v.id::text
                    AND p.c67_json->>'results_revision_no' = v.revision_no::text
                    AND p.c67_json->>'audience' = p.audience
                    AND p.c67_json->>'template_version' = p.template_version
                    AND (NOT (p.c67_json ? 'assessment_id')
                         OR p.c67_json->>'assessment_id' = v.assessment_id::text)
                    AND (v.ownership = 'LEGACY' OR (
                        p.c67_json->'profile_ref' = v.profile_ref AND p.c67_json->'role_ref' = v.role_ref
                        AND p.c67_json->'provenance'->'result_ref' = v.result_ref
                        AND p.c67_json->'provenance'->>'composition_checksum' = v.composition_checksum
                        AND (p.status NOT IN ('ready', 'limited', 'no_result')
                             OR p.c67_json->'processing'->>'status' IN ('completed', 'recovered'))
                    )) THEN v.ownership
               ELSE 'UNKNOWN'
           END AS ownership
    FROM m8_reports p
    LEFT JOIN revision_source v ON v.id = p.result_revision_id
), shared_rows AS (
    SELECT 'm8_results' AS relation, id::text AS row_key, ownership, fingerprint FROM result_source
    UNION ALL SELECT 'm8_result_revisions', id::text, ownership, fingerprint FROM revision_source
    UNION ALL SELECT 'm8_reports', id::text, ownership, fingerprint FROM report_source
    UNION ALL SELECT 'm8_report_access_events', e.id::text, COALESCE(p.ownership, 'UNKNOWN'),
                     md5(to_jsonb(e)::text)
      FROM m8_report_access_events e LEFT JOIN report_source p ON p.id = e.report_id
), candidate_conflicts AS (
    SELECT candidate.id, md5(to_jsonb(candidate)::text) AS fingerprint
    FROM m8_report_correction_candidates candidate
    LEFT JOIN report_source expected ON expected.id = candidate.expected_report_id
    LEFT JOIN revision_source v ON v.id = candidate.result_revision_id
    WHERE expected.ownership IS DISTINCT FROM 'LEGACY' OR expected.cycle_db_id IS DISTINCT FROM candidate.cycle_db_id
       OR v.ownership IS DISTINCT FROM 'LEGACY' OR v.cycle_db_id IS DISTINCT FROM candidate.cycle_db_id
), cross_references AS (
    SELECT 'm8_result_keys' AS relation, jsonb_build_array(k.cycle_db_id, k.request_key)::text AS row_key,
           md5(to_jsonb(k)::text) AS fingerprint,
           'legacy_result_key_cross_source' AS diagnostic
    FROM m8_result_keys k LEFT JOIN revision_source v ON v.id = k.result_revision_id
    WHERE v.ownership IS DISTINCT FROM 'LEGACY' OR v.cycle_db_id IS DISTINCT FROM k.cycle_db_id
    UNION ALL
    SELECT 'm8_published_reports', pointer.cycle_db_id::text, md5(to_jsonb(pointer)::text),
           'legacy_publish_pointer_cross_source'
    FROM m8_published_reports pointer LEFT JOIN report_source p ON p.id = pointer.report_id
    WHERE p.ownership IS DISTINCT FROM 'LEGACY' OR p.cycle_db_id IS DISTINCT FROM pointer.cycle_db_id
    UNION ALL
    SELECT 'm8_report_correction_candidates', id::text, fingerprint, 'legacy_correction_candidate_cross_source'
    FROM candidate_conflicts
    UNION ALL
    SELECT 'm8_report_corrections', correction.id::text, md5(to_jsonb(correction)::text),
           'legacy_correction_report_cross_source'
    FROM m8_report_corrections correction
    LEFT JOIN m8_report_correction_candidates candidate ON candidate.id = correction.candidate_id
    LEFT JOIN report_source p ON p.id = correction.report_id
    LEFT JOIN report_source previous ON previous.id = correction.previous_report_id
    WHERE p.ownership IS DISTINCT FROM 'LEGACY' OR p.cycle_db_id IS DISTINCT FROM correction.cycle_db_id
       OR previous.ownership IS DISTINCT FROM 'LEGACY' OR previous.cycle_db_id IS DISTINCT FROM correction.cycle_db_id
       OR candidate.cycle_db_id IS DISTINCT FROM correction.cycle_db_id
       OR EXISTS (SELECT 1 FROM candidate_conflicts conflict WHERE conflict.id = correction.candidate_id)
)
SELECT relation, row_key, ownership, fingerprint, NULL::text AS diagnostic FROM shared_rows
UNION ALL SELECT relation, row_key, 'UNKNOWN', fingerprint, diagnostic FROM cross_references
ORDER BY relation, row_key;
