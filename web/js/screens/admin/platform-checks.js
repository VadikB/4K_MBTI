import { createOperationId, fetchWithDeadline, readApiResponse } from '../../api.js';
import { safeStorage } from '../../state.js';
import { escapeHtml as esc } from '../../utils/format.js';

const api = '/users/admin/platform-checks';
const profiles = {
  first: {
    title: 'До первой ситуации',
    description: 'Явно начать оценку и увидеть первую допущенную ситуацию до оценочных ответов.',
    route: ['Подготовка учебной организации и точной публикации', 'Подготовка и допуск первой ситуации',
      'Сверка ситуации после явного старта', 'Подтверждение нуля оценочных ответов'],
  },
  assessment: {
    title: 'От начала оценки до отчёта',
    description: 'Пройти оценку в одном цикле, завершить сбор ответов и открыть личный отчёт.',
    route: ['Явный старт оценки', 'Оценочные ответы и переходы между ситуациями', 'Закрытие сбора ответов',
      'Проверка готовых Results', 'Открытие личного Report в том же Cycle'],
  },
};
const stages = {
  first_case_started: 'Оценка начата, первая ситуация предъявлена',
  assessment_situation_closed: 'Ситуация закрыта',
  collection_closed: 'Сбор ответов закрыт',
  results_ready: 'Results готовы',
  report_opened: 'Личный отчёт открыт',
};
const statuses = {
  queued: 'Ожидает исполнителя',
  running: 'Выполняется',
  stopping: 'Запрошена остановка',
  stopped: 'Остановлена оператором',
  succeeded: 'Технически пройдена',
  failed: 'Проверка завершилась с ошибкой',
  incomplete: 'Квитанция неполная',
};
const cleanup = {
  verified: 'Удаление учебной БД и состояния подтверждено',
  absent: 'Отсутствие учебной БД и состояния подтверждено',
  needs_review: 'Очистку нужно проверить',
  not_needed: 'Учебная среда не создавалась',
  unknown: 'Сведения об очистке пока недоступны',
};
const reasons = {
  OPERATOR_STOP: 'Команда остановки подтверждена.',
  RUN_DEADLINE_EXCEEDED: 'Истёк общий срок выполнения.',
  RUN_NO_PROGRESS_EXCEEDED: 'Истёк срок ожидания подтверждённого прогресса.',
  PATH_BUDGET_EXCEEDED: 'Достигнут предел действий или визуальных операций.',
  DRIVER_RUN_STEP_LIMIT: 'Достигнут общий предел шагов.',
  DRIVER_AS_STEP_LIMIT: 'Достигнут предел шагов для одной ситуации.',
  EXECUTOR_UNAVAILABLE: 'Связь с исполнителем прервана. Итог пока неизвестен.',
  EXECUTOR_INTERRUPTED: 'После перезапуска исполнителя требуется проверка квитанции.',
  RECEIPT_INCOMPLETE: 'Доступных данных недостаточно для подтверждения исхода.',
  SOURCE_RECEIPT_UNVERIFIED: 'Контрольная сумма источника версии не подтверждена.',
  RUN_FAILED: 'Исполнитель подтвердил ошибку сценария.',
};
const budgetStops = new Set([
  'RUN_DEADLINE_EXCEEDED', 'RUN_NO_PROGRESS_EXCEEDED', 'PATH_BUDGET_EXCEEDED',
  'DRIVER_RUN_STEP_LIMIT', 'DRIVER_AS_STEP_LIMIT',
]);
const dateFormat = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'short', timeStyle: 'medium', timeZone: 'Europe/Moscow',
});
const formatDate = (value) => value && Number.isFinite(Date.parse(value)) ? dateFormat.format(new Date(value)) : '—';
const statusText = (run) => run.status === 'stopped' && budgetStops.has(run.reason)
  ? 'Остановлена по лимиту' : statuses[run.status] || statuses.incomplete;
const releaseName = (release) => release ? esc(release.code) + ' · ' + esc(release.version) : '';
const link = (href, label, style = 'text-link') =>
  '<a class="' + style + '" href="' + esc(href) + '">' + label + '</a>';
const receiptLink = (run, text = esc(run.run_id), returnRelease) =>
  link(checksUrl({ run: run.run_id, returnRelease }), text);
const pill = (run) => '<span class="check-status" data-status="' + esc(run.status) + '">' + statusText(run) + '</span>';
const details = (items) => '<dl class="check-details">' + items.filter(([, value]) => value !== null && value !== undefined)
  .map(([label, value]) => '<div><dt>' + label + '</dt><dd>' + value + '</dd></div>').join('') + '</dl>';
const heading = (title, description = '', trailing = '') =>
  '<header class="check-heading"><div><h1 id="platform-checks-title" tabindex="-1">' + title + '</h1>' +
  (description ? '<p>' + description + '</p>' : '') + '</div>' + trailing + '</header>';

export function checksUrl({ profile, run, program = false, release, returnRelease } = {}) {
  const params = new URLSearchParams({ screen: 'admin-platform-checks' });
  if (run) params.set('run', run);
  if (profile) params.set('profile', profile);
  if (program || release) params.set('mode', 'program');
  if (release) params.set('release', release);
  if (run && returnRelease) params.set('return_release', returnRelease);
  return '/?' + params;
}

function catalogue() {
  return heading('Контролируемые проверки', 'Выберите сценарий на учебных данных или откройте сохранённую квитанцию.') +
    '<section class="check-card"><h2>Синтетические контуры</h2><div class="check-catalogue">' +
    Object.entries(profiles).map(([id, profile], index) =>
      '<article><div><p class="check-muted">Контур ' + (index + 1) + '</p><h3>' + profile.title +
      '</h3><p>' + profile.description + '</p></div><div class="check-actions">' +
      link(checksUrl({ profile: id }), 'Открыть контур', 'ghost-button') +
      (id === 'assessment' ? link(checksUrl({ profile: id, program: true }), 'Проверить версию программы') : '') +
      '</div></article>').join('') + '</div></section>';
}

function history(data, { program, selected, sourceFailed, message }) {
  const items = data?.items || [];
  let content = '<p class="check-muted">Журнал пока пуст.</p>';
  if (sourceFailed) content = '<p role="status">Источник квитанций недоступен. <button class="text-button" type="button" data-check="refresh">Обновить</button></p>';
  else if (program && selected && selected.compatibility !== 'compatible' && !items.length) {
    content = '<p class="check-muted">Подтверждённые квитанции этой версии недоступны.</p>';
  } else if (program && selected && !items.length) {
    content = '<p class="check-muted">Пока нет прогона этой версии.</p>';
  } else if (items.length) {
    content = '<table class="check-journal"><thead><tr><th scope="col">Проверка</th><th scope="col">Начало, МСК</th>' +
      '<th scope="col">Исход</th></tr></thead><tbody>' + items.map((run) =>
      '<tr><th scope="row">' + receiptLink(run, profiles[run.profile]?.title || 'Квитанция') +
      '<small>' + esc(run.run_id) + (run.release ? ' · ' + releaseName(run.release) : '') +
      '</small></th><td data-label="Начало, МСК">' + formatDate(run.started_at || run.requested_at) +
      '</td><td>' + pill(run) + '</td></tr>').join('') + '</tbody></table>' +
      (data.next_before ? '<div class="check-actions"><button class="ghost-button" data-check="more" type="button">Загрузить ещё</button></div>' : '');
  }
  return '<section class="check-card"><h2>Журнал проверок</h2>' + content +
    (message ? '<p class="check-message" role="status">' + esc(message) + '</p>' : '') + '</section>';
}

function programSelection(programs, selected, requested, failed) {
  if (failed) return '<p role="status">Опубликованный каталог недоступен. <button class="text-button" type="button" data-check="refresh">Обновить</button></p>';
  if (!programs.length) return '<p class="check-muted">В каталоге пока нет опубликованных версий.</p>';
  return '<form class="check-selection" method="get" action="/">' +
    '<input type="hidden" name="screen" value="admin-platform-checks"><input type="hidden" name="profile" value="assessment">' +
    '<input type="hidden" name="mode" value="program"><label>Опубликованная версия<select name="release" required>' +
    '<option value="">Выберите версию</option>' + programs.map((release) =>
      '<option value="' + Number(release.id) + '"' + (release === selected ? ' selected' : '') + '>' +
      esc(release.version) + ' · ' + esc(release.name) + '</option>').join('') +
    '</select></label><button class="ghost-button" type="submit">Показать версию</button></form>' +
    (requested && !selected ? '<p role="status">Эта версия отсутствует в опубликованном каталоге.</p>' : '');
}

function configuration(route, data, { programs, selected, programFailed, pending, message }) {
  const { profile, program, release } = route;
  const availability = data?.availability;
  const source = selected || availability?.release;
  const limits = availability?.limits;
  let availabilityText = 'Режим просмотра. Для запуска нужно подключить изолированного исполнителя.';
  if (availability?.reason === 'COMMANDS_DISABLED') availabilityText = 'Режим просмотра. Команды выключены в настройках.';
  if (availability?.reason === 'FIRST_SOURCE_REQUIRED') availabilityText = 'Для запуска нужен проверенный источник опубликованной версии.';
  if (availability?.start_available) availabilityText = 'Изолированный исполнитель готов.';
  if (program) {
    if (selected?.compatibility === 'compatible') availabilityText = 'Источник версии проверен. Журнал доступен для просмотра. Для запуска до отчёта нужен исполнитель этой версии.';
    else if (selected?.compatibility === 'source_unavailable') availabilityText = 'Источник выбранной версии недоступен или его контрольная сумма не подтверждена.';
    else if (selected) availabilityText = 'Для этой версии нужен другой профиль.';
    else availabilityText = 'Выберите опубликованную версию.';
  }
  const modeLink = profile === 'assessment' ? (program
    ? link(checksUrl({ profile }), 'Открыть контур без выбора программы')
    : link(checksUrl({ profile, program: true }), 'Проверить версию программы')) : '';
  return link(checksUrl(), '← К списку проверок') + heading(profiles[profile].title, profiles[profile].description) +
    '<div class="check-grid"><section class="check-card"><h2>' + (program ? 'Версия программы' : 'Область проверки') + '</h2>' +
    (program ? programSelection(programs, selected, release, programFailed) : '') +
    details([
      ['Среда', 'Изолированный стенд и учебные аккаунты'],
      ['Режим исполнения', 'Управляемый провайдер и перехват учебной почты'],
      ['Публикация', source ? releaseName(source) + ' · ID ' + Number(source.id) : null],
      ['Квитанция источника SHA-256', source?.source_sha256 ? esc(source.source_sha256) :
        selected?.source_checksums?.length ? selected.source_checksums.map(esc).join('<br>') : null],
      ['Пределы профиля', limits ? (profile === 'first'
        ? limits.actions + ' действий и ' + limits.visuals + ' визуальных операций'
        : limits.driver_steps + ' шагов, до ' + limits.steps_per_situation + ' на ситуацию') +
        ' · срок ' + limits.deadline_seconds / 60 + ' мин · ожидание прогресса ' + limits.no_progress_seconds / 60 + ' мин' : null],
    ]) + '<p class="check-notice">' + availabilityText + '</p>' +
    '<div class="check-actions">' +
    (availability?.start_available || pending ? '<button class="primary-button compact-primary" type="button" data-check="start">' +
      (pending ? 'Проверить запуск' : 'Запустить') + '</button>' : '') + modeLink + '</div>' +
    (selected && data?.first_milestone ? '<p class="check-notice">Для этой версии подтверждён первый допуск. ' +
      receiptLink(data.first_milestone, 'Квитанция первого допуска', selected.id) + '</p>' : '') +
    '<p class="check-message" role="status">' + esc(message) + '</p></section>' +
    '<section class="check-card"><h2>Что проверяется</h2><ol class="check-steps">' +
    profiles[profile].route.map(step => '<li>' + step + '</li>').join('') + '</ol></section></div>';
}

function receipt(run, message, returnRelease) {
  const confirmed = run.stages?.at(-1);
  const known = run.status === 'succeeded' && run.profile === 'first'
    ? 'После явного старта показана первая допущенная ситуация. Оценочных ответов — 0.'
    : run.status === 'succeeded'
      ? 'Сбор закрыт, Results готовы, личный Report открыт в том же Cycle.'
      : reasons[run.reason] || (confirmed ? 'Квитанция подтверждает указанный этап.' : 'Подтверждённый этап пока неизвестен.');
  const ref = run.release;
  const fromVersion = run.profile === 'first' && ref && String(ref.id) === returnRelease;
  const back = run.profile ? checksUrl({
    profile: fromVersion ? 'assessment' : run.profile,
    release: fromVersion || run.profile === 'assessment' ? ref?.id : null,
  }) : checksUrl();
  return link(back, '← К журналу проверок') +
    heading(profiles[run.profile]?.title || 'Квитанция проверки', esc(run.run_id), pill(run)) +
    '<div class="check-grid"><section class="check-card"><h2>Результат</h2><p>' + known + '</p>' +
    details([
      ['Начало, МСК', formatDate(run.started_at || run.requested_at)],
      ['Окончание, МСК', run.finished_at ? formatDate(run.finished_at) : null],
      ['Последний подтверждённый этап', confirmed ? stages[confirmed.stage] : 'Пока неизвестен'],
      ['Рабочий контур', run.mode === 'controlled' ? 'Изолированный стенд · управляемый провайдер' :
        run.mode === 'real-provider' ? 'Изолированный стенд · реальный провайдер' : 'Сведения недоступны'],
      ['Версия кода', run.code_sha ? esc(run.code_sha) : null],
      ['Контракт квитанции', run.execution_contract ? esc(run.execution_contract) : null],
      ['Публикация', ref ? releaseName(ref) + ' · ID ' + Number(ref.id) : null],
      ['Квитанция источника SHA-256', ref ? esc(ref.source_sha256) +
        (run.source_verified ? ' · подтверждена' : ' · требуется проверка') : null],
      ['Cycle', confirmed ? esc(confirmed.cycle_id) : null],
      ['Оценочные ответы на первом допуске', Number.isInteger(run.assessment_answers) ? String(run.assessment_answers) : null],
      ['Бюджет', run.path_budget ? run.path_budget.actions_used + ' из ' + run.path_budget.actions_limit + ' действий · ' +
        run.path_budget.visuals_used + ' из ' + run.path_budget.visuals_limit + ' визуальных операций' : null],
      ['Очистка', cleanup[run.cleanup] || cleanup.unknown],
      ['Код исхода', run.reason ? esc(run.reason) : null],
    ]) + (run.stop_available ? '<button class="ghost-button" type="button" data-check="stop">Остановить</button>' : '') +
    '<p class="check-message" role="status">' + esc(message) + '</p></section>' +
    (confirmed ? '<section class="check-card"><h2>Ход проверки</h2><ol class="check-steps">' +
      run.stages.map((stage) => '<li><strong>' + stages[stage.stage] + '</strong>' + details([
        ['AS', stage.assessment_situation_id ? esc(stage.assessment_situation_id) : null],
        ['Session', stage.session_id ? esc(stage.session_id) : null],
        ['Ревизия закрытия сбора', stage.c46_revision_id ? esc(stage.c46_revision_id) : null],
        ['Results', stage.results_revision_id && stage.stage !== 'report_opened' ? esc(stage.results_revision_id) : null],
        ['Report', stage.report_id ? esc(stage.report_id) + ' · редакция ' + esc(stage.report_revision_no) : null],
      ]) + '</li>').join('') + '</ol></section>' : '') + '</div>';
}

async function request(path, body) {
  const response = await fetchWithDeadline(api + path, {
    credentials: 'same-origin', cache: 'no-store',
    ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
  return readApiResponse(response, 'Источник проверок недоступен.');
}

export function mountPlatformChecks(root, { isCurrent, actorId, navigate }) {
  let mounted = true;
  const active = () => mounted && isCurrent();
  const params = new URLSearchParams(window.location.search);
  const profile = params.get('profile');
  const runId = params.get('run');
  const returnRelease = params.get('return_release');
  const release = params.get('release');
  const program = profile === 'assessment' && (params.get('mode') === 'program' || Boolean(release));
  const route = { profile, program, release };
  const key = 'agent4k.checkStart.' + actorId + '.' + profile;
  let data, run, selected, programs = [], sourceFailed = false, programFailed = false, pending = false;
  let message = '', busy = false, timer, runRead = 0;
  const render = (markup) => {
    if (!active()) return;
    const focused = root.contains(document.activeElement) ? document.activeElement?.dataset.check : null;
    root.innerHTML = markup;
    if (focused && document.activeElement === document.body) {
      (root.querySelector('[data-check="' + focused + '"]') || root.querySelector('h1'))?.focus({ preventScroll: true });
    }
  };
  const draw = () => {
    if (run) return render(receipt(run, message, returnRelease));
    if (runId) return render(link(checksUrl(), '← К журналу проверок') +
      heading(sourceFailed ? 'Источник квитанций недоступен' : 'Квитанция не найдена') +
      (sourceFailed ? '<button type="button" class="ghost-button" data-check="refresh">Обновить</button>' : ''));
    const content = profile ? configuration(route, data, { programs, selected, programFailed, pending, message }) : catalogue();
    render(content + (program && !selected ? '' : history(data, {
      program, selected, sourceFailed, message: profile ? '' : message,
    })));
  };
  const query = () => {
    const values = new URLSearchParams();
    if (profile) values.set('profile', profile);
    if (selected) values.set('release_id', selected.id);
    return values;
  };
  const openReceipt = (accepted, replace) => {
    if (!active() || accepted?.profile !== profile || !accepted.run_id ||
        !navigate(checksUrl({ run: accepted.run_id }), { replace })) return false;
    safeStorage.removeItem(key);
    return true;
  };
  const recover = async (id, replace = false) => {
    try {
      const saved = await request('/operations/' + encodeURIComponent(id));
      return openReceipt(saved, replace);
    } catch {
      return false;
    }
  };
  const readRun = async () => {
    clearTimeout(timer);
    if (!active()) return;
    const generation = ++runRead;
    try {
      const fresh = await request('/runs/' + encodeURIComponent(runId));
      if (!active() || generation !== runRead || fresh.run_id !== runId) return;
      const changed = JSON.stringify(fresh) !== JSON.stringify(run);
      run = fresh;
      if (changed) draw();
      if (['queued', 'running', 'stopping'].includes(run.status)) timer = setTimeout(readRun, 2000);
    } catch (error) {
      if (!active() || generation !== runRead) return;
      sourceFailed = error.status !== 404 && error.status !== 422;
      // On denied or unavailable read, remove the previous identity's receipt.
      run = null;
      draw();
    }
  };
  const load = async () => {
    render(heading(profile ? profiles[profile].title : 'Контролируемые проверки') +
      '<p role="status">Загружаем квитанции…</p>');
    if (runId) return readRun();
    if (program) {
      try {
        programs = (await request('/programs')).items;
        selected = programs.find((item) => String(item.id) === release);
        programFailed = false;
      } catch {
        programFailed = true;
      }
      if (!active() || !selected) return draw();
    }
    if (profile && !program) {
      const saved = safeStorage.getItem(key);
      pending = Boolean(saved);
      if (saved && await recover(saved, true)) return;
    }
    if (!active()) return;
    try {
      data = await request('?' + query());
      sourceFailed = false;
    } catch {
      data = null;
      sourceFailed = true;
    }
    draw();
  };
  root.onclick = async (event) => {
    const button = event.target.closest('button[data-check]');
    if (!button || !active() || busy) return;
    const action = button.dataset.check;
    busy = true;
    button.disabled = true;
    let operationId;
    try {
      if (action === 'refresh') await load();
      if (action === 'more') {
        const values = query();
        values.set('before', data.next_before);
        const more = await request('?' + values);
        if (!active()) return;
        message = '';
        data = { ...data, items: [...data.items, ...more.items], next_before: more.next_before };
        draw();
      }
      if (action === 'start') {
        const saved = safeStorage.getItem(key);
        if (saved && await recover(saved)) return;
        if (!active()) return;
        operationId = saved || createOperationId();
        safeStorage.setItem(key, operationId);
        pending = true;
        const started = await request('/runs', { profile, operation_id: operationId });
        openReceipt(started);
      }
      if (action === 'stop') {
        clearTimeout(timer);
        ++runRead;
        await request('/runs/' + encodeURIComponent(runId) + '/stop', {});
        if (!active()) return;
        message = '';
        await readRun();
      }
    } catch (error) {
      if (!active()) return;
      if (operationId && error.status !== 409 && await recover(operationId)) return;
      if (action === 'stop') {
        message = 'Проверяем сохранённое состояние после команды остановки.';
        await readRun();
      } else {
        message = error.status === 409 ? 'Исполнитель занят. Откройте текущий прогон в журнале или обновите страницу.'
          : 'Сервер пока не подтвердил операцию. Повторите проверку.';
      }
      draw();
    } finally {
      busy = false;
      button.disabled = false;
    }
  };
  if (!runId && profile && !Object.hasOwn(profiles, profile)) {
    render(link(checksUrl(), '← К списку проверок') + heading('Контур не найден'));
  } else {
    void load();
  }
  return () => {
    mounted = false;
    clearTimeout(timer);
    root.onclick = null;
  };
}
