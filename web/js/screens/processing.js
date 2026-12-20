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
const isCycleViewCurrent = (view) => view === cycleView
  && state.currentScreen === 'processing' && isCycleSelected(view);
const canPollCycle = (view) => isCycleViewCurrent(view) && view.polling
  && !document.hidden && Date.now() < view.deadline;

document.addEventListener('visibilitychange', () => {
  if (!cycleView || !isCycleViewCurrent(cycleView)) return;
  if (document.hidden) clearProcessingTimer();
  else if (canPollCycle(cycleView)) void pollCycleStatus(cycleView);
});
window.addEventListener('agent4k:assessment-context-cleared', () => {
  cycleView?.request?.abort();
  cycleView = null;
  cycleSnapshotsByScope.clear();
});
export const openProcessing = ({ assessmentId, cycleId = state.productCycleId, confirmedCollection = null, completion = null } = {}) => {
  if (assessmentId) cycleId = assessmentId;
  cycleView?.request?.abort();
  const previous = cycleView && isCycleSelected(cycleView) && cycleView.cycleId === cycleId ? cycleView : null;
  cycleView = null;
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

const cycleOutcomeKind = (snapshot) => {
  if (hasFailedProcessing(snapshot)) return 'failed';
  if (availableReport(snapshot)) {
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
    addOutcomeButton(failedWithReport ? 'Открыть отчёт с ограничениями' : 'Посмотреть результат', () => {
      if (!isCycleViewCurrent(view) || availableReport(view.snapshot) !== reportId) return;
      clearProcessingTimer();
      view.request?.abort();
      openReport({ m8CycleId: view.cycleId,
        m8AssessmentId: view.snapshot?.assessment_id || view.assessmentId, m8ReportId: reportId });
    });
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
  clearProcessingTimer();
  view.request?.abort();
  const request = new AbortController();
  view.request = request;
  const isCurrent = () => isCycleViewCurrent(view) && view.request === request;
  view.polling = false;
  try {
    const response = await fetchWithDeadline('/users/assessment/m8/assessments/' + encodeURIComponent(view.cycleId) + '/status', {
      credentials: 'same-origin', signal: request.signal,
    }, 4000);
    if (!isCurrent()) return;
    if ([401, 403, 404].includes(response.status)) {
      view.snapshot = null;
      cycleSnapshotsByScope.delete(view.scopeKey);
      renderCycleOutcome(view, response.status === 404 ? 'unavailable' : 'accessDenied');
      return;
    }
    const snapshot = await readApiResponse(response, 'Не удалось получить состояние оценки.');
    if (!isCurrent()) return;
    if (snapshot.assessment_id !== view.cycleId) throw new Error('Получен статус другой оценки.');
    rememberCycleSnapshot(view, snapshot);
    const kind = cycleOutcomeKind(snapshot);
    renderCycleOutcome(view, kind);
    view.polling = ['waiting', 'expired'].includes(kind);
    if (canPollCycle(view)) {
      state.processingTimerId = window.setTimeout(() => {
        if (canPollCycle(view)) void pollCycleStatus(view);
      }, view.delay);
      view.delay = Math.min(15000, view.delay * 1.5);
    }
  } catch (_error) {
    if (!isCurrent()) return;
    const confirmed = hasConfirmedClosure(view.snapshot) || hasFailedProcessing(view.snapshot)
      || Boolean(availableReport(view.snapshot));
    const previousKind = cycleOutcomeKind(view.snapshot);
    const kind = confirmed ? (previousKind === 'waiting' ? 'offline' : previousKind) : 'confirmationError';
    renderCycleOutcome(view, kind, { readError: true });
  }
};
