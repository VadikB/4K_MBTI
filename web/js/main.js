import { loadAssessmentRun } from './screen-loaders.js';
import { APP_RELEASE, PERSONAL_DATA_CONSENT_URL, PRIVACY_POLICY_URL } from './config.js';
import { authPanel, emailInput, authTokenForm, magicTokenInput, authStatus, authError } from './dom.js';
import { resolveReleaseVersion } from './release-version.js';
import {
  state,
  safeStorage,
  STORAGE_KEYS,
  restoreAssessmentContext,
  restoreAssessmentContextFromParams,
  clearAssessmentContext,
  applyJourneyAssessmentContext,
  persistAssessmentContext,
} from './state.js';
import {
  restoreServerSession,
  restoreLocalUserSession,
  loadUserJourneyState,
  resetStaleUserState,
  isLogoutInProgress,
} from './session.js';
import {
  advanceSessionGeneration,
  authenticatedJourneyErrorMessage,
  installSessionRequestTracking,
  registerUnauthorizedResponseHandler,
  fetchWithDeadline,
} from './api.js';
import { hideAllPanels, returnToStart, openAcquaintanceWaiting } from './router.js';
import { initPlatformNavigation, isPlatformScreen, openPlatformRoute } from './platform-navigation.js';
import { initAppFooter } from './components/app-footer.js';
import { initAccountNavigation } from './account-navigation.js';
import { activateOrganizationInvitation, handleAuthActionToken, initWiring, verifyEmailMagicLinkToken } from './wiring.js';
import {
  openProcessingScreen,
  openReportScreen,
  openOnboardingScreen,
  openWelcomeScreenLazy,
  openPrechatScreen,
  openChatScreen,
  openProfileScreen,
  openReportsScreen,
  openAdminDashboardScreen,
  loadAdminDashboardData,
  openAdminOrganizationsScreen,
  openAdminRegressionTestsScreen,
  openAdminPromptLabScreen,
  openAdminReportsScreen,
  openAdminMethodologyScreen,
  loadAdminMethodologyData,
  loadDashboard,
  loadAdminDashboard,
} from './screen-loaders.js';

const syncRuntimeReleaseNumber = async (setRelease) => {
  try {
    const response = await fetchWithDeadline('/users/version', {
      credentials: 'omit',
      cache: 'no-store',
    });
    if (!response.ok) {
      return;
    }
    const payload = await response.json();
    setRelease(resolveReleaseVersion(payload?.version, APP_RELEASE));
  } catch (_error) {
    // The footer still shows the current year when version metadata is unavailable.
  }
};

installSessionRequestTracking();
initWiring();
initPlatformNavigation();
initAccountNavigation();
const setFooterRelease = initAppFooter({
  privacyPolicyUrl: PRIVACY_POLICY_URL,
  personalDataConsentUrl: PERSONAL_DATA_CONSENT_URL,
});
void syncRuntimeReleaseNumber(setFooterRelease);

const sessionRestorePanel = document.getElementById('session-restore-panel');

const resetInitialState = () => {
  advanceSessionGeneration({ broadcast: false });
  state.sessionId = null;
  state.completed = false;
  state.isChatSubmitting = false;
  state.pendingAgentMessage = null;
  state.pendingActionOptions = [];
  state.pendingConsentTitle = null;
  state.pendingConsentText = null;
  state.pendingUser = null;
  state.dashboard = null;
  state.isAdmin = false;
  state.adminDashboard = null;
  state.pendingRoleOptions = [];
  state.pendingNoChangesQuickReply = false;
  state.assessmentSessionCode = null;
  state.assessmentSessionId = null;
  state.assessmentTotalCases = 0;
  state.currentScreen = 'auth';
  hideAllPanels();
  sessionRestorePanel.removeAttribute('data-internal-error');
  sessionRestorePanel.classList.remove('hidden');
  if (authTokenForm) {
    authTokenForm.classList.add('hidden');
  }
  if (authStatus) {
    authStatus.textContent = '';
    authStatus.classList.add('hidden');
  }
  if (magicTokenInput) {
    magicTokenInput.value = '';
  }
  if (emailInput) {
    emailInput.disabled = false;
    emailInput.focus();
  }
};

registerUnauthorizedResponseHandler(resetStaleUserState);

const bootApp = async () => {
  resetInitialState();
  const params = new URLSearchParams(window.location.search);
  const authTokenFromLink = String(params.get('token') || '').trim();
  const authAction = String(params.get('auth_action') || '').trim();
  let invitationToken = String(params.get('invite') || '').trim();
  if (authAction === 'password_reset') {
    try { window.sessionStorage.removeItem('agent4k.organizationInvitationToken'); } catch (_error) { /* optional */ }
    invitationToken = '';
  } else if (!invitationToken) {
    try { invitationToken = String(window.sessionStorage.getItem('agent4k.organizationInvitationToken') || '').trim(); } catch (_error) { /* optional */ }
  }
  if (invitationToken && !authTokenFromLink) {
    try {
      const organization = await activateOrganizationInvitation(invitationToken);
      if (organization?.personal) {
        hideAllPanels();
        authPanel.classList.remove('hidden');
        // A personal invitation is a complete, priority auth route. Do not let
        // stale local state or another server session replace its recipient.
        return;
      }
    } catch (error) {
      try { window.sessionStorage.removeItem('agent4k.organizationInvitationToken'); } catch (_storageError) { /* optional */ }
      if (authError) {
        authError.textContent = error.message;
        authError.hidden = false;
      }
    }
  }
  if (params.get('reset') === '1') {
    clearAssessmentContext();
    try {
      await fetch('/users/session/logout', {
        method: 'POST',
        credentials: 'same-origin',
      });
    } catch (_error) {
      // ignore reset cleanup network issues
    }
    window.history.replaceState({}, '', '/?ui=' + Date.now());
  }
  const screen = params.get('screen') || (safeStorage.getItem(STORAGE_KEYS.completionPending) ? 'processing' : null);
  const fromAccountMenu = params.get('source') === 'account-menu';
  restoreAssessmentContext();
  restoreAssessmentContextFromParams(params);
  if (authTokenFromLink) {
    document.getElementById('session-restore-panel')?.classList.add('hidden');
    authPanel.classList.remove('hidden');
    if (authStatus) {
      authStatus.textContent = 'Подтверждаем ссылку для входа...';
      authStatus.classList.remove('hidden');
    }
    window.history.replaceState({}, '', '/?ui=' + Date.now());
    if (authAction === 'email_verification' || authAction === 'password_reset') {
      await handleAuthActionToken(authAction, authTokenFromLink);
    } else {
      authTokenForm?.classList.remove('hidden');
      if (magicTokenInput) magicTokenInput.value = authTokenFromLink;
      await verifyEmailMagicLinkToken(authTokenFromLink);
    }
    return;
  }
  if (screen && screen !== 'processing' && screen !== 'report') {
    state.currentScreen = screen;
  }
  const hadStoredPendingUser = Boolean(state.pendingUser?.id);
  let restoredServerSession = false;

  if (!state.pendingUser?.id) {
    try {
      restoredServerSession = await restoreServerSession();
    } catch (error) {
      console.error('Failed to restore server session', error);
      if (error?.status !== 401) {
        showSessionRestoreFailure();
        return;
      }
    }
  }

  // A fresh administrator session includes management data only. Resolve the participant's
  // own card before routing the assessment link, just as on a subsequent page load.
  const needsParticipantDashboard = screen === 'processing' && params.get('assessment_id')
    && state.canAdmin && !state.adminDashboard?.is_superadmin && !state.dashboard;
  if ((hadStoredPendingUser || !restoredServerSession || needsParticipantDashboard) && state.pendingUser?.id) {
    try {
      await restoreLocalUserSession();
    } catch (error) {
      console.error('Failed to restore local user session', error);
      if (error?.status !== 401) {
        showSessionRestoreFailure();
        return;
      }
    }
  }

  if (state.canAdmin && state.adminDashboard?.is_superadmin && screen !== 'profile' &&
      !isPlatformScreen(state.currentScreen)) {
    state.currentScreen = 'admin-organizations';
    state.activeArea = 'management';
    state.isAdmin = true;
    window.history.replaceState({}, '', '/?screen=admin-organizations');
    persistAssessmentContext();
  }

  if (state.canAdmin && screen && !state.adminDashboard?.is_superadmin) {
    if (screen === 'admin-assessment-empty') {
      state.activeArea = 'assessment';
      state.isAdmin = false;
    } else if (screen.startsWith('admin')) {
      state.activeArea = 'management';
      state.isAdmin = true;
    } else if (
      ['auth-complete', 'onboarding', 'dashboard', 'ai-welcome', 'prechat', 'interview', 'reports', 'processing', 'chat', 'assessment-run'].includes(screen)
      || (screen === 'report' && params.get('report_access') !== 'customer')
    ) {
      state.activeArea = 'assessment';
      state.isAdmin = false;
    }
    persistAssessmentContext();
  }

  if (state.pendingUser?.id) {
    if (openPlatformRoute(window.location.href, { preserveUrl: false })) return;
    if (screen === 'profile' && state.canAdmin) {
      await openProfileScreen({ replaceUrl: true, fromAccountMenu });
      return;
    }
    if (state.canAdmin && !state.adminDashboard?.is_superadmin && ['dashboard', 'admin-assessment-empty'].includes(screen)) {
      try {
        const admin = await loadAdminDashboard();
        await admin.openAdminAssessmentDashboard({ restore: true });
      } catch (error) {
        showSessionRestoreFailure(authenticatedJourneyErrorMessage(error), { internal: true });
      }
      return;
    }
    if (screen === 'onboarding' && fromAccountMenu && state.canAdmin === false) {
      await openOnboardingScreen({ fromAccountMenu: true, replaceUrl: true });
      return;
    }
    if (state.currentScreen === 'admin-prompt-lab' && state.isAdmin) {
      void openAdminPromptLabScreen();
      return;
    }
    if (screen === 'report' && state.isAdmin && params.get('report_access') === 'customer'
      && (params.get('assessment_id') || params.get('cycle_id')) && params.get('report_id')) {
      await openReportScreen({
        m8CycleId: params.get('cycle_id'),
        m8AssessmentId: params.get('assessment_id'),
        m8ReportId: params.get('report_id'),
        customerAccess: true,
        returnTarget: window.history.state?.reportReturnTarget === 'admin-organizations'
          ? 'admin-organizations' : 'admin-reports',
        returnToManagement: window.history.state?.returnToManagement === true,
      });
      return;
    }
    if (screen === 'assessment-run' && params.get('assessment_id')) {
      const { openAssessmentRun } = await import('./screens/assessment-run.js');
      await openAssessmentRun(params.get('assessment_id'));
      return;
    }
    if (state.currentScreen === 'admin-organizations' && state.isAdmin) {
      void openAdminOrganizationsScreen({ preserveView: state.adminDashboard?.is_superadmin !== true });
      return;
    }
    if (['admin-platform-problems', 'admin-platform-checks'].includes(state.currentScreen) && state.isAdmin) {
      window.history.replaceState({}, '', '/?screen=admin-organizations');
      await openAdminOrganizationsScreen();
      return;
    }
    if (state.currentScreen === 'admin-regression-tests' && state.isAdmin) {
      void openAdminRegressionTestsScreen();
      return;
    }
    if (state.currentScreen === 'admin-reports' && state.isAdmin) {
      void openAdminReportsScreen();
      return;
    }
    if (state.currentScreen === 'admin-methodology' && state.isAdmin) {
      try {
        await loadAdminMethodologyData();
      } catch (error) {
        console.error('Failed to restore admin methodology', error);
      }
      void openAdminMethodologyScreen();
      return;
    }
    if (state.currentScreen === 'admin' && state.isAdmin) {
      try {
        await loadAdminDashboardData(state.adminPeriodKey || '30d');
      } catch (error) {
        console.error('Failed to restore admin dashboard', error);
      }
      await openAdminDashboardScreen();
      return;
    }
    if (!state.isAdmin) {
      try {
        if (screen === 'report' && (params.get('assessment_id') || params.get('cycle_id'))) {
          await openReportScreen({
            m8CycleId: params.get('cycle_id'), m8AssessmentId: params.get('assessment_id'), m8ReportId: params.get('report_id'),
            previousReportId: params.get('previous_report_id') || '', comparisonView: params.get('report_view') === 'comparison',
            returnTarget: window.history.state?.reportReturnTarget ?? (params.get('report_id') ? 'reports' : 'home'),
          });
          return;
        }
        if (screen === 'report') {
          await openReportsScreen();
          const notice = document.createElement('p');
          notice.className = 'report-empty-state';
          notice.setAttribute('role', 'status');
          notice.textContent = 'Старая ссылка не указывает на прохождение. Выберите отчёт по программе и дате.';
          document.getElementById('profile-history-list')?.prepend(notice);
          return;
        }
        const outcomeAssessmentId = screen === 'processing' && (params.get('assessment_id') || params.get('cycle_id'));
        if (outcomeAssessmentId) {
          const card = state.dashboard?.completed_assessments?.find(item =>
            item.runtime_kind === 'assessment' && item.assessment_id === outcomeAssessmentId &&
            item.assignment_id && ['open_processing', 'open_report'].includes(item.action));
          if (card && params.get('assessment_id')) {
            const owner = state.pendingUser?.id;
            const epoch = state.identityEpoch;
            const screenAtEntry = state.currentScreen;
            const dashboard = await loadDashboard();
            if (owner === state.pendingUser?.id && epoch === state.identityEpoch && screenAtEntry === state.currentScreen) {
              await dashboard.openCompletedAssessment(card);
            }
          } else await openProcessingScreen({ assessmentId: outcomeAssessmentId });
          return;
        }
        const journey = await loadUserJourneyState();
        applyJourneyAssessmentContext(journey);
        if (fromAccountMenu && screen === 'profile') {
          await openProfileScreen({ fromAccountMenu, replaceUrl: true });
          return;
        }
        if (fromAccountMenu && screen === 'dashboard') {
          const dashboard = await loadDashboard();
          dashboard.openDashboard({ fromAccountMenu, replaceUrl: true, refresh: !state.dashboard });
          return;
        }
        if (journey?.next_action === 'wait_for_acquaintance_data') {
          openAcquaintanceWaiting(journey.acquaintance?.readiness);
          return;
        }
        if (journey?.next_action === 'complete_profile') {
          const profileRecovery = await import('./screens/profile-recovery.js');
          await profileRecovery.recoverProfileCompletionForAssessment({ resumeAssessment: false });
          return;
        }
        if (journey?.next_action === 'show_onboarding') {
          await openOnboardingScreen({
            currentStep: Number(journey.onboarding?.current_step || 0),
          });
          return;
        }
        if (journey?.next_action === 'resume_assessment') {
          await (await loadAssessmentRun()).openAssignedAssessment();
          return;
        }
        if (['show_processing', 'show_assessment_error'].includes(journey?.next_action)) {
          await openProcessingScreen();
          return;
        }
        if (journey?.next_action === 'show_dashboard') {
          if (state.currentScreen === 'profile') {
            await openProfileScreen();
            return;
          }
          if (state.currentScreen === 'reports') {
            await openReportsScreen();
            return;
          }
          const dashboardModule = await loadDashboard();
          dashboardModule.openDashboard();
          return;
        }
        throw new Error(`Unknown journey action: ${journey?.next_action || 'empty'}`);
      } catch (error) {
        console.error('Failed to route by server journey state', error);
        if (fromAccountMenu && state.pendingUser?.id) {
          showSessionRestoreFailure(authenticatedJourneyErrorMessage(error), { internal: true });
          return;
        }
        returnToStart();
        if (authError) {
          authError.textContent = authenticatedJourneyErrorMessage(error);
          authError.hidden = false;
        }
        return;
      }
    }
    if (state.currentScreen === 'interview' && state.assessmentSessionCode) {
      await openPrechatScreen();
      return;
    }
    if (state.currentScreen === 'reports') {
      void openReportsScreen();
      return;
    }
    if (state.currentScreen === 'chat' && state.sessionId) {
      await openChatScreen();
      return;
    }
    if (state.currentScreen === 'prechat') {
      await openPrechatScreen();
      return;
    }
    if (state.currentScreen === 'dashboard' || state.currentScreen === 'ai-welcome' || state.dashboard) {
      await openWelcomeScreenLazy();
      return;
    }
  }

  returnToStart();
};

window.addEventListener('popstate', () => {
  if (!isLogoutInProgress() && !openPlatformRoute()) void bootApp();
});

void bootApp();

function showSessionRestoreFailure(message = 'Сервер временно недоступен. Повторите проверку доступа.', { internal = false } = {}) {
  hideAllPanels();
  sessionRestorePanel.toggleAttribute('data-internal-error', internal);
  sessionRestorePanel.classList.remove('hidden');
  document.getElementById('session-restore-title').textContent = 'Не удалось восстановить сессию';
  document.getElementById('session-restore-message').textContent = message;
  const retry = document.getElementById('session-restore-retry');
  retry.classList.remove('hidden');
  retry.onclick = () => window.location.reload();
}
