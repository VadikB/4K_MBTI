import test from 'node:test';
import assert from 'node:assert/strict';
import { waitingPresentation } from '../../web/js/readiness-presentation.js';
import { resumeOnboardingIndex, onboardingScopeKey, hasAssignedPlan } from '../../web/js/onboarding-flow.js';

const model = (answers = {}, extra = {}) => ({
  readiness: { status: 'ready', organization_id: 10, assignment_ref: 'synthetic:a', questionnaire_revision_id: 1,
    briefing: { consent_version: 2, questions: ['Synthetic q1', 'Synthetic q2', 'Synthetic q3'] } },
  state: { consent_version: 2, consent_accepted_at: 'synthetic-accepted', answers_json: answers },
  mandatory_complete: false, ...extra,
});

const serverReady = () => ({ assessment_id: 'synthetic-assessment', assignment_id: 42, status: 'planned',
  route: [{ id: 'synthetic-case', version: '1' }], timing: { time_budget_seconds: 1, calendar_window_seconds: 2 } });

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
    assigned_assessment: serverReady(),
  });
  assert.equal(resumeOnboardingIndex(prepared, { status: 'completed', current_step: 0 }), 8);
});

test('onboarding readiness requires a current Assessment with a pinned route and timing', () => {
  const current = model({}, { assigned_assessment: serverReady() });
  assert.equal(hasAssignedPlan(current), true);
  for (const change of [{ status: 'awaiting_profile' }, { assessment_id: null }, { route: [] }, { timing: {} }]) {
    current.assigned_assessment = { ...serverReady(), ...change };
    assert.equal(hasAssignedPlan(current), false);
  }
  delete current.assigned_assessment;
  current.prepared_plan = { cycle_id: 'historical-cycle', plan: serverReady() };
  assert.equal(hasAssignedPlan(current), false);
});

test('W02 FIX a prepared plan preserves the current explanation on reload', () => {
  const current = model({ answer_1: 'A', answer_2: 'B', answer_3: 'C' }, {
    mandatory_complete: true, late_readiness: { status: 'ready_to_prepare' }, assigned_assessment: serverReady(),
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
