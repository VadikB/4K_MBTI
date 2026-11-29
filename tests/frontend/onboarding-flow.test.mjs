import test from 'node:test';
import assert from 'node:assert/strict';
import { waitingPresentation } from '../../web/js/readiness-presentation.js';
import { resumeOnboardingIndex, onboardingScopeKey, preparationView } from '../../web/js/onboarding-flow.js';

const model = (answers = {}, extra = {}) => ({
  readiness: { status: 'ready', organization_id: 10, assignment_ref: 'synthetic:a', questionnaire_revision_id: 1,
    briefing: { consent_version: 2, questions: ['Synthetic q1', 'Synthetic q2', 'Synthetic q3'] } },
  state: { consent_version: 2, consent_accepted_at: 'synthetic-accepted', answers_json: answers },
  mandatory_complete: false, ...extra,
});

const serverReady = () => ({ cycle_id: 'synthetic-cycle', revision_id: 'synthetic-revision',
  start_readiness: { contract: 'm7_start_readiness/1', cycle_id: 'synthetic-cycle',
    plan_revision_id: 'synthetic-revision', can_start: true, reasons: [] },
  plan: { route: [{}], time_budget_seconds: 1, calendar_window_seconds: 2 } });

test('resume uses actual consent and saved answers rather than legacy skipped/current_step', () => {
  assert.equal(resumeOnboardingIndex(model({}, { state: {} }), { status: 'skipped', current_step: 99 }), 1);
  assert.equal(resumeOnboardingIndex(model()), 2);
  assert.equal(resumeOnboardingIndex(model({ answer_1: 'Saved' })), 3);
  assert.equal(resumeOnboardingIndex(model({ answer_1: 'Saved', answer_2: 'Не знаю' })), 4);
  const all = model({ answer_1: 'A', answer_2: 'B', answer_3: 'C' });
  assert.equal(resumeOnboardingIndex(all, { status: 'skipped', current_step: 99 }), 5);
  all.mandatory_complete = true;
  assert.equal(resumeOnboardingIndex(all), 6);
  assert.equal(resumeOnboardingIndex(all, { current_step: 7 }), 7);
  assert.equal(resumeOnboardingIndex(all, { status: 'completed' }), 8);
});

test('local operation key separates account, tenant, assignment generation and questionnaire revision', () => {
  const original = model();
  const first = onboardingScopeKey(1, original);
  assert.notEqual(first, onboardingScopeKey(2, original));
  for (const [key, value] of [['organization_id', 20], ['assignment_ref', 'synthetic:b'], ['questionnaire_revision_id', 2]]) {
    assert.notEqual(first, onboardingScopeKey(1, { ...original, readiness: { ...original.readiness, [key]: value } }));
  }
  assert.notEqual(first, onboardingScopeKey(1, { ...original, assignment_id: 42 }));
});

test('optional answers retain skipped questions and reopen a confirmed neutral profile', () => {
  const current = model({ answer_1: '', answer_2: 'Синтетический учебный опыт' });
  current.readiness.briefing.question_schema = { variant: 'student', answers_optional: true };
  assert.equal(resumeOnboardingIndex(current), 4);
  current.state.answers_json = {};
  current.mandatory_complete = true;
  assert.equal(resumeOnboardingIndex(current), 6);
  assert.equal(resumeOnboardingIndex(current, { status: 'completed' }), 8);
});

test('prepared plan survives reload even when a stale briefing projection disagrees on consent', () => {
  const prepared = model({}, {
    mandatory_complete: true,
    state: { consent_version: 1, consent_accepted_at: 'synthetic-accepted', answers_json: {} },
    late_readiness: { status: 'ready_to_prepare' },
    prepared_plan: serverReady(),
  });
  assert.equal(resumeOnboardingIndex(prepared, { status: 'completed', current_step: 0 }), 8);
});

test('readiness distinguishes organizational waiting, job status, network and admitted prepared plan', () => {
  const current = model();
  assert.equal(preparationView(current), 'organization');
  current.late_readiness = { status: 'ready_to_prepare' };
  assert.equal(preparationView(current), 'preparing');
  current.preparation_operation = { operation_id: 'synthetic-operation', status: 'failed' };
  assert.equal(preparationView(current), 'failed');
  assert.equal(preparationView(current, { kind: 'network' }), 'network');
  assert.equal(preparationView(current, { kind: 'access' }), 'access');
  assert.equal(preparationView(current, { kind: 'conflict' }), 'conflict');
  assert.equal(preparationView(current, { kind: 'service' }), 'service');
  current.preparation_operation.status = 'completed';
  assert.equal(preparationView(current), 'plan_missing');
  current.prepared_plan = serverReady();
  assert.equal(preparationView(current), 'ready');
  for (const status of ['queued', 'running', 'unknown']) {
    current.preparation_operation.status = status;
    assert.equal(preparationView(current), 'preparing');
  }
});

test('nonempty READY or LIMITED route never substitutes for server admission', () => {
  for (const status of ['READY', 'LIMITED']) {
    const current = model({}, { late_readiness: { status: 'ready_to_prepare' }, prepared_plan: serverReady() });
    current.prepared_plan.plan.status = status;
    assert.equal(preparationView(current), 'ready');
    delete current.prepared_plan.start_readiness;
    assert.equal(preparationView(current), 'plan_blocked');
    current.prepared_plan = serverReady();
    current.prepared_plan.start_readiness.can_start = false;
    assert.equal(preparationView(current), 'plan_blocked');
    current.prepared_plan.start_readiness.can_start = true;
    current.prepared_plan.start_readiness.plan_revision_id = 'stale';
    assert.equal(preparationView(current), 'plan_blocked');
  }
});

test('server admission cannot enable a missing route or time budget', () => {
  for (const mutate of [(p) => { p.route = []; }, (p) => { delete p.time_budget_seconds; }, (p) => { p.calendar_window_seconds = 0; }]) {
    const current = model({}, { late_readiness: { status: 'ready_to_prepare' }, prepared_plan: serverReady() });
    mutate(current.prepared_plan.plan);
    assert.equal(preparationView(current), 'plan_missing');
  }
});


test('W02 FIX a prepared plan preserves the current explanation on reload', () => {
  const current = model({ answer_1: 'A', answer_2: 'B', answer_3: 'C' }, {
    mandatory_complete: true, late_readiness: { status: 'ready_to_prepare' }, prepared_plan: serverReady(),
  });
  for (const current_step of [6, 7]) {
    assert.equal(resumeOnboardingIndex(current, { status: 'in_progress', current_step }), current_step);
  }
  assert.equal(resumeOnboardingIndex(current, { status: 'completed', current_step: 8 }), 8);
});

test('ADD01 early assignment sources uses participant copy without changing server distinctions', () => {
  const readiness = { status: 'waiting_for_organization', reason: 'assignment_sources' };
  const copy = waitingPresentation(readiness);
  assert.equal(copy.title, 'Нужны сведения организации');
  assert.equal(copy.description, 'Организация ещё завершает настройку вашей оценки. Когда сведения будут готовы, здесь появится следующий шаг.');
  assert.equal(copy.detail, 'Время выполнения ещё не идёт.');
  assert.equal(readiness.reason, 'assignment_sources');
  for (const [status, title] of [['waiting_for_assignment', 'Оценка пока не назначена'], ['access_expired', 'Срок доступа к оценке закончился'], ['network', 'Не удалось проверить готовность']]) {
    assert.equal(waitingPresentation({ ...readiness, status }).title, title);
  }
});
