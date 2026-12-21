import { createOperationId, fetchWithDeadline, readApiResponse } from '../../api.js';
import { escapeHtml } from '../../utils/format.js';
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
  invitation_unknown: ['Исход приглашения неизвестен', 'Исход неизвестен', 'pending',
    'Попытка сохранена. Приём письма почтовым сервисом пока не подтверждён.'],
  invitation_pending: ['Приглашение в очереди', 'Ожидание', 'pending',
    'Запись приглашения создана. Подтверждения отправки пока нет.'],
  invitation_accepted: ['Отправка приглашения подтверждена', 'Принято сервисом', 'success',
    'Почтовый сервис принял письмо по исходной попытке.'],
  invitation_failed: ['Приглашение не отправлено', 'Отказ отправки', 'error',
    'По исходной попытке сохранён подтверждённый отказ.'],
  invitation_not_attempted: ['Приглашение создано', 'Отправка не начата', 'pending',
    'Сохранена запись приглашения.'],
};

const date = (value) => value && Number.isFinite(Date.parse(value))
  ? dateFormatter.format(new Date(value)) + ' МСК' : 'Нет подтверждённых сведений';
const numberLabel = (value) => '#' + escapeHtml(value);
const isInvitation = (model) => model.kind === 'invitation';
const isAlarm = (model) => model.status === 'alarm';
const stateFor = (model) => isInvitation(model) ? 'invitation_' + model.outcome : model.state;
const presentation = (model) => states[stateFor(model)] || states.alarm;
const caseCode = (value) => String(value || '').replace(/^CASE\./, '');
const knownPosition = (value) => Number.isInteger(value) && value > 0;
const positionLabel = (position, total) => position + (knownPosition(total) ? ' из ' + total : '');
const attemptLabel = (attempts) => knownPosition(attempts?.number) ? positionLabel(attempts.number, attempts.limit) : '';
const workScopeLabels = {
  current: 'Текущая работа',
  background: 'Фоновая работа',
  unknown: 'Роль работы не подтверждена',
};

function problemTitle(model) {
  if (model.kind === 'assessment_case') {
    return model.allowed_actions || model.stage_label === 'М6' ? model.stage_label : caseCode(model.case_id) + ' · проблема AS';
  }
  return presentation(model)[0];
}

function queueSummary(model) {
  const position = knownPosition(model.position_number)
    ? 'Ситуация ' + positionLabel(model.position_number, model.route_length) : '';
  return [position, model.summary].filter(Boolean).join(' · ');
}

function workspaceUrl(fields = {}) {
  return '/?' + new URLSearchParams({ screen: 'admin-platform-problems', ...fields });
}

function organizationUrl(id) {
  return '/?' + new URLSearchParams({ screen: 'admin-organizations', org: id });
}

function statusBadge(state) {
  const [, label, tone] = states[state] || states.alarm;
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
function assessmentRetryAction(model, action) {
  if (action?.method !== 'POST' || typeof action.path !== 'string' || typeof action.label !== 'string') return null;
  if (model.kind !== 'assessment_case' || !recoveryId.test(model.assessment_id)) return null;
  if (existingRetryPath.test(action.path) && action.path.startsWith(`/users/assessment/${model.assessment_id}/`)) {
    return { path: action.path, label: action.label };
  }
  if (!action.target) return null;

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
    [
      'Ситуация ' + (knownPosition(work.position_number)
        ? positionLabel(work.position_number, model.route_length) : 'не установлена'),
      [work.case_id, work.case_version].filter(Boolean).join(' ') || 'Кейс не установлен',
      work.indicator_id || 'Индикатор не установлен',
    ].join(' · '),
    [
      'AS ' + (work.situation_id || 'не установлена'),
      'Попытка ' + (knownPosition(work.attempt) ? work.attempt : 'не установлена'),
      work.package ? 'Пакет ' + versionLabel(work.package) : 'Пакет не установлен',
      work.error_code || 'Причина не установлена',
      work.work_id,
    ].filter(Boolean).join(' · '),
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
  const recovery = recoveryStates.has(model.recovery?.state) && typeof model.recovery.label === 'string'
    ? model.recovery : null;
  const actions = stale || !Array.isArray(model.operator_actions) ? [] : model.operator_actions.flatMap((item, index) => {
    const action = assessmentRetryAction(model, item);
    return action ? [{ ...action, id: 'assessment-retry-' + index }] : [];
  });
  return '<a class="support-link" href="' + escapeHtml(queueUrl) + '">← К проблемам</a>' +
    '<header class="support-heading"><div><div class="support-muted">Организация ' + numberLabel(model.organization_id) +
    '</div><h1 id="platform-problems-title" tabindex="-1">' + escapeHtml(problemTitle(model)) + '</h1>' +
    '<p>' + escapeHtml(recovery?.label || model.outcome_label) + '</p></div>' +
    (recovery || model.active === false ? '' :
      '<span class="support-badge ' + (model.outcome === 'recovering' ? 'is-pending">Обработка возобновлена' : 'is-error">Требуется внимание') + '</span>') + '</header>' +
    '<div class="support-actions"><a class="support-button support-primary" href="' + escapeHtml(handoffUrl) +
    '">Подготовить передачу</a>' + button('Проверить состояние', 'check') +
    actions.map((action) => button(escapeHtml(action.label), action.id, false,
      action.warning ? action.id + '-warning' : '')).join('') + '</div>' +
    actions.filter((action) => action.warning).map((action) =>
      '<p class="support-notice" id="' + action.id + '-warning">' + escapeHtml(action.warning) + '</p>').join('') +
    '<p class="support-notice" data-support-feedback role="status"></p>' +
    '<div class="support-grid">' + assessmentAlarmSections(model, recovery) +
    '<section class="support-card"><h2>Сведения для поиска</h2>' + definitions([
      ['Номер проблемы', model.reference],
      ['Назначение', '#' + model.assignment_id],
      ['Организация', '#' + model.organization_id],
      ...(model.case_id ? [['Ситуация', [caseCode(model.case_id), model.case_version].filter(Boolean).join(' · ')]] : []),
      ['Позиция на момент сбоя', knownPosition(model.position_number)
        ? positionLabel(model.position_number, model.route_length) : 'Позиция не подтверждена'],
      ['Текущая позиция', knownPosition(model.current_position_number)
        ? positionLabel(model.current_position_number, model.route_length) : 'Позиция не подтверждена'],
      ...(model.situation_id ? [['Экземпляр ситуации', model.situation_id]] : []),
      ['Последний сохранённый факт', date(model.last_confirmed_at)],
    ]) + '<div class="support-actions"><a class="support-button" href="' +
    escapeHtml(organizationUrl(model.organization_id)) + '">К организации</a></div></section></div>';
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
      preparation: 'Неразрешённых сбоев Assessment нет.',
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
    (isInvitation(model) ? 'номеру приглашения и организации' : 'номеру проблемы') +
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
  const isPreparation = preparationReference.test(reference);
  const retiredReport = reportReference.test(reference) || params.get('kind') === 'report';
  const queueKind = invitationCase || (!isPreparation && params.get('kind') === 'invitation') ? 'invitation' : 'preparation';
  const endpoint = '/users/admin/support/' + (queueKind === 'invitation' ? 'invitations' : 'preparation');
  const history = queueKind === 'preparation' && params.get('history') === '1';
  const queueFields = { ...(history ? { history: '1' } : {}), ...(organization ? { org: organization } : {}),
    ...(queueKind === 'preparation' ? {} : { kind: queueKind }) };
  const caseFields = () => ({ ...queueFields, issue: reference });
  const checkLabel = invitationCase ? 'Проверить отправку' : 'Проверить состояние';
  const activeTitle = invitationCase ? 'Проверка приглашения' : 'Проблема Assessment';
  const queueUrl = workspaceUrl(queueFields);
  const content = document.createElement('div');
  root.replaceChildren(content);
  const active = () => !signal.aborted && root.contains(content) && isCurrent() && isRouteCurrent();
  let view = params.get('view') === 'handoff' ? 'handoff' : 'problem';
  let model = null;
  let stale = false;
  let pending = false;
  let readFailure = null;
  let assessmentRecoveryRequest = null;
  let recovering = false;

  const packet = () => model.handoff_text + (invitationCase && readFailure?.code
    ? '\nКод обращения (запрос чтения): ' + readFailure.code : '');

  const feedback = (message) => {
    const status = content.querySelector('[data-support-feedback]');
    if (status) status.textContent = message;
  };
  const renderProblem = (message = '') => {
    const problemUrl = workspaceUrl(caseFields());
    const handoffUrl = workspaceUrl({ ...caseFields(), view: 'handoff' });
    content.innerHTML = view === 'handoff' ? handoffHtml(model, problemUrl, packet())
      : invitationCase ? invitationHtml(model, queueUrl, handoffUrl, stale, readFailure)
        : alarmHtml(model, queueUrl, handoffUrl, stale);
    feedback(message || (stale ? 'Не удалось обновить состояние. Показан последний подтверждённый факт.' : ''));
  };
  const readProblem = async (trigger, updated = 'Состояние исходной операции обновлено.') => {
    if (!active() || pending || recovering) return;
    pending = true;
    const refocus = document.activeElement === trigger;
    if (trigger) trigger.setAttribute('aria-disabled', 'true');
    feedback('Проверяем состояние…');
    try {
      const path = endpoint + '/' + encodeURIComponent(reference);
      const candidate = await readApiResponse(await fetchWithDeadline(path,
        { credentials: 'same-origin', cache: 'no-store', signal }, 10000), 'Не удалось проверить состояние.');
      if (!active()) return;
      if (!candidate?.handoff_text || candidate.reference !== reference ||
          candidate.kind !== (invitationCase ? 'invitation' : 'assessment_case')) throw new Error('Invalid support response');
      model = candidate;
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

  if (retiredReport) {
    content.innerHTML = '<h1 id="platform-problems-title">Диагностика Cycle закрыта</h1>' +
      '<a class="support-link" href="' + escapeHtml(queueUrl) + '">К проблемам Assessment</a>';
    return;
  }
  if (isPreparation || invitationCase) {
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
    '<p>Найдите случай по организации, номеру проблемы Assessment или приглашения.</p></div></header>' +
    '<nav class="support-actions support-problem-types" aria-label="Типы проблем">' +
    queueLink('Проблемы Assessment', 'preparation') + queueLink('Приглашения', 'invitation') + '</nav>' +
    '<section class="support-card"><form method="get" action="/" class="support-filter">' +
    '<input type="hidden" name="screen" value="admin-platform-problems">' +
    (queueKind !== 'preparation' ? '<input type="hidden" name="kind" value="' + queueKind + '">' : '') +
    (history ? '<input type="hidden" name="history" value="1">' : '') +
    '<label>Поиск<input type="search" name="issue" ' +
    'placeholder="P4K-… или INV-…" title="Номер проблемы Assessment или приглашения" autocomplete="off"></label>' +
    '<label>Организация<input type="text" name="org" inputmode="numeric" pattern="[1-9][0-9]*" ' +
    'placeholder="Номер организации" value="' + escapeHtml(organization) + '"></label>' +
    '<button type="submit" class="support-button">Найти</button></form>' +
    (reference ? '<p class="support-notice" role="status">Введите номер проблемы Assessment или приглашения.</p>' : '') +
    (queueKind === 'preparation' ? '<a class="support-link" href="' +
      escapeHtml(workspaceUrl({ ...(organization ? { org: organization } : {}), ...(history ? {} : { history: '1' }) })) +
      '">' + (history ? 'Активные проблемы' : 'История исправлений') + '</a>' : '') +
    '<div data-support-list></div></section>';
  void readQueue();
}
