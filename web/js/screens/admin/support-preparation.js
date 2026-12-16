import { createOperationId, fetchWithDeadline, readApiResponse } from '../../api.js';
import { escapeHtml } from '../../utils/format.js';
import { bindReportPdf } from '../../utils/report-download.js';
import { invitationLinkMessage } from './invitation-presentation.js';

const preparationReference = /^P4K-[A-F0-9]{24}$/;
const invitationReference = /^INV-[1-9][0-9]{0,18}$/;
const uuidPattern = '[A-F0-9]{8}(?:-[A-F0-9]{4}){3}-[A-F0-9]{12}';
const reportReference = new RegExp('^(?:RPT-)?(' + uuidPattern + ')$', 'i');
const recoveryId = new RegExp('^' + uuidPattern.toLowerCase() + '$');
const existingRetryPath = new RegExp('^/users/assessment/' + uuidPattern +
  '/(?:report|total|m6/' + uuidPattern + ')/retry$', 'i');
const recoveryStates = new Set(['queued', 'running', 'restored', 'failed_again', 'obsolete', 'unavailable']);
const httpReference = /^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i;
const positiveInteger = /^[1-9][0-9]*$/;
const dateFormatter = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow',
});
const states = {
  alarm: ['Проблема подготовки', 'alarm', 'error'],
  admission_denied: ['Следующая ситуация не допущена', 'Отказ допуска', 'error',
    'Материалы следующей ситуации не прошли обязательную проверку. Новое задание по этой попытке не подтверждено.'],
  failed: ['Подготовка следующей ситуации завершилась с ошибкой', 'Сбой подготовки', 'error',
    'Сохранён отказ подготовки следующей ситуации.'],
  waiting: ['Готовится следующая ситуация', 'Ожидание', 'pending',
    'Запрос на подготовку сохранён. Допуск следующей ситуации ещё не подтверждён.'],
  unconfirmed: ['Подготовка следующей ситуации', 'Исход не подтверждён', 'pending',
    'Актуального подтверждения исхода нет.'],
  result_confirmed: ['Следующая ситуация допущена', 'Результат подтверждён', 'success',
    'Сохранён допуск новой ситуации для исходного назначения. Открытие ситуации выполняется отдельным действием.'],
  invitation_unknown: ['Исход приглашения неизвестен', 'Исход неизвестен', 'pending',
    'Попытка сохранена. Приём письма почтовым сервисом пока не подтверждён.'],
  invitation_pending: ['Приглашение в очереди', 'Ожидание', 'pending',
    'Запись приглашения создана. Подтверждения отправки пока нет.'],
  invitation_accepted: ['Отправка приглашения подтверждена', 'Принято сервисом', 'success',
    'Почтовый сервис принял письмо по исходной попытке.'],
  invitation_failed: ['Приглашение не отправлено', 'Отказ отправки', 'error',
    'По исходной попытке сохранён подтверждённый отказ.'],
  report_failed: ['Отчёт не собран', 'Сбой подготовки', 'error',
    'Сбор ответов завершён. Зафиксирован сбой итоговой обработки.'],
  report_waiting: ['Отчёт готовится', 'Ожидание', 'pending',
    'Сбор ответов завершён. Подготовка отчёта выполняется.'],
  report_delayed: ['Подготовка отчёта затянулась', 'Обработка продолжается', 'pending',
    'На последнем этапе обработка занимает больше времени. Сбой не подтверждён.'],
  report_ready: ['Отчёт готов', 'Готов', 'success', 'Подтверждена сохранённая редакция отчёта.'],
  report_limited: ['Отчёт готов с ограничениями', 'Доступен с ограничениями', 'success',
    'Сохранена публикация с доступными результатами и ограничениями.'],
  report_no_result: ['Отчёт о недостаточности данных', 'Нет результата оценки', 'success',
    'Сохранена редакция с причинами отсутствия результата.'],
  report_unconfirmed: ['Подготовка отчёта', 'Исход не подтверждён', 'pending',
    'Подтверждённого исхода обработки пока нет.'],
  invitation_not_attempted: ['Приглашение создано', 'Отправка не начата', 'pending',
    'Сохранена запись приглашения.'],
};

const date = (value) => value && Number.isFinite(Date.parse(value))
  ? dateFormatter.format(new Date(value)) + ' МСК' : 'Нет подтверждённых сведений';
const numberLabel = (value) => '#' + escapeHtml(value);
const isInvitation = (model) => model.kind === 'invitation';
const isAlarm = (model) => model.status === 'alarm';
const stateFor = (model) => isInvitation(model) ? 'invitation_' + model.outcome
  : model.kind === 'report' ? 'report_' + model.state : model.state;
const presentation = (model) => states[stateFor(model)] || states.unconfirmed;
const caseCode = (value) => String(value || '').replace(/^CASE\./, '');
const knownPosition = (value) => Number.isInteger(value) && value > 0;
const positionLabel = (position, total) => position + (knownPosition(total) ? ' из ' + total : '');
const attemptLabel = (attempts) => knownPosition(attempts?.number) ? positionLabel(attempts.number, attempts.limit) : '';
const workScopeLabels = {
  current: 'Текущая работа',
  background: 'Фоновая работа',
  unknown: 'Роль работы не подтверждена',
};

const reasonLabels = {
  case_not_applicable: 'Требование применимости явно не выполнено',
  case_profile_data_insufficient: 'Недостаточно подтверждённых сведений',
  case_not_admitted: 'Ситуация не допущена',
  not_selected_by_program: 'Не выбран по правилу программы',
  targets_already_covered: 'Цели уже покрыты выбранными ситуациями',
  case_target_plan_mismatch: 'План целей отличается от требований к ситуации',
  no_selected_case_for_target: 'Цель отсутствует в принятых ситуациях',
};

function problemTitle(model) {
  if (model.kind === 'route') return 'Расхождение маршрута оценки';
  if (model.kind === 'assessment_case') {
    return model.allowed_actions || model.stage_label === 'М6' ? model.stage_label : caseCode(model.case_id) + ' · проблема AS';
  }
  if (model.kind === 'context_case') return caseCode(model.case_id) + ' · расхождение контекста';
  if (model.kind === 'deficit') return caseCode(model.case_id) + ' · дефицит данных';
  if (model.preparation_kind === 'assessment') {
    return model.state === 'failed' ? 'Подготовка первой ситуации завершилась с ошибкой' : 'Подготовка первой ситуации';
  }
  return presentation(model)[0];
}

function coverageLabel(coverage) {
  return coverage.required_target_count > 0
    ? 'Доступны ' + coverage.available_required_target_count + ' из ' + coverage.required_target_count + ' обязательных индикаторов'
    : 'В плане ' + coverage.available_target_count + ' индикаторов';
}

function queueSummary(model) {
  if (model.kind === 'assessment_case') {
    const position = knownPosition(model.position_number)
      ? 'Ситуация ' + positionLabel(model.position_number, model.route_length) : '';
    return [position, model.summary].filter(Boolean).join(' · ');
  }
  if (['deficit', 'context_case'].includes(model.kind)) return model.summary;
  if (model.kind !== 'route') return '';
  const coverage = model.coverage;
  const omitted = coverage.excluded_cases.map((item) => caseCode(item.case_id)).join(', ');
  return coverageLabel(coverage) + (omitted ? ' · Не вошли ' + omitted : '');
}

function workspaceUrl(fields = {}) {
  return '/?' + new URLSearchParams({ screen: 'admin-platform-problems', ...fields });
}

function organizationUrl(id) {
  return '/?' + new URLSearchParams({ screen: 'admin-organizations', org: id });
}

function statusBadge(state) {
  const [, label, tone] = states[state] || states.unconfirmed;
  return '<span class="support-badge is-' + tone + '">' + label + '</span>';
}

function definitions(rows) {
  return '<dl class="support-definitions">' + rows.map(([label, value]) =>
    '<div><dt>' + escapeHtml(label) + '</dt><dd>' + escapeHtml(value) + '</dd></div>').join('') + '</dl>';
}

function button(label, action, primary = false, descriptionId = '') {
  return '<button type="button" data-support-action="' + action + '" class="support-button' +
    (primary ? ' support-primary' : '') + '"' +
    (descriptionId ? ' aria-describedby="' + descriptionId + '"' : '') + '>' + label + '</button>';
}

const versionLabel = (ref) => typeof ref === 'object'
  ? [ref.code || ref.id || ref.model, ref.version, ref.path, ref.checksum].filter(Boolean).join(' · ') : ref;
const idsLabel = (ids = []) => ids.join(', ') || 'Нет';

function alarmRouteSections(coverage) {
  const excluded = coverage.excluded_cases.map((item) => {
    const criteria = (item.criteria || []).map((criterion) => typeof criterion === 'string' ? criterion : criterion.label);
    const reason = reasonLabels[item.reason_code] || item.reason_code;
    return [caseCode(item.case_id), [...new Set([item.case_version, reason, item.message, ...criteria,
      item.stage, ...(item.reasons || [])].filter(Boolean))].join(' · ')];
  });
  const differences = coverage.case_discrepancies.map((item) => [caseCode(item.case_id),
    item.planned_target_count + ' из ' + item.expected_target_count + ' целей в плане · отсутствуют ' +
    idsLabel(item.missing_target_ids) + ' · дополнительные ' + idsLabel(item.unexpected_target_ids)]);
  const caseList = (cases) => (cases || []).map((item) => [caseCode(item.case_id),
    [item.case_version, idsLabel(item.target_ids)].filter(Boolean).join(' · ')]);
  return '<section class="support-card"><h2>Покрытие целей</h2>' + definitions([
    ['Обязательные индикаторы', coverageLabel(coverage)],
    ['Уникальные цели принятого плана', coverage.available_target_count],
    ...(coverage.minimum_target_count == null ? [] : [['Минимум по программе', coverage.minimum_target_count +
      (coverage.minimum_target_count_met ? ' · выполнен' : ' · ниже минимума')]]),
    ['Отсутствующие обязательные ID', idsLabel(coverage.missing_required_target_ids)],
    ...((coverage.target_gaps || []).map((item) => [item.indicator_id, [
      reasonLabels[item.reason_code] || item.reason_code, (item.case_ids || []).map(caseCode).join(', '),
    ].filter(Boolean).join(' · ')])),
  ]) + '</section>' +
  (excluded.length ? '<section class="support-card"><h2>Невошедшие ситуации</h2>' + definitions(excluded) + '</section>' : '') +
  (differences.length ? '<section class="support-card"><h2>Расхождения в целях ситуаций</h2>' +
    definitions(differences) + '</section>' : '') +
  '<section class="support-card"><h2>Назначенная батарея</h2>' + definitions(caseList(coverage.battery_cases)) + '</section>' +
  '<section class="support-card"><h2>Принятый маршрут</h2>' +
    (coverage.selected_cases?.length ? definitions(caseList(coverage.selected_cases)) : '<p>Нет доступных ситуаций.</p>') + '</section>';
}

function alarmDeficitSections(model) {
  const sourceNames = {
    situation_condition: 'Условие ситуации',
    training_condition: 'Учебное условие',
    organization_context: 'Контекст организации',
    industry_reference: 'Отраслевой ориентир',
  };
  const basisNames = {
    stage: 'Этап основания', rule: 'Правило', model: 'Модель', receipt: 'Квитанция',
    field: 'Поле', path: 'Путь к основанию', outcome: 'Исход проверки',
  };
  const gaps = model.gaps.map((gap) => {
    const source = gap.source && [gap.source.label || sourceNames[gap.source.kind] || gap.source.kind, gap.source.ref]
      .filter(Boolean).join(' · ');
    const outcome = gap.applied ? 'Вошло в материал' : model.outcome === 'pending' ? 'Ожидает принятия материала'
      : gap.supplement ? 'Не вошло в материал' : 'Дополнение отсутствует';
    return '<section class="support-card"><h2>' + escapeHtml(gap.label) + '</h2>' + definitions([
      ...(gap.reason ? [['Причина', gap.reason]] : []),
      ['Исход дополнения', outcome],
      ...(gap.supplement ? [['Дополнение', gap.supplement]] : []),
      ...(gap.material_id ? [['Материал', gap.material_id]] : []),
      ...(source ? [['Источник', source]] : []),
      ...Object.entries(gap.basis || {}).map(([key, value]) => [basisNames[key], versionLabel(value)]),
    ]) + '</section>';
  }).join('');
  const selection = model.selection || {};
  return gaps + (selection.status ? '<section class="support-card"><h2>Решение M7</h2>' + definitions([
    ['Исход подбора', reasonLabels[selection.reason_code] || selection.reason_code || selection.status],
    ...(selection.stage ? [['Этап', selection.stage]] : []),
    ...(selection.decision_id ? [['Идентификатор решения', selection.decision_id]] : []),
    ...(selection.replacement_case_id ? [['Замена', [caseCode(selection.replacement_case_id),
      selection.replacement_case_version].filter(Boolean).join(' · ')]] : []),
  ]) + '</section>' : '');
}

const contextStages = { selection: 'Подбор рабочей задачи', materials: 'Проверка материалов перед выдачей' };
const contextConclusions = {
  contradiction: 'Прямое противоречие',
  insufficient_context: 'Недостаточно данных',
  passport_uncertainty: 'Требуется методический разбор паспорта',
};

function contextCaseSections(model) {
  const { finding, receipt, selected, history } = model;
  const cite = ({ path, quote }) => path + ' · «' + quote + '»';
  const sources = receipt.sources || {};
  const contextNames = { user_context: 'Контекст участника', organization_context: 'Контекст организации',
    role_profile: 'Ролевой профиль' };
  const passport = sources.passport?.passport;
  const sourceVersions = [
    ...(passport?.file ? [['Источник паспорта', passport.file + ' · ' + (passport.pointer || '')]] : []),
    ...Object.entries(sources.context?.sources || {}).map(([key, id]) => [contextNames[key] || key, 'Версия #' + id]),
  ];
  const timeline = history.map((entry) => entry.finding ? [
    [contextStages[entry.receipt.stage], date(entry.at)].filter(Boolean).join(' · '),
    [contextConclusions[entry.finding.kind], entry.receipt.candidate_checksum, entry.finding.consequence]
      .filter(Boolean).join(' · '),
  ] : [[entry.selected.replacement ? 'Замена ситуации' : 'Выбор версии', date(entry.at)].filter(Boolean).join(' · '),
    [entry.selected.checksum, entry.situation_id].filter(Boolean).join(' · ')]);
  return '<section class="support-card"><h2>' + escapeHtml(contextConclusions[finding.kind]) + '</h2>' + definitions([
    ['Этап обнаружения', contextStages[receipt.stage]],
    ['Предпосылка', finding.premise],
    ['Требование паспорта', cite(finding.requirement)],
    ...sourceVersions,
    ...finding.evidence.map((source) => ['Фрагмент основания', cite(source)]),
    ...(finding.checked.length ? [['Проверенные источники', finding.checked.join(', ')]] : []),
    ...finding.alternatives.map((alternative) => ['Проверенный вариант', alternative]),
    ['Последствие', finding.consequence],
    ...(receipt.candidate_checksum ? [['Снимок проверенных материалов', receipt.candidate_checksum]] : []),
    ...(selected && selected.checksum !== receipt.candidate_checksum
      ? [['Снимок выбранной версии', selected.checksum]] : []),
    ...(model.current_situation_id && model.current_situation_id !== model.situation_id
      ? [['Текущая ситуация', model.current_situation_id]] : []),
  ]) + '</section><section class="support-card"><h2>История находки</h2>' + definitions(timeline) + '</section>';
}

function assessmentRetryAction(model, action) {
  if (action?.method !== 'POST' || typeof action.path !== 'string' || typeof action.label !== 'string') return null;
  if (existingRetryPath.test(action.path)) return { path: action.path, label: action.label };
  if (model.kind !== 'assessment_case' || !action.target) return null;

  const { problem_reference, work_id, situation_id, action_id = null, failure_version } = action.target;
  const isId = (value) => typeof value === 'string' && recoveryId.test(value);
  if (!isId(model.assessment_id) || !isId(work_id) || !isId(situation_id) || (action_id !== null && !isId(action_id)) ||
      !preparationReference.test(problem_reference) || problem_reference !== model.reference || situation_id !== model.situation_id ||
      !Number.isSafeInteger(failure_version) || failure_version <= 0 ||
      action.path !== `/users/assessment/${model.assessment_id}/work/${work_id}/retry`) return null;

  return {
    path: action.path, label: action.label,
    target: { problem_reference, work_id, situation_id, action_id, failure_version },
    warning: typeof action.warning === 'string' ? action.warning : '',
  };
}

function confirmsAssessmentRetry(receipt, assessmentId, request) {
  return receipt?.status === 'queued' && receipt.assessment_id === assessmentId &&
    receipt.request_id === request.request_id && receipt.work_id === request.work_id &&
    receipt.situation_id === request.situation_id && receipt.action_id === request.action_id &&
    receipt.failure_version === request.failure_version && typeof receipt.queued_at === 'string' &&
    Number.isFinite(Date.parse(receipt.queued_at));
}

function assessmentAlarmSections(model, recovery) {
  const diagnosis = model.diagnosis || {};
  const attempt = attemptLabel(diagnosis.attempts);
  const workScope = workScopeLabels[diagnosis.work_scope];
  const labels = { failed: 'Сбой зарегистрирован', recovering: 'Обработка возобновлена',
    resolved: 'Проблема закрыта', superseded: 'Шаг больше не нужен', repair_required: 'Требуется исправление',
    admitted_with_context_issue: 'Ситуация допущена с замечанием' };
  const events = (model.history || []).map((entry) => {
    const event = entry.diagnosis || {};
    return [
      entry.outcome_label || labels[entry.outcome] || 'Изменение состояния',
      [date(entry.occurred_at), knownPosition(entry.position_number)
        ? 'Ситуация ' + positionLabel(entry.position_number, model.route_length) : '',
      event.reason, event.error_code, attemptLabel(event.attempts)].filter(Boolean).join(' · '),
    ];
  });
  const jobs = (diagnosis.work || []).map((work) => [
    [work.case_id, work.indicator_id].filter(Boolean).join(' · '),
    [work.error_code, work.work_id].filter(Boolean).join(' · '),
  ]);
  return '<section class="support-card"><h2>Диагностика Assessment</h2>' + definitions([
    ...(model.assessment_id ? [['Assessment', model.assessment_id]] : []),
    ...(model.situation_id ? [['AS', model.situation_id]] : []),
    ['Этап', model.stage_label || 'Этап не подтверждён'],
    ['Причина', diagnosis.reason || model.summary || 'Причину установить не удалось'],
    ...(typeof recovery?.reason === 'string' && recovery.reason ? [['Сведения о восстановлении', recovery.reason]] : []),
    ...(diagnosis.consequence ? [['Последствие', diagnosis.consequence]] : []),
    ...(diagnosis.saved ? [['Что сохранилось', diagnosis.saved]] : []),
    ...(diagnosis.error_code ? [['Внутренний код', diagnosis.error_code]] : []),
    ...(diagnosis.package ? [['Пакет', versionLabel(diagnosis.package)]] : []),
    ...(diagnosis.occurred_at ? [['Время сбоя', date(diagnosis.occurred_at)]] : []),
    ...(attempt ? [['Попытка в серии', attempt]] : []),
    ...(diagnosis.http_status ? [['HTTP', diagnosis.http_status]] : []),
    ...(diagnosis.work_id ? [['Работа', diagnosis.work_id]] : []),
    ...(workScope ? [['На момент сбоя', workScope]] : []),
    ...jobs,
  ]) + (events.length ? '<h2>История проблемы</h2>' + definitions(events) : '') + '</section>';
}

function alarmHtml(model, queueUrl, handoffUrl, stale) {
  const byReference = (reference) => workspaceUrl({ org: model.organization_id, issue: reference });
  const versionNames = { program: 'Программа', battery: 'Батарея', rules: 'Правила', model: 'Модель', catalog: 'Каталог' };
  const route = model.kind === 'route';
  const assessment = model.kind === 'assessment_case';
  const recovery = assessment && recoveryStates.has(model.recovery?.state) && typeof model.recovery.label === 'string'
    ? model.recovery : null;
  const actions = stale || !Array.isArray(model.operator_actions) ? [] : model.operator_actions.flatMap((item, index) => {
    const action = assessmentRetryAction(model, item);
    return action ? [{ ...action, id: 'assessment-retry-' + index }] : [];
  });
  return '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">' + escapeHtml(problemTitle(model)) + '</h1>' +
    '<p>' + escapeHtml(recovery?.label || model.outcome_label) + '</p></div>' +
    (recovery || model.active === false ? '' : assessment
      ? '<span class="support-badge ' + (model.outcome === 'recovering' ? 'is-pending">Обработка возобновлена' : 'is-error">Требуется внимание') + '</span>'
      : statusBadge('alarm')) + '</header>' +
    '<div class="support-actions"><a class="support-button support-primary" href="' + escapeHtml(handoffUrl) +
    '">Подготовить передачу</a>' + button('Проверить состояние', 'check') +
    actions.map((action) => button(escapeHtml(action.label), action.id, false,
      action.warning ? action.id + '-warning' : '')).join('') + '</div>' +
    actions.filter((action) => action.warning).map((action) =>
      '<p class="support-notice" id="' + action.id + '-warning">' + escapeHtml(action.warning) + '</p>').join('') +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid">' + (assessment ? assessmentAlarmSections(model, recovery)
      : route ? alarmRouteSections(model.coverage) : model.kind === 'context_case'
      ? contextCaseSections(model) : alarmDeficitSections(model)) +
    '<section class="support-card"><h2>Сведения для поиска</h2>' + definitions([
      ['Номер проблемы', model.reference],
      ...(model.preparation_reference ? [['Код подготовки', model.preparation_reference]] : []),
      ['Назначение', '#' + model.assignment_id],
      ['Организация', '#' + model.organization_id],
      ...(model.cycle_id ? [['Cycle', model.cycle_id]] : []),
      ...(model.questionnaire_revision_id ? [['Редакция ответов', model.questionnaire_revision_id]] : []),
      ...(model.case_id ? [['Ситуация', [caseCode(model.case_id), model.case_version].filter(Boolean).join(' · ')]] : []),
      ...(assessment ? [
        ['Позиция на момент сбоя', knownPosition(model.position_number)
          ? positionLabel(model.position_number, model.route_length) : 'Позиция не подтверждена'],
        ['Текущая позиция', knownPosition(model.current_position_number)
          ? positionLabel(model.current_position_number, model.route_length) : 'Позиция не подтверждена'],
      ] : model.position ? [['Позиция', model.position]] : []),
      ...(model.situation_id ? [['Экземпляр ситуации', model.situation_id]] : []),
      ...(model.decision_id ? [['Решение M7', model.decision_id]] : []),
      ...(!assessment && model.stage_label ? [['Последний этап подготовки', model.stage_label]] : []),
      ...Object.entries(model.versions || {}).map(([name, value]) => [versionNames[name], versionLabel(value)]),
      ['Последний сохранённый факт', date(model.last_confirmed_at)],
    ]) + '<div class="support-actions"><a class="support-button" href="' +
    escapeHtml(organizationUrl(model.organization_id)) + '">К организации</a>' +
    (model.preparation_reference ? '<a class="support-button" href="' +
      escapeHtml(byReference(model.preparation_reference)) + '">Подготовка</a>' : '') +
    (model.route_alarm_reference ? '<a class="support-button" href="' +
      escapeHtml(byReference(model.route_alarm_reference)) + '">Расхождение маршрута</a>' : '') +
    '</div></section></div>';
}

function queueHtml({ items, next_before: nextBefore }, queueFields, before, queueKind) {
  const rows = items.map((item) =>
    '<tr><td><a class="support-link support-row-title" href="' +
      escapeHtml(workspaceUrl({ ...queueFields, issue: item.reference })) + '">' +
      escapeHtml(problemTitle(item)) + '</a><div class="support-muted">' +
      escapeHtml(item.reference) + '</div></td>' +
    '<td data-label="Организация">' + numberLabel(item.organization_id) + '</td>' +
    '<td data-label="Состояние">' + (item.active === false ? '' : statusBadge(stateFor(item))) +
      (isAlarm(item) ? '<div>' + escapeHtml(item.outcome_label) + '</div>' : '') + '</td>' +
    '<td data-label="Наблюдение">' +
      (isAlarm(item) ? '<div>' + escapeHtml(queueSummary(item)) + '</div>' : '') +
      '<div class="support-muted">' + escapeHtml(date(item.last_confirmed_at)) + '</div></td></tr>').join('');
  const paging = [
    before ? '<a class="support-link" href="' + escapeHtml(workspaceUrl(queueFields)) +
      '">К новым случаям</a>' : '',
    nextBefore ? '<a class="support-link" href="' + escapeHtml(workspaceUrl({
      ...queueFields, before: nextBefore,
    })) + '">Более ранние случаи</a>' : '',
  ].join('');
  return (rows ? '<table class="support-table"><thead><tr><th scope="col">Проблема</th>' +
    '<th scope="col">Организация</th><th scope="col">Состояние</th><th scope="col">Наблюдение</th>' +
    '</tr></thead><tbody>' + rows + '</tbody></table>' :
    '<p class="support-empty">' + (queueFields.history ? 'Исправленных находок пока нет.' : {
      invitation: 'Приглашений с неизвестным исходом нет.',
      report: 'Затянувшейся обработки и подтверждённых сбоев подготовки отчётов нет.',
      preparation: 'Неразрешённых сбоев подготовки следующей ситуации нет.',
    }[queueKind]) + '</p>') +
    (paging ? '<nav class="support-actions" aria-label="Страницы очереди">' + paging + '</nav>' : '');
}

function invitationHtml(model, queueUrl, handoffUrl, stale, readFailure) {
  const [title, , , fact] = presentation(model);
  const link = invitationLinkMessage(model.link_status, date(model.expires_at));
  const history = [
    ['Создана попытка', date(model.started_at)],
    ...(model.sent_at ? [['Письмо принято сервисом', date(model.sent_at)]] : []),
    ...(model.used_at ? [['Ссылка использована', date(model.used_at)]] : []),
    ...(model.link_status === 'expired' ? [['Срок ссылки истёк', date(model.expires_at)]] : []),
  ];
  return '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">' + title + '</h1>' +
    '<p>Проверка исходной попытки персонального приглашения.</p></div>' +
    statusBadge(stale ? 'invitation_unknown' : stateFor(model)) + '</header>' +
    '<div class="support-actions"><a class="support-button support-primary" href="' +
    escapeHtml(handoffUrl) + '">Подготовить передачу</a>' + button('Проверить отправку', 'check') + '</div>' +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid"><section class="support-card"><h2>Наблюдаемое поведение</h2>' +
    definitions([
      ['Исход отправки', fact],
      ['Состояние ссылки', link],
      ['Время последнего сохранённого факта', date(model.last_confirmed_at)],
      ['Время последнего успешного чтения', date(model.read_at)],
      ['Доступное действие', 'Проверить отправку по той же записи.'],
    ]) + '</section><section class="support-card"><h2>Сведения для поиска</h2>' +
    definitions([
      ['Номер попытки приглашения', model.reference],
      ['Назначение', model.assignment_ref || 'См. сохранённую запись'],
      ['Источник состояния', model.source],
      ['Категория исхода', model.reason_code],
      ...(readFailure?.status ? [['Ошибка запроса чтения', 'HTTP ' + readFailure.status]] : []),
      ...(readFailure?.code ? [['Код обращения · запрос чтения', readFailure.code]] : []),
    ]) + '</section><section class="support-card"><h2>Что видят в продукте</h2>' +
    definitions([
      ['Администратор организации', 'Автор может проверить исход исходной попытки в карточке участника.'],
      ['Ссылка участника', link],
    ]) + '</section><section class="support-card"><h2>Ход операции</h2>' + definitions(history) +
    '<a class="support-button" href="' + escapeHtml(organizationUrl(model.organization_id)) + '">К организации</a>' +
    '</section></div>';
}

function problemHtml(model, queueUrl, handoffUrl, stale) {
  const [, , , fact] = presentation(model);
  const first = model.preparation_kind === 'assessment';
  const ordinal = first ? 'первой' : 'следующей';
  const observed = model.stage_label || 'Этап не подтверждён';
  const previous = Number.isInteger(model.previous_position) && model.previous_position > 0
    ? 'Ситуация ' + model.previous_position + ' завершена. ' : '';
  const elapsed = [
    ['Запрос сохранён', date(model.started_at)],
    ...(model.stage_at ? [[observed, date(model.stage_at)]] : []),
    [model.result_confirmed_at ? 'Допуск подтверждён' : 'Последний подтверждённый факт',
      date(model.result_confirmed_at || model.last_confirmed_at)],
  ];
  return '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">' + escapeHtml(problemTitle(model)) + '</h1>' +
    '<p>Подготовка ' + ordinal + ' ситуации в назначении ' + numberLabel(model.assignment_id) + '.</p></div>' +
    statusBadge(stale ? 'unconfirmed' : model.state) + '</header>' +
    '<div class="support-actions"><a class="support-button support-primary" href="' +
    escapeHtml(handoffUrl) + '">Подготовить передачу</a>' + button('Проверить состояние', 'check') + '</div>' +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid"><section class="support-card"><h2>Наблюдаемое поведение</h2>' +
    definitions([
      ['Последний подтверждённый факт', model.state === 'unconfirmed' ? observed : previous +
        (first ? fact.replaceAll('следующей', 'первой').replaceAll('новой', 'первой') : fact)],
      ['Ожидаемое поведение', 'После допуска ' + (first ? 'первую' : 'следующую') + ' ситуацию можно открыть.'],
      ['Время подтверждённого факта', date(model.last_confirmed_at)],
      ['Время последнего успешного чтения', date(model.read_at)],
      ['Доступное действие', 'Проверить состояние той же подготовки.'],
    ]) + '</section><section class="support-card"><h2>Сведения для поиска</h2>' +
    definitions([
      ['Номер подготовки и номер случая', model.reference],
      ['Поколение назначения', '#' + model.assignment_id],
      ['Последний этап', observed],
      ['Источник', model.stage_source ? model.source + ' · ' + model.stage_source : model.source],
      ...(model.failure_class ? [['Класс отказа', model.failure_class]] : []),
      ...(model.result_source ? [['Источник подтверждения допуска', model.result_source]] : []),
      ...(model.context_review_errors || []).map(({ stage, step, category }) => [
        'Технический сбой проверки контекста', [contextStages[stage], step, category].filter(Boolean).join(' · '),
      ]),
    ]) + '<p class="support-muted">Инженерный поиск принимает этот номер подготовки.</p></section>' +
    '<section class="support-card"><h2>Что видят в продукте</h2>' +
    definitions([
      ['Участник', model.state === 'admission_denied'
        ? 'Материалы ' + ordinal + ' ситуации не прошли обязательную проверку. В подробностях доступен номер подготовки.'
        : 'Номер подготовки в подробностях состояния оценки.'],
      ['Администратор организации', 'При сбое карточка участника показывает номер случая и действие «Проверить состояние».'],
    ]) + '</section><section class="support-card"><h2>Ход операции</h2>' +
    definitions(elapsed) + '<a class="support-button" href="' +
    escapeHtml(organizationUrl(model.organization_id)) + '">К организации</a></section></div>';
}

function reportHtml(model, queueUrl, handoffUrl, stale, operation) {
  const [title, , , fact] = presentation(model);
  const missing = model.report_status === 'not_found';
  const canRead = !stale && model.report_access === 'allowed';
  const canRecover = !stale && !operation && model.recovery_revision;
  const reportUrl = '/?' + new URLSearchParams({ screen: 'report', cycle_id: model.cycle_id,
    report_id: model.report_id, report_access: 'customer' });
  const results = { saved: 'Результаты сохранены', failed: 'Обработка завершилась с ошибкой',
    not_confirmed: 'Наличие сохранённых Results пока не подтверждено' };
  const access = missing ? 'Выбранная редакция не найдена для этого Cycle.' :
    model.report_access === 'denied' ? 'Для текущей роли открытие отчёта недоступно.' :
    model.report_openable ? 'Выбранная редакция сохранена.' :
      model.report_id ? 'Сохранена техническая редакция. Открытие и PDF недоступны.' :
        'Сохранённый отчёт пока отсутствует.';
  return '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">' + (missing ? 'Редакция отчёта не найдена' : title) + '</h1>' +
    '<p>Подготовка отчёта по завершённой оценке.</p></div>' +
    statusBadge(stateFor(model)) + '</header>' +
    '<div class="support-actions"><a class="support-button support-primary" href="' +
    escapeHtml(handoffUrl) + '">Подготовить передачу</a>' + button('Проверить состояние', 'check') + '</div>' +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid"><section class="support-card"><h2>Наблюдаемое поведение</h2>' +
    definitions([
      ['Последний подтверждённый факт', fact],
      ['Обработка Results', results[model.results_status]],
      ['Этап', model.stage_label],
    ]) + '</section><section class="support-card"><h2>Сведения для поиска</h2>' +
    definitions([
      ['Cycle', model.cycle_id],
      ['Номер подготовки', model.preparation_reference],
      ['Версия Results', model.results_revision_id || 'Отсутствует'],
      ['Report', model.report_id || model.requested_report_id || 'Отсутствует'],
      ...(model.report_id ? [
        ['Редакция Report', '№' + model.report_revision],
        ['Версия Results этой редакции', model.report_results_revision_id],
      ] : []),
    ]) + '</section><section class="support-card"><h2>Что доступно в продукте</h2>' +
    '<p>' + escapeHtml(access) + '</p>' +
    (canRead ? '<div class="support-actions">' +
      (operation === 'pdf' ? '' : '<a class="support-button" href="' + escapeHtml(reportUrl) + '">' +
        (operation === 'open' ? 'Повторить открытие' : 'Открыть отчёт') + '</a>') +
      (operation === 'open' ? '' : button(operation === 'pdf' ? 'Повторить скачивание PDF' : 'Скачать PDF', 'pdf')) +
      '</div><p class="report-pdf-status" data-support-pdf-status role="status"></p>' : '') +
    (canRecover ? '<div class="support-actions">' + button('Запросить восстановление обработки', 'recover') +
      '</div><p class="support-muted">Инженерное восстановление использует сохранённые данные этого Cycle.</p>' : '') +
    '</section><section class="support-card"><h2>Ход операции</h2>' +
    definitions([
      ['Сбор ответов завершён', date(model.collection_closed_at)],
      ['Последний сохранённый факт', date(model.last_confirmed_at)],
      ['Последнее успешное чтение', date(model.read_at)],
    ]) + '<a class="support-button" href="' + escapeHtml(organizationUrl(model.organization_id)) + '">К организации</a>' +
    '</section></div>';
}

function handoffHtml(model, problemUrl, packet) {
  return '<a class="support-link" href="' + escapeHtml(problemUrl) + '">← К карточке проблемы</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">Передача разработчику</h1>' +
    '<p>' + escapeHtml(problemTitle(model)) + '</p></div></header>' +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid"><section class="support-card"><h2>Обезличенные сведения</h2>' +
    '<p>Скопируйте текст и передайте его через рабочий канал команды.</p>' +
    '<div class="support-actions">' + button('Скопировать сведения', 'copy', true) + '</div>' +
    '<p class="support-copy-status" data-support-copy-status role="status"></p>' +
    '<pre class="support-packet" tabindex="0" aria-label="Текст передачи">' + escapeHtml(packet) + '</pre></section>' +
    '<section class="support-card"><h2>Порядок разбора</h2><p>Разработчик ищет исходную попытку по ' +
    (isInvitation(model) ? 'номеру приглашения и организации' : model.kind === 'report' ? 'Cycle и номеру подготовки'
      : model.kind === 'assessment_case' ? 'номеру проблемы' : 'номеру подготовки') +
    ' в закрытой диагностике. Текущий статус можно проверить в карточке этого случая.</p></section></div>';
}

const addressWithoutView = (params) => {
  const address = new URLSearchParams(params);
  address.delete('view');
  address.delete('ui');
  address.sort();
  return address.toString();
};

export function mountPreparationProblems(root, { isCurrent, isRouteCurrent, signal }) {
  const params = new URLSearchParams(window.location.search);
  const reference = (params.get('issue') || '').trim().toUpperCase();
  const positive = (key) => {
    const value = params.get(key) || '';
    return positiveInteger.test(value) && Number.isSafeInteger(Number(value)) ? value : '';
  };
  const organization = positive('org');
  const before = positive('before');
  const invitationCase = invitationReference.test(reference);
  const cycleId = reportReference.exec(reference)?.[1].toLowerCase();
  const reportCase = Boolean(cycleId);
  const isPreparation = preparationReference.test(reference);
  const queueKind = reportCase || (!invitationCase && !isPreparation && params.get('kind') === 'report') ? 'report'
    : invitationCase || (!isPreparation && params.get('kind') === 'invitation') ? 'invitation' : 'preparation';
  const endpoint = '/users/admin/support/' + { invitation: 'invitations', preparation: 'preparation', report: 'reports' }[queueKind];
  const history = queueKind === 'preparation' && params.get('history') === '1';
  const queueFields = { ...(history ? { history: '1' } : {}), ...(organization ? { org: organization } : {}),
    ...(queueKind === 'preparation' ? {} : { kind: queueKind }) };
  const exactReport = params.get('report_id') || '';
  let reportId = reportCase && new RegExp('^' + uuidPattern + '$', 'i').test(exactReport) ? exactReport.toLowerCase() : '';
  const invalidReportId = reportCase && params.has('report_id') && !reportId;
  const operation = reportId && ['pdf', 'open'].includes(params.get('operation')) ? params.get('operation') : '';
  const reportFields = () => ({ ...(reportId ? { report_id: reportId } : {}), ...(operation ? { operation } : {}) });
  const caseFields = () => ({ ...queueFields, issue: reference, ...reportFields() });
  const checkLabel = invitationCase ? 'Проверить отправку' : 'Проверить состояние';
  const activeTitle = reportCase ? 'Подготовка отчёта'
    : invitationCase ? 'Проверка приглашения' : 'Подготовка следующей ситуации';
  const queueUrl = workspaceUrl(queueFields);
  const content = document.createElement('div');
  root.replaceChildren(content);
  const active = () => !signal.aborted && root.contains(content) && isCurrent() && isRouteCurrent();
  let view = params.get('view') === 'handoff' ? 'handoff' : 'problem';
  let model = null;
  let stale = false;
  let pending = false;
  let readFailure = null;
  let recoveryRequest = null;
  let assessmentRecoveryRequest = null;
  let recovering = false;

  const packet = () => model.handoff_text + (invitationCase && readFailure?.code
    ? '\nКод обращения (запрос чтения): ' + readFailure.code : '') +
    (operation ? '\nВыбранная операция: ' + (operation === 'pdf' ? 'выгрузка PDF' : 'открытие отчёта') : '');

  const feedback = (message) => {
    const status = content.querySelector('[data-support-feedback]');
    if (status) status.textContent = message;
  };
  const renderProblem = (message = '') => {
    const problemUrl = workspaceUrl(caseFields());
    const handoffUrl = workspaceUrl({ ...caseFields(), view: 'handoff' });
    content.innerHTML = view === 'handoff' ? handoffHtml(model, problemUrl, packet())
      : reportCase ? reportHtml(model, queueUrl, handoffUrl, stale, operation)
        : invitationCase ? invitationHtml(model, queueUrl, handoffUrl, stale, readFailure)
          : isAlarm(model) ? alarmHtml(model, queueUrl, handoffUrl, stale) : problemHtml(model, queueUrl, handoffUrl, stale);
    const pdf = content.querySelector('[data-support-action="pdf"]');
    if (pdf) bindReportPdf(pdf, {
      status: content.querySelector('[data-support-pdf-status]'), isCurrent: active,
      url: '/users/admin/m8-access/reports/' + encodeURIComponent(model.report_id) + '/pdf',
      filename: '4k-report-' + model.report_id + '.pdf',
    });
    feedback(message || (stale ? 'Не удалось обновить состояние. Показан последний подтверждённый факт.' :
      !reportCase && model.state === 'unconfirmed' ? 'Актуального сигнала о ходе подготовки нет.' : ''));
  };
  const readProblem = async (trigger, updated = 'Состояние исходной операции обновлено.') => {
    if (!active() || pending || recovering) return;
    pending = true;
    const refocus = document.activeElement === trigger;
    if (trigger) trigger.setAttribute('aria-disabled', 'true');
    feedback('Проверяем состояние…');
    try {
      const path = endpoint + '/' + encodeURIComponent(cycleId || reference);
      const lookup = reportId ? '?' + new URLSearchParams({ report_id: reportId }) : '';
      const candidate = await readApiResponse(await fetchWithDeadline(path + lookup,
        { credentials: 'same-origin', cache: 'no-store', signal }, 10000), 'Не удалось проверить состояние.');
      if (!active()) return;
      if (!candidate?.handoff_text || (reportCase
        ? candidate.cycle_id !== cycleId || (reportId && candidate.report_id !== reportId && candidate.report_status !== 'not_found')
        : candidate.reference !== reference)) throw new Error('Invalid support response');
      model = candidate;
      if (reportCase && !reportId && model.report_openable) {
        reportId = model.report_id;
        if (reportId) {
          const url = new URL(window.location.href);
          url.searchParams.set('report_id', reportId);
          window.history.replaceState(window.history.state, '', url);
        }
      }
      stale = false;
      renderProblem(trigger ? updated : '');
    } catch (error) {
      if (!active()) return;
      if ([401, 403, 404].includes(error?.status)) model = null;
      if (invitationCase) readFailure = {
        status: Number.isInteger(error?.status) && error.status >= 400 && error.status <= 599 ? error.status : null,
        code: httpReference.test(error?.requestId || '') ? error.requestId : null,
      };
      stale = true;
      if (model) renderProblem();
      else {
        const message = error?.status === 404 ? 'Случай с таким номером не найден.' :
          [401, 403].includes(error?.status) ? 'Доступ к случаю недоступен.' : 'Не удалось прочитать состояние.';
        content.innerHTML = '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
          '<h1 id="platform-problems-title" tabindex="-1">' + activeTitle + '</h1>' +
          '<p class="support-notice" role="status">' + message +
          (readFailure?.code ? ' Код обращения: ' + escapeHtml(readFailure.code) : '') + '</p>' +
          ([401, 403, 404].includes(error?.status) ? '' : button(checkLabel, 'check'));
      }
    } finally {
      pending = false;
      if (refocus && active() && (document.activeElement === trigger || document.activeElement === document.body)) {
        (content.querySelector('[data-support-action="check"]') || content.querySelector('h1'))?.focus({ preventScroll: true });
      }
    }
  };

  const readQueue = async () => {
    const target = content.querySelector('[data-support-list]');
    const filters = new URLSearchParams();
    if (organization) filters.set('organization_id', organization);
    if (before) filters.set('before', before);
    if (history) filters.set('history', 'true');
    target.innerHTML = '<p class="support-empty" role="status">Загружаем проблемы…</p>';
    try {
      const response = await fetchWithDeadline(endpoint + (filters.size ? '?' + filters : ''),
        { credentials: 'same-origin', cache: 'no-store', signal }, 10000);
      const data = await readApiResponse(response, 'Не удалось загрузить проблемы.');
      if (!active()) return;
      if (!Array.isArray(data?.items)) throw new Error('Invalid preparation list');
      target.innerHTML = queueHtml(data, queueFields, before, queueKind);
    } catch (error) {
      if (!active()) return;
      const denied = [401, 403].includes(error?.status);
      target.innerHTML = '<p class="support-notice" role="status">' +
        (denied ? 'Доступ к очереди недоступен.' : 'Не удалось загрузить проблемы.') + '</p>' +
        (denied ? '' : button('Повторить чтение', 'queue'));
    }
  };

  const recover = async (control) => {
    if (!reportCase || pending || recovering || stale || operation || !model?.recovery_revision) return;
    const revision = model.recovery_revision;
    if (recoveryRequest?.revision !== revision) recoveryRequest = { revision, key: crypto.randomUUID() };
    recovering = true;
    control.setAttribute('aria-disabled', 'true');
    feedback('Отправляем запрос на восстановление…');
    let message;
    try {
      const response = await fetchWithDeadline('/users/admin/assessment/m8/cycles/' + cycleId + '/processing-recovery',
        { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ idempotency_key: recoveryRequest.key, expected_pipeline_revision: revision }) }, 10000);
      await readApiResponse(response, 'Не удалось подтвердить запрос.');
      message = 'Запрос на восстановление принят. Проверьте состояние обработки.';
    } catch (error) {
      message = [401, 403].includes(error.status) ? 'Служебное восстановление недоступно текущей роли.'
        : error.status === 409 ? 'Условия восстановления изменились. Состояние проверено заново.'
          : 'Не удалось подтвердить запрос на восстановление. Состояние проверено заново.';
    } finally {
      recovering = false;
    }
    if (active()) await readProblem(control, message);
  };

  const retryAssessment = async (control, index) => {
    if (!active() || pending || recovering || stale) return;
    const action = assessmentRetryAction(model, model?.operator_actions?.[index]);
    if (!action) return;

    const assessmentId = model.assessment_id;
    let request = null;
    if (action.target) {
      const signature = JSON.stringify([assessmentId, action.target]);
      if (assessmentRecoveryRequest?.signature !== signature) {
        assessmentRecoveryRequest = { signature, body: { ...action.target, request_id: createOperationId() } };
      }
      request = assessmentRecoveryRequest.body;
    }
    const send = async () => {
      const response = await fetchWithDeadline(action.path, { method: 'POST', credentials: 'same-origin', signal,
        ...(request ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request) } : {}),
      }, 10000);
      const result = await readApiResponse(response, 'Не удалось подтвердить повтор.');
      if (request && !confirmsAssessmentRetry(result?.recovery_receipt, assessmentId, request)) {
        throw new Error('Квитанция повтора не подтверждена.');
      }
    };

    recovering = true;
    control.setAttribute('aria-disabled', 'true');
    feedback('Отправляем запрос на повтор…');
    let message = 'Повтор поставлен в очередь.';
    try {
      await send().catch((error) => {
        if (!request || !active() || (error.status && !error.outcomeUnknown)) throw error;
        feedback('Проверяем квитанцию повтора…');
        return send();
      });
    } catch (error) {
      message = error.status === 409 ? 'Состояние работы изменилось. Карточка обновлена.'
        : 'Не удалось подтвердить повтор. Проверяем состояние карточки.';
    } finally {
      recovering = false;
    }
    if (active()) await readProblem(control, message);
  };

  content.addEventListener('click', async (event) => {
    if (!active()) return;
    const control = event.target.closest('[data-support-action]');
    if (control?.dataset.supportAction === 'check') void readProblem(control);
    if (control?.dataset.supportAction === 'recover') void recover(control);
    if (control?.dataset.supportAction === 'queue') void readQueue();
    const assessmentRetry = /^assessment-retry-(\d+)$/.exec(control?.dataset.supportAction || '');
    if (assessmentRetry) void retryAssessment(control, Number(assessmentRetry[1]));
    if (control?.dataset.supportAction === 'copy' && model) {
      const status = content.querySelector('[data-support-copy-status]');
      try {
        await navigator.clipboard.writeText(packet());
        status.textContent = 'Сведения скопированы.';
      } catch {
        status.textContent = 'Не удалось скопировать автоматически. Выделите текст и скопируйте его вручную.';
      }
    }
  });

  if (invalidReportId) {
    content.innerHTML = '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
      '<h1 id="platform-problems-title">Не удалось выбрать редакцию отчёта</h1>' +
      '<p class="support-notice" role="status">Укажите корректный идентификатор Report.</p>';
    return;
  }
  if (isPreparation || invitationCase || reportCase) {
    content.innerHTML = '<h1 id="platform-problems-title">' + activeTitle + '</h1>' +
      '<p class="support-notice" data-support-feedback role="status"></p>';
    void readProblem();
    // Keep the last confirmed facts, including read failures, across the two views of this case.
    return (nextRouteIsCurrent) => {
      if (!model || !isCurrent() || pending || recovering) return false;
      const next = new URLSearchParams(window.location.search);
      const nextView = next.get('view') === 'handoff' ? 'handoff' : 'problem';
      const nextAddress = addressWithoutView(next);
      const caseAddress = new URL(workspaceUrl(caseFields()), window.location.href).searchParams;
      if (nextView === view ||
          (nextAddress !== addressWithoutView(caseAddress) && nextAddress !== addressWithoutView(params))) return false;
      isRouteCurrent = nextRouteIsCurrent;
      view = nextView;
      renderProblem();
      content.querySelector('h1')?.focus();
      return true;
    };
  }

  const scope = organization ? { org: organization } : {};
  const queueLink = (label, kind) => '<a class="support-link" href="' +
    escapeHtml(workspaceUrl(kind === 'preparation' ? scope : { ...scope, kind })) + '"' +
    (kind === queueKind ? ' aria-current="page"' : '') + '>' + label + '</a>';
  content.innerHTML = '<header class="support-heading"><div><h1 id="platform-problems-title">Проблемы</h1>' +
    '<p>Найдите случай по организации, номеру подготовки, приглашению или Cycle.</p></div></header>' +
    '<nav class="support-actions support-problem-types" aria-label="Типы проблем">' +
    queueLink('Подготовка ситуаций', 'preparation') + queueLink('Приглашения', 'invitation') + queueLink('Отчёты', 'report') + '</nav>' +
    '<section class="support-card"><form method="get" action="/" class="support-filter">' +
    '<input type="hidden" name="screen" value="admin-platform-problems">' +
    (queueKind !== 'preparation' ? '<input type="hidden" name="kind" value="' + queueKind + '">' : '') +
    (history ? '<input type="hidden" name="history" value="1">' : '') +
    '<label>Поиск<input type="search" name="issue" ' +
    'placeholder="P4K-…, INV-… или Cycle" title="Номер подготовки, приглашения или Cycle" autocomplete="off"></label>' +
    '<label>Организация<input type="text" name="org" inputmode="numeric" pattern="[1-9][0-9]*" ' +
    'placeholder="Номер организации" value="' + escapeHtml(organization) + '"></label>' +
    '<button type="submit" class="support-button">Найти</button></form>' +
    (reference ? '<p class="support-notice" role="status">Введите номер подготовки, приглашения или Cycle.</p>' : '') +
    (queueKind === 'preparation' ? '<a class="support-link" href="' +
      escapeHtml(workspaceUrl({ ...(organization ? { org: organization } : {}), ...(history ? {} : { history: '1' }) })) +
      '">' + (history ? 'Активные проблемы' : 'История исправлений') + '</a>' : '') +
    '<div data-support-list></div></section>';
  void readQueue();
}
