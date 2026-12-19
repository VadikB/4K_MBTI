import { waitingPresentation, readinessIcon } from './readiness-presentation.js';
import { state, persistAssessmentContext, clearAssessmentContext } from './state.js';
import { mountAdminSelfParticipation } from './components/admin-self-participation.js';
import { openParticipantReplies } from './components/participant-appeals.js';
import { refreshAppHeader } from './components/app-header.js';
import {
  authPanel,
  authCompletePanel,
  authCompleteTitle,
  authCompleteDescription,
  authCompleteContinueButton,
  authEmailForm,
  emailInput,
  authTokenForm,
  authCredentialLabel,
  magicTokenInput,
  authPasswordConfirmField,
  authPasswordConfirmInput,
  authStatus,
  onboardingPanel,
  dashboardPanel,
  adminPanel,
  adminOrganizationsPanel,
  adminAssessmentEmptyPanel,
  adminRegressionTestsPanel,
  adminPromptLabPanel,
  adminMethodologyPanel,
  adminReportsPanel,
  aiWelcomePanel,
  prechatPanel,
  interviewPanel,
  profilePanel,
  reportsPanel,
  processingPanel,
  reportPanel,
  chatPanel,
} from './dom.js';

const acquaintanceReplies = authCompletePanel?.querySelector('#auth-complete-appeals');
acquaintanceReplies?.addEventListener('click', () => { void openParticipantReplies(acquaintanceReplies); });

export const hideAllPanels = () => {
  document.getElementById('assessment-run-panel')?.classList.add('hidden');
  document.querySelector('dialog[open] .participant-replies')?.closest('dialog').close();
  document.getElementById('session-restore-panel')?.classList.add('hidden');
  refreshAppHeader({ close: true });
  authPanel.classList.add('hidden');
  authCompletePanel?.classList.add('hidden');
  onboardingPanel.classList.add('hidden');
  dashboardPanel.classList.add('hidden');
  adminPanel.classList.add('hidden');
  if (adminOrganizationsPanel) {
    adminOrganizationsPanel.classList.add('hidden');
  }
  adminAssessmentEmptyPanel?.classList.add('hidden');
  if (adminRegressionTestsPanel) {
    adminRegressionTestsPanel.classList.add('hidden');
  }
  if (adminPromptLabPanel) {
    adminPromptLabPanel.classList.add('hidden');
  }
  adminMethodologyPanel.classList.add('hidden');
  adminReportsPanel.classList.add('hidden');
  aiWelcomePanel.classList.add('hidden');
  prechatPanel.classList.add('hidden');
  interviewPanel.classList.add('hidden');
  profilePanel.classList.add('hidden');
  reportsPanel.classList.add('hidden');
  processingPanel.classList.add('hidden');
  reportPanel.classList.add('hidden');
  chatPanel.classList.add('hidden');
};

export const openAuthComplete = () => {
  hideAllPanels();
  state.currentScreen = 'auth-complete';
  persistAssessmentContext();
  authCompletePanel?.classList.remove('w02-waiting');
  if (acquaintanceReplies) acquaintanceReplies.hidden = true;
  authCompletePanel?.classList.remove('hidden');
  window.history.replaceState({ screen: 'auth-complete' }, '', '/?screen=auth-complete');
};

export const openAdminAssessmentEmpty = ({ organizationId, replace = false } = {}) => {
  hideAllPanels();
  state.currentScreen = 'admin-assessment-empty';
  state.activeArea = 'assessment';
  state.isAdmin = false;
  persistAssessmentContext();
  adminAssessmentEmptyPanel.classList.remove('hidden');
  void mountAdminSelfParticipation(adminAssessmentEmptyPanel, { organizationId });
  syncUrlState('admin-assessment-empty', { replace });
};

export const openAcquaintanceWaiting = (readiness = {}) => {
  if (readiness.status === 'waiting_for_assignment' && state.canAdmin && !state.adminDashboard?.is_superadmin) {
    openAdminAssessmentEmpty({ organizationId: readiness.organization_id, replace: true });
    return;
  }
  hideAllPanels();
  state.currentScreen = 'auth-complete';
  persistAssessmentContext();
  const presentation = waitingPresentation(readiness);
  authCompletePanel?.classList.add('w02-waiting');
  if (acquaintanceReplies) acquaintanceReplies.hidden = !state.pendingUser?.id;
  authCompletePanel.dataset.readinessReason = String(readiness.reason || '');
  authCompletePanel.querySelector('.auth-waiting-icon').innerHTML = readinessIcon(readiness.status);
  let note = authCompletePanel.querySelector('.auth-waiting-note');
  if (!note) {
    note = document.createElement('p'); note.className = 'auth-waiting-note';
    authCompletePanel.querySelector('.auth-complete-copy').append(note);
  }
  note.textContent = presentation.detail;
  if (authCompleteTitle) authCompleteTitle.textContent = presentation.title;
  if (authCompleteDescription) authCompleteDescription.textContent = presentation.description;
  if (authCompleteContinueButton) {
    authCompleteContinueButton.textContent = presentation.button;
    authCompleteContinueButton.dataset.action = 'check-acquaintance-readiness';
  }
  authCompletePanel?.classList.remove('hidden');
  if (authCompleteTitle) {
    authCompleteTitle.tabIndex = -1;
    authCompleteTitle.focus({ preventScroll: true });
  }
  window.history.replaceState({ screen: 'auth-complete' }, '', '/?screen=auth-complete');
};

export const navigateToScreen = (screen) => {
  persistAssessmentContext();
  const params = new URLSearchParams({
    screen,
    ui: String(Date.now()),
  });
  if (state.assessmentSessionId) {
    params.set('session_id', String(state.assessmentSessionId));
  }

  if (state.assessmentSessionCode) {
    params.set('session_code', state.assessmentSessionCode);
  }
  if (state.assessmentTotalCases) {
    params.set('total_cases', String(state.assessmentTotalCases));
  }
  window.location.replace('/?' + params.toString());
};

export const syncUrlState = (screen, options = {}) => {
  const { replace = false, organizationId, organizationView, organizationAnchor, assessmentId, fromAccountMenu } = options;
  const params = new URLSearchParams();
  params.set('screen', screen);
  if (fromAccountMenu) params.set('source', 'account-menu');
  if (screen === 'processing' && assessmentId) params.set('assessment_id', assessmentId);
  if (screen === 'admin-organizations' && organizationId) params.set('org', organizationId);
  if (screen === 'admin-organizations' && organizationView === 'create') params.set('view', 'create');
  if (screen === 'admin-organizations' && organizationId && ['admins', 'history'].includes(organizationView)) {
    params.set('view', organizationView);
  }
  params.set('ui', String(Date.now()));
  if (state.assessmentRuntimeKind === 'cycle' && state.productCycleId) params.set('cycle_id', state.productCycleId);

  if (state.sessionId) {
    params.set('agent_session_id', state.sessionId);
  }

  if (state.assessmentSessionId) {
    params.set('session_id', String(state.assessmentSessionId));
  }


  if (state.assessmentSessionCode) {
    params.set('session_code', state.assessmentSessionCode);
  }

  if (state.assessmentTotalCases) {
    params.set('total_cases', String(state.assessmentTotalCases));
  }

  const anchor = screen === 'admin-organizations' && organizationId && organizationAnchor
    ? '#' + encodeURIComponent(organizationAnchor) : '';
  const nextUrl = '/?' + params.toString() + anchor;
  const currentUrl = window.location.pathname + window.location.search + window.location.hash;
  if (currentUrl === nextUrl) {
    return;
  }

  if (replace || !window.history.state) {
    window.history.replaceState({ screen }, '', nextUrl);
    return;
  }

  window.history.pushState({ screen }, '', nextUrl);
};

export const returnToStart = () => {
  clearAssessmentContext();
  state.currentScreen = 'auth';
  hideAllPanels();
  authPanel.classList.remove('hidden');
  if (emailInput) {
    emailInput.value = '';
    emailInput.focus();
  }
  if (magicTokenInput) {
    magicTokenInput.value = '';
    magicTokenInput.type = 'text';
    magicTokenInput.autocomplete = 'one-time-code';
    magicTokenInput.placeholder = 'Вставьте код или ссылку из письма';
  }
  if (authCredentialLabel) {
    authCredentialLabel.textContent = 'Код или ссылка для входа';
  }
  if (authPasswordConfirmField) {
    authPasswordConfirmField.classList.add('hidden');
  }
  if (authPasswordConfirmInput) {
    authPasswordConfirmInput.required = false;
    authPasswordConfirmInput.value = '';
  }
  if (authTokenForm) {
    authTokenForm.classList.add('hidden');
  }
  authEmailForm?.classList.remove('hidden');
  if (authStatus) {
    authStatus.textContent = '';
    authStatus.classList.add('hidden');
  }
  window.history.replaceState({ screen: 'auth' }, '', '/');
};

export const navigateBackOrFallback = (fallback) => {
  if (window.history.length > 1) {
    window.history.back();
    return;
  }

  if (typeof fallback === 'function') {
    fallback();
  }
};
