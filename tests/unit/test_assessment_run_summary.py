"""No DB/provider: synthetic evidence validates the actual runner/Node contract."""
import copy
import hashlib
import json
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from Api.platform_checks import CheckJournal
from scripts.assessment_first_case import summarize_runs
from scripts.platform_check_evidence import project_evidence

FIXTURE = Path(__file__).resolve().parents[1] / 'browser/fixtures/first-case-success.json'


def save(directory, name, value):
    (directory / (name + '.json')).write_text(json.dumps(value))


def successful_run(root, name='run'):
    directory = root / name
    directory.mkdir()
    run = {'run_id': name, 'database': 'product4k_pytest_' + name}
    save(directory, 'run', run)
    save(directory, 'cleanup', {**run, 'owner_verified': True, 'database_absent': True, 'state_absent': True})
    after = json.loads(FIXTURE.read_text())
    before = copy.deepcopy(after)
    before['cycle']['started_at'] = before['sessions'][0]['started_at'] = before['assessment_situation']['started_at'] = None
    save(directory, 'source-to-runtime-receipt', before)
    save(directory, 'first-case-receipt', after)
    # Only a synthetic file-existence fixture, not a real browser screenshot.
    (directory / 'first-case.png').write_bytes(b'synthetic-test-only')
    complete(directory, name)
    return directory


def complete(directory, name='run'):
    save(directory, 'completion', {'run_id': name, 'status': 'completed', 'exit_code': 0,
        'receipt_file': 'first-case-receipt.json',
        'receipt_sha256': hashlib.sha256((directory / 'first-case-receipt.json').read_bytes()).hexdigest()})


def result(root, exit_code=0):
    return summarize_runs(root, exit_code)['runs'][0]['result']


def test_reproduced_nonzero_exit_failure_and_empty_receipt_is_not_pass(tmp_path):
    directory = successful_run(tmp_path)
    save(directory, 'failure', {})
    save(directory, 'first-case-receipt', {})
    assert result(tmp_path, 1) == 'FAIL'


@pytest.mark.parametrize('name', ['completion', 'cleanup', 'source-to-runtime-receipt', 'first-case-receipt'])
def test_incomplete_evidence_never_passes(tmp_path, name):
    directory = successful_run(tmp_path)
    (directory / (name + '.json')).unlink()
    assert result(tmp_path) == 'FAIL'


@pytest.mark.parametrize('name', ['failure', 'failure-receipt', 'cleanup-deferred'])
def test_failure_artifact_even_empty_blocks_pass(tmp_path, name):
    directory = successful_run(tmp_path)
    save(directory, name, {})
    assert result(tmp_path) == 'FAIL'


@pytest.mark.parametrize('contents', ['{}', 'null', '{broken', '[]'])
def test_invalid_receipt_never_passes_or_crashes(tmp_path, contents):
    directory = successful_run(tmp_path)
    (directory / 'first-case-receipt.json').write_text(contents)
    complete(directory)
    assert result(tmp_path) == 'FAIL'


def importable_first_run(tmp_path, *, answers=0, bound=False):
    run_id = uuid4().hex
    directory = successful_run(tmp_path, run_id)
    run = json.loads((directory / 'run.json').read_text())
    run.update(profile='assessment-first-case/1.1', provider_mode='real')
    cycle_id, session_id, as_id = (str(uuid4()) for _ in range(3))
    for name in ('source-to-runtime-receipt', 'first-case-receipt'):
        receipt = json.loads((directory / (name + '.json')).read_text())
        receipt['cycle']['cycle_id'] = cycle_id
        receipt['sessions'][0]['session_id'] = session_id
        receipt['assessment_situation']['assessment_situation_id'] = as_id
        receipt['presented_as']['assessment_situation_id'] = as_id
        if name == 'first-case-receipt':
            receipt['assessment_answers'] = answers
        if bound:
            receipt['run_id'] = run_id
        save(directory, name, receipt)
    if bound:
        path = directory / 'first-case-receipt.json'
        run['first_case_receipt'] = {'file': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                                     'cycle_id': cycle_id}
    save(directory, 'run', run)
    complete(directory, run_id)
    save(directory, 'process-result', {'run_id': run_id, 'exit_code': 0})
    (directory / 'cleanup.json').unlink()
    return directory, cycle_id


@pytest.mark.parametrize("answers,times_out", [(0, False), (1, False), (0, True), (1, True)])
def test_first_admission_stage_needs_positive_validator_result(tmp_path, monkeypatch, answers, times_out):
    directory, cycle_id = importable_first_run(tmp_path, answers=answers)

    if times_out:
        def timeout(command, **kwargs):
            raise subprocess.TimeoutExpired(command, kwargs['timeout'])

        monkeypatch.setattr(subprocess, 'run', timeout)

    projected = project_evidence(CheckJournal(tmp_path / "journal"), directory)
    assert projected.status == 'incomplete'
    assert projected.cleanup == 'needs_review'
    if answers == 0 and not times_out:
        assert projected.assessment_answers == 0
        assert [(stage.stage, str(stage.cycle_id)) for stage in projected.stages] == [
            ('first_case_started', cycle_id),
        ]
    else:
        assert projected.assessment_answers is None
        assert projected.stages == []


@pytest.mark.parametrize('bound', [False, True])
def test_first_admission_rejects_pair_from_another_runs_cycle(tmp_path, bound):
    own, _ = importable_first_run(tmp_path, bound=bound)
    foreign, _ = importable_first_run(tmp_path, bound=bound)
    for name in ('first-case-receipt.json', 'source-to-runtime-receipt.json'):
        (own / name).write_bytes((foreign / name).read_bytes())
    if bound:
        complete(own, own.name)  # Rehashing completion leaves the original manifest anchor intact.
    outcome = next(item for item in summarize_runs(tmp_path, 0)['runs'] if item['run']['run_id'] == own.name)
    assert outcome['first_case_verified'] is False
    if not bound:
        assert 'COMPLETION_RECEIPT_MISMATCH' in outcome['validation_errors']
    projected = project_evidence(CheckJournal(tmp_path / 'journal'), own)
    assert projected.status == 'incomplete'
    assert projected.started_at is None
    assert projected.assessment_answers is None
    assert projected.stages == []


@pytest.mark.parametrize('mutation,verified', [
    ('missing_cleanup', True), ('missing_completion', True), ('failed_completion', True),
    ('completion_hash', False), ('completion_run', False), ('manifest_cycle', False),
    ('preparation_run', False),
])
def test_manifest_bound_first_admission_checks_published_claims(tmp_path, mutation, verified):
    directory, own_cycle = importable_first_run(tmp_path, bound=True)
    if mutation == 'missing_completion':
        (directory / 'completion.json').unlink()
    elif mutation.startswith('completion_') or mutation == 'failed_completion':
        value = json.loads((directory / 'completion.json').read_bytes())
        if mutation == 'failed_completion':
            value.update(status='failed', exit_code=1, receipt_sha256=None)
        elif mutation == 'completion_hash':
            value['receipt_sha256'] = '0' * 64
        else:
            value['run_id'] = uuid4().hex
        save(directory, 'completion', value)
    elif mutation == 'manifest_cycle':
        value = json.loads((directory / 'run.json').read_bytes())
        value['first_case_receipt']['cycle_id'] = str(uuid4())
        save(directory, 'run', value)
    elif mutation == 'preparation_run':
        value = json.loads((directory / 'source-to-runtime-receipt.json').read_bytes())
        value['run_id'] = uuid4().hex
        save(directory, 'source-to-runtime-receipt', value)

    projected = project_evidence(CheckJournal(tmp_path / 'journal'), directory)
    assert projected.status == 'incomplete'
    assert projected.assessment_answers == (0 if verified else None)
    assert [(stage.stage, str(stage.cycle_id)) for stage in projected.stages] == (
        [('first_case_started', own_cycle)] if verified else [])


def test_failure_exit_without_failure_artifact_is_not_pass(tmp_path):
    successful_run(tmp_path)
    assert result(tmp_path, 1) == 'FAIL'


@pytest.mark.parametrize('status', ['PASS', 'PASS_WITH_WARNINGS'])
def test_complete_success_with_bound_evidence_passes(tmp_path, status):
    directory = successful_run(tmp_path)
    receipt = json.loads((directory / 'first-case-receipt.json').read_text())
    receipt['functional_generation']['admission_status'] = status
    save(directory, 'first-case-receipt', receipt)
    complete(directory)
    summary = summarize_runs(tmp_path, 0)
    assert summary['runs'][0]['result'] == 'PASS'
    assert summary['result'] == 'PASS'


@pytest.mark.parametrize('corruption', ['receipt_hash', 'cleanup_owner', 'completion_status', 'completion_exit',
    'completion_owner', 'answer', 'unadmitted', 'stage', 'presented_as', 'pre_start_chain', 'screenshot'])
def test_corrupt_completion_or_evidence_blocks_pass(tmp_path, corruption):
    directory = successful_run(tmp_path)
    if corruption == 'receipt_hash':
        (directory / 'first-case-receipt.json').write_text(FIXTURE.read_text() + '\n')
    elif corruption == 'cleanup_owner':
        value = json.loads((directory / 'cleanup.json').read_text()); value['run_id'] = 'foreign'
        save(directory, 'cleanup', value)
    elif corruption.startswith('completion_'):
        value = json.loads((directory / 'completion.json').read_text())
        value[{'completion_status': 'status', 'completion_exit': 'exit_code', 'completion_owner': 'run_id'}[corruption]] = {
            'completion_status': 'failed', 'completion_exit': 1, 'completion_owner': 'foreign'}[corruption]
        save(directory, 'completion', value)
    elif corruption == 'screenshot':
        (directory / 'first-case.png').unlink()
    elif corruption == 'pre_start_chain':
        value = json.loads((directory / 'source-to-runtime-receipt.json').read_text())
        value['assessment_situation']['assessment_situation_id'] = 'foreign'
        save(directory, 'source-to-runtime-receipt', value)
    else:
        value = json.loads((directory / 'first-case-receipt.json').read_text())
        if corruption == 'answer': value['assessment_answers'] = 1
        if corruption == 'unadmitted': value['functional_generation']['admitted_for_participant'] = False
        if corruption == 'stage': value['functional_generation']['stages']['tester']['batch_count'] = 0
        if corruption == 'presented_as': value['presented_as']['assessment_situation_id'] = 'foreign'
        save(directory, 'first-case-receipt', value)
        complete(directory)
    assert result(tmp_path) == 'FAIL'


def test_mixed_batch_uses_each_runs_recorded_process_exit(tmp_path):
    good = successful_run(tmp_path, 'good')
    bad = successful_run(tmp_path, 'bad')
    save(good, 'process-result', {'run_id': 'good', 'exit_code': 0})
    save(bad, 'process-result', {'run_id': 'bad', 'exit_code': 1})
    results = {r['run']['run_id']: r['result'] for r in summarize_runs(tmp_path, 1)['runs']}
    assert results == {'good': 'PASS', 'bad': 'FAIL'}


def test_empty_batch_is_failure(tmp_path):
    summary = summarize_runs(tmp_path, 0)
    assert summary['result'] == 'FAIL'
    assert summary['exit_code'] == 1


def test_process_result_is_recorded_only_for_new_runs(tmp_path):
    from scripts.assessment_first_case import record_process_result
    old = successful_run(tmp_path, 'old')
    previous = set(tmp_path.glob('*/run.json'))
    new = successful_run(tmp_path, 'new')
    record_process_result(tmp_path, previous, 1)
    assert not (old / 'process-result.json').exists()
    assert json.loads((new / 'process-result.json').read_text()) == {'run_id': 'new', 'exit_code': 1}


def test_summarize_cli_returns_failure_for_invalid_evidence_even_if_child_exited_zero(tmp_path, monkeypatch, capsys):
    import sys
    from scripts.assessment_first_case import main
    directory = successful_run(tmp_path)
    save(directory, 'first-case-receipt', {})
    save(tmp_path, 'runner-result', {'exit_code': 0})
    monkeypatch.setattr(sys, 'argv', ['assessment_first_case.py', '--directory', str(tmp_path), '--summarize-only'])
    assert main() == 1
    value = json.loads((tmp_path / 'runner-result.normalized.json').read_text())
    assert value['process_exit_code'] == 0 and value['exit_code'] == 1 and value['result'] == 'FAIL'
    capsys.readouterr()


def published_successful_run(root, *, future=False):
    """Synthetic AS/stages/start receipt, NOT evidence of actual LLM/PATH success."""
    from tests.path_start_release_source import DEFAULT_RECEIPT, load_release_receipt, stage_release_receipt
    from tests.unit.test_path_start_release_source import selected_fixture
    source = json.loads(DEFAULT_RECEIPT.read_bytes())
    if future:
        inputs = root / 'input'; inputs.mkdir()
        original, source, selected = selected_fixture(inputs, source)
    else:
        original = None
        _, selected = load_release_receipt()
    directory = successful_run(root)
    staged = stage_release_receipt(selected, directory)
    if original:
        original.unlink()  # The summary must not depend on the original external path.
    run = json.loads((directory / 'run.json').read_bytes())
    run.update(program_source='published-pilot', published_release_ref=selected)
    save(directory, 'run', run)
    for name in ('source-to-runtime-receipt', 'first-case-receipt'):
        receipt = json.loads((directory / (name + '.json')).read_bytes())
        receipt.update(program_definition=copy.deepcopy(source['program']),
                       assessment_configuration=source['configuration'], catalog=source['catalog'])
        receipt['cycle']['catalog_ref_json']['checksum'] = source['catalog']['manifest_checksum']
        save(directory, name, receipt)
    complete(directory)
    return directory, staged


@pytest.mark.parametrize('future', [False, True])
def test_selected_source_survives_original_removal_and_cleanup(tmp_path, future):
    published_successful_run(tmp_path, future=future)
    assert result(tmp_path) == 'PASS'


@pytest.mark.parametrize('corrupt', ['missing_copy', 'changed_bytes', 'missing_ref', 'ref_checksum',
    'before_version', 'after_version', 'after_program_id', 'after_checksum', 'unadmitted', 'missing_stage'])
def test_selected_source_or_runtime_drift_never_passes_summary(tmp_path, corrupt):
    directory, _ = published_successful_run(tmp_path)
    if corrupt == 'missing_copy': (directory / 'published-release-source.json').unlink()
    elif corrupt == 'changed_bytes':
        path = directory / 'published-release-source.json'; path.write_bytes(path.read_bytes() + b'\n')
    elif corrupt in ('missing_ref', 'ref_checksum'):
        run = json.loads((directory / 'run.json').read_bytes())
        if corrupt == 'missing_ref': run.pop('published_release_ref'); run.pop('program_source')
        else: run['published_release_ref']['program']['definition_checksum'] = '0' * 64
        save(directory, 'run', run)
    else:
        name = 'source-to-runtime-receipt' if corrupt == 'before_version' else 'first-case-receipt'
        receipt = json.loads((directory / (name + '.json')).read_bytes())
        if corrupt in ('before_version', 'after_version'): receipt['program_definition']['version'] = 'wrong'
        if corrupt == 'after_program_id': receipt['program_definition']['id'] = 999
        if corrupt == 'after_checksum': receipt['program_definition']['definition_checksum'] = '0' * 64
        if corrupt == 'unadmitted': receipt['functional_generation']['admitted_for_participant'] = False
        if corrupt == 'missing_stage': receipt['functional_generation']['stages']['challenger']['batch_count'] = 0
        save(directory, name, receipt)
        complete(directory)
    assert result(tmp_path) == 'FAIL'


@pytest.mark.parametrize('corrupt', [None, 'release', 'sha'])
def test_bootstrap_summary_requires_matching_saved_published_source(tmp_path, corrupt):
    from tests.path_start_release_source import load_release_receipt, stage_release_receipt
    source, selected = load_release_receipt()
    directory = tmp_path / 'run'; directory.mkdir()
    stage_release_receipt(selected, directory)
    run = {'run_id': 'run', 'database': 'product4k_pytest_run', 'scope': 'bootstrap_repeat',
           'program_source': 'published-pilot', 'published_release_ref': selected}
    save(directory, 'run', run)
    save(directory, 'cleanup', {**run, 'owner_verified': True, 'database_absent': True, 'state_absent': True})
    # Explicitly synthetic historic diagnostic provenance, not a real bootstrap here.
    path = Path(__file__).resolve().parents[2] / 'docs/evc/evidence/assessment-contour-2026-11-04/source-provenance.json'
    provenance = json.loads(path.read_bytes())
    provenance.update(release=source, release_receipt_sha256=selected['sha256'])
    if corrupt == 'release': provenance['release']['program']['version'] = 'wrong'
    if corrupt == 'sha': provenance['release_receipt_sha256'] = '0' * 64
    save(directory, 'source-provenance', provenance)
    save(directory, 'completion', {'run_id': 'run', 'status': 'completed', 'exit_code': 0,
        'receipt_file': 'source-provenance.json',
        'receipt_sha256': hashlib.sha256((directory / 'source-provenance.json').read_bytes()).hexdigest()})
    assert result(tmp_path) == ('PASS_BOOTSTRAP_ONLY' if corrupt is None else 'FAIL')
