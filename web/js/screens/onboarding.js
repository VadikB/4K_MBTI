import { state, persistAssessmentContext, setCurrentScreen } from '../state.js';
import { stepBadgeLabel, onboardingTitle, onboardingDescription, featureList, onboardingVisual, onboardingNext, onboardingSkip, onboardingStepBackButton, onboardingPanel } from '../dom.js';
import { hideAllPanels, syncUrlState, openAcquaintanceWaiting } from '../router.js';
import { ApiResponseError, readApiResponse, createOperationId, fetchWithDeadline as fetch } from '../api.js';
import { isRetiredSpecialist, isRetiredSpecialistError, retiredSpecialistMessage } from '../assessment-program.js';
import { participantReportAudience, readinessIcon, waitingPresentation } from '../readiness-presentation.js';
import { acquaintanceErrorMessage } from '../acquaintance-errors.js';
import { hasOptionalAnswers, hasAssignedPlan, resumeOnboardingIndex, onboardingScopeKey } from '../onboarding-flow.js';
import { openParticipantReplies } from '../components/participant-appeals.js';

const repliesLink = onboardingPanel?.querySelector('#onboarding-appeals');

let model = null;
let answers = {};
let savedAnswers = {};
let scopeKey = '';
let acquaintanceRequest = 0;
let reviewMode = false;
let menuEntry = false;
let busy = false;
let loadFailed = false;
let loading = false;
let errorMessage = '';
let notice = '';
let preparationError = null;
let preparationTask = null;
let generation = 0;
let dialogState = null;
let dialogReturnFocus = null;
const issueDrafts = new Map();
const confirmedCases = new Set();
let progressTail = Promise.resolve();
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
const draftKey = () => 'agent4k.onboardingDraft:' + scopeKey;
const readDraft = () => {
  if (!scopeKey) return {};
  const key = draftKey(); draftKeys.add(key);
  try { return JSON.parse(window.sessionStorage.getItem(key) || '{}') || {}; } catch { return {}; }
};
const unsavedAnswers = () => Object.fromEntries(Object.entries(answers).filter(([key, value]) => {
  const saved = savedAnswers[key];
  if (!optionalAnswers() && typeof value === 'string' && typeof saved === 'string') {
    return normalizeAnswer(value) !== normalizeAnswer(saved);
  }
  return value !== saved;
}));
const writeDraft = () => {
  if (!scopeKey) return;
  const key = draftKey(); draftKeys.add(key);
  const dirty = unsavedAnswers();
  try {
    if (Object.keys(dirty).length) window.sessionStorage.setItem(key, JSON.stringify(dirty));
    else window.sessionStorage.removeItem(key);
  } catch { /* The in-memory draft remains available until navigation. */ }
};
const paragraph = (text) => '<p>' + escape(text) + '</p>';
const generalHelp = {
  title: 'Как это работает',
  description: 'Когда вам назначат оценку, она появится в разделе «Мои оценки». Перед началом вы узнаете, как проходит оценка и сколько времени на неё отведено.',
  body: paragraph('В каждой ситуации вы получите задание. В зависимости от ситуации вы сможете вести диалог или подготовить письменный ответ. Когда отчёт будет готов, его можно будет открыть в разделе «Мои оценки».'),
  button: 'К моим оценкам', action: 'dashboard', status: 'help',
};
const showGeneralHelp = () => menuEntry && model?.readiness?.status === 'waiting_for_assignment' &&
  model.assignment_id == null && model.readiness.assignment_id == null && !model.assigned_assessment;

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

// Keep explicit checks only for the current review. A fresh server projection always starts unchecked.
const currentMandate = () => model?.mandatory_complete ? null : model?.one_reply_mandate;
const validMandate = (mandate) => mandate.assignment_id === model.assignment_id && mandate.revision &&
  mandate.position?.trim() && Array.isArray(mandate.cases) && mandate.cases.length > 0 &&
  (!model.assigned_assessment?.planned_total || mandate.cases.length === model.assigned_assessment.planned_total) &&
  mandate.cases.every((item) => item.id && item.condition?.trim()) &&
  new Set(mandate.cases.map((item) => item.id)).size === mandate.cases.length;
const mandateComplete = (mandate) => validMandate(mandate) && mandate.cases.every(({ id }) => confirmedCases.has(id));
const mandateHtml = (mandate) => {
  if (!validMandate(mandate)) {
    return '<p class="onboarding-warning">' + (mandate.position?.trim()
      ? 'Не удалось проверить список ситуаций. Обновите сведения или сообщите о неточности организатору.'
      : 'Должность не указана. Нажмите «Сообщить о неточности» и укажите вашу должность. Когда организатор её уточнит, обновите сведения.') + '</p>';
  }
  return '<fieldset class="onboarding-mandate"' + (busy ? ' disabled' : '') + '><legend>Какие действия входят в ваши полномочия?</legend>' +
    '<p>Ваша должность — <strong>' + escape(mandate.position) + '</strong>.</p>' +
    paragraph('Отметьте только те действия, которые вы вправе выполнять в этой должности. Для начала оценки нужно подтвердить каждый пункт.') +
    mandate.cases.map(({ id, condition }) => '<label><input type="checkbox" autocomplete="off" value="' + escape(id) + '"' +
      (confirmedCases.has(id) ? ' checked' : '') + '><span>' + escape(condition) + '</span></label>').join('') +
    '<output aria-live="polite"></output>' +
    paragraph('Если какой-то пункт не подходит или вы сомневаетесь, оставьте его без отметки и нажмите «Сообщить о неточности». Организатор сможет уточнить вашу роль.') +
    '</fieldset>';
};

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

const processHtml = () => {
  const assigned = model?.assigned_assessment;
  const written = assigned?.execution_contract === 'one_reply_v1';
  const effective = written ? assigned.timing : model?.assigned_timing?.status === 'resolved' ? model.assigned_timing : null;
  const hours = Number(effective?.calendar_window_seconds || 0) / 3600;
  const actions = [
    ...(written ? [
      'В каждой ситуации прочитайте материалы и напишите одно сообщение.',
      'До сдачи его можно менять. Ответов от собеседника не будет.',
    ] : [
      'Прочитайте ситуацию и опишите, как будете действовать. Поясните своё решение.',
      'В некоторых ситуациях есть виртуальный собеседник. Если не хватает информации, можно задать ему вопрос.',
    ]),
    'После завершения ситуации переходите к следующей. Между завершёнными ситуациями можно сделать перерыв.',
    'После оценки вы получите личный отчёт: результаты, объяснения и ограничения выводов.',
  ];
  return '<ol class="onboarding-process">' + actions.map((text) => '<li>' + escape(text) + '</li>').join('') + '</ol>' +
    '<p class="onboarding-summary-note">' + (written
      ? 'Ситуаций в плане — ' + Number(assigned.planned_total) + '. На ответы отведено ' + Math.ceil(effective.time_budget_seconds / 60) + ' мин.'
      : 'Перед началом вы увидите число ситуаций и доступное время на выполнение.') + ' Сейчас время оценки ещё не идёт.</p>' +
    paragraph('Во время перерыва между завершёнными ситуациями время выполнения не расходуется, а общий срок завершения продолжает идти. ' +
      'При возвращении в открытую ситуацию сохраняются её материалы и ответы. Время отсутствия внутри открытой ситуации расходует бюджет.') +
    (hours > 0 ? paragraph(`Завершить оценку нужно в течение ${hours} ч. после её начала.`) : '');
};
let passiveDashboardEntry = false;
let dashboardEntryAssignmentId = null;

const readinessStep = () => {
  const assigned=model?.assigned_assessment;
  if (hasAssignedPlan(model)) return {title:'Оценка назначена',
    description:'Ситуаций в плане: '+assigned.route.length+'. '+Math.ceil(assigned.timing.time_budget_seconds/60)+' мин на ответы. План и профиль закреплены.',
    button:'Перейти к оценке',action:'assessment_run'};
  if (preparationError?.kind === 'mandate') return {title:'Требуется уточнение профиля',
    description:preparationError.message,button:'Проверить ещё раз',action:'refresh'};
  if (preparationError?.kind === 'assigned_profile') return {title:'Готовность к оценке',
    description:'Ответы для профиля сохранены. Не удалось закрепить профиль и план оценки.',
    button:'Повторить подготовку профиля',action:'refresh'};
  if (!preparationError && model?.late_readiness?.status !== 'ready_to_prepare') {
    const step = waitingPresentation(model?.late_readiness);
    return {...step, body:paragraph(step.detail), status:'organization', action:'refresh'};
  }
  if (!assigned && model?.readiness?.status === 'ready') {
    const step = waitingPresentation({ status: 'waiting_for_assignment' });
    return { ...step, body: paragraph(step.detail), status: 'organization', action: 'refresh' };
  }
  return {title:'Готовность к оценке',description:preparationError ? 'Не удалось проверить готовность. Повторите проверку.' : 'Проверяем профиль и назначение оценки.',button:'Проверить готовность',action:'refresh'};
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
const leaveRetiredAssignment = async (owner, epoch, run) => {
  const { openRetiredAssessment } = await import('./assessment-run.js');
  if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
  preparationTask?.controller.abort();
  generation += 1;
  openRetiredAssessment();
};
const checkAssignedProgram = (assigned) => {
  if (isRetiredSpecialist(assigned?.program)) {
    throw new ApiResponseError(retiredSpecialistMessage, 409, { code: 'SPECIALIST_DIALOGUE_RETIRED' });
  }
};
const api = async (suffix, options = {}) => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const result = await readApiResponse(await fetch('/users/' + encodeURIComponent(owner) + suffix,
    { credentials: 'same-origin', ...options, headers: { 'Content-Type': 'application/json', ...options.headers } },
  ), 'Не удалось сохранить или загрузить состояние. Ваш текст оставлен для повтора.');
  if (!isCurrent(owner, epoch, run)) throw Object.assign(new Error('Сессия изменилась.'), { name: 'PreparationWaitStopped' });
  checkAssignedProgram(result?.assigned_assessment);
  return result;
};

const normalizeAnswer = (value) => value.replace(/\r\n?/g, '\n');
const answerTooLong = (values) => {
  if (optionalAnswers()) return null;
  const maximum = model.state?.answers_max_utf16 ?? 4000;
  const labels = answerLabels();
  const index = labels.findIndex((_, i) => normalizeAnswer(values[`answer_${i + 1}`] || '').length > maximum);
  return index < 0 ? null : { key: `answer_${index + 1}`,
    message: `Сократите ответ «${labels[index]}» до ${maximum} единиц UTF-16. Текст сохранён в поле.` };
};
const answersPayload = (values, confirm, revision = model.state?.answers_revision) => ({
  answers: optionalAnswers() ? values : Object.fromEntries(Object.entries(values).map(([key, value]) => [key, normalizeAnswer(value)])),
  confirm,
  ...(!optionalAnswers() && revision ? { expected_answers_revision: revision } : {}),
});
const answersStale = (error) => error?.code === 'W02_ANSWERS_STALE' || String(error?.message).startsWith('W02_ANSWERS_STALE:');

const loadAcquaintance = async () => {
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const requestNo = ++acquaintanceRequest;
  const next = await api('/acquaintance');
  if (!isCurrent(owner, epoch, run) || requestNo !== acquaintanceRequest) {
    throw Object.assign(new Error('Состояние знакомства изменилось.'), { name: 'PreparationWaitStopped' });
  }
  if (dashboardEntryAssignmentId != null && next.assignment_id !== dashboardEntryAssignmentId) {
    throw new Error('Назначение изменилось. Откройте актуальную карточку в «Моих оценках».');
  }
  const nextScope = onboardingScopeKey(owner, next);
  if (next.one_reply_mandate || model?.one_reply_mandate) confirmedCases.clear();
  const dirty = nextScope === scopeKey && !next.mandatory_complete ? unsavedAnswers() : {};
  scopeKey = nextScope;
  model = next;
  savedAnswers = { ...(next.state?.answers_json || {}) };
  if (next.mandatory_complete) {
    if (!menuEntry) {
      const key = draftKey();
      draftKeys.add(key);
      try { window.sessionStorage.removeItem(key); } catch { /* Confirmed server state remains authoritative. */ }
    }
    answers = { ...savedAnswers };
  } else {
    answers = { ...savedAnswers, ...readDraft(), ...dirty };
  }
  loadFailed = false;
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
  let answersRevision = model.state?.answers_revision;
  let editorBase = { ...savedAnswers };
  const issueFields = ['ФИО', optionalAnswers() ? 'Учебное заведение' : 'Организация', ...(optionalAnswers() ? [] : ['Должность']), 'Роль'];
  const issueContext = {
    assignment_id: model?.readiness?.assignment_id ?? model?.assignment_id ?? null,
    questionnaire_revision_id: model?.readiness?.questionnaire_revision_id ?? null,
  };
  dialog.innerHTML = '<form><button type="button" class="onboarding-dialog-close" aria-label="Закрыть">×</button>' +
    '<h2 id="onboarding-dialog-title">' + (isAnswers ? 'Ваши ответы' : 'Сообщить о неточности') + '</h2>' +
    (isAnswers ? answerLabels().map((label, index) => '<label for="onboarding-edit-' + index + '">' + escape(label) +
      '</label><textarea id="onboarding-edit-' + index + '" name="answer_' + (index + 1) + '" rows="3"' +
      (optionalAnswers() ? ' maxlength="4000"' : '') + '></textarea>').join('') :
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
  if (field) field.value = issueFields.includes(issueDraft?.field) ? issueDraft.field
    : currentMandate() && state.onboardingIndex === summaryIndex() ? (currentMandate().position ? 'Роль' : 'Должность') : 'ФИО';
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
    const edits = isAnswers ? Object.fromEntries(inputs.map((input) => [input.name, input.value])) : {};
    const overLimit = answerTooLong(edits);
    const changes = isAnswers && !optionalAnswers() ? Object.fromEntries(Object.entries(edits)
      .filter(([key, value]) => normalizeAnswer(value) !== normalizeAnswer(editorBase[key] || ''))) : edits;
    errorNode.hidden = true;
    if (overLimit) {
      errorNode.textContent = overLimit.message;
      errorNode.hidden = false;
      inputs.find((input) => input.name === overLimit.key)?.focus();
      return;
    }
    if (empty && !(isAnswers && optionalAnswers())) { errorNode.textContent = isAnswers ? 'Заполните ответ. Можно написать «Не знаю».' : 'Опишите неточность.'; errorNode.hidden = false; empty.focus(); return; }
    if (isAnswers && !Object.keys(changes).length) { closeDialog(); return; }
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
        const payload = answersPayload(changes, false, answersRevision);
        const result = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify(payload) });
        if (!current()) return;
        if (!result?.answers_json || Object.entries(payload.answers).some(([key, value]) => result.answers_json[key] !== value)) {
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
      if (isAnswers && current() && answersStale(error)) {
        try {
          await loadAcquaintance();
          if (current()) {
            for (const input of inputs) {
              if (!(input.name in changes)) input.value = savedAnswers[input.name] || '';
            }
            editorBase = { ...savedAnswers };
            answersRevision = model.state?.answers_revision;
          }
        } catch { /* Leave the draft open for another attempt. */ }
      }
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
  const help = !loading && !loadFailed && showGeneralHelp();
  const step = loading ? { title: 'Загружаем знакомство', description: 'Проверяем назначение и сохранённый этап.', button: 'Загрузка…', body: '' }
    : loadFailed ? { title: 'Не удалось загрузить знакомство', description: 'Сейчас не удалось получить сохранённое состояние. Попробуйте ещё раз.', action: 'reload', button: 'Повторить', body: paragraph('Повторная проверка не стирает ранее сохранённые ответы.') }
      : help ? generalHelp
        : reviewMode ? { title: 'Знакомство завершено', description: 'Вы можете прочитать сохранённые сообщения и ответы.', button: 'Вернуться к готовности оценки', body: '' } : all[index];
  const standalone = loading || loadFailed || help || (!reviewMode && index === readinessIndex());
  onboardingPanel.classList.toggle('onboarding-standalone', standalone);
  onboardingPanel.querySelector('.onboarding-bubble').classList.toggle('assessment-state-card', standalone && !loading && !loadFailed);
  onboardingPanel.dataset.readiness = standalone ? step.status || (loading ? 'loading' : 'load-error') : '';
  onboardingPanel.dataset.step = String(index < 2 ? 1 : index <= summaryIndex() ? 2 : 3);
  stepBadgeLabel.textContent = standalone ? 'Оценка' : reviewMode ? 'История знакомства' : 'Знакомство';
  onboardingStepBackButton.hidden = loading || loadFailed || help || reviewMode || index === 0;
  onboardingStepBackButton.disabled = busy;
  onboardingTitle.textContent = step.title;
  onboardingDescription.textContent = step.description;
  onboardingDescription.hidden = !step.description;
  const statusIcon = document.getElementById('onboarding-status-icon');
  statusIcon.hidden = !standalone || help || ['preparing', 'failed'].includes(step.status);
  statusIcon.innerHTML = standalone ? readinessIcon(step.status || (loading ? 'loading' : 'load-error')) : '';
  statusIcon.classList.toggle('is-error', ['failed', 'service', 'network', 'load-error'].includes(step.status || (loadFailed ? 'load-error' : '')));
  onboardingDescription.classList.toggle('onboarding-question-hint', Boolean(step.answerKey));
  const number = document.getElementById('onboarding-question-number');
  number.textContent = step.questionNumber || ''; number.hidden = !step.questionNumber;
  onboardingVisual.replaceChildren();
  const bubble = onboardingPanel.querySelector('.onboarding-copy > .onboarding-bubble');
  const readinessActions = document.getElementById('onboarding-actions');
  if (featureList.contains(readinessActions)) bubble.append(readinessActions);
  const mandate = step.action === 'confirm' && currentMandate();
  featureList.innerHTML = (step.body || '') + (mandate ? mandateHtml(mandate) : '');
  const input = onboardingPanel.querySelector('.onboarding-answer');
  if (optionalAnswers()) input.maxLength = 4000;
  else input.removeAttribute('maxlength');
  input.value = step.answerKey ? answers[step.answerKey] || '' : '';
  input.disabled = !step.answerKey || busy || reviewMode || Boolean(model?.mandatory_complete);
  input.placeholder = input.disabled ? 'Сейчас выберите действие под сообщением' : 'Напишите ответ…';
  input.setAttribute('aria-label', step.answerKey ? step.title : 'Ваш ответ');
  // A transport failure does not make a correct answer invalid.
  input.setAttribute('aria-invalid', 'false');
  const actions = document.getElementById('onboarding-actions');
  const composer = document.querySelector('.onboarding-composer-inner');
  const historyOnly = menuEntry && reviewMode;
  composer.closest('.onboarding-composer').hidden = historyOnly;
  (step.answerKey ? composer : actions).prepend(onboardingNext);
  composer.querySelector('.onboarding-send-placeholder').hidden = Boolean(step.answerKey);
  if (step.answerKey) onboardingNext.setAttribute('aria-label', step.button);
  else onboardingNext.removeAttribute('aria-label');
  onboardingNext.classList.toggle('onboarding-send', Boolean(step.answerKey));
  if (step.answerKey) composer.append(onboardingNext);
  window.requestAnimationFrame(() => resizeAnswer(input));
  const copy = onboardingPanel.querySelector('.onboarding-copy');
  (standalone ? bubble : copy).append(actions);
  const tail = document.getElementById('onboarding-status-tail');
  tail.replaceChildren(); tail.hidden = true;
  actions.querySelectorAll('[data-secondary]').forEach((node) => node.remove());
  if (!loading && !loadFailed && !reviewMode && !help) {
    const secondary = (id, label, kind) => {
      const button = document.createElement('button'); button.type = 'button'; button.id = id;
      button.className = ['issue', 'history'].includes(kind) ? 'onboarding-text-action' : 'ghost-button'; button.dataset.secondary = ''; button.textContent = label; button.disabled = busy;
      button.addEventListener('click', async () => {
        if (kind === 'refresh') { await advance({ action: 'refresh' }); return; }
        if (kind === 'history') { await openOnboarding({ reviewMode: true, readOnlyEntry: passiveDashboardEntry, expectedAssignmentId: dashboardEntryAssignmentId }); return; }
        openDialog(kind, button);
      });
      (kind === 'history' ? tail : actions).append(button);
      if (kind === 'history') tail.hidden = false;
    };
    if (standalone) {
      if (step.action === 'retry') secondary('onboarding-check-state', 'Проверить состояние', 'refresh');
      if (model?.mandatory_complete) secondary('onboarding-view-history', 'Посмотреть знакомство', 'history');
    }
    if (step.action === 'confirm' && !model?.mandatory_complete) secondary('onboarding-edit-answers', 'Изменить мои ответы', 'answers');
    if (step.action === 'consent' || step.action === 'confirm') secondary('onboarding-report-issue', 'Сообщить о неточности', 'issue');
    if (mandate) secondary('onboarding-refresh-mandate', 'Обновить сведения', 'refresh');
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
  onboardingNext.hidden = historyOnly;
  onboardingNext.disabled = loading || busy || (!loadFailed && step.action === 'consent' && !model?.readiness?.briefing?.consent_text);
  if (mandate) {
    const group = featureList.querySelector('.onboarding-mandate');
    const update = () => {
      onboardingNext.disabled = busy || !mandateComplete(mandate);
      if (group) group.querySelector('output').textContent = 'Отмечено ' + confirmedCases.size + ' из ' + mandate.cases.length;
    };
    group?.addEventListener('change', ({ target }) => {
      if (target.checked) confirmedCases.add(target.value);
      else confirmedCases.delete(target.value);
      update();
    });
    update();
  }
  onboardingSkip.hidden = true;
  const primaryAction = !standalone || ['start', 'retry', 'dashboard'].includes(step.action);
  onboardingNext.classList.toggle('primary-button', primaryAction);
  onboardingNext.classList.toggle('ghost-button', !primaryAction);
  onboardingSkip.disabled = true;
  if (repliesLink) {
    repliesLink.hidden = standalone || !state.pendingUser?.id;
    repliesLink.disabled = busy;
  }
  showMessages();
  if (focus) window.requestAnimationFrame(() => {
    if (onboardingPanel.classList.contains('hidden')) return;
    const current = onboardingPanel.querySelector('.onboarding-copy');
    const error = document.getElementById('onboarding-error');
    if (mandate && errorMessage) error.scrollIntoView({ block: 'center' });
    else if (!standalone) {
      const history = document.getElementById('onboarding-history');
      history.scrollTop += current.getBoundingClientRect().top - history.getBoundingClientRect().top;
    }
    if (errorMessage) error.focus({ preventScroll: true });
    else if (step.answerKey && !busy) onboardingPanel.querySelector('.onboarding-answer')?.focus({ preventScroll: true });
    else { onboardingTitle.tabIndex = -1; onboardingTitle.focus({ preventScroll: true }); }
  });
};

const beginPreparation = () => {
  const assignmentId = model?.assigned_assessment?.assignment_id;
  if (!assignmentId || hasAssignedPlan(model)) return;
  if (preparationTask?.generation === generation) return preparationTask.promise;
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  const scope = scopeKey;
  const current = () => isCurrent(owner, epoch, run) && scopeKey === scope && state.currentScreen === 'onboarding';
  const controller = new AbortController();
  const task = { generation: run, controller, promise: null };
  task.promise = Promise.resolve().then(async () => {
    try {
      if (!current() || model?.assigned_assessment?.assignment_id !== assignmentId) return;
      preparationError = null;
      const resolved = await api('/acquaintance/resolve-profile', { method: 'POST', signal: controller.signal });
      if (!current() || onboardingScopeKey(owner, resolved) !== scope) return;
      if (resolved.assigned_assessment?.assignment_id !== assignmentId) return;
      model = resolved;
      if (!hasAssignedPlan(model)) {
        const response = await fetch('/users/assessment/assignments/' + encodeURIComponent(assignmentId) + '/prepare', {
          method: 'POST', credentials: 'same-origin', signal: controller.signal,
        });
        const assigned = await readApiResponse(response, 'Не удалось прочитать план оценки.');
        if (!current() || assigned.assignment_id !== assignmentId) return;
        checkAssignedProgram(assigned);
        model.assigned_assessment = assigned;
      }
      renderOnboarding();
    } catch (error) {
      if (!current() || ['PreparationWaitStopped', 'StaleApiResponseError'].includes(error.name)) return;
      if (isRetiredSpecialistError(error)) return leaveRetiredAssignment(owner, epoch, run);
      if (error.status === 409) {
        try {
          await loadAcquaintance();
          if (!model.mandatory_complete) state.onboardingIndex = resumeOnboardingIndex(model, model.onboarding);
        } catch { /* The original conflict remains distinct from a job failure. */ }
        if (!current()) return;
      }
      preparationError = error.code === 'ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED' ? { kind: 'mandate', message: error.message }
        : error.code === 'ASSESSMENT_PROFILE_PREPARE_FAILED' ? { kind: 'assigned_profile' }
        : error.status === 403 ? { kind: 'access' } : error.status === 409 ? { kind: 'conflict' }
          : error.status >= 500 ? { kind: 'service' } : { kind: 'network' };
      renderOnboarding();
    } finally { if (preparationTask === task) preparationTask = null; }
  });
  preparationTask = task;
  return task.promise;
};

export const openOnboarding = async ({
  currentStep = 0, reviewMode: requestedReview = false, readOnlyEntry = false,
  expectedAssignmentId = null, fromAccountMenu = false, replaceUrl = false,
} = {}) => {
  menuEntry = fromAccountMenu;
  passiveDashboardEntry = readOnlyEntry || menuEntry;
  dashboardEntryAssignmentId = expectedAssignmentId;
  closeDialog();
  generation += 1; preparationTask?.controller.abort(); busy = false; progressTail = Promise.resolve();
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  reviewMode = Boolean(requestedReview); errorMessage = ''; notice = ''; preparationError = null;
  setCurrentScreen('onboarding'); hideAllPanels(); onboardingPanel.classList.remove('hidden');
  state.onboardingShown = true; state.onboardingIndex = Number(currentStep || 0);
  // Preserve navigation intent even if reload happens while the first GET is pending.
  persistAssessmentContext(); syncUrlState('onboarding', { fromAccountMenu, replace: replaceUrl });
  loading = true; renderOnboarding();
  try {
    await loadAcquaintance();
    if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
    if (model.readiness.status !== 'ready') {
      loading = false;
      if (showGeneralHelp()) renderOnboarding({ focus: true });
      else openAcquaintanceWaiting(model.readiness);
      return;
    }
    const completed = ['completed', 'skipped'].includes(model.onboarding?.status);
    reviewMode = Boolean(model.mandatory_complete && (requestedReview || (menuEntry && completed)));
    state.onboardingIndex = reviewMode ? readinessIndex() : resumeOnboardingIndex(model, model.onboarding);
    if (!passiveDashboardEntry && !reviewMode && model.onboarding?.status === 'not_started') await saveProgress('in_progress');
  } catch (error) {
    if (!isCurrent(owner, epoch, run)) return;
    if (isRetiredSpecialistError(error)) return leaveRetiredAssignment(owner, epoch, run);
    loadFailed = true; errorMessage = acquaintanceErrorMessage(error);
  }
  if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
  loading = false;
  persistAssessmentContext();
  renderOnboarding({ focus: true });
  if (!passiveDashboardEntry && !loadFailed && model?.mandatory_complete && !reviewMode && model.late_readiness?.status === 'ready_to_prepare') void beginPreparation();
};

export const goBackInOnboarding = () => {
  if (loading || busy || state.onboardingIndex <= 0) return;
  captureInput(); errorMessage = ''; notice = '';
  state.onboardingIndex -= 1; renderOnboarding({ focus: true });
};

const advance = async (override = null) => {
  if (loading || busy || (menuEntry && reviewMode)) return;
  const owner = identity(), epoch = state.identityEpoch, run = generation;
  captureInput();
  const step = override || steps()[state.onboardingIndex];
  busy = true; errorMessage = ''; notice = ''; renderOnboarding();
  try {
    if (loadFailed) {
      await openOnboarding({ readOnlyEntry: passiveDashboardEntry, expectedAssignmentId: dashboardEntryAssignmentId,
        fromAccountMenu: menuEntry, replaceUrl: true });
      return;
    }
    if (step.action === 'dashboard') {
      const { openDashboard } = await import('./dashboard.js');
      if (isCurrent(owner, epoch, run) && state.currentScreen === 'onboarding') {
        openDashboard({ refresh: true, fromAccountMenu: true });
      }
      return;
    }
    if (reviewMode) {
      const { loadUserJourneyState } = await import('../session.js');
      const journey = await loadUserJourneyState({ allowAdmin: true });
      if (!isCurrent(owner, epoch, run)) return;
      if (journey?.next_action !== 'show_onboarding') {
        const { openAssignedAssessment } = await import('./assessment-run.js');
        if (isCurrent(owner,epoch,run)) await openAssignedAssessment();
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
      const currentAnswer = { [step.answerKey]: answers[step.answerKey] };
      const overLimit = answerTooLong(currentAnswer);
      if (overLimit) throw new Error(overLimit.message);
      const receipt = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify(answersPayload(currentAnswer, false)) });
      if (!isCurrent(owner, epoch, run) || state.currentScreen !== 'onboarding') return;
      const dirty = unsavedAnswers();
      delete dirty[step.answerKey];
      model.state = receipt;
      savedAnswers = { ...receipt.answers_json };
      answers = { ...savedAnswers, ...dirty };
      writeDraft();
      state.onboardingIndex += 1; persistProgress();
    } else if (step.action === 'consent') {
      model.state = await api('/acquaintance/consent', { method: 'POST', body: JSON.stringify({ version: model.readiness.briefing.consent_version }) });
      state.onboardingIndex += 1; persistProgress();
    } else if (step.action === 'confirm') {
      if (!model.mandatory_complete) {
        const mandate = currentMandate();
        if (mandate && !mandateComplete(mandate)) return;
        const overLimit = answerTooLong(answers);
        if (overLimit) throw new Error(overLimit.message);
        const payload = answersPayload(answers, true);
        if (mandate) payload.one_reply_mandate = {
          assignment_id: mandate.assignment_id, revision: mandate.revision,
          confirmed_cases: mandate.cases.map(({ id }) => id),
        };
        model.state = await api('/acquaintance/answers', { method: 'PUT', body: JSON.stringify(payload) });
        confirmedCases.clear();
        savedAnswers = { ...model.state.answers_json }; model.mandatory_complete = true;
        writeDraft();
      }
      state.onboardingIndex = explanationIndex();
      renderOnboarding({ focus: true }); persistProgress();
      void beginPreparation(); // Confirmation never awaits preparation before showing 4К.
    } else if (step.action === 'process') {
      await saveProgress('completed', readinessIndex()); state.onboardingIndex = readinessIndex();
      void beginPreparation();
    } else if (step.action === 'refresh') {
      await loadAcquaintance();
      if (!isCurrent(owner, epoch, run)) return;
      if (model.readiness.status !== 'ready') { openAcquaintanceWaiting(model.readiness); return; }
      if (model.mandatory_complete) await beginPreparation();
      if (!model.mandatory_complete) {
        state.onboardingIndex = resumeOnboardingIndex(model, model.onboarding);
        preparationError = null;
      }
    } else if (step.action === 'assessment_run') {
      const { openAssessmentRun } = await import('./assessment-run.js');
      const assigned = model.assigned_assessment;
      await openAssessmentRun(assigned.assessment_id, {
        assignmentId: assigned.assignment_id, prepare: assigned.status === 'planned',
      });
      return;
    } else {
      await saveProgress('in_progress', state.onboardingIndex + 1); state.onboardingIndex += 1;
    }
    persistAssessmentContext();
  } catch (error) {
    if (isCurrent(owner, epoch, run)) {
      if (isRetiredSpecialistError(error)) return leaveRetiredAssignment(owner, epoch, run);
      errorMessage = acquaintanceErrorMessage(error);
      if (answersStale(error) || (step.action === 'confirm' && ['ONE_REPLY_MANDATE_STALE', 'ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED'].includes(error.code))) {
        confirmedCases.clear();
        try {
          await loadAcquaintance();
          if (!isCurrent(owner, epoch, run)) return;
          if (model.readiness.status !== 'ready') return openAcquaintanceWaiting(model.readiness);
          state.onboardingIndex = resumeOnboardingIndex(model, model.onboarding);
          errorMessage = model.mandatory_complete ? ''
            : (answersStale(error) ? acquaintanceErrorMessage(error) : error.message);
        } catch {
          if (isCurrent(owner, epoch, run)) loadFailed = true;
        }
      }
      const refusalStatus = error.status || error.cause?.status;
      if (step.action === 'refresh') {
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
    if (isCurrent(owner, epoch, run)) { busy = false; if (state.currentScreen === 'onboarding') renderOnboarding({ focus: true }); }
  }
};

export const initOnboarding = () => {
  onboardingNext.addEventListener('click', () => { void advance(showGeneralHelp() ? generalHelp : null); });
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
  window.addEventListener('agent4k:assessment-context-cleared', () => {
    closeDialog(); issueDrafts.clear(); confirmedCases.clear();
    generation += 1; preparationTask?.controller.abort(); preparationTask = null;
    progressTail = Promise.resolve();
    for (const key of draftKeys) { try { window.sessionStorage.removeItem(key); } catch { /* No storage access. */ } }
    draftKeys.clear();
    model = null; answers = {}; savedAnswers = {}; scopeKey = ''; menuEntry = false;
    busy = false; loading = false; errorMessage = ''; notice = ''; preparationError = null;
  });
};
