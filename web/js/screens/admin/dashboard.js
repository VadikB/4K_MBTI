import { state, persistAssessmentContext, setCurrentScreen, applyJourneyAssessmentContext } from '../../state.js';
import {
  adminPanel,
  adminUserName,
  adminUserRole,
  adminAvatar,
  adminTitle,
  adminOpenMethodologyButton,
  adminSummaryOrganizationsButton,
  adminOpenRegressionTestsButton,
  adminOpenPromptLabButton,
  adminMetricsGrid,
} from '../../dom.js';
import { sanitizeDisplayRole, buildInitials } from '../../utils/format.js';
import { hideAllPanels, syncUrlState } from '../../router.js';
import { readApiResponse } from '../../api.js';
import { loadUserJourneyState } from '../../session.js';

export const renderAdminDashboard = () => {
  const adminDashboard = state.adminDashboard;
  const user = state.pendingUser;
  if (!adminDashboard || !user) {
    return;
  }
  const adminPosition = sanitizeDisplayRole(user.job_description || '') || 'Администратор';

  adminUserName.textContent = user.full_name || 'Администратор системы';
  adminUserRole.textContent = adminPosition;
  adminAvatar.textContent = buildInitials(user.full_name || 'Администратор системы');
  adminTitle.textContent = adminDashboard.title || 'Сводный отчет';
  const isSuperadmin = Boolean(adminDashboard.is_superadmin);
  if (adminSummaryOrganizationsButton) {
    adminSummaryOrganizationsButton.classList.toggle('hidden', !state.isAdmin);
  }
  [adminOpenRegressionTestsButton, adminOpenMethodologyButton, adminOpenPromptLabButton].forEach((button) => {
    if (button) {
      button.classList.toggle('hidden', !isSuperadmin);
    }
  });

  adminMetricsGrid.innerHTML = '';
  (adminDashboard.metrics || []).forEach((metric) => {
    const card = document.createElement('article');
    card.className = 'card admin-metric-card';
    card.innerHTML =
      '<span>' +
      metric.label +
      '</span>' +
      '<strong>' +
      metric.value +
      '</strong>' +
      '<small>' +
      (metric.delta || '') +
      '</small>';
    adminMetricsGrid.appendChild(card);
  });


};

export const loadAdminDashboard = async (periodKey = state.adminPeriodKey || '30d') => {
  const response = await fetch('/users/admin/dashboard?period=' + encodeURIComponent(periodKey), {
    credentials: 'same-origin',
  });
  const data = await readApiResponse(response, 'Не удалось загрузить административный дашборд.');
  state.adminDashboard = data;
  state.adminPeriodKey = data.activity_period_key || periodKey;
  persistAssessmentContext();
};

export const openAdminDashboard = () => {
  state.activeArea = 'management';
  state.isAdmin = Boolean(state.canAdmin || state.isAdmin);
  setCurrentScreen('admin');
  persistAssessmentContext();
  syncUrlState('admin');
  hideAllPanels();
  adminPanel.classList.remove('hidden');
  renderAdminDashboard();
};

export const openAdminAssessmentDashboard = async () => {
  if (!state.pendingUser?.id) {
    return;
  }
  const ownerId = state.pendingUser.id;
  const epoch = state.identityEpoch;
  const screen = state.currentScreen;
  const current = () => state.pendingUser?.id === ownerId && state.identityEpoch === epoch && state.currentScreen === screen;
  const { saveAdminOrganizationsNavigation } = await import('./organizations.js');
  if (!current()) return;
  saveAdminOrganizationsNavigation();
  const response = await fetch('/users/' + ownerId + '/session-bootstrap', { credentials: 'same-origin' });
  const bootstrap = await readApiResponse(response, 'Не удалось открыть собственную оценку.');
  if (!current()) return;
  if (!bootstrap.is_admin || bootstrap.admin_dashboard?.is_superadmin) {
    throw new Error('Личная оценка доступна только администратору организации.');
  }
  const journey = await loadUserJourneyState({ allowAdmin: true });
  if (!current()) return;
  state.pendingUser = bootstrap.user;
  state.dashboard = bootstrap.dashboard;
  state.adminDashboard = bootstrap.admin_dashboard || state.adminDashboard;
  applyJourneyAssessmentContext(journey);
  state.canAdmin = true;
  state.activeArea = 'assessment';
  state.isAdmin = false;
  state.preparedAssessmentStartResponse = null;
  state.assessmentPreparationStatus = 'idle';
  state.assessmentPreparationProgressPercent = 0;
  persistAssessmentContext();
  if (journey?.next_action === 'wait_for_acquaintance_data') {
    const { openAcquaintanceWaiting } = await import('../../router.js');
    const { organizationId } = saveAdminOrganizationsNavigation();
    openAcquaintanceWaiting(journey.acquaintance?.readiness, { organizationId });
    return;
  }
  if (journey?.next_action === 'show_onboarding') {
    const { openOnboardingScreen } = await import('../../screen-loaders.js');
    await openOnboardingScreen({ currentStep: Number(journey.onboarding?.current_step || 0) });
    return;
  }
  if (journey?.next_action === 'complete_profile') {
    const { recoverProfileCompletionForAssessment } = await import('../profile-recovery.js');
    await recoverProfileCompletionForAssessment({ resumeAssessment: false });
    return;
  }
  if (journey?.next_action === 'show_dashboard') {
    const { loadDashboard } = await import('../../screen-loaders.js');
    (await loadDashboard()).openDashboard();
    return;
  }
  if (journey?.next_action === 'resume_assessment') {
    const { loadAssessmentRun } = await import('../../screen-loaders.js');
    await (await loadAssessmentRun()).openAssignedAssessment();
    return;
  }
  if (['show_processing', 'show_assessment_error'].includes(journey?.next_action)) {
    const { loadProcessing } = await import('../../screen-loaders.js');
    (await loadProcessing()).openProcessing();
    return;
  }
  throw new Error('Не удалось определить актуальный этап собственной оценки.');
};
