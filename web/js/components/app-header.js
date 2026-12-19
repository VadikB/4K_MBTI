import { getSessionGeneration } from '../api.js';
import { state } from '../state.js';

const clean = (value) => typeof value === 'string' ? value.trim() : '';

export const appHeaderIdentity = (user, organizationName) => {
  const name = clean(user?.full_name).replace(/\s+/g, ' ');
  const initials = name.split(' ', 2).map((part) => Array.from(part.toLocaleUpperCase('ru-RU'))[0] || '').join('');
  return { name, initials, email: clean(user?.email), organization: clean(organizationName) };
};

export const hasAuthenticatedAccount = () => Boolean(state.pendingUser?.id &&
  state.authenticatedSessionGeneration === getSessionGeneration());

let header;

export const refreshAppHeader = ({ close = false } = {}) => {
  if (!header) return;
  if (close || !hasAuthenticatedAccount()) header.close();
  header.updateUser();
};

export const initAppHeader = ({ getItems, onOpen, onSelect }) => {
  const root = document.querySelector('[data-app-header]');
  const account = root.querySelector('.app-header-account');
  const trigger = root.querySelector('.app-header-avatar');
  const initialsNode = trigger.querySelector('[data-header-initials]');
  const fallback = trigger.querySelector('.app-header-avatar-icon');
  const menu = root.querySelector('#app-account-menu');
  const identity = menu.querySelector('.app-header-identity');
  const items = menu.querySelector('.app-header-menu-items');
  const feedback = root.querySelector('[role="status"]');
  const visual = window.visualViewport;

  const updateUser = () => {
    const authenticated = hasAuthenticatedAccount();
    account.hidden = !authenticated;
    const info = appHeaderIdentity(authenticated ? state.pendingUser : null, authenticated ? state.accountOrganizationName : '');
    initialsNode.textContent = info.initials;
    fallback.hidden = Boolean(info.initials);
    for (const field of identity.children) {
      field.textContent = info[field.dataset.accountField];
      field.hidden = !field.textContent;
    }
    identity.hidden = !info.name && !info.email && !info.organization;
  };

  const fitMenu = () => {
    if (menu.hidden) return;
    const bottom = visual ? visual.offsetTop + visual.height : window.innerHeight;
    menu.style.maxHeight = `${Math.max(0, bottom - menu.getBoundingClientRect().top - 8)}px`;
  };

  const close = ({ returnFocus = false } = {}) => {
    menu.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    if (returnFocus) trigger.focus({ preventScroll: true });
  };

  const open = () => {
    if (!hasAuthenticatedAccount()) return;
    feedback.textContent = '';
    updateUser();
    items.replaceChildren(...getItems().map(({ id, label, current }) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.accountAction = id;
      button.textContent = label;
      if (current) button.setAttribute('aria-current', 'page');
      return button;
    }));
    menu.hidden = false;
    menu.scrollTop = 0;
    trigger.setAttribute('aria-expanded', 'true');
    fitMenu();
    void onOpen();
  };

  trigger.addEventListener('click', () => { if (menu.hidden) open(); else close(); });
  items.addEventListener('click', (event) => {
    const item = event.target.closest('button[data-account-action]');
    if (!item) return;
    close({ returnFocus: true });
    void onSelect(item.dataset.accountAction, trigger, (message) => { feedback.textContent = message; });
  });
  document.addEventListener('click', (event) => {
    if (!menu.hidden && !account.contains(event.target)) close();
  });
  account.addEventListener('focusout', (event) => {
    if (!menu.hidden && event.relatedTarget && !account.contains(event.relatedTarget)) close();
  });
  document.addEventListener('keydown', (event) => {
    if (menu.hidden || event.key !== 'Escape') return;
    event.preventDefault();
    close({ returnFocus: true });
  });
  window.addEventListener('scroll', fitMenu, { passive: true });
  window.addEventListener('resize', fitMenu);
  visual?.addEventListener('resize', fitMenu);
  visual?.addEventListener('scroll', fitMenu);
  header = { close: () => { close(); feedback.textContent = ''; }, updateUser };
  updateUser();
};
