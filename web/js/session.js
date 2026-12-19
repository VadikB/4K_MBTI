import { state, persistAssessmentContext, clearAssessmentContext } from './state.js';
import { advanceSessionGeneration, getSessionGeneration, readApiResponse, fetchWithDeadline } from './api.js';
import { refreshAppHeader } from './components/app-header.js';
import { resetChatScreen } from './screen-loaders.js';
import { returnToStart } from './router.js';
import { applyLogoutButtonPendingState, resetLogoutButtonsState } from './logout-ui.js';
import { authError } from './dom.js';
import { showError } from './components/errors.js';
import { showParticipantDialog } from './components/participant-dialog.js';
import { clearOwnerDrafts, hasUnconfirmedDrafts } from './answer-drafts.js';

const clearProfileDisplay = () => {
  document.getElementById('profile-avatar-image')?.removeAttribute('src');
  document.getElementById('profile-avatar-image')?.classList.add('hidden');
  document.getElementById('profile-avatar')?.replaceChildren();
  for (const id of ['profile-full-name', 'profile-email', 'profile-phone', 'profile-telegram', 'profile-job-description', 'profile-company-industry']) {
    const field = document.getElementById(id);
    if (field) field.value = '';
  }
  for (const id of ['profile-name', 'profile-role', 'profile-history-list', 'profile-save-status', 'chat-profile-confirmation', 'm8-report-skills', 'm8-report-recommendations', 'm8-report-metadata', 'm8-report-state', 'm8-report-coverage', 'm8-report-limitations', 'm8-report-recommendation-notices']) {
    document.getElementById(id)?.replaceChildren();
  }
  const download = document.getElementById('report-download-button');
  if (download) { delete download.dataset.m8ReportId; download.disabled = true; }
  const total = document.getElementById('profile-total-assessments');
  const completed = document.getElementById('profile-completed-assessments');
  if (total) total.textContent = 'нет данных';
  if (completed) completed.textContent = 'нет данных';
};

const wait = (ms) =>
  new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });

const postLogoutWithTimeout = async (timeoutMs = 900) => {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    await fetch('/users/session/logout', {
      method: 'POST',
      credentials: 'same-origin',
      keepalive: true,
      signal: controller.signal,
    });
  } catch (_error) {
    // ignore logout network issues and still clear local state
  } finally {
    window.clearTimeout(timeoutId);
  }
};

export const isMissingUserError = (error) => {
  const message = String(error?.message || '').toLowerCase();
  return message.includes('user not found') || message.includes('пользователь не найден');
};

export const resetStaleUserState = async ({ advance = true, broadcast = true } = {}) => {
  const recoveryGeneration = advance
    ? advanceSessionGeneration({ broadcast })
    : getSessionGeneration();
  clearAssessmentContext();
  clearProfileDisplay();
  state.sessionId = null;
  state.pendingUser = null;
  state.dashboard = null;
  state.isAdmin = false;
  state.canAdmin = false;
  state.activeArea = 'assessment';
  state.adminDashboard = null;
  state.pendingAgentMessage = null;
  state.pendingRoleOptions = [];
  state.pendingNoChangesQuickReply = false;
  state.assessmentSessionId = null;
  state.assessmentSessionCode = null;
  state.assessmentTotalCases = 0;
  returnToStart();
  // Clear old feedback synchronously. The caller may render the current 401
  // error while the lazy chat module is still loading; cleanup must retain it.
  showError(authError, '');
  // A late 401 can belong to another tab's old session. Never revoke the
  // current shared-cookie session here; explicit logout owns that operation.
  try {
    await resetChatScreen({
      shouldReset: () => getSessionGeneration() === recoveryGeneration,
      preserveAuthFeedback: true,
    });
  } catch (_error) {
    // Expired sessions must still return to auth if lazy screen cleanup fails.
  }
};

const selectedProfileQuery = () => state.dashboard?.personalized_profile_id
  ? '?personalized_profile_id=' + encodeURIComponent(state.dashboard.personalized_profile_id) : '';

export const applyAuthenticatedAccount = (data) => {
  state.pendingUser = data.user || null;
  state.canAdmin = typeof data.is_admin === 'boolean' ? data.is_admin : null;
  state.isAdmin = state.canAdmin === true;
  state.adminDashboard = data.admin_dashboard || null;
  state.accountOrganizationName = data.organization?.organization_name || '';
};

let organizationReadGeneration = null;

// Bootstrap includes the cabinet. Read the selected membership from the session when the menu needs it.
export const loadAccountOrganization = async () => {
  const generation = getSessionGeneration();
  const ownerId = state.pendingUser?.id;
  if (state.accountOrganizationName !== null || !ownerId ||
      state.authenticatedSessionGeneration !== generation || organizationReadGeneration === generation) return;
  organizationReadGeneration = generation;
  try {
    const response = await fetchWithDeadline('/users/session/restore', { credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) return;
    const data = await response.json();
    if (getSessionGeneration() !== generation || state.pendingUser?.id !== ownerId ||
        !data.authenticated || data.user?.id !== ownerId) return;
    state.accountOrganizationName = data.organization?.organization_name || '';
    refreshAppHeader();
  } catch { /* The other account fields remain available. */ }
  finally {
    if (organizationReadGeneration === generation) organizationReadGeneration = null;
  }
};

export const restoreServerSession = async () => {
  let restoreAssessmentArea = state.canAdmin && state.activeArea === 'assessment';
  const response = await fetchWithDeadline('/users/session/restore' + selectedProfileQuery(), {
    credentials: 'same-origin',
  });
  const data = await readApiResponse(response, 'Не удалось восстановить пользовательскую сессию.');
  if (!data.authenticated || !data.user) {
    return false;
  }
  restoreAssessmentArea = restoreAssessmentArea && !data.admin_dashboard?.is_superadmin &&
    Number(state.pendingUser?.id) === Number(data.user.id);
  if (state.pendingUser?.id !== data.user.id) { clearAssessmentContext(); clearProfileDisplay(); }
  state.authenticatedSessionGeneration = advanceSessionGeneration({ broadcast: false });
  applyAuthenticatedAccount(data);
  state.dashboard = data.dashboard || null;
  if (state.isAdmin) {
    state.activeArea = restoreAssessmentArea ? 'assessment' : 'management';
    state.isAdmin = !restoreAssessmentArea;
    state.sessionId = null;
    state.pendingAgentMessage = null;
    state.pendingRoleOptions = [];
    state.pendingNoChangesQuickReply = false;
    if (!restoreAssessmentArea && !state.currentScreen?.startsWith('admin')) {
      state.currentScreen = 'admin-organizations';
    }
  } else if (!state.currentScreen || state.currentScreen === 'auth') {
    state.currentScreen = 'auth';
  }
  persistAssessmentContext();
  return true;
};

export const restoreLocalUserSession = async () => {
  if (!state.pendingUser?.id) {
    return false;
  }

  try {
    const restoreAssessmentArea = state.canAdmin && state.activeArea === 'assessment';
    const response = await fetchWithDeadline('/users/' + state.pendingUser.id + '/session-bootstrap' + selectedProfileQuery(), {
      credentials: 'same-origin',
    });
    const data = await readApiResponse(response, 'Не удалось восстановить локальную пользовательскую сессию.');
    if (state.pendingUser?.id !== data.user.id) { clearAssessmentContext(); clearProfileDisplay(); }
    state.authenticatedSessionGeneration = advanceSessionGeneration({ broadcast: false });
    applyAuthenticatedAccount(data);
    if (!Object.hasOwn(data, 'organization')) state.accountOrganizationName = null;
    state.dashboard = data.dashboard;
    if (state.isAdmin) {
      state.activeArea = restoreAssessmentArea && !state.adminDashboard?.is_superadmin ? 'assessment' : 'management';
      state.isAdmin = state.activeArea === 'management';
      state.sessionId = null;
      state.pendingAgentMessage = null;
      state.pendingRoleOptions = [];
      state.pendingNoChangesQuickReply = false;
      if (!restoreAssessmentArea && !state.currentScreen?.startsWith('admin')) {
        state.currentScreen = 'admin-organizations';
      }
    } else if (!state.currentScreen || state.currentScreen === 'auth') {
      state.currentScreen = 'auth';
    }
    persistAssessmentContext();
    return true;
  } catch (error) {
    if (isMissingUserError(error)) {
      await resetStaleUserState();
      return false;
    }
    throw error;
  }
};

export const loadUserJourneyState = async ({ allowAdmin = false } = {}) => {
  if (!state.pendingUser?.id || (state.isAdmin && !allowAdmin)) {
    return null;
  }
  const response = await fetchWithDeadline('/users/' + state.pendingUser.id + '/journey-state' + selectedProfileQuery(), {
    credentials: 'same-origin',
  });
  return readApiResponse(response, 'Не удалось определить следующий шаг пользователя.');
};

let logoutInProgress = false;
export const isLogoutInProgress = () => logoutInProgress;

export const logoutAndReturnToStart = async (trigger = null, { pendingButton = trigger } = {}) => {
  if (logoutInProgress) return;
  const ownerId = String(state.pendingUser?.id || '');
  const draftState = { ownerId, unsynced: false };
  window.dispatchEvent(new CustomEvent('agent4k:before-logout', { detail: draftState }));
  let unsynced = draftState.unsynced;
  try { unsynced ||= hasUnconfirmedDrafts(ownerId); } catch { unsynced = true; }
  const unsyncedNotice = 'Последние изменения черновика ещё не подтверждены сервером. После выхода локальная копия будет удалена. Скопируйте текст, если он нужен.';
  const exitBody = unsynced ? unsyncedNotice : 'Подтверждённые ответы и результаты сохранятся.';
  const epoch = state.identityEpoch;
  const inline = draftState.confirmInAssessment?.(trigger, exitBody);
  const participantExit = ['dashboard', 'interview', 'onboarding'].includes(state.currentScreen);
  if (inline) {
    if (!await inline || epoch !== state.identityEpoch) return;
  } else if (participantExit) {
    const confirmed = await showParticipantDialog(trigger, {
      title: 'Выйти из кабинета?',
      body: exitBody,
      cancel: 'Остаться',
      confirm: 'Выйти',
    });
    if (!confirmed || epoch !== state.identityEpoch) return;
  } else if (unsynced && !window.confirm(unsyncedNotice + ' Выйти?')) return;
  // Explicit logout removes this owner's local input. Expired sessions preserve
  // the buffer until this same owner authenticates again.
  try { clearOwnerDrafts(ownerId); } catch { /* unavailable storage has no reliable copy */ }
  try {
    for (const key of Object.keys(window.sessionStorage)) {
      if (key.startsWith('agent4k.assessmentDraft:')) {
        const context = JSON.parse(window.sessionStorage.getItem(key + ':context') || 'null');
        if (context?.ownerId === ownerId) {
          window.sessionStorage.removeItem(key); window.sessionStorage.removeItem(key + ':context');
        }
      }
      if (key.startsWith('agent4k.assessmentPending:') && key.endsWith(':' + ownerId)) window.sessionStorage.removeItem(key);
    }
  } catch { /* local storage may be disabled */ }
  logoutInProgress = true;
  advanceSessionGeneration();
  const restoreButton = applyLogoutButtonPendingState(pendingButton);
  const startedAt = Date.now();
  try {
    clearAssessmentContext();
    clearProfileDisplay();
    await postLogoutWithTimeout();
    const elapsed = Date.now() - startedAt;
    if (elapsed < 250) {
      await wait(250 - elapsed);
    }
    clearAssessmentContext();
    try {
      await resetChatScreen();
    } catch (_error) {
      // The user must still be able to return to auth even if lazy screen reset fails.
    }
    returnToStart();
    if (participantExit) window.dispatchEvent(new Event('agent4k:participant-signed-out'));
  } catch (_error) {
    restoreButton();
    throw _error;
  } finally {
    logoutInProgress = false;
    resetLogoutButtonsState();
  }
};

// Another tab can replace the shared session cookie without changing this tab's memory.
let checkingVisibleOwner = false;
const reconcileVisibleOwner = async () => {
  if (checkingVisibleOwner || !state.pendingUser?.id || !['reports','report','profile','interview'].includes(state.currentScreen)) return;
  checkingVisibleOwner = true;
  const ownerId = state.pendingUser.id; const epoch = state.identityEpoch;
  try {
    const response = await fetch('/users/session/restore', {credentials:'same-origin', cache:'no-store'});
    const data = await response.json();
    if (state.identityEpoch !== epoch) return;
    if (!response.ok || !data.authenticated || data.user?.id !== ownerId) {
      clearAssessmentContext(); clearProfileDisplay(); returnToStart();
    }
  } catch (_) {
    // Fail closed locally; never log out a different tab's current server session.
    if (state.identityEpoch === epoch) { clearAssessmentContext(); clearProfileDisplay(); returnToStart(); }
  } finally { checkingVisibleOwner = false; }
};
window.addEventListener('focus', () => { void reconcileVisibleOwner(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) void reconcileVisibleOwner(); });
