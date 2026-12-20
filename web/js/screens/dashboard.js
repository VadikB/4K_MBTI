import { renderPreparation } from '../preparation-status.js';
import { state, persistAssessmentContext, safeStorage, STORAGE_KEYS, setCurrentScreen } from '../state.js';
import {
  dashboardPanel, dashboardGreeting,
  currentAssessmentsTitle, currentAssessments, completedAssessments,
  dashboardRefreshStatus, dashboardRefreshButton,
} from '../dom.js';
import { hideAllPanels, syncUrlState } from '../router.js';
import { showParticipantDialog } from '../components/participant-dialog.js';
import { openAssessmentRun, openAssignedAssessment, usesWrittenOutcome } from './assessment-run.js';
import { fetchWithDeadline, readApiResponse } from '../api.js';
import { readParticipantAppeals, renderParticipantAppeals } from '../components/participant-appeals.js';
import { assessmentMetadata, formatAssessmentDate } from '../dashboard-presentation.js';
import { isRetiredSpecialist } from '../assessment-program.js';

const availableCard = (card) => !isRetiredSpecialist(card) || ['open_report', 'open_processing'].includes(card.action);

const DASHBOARD_REFRESH_INTERVAL_MS = 30000;
const DASHBOARD_RETRY_INTERVAL_MS = 60000;
let dashboardRefreshTimer = null;
let dashboardVisit = 0;
let dashboardRefreshPending;
let appealsReadGeneration = 0;
const appealSnapshots = new WeakMap();
let completedEntry;

const contactButton = dashboardPanel.querySelector('#dashboard-contact-button');

contactButton?.addEventListener('click', () => {
  const contact = state.dashboard?.administrator_contact;
  const body = document.createElement(contact ? 'dl' : 'p');
  if (contact) {
    body.className = 'participant-contact-details';
    const email = document.createElement('a');
    email.href = 'mailto:' + encodeURIComponent(contact.email).replace('%40', '@');
    email.textContent = contact.email;
    for (const [label, value] of [
      ['Организация', contact.organization_name], ['Администратор', contact.name], ['Эл. почта', email],
    ]) {
      if (!value) continue;
      const term = document.createElement('dt'); term.textContent = label;
      const detail = document.createElement('dd'); detail.append(value);
      body.append(term, detail);
    }
  } else {
    body.textContent = 'Контакт администратора пока не указан.';
  }
  void showParticipantDialog(contactButton, { title: contactButton.textContent, body });
});

const refreshAppeals = async () => {
  const ownerId = state.pendingUser?.id;
  if (!ownerId) return;
  const epoch = state.identityEpoch;
  const generation = ++appealsReadGeneration;
  let section = dashboardPanel.querySelector('[data-participant-appeals]');
  if (section && section.dataset.ownerId !== String(ownerId)) { section.remove(); section = null; }
  try {
    const items = await readParticipantAppeals(ownerId);
    if (generation !== appealsReadGeneration || epoch !== state.identityEpoch ||
        state.pendingUser?.id !== ownerId || state.currentScreen !== 'dashboard') return;
    if (!items.length) { section?.remove(); return; }
    if (!section) {
      section = document.createElement('section');
      section.dataset.participantAppeals = '';
      section.dataset.ownerId = String(ownerId);
      dashboardPanel.querySelector('#dashboard-appeals').append(section);
    }
    const snapshot = JSON.stringify(items);
    if (appealSnapshots.get(section) === snapshot) return;
    renderParticipantAppeals(section, items);
    appealSnapshots.set(section, snapshot);
  } catch { /* Keep the last confirmed projection for this owner until a successful refresh. */ }
};

const scheduleDashboardRefresh = (delay = DASHBOARD_REFRESH_INTERVAL_MS) => {
  window.clearTimeout(dashboardRefreshTimer);
  dashboardRefreshTimer = window.setTimeout(() => {
    if (state.currentScreen === 'dashboard') void refreshDashboard();
  }, delay);
};

const refreshDashboard = async () => {
  const visit = dashboardVisit;
  if (dashboardRefreshPending === visit || state.currentScreen !== 'dashboard' || !state.pendingUser?.id) return;
  dashboardRefreshPending = visit;
  const ownerId = state.pendingUser.id;
  const identityEpoch = state.identityEpoch;
  const isCurrent = () => visit === dashboardVisit && state.currentScreen === 'dashboard'
    && state.identityEpoch === identityEpoch && state.pendingUser?.id === ownerId;
  const profileQuery = state.dashboard?.personalized_profile_id
    ? `?personalized_profile_id=${encodeURIComponent(state.dashboard.personalized_profile_id)}` : '';
  try {
    const response = await fetch(`/users/${encodeURIComponent(ownerId)}/session-bootstrap${profileQuery}`, {
      credentials: 'same-origin',
    });
    const payload = await readApiResponse(response, 'Не удалось обновить сведения');
    if (!isCurrent()) return;
    state.dashboard = payload.dashboard || state.dashboard;
    persistAssessmentContext();
    renderDashboard();
    void refreshAppeals();
    dashboardRefreshStatus.classList.add('hidden');
    scheduleDashboardRefresh();
  } catch (_error) {
    if (isCurrent()) {
      dashboardRefreshStatus.classList.remove('hidden');
      scheduleDashboardRefresh(DASHBOARD_RETRY_INTERVAL_MS);
    }
  } finally {
    if (dashboardRefreshPending === visit) dashboardRefreshPending = undefined;
  }
};

dashboardPanel.querySelector('#dashboard-manual-refresh')?.addEventListener('click', () => void refreshDashboard());
dashboardRefreshButton?.addEventListener('click', () => void refreshDashboard());
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && state.currentScreen === 'dashboard') void refreshDashboard();
});

export const openCompletedAssessment = async (card, trigger) => {
  const visit = dashboardVisit;
  const entryScreen = state.currentScreen;
  const stillListed = () => state.dashboard?.completed_assessments?.some(item =>
    item.assessment_id === card.assessment_id && item.assignment_id === card.assignment_id &&
    item.runtime_kind === card.runtime_kind &&
    ['open_processing', 'open_report'].includes(item.action));
  trigger?.parentElement?.querySelector('[data-outcome-error]')?.remove();
  const entryError = (denied = false) => {
    if (!current()) return;
    if (!trigger) openDashboard({ replaceUrl: true });
    const section = [...dashboardPanel.querySelectorAll('article[data-assessment-id]')]
      .find(node => node.dataset.assessmentId === card.assessment_id)?.querySelector('.participant-assessment-actions');
    if (!section) return;
    section.querySelector('[data-outcome-error]')?.remove();
    const message = document.createElement('span');
    message.dataset.outcomeError = '';
    message.setAttribute('role', 'status');
    message.textContent = denied ? 'Оценка недоступна. Обновите список оценок.' :
      'Не удалось проверить результат. Повторите проверку.';
    section.append(message);
  };
  const ownerId = state.pendingUser?.id;
  const identityEpoch = state.identityEpoch;
  const request = new AbortController();
  completedEntry?.abort();
  completedEntry = request;
  const current = () => completedEntry === request && state.currentScreen === entryScreen &&
    dashboardVisit === visit && state.pendingUser?.id === ownerId && state.identityEpoch === identityEpoch && stillListed();
  try {
    if (card.assignment_id && !isRetiredSpecialist(card)) {
      let runtime;
      try {
        const response = await fetchWithDeadline('/users/assessment/' + encodeURIComponent(card.assessment_id) + '/runtime', {
          credentials: 'same-origin', cache: 'no-store', signal: request.signal,
        }, 4000);
        runtime = await readApiResponse(response, 'Не удалось прочитать состояние оценки.', { isCurrent: current });
      } catch (error) {
        entryError([401, 403, 404].includes(error.status));
        return;
      }
      if (!current()) return;
      if (runtime?.assessment_id !== card.assessment_id || runtime.assignment_id !== card.assignment_id) {
        entryError(true);
        return;
      }
      if (usesWrittenOutcome(runtime)) {
        if (runtime.state !== 'collection_closed' || runtime.waiting_for_result !== true) {
          entryError();
          return;
        }
        await openAssessmentRun(card.assessment_id, { assignmentId: card.assignment_id, initialModel: runtime });
        return;
      }
    }
    const { loadProcessing } = await import('../screen-loaders.js');
    const { openProcessing } = await loadProcessing();
    if (current()) openProcessing({ assessmentId: card.assessment_id,
      confirmedCollection: { collection_status: 'collection_closed', close_reason: card.close_reason } });
  } finally {
    if (completedEntry === request) completedEntry = null;
  }
};

const performCardAction = async (card, _event) => {
  completedEntry?.abort();
  completedEntry = null;
  if (card.action === 'download_research_export' && card.cycle_id) {
    window.location.assign('/users/assessment/' + encodeURIComponent(card.cycle_id) + '/research-export');
    return;
  }
  if (card.runtime_kind === 'assessment' && card.assessment_id) {
    if (card.action === 'open_report' && card.report_id) {
      const ownerId = state.pendingUser?.id;
      const epoch = state.identityEpoch;
      const { openReportScreen } = await import('../screen-loaders.js');
      if (state.currentScreen === 'dashboard' && state.pendingUser?.id === ownerId && state.identityEpoch === epoch) {
        await openReportScreen({ returnTarget: 'home', m8AssessmentId: card.assessment_id, m8ReportId: card.report_id });
      }
      return;
    }
    if (card.action === 'open_processing') {
      await openCompletedAssessment(card, _event.currentTarget);
      return;
    }
    if (['prepare_assessment', 'resume_assessment'].includes(card.action)) {
      await openAssessmentRun(card.assessment_id, {
        assignmentId: card.assignment_id, prepare: card.action === 'prepare_assessment',
      });
      return;
    }
  }
  if (['acquaintance', 'open_readiness'].includes(card.action)) {
    const { openOnboardingScreen } = await import('../screen-loaders.js');
    await openOnboardingScreen({ readOnlyEntry: true, expectedAssignmentId: card.assignment_id });
    return;
  }
  await openAssignedAssessment();
};

const appendCardAction = (article, card, { primaryEntry, history }) => {
  if ((!card.action || !card.button_label) && (history || !card.rules)) return;
  const actions = document.createElement('div');
  actions.className = 'participant-assessment-actions';
  const button = document.createElement('button');
  if (primaryEntry) button.id = 'assessment-action-button';
  button.type = 'button';
  const secondary = history || card.action === 'open_processing';
  button.className = `${secondary ? 'ghost-button' : 'primary-button'} participant-assessment-action`;
  button.dataset.dashboardAction = card.action;
  button.dataset.cycleId = card.cycle_id || '';
  button.textContent = history && card.action === 'open_report' ? 'Открыть отчёт' : card.button_label;
  button.onclick = (event) => void performCardAction(card, event);
  if (history) {
    const status = document.createElement('span');
    status.className = 'participant-assessment-status';
    status.textContent = card.status_label;
    actions.append(status);
  }
  if (card.action && card.button_label) actions.appendChild(button);
  if (!history && card.rules) {
    const rules = document.createElement('button');
    rules.className = 'text-link';
    rules.type = 'button';
    rules.textContent = 'Условия прохождения';
    rules.onclick = () => {
      const { time_budget_seconds: budget, calendar_window_seconds: windowSeconds, participant_notice: notice } = card.rules;
      const body = document.createElement('div');
      for (const text of [
        budget > 0 ? `На выполнение оценки — ${Math.ceil(budget / 60)} мин.` : '',
        windowSeconds > 0 ? `Завершите оценку в течение ${windowSeconds / 3600} ч. после её начала.` : '',
        notice,
      ].filter(Boolean)) {
        const line = document.createElement('p'); line.textContent = text; body.append(line);
      }
      void showParticipantDialog(rules, { title: rules.textContent, body });
    };
    actions.append(rules);
  }
  article.appendChild(actions);
};

const buildCard = (card, { primaryEntry = false, history = false } = {}) => {
  const article = document.createElement('article');
  article.className = history ? 'participant-assessment-card participant-assessment-card--history'
    : 'card participant-assessment-card';
  if (card.assessment_id) article.dataset.assessmentId = card.assessment_id;
  if (card.assignment_id) article.dataset.assignmentId = card.assignment_id;
  article.dataset.cycleId = card.cycle_id || '';
  article.dataset.journeyState = card.journey_state || card.status;
  const main = document.createElement('div');
  main.className = 'participant-assessment-main';
  if (history) {
    const title = document.createElement('h3');
    title.className = 'participant-assessment-title';
    title.textContent = card.title;
    const details = document.createElement('p');
    details.className = 'participant-assessment-history-details';
    details.textContent = [formatAssessmentDate(card.closed_at), card.organization_name].filter(Boolean).join(' · ');
    main.append(title, details);
  } else {
    const top = document.createElement('div');
    top.className = 'participant-assessment-top';
    const label = document.createElement('span');
    label.className = 'participant-assessment-label';
    label.textContent = 'Текущая оценка';
    top.append(label);
    const status = document.createElement('span');
    status.className = 'participant-assessment-status';
    status.textContent = card.status_label;
    top.appendChild(status);
    const title = document.createElement('h2');
    title.className = 'participant-assessment-title';
    title.textContent = card.title;
    const description = document.createElement('p');
    description.className = 'participant-assessment-description';
    description.textContent = card.description;
    main.append(top, title);
    if (card.organization_name) {
      const organization = document.createElement('p');
      organization.className = 'participant-assessment-organization';
      organization.textContent = card.organization_name;
      main.append(organization);
    }
    main.append(description);
    const metadata = document.createElement('dl');
    metadata.className = 'participant-assessment-metadata';
    assessmentMetadata(card).filter(({ label }) => label !== 'Организация').forEach(({ label, value }) => {
      const item = document.createElement('div');
      const term = document.createElement('dt'); term.textContent = label;
      const detail = document.createElement('dd'); detail.textContent = value;
      item.append(term, detail); metadata.appendChild(item);
    });
    if (metadata.children.length) main.appendChild(metadata);
    const { completed_positions: done, planned_total: total } = card;
    if (Number.isInteger(done) && Number.isInteger(total) && total > 0 && done >= 0 && done <= total) {
      const label = document.createElement('div');
      label.className = 'participant-assessment-progress';
      const text = document.createElement('span'); text.textContent = card.runtime_kind === 'assessment' ? 'Выполнено ситуаций' : 'Завершено ситуаций';
      const count = document.createElement('strong'); count.textContent = `${done} из ${total}`;
      const meter = document.createElement('progress');
      meter.setAttribute('aria-label', text.textContent);
      meter.max = total;
      meter.value = done;
      label.append(text, count, meter);
      main.append(label);
    }
  }
  if (card.preparation) renderPreparation(main, card.preparation, { compact: true });
  article.appendChild(main);
  appendCardAction(article, card, { primaryEntry, history });
  return article;
};

const cardModels = new WeakMap();
let renderedOwner = null;
let renderedEpoch = null;
const cardBody = (card) => JSON.stringify({ ...card, preparation: null, action: null, button_label: null });
const rememberCard = (article, card, options) => cardModels.set(article, {
  body: cardBody(card), history: options.history, statusLabel: card.status_label, rules: JSON.stringify(card.rules),
  preparation: card.preparation && { ...card.preparation },
});
const updateCard = (article, card, options) => {
  const previous = cardModels.get(article);
  const main = article.querySelector('.participant-assessment-main');
  let preparation = main.querySelector('[data-preparation-status]');
  // Keep the actual disclosure, selection and controls attached during a read.
  if (previous.body !== cardBody(card) || previous.history !== options.history) {
    const next = buildCard({ ...card, preparation: null, action: null }, options);
    for (const child of [...main.children]) if (child !== preparation) child.remove();
    for (const child of [...next.querySelector('.participant-assessment-main').children]) main.insertBefore(child, preparation);
  }
  article.className = options.history ? 'participant-assessment-card participant-assessment-card--history' : 'card participant-assessment-card';
  article.dataset.journeyState = card.journey_state || card.status;
  if (preparation && (!card.preparation || !card.preparation.reference
      || preparation.dataset.preparationReferenceId !== card.preparation.reference
      || previous.preparation?.operation_id !== card.preparation.operation_id
      || previous.preparation?.kind !== card.preparation.kind)) {
    preparation.remove(); preparation = null;
  }
  if (card.preparation) renderPreparation(main, card.preparation, { compact: true });
  const actions = article.querySelector('.participant-assessment-actions');
  const button = actions?.querySelector('button');
  if (button && card.action && card.button_label && button.dataset.dashboardAction === card.action
      && previous.statusLabel === card.status_label && previous.history === options.history
      && previous.rules === JSON.stringify(card.rules)) {
    button.id = options.primaryEntry ? 'assessment-action-button' : '';
    button.textContent = options.history && card.action === 'open_report' ? 'Открыть отчёт' : card.button_label;
    button.className = `${options.history || card.action === 'open_processing' ? 'ghost-button' : 'primary-button'} participant-assessment-action`;
    button.onclick = (event) => void performCardAction(card, event);
  } else {
    actions?.remove(); appendCardAction(article, card, options);
  }
  rememberCard(article, card, options);
  return article;
};

const renderCards = (container, cards, emptyTitle, emptyDescription, reusable) => {
  if (cards.length) {
    const nodes = cards.map((card, index) => {
      const options = {
        primaryEntry: container === currentAssessments && index === 0,
        history: container === completedAssessments,
      };
      const key = card.assessment_id || card.cycle_id;
      const existing = key && reusable.get(key);
      if (existing) { reusable.delete(key); return updateCard(existing, card, options); }
      const article = buildCard(card, options); rememberCard(article, card, options); return article;
    });
    for (const child of [...container.children]) if (!nodes.includes(child)) child.remove();
    nodes.forEach((node, index) => {
      const before = container.children[index] || null;
      if (before !== node) {
        // moveBefore preserves focus/selection when the platform supports it.
        if (container.moveBefore && node.isConnected) container.moveBefore(node, before);
        else container.insertBefore(node, before);
      }
    });
    return;
  }
  container.replaceChildren();
  const empty = document.createElement('div');
  empty.className = 'card participant-assessment-empty';
  const title = document.createElement('strong');
  title.textContent = emptyTitle;
  const description = document.createElement('p');
  description.textContent = emptyDescription;
  empty.append(title, description);
  container.appendChild(empty);
};

export const renderDashboard = () => {
  const dashboard = state.dashboard || {};
  const user = state.pendingUser;
  const sameOwner = renderedOwner === user?.id && renderedEpoch === state.identityEpoch;
  const reusable = new Map(sameOwner ? [...dashboardPanel.querySelectorAll('article[data-cycle-id]')]
    .map(node => [node.dataset.assessmentId || node.dataset.cycleId, node]).filter(([key]) => key) : []);
  if (!sameOwner) dashboardPanel.querySelector('#dashboard-appeals')?.replaceChildren();
  renderedOwner = user?.id; renderedEpoch = state.identityEpoch;
  // Capture at application time, after the request: the user's latest focus wins.
  const focused = document.activeElement;
  const focusedCard = focused?.closest?.('article[data-cycle-id]');
  const cardId = sameOwner && (focusedCard?.dataset.assessmentId || focusedCard?.dataset.cycleId);
  const wasSummary = focused?.tagName === 'SUMMARY';
  const wasCopy = focused?.hasAttribute?.('data-preparation-copy');
  const wasAction = focused?.hasAttribute?.('data-dashboard-action');
  dashboardGreeting.textContent = 'Мои оценки';
  const current = Array.isArray(dashboard.current_assessments) ? dashboard.current_assessments.filter(availableCard) : [];
  const completed = Array.isArray(dashboard.completed_assessments) ? dashboard.completed_assessments : [];
  currentAssessmentsTitle.textContent = current.length > 1 ? 'Текущие оценки' : 'Текущая оценка';
  renderCards(currentAssessments, current, 'Пока нет назначенных оценок', 'Когда вам назначат оценку, она появится здесь', reusable);
  renderCards(completedAssessments, completed, 'Здесь появятся результаты ваших оценок', 'Завершённые оценки пока отсутствуют', reusable);
  if (cardId && (wasSummary || wasCopy || wasAction)
      && (!focused.isConnected || (document.activeElement === document.body && focused !== document.activeElement))) {
    const card = [...dashboardPanel.querySelectorAll('article[data-cycle-id]')].find(node => (node.dataset.assessmentId || node.dataset.cycleId) === cardId);
    const target = (focused.isConnected ? focused : null)
      || (wasSummary || wasCopy ? card?.querySelector('summary') : null)
      || card?.querySelector('[data-dashboard-action]') || card?.querySelector('.participant-assessment-title')
      || currentAssessmentsTitle;
    if (!['SUMMARY', 'BUTTON'].includes(target.tagName)) target.tabIndex = -1;
    target.focus({ preventScroll: true });
  }
};

export const openDashboard = ({ refresh = false, replaceUrl = false, fromAccountMenu = false } = {}) => {
  dashboardVisit += 1;
  setCurrentScreen('dashboard');
  persistAssessmentContext();
  syncUrlState('dashboard', { replace: replaceUrl, fromAccountMenu });
  hideAllPanels();
  renderDashboard();
  void refreshAppeals();
  dashboardPanel.classList.remove('hidden');
  dashboardRefreshStatus.classList.add('hidden');
  if (refresh) void refreshDashboard();
  else scheduleDashboardRefresh();
};

export const hasIncompleteAssessment = () =>
  (state.dashboard?.current_assessments || []).some((card) => availableCard(card) && ['active', 'paused', 'interrupted', 'between', 'waiting'].includes(card.status));

export const hasAssessmentHistory = () => {
  const hasCycles = (state.dashboard?.completed_assessments || []).length > 0;
  const hasProfileSessions = Array.isArray(state.profileSummary?.sessions) && state.profileSummary.sessions.length > 0;
  return hasCycles || hasProfileSessions || safeStorage.getItem(STORAGE_KEYS.assessmentCompletedOnce) === '1';
};

export const hasCompletedAssessmentBefore = () =>
  hasAssessmentHistory() || Boolean(state.assessmentSessionId) ||
  safeStorage.getItem(STORAGE_KEYS.assessmentCompletedOnce) === '1';
