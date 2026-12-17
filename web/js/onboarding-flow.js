// Technical projection of server state; question text/definitions come from artifacts through API.
export const hasOptionalAnswers = (model) => model?.readiness?.briefing?.question_schema?.answers_optional === true;

export const resumeOnboardingIndex = (model, onboarding = {}) => {
  const saved = model?.state || {};
  const questions = model?.readiness?.briefing?.questions || [];
  // A committed prepared plan is stronger evidence than a stale questionnaire/consent
  // projection returned during reload. Never send a prepared participant back to step 1.
  if (model?.mandatory_complete && hasAssignedPlan(model) &&
      !(['in_progress', 'not_started'].includes(onboarding.status) && [3 + questions.length, 4 + questions.length].includes(Number(onboarding.current_step)))) return 5 + questions.length;
  if (!saved.consent_accepted_at || saved.consent_version !== model?.readiness?.briefing?.consent_version) {
    return Number(onboarding.current_step || saved.current_step || 0) > 0 ? 1 : 0;
  }
  const optional = hasOptionalAnswers(model);
  const missing = questions.findIndex((_question, index) => {
    const key = `answer_${index + 1}`;
    return optional ? !model.mandatory_complete && !Object.hasOwn(saved.answers_json || {}, key)
      : !String(saved.answers_json?.[key] || '').trim();
  });
  if (missing >= 0) return 2 + missing;
  if (!model?.mandatory_complete) return 2 + questions.length;
  const explanations = 3 + questions.length;
  if (['completed', 'skipped'].includes(onboarding.status)) return explanations + 2;
  return Math.max(explanations, Math.min(explanations + 2, Number(onboarding.current_step || 0)));
};

export const onboardingScopeKey = (userId, model) => [
  userId, model?.readiness?.organization_id, model?.readiness?.assignment_ref,
  model?.readiness?.questionnaire_revision_id, model?.readiness?.assignment_id ?? model?.assignment_id,
].map((value) => encodeURIComponent(String(value ?? ''))).join(':');

export const hasAssignedPlan = (model) => {
  const assignment = model?.assigned_assessment;
  return Boolean(assignment?.assessment_id && assignment.status !== 'awaiting_profile' &&
    Array.isArray(assignment.route) && assignment.route.length && Number(assignment.timing?.time_budget_seconds) > 0 &&
    Number(assignment.timing?.calendar_window_seconds) > 0);
};
