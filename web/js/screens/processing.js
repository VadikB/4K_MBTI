import { participantFailureMessage } from '../assessment-processing-status.js';
import { renderPreparation } from '../preparation-status.js';
import { state, persistAssessmentContext, setCurrentScreen } from '../state.js';
import {
  processingPanel,
  processingLegacy,
  processingOutcomeCard,
  processingOutcomeTitle,
  processingOutcomeDescription,
  processingOutcomeProgress,
  processingOutcomeNotice,
  processingOutcomeActions,
  processingOutcomeIndicator,
} from '../dom.js';
import { hideAllPanels, syncUrlState } from '../router.js';
import { clearProcessingTimer } from './chat.js';
import { openReport } from './report.js';
import { fetchWithDeadline, readApiResponse } from '../api.js';

const CYCLE_POLL_INTERVAL_MS = 5000;
const COLLECTION_CLOSED = new Set(['collection_closed', 'calculation_pending', 'calculated', 'failed']);
const EXPIRY_REASONS = new Set(['time_budget', 'calendar_deadline']);
const cycleSnapshotsByScope = new Map();
let cycleView = null;

const rememberCycleSnapshot = (view, snapshot) => {
  view.snapshot = snapshot;
  cycleSnapshotsByScope.set(view.scopeKey, snapshot);
};

const isCycleSelected = (view) => view.ownerId === state.pendingUser?.id
  && view.identityEpoch === state.identityEpoch && view.cycleId === state.productCycleId;
const isCycleViewCurrent = (view) => view === cycleView && (view.outcome
  ? view.ownerId === state.pendingUser?.id && view.identityEpoch === state.identityEpoch
    && view.outcome.container.isConnected && view.outcome.isCurrent()
  : state.currentScreen === 'processing' && isCycleSelected(view));
const canPollCycle = (view) => isCycleViewCurrent(view) && view.polling
  && !document.hidden && Date.now() < view.deadline;

const clearCycleTimer = (view) => {
  if (view.outcome) window.clearTimeout(view.timerId);
  else clearProcessingTimer();
};
const stopCycleView = (view) => {
  if (!view || view !== cycleView) return;
  cycleView = null;
  clearCycleTimer(view);
  view.request?.abort();
};

document.addEventListener('visibilitychange', () => {
  if (!cycleView || !isCycleViewCurrent(cycleView)) return;
  if (document.hidden) clearCycleTimer(cycleView);
  else if (canPollCycle(cycleView)) void pollCycleStatus(cycleView);
  else if (cycleView.outcome && cycleView.polling) renderWrittenOutcome(cycleView, 'waiting');
});
window.addEventListener('agent4k:assessment-context-cleared', () => {
  stopCycleView(cycleView);
  cycleSnapshotsByScope.clear();
});
export const openProcessing = ({ assessmentId, cycleId = state.productCycleId, confirmedCollection = null, completion = null } = {}) => {
  if (assessmentId) cycleId = assessmentId;
  const previous = cycleView && !cycleView.outcome && isCycleSelected(cycleView) && cycleView.cycleId === cycleId ? cycleView : null;
  stopCycleView(cycleView);
  if (!cycleId) {
    void import('./reports.js').then(({ openReports }) => openReports());
    return;
  }
  state.productCycleId = cycleId;
  state.assessmentRuntimeKind = 'assessment';
  persistAssessmentContext();
  const ownerId = state.pendingUser?.id;
  const scopeKey = JSON.stringify([ownerId, cycleId]);
  const budgetKey = 'p4k-report-wait:' + scopeKey;
  let deadline = previous?.deadline;
  try {
    deadline ??= Number(window.sessionStorage.getItem(budgetKey)) || null;
    deadline ??= Date.now() + 60000;
    window.sessionStorage.setItem(budgetKey, String(deadline));
  } catch { /* Use the in-memory deadline when storage is unavailable. */ }
  const view = {
    cycleId, assessmentId: cycleId, ownerId, scopeKey, identityEpoch: state.identityEpoch,
    snapshot: cycleSnapshotsByScope.get(scopeKey) ?? null,
    completionPending: Boolean(completion),
    deadline: deadline ?? Date.now() + 60000, delay: CYCLE_POLL_INTERVAL_MS, polling: false,
  };
  cycleView = view;
  if (hasConfirmedClosure(confirmedCollection) && !hasConfirmedClosure(view.snapshot)) {
    rememberCycleSnapshot(view, confirmedCollection);
  }

  setCurrentScreen('processing');
  syncUrlState('processing', { assessmentId: cycleId });
  hideAllPanels();
  processingPanel.classList.remove('hidden');
  processingPanel.classList.add('processing-panel--cycle');
  clearProcessingTimer();
  processingOutcomeCard.classList.remove('hidden');
  processingLegacy.classList.add('hidden');
  renderCycleOutcome(view, 'confirming');
  processingOutcomeTitle.focus();
  if (completion) {
    void completion.then((receipt) => {
      if (!isCycleViewCurrent(view)) return;
      view.completionPending = false;
      if (receipt?.cycle_id === view.cycleId && COLLECTION_CLOSED.has(receipt.states?.cycle)
          && !hasConfirmedClosure(view.snapshot)) {
        rememberCycleSnapshot(view, { collection_status: receipt.states.cycle, close_reason: receipt.reason });
      }
      void pollCycleStatus(view);
    });
  } else void pollCycleStatus(view);
};


const outcomeCopy = {
  confirming: ['Проверяем завершение оценки', 'Уточняем состояние оценки.'],
  confirmationError: ['Завершение не подтверждено', 'Не удалось получить подтверждение.'],
  waiting: ['Спасибо за ваши ответы', 'Готовим результат. Он будет доступен в ваших оценках.'],
  offline: ['Готовим результат', 'Последнее подтверждённое состояние: сбор ответов завершён.'],
  expired: ['Время оценки закончилось', 'Сбор новых ответов закрыт. Учтём сохранённые ответы.'],
  noResult: ['Отчёт готов', 'В отчёте указано, почему для результата оценки недостаточно данных.'],
  ready: ['Ваш результат готов', 'Вы можете открыть отчёт и радар.'],
  limited: ['Ваш результат готов', 'В отчёте указано, какие навыки удалось оценить.'],
  failed: [participantFailureMessage(), ''],
  accessDenied: ['Нет доступа к этой оценке', 'Доступ к результату ограничен.'],
  unavailable: ['Оценка не найдена', 'Не удалось найти запрошенное прохождение.'],
};

const retryLabels = {
  confirming: 'Проверить состояние',
  confirmationError: 'Повторить проверку',
  waiting: 'Проверить готовность',
  offline: 'Повторить проверку',
  expired: 'Проверить готовность',
  failed: 'Проверить состояние',
};

const hasConfirmedClosure = (snapshot) => COLLECTION_CLOSED.has(snapshot?.collection_status);
const hasFailedProcessing = (snapshot) => snapshot?.processing?.status === 'failed'
  || snapshot?.results_status === 'failed';
const availableReport = (snapshot) => ['ready', 'limited', 'no_result'].includes(snapshot?.report_status)
  ? snapshot.report_id || null : null;

const writtenAcceptedCount = (snapshot, confirmedCollection) => {
  const reported = snapshot?.written_submission_progress?.answers_submitted;
  const collected = confirmedCollection.accepted_answers;
  const valid = (value) => Number.isSafeInteger(value) && value >= 0;
  if (valid(reported) && valid(collected) && reported !== collected) return null;
  return valid(reported) ? reported : valid(collected) ? collected : null;
};

const cycleOutcomeKind = (snapshot, confirmedCollection) => {
  const failed = hasFailedProcessing(snapshot);
  const accepted = confirmedCollection ? writtenAcceptedCount(snapshot, confirmedCollection) : null;
  if (failed && !confirmedCollection) return 'failed';
  if (confirmedCollection && accepted === 0) return 'empty';
  if (availableReport(snapshot)) {
    if (confirmedCollection) {
      if (snapshot.report_has_no_skill_results === true) return 'noResult';
      if (snapshot.result_summary?.kind === 'without_score') return 'withoutScore';
      return snapshot.result_summary?.program_coverage === 'partial' ? 'limited' : 'ready';
    }
    if (snapshot.report_status === 'no_result' || snapshot.report_has_no_skill_results === true) return 'noResult';
    const partial = snapshot.partial_result;
    if (partial?.contract_version === 'm8-partial-result/1.2.0'
      && typeof snapshot.result_summary?.limited === 'boolean') {
      return snapshot.result_summary.limited ? 'limited' : 'ready';
    }
    const limited = snapshot.report_status === 'limited' || partial?.plan_completed === false
      || partial?.is_incomplete === true || partial?.plan_scope_limited === true
      || partial?.observation_limited === true || partial?.context_limited === true
      || partial?.source_limited === true || partial?.technical_failure === true
      || partial?.limitation_reasons?.length > 0;
    return limited ? 'limited' : 'ready';
  }
  if (confirmedCollection) return failed ? 'failed' : 'waiting';
  if (!hasConfirmedClosure(snapshot)) return 'confirmationError';
  return EXPIRY_REASONS.has(snapshot.close_reason) ? 'expired' : 'waiting';
};

const addOutcomeButton = (label, handler) => {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.addEventListener('click', handler);
  processingOutcomeActions.appendChild(button);
  return button;
};

const writtenOutcomeCopy = {
  waiting: ['Оценка завершена', 'Можно закрыть страницу. Отчёт появится в разделе «Мои оценки».'],
  offline: ['Оценка завершена', 'Не удалось узнать, готов ли отчёт. Проверьте подключение к интернету.'],
  empty: ['Оценка завершена', 'Нет принятых текстовых ответов. Баллы не рассчитаны.'],
  ready: ['Ваш отчёт готов', 'Отчёт также доступен в разделе «Мои оценки».'],
  limited: ['Ваш отчёт готов', 'По части навыков данные неполные. В отчёте указано, что удалось оценить.'],
  noResult: ['Ваш отчёт готов', 'Ответы приняты. По ним не удалось выставить баллы.'],
  withoutScore: ['Ваш отчёт готов', 'Ответы приняты. Общий балл не выставлен.'],
  failed: ['Отчёт пока не готов', 'Вернитесь в «Мои оценки» позже или свяжитесь с организатором через кабинет.'],
  accessDenied: outcomeCopy.accessDenied,
  unavailable: outcomeCopy.unavailable,
};

const openCycleReport = (view, reportId) => {
  if (!isCycleViewCurrent(view) || availableReport(view.snapshot) !== reportId) return;
  stopCycleView(view);
  openReport({ m8CycleId: view.cycleId,
    m8AssessmentId: view.snapshot?.assessment_id || view.assessmentId, m8ReportId: reportId });
};

const addWrittenOutcomeAction = (actions, label, handler, primary = false) => {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = primary ? 'primary-button' : 'ghost-button';
  button.textContent = label;
  button.addEventListener('click', handler);
  actions.append(button);
};

const renderWrittenOutcome = (view, kind, { readError = false } = {}) => {
  const { title, description, detail, actions, onHome } = view.outcome;
  const snapshot = view.snapshot;
  const reportId = availableReport(view.snapshot);
  const [heading, text] = writtenOutcomeCopy[kind];
  const emptySubmissions = snapshot?.written_submission_progress?.empty_submissions;
  const accepted = writtenAcceptedCount(snapshot, view.confirmedCollection);
  let copy = text;
  if (kind === 'empty' && Number.isSafeInteger(emptySubmissions) && emptySubmissions > 0) {
    copy = 'Ситуации сданы без текста ответа. Баллы не рассчитаны.';
  }
  if (accepted === null && kind === 'noResult') copy = 'Баллы по навыкам не выставлены.';
  if (accepted === null && kind === 'withoutScore') copy = 'Общий балл не выставлен.';
  const updating = Boolean(reportId && snapshot.latest_results_revision_id && snapshot.results_revision_id &&
    snapshot.latest_results_revision_id !== snapshot.results_revision_id);
  const planned = view.confirmedCollection.planned_total;
  const progress = kind === 'waiting' && accepted !== null && Number.isSafeInteger(planned) && accepted <= planned
    ? `Принято ${accepted} из ${planned}. Готовим ваш отчёт.` : '';
  const extra = updating && readError ? 'Не удалось проверить обновление. Доступна опубликованная версия.' :
    updating ? 'Доступна опубликованная версия. Обновление отчёта пока недоступно.' : progress;
  if (title.textContent !== heading) title.textContent = heading;
  if (description.textContent !== copy) description.textContent = copy;
  description.hidden = !copy;
  if (detail.textContent !== extra) detail.textContent = extra;
  detail.hidden = !extra;
  const showRetry = kind === 'offline' || kind === 'failed' || (kind === 'waiting' && Date.now() >= view.deadline) || updating;
  const actionsKey = JSON.stringify([reportId, showRetry]);
  if (actionsKey === view.actionsKey) return;
  view.actionsKey = actionsKey;
  const focusedLabel = actions.contains(document.activeElement) ? document.activeElement.textContent : null;
  actions.replaceChildren();
  if (reportId) addWrittenOutcomeAction(actions, 'Открыть отчёт', () => openCycleReport(view, reportId), true);
  if (showRetry) addWrittenOutcomeAction(actions, 'Проверить статус', () => void pollCycleStatus(view), !reportId);
  addWrittenOutcomeAction(actions, 'К моим оценкам', () => {
    if (!isCycleViewCurrent(view)) return;
    stopCycleView(view);
    onHome();
  }, !reportId && !showRetry);
  if (focusedLabel) {
    const sameAction = [...actions.children].find(button => button.textContent === focusedLabel);
    (sameAction || title).focus({ preventScroll: true });
  }
};

export const mountAssessmentOutcome = ({ assessmentId, confirmedCollection, container, isCurrent, onHome, onAccessDenied }) => {
  stopCycleView(cycleView);
  const ownerId = state.pendingUser?.id;
  const view = {
    cycleId: assessmentId, assessmentId, ownerId, scopeKey: JSON.stringify([ownerId, assessmentId]),
    identityEpoch: state.identityEpoch, confirmedCollection, snapshot: confirmedCollection,
    deadline: Date.now() + 60000, delay: CYCLE_POLL_INTERVAL_MS, polling: false,
  };
  container.innerHTML = '<span data-written-stage-emblem aria-hidden="true">4К</span>' +
    '<p data-written-stage-byline>4К Ассистент</p><div role="status" aria-live="polite">' +
    '<h2 tabindex="-1"></h2><p data-outcome-detail></p><p data-outcome-description></p></div>' +
    '<div class="assessment-written-stage-actions"></div>';
  view.outcome = { container, isCurrent, onHome, onAccessDenied, title: container.querySelector('h2'),
    description: container.querySelector('[data-outcome-description]'), detail: container.querySelector('[data-outcome-detail]'),
    actions: container.querySelector('.assessment-written-stage-actions') };
  cycleView = view;
  renderWrittenOutcome(view, cycleOutcomeKind(view.snapshot, confirmedCollection));
  view.outcome.title.focus({ preventScroll: true });
  void pollCycleStatus(view);
  return () => stopCycleView(view);
};

const renderStatus = (view, kind, options) => {
  if (view.outcome) renderWrittenOutcome(view, kind, options);
  else renderCycleOutcome(view, kind, options);
};

const confirmedProgress = (snapshot) => {
  const { completed, total } = snapshot?.route_progress ?? {};
  return Number.isInteger(completed) && Number.isInteger(total) && total > 0 && completed >= 0 && completed <= total
    ? `Завершено ситуаций: ${completed} из ${total}.` : '';
};

const renderCycleOutcome = (view, kind, { readError = false } = {}) => {
  const snapshot = view.snapshot;
  const [title, description] = outcomeCopy[kind];
  const submissionProgress = snapshot?.written_submission_progress;
  let outcomeTitle = title;
  let outcomeDescription = description;
  if (submissionProgress?.answers_submitted === 0 && ['waiting', 'expired', 'noResult'].includes(kind)) {
    if (kind === 'waiting') outcomeTitle = 'Готовим отчёт';
    outcomeDescription = submissionProgress.empty_submissions > 0
      ? 'Ситуации сданы без текста ответа. Баллов не будет.' : 'Ни одна ситуация не сдана. Баллов не будет.';
  }
  const showSnapshot = !['confirming', 'accessDenied', 'unavailable'].includes(kind);
  const reportId = showSnapshot && !readError ? availableReport(snapshot) : null;
  const failedWithReport = kind === 'failed' && availableReport(snapshot) && !snapshot?.failure_stage;
  const ready = ['ready', 'limited', 'noResult'].includes(kind);
  processingOutcomeTitle.textContent = kind === 'failed' ? participantFailureMessage(snapshot?.failure_stage) : outcomeTitle;
  processingOutcomeDescription.textContent = readError && ready
    ? 'Последняя проверка подтвердила готовность результата.' : outcomeDescription;
  processingOutcomeProgress.textContent = showSnapshot ? confirmedProgress(snapshot) : '';
  processingOutcomeProgress.classList.toggle('hidden', !processingOutcomeProgress.textContent);
  processingOutcomeNotice.textContent = readError ? 'Не удалось обновить состояние'
    : failedWithReport ? 'Доступен отчёт с ограничениями из-за сбоя обработки.'
      : ready && snapshot?.failure_stage
        ? participantFailureMessage(snapshot.failure_stage) + ' Доступна сохранённая версия отчёта.' : '';
  const currentProblem = showSnapshot && snapshot?.problems?.[0];
  if (!readError && currentProblem) {
    processingOutcomeNotice.textContent = currentProblem.message +
      (currentProblem.allowed_actions.includes('retry_download') ? ' Повторите скачивание.' :
        currentProblem.allowed_actions.includes('contact_support') ? ' Обратитесь к администратору оценки.' : '');
  }
  processingOutcomeNotice.classList.toggle('hidden', !processingOutcomeNotice.textContent);

  const error = ['confirmationError', 'failed', 'offline'].includes(kind) || readError;
  processingOutcomeIndicator.classList.toggle('is-error', error);
  processingOutcomeIndicator.textContent = error ? '!' : ready ? '✓' : '◷';

  const preparation = showSnapshot && !ready && kind !== 'failed' ? snapshot?.preparation : null;
  let preparationPanel = processingOutcomeCard.querySelector('.processing-preparation');
  if (preparation) {
    if (!preparationPanel) {
      preparationPanel = document.createElement('div');
      preparationPanel.className = 'processing-preparation';
      processingOutcomeActions.before(preparationPanel);
    }
    renderPreparation(preparationPanel, preparation, { readError });
    preparationPanel.querySelector('[data-preparation-actions]').append(processingOutcomeActions);
  } else if (preparationPanel) {
    preparationPanel.before(processingOutcomeActions);
    preparationPanel.remove();
  }

  const retry = preparation && kind !== 'offline' ? 'Проверить состояние'
    : readError && hasConfirmedClosure(snapshot) ? retryLabels.offline : retryLabels[kind];
  const actionsKey = JSON.stringify([kind, reportId, retry, view.completionPending]);
  if (view.actionsKey === actionsKey) return;
  view.actionsKey = actionsKey;
  processingOutcomeActions.replaceChildren();
  if (reportId) {
    addOutcomeButton(failedWithReport ? 'Открыть отчёт с ограничениями' : 'Посмотреть результат', () => openCycleReport(view, reportId));
  }
  if (retry) {
    const button = addOutcomeButton(retry, () => void pollCycleStatus(view));
    button.disabled = view.completionPending;
  }
  addOutcomeButton('В личный кабинет', () => {
    clearProcessingTimer();
    void import('../screen-loaders.js').then(async ({ loadDashboard }) => {
      const module = await loadDashboard();
      if (isCycleViewCurrent(view)) {
        view.request?.abort();
        module.openDashboard();
      }
    });
  });
};

const pollCycleStatus = async (view) => {
  if (!isCycleViewCurrent(view) || view.completionPending) return;
  if (view.outcome && view.request) return;
  clearCycleTimer(view);
  view.request?.abort();
  const request = new AbortController();
  view.request = request;
  const isCurrent = () => isCycleViewCurrent(view) && view.request === request;
  view.polling = false;
  try {
    const response = await fetchWithDeadline('/users/assessment/m8/assessments/' + encodeURIComponent(view.cycleId) + '/status', {
      credentials: 'same-origin', cache: 'no-store', signal: request.signal,
    }, 4000);
    if (!isCurrent()) return;
    if ([401, 403, 404].includes(response.status)) {
      view.snapshot = null;
      cycleSnapshotsByScope.delete(view.scopeKey);
      view.outcome?.onAccessDenied?.();
      renderStatus(view, response.status === 404 ? 'unavailable' : 'accessDenied');
      if (view.outcome && response.status === 401) {
        await readApiResponse(response, 'Сессия входа истекла.', { isCurrent: () => isCycleViewCurrent(view) }).catch(() => {});
      }
      return;
    }
    const snapshot = await readApiResponse(response, 'Не удалось получить состояние оценки.');
    if (!isCurrent()) return;
    if (snapshot.assessment_id !== view.cycleId) throw new Error('Получен статус другой оценки.');
    if (view.outcome) view.snapshot = snapshot;
    else rememberCycleSnapshot(view, snapshot);
    const kind = cycleOutcomeKind(snapshot, view.confirmedCollection);
    renderStatus(view, kind);
    view.polling = ['waiting', 'expired'].includes(kind);
    if (canPollCycle(view)) {
      const timerId = window.setTimeout(() => {
        if (canPollCycle(view)) void pollCycleStatus(view);
        else if (view.outcome && isCycleViewCurrent(view) && !document.hidden) renderWrittenOutcome(view, 'waiting');
      }, view.outcome ? Math.min(view.delay, view.deadline - Date.now()) : view.delay);
      if (view.outcome) view.timerId = timerId;
      else state.processingTimerId = timerId;
      view.delay = Math.min(15000, view.delay * 1.5);
    }
  } catch (_error) {
    if (!isCurrent()) return;
    if (view.outcome) {
      const previousKind = cycleOutcomeKind(view.snapshot, view.confirmedCollection);
      // A failed refresh cannot revoke a previously published report.
      // Explicit access errors above clear the snapshot. Opening rechecks access.
      const keep = previousKind === 'empty' || availableReport(view.snapshot);
      renderWrittenOutcome(view, keep ? previousKind : 'offline', { readError: true });
      return;
    }
    const confirmed = hasConfirmedClosure(view.snapshot) || hasFailedProcessing(view.snapshot)
      || Boolean(availableReport(view.snapshot));
    const previousKind = cycleOutcomeKind(view.snapshot);
    const kind = confirmed ? (previousKind === 'waiting' ? 'offline' : previousKind) : 'confirmationError';
    renderCycleOutcome(view, kind, { readError: true });
  } finally {
    if (view.request === request) view.request = null;
  }
};
