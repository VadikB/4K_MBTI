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

// History traversal opens the current address. Automatic recovery can update that entry.
export const openPlatformRoute = (href = window.location.href, { replace = false, preserveUrl = true } = {}) => {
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
    if (replace) window.history.replaceState({ screen }, '', target);
    else window.history.pushState({ screen }, '', target);
  } else if (!window.history.state) {
    window.history.replaceState({ screen }, '');
  }
  const generation = ++routeGeneration;
  const epoch = state.identityEpoch;
  const address = window.location.href;
  const isRouteCurrent = () => generation === routeGeneration &&
    sessionGeneration === getSessionGeneration() && state.identityEpoch === epoch;
  void loadAdminOrganizations().then((module) => {
    if (!isRouteCurrent() || address !== window.location.href) return;
    if (screen === 'admin-organizations') return module.openAdminOrganizations({ preserveUrl });
    return module.openPlatformAvailability(sections.get(screen), { isRouteCurrent, navigate: openPlatformRoute });
  });
  return true;
};

export const initPlatformNavigation = () => {
  // Existing organization tabs handle their own click before it reaches the document.
  document.addEventListener('click', (event) => {
    if (event.defaultPrevented || event.button !== 0 ||
        event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('#admin-organizations-panel a[href]');
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self')) return;
    if (isLogoutInProgress() || openPlatformRoute(link.href)) event.preventDefault();
  });

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (event.defaultPrevented || !(form instanceof HTMLFormElement) || form.method !== 'get' ||
        !form.closest('#admin-organizations-panel') || (form.target && form.target !== '_self')) return;
    const url = new URL(form.action, window.location.href);
    url.search = new URLSearchParams(new FormData(form, event.submitter)).toString();
    if (isLogoutInProgress() || openPlatformRoute(url)) event.preventDefault();
  });
};
