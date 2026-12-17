import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { hasAssignedPlan } from '../../web/js/onboarding-flow.js';
import { waitingPresentation } from '../../web/js/readiness-presentation.js';

const onboarding = fs.readFileSync('web/js/screens/onboarding.js', 'utf8');
const presentation = onboarding.slice(onboarding.indexOf('const processHtml'), onboarding.indexOf('const steps'));

const present = (model) => vm.runInNewContext(`${presentation}\n({ html: processHtml(), step: readinessStep() })`, {
  model, hasAssignedPlan, waitingPresentation, preparationError: null,
  escape: (text) => text, paragraph: (text) => `<p>${text}</p>`,
});

test('W02 shows timing and offers the current Assessment from its pinned plan', () => {
  const timing = { calendar_window_seconds: 172800, time_budget_seconds: 4200 };
  const waiting = {
    readiness: { status: 'ready' }, late_readiness: { status: 'ready_to_prepare' },
    assigned_timing: { status: 'resolved', ...timing },
  };
  const assigned_assessment = {
    assessment_id: 'assessment-a', assignment_id: 91, status: 'planned', timing,
    route: [{ id: 'case-a', version: '1' }, { id: 'case-b', version: '1' }],
  };
  const { html, step } = present({ ...waiting, assigned_assessment });
  assert.match(html, /Завершить оценку нужно в течение 48 ч\./);
  assert.match(step.description, /Ситуаций в плане: 2\. 70 мин на ответы/);
  assert.equal(step.button, 'Перейти к оценке');
  assert.equal(step.action, 'assessment_run');

  const noCurrent = present({ ...waiting, assigned_timing: { status: 'unresolved', ...timing },
    prepared_plan: { cycle_id: 'historical-cycle', plan: { route: assigned_assessment.route, ...timing } } });
  assert.doesNotMatch(noCurrent.html, /Завершить оценку нужно в течение/);
  assert.equal(noCurrent.step.title, 'Оценка пока не назначена');
  assert.equal(noCurrent.step.action, 'refresh');
});
