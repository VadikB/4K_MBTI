import json
import sys
from types import SimpleNamespace

import pytest

from scripts import run_functional_personalization_matrix as personalization
from scripts import run_functional_scenario_matrix as scenario


@pytest.mark.parametrize('external', [False, True])
def test_scenario_cli_with_controlled_responses(monkeypatch, tmp_path, external):
    source = tmp_path / 'inputs'
    source.mkdir()
    output = tmp_path / 'out'
    summary = source / 'protocol-v2-final-summary.json'
    (source / 'generation.json').write_text('{"candidate_as":{}}')
    cases = sorted(set(scenario.GLOBAL_CASES) | set(scenario.SCOPE_CASES.values()) |
                   {r['CaseID'] for r in scenario.read_json(scenario.PLAN) if r.get('CaseID')})
    summary.write_text(json.dumps({'positions': [
        {'case_ref': {'case_id': case}, 'profile_ref': {},
         'assessment_situation_ref': {'artifact_path': 'generation.json', 'sha256': scenario.digest({})}} for case in cases
    ]}))

    class Gateway:
        enabled = True

        def chat_with_trace(self, messages, **kwargs):
            item = json.loads(messages[-1]['content'])['scenario_test']
            rejection = item['TestID'] in scenario.EXPECTED_REJECTION_TESTS
            return SimpleNamespace(content=json.dumps({
                'status': 'PASS', 'trace': [{}], 'defects': [{}] if rejection else [],
                'checks': [{'code': 'not_presented', 'status': 'PASS'}] if rejection else [],
            }))

    monkeypatch.setattr(scenario, 'DEFAULT_OUTPUT', source if not external else source / 'absent')
    monkeypatch.setattr(scenario, 'DeepSeekGateway', Gateway)
    monkeypatch.setattr(scenario, '_provider_record', lambda *args, **kwargs: {})
    monkeypatch.setenv('P4K_EVIDENCE_ROOT', str(tmp_path.resolve()))
    argv = ['scenario', '--output', str(output)]
    if external:
        argv += ['--input', str(summary)]
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(sys, 'argv', [*argv, '--allow-provider'])
    scenario.main()
    before = len(list((output / 'results').glob('*.json')))
    assert before == 34
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(scenario, 'DeepSeekGateway', lambda: pytest.fail('unexpected gateway'))
    scenario.main()
    assert len(list((output / 'results').glob('*.json'))) == before
    assert json.loads((output / 'run-receipt.json').read_text())['outcome'] == 'PASS'


def test_selected_profile_excludes_unrelated_saved_error(tmp_path):
    (tmp_path / 'matrix-summary.json').write_text(json.dumps({
        'errors': [{'test_id': 'OTHER', 'error': 'old unrelated error'}]
    }))
    result = personalization.summarize_existing(
        [{'TestID': 'SELECTED', 'CaseID': 'case'}], tmp_path)
    assert [item['test_id'] for item in result['errors']] == ['SELECTED']


def test_external_manifest_paths_are_rebased_without_falling_back(tmp_path, monkeypatch):
    from pathlib import Path

    from scripts import run_evidence as evidence
    from scripts import retest_functional_personalization_v2 as retest

    source = tmp_path / 'external'
    history = tmp_path / 'checkout/docs/evc/history'
    for root, status in ((source, 'FAIL'), (history, 'PASS')):
        (root / 'tester').mkdir(parents=True)
        (root / 'tester/profile.json').write_text(json.dumps({'conclusion': {'status': status}}))
    monkeypatch.setattr(retest, 'DEFAULT_OUTPUT', history)
    assert retest.old_status('profile', source) == 'FAIL'
    resolved = evidence.matrix_input(source, history / 'tester/profile.json', history)
    assert resolved == source / 'tester/profile.json'
    resolved.unlink()
    assert retest.old_status('profile', source) == 'NOT_RUN'
    assert not evidence.matrix_input(source, history / 'tester/profile.json', history).exists()
    (source / 'link').symlink_to(history / 'tester', target_is_directory=True)
    with pytest.raises(ValueError, match='вне выбранного входа'):
        evidence.matrix_input(source, Path('link/profile.json'), history)
