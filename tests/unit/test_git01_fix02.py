import json
import shutil
import sys

import pytest

from scripts import check_run_artifacts as guard
from scripts import run_functional_personalization_matrix as matrix
from scripts import run_functional_scenario_matrix as scenario


def test_reversed_historical_situations_cannot_reuse_old_pass(monkeypatch, tmp_path):
    source = matrix.DEFAULT_OUTPUT
    final = json.loads((source / 'protocol-v2-final-summary.json').read_text())
    final['positions'].reverse()
    manifest = tmp_path / 'reversed.json'
    manifest.write_text(json.dumps(final))
    out = tmp_path / 'scenario'
    shutil.copytree(source / 'scenario-v2-executed/results', out / 'results')
    assert len(list((out / 'results').glob('*.json'))) == 34
    monkeypatch.setenv('P4K_EVIDENCE_ROOT', str(tmp_path.resolve()))
    monkeypatch.setattr(scenario, 'DeepSeekGateway', lambda: pytest.fail('provider called'))
    monkeypatch.setattr(sys, 'argv', ['scenario', '--input', str(manifest),
                                     '--artifact-root', str(source), '--output', str(out)])
    with pytest.raises(SystemExit) as failure:
        scenario.main()
    assert failure.value.code == 1
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['errors']
    assert json.loads((out / 'run-receipt.json').read_text())['outcome'] == 'FAIL'


def test_new_profile_summary_paths_are_relative_and_work_after_move(tmp_path):
    source = tmp_path / 'before'
    for folder in ('generations', 'tester'):
        (source / folder).mkdir(parents=True)
    (source / 'generations/profile.json').write_text(json.dumps({
        'candidate_checksum': 'test', 'deterministic_validation': {'status': 'PASS'}
    }))
    (source / 'tester/profile.json').write_text(json.dumps({
        'structurally_valid': True, 'conclusion': {'status': 'PASS'}
    }))
    summary = matrix.summarize_existing([{'TestID': 'PROFILE', 'CaseID': 'case'}], source)
    assert summary['results'][0]['generation_path'] == 'generations/profile.json'
    moved = tmp_path / 'moved'
    source.rename(moved)
    assert (moved / summary['results'][0]['generation_path']).is_file()


@pytest.mark.parametrize(('path', 'data'), [
    ('web/remediation.json', {'schema_version': 2, 'created_at': 'now', 'selected': 1,
                              'results': [{'test_id': 'P', 'case_id': 'C', 'history': [],
                                           'final_status': 'PASS', 'admitted': True}]}),
    ('exports/repair.json', {'schema_version': 1, 'created_at': 'now', 'selected': 1,
                            'results': [{'negative_id': 'N'}], 'errors': []}),
    ('exports/artifacts/proof.png', b'\x89PNG\r\n\x1a\n'),
])
def test_artifact_signatures_cover_matrix_and_export_outputs(path, data):
    blob = json.dumps(data).encode() if isinstance(data, dict) else data
    assert guard.is_evidence(path, blob)
    assert not guard.is_evidence('web/assets/logo.png', b'\x89PNG\r\n\x1a\n')


def test_new_bundle_portable_between_local_external_and_moved(monkeypatch, tmp_path):
    import tempfile
    from types import SimpleNamespace

    from scripts import summarize_functional_personalization_v2 as packager

    class ControlledGateway:
        enabled = True

        def chat_with_trace(self, messages, **kwargs):
            item = json.loads(messages[-1]['content'])['scenario_test']
            rejection = item['TestID'] in scenario.EXPECTED_REJECTION_TESTS
            return SimpleNamespace(content=json.dumps({
                'status': 'PASS', 'trace': [{}], 'defects': [{}] if rejection else [],
                'checks': [{'code': 'not_presented', 'status': 'PASS'}] if rejection else [],
            }))

    external = tmp_path.resolve() / 'external'
    external.mkdir()
    monkeypatch.setenv('P4K_EVIDENCE_ROOT', str(tmp_path.resolve()))
    monkeypatch.setattr(scenario, 'DeepSeekGateway', ControlledGateway)
    monkeypatch.setattr(scenario, '_provider_record', lambda *args, **kwargs: {})
    packager_args = SimpleNamespace(input=matrix.DEFAULT_OUTPUT)
    manifest_name = 'protocol-v2-final-summary.json'

    def pack(directory):
        from scripts.run_evidence import matrix_output

        with matrix_output('portable', directory) as output:
            packager.run(packager_args, output)
        manifest = json.loads((directory / manifest_name).read_text())
        for position in manifest['positions']:
            if 'case_ref' in position:
                for reference in (position['assessment_situation_ref']['artifact_path'], position['final_tester_path']):
                    assert not reference.startswith(('/', 'docs/'))
                    assert (directory / reference).is_file()
        return manifest

    def execute(directory, *, allow=False):
        argv = ['scenario', '--input', str(directory / manifest_name),
                '--output', str(directory / 'scenario')]
        if allow:
            argv.append('--allow-provider')
        monkeypatch.setattr(sys, 'argv', argv)
        scenario.main()
        summary = json.loads((directory / 'scenario/summary.json').read_text())
        assert summary['status_counts'] == {'PASS': 34}

    manifest = pack(external)
    execute(external, allow=True)
    monkeypatch.setattr(scenario, 'DeepSeekGateway', lambda: pytest.fail('provider called'))

    stand = scenario.ROOT / '.test-stand'
    stand.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='portable-', dir=stand) as local:
        local = type(external)(local)
        local_manifest = pack(local)
        assert [p.get('assessment_situation_ref') for p in local_manifest['positions']] == [
            p.get('assessment_situation_ref') for p in manifest['positions']]
        shutil.copytree(external / 'scenario', local / 'scenario')
        execute(local)

    moved = tmp_path.resolve() / 'moved'
    external.rename(moved)
    execute(moved)


@pytest.mark.parametrize('change', ['plan', 'manifest', 'situation_bytes', 'response'])
def test_scenario_replay_refuses_changed_inputs_without_provider(monkeypatch, tmp_path, change):
    from types import SimpleNamespace

    monkeypatch.setenv('P4K_EVIDENCE_ROOT', str(tmp_path.resolve()))
    item = next(row for row in scenario.read_json(scenario.PLAN)
                if row.get('CaseID') and row['TestID'] not in scenario.EXPECTED_REJECTION_TESTS)
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps([item]))
    monkeypatch.setattr(scenario, 'PLAN', plan)
    payload = {'AssessmentSituationID': 'synthetic', 'Version': '1'}
    situation = tmp_path / 'situation.json'
    situation.write_text(json.dumps({'candidate_as': payload}))
    manifest = tmp_path / 'manifest.json'
    data = {'schema_version': 2, 'positions': [{
        'case_ref': {'case_id': item['CaseID']}, 'profile_ref': {},
        'assessment_situation_ref': {
            'id': 'synthetic', 'version': '1', 'artifact_path': situation.name, 'sha256': scenario.digest(payload)
        }
    }]}
    manifest.write_text(json.dumps(data))
    gateway = SimpleNamespace(enabled=True, chat_with_trace=lambda *args, **kwargs: SimpleNamespace(
        content='{"status":"PASS","trace":[{}],"checks":[],"defects":[]}'))
    monkeypatch.setattr(scenario, 'DeepSeekGateway', lambda: gateway)
    monkeypatch.setattr(scenario, '_provider_record', lambda *args, **kwargs: {})
    out = tmp_path / 'out'
    argv = ['scenario', '--input', str(manifest), '--output', str(out)]
    monkeypatch.setattr(sys, 'argv', [*argv, '--allow-provider'])
    scenario.main()
    if change == 'plan':
        plan.write_text(json.dumps([{**item, 'Версия плана': 'updated'}]))
    elif change == 'manifest':
        manifest.write_text(json.dumps({**data, 'schema_version': 3}))
    elif change == 'situation_bytes':
        situation.write_text(situation.read_text() + '\n')
    else:
        result_path = next((out / 'results').glob('*.json'))
        result = json.loads(result_path.read_text())
        result['result']['trace'].append({'changed': True})
        result_path.write_text(json.dumps(result))
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(scenario, 'DeepSeekGateway', lambda: pytest.fail('provider called'))
    with pytest.raises(SystemExit) as exc:
        scenario.main()
    assert exc.value.code == 1
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['completed'] == 0
    assert summary['errors'][0]['error'] == 'SAVED_RESULT_UNVERIFIED'
