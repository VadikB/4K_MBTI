import { getSessionGeneration } from './api.js';
import { hasAuthenticatedAccount, initAppHeader } from './components/app-header.js';
import { isLogoutInProgress, loadAccountOrganization, logoutAndReturnToStart } from './session.js';
import { loadAdminDashboard, loadAdminOrganizations, loadAssessmentRun, loadDashboard, loadOnboarding, loadProfile } from './screen-loaders.js';
import { state } from './state.js';

const menuByRole = {
  participant: ['profile', 'assessments', 'acquaintance', 'logout'],
  administrator: ['profile', 'management', 'ownAssessment', 'logout'],
  superadmin: ['profile', 'logout'],
  unknown: ['logout'],
};

const actions = {
  profile: {
    label: 'Личный кабинет',
    isCurrent: () => state.currentScreen === 'profile',
    load: loadProfile,
    open: (screen) => screen.openProfile({ fromAccountMenu: true }),
  },
  assessments: {
    label: 'Мои оценки',
    isCurrent: () => state.currentScreen === 'dashboard',
    load: loadDashboard,
    open: (screen) => screen.openDashboard({ refresh: true, fromAccountMenu: true }),
  },
  acquaintance: {
    label: 'Как это работает',
    isCurrent: () => state.currentScreen === 'onboarding',
    load: loadOnboarding,
    open: (screen) => screen.openOnboarding({ fromAccountMenu: true }),
  },
  management: {
    label: 'Управление',
    isCurrent: () => {
      if (state.currentScreen !== 'admin-organizations') return false;
      const activeView = document.querySelector('#admin-organizations-panel [data-action="show-admin-view"][aria-pressed="true"]');
      return !activeView || activeView.dataset.view === 'people';
    },
    load: loadAdminOrganizations,
    open: (screen) => screen.openAdminOrganizations(),
  },
  ownAssessment: {
    label: 'Моя оценка',
    isCurrent: () => state.activeArea === 'assessment' && ['dashboard', 'admin-assessment-empty'].includes(state.currentScreen),
    load: loadAdminDashboard,
    open: (screen) => screen.openAdminAssessmentDashboard(),
  },
  logout: { label: 'Выйти' },
};

const accountMenuRole = () => {
  if (state.canAdmin === false) return 'participant';
  if (state.canAdmin !== true) return 'unknown';
  const platformAccess = state.adminDashboard?.is_superadmin ?? state.adminOrganizations?.is_superadmin;
  if (platformAccess === true) return 'superadmin';
  return platformAccess === false ? 'administrator' : 'unknown';
};

const getItems = () => hasAuthenticatedAccount() ? menuByRole[accountMenuRole()].map((id) => ({
  id, label: actions[id].label, current: actions[id].isCurrent?.(),
})) : [];

let opening = false;

const selectItem = async (id, trigger, showError) => {
  const item = getItems().find((entry) => entry.id === id);
  if (!item || item.current || opening || isLogoutInProgress()) return;

  const session = getSessionGeneration();
  const source = state.currentScreen;
  const address = window.location.href;
  const isCurrent = () => session === getSessionGeneration() && state.currentScreen === source && window.location.href === address;
  opening = true;
  try {
    if (id === 'logout') {
      await logoutAndReturnToStart(trigger, { pendingButton: null });
      return;
    }
    if (source === 'assessment-run') {
      const { confirmAssessmentNavigation } = await loadAssessmentRun();
      if (!isCurrent() || !await confirmAssessmentNavigation(trigger)) return;
    }
    const action = actions[id];
    const screen = await action.load();
    if (isCurrent()) await action.open(screen);
  } catch (error) {
    if (isCurrent()) showError(error.message || 'Не удалось открыть выбранный раздел. Попробуйте ещё раз.');
  } finally {
    opening = false;
  }
};

export const initAccountNavigation = () => initAppHeader({ getItems, onOpen: loadAccountOrganization, onSelect: selectItem });
