import { getSessionGeneration } from './api.js';
import { loadAdminOrganizations } from './screen-loaders.js';
import { isLogoutInProgress } from './session.js';
import { state } from './state.js';

const sections = new Map([
  ['admin-organizations', 'organizations'],
  ['admin-platform-problems', 'problems'],
  ['admin-platform-checks', 'checks'],
]);

export const isPlatformScreen = (screen) => sections.has(screen);

let routeGeneration = 0;

// The menu supplies an address. History traversal opens the current address.
export const openPlatformRoute = (href = window.location.href) => {
  const sessionGeneration = getSessionGeneration();
  if (!state.pendingUser?.id || !state.canAdmin || state.adminDashboard?.is_superadmin !== true ||
      state.authenticatedSessionGeneration !== sessionGeneration) return false;

  const target = new URL(href, window.location.href);
  const screen = target.searchParams.get('screen');
  if (target.origin !== window.location.origin || target.pathname !== '/' || !isPlatformScreen(screen) ||
      ['token', 'invite', 'auth_action', 'reset', 'user_id'].some((key) => target.searchParams.has(key))) return false;

  const routeAddress = (url) => {
    const params = new URLSearchParams(url.search);
    params.delete('ui');
    return params.toString() + url.hash;
  };
  if (routeAddress(target) !== routeAddress(new URL(window.location.href))) {
    window.history.pushState({ screen }, '', target);
  } else if (!window.history.state) {
    window.history.replaceState({ screen }, '');
  }
  const generation = ++routeGeneration;
  const epoch = state.identityEpoch;
  const address = window.location.href;
  void loadAdminOrganizations().then((module) => {
    if (generation !== routeGeneration || address !== window.location.href ||
        sessionGeneration !== getSessionGeneration() || state.identityEpoch !== epoch) return;
    if (screen === 'admin-organizations') return module.openAdminOrganizations({ preserveUrl: true });
    return module.openPlatformAvailability(sections.get(screen));
  });
  return true;
};

export const initPlatformNavigation = () => {
  document.querySelector('.platform-navigation')?.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-platform-section]');
    if (!link || event.defaultPrevented || event.button !== 0 ||
        event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (isLogoutInProgress() || openPlatformRoute(link.href)) event.preventDefault();
  });
};
