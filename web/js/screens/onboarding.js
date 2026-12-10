import { preparationHtml, renderPreparation } from '../preparation-status.js';
import { state, persistAssessmentContext, setCurrentScreen } from '../state.js';
import { stepBadgeLabel, onboardingTitle, onboardingDescription, featureList,
  onboardingVisual, onboardingNext, onboardingSkip, onboardingStepBackButton, onboardingPanel } from '../dom.js';
import { hideAllPanels, syncUrlState, openAcquaintanceWaiting } from '../router.js';
import { readApiResponse, createOperationId, fetchWithDeadline as fetch } from '../api.js';
import { prepareProductCycle, waitForProductCyclePreparation } from '../product-cycle-preparation.js';
import { hasPendingPreparedStart, readPendingPreparedStart } from '../product-cycle-start.js';
import { participantReportAudience, preparationFailureMessage, readinessPresentation, readinessIcon } from '../readiness-presentation.js';
import { acquaintanceErrorMessage } from '../acquaintance-errors.js';
import { hasOptionalAnswers, resumeOnboardingIndex, onboardingScopeKey, preparationView } from '../onboarding-flow.js';
import { openParticipantReplies } from '../components/participant-appeals.js';

const repliesLink = onboardingPanel?.querySelector('#onboarding-appeals');

let model = null;
let answers = {};
let savedAnswers = {};
let scopeKey = '';
let acquaintanceRequest = 0;
let reviewMode = false;
let busy = false;
let loadFailed = false;
let loading = false;
let errorMessage = '';
let notice = '';
let preparationError = null;
let startReadbackAdmitted = false;
let preparationTask = null;
let generation = 0;
let dialogState = null;
let dialogReturnFocus = null;
const issueDrafts = new Map();
let localOperation = null;
let progressTail = Promise.resolve();
const operationKeys = new Set();
const draftKeys = new Set();
const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[char]));
const questions = () => model?.readiness?.briefing?.questions || [];
const optionalAnswers = () => hasOptionalAnswers(model);
const questionButton = (key) => optionalAnswers() && !String(answers[key] || '').trim() ? 'Пропустить' : 'Отправить';
const summaryIndex = () => 2 + questions().length;
const explanationIndex = () => summaryIndex() + 1;
const readinessIndex = () => explanationIndex() + 2;
const operationKey = () => 'agent4k.onboardingOperation:' + scopeKey + ':' + (model?.late_readiness?.personalized_profile_id || '');
const draftKey = () => 'agent4k.onboardingDraft:' + scopeKey;
const readDraft = () => {
  if (!scopeKey) return {};
  const key = draftKey(); draftKeys.add(key);
  try { return JSON.parse(window.sessionStorage.getItem(key) || '{}') || {}; } catch { return {}; }
};
const writeDraft = () => {
  if (!scopeKey) return;
  const key = draftKey(); draftKeys.add(key);
  const dirty = Object.fromEntries(Object.entries(answers).filter(([name, value]) => value !== savedAnswers[name]));
  try {
    if (Object.keys(dirty).length) window.sessionStorage.setItem(key, JSON.stringify(dirty));
    else window.sessionStorage.removeItem(key);
  } catch { /* The in-memory draft remains available until navigation. */ }
};
const storeOperation = (operation) => {
  if (operation.preparation?.reference === localOperation?.preparation?.reference &&
      Date.parse(operation.preparation?.read_at) < Date.parse(localOperation?.preparation?.read_at)) return;
  localOperation = { operation_id: operation.operation_id, status: operation.status,
    retry_allowed: operation.retry_allowed === true,
    ...(operation.error ? { error: operation.error } : {}),
    ...(operation.preparation ? { preparation: operation.preparation } : operation.operation_id === localOperation?.operation_id && localOperation?.preparation ? { preparation: localOperation.preparation } : {}) };
  model.preparation_operation = localOperation;
  const key = operationKey();
  operationKeys.add(key);
  try { window.sessionStorage.setItem(key, JSON.stringify(localOperation)); } catch { /* Server recovery remains authoritative. */ }
};
const paragraph = (text) => '<p>' + escape(text) + '</p>';
const resizeAnswer = (input) => {
  input.style.height = '48px';
  input.style.height = Math.min(120, Math.max(48, input.scrollHeight)) + 'px';
  input.style.overflowY = input.scrollHeight > 120 ? 'auto' : 'hidden';
};
const hasDesktopKeyboard = () => window.matchMedia('(hover: hover) and (pointer: fine)').matches;
// W02 labels apply only to its exact schema; legacy briefing keeps its question labels.
const answerLabels = () => {
  const schema = model?.readiness?.briefing?.question_schema;
  const keys = ['work_situations', 'decision_situations', 'constraints_interactions'];
  const canonical = schema?.variant === 'corporate' && schema.version === '1.0' && schema.questions?.length === 3 &&
    schema.questions.every((item, index) => item.key === keys[index] && item.text === questions()[index]);
  return canonical ? ['Задачи и рабочие ситуации', 'Решения в вашей роли', 'Ограничения и взаимодействия'] : questions();
};
const fieldsHtml = () => {
  const fields = model?.readiness?.briefing?.provided_participant_fields || [];
  const known = fields.some((item) => item.key === 'full_name');
  const student = optionalAnswers();
  const keys = ['full_name', 'organization', ...(student ? [] : ['position']), 'role'];
  const rows = known ? keys.map((key) => key === 'organization'
    ? { label: student ? 'Учебное заведение' : 'Организация', value: model?.readiness?.organization_name }
    : fields.find((item) => item.key === key) || { label: key === 'position' ? 'Должность' : 'Роль в оценке' }) : fields;
  return '<dl class="onboarding-data">' + rows.map((item) =>
    '<div><dt>' + escape(item.label) + '</dt><dd>' + escape(item.value || 'Не указано') + '</dd></div>').join('') + '</dl>' +
    (student ? paragraph('Если хотите, далее можно уточнить сведения об учёбе и опыте. Ответы помогут подготовить ситуации.')
      : paragraph('Роль назначена в программе оценки. Она описывает тип деятельности и может отличаться от названия должности.') +
        paragraph('Далее вы расскажете о своей работе. Эти ответы нужны для подготовки ситуаций и сами по себе не определяют уровень компетенций.')) +
    '<div class="onboarding-consent">' + paragraph(model?.readiness?.briefing?.consent_text || 'Текст согласия недоступен.') + '</div>';
};
const summaryHtml = () => answerLabels().map((label, index) =>
  '<div class="onboarding-summary-item"><span class="onboarding-summary-label">' + escape(label) + '</span>' +
  '<div class="onboarding-summary-answer">' + escape(answers[`answer_${index + 1}`] || (optionalAnswers() ? 'Пропущено' : '')) + '</div></div>').join('') +
  '<p class="onboarding-summary-note">' + escape(model?.mandatory_complete ? 'Сведения подтверждены. Здесь сохранены ваши ответы.' :
    'После подтверждения эти сведения будут использованы для подготовки вашей оценки.') + '</p>';

// Approved W02 presentation copy; this does not change the assigned methodology or assessment rules.
const competencyCopy = {
  'коммуникация': ['Понимать и быть понятым', 'Понятно передавать смысл, слушать и прояснять, управлять взаимодействием.'],
  'командная работа': ['Работать на общий результат', 'Договариваться о ролях и ответственности, согласовывать действия и использовать вклад участников.'],
  'креативность': ['Находить и развивать решения', 'Замечать возможности, создавать и объединять решения, проверять и развивать их.'],
  'критическое мышление': ['Обосновывать выводы', 'Проверять информацию и основания, рассматривать альтернативы и учитывать ограничения.'],
};
const competenciesHtml = () => {
  const items = model?.competency_explanation?.items || [];
  if (!items.length) return paragraph('Описание назначенной модели появится после завершения настройки источников организацией.');
  return '<div class="onboarding-knowledge">' + items.map((item, index) => {
    const copy = competencyCopy[String(item.name).toLowerCase()];
    return '<article><div class="onboarding-competency-label">' + String(index + 1).padStart(2, '0') + ' / ' + escape(item.name) +
      '</div><h3>' + escape(copy?.[0] || item.name) + '</h3>' + paragraph(copy?.[1] || item.definition) + '</article>';
  }).join('') + '</div>' + paragraph('Оценка покажет, как эти компетенции проявляются в предложенных ситуациях. Один ответ не определяет общую картину.');
};

const timing = () => {
  const preparedPlanSnapshot = model?.prepared_plan;
  const preparedPlan = preparedPlanSnapshot?.plan || preparedPlanSnapshot;
  const assignedTiming = model?.assigned_timing?.status === 'resolved' ? model.assigned_timing : null;
  return preparedPlan || assignedTiming;
};
const processHtml = () => {
  const effective = timing();
  const hours = Number(effective?.calendar_window_seconds || 0) / 3600;
  const returnPolicy = model?.prepared_plan?.plan?.return_policy_snapshot ||
    model?.prepared_plan?.return_policy_snapshot || effective?.return_policy_snapshot;
  let returnCopy = '';
  if (returnPolicy?.resume_mode === 'same_assessment_situation') {
    returnCopy = '\n\nПосле перерыва вы продолжите ту же незавершённую ситуацию. Чтобы вернуться к работе, нажмите „Продолжить“.';
  } else if (returnPolicy?.resume_mode === 'replace_assessment_situation') {
    returnCopy = '\n\nПосле перерыва незавершённая ситуация будет заменена по правилам этой оценки. Завершённые ситуации повторять не потребуется.';
  } else if (returnPolicy) {
    returnCopy = '\n\nПорядок возврата определяется сохранёнными правилами этой оценки и будет показан при продолжении.';
  }
  const actions = [
    'Прочитайте ситуацию и опишите, как будете действовать. Поясните своё решение.',
    'В некоторых ситуациях есть виртуальный собеседник. Если не хватает информации, можно задать ему вопрос.',
    'После завершения ситуации переходите к следующей. Между завершёнными ситуациями можно сделать перерыв.',
    'После оценки вы получите личный отчёт: результаты, объяснения и ограничения выводов.',
  ];
  return '<ol class="onboarding-process">' + actions.map((text) => '<li>' + escape(text) + '</li>').join('') + '</ol>' +
    '<p class="onboarding-summary-note">Перед началом вы увидите число ситуаций и доступное время на выполнение. Сейчас время оценки ещё не идёт.</p>' +
    paragraph('Во время перерыва между завершёнными ситуациями время выполнения не расходуется, а общий срок завершения продолжает идти. ' +
      (returnCopy ? returnCopy.trim() : 'Порядок возврата к незавершённой ситуации определяется правилами назначенной оценки.')) +
    (hours > 0 ? paragraph(`Завершить оценку нужно в течение ${hours} ч. после её начала.`) : '');
};
let passiveDashboardEntry = false;
let dashboardEntryCycleId = null;

const readinessStep = () => {
  if (model?.assignment_execution && model?.late_readiness?.status === 'ready_to_prepare') {
    return { status: 'ready', title: 'Оценка готова к началу', body: paragraph('Ваш профиль сохранён. Можно перейти к ситуациям.'),
      button: 'Перейти к оценке', action: 'specialist_start' };
  }
  const hasObservation = Boolean(model?.preparation_operation?.preparation);
  let status = preparationView(model, hasObservation && ['read', 'network', 'service'].includes(preparationError?.kind) ? null : preparationError);
  if (dashboardEntryCycleId && model?.prepared_plan?.cycle_id !== dashboardEntryCycleId && status === 'ready') status = 'conflict';
  const step = readinessPresentation(status, {
    retryAllowed: model?.preparation_operation?.retry_allowed === true,
    noAvailableSituations: model?.preparation_operation?.error?.code === 'ASSESSMENT_NO_AVAILABLE_SITUATIONS',
    pendingStart: hasPendingPreparedStart(model?.prepared_plan?.cycle_id), readbackAdmitted: startReadbackAdmitted,
  });
  if (status === 'preparing' && model?.preparation_operation?.operation_id) step.button = 'Проверить состояние';
  const failureMessage = status === 'failed' ? preparationFailureMessage(model.preparation_operation?.error) : '';
  let body = step.detail ? paragraph(step.detail) : '';
  if (status === 'ready' && !hasPendingPreparedStart(model?.prepared_plan?.cycle_id)) {
    const plan = model.prepared_plan.plan;
    const caseCount = plan.route.length;
    const caseLabel = { one: 'ситуация в плане', few: 'ситуации в плане', many: 'ситуаций в плане' };
    const caseCountForm = new Intl.PluralRules('ru-RU').select(caseCount);
    body = '<div class="onboarding-metrics"><div><strong>' +
      caseCount + '</strong><span>' + caseLabel[caseCountForm] + '</span></div><div><strong>' +
      Math.ceil(plan.time_budget_seconds / 60) + ' мин</strong><span>на ответы</span></div></div>' +
      paragraph('Первая ситуация готова к открытию.') +
      '<p class="onboarding-deadline">Завершить оценку нужно в течение ' +
      plan.calendar_window_seconds / 3600 + ' ч. после её начала. Время на ответы начнётся после нажатия «Приступить к оценке».</p>' +
      (plan.participant_notice ? paragraph(plan.participant_notice) : '');
    if (model.assessment_name) body = '<p class="onboarding-assessment-name">' + escape(model.assessment_name) + '</p>' + body;
  } else {
    if (status === 'failed' && !hasObservation) {
      body = '<p class="onboarding-failure-reason">' + escape(failureMessage || 'Не удалось подготовить оценку.') + '</p>' + body;
    }
    if (model?.preparation_operation?.preparation) body += preparationHtml(model.preparation_operation.preparation);
    else if (status === 'preparing') body += '<p class="onboarding-live" role="status"><span class="onboarding-spinner" aria-hidden="true"></span>' +
      'Подготовка выполняется</p>';
    if (step.timeNotice) body += '<p class="onboarding-time-notice">Время выполнения ещё не идёт.</p>';
  }
  return { ...step, body, status, failureMessage };
};

const steps = () => {
  const briefing = model?.readiness?.briefing || {};
  return [
    { title: 'Рады знакомству!',
      description: (briefing.organizer || model?.readiness?.organization_name || 'Ваша организация') + ' приглашает вас пройти оценку универсальных компетенций 4К.',
      body: '<strong>Зачем проводится оценка</strong>' + paragraph(briefing.purpose) +
        '<strong>Как будут использоваться результаты</strong>' + paragraph(briefing.results_usage) +
        '<strong>Кто увидит результат</strong>' + paragraph(participantReportAudience) +
        paragraph('Сначала проверим сведения о вас, затем расскажем об оценке. Время выполнения ещё не идёт.'), button: 'Начать знакомство' },
    { title: 'Проверьте ваши сведения', description: 'Эти сведения помогут подготовить подходящие для вас ситуации.',
      body: fieldsHtml(), action: 'consent', button: 'Подтвердить' },
    ...questions().map((question, index) => ({ title: question, questionNumber: `ВОПРОС ${index + 1} ИЗ ${questions().length}`,
      description: optionalAnswers() ? 'Ответьте своими словами или пропустите вопрос.' :
        (index === 0 ? 'Расскажите немного о своей работе. ' : '') + 'Ответьте своими словами. Если точного ответа нет, можно написать «Не знаю».',
      answerKey: `answer_${index + 1}`, optional: optionalAnswers(), body: '', button: questionButton(`answer_${index + 1}`) })),
    { title: 'Всё верно?', description: 'Проверьте ответы перед подготовкой ситуаций. До подтверждения вы можете их уточнить.',
      body: summaryHtml(), action: 'confirm', button: model?.mandatory_complete ? 'К объяснению 4К' : 'Подтвердить' },
    { title: 'Что такое 4К', description: 'Четыре компетенции помогают разбираться в задачах, взаимодействовать с людьми и находить решения.',
      body: competenciesHtml(), button: 'Как проходит оценка' },
    { title: 'Как будет проходить оценка', description: '', body: processHtml(), action: 'process', button: 'Завершить знакомство' },
    readinessStep(),
  ];
};

const identity = () => String(state.pendingUser?.id || '');
const isCurrent = (owner, epoch, run) => identity() === owner && state.identityEpoch === epoch && generation === run;
const api = async (suffix, options = {}) => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const result = await readApiResponse(await fetch('/users/' + encodeURIComponent(owner) + suffix,
    { credentials: 'same-origin', ...options, headers: { 'Content-Type': 'application/json', ...options.headers } },
  ), 'Не удалось сохранить или загрузить состояние. Ваш текст оставлен для повтора.');
  if (!isCurrent(owner, epoch, run)) throw Object.assign(new Error('Сессия изменилась.'), { name: 'PreparationWaitStopped' });
  return result;
};

const loadAcquaintance = async () => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const requestNo = ++acquaintanceRequest;
  const next = await api('/acquaintance');
  if (!isCurrent(owner, epoch, run) || requestNo !== acquaintanceRequest) {
    throw Object.assign(new Error('Состояние знакомства изменилось.'), { name: 'PreparationWaitStopped' });
  }
  const nextScope = onboardingScopeKey(owner, next);
  const dirty = nextScope === scopeKey && !next.mandatory_complete
    ? Object.fromEntries(Object.entries(answers).filter(([key, value]) => value !== savedAnswers[key])) : {};
  scopeKey = nextScope;
  model = next;
  savedAnswers = { ...(next.state?.answers_json || {}) };
  if (next.mandatory_complete) {
    const key = draftKey();
    draftKeys.add(key);
    try { window.sessionStorage.removeItem(key); } catch { /* Confirmed server state remains authoritative. */ }
    answers = { ...savedAnswers };
  } else {
    answers = { ...savedAnswers, ...readDraft(), ...dirty };
  }
  loadFailed = false;
  if (next.preparation_operation) localOperation = next.preparation_operation;
  else {
    try { localOperation = JSON.parse(window.sessionStorage.getItem(operationKey()) || 'null'); }
    catch { localOperation = null; }
    if (localOperation?.operation_id) model.preparation_operation = localOperation;
  }
  return next;
};
const saveProgress = (status, index = state.onboardingIndex) => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const task = progressTail.catch(() => {}).then(async () => {
    if (!isCurrent(owner, epoch, run)) throw Object.assign(new Error('Сессия изменилась.'), { name: 'PreparationWaitStopped' });
    const result = await api('/onboarding', { method: 'PUT', body: JSON.stringify({ status, current_step: index }) });
    if (model) model.onboarding = result;
  });
  progressTail = task;
  return task;
};
const persistProgress = () => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  void saveProgress('in_progress').catch(() => {
    if (!isCurrent(owner, epoch, run)) return;
    notice = 'Ответ сохранён. Не удалось обновить отметку шага; при возвращении этап определяется по сохранённым ответам.';
    showMessages();
  });
};
const showMessages = () => {
  const error = document.getElementById('onboarding-error');
  const status = document.getElementById('onboarding-notice');
  error.textContent = errorMessage; error.hidden = !errorMessage;
  status.textContent = notice; status.hidden = !notice;
};
const captureInput = () => {
  const key = steps()[state.onboardingIndex]?.answerKey;
  const input = onboardingPanel.querySelector('.onboarding-answer');
  if (key && input) answers[key] = input.value;
};
const transcript = (step, userText, user = false) => '<section class="onboarding-message onboarding-message--' +
  (user ? 'user' : 'assistant') + '"><div class="onboarding-author">' + (user ? 'Вы' : '4К Ассистент') +
  '</div><div class="onboarding-bubble">' + (user ? escape(userText) : (step.questionNumber ? '<p class="onboarding-question-number">' + escape(step.questionNumber) + '</p>' : '') + '<h3>' + escape(step.title) +
    '</h3><p' + (step.answerKey ? ' class="onboarding-question-hint"' : '') + '>' + escape(step.description) + '</p>' + (step.body || '')) + '</div></section>';

const matchesIssueReceipt = (receipt, command) => Boolean(receipt?.id && receipt.status &&
  receipt.operation_id === command.operation_id && receipt.assignment_id === command.assignment_id &&
  receipt.questionnaire_revision_id === command.questionnaire_revision_id);

const closeDialog = () => {
  const dialog = document.getElementById('onboarding-dialog');
  dialog.close(); dialogState = null;
  dialogReturnFocus?.focus({ preventScroll: true }); dialogReturnFocus = null;
};
const openDialog = (kind, trigger) => {
  if (busy || reviewMode || (kind === 'answers' && model?.mandatory_complete)) return;
  const owner = identity(), epoch = state.identityEpoch, run = generation, scope = scopeKey;
  const current = () => isCurrent(owner, epoch, run) && scopeKey === scope && state.currentScreen === 'onboarding';
  const dialog = document.getElementById('onboarding-dialog');
  dialogReturnFocus = trigger;
  dialogState = { kind, pending: false };
  const isAnswers = kind === 'answers';
  const issueFields = ['ФИО', optionalAnswers() ? 'Учебное заведение' : 'Организация', ...(optionalAnswers() ? [] : ['Должность']), 'Роль'];
  const issueContext = {
    assignment_id: model?.readiness?.assignment_id ?? model?.assignment_id ?? null,
    questionnaire_revision_id: model?.readiness?.questionnaire_revision_id ?? null,
  };
  dialog.innerHTML = '<form><button type="button" class="onboarding-dialog-close" aria-label="Закрыть">×</button>' +
    '<h2 id="onboarding-dialog-title">' + (isAnswers ? 'Ваши ответы' : 'Сообщить о неточности') + '</h2>' +
    (isAnswers ? answerLabels().map((label, index) => '<label for="onboarding-edit-' + index + '">' + escape(label) +
      '</label><textarea id="onboarding-edit-' + index + '" name="answer_' + (index + 1) + '" rows="3" maxlength="4000"></textarea>').join('') :
      '<p>Укажите, какие сведения нужно проверить. Сообщение не изменяет ваши данные и назначенную роль.</p>' +
      '<label for="onboarding-issue-field">Какие сведения нужно проверить?</label><select id="onboarding-issue-field">' +
      issueFields.map((field) => '<option>' + field + '</option>').join('') + '</select>' +
      '<label for="onboarding-issue-text">Что нужно уточнить?</label><textarea id="onboarding-issue-text" rows="4" placeholder="Опишите неточность и, если знаете, укажите верные сведения."></textarea>') +
    '<p class="onboarding-error" role="alert" tabindex="-1" hidden></p><p role="status" hidden></p>' +
    '<div class="onboarding-actions"><button type="submit" class="primary-button">' + (isAnswers ? 'Сохранить' : 'Отправить') +
    '</button><button type="button" class="ghost-button" data-cancel>Отмена</button></div></form>';
  dialog.classList.toggle('onboarding-issue-dialog', !isAnswers);
  const inputs = [...dialog.querySelectorAll('textarea')];
  const field = dialog.querySelector('select');
  const issueKey = 'agent4k.onboardingIssueDraft:' + scope;
  draftKeys.add(issueKey);
  let issueDraft = issueDrafts.get(scope);
  if (!issueDraft) {
    try { issueDraft = JSON.parse(window.sessionStorage.getItem(issueKey) || 'null'); } catch { /* Memory fallback. */ }
  }
  if (field) field.value = issueFields.includes(issueDraft?.field) ? issueDraft.field : 'ФИО';
  const saveIssueDraft = () => {
    const prior = issueDrafts.get(scope) || issueDraft;
    const draft = { field: field.value, text: inputs[0].value,
      command: prior?.field === field.value && prior?.text === inputs[0].value ? prior.command : null };
    issueDrafts.set(scope, draft);
    try { window.sessionStorage.setItem(issueKey, JSON.stringify(draft)); } catch { /* Memory fallback. */ }
  };
  field?.addEventListener('change', saveIssueDraft);
  for (const input of inputs) {
    input.value = isAnswers ? answers[input.name] || '' : issueDraft?.text || '';
    if (!isAnswers) input.addEventListener('input', saveIssueDraft);
  }
  dialog.querySelector('[data-cancel]').addEventListener('click', closeDialog);
  dialog.querySelector('.onboarding-dialog-close').addEventListener('click', closeDialog);
  const cancel = (event) => { event.preventDefault(); if (!dialogState?.pending) closeDialog(); };
  dialog.oncancel = cancel;
  dialog.querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!dialogState || dialogState.pending || !current()) return;
    const errorNode = dialog.querySelector('[role="alert"]');
    const empty = inputs.find((input) => !input.value.trim());
    errorNode.hidden = true;
    if (empty && !(isAnswers && optionalAnswers())) { errorNode.textContent = isAnswers ? 'Заполните ответ. Можно написать «Не знаю».' : 'Опишите неточность.'; errorNode.hidden = false; empty.focus(); return; }
    const message = isAnswers ? '' : 'Поле: ' + field.value + '\n' + inputs[0].value;
    const showIssueReceipt = () => {
      issueDrafts.delete(scope);
      try { window.sessionStorage.removeItem(issueKey); } catch { /* Memory cleared. */ }
      inputs[0].closest('form').querySelectorAll('label, textarea, select').forEach((node) => { node.hidden = true; });
      dialog.querySelector('[type="submit"]').hidden = true;
      const status = dialog.querySelector('[role="status"]'); status.hidden = false;
      status.textContent = 'Сообщение сохранено в вашей организации. Можно продолжить знакомство. Роль и сведения автоматически не изменились.';
      dialog.querySelector('[data-cancel]').textContent = 'Продолжить знакомство';
      dialog.querySelector('[data-cancel]').focus();
    };
    if (!isAnswers && [...message].length > 2000) {
      errorNode.textContent = 'Сообщение вместе с выбранным полем должно содержать не более 2000 символов. Сейчас: ' + [...message].length + '. Сократите текст — он не был обрезан.';
      errorNode.hidden = false; errorNode.focus(); return;
    }
    dialogState.pending = true;
    dialog.querySelectorAll('button, textarea, select').forEach((node) => { node.disabled = true; });
    try {
      if (isAnswers) {
        const updated = Object.fromEntries(inputs.map((input) => [input.name, input.value]));
        const result = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify({ answers: updated, confirm: false }) });
        if (!current()) return;
        if (!result?.answers_json || Object.entries(updated).some(([key, value]) => result.answers_json[key] !== value)) {
          throw new Error('Сохранение ответов не подтверждено. Ваш текст оставлен для повтора.');
        }
        model.state = result; savedAnswers = { ...result.answers_json }; answers = { ...savedAnswers }; writeDraft();
        closeDialog(); renderOnboarding(); document.getElementById('onboarding-edit-answers')?.focus();
      } else {
        const prior = issueDrafts.get(scope) || issueDraft;
        const command = prior?.command?.message === message ? prior.command
          : { message, operation_id: createOperationId(), ...issueContext };
        const draft = { field: field.value, text: inputs[0].value, command };
        issueDrafts.set(scope, draft);
        try { window.sessionStorage.setItem(issueKey, JSON.stringify(draft)); } catch { /* Memory fallback. */ }
        const receipt = await api('/acquaintance/issues', { method: 'POST', body: JSON.stringify(command) });
        if (!current()) return;
        if (!matchesIssueReceipt(receipt, command)) throw new Error('Сохранение сообщения не подтверждено. Ваш текст оставлен для повтора.');
        showIssueReceipt();
      }
    } catch (error) {
      if (!isAnswers && current()) {
        try {
          const command = issueDrafts.get(scope)?.command;
          if (command) {
            const query = new URLSearchParams();
            for (const key of ['assignment_id', 'questionnaire_revision_id']) {
              if (command[key] != null) query.set(key, command[key]);
            }
            const readback = await api('/acquaintance/issues/operations/' + encodeURIComponent(command.operation_id) + '?' + query);
            if (current() && matchesIssueReceipt(readback, command)) {
              showIssueReceipt(); return;
            }
          }
        } catch { /* The draft stays available for a later retry. */ }
      }
      if (current()) { errorNode.textContent = acquaintanceErrorMessage(error); errorNode.hidden = false; errorNode.focus(); }
    } finally {
      if (current() && dialogState) { dialogState.pending = false; dialog.querySelectorAll('button, textarea, select').forEach((node) => { node.disabled = false; }); }
    }
  });
  dialog.showModal(); (field || inputs[0])?.focus();
};

export const renderOnboarding = ({ focus = false } = {}) => {
  const all = steps();
  state.onboardingIndex = Math.max(0, Math.min(state.onboardingIndex || 0, all.length - 1));
  const index = state.onboardingIndex;
  const step = loading ? { title: 'Загружаем знакомство', description: 'Проверяем назначение и сохранённый этап.', button: 'Загрузка…', body: '' }
    : loadFailed ? { title: 'Не удалось загрузить знакомство', description: 'Сейчас не удалось получить сохранённое состояние. Попробуйте ещё раз.', action: 'reload', button: 'Повторить', body: paragraph('Повторная проверка не стирает ранее сохранённые ответы.') }
      : reviewMode ? { title: 'Знакомство завершено', description: 'Вы можете прочитать сохранённые сообщения и ответы.', button: 'Вернуться к готовности оценки', body: '' } : all[index];
  const standalone = loading || loadFailed || (!reviewMode && index === readinessIndex());
  onboardingPanel.classList.toggle('onboarding-standalone', standalone);
  onboardingPanel.querySelector('.onboarding-bubble').classList.toggle('assessment-state-card', standalone && !loading && !loadFailed);
  onboardingPanel.dataset.readiness = standalone ? step.status || (loading ? 'loading' : 'load-error') : '';
  onboardingPanel.dataset.step = String(index < 2 ? 1 : index <= summaryIndex() ? 2 : 3);
  stepBadgeLabel.textContent = standalone ? 'Оценка' : reviewMode ? 'История знакомства' : 'Знакомство';
  onboardingStepBackButton.hidden = loading || loadFailed || reviewMode || index === 0;
  onboardingStepBackButton.disabled = busy;
  onboardingTitle.textContent = step.title;
  onboardingDescription.textContent = step.description;
  onboardingDescription.hidden = !step.description;
  const statusIcon = document.getElementById('onboarding-status-icon');
  statusIcon.hidden = !standalone || ['preparing', 'failed'].includes(step.status);
  statusIcon.innerHTML = standalone ? readinessIcon(step.status || (loading ? 'loading' : 'load-error')) : '';
  statusIcon.classList.toggle('is-error', ['failed', 'service', 'network', 'load-error'].includes(step.status || (loadFailed ? 'load-error' : '')));
  onboardingDescription.classList.toggle('onboarding-question-hint', Boolean(step.answerKey));
  const number = document.getElementById('onboarding-question-number');
  number.textContent = step.questionNumber || ''; number.hidden = !step.questionNumber;
  onboardingVisual.replaceChildren();
  const bubble = onboardingPanel.querySelector('.onboarding-copy > .onboarding-bubble');
  bubble.querySelector(':scope > .onboarding-diagnostics')?.remove();
  const preparationOpen = featureList.querySelector('[data-preparation-status] details')?.open;
  const previousReference = featureList.querySelector('[data-preparation-status]')?.dataset.preparationReferenceId;
  const readinessActions = document.getElementById('onboarding-actions');
  // Preserve the existing action nodes before replacing the readiness body.
  if (featureList.contains(readinessActions)) bubble.append(readinessActions);
  featureList.innerHTML = step.body || '';
  if (!loading && !loadFailed && !reviewMode && index === readinessIndex() && step.status !== 'ready') {
    renderPreparation(featureList, model?.preparation_operation?.preparation, { failureMessage: step.failureMessage, readError: Boolean(preparationError && ['read', 'network', 'service'].includes(preparationError.kind)) });
    const preparationRoot = featureList.querySelector('[data-preparation-status]');
    if (preparationRoot) {
      preparationRoot.querySelector('details').open = Boolean(preparationOpen && previousReference === preparationRoot.dataset.preparationReferenceId);
      const timeNotice = featureList.querySelector('.onboarding-time-notice');
      if (timeNotice) preparationRoot.querySelector('[data-preparation-time]').append(timeNotice);
      preparationRoot.querySelector('[data-preparation-actions]').append(readinessActions);
    }
  }
  const diagnostics = featureList.querySelector('.onboarding-diagnostics');
  diagnostics?.remove();
  const input = onboardingPanel.querySelector('.onboarding-answer');
  input.value = step.answerKey ? answers[step.answerKey] || '' : '';
  input.disabled = !step.answerKey || busy || reviewMode || Boolean(model?.mandatory_complete);
  input.placeholder = input.disabled ? 'Сейчас выберите действие под сообщением' : 'Напишите ответ…';
  input.setAttribute('aria-label', step.answerKey ? step.title : 'Ваш ответ');
  // A transport failure does not make a correct answer invalid.
  input.setAttribute('aria-invalid', 'false');
  const actions = document.getElementById('onboarding-actions');
  const composer = document.querySelector('.onboarding-composer-inner');
  (step.answerKey ? composer : actions).prepend(onboardingNext);
  composer.querySelector('.onboarding-send-placeholder').hidden = Boolean(step.answerKey);
  if (step.answerKey) onboardingNext.setAttribute('aria-label', step.button);
  else onboardingNext.removeAttribute('aria-label');
  onboardingNext.classList.toggle('onboarding-send', Boolean(step.answerKey));
  if (step.answerKey) composer.append(onboardingNext);
  window.requestAnimationFrame(() => resizeAnswer(input));
  const copy = onboardingPanel.querySelector('.onboarding-copy');
  const readinessActionSlot = featureList.querySelector('[data-preparation-actions]');
  (standalone && readinessActionSlot ? readinessActionSlot : standalone ? bubble : copy).append(actions);
  if (standalone && diagnostics) bubble.append(diagnostics);
  const tail = document.getElementById('onboarding-status-tail');
  tail.replaceChildren(); tail.hidden = true;
  actions.querySelectorAll('[data-secondary]').forEach((node) => node.remove());
  if (!loading && !loadFailed && !reviewMode) {
    const secondary = (id, label, kind) => {
      const button = document.createElement('button'); button.type = 'button'; button.id = id;
      button.className = ['issue', 'history'].includes(kind) ? 'onboarding-text-action' : 'ghost-button'; button.dataset.secondary = ''; button.textContent = label; button.disabled = busy;
      button.addEventListener('click', async () => {
        if (kind === 'refresh') { await advance({ action: 'refresh' }); return; }
        if (kind === 'history') { await openOnboarding({ reviewMode: true, readOnlyEntry: passiveDashboardEntry, expectedCycleId: dashboardEntryCycleId }); return; }
        if (kind === 'logout') { const { logoutAndReturnToStart } = await import('../session.js'); await logoutAndReturnToStart(button); return; }
        openDialog(kind, button);
      });
      (kind === 'history' ? tail : actions).append(button);
      if (kind === 'history') tail.hidden = false;
    };
    if (standalone) {
      if (step.action === 'retry') secondary('onboarding-check-state', 'Проверить состояние', 'refresh');
      if (model?.mandatory_complete) secondary('onboarding-view-history', 'Посмотреть знакомство', 'history');
      if (step.status === 'access') secondary('onboarding-logout', 'Выйти', 'logout');
    }
    if (step.action === 'confirm' && !model?.mandatory_complete) secondary('onboarding-edit-answers', 'Изменить мои ответы', 'answers');
    if (step.action === 'consent' || step.action === 'confirm') secondary('onboarding-report-issue', 'Сообщить о неточности', 'issue');
  }
  document.getElementById('onboarding-messages').innerHTML = standalone ? '' : all.slice(0, reviewMode ? readinessIndex() : index).map((prior, priorIndex) => {
    const historical = priorIndex === summaryIndex() ? { ...prior, body: summaryHtml() } : prior;
    let html = transcript(historical);
    if (prior.answerKey && answers[prior.answerKey]) html += transcript(null, answers[prior.answerKey], true);
    else if (priorIndex === 0) html += transcript(null, 'Начать знакомство', true);
    else if (prior.action === 'consent' && model?.state?.consent_accepted_at) html += transcript(null, 'Подтвердить', true);
    else if (prior.action === 'confirm' && model?.mandatory_complete) html += transcript(null, 'Подтвердить', true);
    return html;
  }).join('');
  onboardingNext.textContent = busy ? 'Подождите…' : reviewMode ? 'Вернуться к готовности оценки'
    : step.button || 'Далее';
  onboardingNext.disabled = loading || busy || (!loadFailed && step.action === 'consent' && !model?.readiness?.briefing?.consent_text);
  onboardingSkip.hidden = true;
  onboardingNext.classList.toggle('primary-button', !standalone || ['start', 'retry'].includes(step.action));
  onboardingNext.classList.toggle('ghost-button', standalone && !['start', 'retry'].includes(step.action));
  onboardingSkip.disabled = true;
  document.getElementById('onboarding-home').disabled = loading || busy;
  const dashboardLink = document.getElementById('onboarding-dashboard');
  dashboardLink.hidden = !standalone; dashboardLink.disabled = loading || busy;
  if (repliesLink) {
    repliesLink.hidden = standalone || !state.pendingUser?.id;
    repliesLink.disabled = busy;
  }
  showMessages();
  if (focus) window.requestAnimationFrame(() => {
    const current = onboardingPanel.querySelector('.onboarding-copy');
    current.scrollIntoView({ block: 'start' });
    if (errorMessage) document.getElementById('onboarding-error').focus({ preventScroll: true });
    else if (step.answerKey && !busy) onboardingPanel.querySelector('.onboarding-answer')?.focus({ preventScroll: true });
    else { onboardingTitle.tabIndex = -1; onboardingTitle.focus({ preventScroll: true }); }
  });
};

const beginPreparation = ({ retry = false } = {}) => {
  if (preparationTask?.generation === generation) return preparationTask.promise;
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  let scope = scopeKey;
  const current = () => isCurrent(owner, epoch, run) && scopeKey === scope && state.currentScreen === 'onboarding';
  const controller = new AbortController();
  const task = { generation: run, controller, promise: null };
  task.promise = Promise.resolve().then(async () => {
    if (!current()) return;
    preparationError = null;
    try {
      if (model?.prepared_plan && (!model.preparation_operation || model.preparation_operation.status === 'completed')) return;
      if (retry || !(model?.preparation_operation || localOperation)) {
        const resolved = await api('/acquaintance/resolve-profile', { method: 'POST' });
        if (!current()) return;
        const resolvedScope = onboardingScopeKey(owner, resolved);
        if (resolvedScope !== scope) {
          scopeKey = resolvedScope; scope = resolvedScope; localOperation = null;
        }
        model = resolved;
        try { localOperation = JSON.parse(window.sessionStorage.getItem(operationKey()) || 'null'); }
        catch { localOperation = null; }
      }
      if (model.assignment_execution) { renderOnboarding(); return; }
      if (model.late_readiness?.status !== 'ready_to_prepare') { renderOnboarding(); return; }
      let accepted = model.preparation_operation || localOperation;
      if (retry && model.preparation_operation?.retry_allowed !== true) { renderOnboarding(); return; }
      if (accepted?.status === 'failed' && !retry) { renderOnboarding(); return; }
      if (model.prepared_plan && (!accepted || accepted.status === 'completed')) { renderOnboarding(); return; }
      const callbacks = { signal: controller.signal, isCurrent: current,
        onRequested: (operation) => { if (current()) storeOperation(operation); },
        onStatus: (operation) => {
          if (!current()) return;
          preparationError = null; errorMessage = '';
          const previous = model.preparation_operation;
          storeOperation(operation);
          if (state.onboardingIndex !== readinessIndex()) return;
          if (previous?.status !== operation.status || previous?.preparation?.reference !== operation.preparation?.reference) {
            renderOnboarding();
          } else {
            renderPreparation(featureList, model.preparation_operation.preparation, { failureMessage: preparationFailureMessage(operation.error) });
          }
        },
      };
      // A lost command response has an operation ID: reconcile it through owned GET,
      // never send another preparation command merely because the page reloaded.
      const prepared = accepted && !retry
        ? await waitForProductCyclePreparation(accepted, callbacks)
        : await prepareProductCycle({ personalized_profile_id: model.late_readiness.personalized_profile_id,
          idempotency_key: !retry && accepted?.operation_id || createOperationId(), selected_skills: ['K1', 'K2', 'K3', 'K4'],
        }, callbacks);
      if (!current()) return;
      state.assessmentRuntimeKind = 'cycle'; state.productCycleId = prepared.plan.cycle_id;
      persistAssessmentContext();
      await loadAcquaintance();
      if (current()) renderOnboarding();
    } catch (error) {
      if (!current() || ['PreparationWaitStopped', 'StaleApiResponseError'].includes(error.name)) return;
      if (error.status === 409) {
        try {
          await loadAcquaintance();
          if (!model.mandatory_complete) state.onboardingIndex = resumeOnboardingIndex(model, model.onboarding);
        } catch { /* The original conflict remains distinct from a job failure. */ }
        if (!current()) return;
      }
      preparationError = error.name === 'PreparationWaitLimit' ? null : error.name === 'PreparationFailed' ? { kind: 'failed' }
        : error.status === 403 ? { kind: 'access' } : error.status === 409 ? { kind: 'conflict' }
          : error.status >= 500 ? { kind: 'service' } : { kind: 'network' };
      if (error.lastOperation?.preparation && ![403, 409].includes(error.status)) preparationError = { kind: 'read' };
      if (error.status === 404 && localOperation) storeOperation({ ...localOperation, status: 'unknown' });
      if (error.name === 'PreparationFailed') storeOperation({ ...model?.preparation_operation, operation_id: error.operationId, status: 'failed', error: error.operationError, retry_allowed: error.retryAllowed === true });
      renderOnboarding();
    } finally { if (preparationTask === task) preparationTask = null; }
  });
  preparationTask = task;
  return task.promise;
};

export const openOnboarding = async ({ currentStep = 0, reviewMode: requestedReview = false, readOnlyEntry = false, expectedCycleId = null } = {}) => {
  passiveDashboardEntry = Boolean(readOnlyEntry); dashboardEntryCycleId = expectedCycleId;
  closeDialog();
  onboardingNext.hidden = false;
  generation += 1; preparationTask?.controller.abort(); busy = false; progressTail = Promise.resolve();
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  reviewMode = Boolean(requestedReview); errorMessage = ''; notice = ''; preparationError = null; startReadbackAdmitted = false;
  setCurrentScreen('onboarding'); hideAllPanels(); onboardingPanel.classList.remove('hidden');
  state.onboardingShown = true; state.onboardingIndex = Number(currentStep || 0);
  // Preserve navigation intent even if reload happens while the first GET is pending.
  persistAssessmentContext(); syncUrlState('onboarding');
  loading = true; renderOnboarding();
  try {
    await loadAcquaintance();
    if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
    if (model.readiness.status !== 'ready') { loading = false; openAcquaintanceWaiting(model.readiness); return; }
    reviewMode = reviewMode && Boolean(model.mandatory_complete);
    state.onboardingIndex = reviewMode ? readinessIndex() : resumeOnboardingIndex(model, model.onboarding);
    if (!passiveDashboardEntry && !reviewMode && model.onboarding?.status === 'not_started') await saveProgress('in_progress');
  } catch (error) {
    if (!isCurrent(owner, epoch, run)) return;
    loadFailed = true; errorMessage = acquaintanceErrorMessage(error);
  }
  if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
  loading = false;
  persistAssessmentContext(); syncUrlState('onboarding'); renderOnboarding({ focus: true });
  if (!passiveDashboardEntry && !loadFailed && model?.mandatory_complete && !reviewMode && model.late_readiness?.status === 'ready_to_prepare') void beginPreparation();
};

export const goBackInOnboarding = () => {
  if (loading || busy || state.onboardingIndex <= 0) return;
  captureInput(); errorMessage = ''; notice = '';
  state.onboardingIndex -= 1; renderOnboarding({ focus: true });
};

const advance = async (override = null) => {
  let specialistStarted = false;
  if (loading || busy) return;
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  captureInput();
  const step = override || steps()[state.onboardingIndex];
  busy = true; errorMessage = ''; notice = ''; renderOnboarding();
  try {
    if (loadFailed) { await openOnboarding(); return; }
    if (reviewMode) {
      const { loadUserJourneyState } = await import('../session.js');
      const journey = await loadUserJourneyState({ allowAdmin: true });
      if (!isCurrent(owner, epoch, run)) return;
      if (journey?.next_action !== 'show_onboarding') {
        const { loadInterview } = await import('../screen-loaders.js');
        const interview = await loadInterview();
        if (isCurrent(owner, epoch, run)) await interview.handleAssessmentEntryClick();
        return;
      }
      await loadAcquaintance();
      if (model.readiness.status !== 'ready') { openAcquaintanceWaiting(model.readiness); return; }
      reviewMode = false;
      state.onboardingIndex = model.mandatory_complete ? readinessIndex() : resumeOnboardingIndex(model, model.onboarding);
      persistAssessmentContext();
      if (!passiveDashboardEntry && model.mandatory_complete && model.late_readiness?.status === 'ready_to_prepare') void beginPreparation();
      return;
    }
    if (step.answerKey) {
      if (model.mandatory_complete) { state.onboardingIndex += 1; return; }
      if (!step.optional && !String(answers[step.answerKey] || '').trim()) throw new Error('Напишите ответ. Если точного ответа нет, можно написать «Не знаю».');
      model.state = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify({ answers: { [step.answerKey]: answers[step.answerKey] }, confirm: false }) });
      savedAnswers = { ...model.state.answers_json };
      writeDraft();
      state.onboardingIndex += 1; persistProgress();
    } else if (step.action === 'consent') {
      model.state = await api('/acquaintance/consent', { method: 'POST', body: JSON.stringify({ version: model.readiness.briefing.consent_version }) });
      state.onboardingIndex += 1; persistProgress();
    } else if (step.action === 'confirm') {
      if (!model.mandatory_complete) {
        model.state = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify({ answers, confirm: true }) });
        savedAnswers = { ...model.state.answers_json }; model.mandatory_complete = true;
        writeDraft();
      }
      state.onboardingIndex = explanationIndex();
      renderOnboarding({ focus: true }); persistProgress();
      void beginPreparation(); // Confirmation never awaits preparation before showing 4К.
    } else if (step.action === 'process') {
      await saveProgress('completed', readinessIndex()); state.onboardingIndex = readinessIndex();
      void beginPreparation();
    } else if (['refresh', 'retry'].includes(step.action)) {
      await loadAcquaintance();
      if (!isCurrent(owner, epoch, run)) return;
      if (model.readiness.status !== 'ready') { openAcquaintanceWaiting(model.readiness); return; }
      if (step.action === 'refresh' && model.preparation_operation?.operation_id) {
        const operation = await readApiResponse(await fetch('/users/assessment/cycles/preparation/' +
          encodeURIComponent(model.preparation_operation.operation_id), { credentials: 'same-origin' }), 'Не удалось проверить готовность.');
        if (!isCurrent(owner, epoch, run)) return;
        storeOperation(operation);
        if (operation.status === 'completed') await loadAcquaintance();
        if (!isCurrent(owner, epoch, run)) return;
      }
      if (!model.mandatory_complete) state.onboardingIndex = resumeOnboardingIndex(model, model.onboarding);
      else if (step.action === 'retry' && model.preparation_operation?.retry_allowed === true) void beginPreparation({ retry: true });
      preparationError = null; startReadbackAdmitted = false;
    } else if (step.action === 'check_start') {
      const cycleId = model.prepared_plan?.cycle_id;
      if (!cycleId) throw new Error('Подготовленный цикл пока недоступен. Проверьте готовность.');
      const readback = await readPendingPreparedStart(cycleId);
      if (!readback) throw new Error('Состояние старта не найдено. Обновите готовность.');
      if (readback.started) {
        const { loadInterview } = await import('../screen-loaders.js');
        const interview = await loadInterview();
        if (!isCurrent(owner, epoch, run)) return;
        await interview.startAssessmentInterview({ preparedCycleId: cycleId });
      } else startReadbackAdmitted = true;
    } else if (step.action === 'specialist_start') {
      const { runAssignmentAssessment } = await import('../specialist-interview.js');
      onboardingTitle.textContent = 'Рабочая ситуация';
      onboardingDescription.textContent = '';
      onboardingNext.hidden = true;
      specialistStarted = true;
      await runAssignmentAssessment({ container: featureList, assignmentId: model.assignment_id,
        profileId: model.late_readiness.personalized_profile_id,
        isCurrent: () => isCurrent(owner, epoch, run) && state.currentScreen === 'onboarding' });
      return;
    } else if (step.action === 'start') {
      startReadbackAdmitted = false;
      const cycleId = model.prepared_plan?.cycle_id;
      if (!cycleId) throw new Error('Подготовленный цикл пока недоступен. Проверьте готовность.');
      const finalStep = readinessIndex();
      const progress = model.onboarding;
      if (progress?.status !== 'completed' || progress.current_step !== finalStep) {
        await saveProgress('completed', finalStep);
      }
      const { loadInterview } = await import('../screen-loaders.js');
      const interview = await loadInterview();
      if (!isCurrent(owner, epoch, run)) return;
      await interview.startAssessmentInterview({ preparedCycleId: cycleId });
    } else {
      await saveProgress('in_progress', state.onboardingIndex + 1); state.onboardingIndex += 1;
    }
    persistAssessmentContext();
  } catch (error) {
    if (step.action === 'specialist_start') { specialistStarted = false; onboardingNext.hidden = false; }
    if (isCurrent(owner, epoch, run)) {
      errorMessage = ['refresh', 'retry'].includes(step.action) && model?.preparation_operation?.preparation ? '' : acquaintanceErrorMessage(error);
      const refusalStatus = error.status || error.cause?.status;
      if (['refresh', 'retry', 'start', 'check_start'].includes(step.action) &&
          (error.name !== 'AssessmentStartUnknown' || [403, 409].includes(refusalStatus))) {
        preparationError = { kind: refusalStatus === 403 ? 'access' : refusalStatus === 409 ? 'conflict' : refusalStatus >= 500 ? 'service' : 'network' };
        if ([403, 409].includes(refusalStatus)) {
          const refusal = preparationError;
          try { await loadAcquaintance(); } catch { /* Preserve the confirmed refusal. */ }
          if (!isCurrent(owner, epoch, run)) return;
          preparationError = refusal;
          if (isCurrent(owner, epoch, run) && model?.readiness?.status !== 'ready') openAcquaintanceWaiting(model.readiness);
        }
      }
    }
  } finally {
    if (isCurrent(owner, epoch, run)) { busy = false; if (state.currentScreen === 'onboarding' && !specialistStarted) renderOnboarding({ focus: true }); }
  }
};

export const initOnboarding = () => {
  onboardingNext.addEventListener('click', () => { void advance(); });
  repliesLink?.addEventListener('click', () => { void openParticipantReplies(repliesLink); });
  const input = onboardingPanel.querySelector('.onboarding-answer');
  input.addEventListener('input', () => {
    const key = steps()[state.onboardingIndex]?.answerKey;
    if (!key || input.disabled) return;
    answers[key] = input.value; writeDraft(); errorMessage = ''; notice = ''; showMessages(); resizeAnswer(input);
    if (optionalAnswers()) {
      onboardingNext.textContent = questionButton(key);
      onboardingNext.setAttribute('aria-label', questionButton(key));
    }
  });
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || !hasDesktopKeyboard() || busy || input.disabled) return;
    event.preventDefault(); onboardingNext.click();
  });
  onboardingStepBackButton.addEventListener('click', goBackInOnboarding);
  const returnToDashboard = async () => {
    if (busy) return;
    captureInput();
    if (Object.entries(answers).some(([key, value]) => value !== savedAnswers[key])) {
      writeDraft();
    }
    const owner = identity(), epoch = state.identityEpoch, run = generation;
    busy = true; renderOnboarding();
    try {
      const { loadUserJourneyState } = await import('../session.js');
      if (!isCurrent(owner, epoch, run)) return;
      const journey = await loadUserJourneyState({ allowAdmin: true });
      if (!isCurrent(owner, epoch, run)) return;
      if (journey?.can_open_dashboard) {
        const payload = await api('/session-bootstrap');
        state.dashboard = payload.dashboard;
        const dashboard = await import('./dashboard.js');
        if (isCurrent(owner, epoch, run)) dashboard.openDashboard();
      } else if (journey?.next_action === 'wait_for_acquaintance_data') openAcquaintanceWaiting(journey.acquaintance.readiness);
      else { notice = 'Сейчас доступно продолжение знакомства. Уже сохранённые ответы остаются на месте.'; showMessages(); }
    } catch (error) { if (isCurrent(owner, epoch, run)) { errorMessage = acquaintanceErrorMessage(error); showMessages(); } }
    finally { if (isCurrent(owner, epoch, run)) { busy = false; if (state.currentScreen === 'onboarding') renderOnboarding(); } }
  };
  document.getElementById('onboarding-home').addEventListener('click', returnToDashboard);
  document.getElementById('onboarding-dashboard').addEventListener('click', returnToDashboard);
  window.addEventListener('agent4k:assessment-context-cleared', () => {
    closeDialog(); issueDrafts.clear();
    generation += 1; preparationTask?.controller.abort(); preparationTask = null;
    progressTail = Promise.resolve();
    for (const key of operationKeys) { try { window.sessionStorage.removeItem(key); } catch { /* No storage access. */ } }
    for (const key of draftKeys) { try { window.sessionStorage.removeItem(key); } catch { /* No storage access. */ } }
    draftKeys.clear();
    operationKeys.clear(); model = null; answers = {}; savedAnswers = {}; scopeKey = ''; localOperation = null;
    busy = false; loading = false; errorMessage = ''; notice = ''; preparationError = null;
  });
};
