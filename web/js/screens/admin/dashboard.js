import { state, persistAssessmentContext, setCurrentScreen } from '../../state.js';
import {
  adminPanel,
  adminTitle,
  adminOpenMethodologyButton,
  adminSummaryOrganizationsButton,
  adminOpenRegressionTestsButton,
  adminOpenPromptLabButton,
  adminMetricsGrid,
} from '../../dom.js';
import { hideAllPanels, openAdminAssessmentEmpty, syncUrlState } from '../../router.js';
import { readApiResponse } from '../../api.js';

export const renderAdminDashboard = () => {
  const adminDashboard = state.adminDashboard;
  const user = state.pendingUser;
  if (!adminDashboard || !user) {
    return;
  }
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

export const openAdminAssessmentDashboard = async ({ restore = false } = {}) => {
  if (!state.pendingUser?.id || !state.canAdmin || state.adminDashboard?.is_superadmin) return;

  const ownerId = state.pendingUser.id;
  const epoch = state.identityEpoch;
  const screen = state.currentScreen;
  const address = window.location.href;
  const current = () => state.pendingUser?.id === ownerId && state.identityEpoch === epoch &&
    state.currentScreen === screen && window.location.href === address;
  const { saveAdminOrganizationsNavigation } = await import('./organizations.js');
  const { loadDashboard } = await import('../../screen-loaders.js');
  if (!current()) return;
  const { organizationId } = saveAdminOrganizationsNavigation();
  let user = state.pendingUser;
  let dashboard = state.dashboard;

  if (!restore || !dashboard) {
    const response = await fetch('/users/' + ownerId + '/session-bootstrap', { credentials: 'same-origin' });
    const bootstrap = await readApiResponse(response, 'Не удалось открыть собственную оценку.');
    if (!current()) return;
    if (bootstrap.is_admin !== true || bootstrap.admin_dashboard?.is_superadmin) {
      throw new Error('Личная оценка доступна только администратору организации.');
    }
    user = bootstrap.user;
    dashboard = bootstrap.dashboard;
  }

  const hasAssessments = dashboard?.completed_assessments?.length ||
    dashboard?.current_assessments?.some((card) => card.status !== 'unassigned');
  const participant = hasAssessments ? await loadDashboard() : null;
  if (!current()) return;
  state.pendingUser = user;
  state.dashboard = dashboard;
  state.activeArea = 'assessment';
  state.isAdmin = false;
  if (participant) participant.openDashboard({ replaceUrl: restore });
  else openAdminAssessmentEmpty({ organizationId, replace: restore });
};
