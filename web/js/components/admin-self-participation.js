import { fetchWithDeadline, getSessionGeneration, readApiResponse } from '../api.js';
import { openAdminOrganizationsScreen } from '../screen-loaders.js';
import { state } from '../state.js';

let renderGeneration = 0;

export const mountAdminSelfParticipation = async (panel) => {
  const { id, email } = state.pendingUser;
  const epoch = state.identityEpoch;
  const session = getSessionGeneration();
  const generation = ++renderGeneration;
  const current = () => generation === renderGeneration && epoch === state.identityEpoch &&
    session === getSessionGeneration() && state.currentScreen === 'admin-assessment-empty';
  const description = panel.querySelector('[data-self-participation-description]');
  const picker = panel.querySelector('[data-self-participation-picker]');
  const select = picker.querySelector('select');
  const action = panel.querySelector('[data-self-participation-action]');
  const feedback = panel.querySelector('[data-self-participation-error]');
  const memberStatus = (organization) => organization.admins?.find((admin) => admin.user_id === id)?.is_participant;
  const showAction = (label, handler) => {
    action.textContent = label;
    action.onclick = handler;
    action.disabled = false;
    action.classList.remove('hidden');
  };

  description.textContent = 'Загружаем организации…';
  picker.classList.add('hidden');
  action.classList.add('hidden');
  feedback.textContent = '';
  select.onchange = null;
  try {
    const response = await fetchWithDeadline('/users/admin/organizations');
    const data = await readApiResponse(response, 'Не удалось загрузить организации.');
    if (!current()) return;
    const organizations = (data.items || []).filter((organization) =>
      organization.is_active && typeof memberStatus(organization) === 'boolean');
    if (!organizations.length || !email) {
      description.textContent = 'Для вашей учётной записи нет доступной организации.';
      return;
    }
    const openParticipants = (organization, selfParticipation) => {
      if (!current()) return;
      action.disabled = true;
      void openAdminOrganizationsScreen({
        navigation: { ownerId: String(id), organizationId: organization.id, view: 'people' },
        openSelfParticipation: selfParticipation,
      }).catch(() => {
        if (!current()) return;
        feedback.textContent = 'Не удалось открыть список участников.';
        action.disabled = false;
      });
    };
    select.replaceChildren(new Option('Выберите организацию', ''));
    organizations.forEach((organization) => select.add(new Option(organization.name, organization.id)));
    select.disabled = false;
    picker.classList.toggle('hidden', organizations.length === 1);
    const showSelection = () => {
      feedback.textContent = '';
      const organization = organizations.find((item) => String(item.id) === select.value);
      if (!organization) {
        description.textContent = 'Выберите организацию, в которой хотите пройти оценку.';
        action.classList.add('hidden');
      } else if (memberStatus(organization)) {
        description.textContent = 'Вы можете назначить себе оценку в разделе «Участники оценки» после подготовки необходимых сведений.';
        showAction('Перейти к участникам и назначению', () => openParticipants(organization, false));
      } else {
        description.textContent = 'Чтобы назначить себе оценку, сначала добавьте себя в участники выбранной организации';
        showAction('Добавить себя в участники', () => openParticipants(organization, true));
      }
    };
    if (organizations.length === 1) select.value = String(organizations[0].id);
    select.onchange = showSelection;
    showSelection();
  } catch (error) {
    if (!current()) return;
    description.textContent = '';
    feedback.textContent = error.message || 'Не удалось загрузить организации.';
    showAction('Повторить', () => void mountAdminSelfParticipation(panel));
  }
};
