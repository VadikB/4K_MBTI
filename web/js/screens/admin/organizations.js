import { adminFailureCopy } from '../../assessment-processing-status.js';
import { isRetiredSpecialist, isRetiredSpecialistError } from '../../assessment-program.js';
import { mountInvitationDetails } from './invitation-details.js';
import { mountPreparationProblems } from './support-preparation.js';
import { checksUrl, mountPlatformChecks } from './platform-checks.js';
import { invitationMessage, invitationFacts, invitationSummary, invitationCommonMessage, exactInvitationItems, invitationLinkMessage, safeInvitationItem } from './invitation-presentation.js';
import { renderPreparation, preparationPresentation } from '../../preparation-status.js';
import { createOperationId, getSessionGeneration, readApiResponse, fetchWithDeadline as fetch, previewAccountPurge,
  getPendingAccountPurges, confirmAccountPurge, executeAccountPurge, accountPurgeErrorMessage } from '../../api.js';
import {
  adminOrganizationCodeInput,
  adminOrganizationCreateButton,
  adminOrganizationNameInput,
  adminOrganizationSelect,
  adminOrganizationsList,
  adminOrganizationsPanel,
  adminOrganizationsStatus,
  adminOrganizationsSubtitle,
  adminOrganizationsTitle,
} from '../../dom.js';
import { hideAllPanels, syncUrlState } from '../../router.js';
import { persistAssessmentContext, setCurrentScreen, state, safeStorage } from '../../state.js';
import { createAdminOrganizationDraftKey } from './organization-draft-key.js';
import { questionnaireAssignmentState } from './questionnaire-assignment-state.js';
import { buildInitials } from '../../utils/format.js';
import { mountOrganizationHistory, mountOrganizationPurgeRecovery, pendingOrganizationPurges } from './organization-history.js';
import adminContextChoices from '../../../../assessment_definitions/contexts/competencies_4k/1.1/admin_context_choices.json' with { type: 'json' };

let selectedOrganizationId = null;
const appealsFilterOrganizations = new Set();
const invitationRequestsInFlight = new Set();
const invitationResults = new Map();
const invitationReadbacks = new Map();
const assignmentSourceRequests = new Map();
const assignmentOperationIds = new Map();
const cancellationOperationIds = new Map();
const cancellationRequestsInFlight = new Set();
const programConnectionAttempts = new Map();
const unverifiedProgramConnections = new Set();
const programConnectionRequestsInFlight = new Set();
const questionnairePreviews = new Map();
const questionnaireRevisions = new Map();
const staleQuestionnairePreviews = new Set();
const questionnairePreviewRequestGenerations = new Map();
const earlyDataPreviewAttempts = new Map();
const organizationViews = new Map();
const managementDrafts = new Map();
let renderedFormSignatures = new WeakMap();
const selectedAssessmentRefs = new Map();
const questionnaireConfirmRequestGenerations = new Map();
const questionnaireConfirmRequestsInFlight = new Set();
const questionnaireLoadStates = new Map();
const questionnaireLoadGenerations = new Map();
const questionnaireConfirmOutcomes = new Map();
let programConnectionOutcome = null;
let programConnectionFeedbackGeneration = 0;
let operationAnchor = null;
let restoredManagementIdentity = null;
let organizationsRequestGeneration = 0;
let assignmentViewGeneration = 0;
let organizationsReadStale = false;
let organizationsReadStaleReason = '';
let platformScreenGeneration = 0;
let stopPlatformChecks;
let restoreProblemView;
let platformOrganizationView = 'registry';
let organizationCreatePending = null;
let organizationCreateInFlight = false;
let preparationProblemCounts = null;
let preparationProblemCountRead;
let platformRead;

const closePlatformAvailability = () => {
  platformRead?.abort();
  platformRead = null;
  preparationProblemCountRead?.abort();
  preparationProblemCountRead = null;
  stopPlatformChecks?.();
  stopPlatformChecks = null;
  restoreProblemView = null;
};

const currentIdentityKey = () => String(state.pendingUser?.id || '');
let selfParticipationForm = null;
let selfParticipationOperation = null;

const organizationKey = (organizationId) => currentIdentityKey() + ':' + Number(organizationId);
const assessmentKey = (organizationId, assessmentRef = '') =>
  organizationKey(organizationId) + ':' + String(assessmentRef || '').trim();
const confirmationStorageKey = (scope) => 'agent4k.questionnaire.confirmation.' + scope;
const readSessionOperation = (key) => {
  try {
    return window.sessionStorage.getItem(key);
  } catch { return null; }
};
const writeSessionOperation = (key, value) => {
  if (!key) return;
  try {
    if (value === null) window.sessionStorage.removeItem(key);
    else window.sessionStorage.setItem(key, String(value));
  } catch { /* Recovery within the current page remains available. */ }
};
const previewOperationStorageKey = async (scope, payload) => {
  try {
    const digest = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(payload)));
    const fingerprint = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
    return 'agent4k.questionnaire.preview.' + scope + ':' + fingerprint;
  } catch { return null; }
};
const invitationStorageKey = (identityKey = currentIdentityKey()) => 'agent4k.pendingInvitations.' + identityKey;
const pendingInvitationOperations = (identityKey = currentIdentityKey()) => {
  if (!identityKey) return [];
  try {
    const saved = JSON.parse(safeStorage.getItem(invitationStorageKey(identityKey)) || '[]');
    return Array.isArray(saved) ? saved.filter((operation) =>
      operation && typeof operation.requestKey === 'string' && typeof operation.operationId === 'string' &&
      Number.isInteger(operation.organizationId) && typeof operation.assignmentRef === 'string' &&
      Array.isArray(operation.emails) && operation.emails.every((email) => typeof email === 'string')) : [];
  } catch { return []; }
};
const savePendingInvitationOperation = (operation, identityKey = currentIdentityKey()) => {
  const others = pendingInvitationOperations(identityKey).filter((item) => item.requestKey !== operation.requestKey);
  const key = invitationStorageKey(identityKey);
  const serialized = JSON.stringify([...others, operation]);
  safeStorage.setItem(key, serialized);
  try {
    return window.localStorage.getItem(key) === serialized;
  } catch { return false; }
};
const clearPendingInvitationOperation = (requestKey, identityKey = currentIdentityKey()) => {
  const remaining = pendingInvitationOperations(identityKey).filter((item) => item.requestKey !== requestKey);
  if (remaining.length) safeStorage.setItem(invitationStorageKey(identityKey), JSON.stringify(remaining));
  else safeStorage.removeItem(invitationStorageKey(identityKey));
};
const organizationById = (organizationId) => (state.adminOrganizations?.items || [])
  .find((item) => Number(item.id) === Number(organizationId));
const reflectConfirmedOrganizationName = (organizationId, revision) => {
  const name = String(revision?.organization_name_current || '').trim();
  const organization = organizationById(organizationId);
  if (organization && name && organization.name !== name) {
    // A collection GET started before the server confirmed the name can carry the old value.
    organizationsRequestGeneration += 1;
    organization.name = name;
    persistAssessmentContext();
  }
};
const participantLabel = (organizationId, { user_id: userId, email } = {}) => {
  const member = (organizationById(organizationId)?.members || []).find((item) =>
    userId ? Number(item.user_id) === Number(userId) : String(item.email || '').toLowerCase() === String(email || '').toLowerCase());
  return member?.full_name || member?.email || email || (userId ? 'Участник ' + Number(userId) : 'Участник');
};
const invitationOutcomeText = (_organizationId, items) => invitationSummary(items) + '.';
const invitationResultKey = (organizationId, assessment, email) => assessmentKey(organizationId, assessment) + ':' + email.toLowerCase();
const savedInvitation = (member) => {
  const receipt = {
    email: member.email, invitation_id: member.invitation_id, operation_id: member.invitation_operation_id,
    delivery_status: member.invitation_delivery_status, link_status: member.invitation_link_status,
    created_at: member.invitation_created_at, expires_at: member.invitation_expires_at, ...member.invitation_reason,
  };
  if (['unknown', 'pending'].includes(invitationFacts(receipt).outcome)) {
    Object.assign(receipt, invitationReadbacks.get(member.invitation_id));
  }
  return safeInvitationItem(receipt);
};
const invitationFor = (organizationId, assessment, member) => {
  const local = invitationResults.get(invitationResultKey(organizationId, assessment, member.email));
  if (local) return safeInvitationItem(local);
  if (state.adminOrganizations?.is_superadmin || (assessment && member.invitation_assignment_ref === assessment)) {
    return savedInvitation(member);
  }
  return { email: member.email, delivery_status: 'not_sent' };
};
const renderInvitationFeedback = (organizationId, assessment, members) => {
  const items = members.map(member => invitationFor(organizationId, assessment, member));
  const message = invitationCommonMessage(items);
  const operator = items.some(item => item.next_action === 'operator') ? ' Настройку почтового сервиса выполняет оператор.' : '';
  return message ? '<div class="admin-invitation-common" role="status">' + escapeHtml(message + operator) + '</div>' : '';
};
export const reviewInvitationOrganization = (organizationId) => {
  organizationViews.set(Number(organizationId), 'organization-data');
  renderAdminOrganizations();
};
export const checkAdminInvitation = async (organizationId, email, assessment, operationId, invitationId) => {
  const epoch = state.identityEpoch;
  const actor = currentIdentityKey();
  const generation = assignmentViewGeneration;
  const screen = state.currentScreen;
  const valid = () => epoch === state.identityEpoch && actor === currentIdentityKey() &&
    generation === assignmentViewGeneration && screen === state.currentScreen && Number(selectedOrganizationId) === Number(organizationId);
  const query = new URLSearchParams({ assignment_ref: assessment, email });
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/personal-invitations/operations/' +
      encodeURIComponent(operationId) + '?' + query, { credentials: 'same-origin' });
    const result = await readApiResponse(response, 'Не удалось обновить сведения');
    if (!valid()) return;
    // One operation can contain several recipients. Attribute only the exact
    // saved row and leave the current registration and link on the member model.
    const items = Array.isArray(result?.items)
      ? result.items.filter(Boolean).map(safeInvitationItem).filter((item) => item.email === email) : [];
    const [updated] = items;
    if (items.length !== 1 || updated.operation_id !== operationId || updated.invitation_id !== invitationId) {
      setStatus('Не удалось подтвердить исход этой отправки.', 'error');
      return;
    }
    const { delivery_status, reason_code, reason_params, next_action } = updated;
    invitationReadbacks.set(invitationId, { delivery_status, reason_code, reason_params, next_action });
    renderAdminOrganizations();
    setStatus(invitationMessage(updated, { compact: true }), 'muted');
  } catch (error) {
    if (valid()) setStatus(error?.status === 404 ? 'Результат этой попытки пока не найден' :
      'Не удалось обновить сведения. Последний подтверждённый исход сохранён', 'error');
  }
};
export const mountAdminInvitationDetails = (dialog, organizationId, email, assessment, initial, registration) => {
  const epoch = state.identityEpoch;
  const actor = currentIdentityKey();
  const generation = assignmentViewGeneration;
  const screen = state.currentScreen;
  const valid = () => dialog.isConnected && epoch === state.identityEpoch && actor === currentIdentityKey() &&
    generation === assignmentViewGeneration && screen === state.currentScreen && Number(selectedOrganizationId) === Number(organizationId);
  const refresh = assessment && initial.operation_id ? async (item) => {
    const query = new URLSearchParams({ assignment_ref: assessment, email });
    const response = await fetch('/users/admin/organizations/' + organizationId + '/personal-invitations/operations/' +
      encodeURIComponent(item.operation_id) + '?' + query, { credentials: 'same-origin' });
    const result = await readApiResponse(response, 'Не удалось обновить сведения');
    if (!valid()) return null;
    const updated = { ...item, ...exactInvitationItems(result, [email], [item], item.operation_id)[0] };
    invitationResults.set(invitationResultKey(organizationId, assessment, email), updated);
    renderAdminOrganizations();
    return updated;
  } : null;
  mountInvitationDetails(dialog, initial, refresh, { unboundRegistration: assessment ? '' : registration });
};
const localDateTime = (value) => {
  if (!value) return '';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString('ru-RU', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
  });
};
const managementCopy = {
  people: {
    title: 'Участники оценки',
    subtitle: 'Добавьте сотрудников и следите за ходом выбранной оценки.',
  },
  'organization-data': {
    title: 'Данные организации',
    subtitle: 'Подготовьте сведения, которые увидят участники перед оценкой.',
  },
  questionnaire: {
    title: 'Анкета',
    subtitle: 'Добавьте контекст, чтобы ситуации точнее отражали работу команды.',
  },
};
const managementSections = Object.keys(managementCopy);
const exactBatch = (items, expected, identity, statuses) => {
  const expectedSet = new Set(expected.map(identity));
  const returned = items.map(identity);
  return items.length === expectedSet.size && new Set(returned).size === expectedSet.size &&
    returned.every((value) => expectedSet.has(value)) && items.every((item) => statuses.includes(item.status));
};
const programIdentity = (program) => program?.program_name || 'Программа оценки';
const selectablePrograms = (data) => (data?.assessment_programs || []).filter((program) => !isRetiredSpecialist(program));
const programLength = (program) => Number.isInteger(program?.planned_total) ? ' · ситуаций в плане — ' + program.planned_total : '';
const roleIdentity = (roles = []) => roles.map((role) => role.name || role.code).filter(Boolean).join(', ') || 'не выбрана';
const organizationProgramState = (organizationId) => {
  const organization = organizationById(organizationId);
  const program = organization?.assessment_program;
  const assessmentRef = String(program?.assignment_ref || '').trim();
  if (organizationsReadStale || unverifiedProgramConnections.has(organizationKey(organizationId)) ||
      pendingProgramConnection(organizationId)?.awaitingRead ||
      !organization || program === undefined || (program && !assessmentRef)) {
    return { status: 'unknown', assessmentRef: '', message:
      'Подключение программы пока не подтверждено. Проверьте состояние подключения.' };
  }
  if (!program) return { status: 'absent', assessmentRef: '', message: state.adminOrganizations?.is_superadmin
    ? 'Программа оценки не подключена. Подключите опубликованную программу.'
    : 'Программа оценки не подключена. Обратитесь к суперадминистратору.' };
  if (isRetiredSpecialist(program) || program.available_for_new_assignments === false) return { status: 'unavailable', assessmentRef, program,
    message: 'Подключённая программа больше не принимает новые назначения.' };
  return { status: 'confirmed', assessmentRef, program, message: '' };
};
const requireOrganizationProgramScope = (organizationId, assessmentRef) => {
  const connection = organizationProgramState(organizationId);
  if (connection.status !== 'confirmed') {
    setStatus(connection.message, 'error');
    return false;
  }
  if (String(assessmentRef || '').trim() !== connection.assessmentRef) {
    setStatus('Подключённая программа изменилась. Обновите сведения и предпросмотр перед отправкой.', 'error');
    return false;
  }
  return true;
};
const saveManagementSelection = () => safeStorage.setItem('agent4k.adminManagement.' + currentIdentityKey(), JSON.stringify({
  organizationId: selectedOrganizationId,
  views: [...organizationViews],
  assessments: [...selectedAssessmentRefs],
}));
const restoreManagementSelection = () => {
  if (restoredManagementIdentity === currentIdentityKey()) return;
  restoredManagementIdentity = currentIdentityKey();
  try {
    const saved = JSON.parse(safeStorage.getItem('agent4k.adminManagement.' + currentIdentityKey()) || '{}');
    selectedOrganizationId = Number(saved.organizationId) || null;
    for (const [id, view] of saved.views || []) {
      if (managementSections.includes(view)) organizationViews.set(Number(id), view);
    }
    for (const [key, ref] of saved.assessments || []) {
      if (String(key).startsWith(currentIdentityKey() + ':') && typeof ref === 'string') selectedAssessmentRefs.set(key, ref);
    }
  } catch { /* Invalid local navigation is ignored; the server still controls access. */ }
};
const managementNavigation = () => ({
  ownerId: currentIdentityKey(),
  organizationId: selectedOrganizationId,
  assessmentRef: getSelectedAdminOrganizationAssessment(selectedOrganizationId),
  view: organizationViews.get(Number(selectedOrganizationId)) || 'people',
});
const restoreManagementNavigation = (navigation) => {
  if (navigation?.ownerId !== currentIdentityKey() || !Number.isInteger(navigation.organizationId)) return;
  selectedOrganizationId = navigation.organizationId;
  organizationViews.set(selectedOrganizationId, managementSections.includes(navigation.view) ? navigation.view : 'people');
  if (typeof navigation.assessmentRef === 'string') {
    selectedAssessmentRefs.set(organizationKey(selectedOrganizationId), navigation.assessmentRef);
  }
};
const formDraftKey = (organizationId, form, assessmentRef = '') => {
  const action = String(form?.dataset?.draftAction || form?.dataset?.action || 'unknown');
  return createAdminOrganizationDraftKey({
    identityKey: currentIdentityKey(),
    organizationId,
    action,
    assessmentRef,
    revisionId: action === 'unknown' ? form?.dataset?.questionnaireRevisionId || '' : '',
  });
};

const selfParticipationDraftKey = (organizationId) => createAdminOrganizationDraftKey({
  identityKey: currentIdentityKey(), organizationId, action: 'add-self-participant',
});
const matchesSelfParticipationScope = (value, organizationId) =>
  value?.key === selfParticipationDraftKey(organizationId) && value.session === getSessionGeneration();

const clearSelfParticipationForm = () => {
  if (selfParticipationForm) managementDrafts.delete(selfParticipationForm.key);
  selfParticipationForm = null;
  selfParticipationOperation = null;
};
const clearOtherSelfParticipation = (organizationId) => {
  if ([selfParticipationForm, selfParticipationOperation].some((value) =>
    value && !matchesSelfParticipationScope(value, organizationId))) clearSelfParticipationForm();
};
const selfParticipationDetails = (organizationId) => Object.fromEntries(
  Object.values(managementDrafts.get(selfParticipationDraftKey(organizationId))?.fields || {})
    .map(({ name, value }) => [name, value]),
);
const selfParticipationSignature = (details) => JSON.stringify([details.full_name, details.role_description]);

const editableFields = (root) => [...root.querySelectorAll('input, textarea, select')]
  .filter((field) => field.type !== 'file' && field.type !== 'hidden' && field.name);
const formSignature = (form) => JSON.stringify([
  ...editableFields(form).map((field) => [
    field.name, field.value, ['checkbox', 'radio'].includes(field.type) ? field.checked : null,
  ]),
  ...[...form.querySelectorAll('input[type="file"][name]')].map((field) => [
    field.name,
    [...(field.files || [])].map((file) => [file.name, file.size, file.type, file.lastModified]),
  ]),
]);
const questionnaireInputSignature = (organizationId, action) => {
  const card = adminOrganizationsList.querySelector(
    '[data-organization-id="' + Number(organizationId) + '"]',
  );
  const form = card?.querySelector('form[data-action="' + action + '"]');
  return form ? formSignature(form) : '';
};
const isQuestionnaireRevisionNewer = (candidate, reference) => {
  const candidateId = Number(candidate?.id || 0);
  const referenceId = Number(reference?.id || 0);
  if (candidateId && referenceId && candidateId !== referenceId) return candidateId > referenceId;
  const candidateTime = Date.parse(candidate?.confirmed_at || candidate?.created_at || '') || 0;
  const referenceTime = Date.parse(reference?.confirmed_at || reference?.created_at || '') || 0;
  return candidateTime > referenceTime;
};
const mergeQuestionnaireRevision = (received, cached) => {
  if (!cached) return received;
  const latest = isQuestionnaireRevisionNewer(cached, received) ? cached : received;
  const confirmed = Number(cached.effective_confirmed?.id || 0) > Number(received.effective_confirmed?.id || 0)
    ? cached.effective_confirmed : received.effective_confirmed;
  return { ...latest, effective_confirmed: confirmed, readiness: received.readiness || latest.readiness };
};
const questionnaireErrorMessage = (error, fallback) => {
  const message = String(error?.message || '');
  if (message.includes('QUESTIONNAIRE_REVISION_CONFLICT')) return 'Эта редакция устарела: уже подтверждена более новая. Обновите предпросмотр.';
  if (message.includes('QUESTIONNAIRE_ORGANIZATION_NAME_CONFLICT')) return 'Название организации изменилось после сохранения черновика. Сверьте текущее название и обновите предпросмотр; введённый текст сохранён.';
  if (message.includes('QUESTIONNAIRE_CONTEXT_VERSION_CONFLICT')) return 'Сведения организации изменились после сохранения черновика. Обновите предпросмотр перед подтверждением; введённый текст сохранён.';
  if (message.includes('QUESTIONNAIRE_NOT_READY_FOR_CONFIRMATION')) return 'Анкета ещё не готова к подтверждению. Исправьте обязательные поля.';
  if (message.includes('STUDENT_ORGANIZATION_TYPE_REQUIRED')) return 'Укажите фактический тип учебного заведения, например университет или колледж.';
  if (message.includes('QUESTIONNAIRE_TEMPLATE_MISMATCH')) return 'Файл создан по другой версии шаблона. Скачайте актуальный шаблон и повторите загрузку.';
  if (message.includes('QUESTIONNAIRE_FILE_TOO_LARGE')) return 'Файл анкеты слишком большой.';
  if (message.includes('IDEMPOTENCY_CONFLICT')) return 'Данные операции изменились. Повторите предпросмотр.';
  return message || fallback;
};

const membershipErrorMessage = (error, fallback) => {
  const message = String(error?.message || '');
  if (message.includes('ORGANIZATION_MEMBERSHIP_CONFLICT:')) {
    return message.split('ORGANIZATION_MEMBERSHIP_CONFLICT:', 2)[1].trim();
  }
  if (message === 'ORGANIZATION_ACCESS_PAUSED') return 'Организация неактивна. Изменение доступа станет доступно после восстановления.';
  if (message === 'ADMIN_EMAIL_ALREADY_LINKED') return 'Эта почта уже привязана к другому аккаунту. Укажите отдельную именную почту.';
  if (error?.status === 401) return 'Сессия истекла. Войдите снова; введённые данные формы сохранены в этой вкладке.';
  if (error?.name === 'RequestDeadlineError') return 'Не удалось подтвердить результат операции. Обновите список перед безопасным повтором.';
  if (error instanceof TypeError) return 'Не удалось связаться с сервером. Проверьте соединение.';
  if (Number(error?.status) >= 500) return fallback + ' Произошла ошибка сервиса.';
  return message || fallback;
};

const invitationRevokeErrorMessage = (error) => {
  const message = String(error?.message || '');
  const errorCode = String(error?.code || '');
  const labels = {
    INVITATION_ALREADY_USED: 'Приглашение уже использовано. Обычный вход и назначение участника сохранены.',
    INVITATION_NOT_FOUND: 'Приглашение больше не найдено. Список участников обновлён.',
    INVITATION_STATE_CHANGED: 'Состояние участника изменилось: приглашение нельзя отозвать после начала знакомства. Список участников обновлён.',
  };
  const code = Object.keys(labels).find((item) => errorCode === item || message.includes(item));
  return code ? labels[code] : (message || 'Не удалось отозвать приглашение.');
};

const captureFormDraft = (organizationId, form, { assessmentRef: assessmentOverride = null, updateSelected = true } = {}) => {
  const fields = editableFields(form);
  const assignmentField = form.querySelector('[name="assignment_ref"]');
  const assignmentRef = assessmentOverride ?? assignmentField?.value ?? form?.dataset?.assessmentRef ?? '';
  const view = form.closest('[data-admin-view]');
  const selectedRef = selectedAssessmentRefs.get(organizationKey(organizationId)) || '';
  const changedActiveScope = assessmentOverride === null && updateSelected && assignmentRef && selectedRef &&
    assignmentRef.trim() !== selectedRef && !view?.classList.contains('hidden');
  const storageRef = changedActiveScope ? selectedRef : assignmentRef;
  if (updateSelected && assignmentRef && !view?.classList.contains('hidden')) {
    selectedAssessmentRefs.set(organizationKey(organizationId), assignmentRef.trim());
  }
  const draftKey = formDraftKey(organizationId, form, storageRef);
  // A pristine form is not a user draft. In particular, an untouched empty form
  // must not mask the confirmed revision returned by the initial async GET.
  if (!managementDrafts.has(draftKey) && renderedFormSignatures.get(form) === formSignature(form)) return;
  managementDrafts.set(draftKey, {
    fields: Object.fromEntries(fields.map((field) => [field.name + ':' + field.value,
      { name: field.name, value: field === assignmentField && (assessmentOverride !== null || changedActiveScope)
        ? storageRef : field.value, checked: field.checked, type: field.type }])),
    focusedName: form.contains(document.activeElement) ? document.activeElement?.name || null : null,
    csvFileName: form.querySelector('input[type="file"][name="csv"]')?.files?.[0]?.name ||
      form.querySelector('[data-csv-reselect]')?.dataset.csvReselect || '',
  });
};

const participantSelectionKey = (organizationId) => {
  const key = organizationKey(organizationId);
  const assessmentRef = selectedAssessmentRefs.get(key) || '';
  return key + ':participant-selection:' + assessmentRef;
};

const participantCheckboxes = (view) => [...(view?.querySelectorAll('input[name="invitation_email"]:enabled') || [])];

const selectedBulkParticipants = (form, participants) => participants.filter((field) =>
  field.checked && (!form.dataset.bulkFor || field.dataset.bulkFor.split(' ').includes(form.dataset.bulkFor)));

export const getAdminBulkParticipants = (form, organizationId) => {
  const view = form.closest('[data-admin-view="people"]');
  if (!form.isConnected || !view || view.classList.contains('hidden') || state.currentScreen !== 'admin-organizations' ||
      Number(selectedOrganizationId) !== organizationId) return [];
  return selectedBulkParticipants(form, participantCheckboxes(view));
};

const captureParticipantSelection = (organizationId, card) => {
  const fields = participantCheckboxes(card);
  managementDrafts.set(participantSelectionKey(organizationId), {
    fields: Object.fromEntries(fields.map((field) => [field.value, { value: field.value, checked: field.checked }])),
  });
};

const syncParticipantSelection = (card, changed = null) => {
  const participants = participantCheckboxes(card);
  const selectAll = card.querySelector('input[name="select_all_participants"]');
  if (changed && changed === selectAll) participants.forEach((field) => { field.checked = selectAll.checked; });
  const selectedCount = participants.filter((field) => field.checked).length;
  if (selectAll) {
    selectAll.checked = selectedCount === participants.length && participants.length > 0;
    selectAll.indeterminate = selectedCount > 0 && selectedCount < participants.length;
  }
  if (changed) captureParticipantSelection(Number(card.dataset.organizationId), card);
  const counter = card.querySelector('[data-selected-count]');
  if (counter) counter.textContent = String(selectedCount);
  const bulkActions = card.querySelector('[data-bulk-actions]');
  if (!bulkActions) return;
  if (counter) bulkActions.hidden = selectedCount === 0;
  bulkActions.querySelectorAll('form[data-bulk-for]').forEach((form) => {
    const matchingCount = selectedBulkParticipants(form, participants).length;
    form.querySelector('button[type="submit"]').disabled = !matchingCount;
    const role = form.querySelector('label');
    if (role) role.hidden = !matchingCount;
    const recipients = form.querySelector('[data-bulk-recipients]');
    recipients.textContent = matchingCount > 0 && matchingCount < selectedCount
      ? 'Подходят для действия: ' + matchingCount + ' из ' + selectedCount : '';
    recipients.hidden = !recipients.textContent;
  });
};

export const captureAdminOrganizationsDraft = () => {
  if (adminOrganizationsPanel.classList.contains('hidden')) return;
  adminOrganizationsList.querySelectorAll('[data-organization-id]').forEach((card) => {
    const organizationId = Number(card.getAttribute('data-organization-id'));
    const questionnaireAccessDenied = questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied;
    card.querySelectorAll('form[data-action]').forEach((form) => {
      if (form.closest('[data-member-import]') ||
          (questionnaireAccessDenied && ['preview-early-data', 'preview-questionnaire'].includes(form.dataset.action))) return;
      captureFormDraft(organizationId, form);
    });
    captureParticipantSelection(organizationId, card);
    const preview = card.querySelector('.admin-questionnaire-preview');
    if (preview && !questionnaireAccessDenied) captureFormDraft(organizationId, preview);
  });
};

const restoreFormDraft = (organizationId, form) => {
  const selectedRef = selectedAssessmentRefs.get(organizationKey(organizationId));
  const assignmentField = form.querySelector('[name="assignment_ref"]');
  if (assignmentField && assignmentField.type !== 'hidden' && selectedRef) assignmentField.value = selectedRef;
  const assessmentRef = assignmentField?.value || form?.dataset?.assessmentRef || '';
  const draft = managementDrafts.get(formDraftKey(organizationId, form, assessmentRef));
  if (!draft) return false;
  editableFields(form).forEach((field) => {
    const candidates = Object.values(draft.fields).filter((item) => item.name === field.name);
    const saved = ['checkbox', 'radio'].includes(field.type)
      ? candidates.find((item) => item.value === field.value)
      : candidates[0];
    if (!saved) return;
    if (['checkbox', 'radio'].includes(field.type)) field.checked = saved.checked;
    else field.value = saved.value;
  });
  if (draft.csvFileName && form.querySelector('input[type="file"][name="csv"]') &&
      !form.querySelector('[data-csv-reselect]')) {
    const notice = document.createElement('p');
    notice.dataset.csvReselect = draft.csvFileName;
    notice.className = 'form-status';
    notice.textContent = 'Выберите CSV-файл повторно. Остальные поля сохранены.';
    form.querySelector('input[type="file"][name="csv"]').after(notice);
  }
  form.querySelector('[name="' + CSS.escape(draft.focusedName || '') + '"]')?.focus({ preventScroll: true });
  return true;
};

const restoreConfirmedRevisionForm = (form, revision) => {
  if (!form || !revision) return false;
  if (form.dataset.action !== 'preview-early-data') return true;
  const answers = revision.answers_json || {};
  const values = {
    organization_name: answers.C01?.name,
    organization_type: answers.C01?.organization_type,
    industry: answers.C01?.industry,
    activity_description: answers.C01?.activity_description,
    purpose: answers.C02a?.participant_text,
    results_usage: answers.C03?.participant_text,
    case_reality_level: answers.C17?.case_reality_level,
    organization_name_usage_rules: answers.C17?.organization_name_usage_rules,
  };
  let restored = false;
  Object.entries(values).forEach(([name, value]) => {
    const field = form.querySelector('[name="' + name + '"]');
    if (!field || value === undefined || value === null) return;
    field.value = String(value);
    restored = true;
  });
  return restored;
};

const restoreAdminOrganizationsDraft = () => {
  adminOrganizationsList.querySelectorAll('[data-organization-id]').forEach((card) => {
    const organizationId = Number(card.getAttribute('data-organization-id'));
    card.querySelectorAll('form[data-action], .admin-questionnaire-preview').forEach((form) => {
      if (!form.closest('[data-member-import]')) restoreFormDraft(organizationId, form);
    });
    const selection = managementDrafts.get(participantSelectionKey(organizationId));
    participantCheckboxes(card).forEach((field) => {
      if (selection?.fields?.[field.value]) field.checked = selection.fields[field.value].checked;
    });
    syncParticipantSelection(card);
    card.querySelectorAll('.admin-questionnaire-preview').forEach((preview) =>
      updateAdminOrganizationQuestionnaireConfirmState(organizationId, preview));
  });
};

const clearAdminOrganizationsSessionState = () => {
  closePlatformAvailability();
  assignmentViewGeneration += 1;
  selectedOrganizationId = null;
  clearSelfParticipationForm();
  appealsFilterOrganizations.clear();
  invitationRequestsInFlight.clear();
  invitationResults.clear();
  invitationReadbacks.clear();
  assignmentSourceRequests.clear();
  assignmentOperationIds.clear();
  cancellationOperationIds.clear();
  cancellationRequestsInFlight.clear();
  programConnectionAttempts.clear();
  programConnectionOutcome = null;
  programConnectionFeedbackGeneration += 1;
  unverifiedProgramConnections.clear();
  programConnectionRequestsInFlight.clear();
  questionnairePreviews.clear();
  questionnaireRevisions.clear();
  staleQuestionnairePreviews.clear();
  questionnairePreviewRequestGenerations.clear();
  earlyDataPreviewAttempts.clear();
  organizationViews.clear();
  managementDrafts.clear();
  renderedFormSignatures = new WeakMap();
  selectedAssessmentRefs.clear();
  questionnaireConfirmRequestGenerations.clear();
  questionnaireConfirmRequestsInFlight.clear();
  questionnaireLoadStates.clear();
  questionnaireConfirmOutcomes.clear();
  operationAnchor = null;
  restoredManagementIdentity = null;
  organizationsReadStale = false;
  organizationsReadStaleReason = '';
  platformOrganizationView = 'registry';
  organizationCreatePending = null;
  organizationCreateInFlight = false;
  preparationProblemCounts = null;
  if (adminOrganizationNameInput) adminOrganizationNameInput.value = '';
  if (adminOrganizationCodeInput) adminOrganizationCodeInput.value = '';
  adminOrganizationsList?.replaceChildren();
  registryRows?.replaceChildren();
  if (registryQuery) registryQuery.value = '';
  if (registryFilter) registryFilter.value = '';
  document.getElementById('platform-problems')?.replaceChildren();
  document.getElementById('platform-checks')?.replaceChildren();
};

window.addEventListener('agent4k:assessment-context-cleared', clearAdminOrganizationsSessionState);

const clearInaccessibleOrganizationState = (organizations) => {
  const allowed = new Set(organizations.map((org) => organizationKey(org.id)));
  if (programConnectionOutcome && !allowed.has(organizationKey(programConnectionOutcome.organizationId))) {
    clearProgramConnectionFeedback();
  }
  for (const drafts of [managementDrafts, selectedAssessmentRefs, questionnairePreviews, questionnaireRevisions,
    questionnairePreviewRequestGenerations, earlyDataPreviewAttempts, questionnaireConfirmOutcomes]) {
    for (const key of drafts.keys()) {
      const scopedKey = String(key);
      if (scopedKey.startsWith(currentIdentityKey() + ':') &&
          ![...allowed].some((allowedKey) => scopedKey === allowedKey || scopedKey.startsWith(allowedKey + ':'))) {
        drafts.delete(key);
      }
    }
  }
  for (const key of staleQuestionnairePreviews) {
    if (String(key).startsWith(currentIdentityKey() + ':') &&
        ![...allowed].some((allowedKey) => String(key).startsWith(allowedKey + ':'))) {
      staleQuestionnairePreviews.delete(key);
    }
  }
  for (const organizationId of organizationViews.keys()) {
    if (!organizations.some((org) => Number(org.id) === Number(organizationId))) organizationViews.delete(organizationId);
  }
  for (const key of unverifiedProgramConnections) {
    if (!allowed.has(key)) unverifiedProgramConnections.delete(key);
  }
};

const escapeHtml = (value) =>
  String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');

const contextChoiceSelect = (field, currentValue) => {
  const current = String(currentValue || '');
  const choices = adminContextChoices.fields[field];
  const options = choices.map((value) => '<option value="' + escapeHtml(value) + '"' +
    (value === current ? ' selected' : '') + '>' + escapeHtml(value) + '</option>').join('');
  const legacy = current && !choices.includes(current)
    ? '<option value="' + escapeHtml(current) + '" selected>Ранее сохранено: ' + escapeHtml(current) + '</option>' : '';
  return '<select name="' + field + '">' +
    '<option value="" disabled' + (current ? '' : ' selected') + '>Выберите вариант</option>' +
    options + legacy + '</select>';
};

const readinessLabel = (status) => ({
  ready: 'Готово', data_missing: 'Данные не заполнены', draft_unconfirmed: 'Черновик не подтверждён',
  incomplete: 'Требуется заполнение', not_started: 'Не начато', in_progress: 'Идёт подготовка',
  idle: 'Не запущено', preparing: 'Идёт подготовка',
})[status] || 'Не удалось проверить';
const readinessRow = (title, item, target) => '<li><strong>' + escapeHtml(title) + ': ' +
  escapeHtml(readinessLabel(item?.status)) + '</strong><span>' +
  escapeHtml(item?.message || 'Не удалось получить состояние. Повторите открытие раздела.') + '</span>' +
  (target ? '<button type="button" class="text-button" data-action="show-admin-view" data-view="' +
    target + '">Перейти</button>' : '') + '</li>';
const readinessMarkup = (selectedRef, readiness) => !selectedRef || !readiness
  ? '<div class="admin-readiness-panel admin-readiness-panel--empty" data-readiness-status="not-selected"><strong>' +
    (selectedRef ? 'Готовность выбранной оценки ещё не рассчитана' : 'Выберите программу и роль в оценке') +
    '</strong><p>' + (selectedRef
      ? 'Сохраните сведения или загрузите анкету, чтобы увидеть готовность этой оценки.'
      : 'Подключённая программа определяет оценку автоматически.') + '</p></div>'
  : '<div class="admin-readiness-panel" data-readiness-status="' +
  escapeHtml(readiness?.status || 'unavailable') + '"><strong>Готовность выбранной оценки</strong><ul>' +
  readinessRow('Ранние сведения', readiness?.early, 'organization-data') +
  readinessRow('Контекст', readiness?.context, 'organization-data') +
  readinessRow('Участники', readiness?.roles, readiness?.roles?.action_view || null) +
  readinessRow('Подготовка', readiness?.preparation, null) + '</ul>' +
  '<p>Добавлять участников можно до заполнения анкеты. Приглашение, назначение и начало оценки проверяются сервером отдельно.</p></div>';

const organizationDataReadiness = (programState, readiness, roleLabel, questionnaireLabel, sourceMarkup) => {
  const program = programState.program;
  if (!program) {
    return '<div class="admin-readiness-panel admin-data-readiness" data-questionnaire-program-state="' +
      programState.status + '"><p>' + escapeHtml(programState.message) + '</p>' +
      (programState.status === 'unknown'
        ? '<button type="button" class="text-button" data-action="check-program-connection">Проверить состояние подключения</button>' : '') + '</div>';
  }
  const label = readiness ? readinessLabel(readiness.status) : 'ещё не рассчитана';
  return '<details class="admin-readiness-panel admin-data-readiness" data-readiness-status="' +
    escapeHtml(readiness?.status || 'not-calculated') + '"><summary>Готовность оценки · ' + escapeHtml(label) +
    '</summary><section class="admin-assessment-identity" aria-label="Выбранная оценка программы"><strong>' +
    escapeHtml(programIdentity(program)) + '</strong><dl><dt>Версия программы</dt><dd>' +
    escapeHtml(program.program_version) + '</dd><dt>Роль в оценке</dt><dd>' + escapeHtml(roleLabel) + '</dd>' +
    (questionnaireLabel ? '<dt>Анкета</dt><dd>' + escapeHtml(questionnaireLabel) + '</dd>' : '') + '</dl></section>' +
    (readiness ? '<ul>' + readinessRow('Ранние сведения', readiness.early, null) +
      readinessRow('Контекст', readiness.context, null) +
      readinessRow('Участники', readiness.roles, readiness.roles?.action_view || null) +
      readinessRow('Подготовка', readiness.preparation, null) + '</ul>'
      : '<p>Подтвердите сведения, чтобы проверить готовность оценки.</p>') + sourceMarkup + '</details>';
};

const participantPreviewMarkup = '<aside class="admin-data-participant-preview" data-organization-participant-preview>' +
  '<h4>Как увидит участник</h4><div class="admin-data-participant-briefing">' +
  '<h5 data-preview-value="organization_name" data-empty="Название организации"></h5>' +
  '<dl><div><dt>Зачем проводится оценка</dt><dd data-preview-value="purpose" data-empty="Здесь появится цель оценки."></dd></div>' +
  '<div><dt>Как будут использоваться результаты</dt><dd data-preview-value="results_usage" data-empty="Здесь появится текст для участника."></dd></div></dl>' +
  '<p>Отчёт доступен вам и действующим администраторам вашей организации.</p></div></aside>';

const operationRoot = () => {
  if (!operationAnchor || operationAnchor.identity !== currentIdentityKey()) return null;
  const card = adminOrganizationsList.querySelector('[data-organization-id="' + operationAnchor.organizationId + '"]');
  return card?.querySelector(operationAnchor.selector) || card?.querySelector('.admin-questionnaire-confirmation') || null;
};

const setLocalOperationStatus = (root, message, tone) => {
  let local = root?.querySelector('[data-operation-status]');
  if (!local && root) {
    local = document.createElement('p');
    local.className = 'admin-organizations-status';
    local.dataset.operationStatus = '';
    local.setAttribute('aria-live', 'polite');
    local.setAttribute('role', 'status');
    local.tabIndex = -1;
    root.append(local);
  }
  if (local) {
    local.textContent = message || '';
    local.dataset.tone = tone;
    local.classList.toggle('hidden', !message);
  }
  return local;
};

const organizationDataForm = (organizationId) => adminOrganizationsList.querySelector(
  '[data-organization-id="' + Number(organizationId) + '"] form[data-action="preview-early-data"]',
);
const confirmationNeedsReadback = (outcome) => ['unknown', 'conflict', 'rejected'].includes(outcome?.status);

const updateOrganizationDataForm = (form) => {
  if (!form) return;
  const organizationId = Number(form.closest('[data-organization-id]').dataset.organizationId);
  const key = assessmentKey(organizationId, form.dataset.assessmentRef);
  const outcome = questionnaireConfirmOutcomes.get(key);
  const busy = earlyDataPreviewAttempts.get(key)?.inFlight || questionnaireConfirmRequestsInFlight.has(key);
  const unchanged = form.hasAttribute('data-confirmed-form') && editableFields(form).every((field) =>
    field instanceof HTMLSelectElement ? field.selectedOptions[0]?.defaultSelected : field.value === field.defaultValue);

  const preview = form.parentElement.querySelector('[data-organization-participant-preview]');
  preview.querySelectorAll('[data-preview-value]').forEach((value) => {
    value.textContent = form.elements[value.dataset.previewValue].value.trim() || value.dataset.empty;
  });

  const reviewButton = form.querySelector('[data-action="confirm-questionnaire"]');
  const needsReadback = confirmationNeedsReadback(outcome);
  const canReview = reviewButton && !staleQuestionnairePreviews.has(key) && !needsReadback;
  if (reviewButton) {
    reviewButton.hidden = !canReview || unchanged;
    updateAdminOrganizationQuestionnaireConfirmState(organizationId, reviewButton.closest('.admin-questionnaire-preview'));
  }
  const renameNotice = form.querySelector('[data-organization-rename]');
  if (renameNotice) renameNotice.hidden = !canReview;
  form.querySelector('[data-organization-confirmed]').hidden = !unchanged || needsReadback;
  const previous = form.querySelector('[data-previous-organization-revision]');
  if (previous) previous.hidden = unchanged;
  const submit = form.querySelector('[data-early-data-submit]');
  submit.hidden = unchanged || Boolean(canReview) || needsReadback;
  submit.disabled = Boolean(busy) || form.hasAttribute('data-confirmation-unavailable');
  submit.textContent = earlyDataPreviewAttempts.get(key)?.inFlight ? 'Проверяем сведения…' :
    busy ? 'Подтверждаем…' : 'Подтвердить сведения';
  const check = form.querySelector('[data-action="check-questionnaire-confirmation"]');
  if (check) check.disabled = Boolean(busy);
};

const organizationDataIsVisible = (organizationId, assessmentRef) =>
  state.currentScreen === 'admin-organizations' && Number(selectedOrganizationId) === Number(organizationId) &&
  organizationViews.get(Number(organizationId)) === 'organization-data' &&
  organizationDataForm(organizationId)?.dataset.assessmentRef === assessmentRef;
const focusOrganizationDataAction = (organizationId, assessmentRef) => {
  if (!organizationDataIsVisible(organizationId, assessmentRef) || document.activeElement !== document.body) return;
  organizationDataForm(organizationId).querySelector(
    '[data-organization-confirmed]:not([hidden]), .admin-questionnaire-confirmation button:not([hidden]):enabled',
  )?.focus({ preventScroll: true });
};

const setOrganizationDataStatus = (organizationId, assessmentRef, message, tone) => {
  if (!organizationDataIsVisible(organizationId, assessmentRef)) return;
  const form = organizationDataForm(organizationId);
  const root = form.querySelector('.admin-questionnaire-confirmation');
  const focus = !form.contains(document.activeElement) || root.contains(document.activeElement);
  setStatus(message, tone, root, { focus });
};

const setStatus = (message, tone = 'muted', root = operationRoot(), { focus = true } = {}) => {
  if (!adminOrganizationsStatus) return;
  adminOrganizationsStatus.textContent = message || '';
  adminOrganizationsStatus.classList.toggle('hidden', !message);
  adminOrganizationsStatus.dataset.tone = tone;
  const local = setLocalOperationStatus(root, message, tone);
  adminOrganizationsStatus.classList.toggle('hidden', !message || Boolean(local));
  if (focus && message && tone !== 'loading' && !adminOrganizationsPanel.classList.contains('hidden')) {
    const target = local || adminOrganizationsStatus;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: 'nearest' });
  }
};

const programConnectionForm = (organizationId) => adminOrganizationsList?.querySelector(
  '[data-organization-id="' + Number(organizationId) + '"] form[data-action="connect-assessment-program"]',
);
const connectedProgramId = (organizationId) => Number(state.adminOrganizations?.items
  ?.find((org) => Number(org.id) === Number(organizationId))?.assessment_program?.program_definition_id || 0);
const readinessForProgram = (readiness, program) =>
  Number(readiness?.program_definition_id || 0) === Number(program?.program_definition_id || 0) &&
  (program?.program_definition_id == null || readiness?.program_version === program.program_version) ? readiness : null;
const clearProgramConnectionFeedback = () => {
  programConnectionFeedbackGeneration += 1;
  if (programConnectionOutcome && adminOrganizationsStatus?.textContent === programConnectionOutcome.message) {
    adminOrganizationsStatus.textContent = '';
    adminOrganizationsStatus.classList.add('hidden');
  }
  programConnectionOutcome = null;
  adminOrganizationsList?.querySelectorAll('form[data-action="connect-assessment-program"] [data-operation-status]')
    .forEach((element) => element.remove());
};
const restoreProgramConnectionFeedback = () => {
  const outcome = programConnectionOutcome;
  if (!outcome) return;
  const form = programConnectionForm(outcome.organizationId);
  if (outcome.identityEpoch !== state.identityEpoch || outcome.identityKey !== currentIdentityKey() ||
      Number(selectedOrganizationId) !== outcome.organizationId ||
      Number(form?.elements.program_definition_id?.value) !== outcome.programDefinitionId ||
      connectedProgramId(outcome.organizationId) !== outcome.connectedProgramDefinitionId) {
    clearProgramConnectionFeedback();
    return;
  }
  // Rehydrate only this exact form, without replaying focus/global messages.
  setLocalOperationStatus(form, outcome.message, outcome.tone);
};

// Remember the action by stable DOM attributes: mutations re-render the card.
const trackOperation = (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const form = event.type === 'submit' ? target?.closest('form[data-action]') : null;
  if (form?.closest('[data-member-import]') || form?.dataset.action === 'add-self-participant') return;
  const button = event.type === 'click' ? target?.closest('button[data-action]') : null;
  if (!form && (!button || ['show-admin-view', 'refresh-questionnaire-preview', 'use-legacy-profile',
    'open-member-card', 'open-member-appeals', 'open-member-report', 'toggle-appeals-filter',
    'check-member-preparation', 'open-member-processing', 'view-admin-access',
    'open-organization-account-appeals', 'show-self-participation', 'cancel-self-participation',
    'check-self-participation'].includes(button.dataset.action))) return;
  const root = form || button.closest('.admin-questionnaire-preview') || button.parentElement;
  const card = root?.closest('[data-organization-id]');
  if (!card) return;
  if ((form?.dataset.action === 'connect-assessment-program' || button?.dataset.action === 'check-program-connection') &&
      programConnectionRequestsInFlight.has(organizationKey(card.dataset.organizationId))) return;
  clearProgramConnectionFeedback();
  const selector = form?.hasAttribute('data-bulk-for') ? '[data-people-batch-status]'
    : form ? 'form[data-action="' + CSS.escape(form.dataset.action) + '"]'
    : root.matches('.admin-questionnaire-preview')
      ? '.admin-questionnaire-preview[data-questionnaire-revision-id="' + root.dataset.questionnaireRevisionId + '"]'
      : root.closest('[data-organization-admins]') ? '[data-organization-admins]'
        : '[data-admin-view="' + CSS.escape(root.closest('[data-admin-view]')?.dataset.adminView || 'people') + '"]';
  if (selector !== '[data-people-batch-status]') card.querySelector('[data-people-batch-status]')?.replaceChildren();
  operationAnchor = { identity: currentIdentityKey(), organizationId: Number(card.dataset.organizationId), selector };
  if (form?.dataset.action === 'add-admin') {
    setStatus('', 'muted', card.querySelector('[data-organization-admins]'));
    return;
  }
  // Keep the result anchor, but a confirmation dialog is not a running command.
  if (form?.dataset.action !== 'preview-early-data' &&
      !['cancel-member-assignment', 'revoke-member-invitation', 'open-member-assignment', 'purge-account', 'delete-admin', 'retry-questionnaire-load',
        'confirm-questionnaire', 'check-questionnaire-confirmation', 'open-organization-reports', 'reset-member-password'].includes(button?.dataset.action)) {
    setStatus('Выполняем действие…', 'loading');
  }
};
adminOrganizationsList?.addEventListener('input', (event) => {
  if (!(event.target instanceof HTMLInputElement) || !event.target.name) return;
  const form = event.target.closest('form[data-action="add-self-participant"]');
  const organizationId = Number(form?.closest('[data-organization-id]')?.dataset.organizationId);
  if (form && organizationId === selectedOrganizationId && matchesSelfParticipationScope(selfParticipationForm, organizationId)) {
    captureFormDraft(organizationId, form);
  }
});
adminOrganizationsList?.addEventListener('change', (event) => {
  const field = event.target;
  if (!(field instanceof HTMLInputElement) || !['invitation_email', 'select_all_participants'].includes(field.name)) return;
  const card = field.closest('[data-organization-id]');
  if (card) syncParticipantSelection(card, field);
});
adminOrganizationsPanel?.addEventListener('submit', trackOperation, true);
adminOrganizationsPanel?.addEventListener('click', trackOperation, true);
adminOrganizationsPanel?.addEventListener('change', (event) => {
  if (event.target instanceof Element && event.target.matches(
    'form[data-action="connect-assessment-program"] select[name="program_definition_id"]',
  )) clearProgramConnectionFeedback();
});

const requestOrganizations = async (url, options, fallbackMessage, {
  isCurrent = () => true, refreshAfterSupersededWrite = false,
} = {}) => {
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const sameContext = () => isCurrent() && state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey;
  const refreshOnSuccess = refreshAfterSupersededWrite && !state.adminOrganizations?.is_superadmin;
  const requestGeneration = ++organizationsRequestGeneration;
  const response = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
    ...options,
  });
  const data = await readApiResponse(response, fallbackMessage);
  if (!sameContext()) return null;
  if (requestGeneration !== organizationsRequestGeneration) {
    if (!refreshOnSuccess) return null;
    // The write committed, but its collection snapshot cannot replace a newer one.
    await refreshAdminOrganizationsSafely({ isCurrent: sameContext, announce: false });
    return sameContext() ? data : null;
  }
  const organizations = data.organizations || data;
  if (!Array.isArray(organizations.items)) throw new Error(fallbackMessage);
  // Preserve live input, not the earlier draft captured before this request.
  // Keep this after the identity/generation guard and before replacing the data.
  captureAdminOrganizationsDraft();
  organizationsReadStale = false;
  organizationsReadStaleReason = '';
  state.adminOrganizations = organizations;
  acceptSelfParticipationReadback(selectedOrganizationId);
  persistAssessmentContext();
  renderAdminOrganizations();
  return data;
};

const markOrganizationsReadStale = (reason) => {
  captureAdminOrganizationsDraft();
  organizationsReadStale = true;
  organizationsReadStaleReason = String(reason || 'Не удалось подтвердить актуальное состояние.');
  renderAdminOrganizations();
};

const isCancelledRead = (error, signal) =>
  signal?.aborted || ['AbortError', 'StaleApiResponseError'].includes(error?.name);

const organizationsReadError = (error) => {
  if ([401, 403].includes(error?.status)) return 'Доступ к организациям недоступен.';
  if (error?.name === 'RequestDeadlineError') return 'Сервер не ответил вовремя. Попробуйте обновить список.';
  return 'Не удалось получить ответ сервера.';
};

export const refreshAdminOrganizationsSafely = async ({ isCurrent = () => true, announce = true } = {}) => {
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const requestGeneration = organizationsRequestGeneration + 1;
  const signal = state.currentScreen === 'admin-organizations' ? platformRead?.signal : undefined;
  const isReadCurrent = () => !signal?.aborted && isCurrent() && state.identityEpoch === identityEpoch &&
    currentIdentityKey() === identityKey;
  try {
    const data = await requestOrganizations(
      '/users/admin/organizations',
      { method: 'GET', headers: {}, cache: 'no-store', signal },
      'Не удалось обновить организации.', { isCurrent: isReadCurrent },
    );
    if (!data || !isReadCurrent()) return false;
    if (data.is_superadmin && state.currentScreen === 'admin-organizations') {
      void loadPreparationProblemCounts(() => isReadCurrent() && state.currentScreen === 'admin-organizations');
    }
    if (announce) setStatus('Состояние организаций обновлено.', 'success', undefined, { focus: false });
    return true;
  } catch (error) {
    if (isCancelledRead(error, signal) || !isReadCurrent() ||
        organizationsRequestGeneration !== requestGeneration) return false;
    markOrganizationsReadStale(organizationsReadError(error));
    if (announce) setStatus('Состояние не обновлено. Последние показанные данные могут быть устаревшими.', 'error', undefined, { focus: false });
    return false;
  }
};

export const loadAdminOrganizations = async ({ isCurrent = () => true, signal } = {}) => {
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const requestGeneration = organizationsRequestGeneration + 1;
  let data;
  try {
    data = await requestOrganizations(
      '/users/admin/organizations',
      { method: 'GET', headers: {}, signal },
      'Не удалось загрузить организации.', { isCurrent },
    );
  } catch (error) {
    if (isCancelledRead(error, signal) || !isCurrent() || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
        organizationsRequestGeneration !== requestGeneration) return null;
    markOrganizationsReadStale(organizationsReadError(error));
    throw error;
  }
  if (!data || !isCurrent() || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return null;
  if (data.is_superadmin) return data;
  await Promise.all((data.items || []).map((org) => loadQuestionnaireRevisions(
    org.id, { identityEpoch, identityKey, render: false, isCurrent },
  )));
  if (!isCurrent() || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return null;
  captureAdminOrganizationsDraft();
  renderAdminOrganizations();
  return data;
};

const loadQuestionnaireRevisions = async (organizationId, context = {}) => {
  const identityEpoch = context.identityEpoch ?? state.identityEpoch;
  const identityKey = context.identityKey ?? currentIdentityKey();
  if (context.isCurrent?.() === false || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return null;
  const key = organizationKey(organizationId);
  const generation = (questionnaireLoadGenerations.get(key) || 0) + 1;
  questionnaireLoadGenerations.set(key, generation);
  questionnaireLoadStates.set(key, { status: 'loading' });
  if (context.render !== false) {
    captureAdminOrganizationsDraft();
    renderAdminOrganizations();
  }
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/questionnaire', {
      credentials: 'same-origin',
    });
    const result = await readApiResponse(response, 'Не удалось загрузить сохранённые анкеты.');
    if (context.isCurrent?.() === false || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
        questionnaireLoadGenerations.get(key) !== generation) return null;
    const items = Array.isArray(result?.items) ? result.items : [];
    const merged = new Map(items.map((item) => [item.assignment_ref, item]));
    for (const cached of questionnaireRevisions.get(key) || []) {
      const received = merged.get(cached.assignment_ref);
      if (received) merged.set(cached.assignment_ref, mergeQuestionnaireRevision(received, cached));
    }
    questionnaireRevisions.set(key, [...merged.values()]);
    questionnaireLoadStates.set(key, { status: items.length ? 'ready' : 'empty' });
    if (context.render !== false) {
      captureAdminOrganizationsDraft();
      renderAdminOrganizations();
    }
    return items;
  } catch (error) {
    if (context.isCurrent?.() === false || state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
        questionnaireLoadGenerations.get(key) !== generation) return null;
    const accessDenied = error?.status === 401 || error?.status === 403;
    if (accessDenied) {
      questionnaireRevisions.delete(key);
      // A denied read must not resurrect the snapshot captured before the GET.
      for (const draftKey of managementDrafts.keys()) {
        if (['preview-early-data', 'preview-questionnaire', 'questionnaire-preview']
          .some((action) => String(draftKey).startsWith(key + ':' + action + ':'))) managementDrafts.delete(draftKey);
      }
      for (const scopedState of [questionnairePreviews, earlyDataPreviewAttempts, questionnaireConfirmOutcomes]) {
        for (const scopeKey of scopedState.keys()) {
          if (String(scopeKey).startsWith(key + ':')) scopedState.delete(scopeKey);
        }
      }
    }
    questionnaireLoadStates.set(key, {
      status: 'error', accessDenied, message: accessDenied
        ? 'Нет доступа к сохранённым анкетам этой организации.'
        : error.message || 'Не удалось загрузить сохранённые анкеты.',
    });
    if (context.render !== false) {
      if (!accessDenied) captureAdminOrganizationsDraft();
      renderAdminOrganizations();
    }
    return null;
  }
};

export const retryAdminOrganizationQuestionnaireLoad = (organizationId) =>
  loadQuestionnaireRevisions(organizationId);

const normalizedOrganizationCode = (code) => code.trim().toLowerCase()
  .replace(/\s/gu, '-').replace(/[^\p{L}\p{N}_-]/gu, '').replace(/^[-_]+|[-_]+$/gu, '');
const findOrganizationByCode = (data, code) => data?.items?.find((item) => item.code === code);
const createOperationStorageKey = () => 'agent4k.organizationCreate.' + currentIdentityKey();
const rememberCreateAttempt = (attempt) => {
  organizationCreatePending = attempt;
  writeSessionOperation(createOperationStorageKey(), attempt ? JSON.stringify(attempt) : null);
};
const showOrganizationCreateAttempt = () => {
  if (!organizationCreatePending && !organizationCreateInFlight) {
    try {
      const saved = JSON.parse(readSessionOperation(createOperationStorageKey()));
      if (typeof saved?.code === 'string' && typeof saved.name === 'string' && saved.code && saved.name) {
        organizationCreatePending = saved;
        adminOrganizationNameInput.value = saved.name;
        adminOrganizationCodeInput.value = saved.code;
      }
    } catch { /* Ignore malformed local storage. */ }
  }
  const locked = organizationCreateInFlight || Boolean(organizationCreatePending);
  adminOrganizationNameInput.readOnly = locked;
  adminOrganizationCodeInput.readOnly = locked;
  adminOrganizationCreateButton.disabled = organizationCreateInFlight;
  adminOrganizationCreateButton.textContent = organizationCreatePending ? 'Проверить создание' : 'Создать';
};

export const createAdminOrganization = async () => {
  if (organizationCreateInFlight || !state.adminOrganizations?.is_superadmin || platformOrganizationView !== 'create') return;
  const name = String(adminOrganizationNameInput?.value || '').trim();
  const code = normalizedOrganizationCode(String(adminOrganizationCodeInput?.value || ''));
  if (!name || !code) {
    setStatus('Укажите название и код организации.', 'error');
    return;
  }
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const isCurrent = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey;
  const isVisible = () => isCurrent() && platformOrganizationView === 'create' &&
    state.currentScreen === 'admin-organizations';
  const setCreateStatus = (message, tone) => { if (isVisible()) setStatus(message, tone, null); };
  const openCreated = (organization, recovered) => {
    rememberCreateAttempt(null);
    adminOrganizationNameInput.value = '';
    adminOrganizationCodeInput.value = '';
    if (!isVisible()) return;
    selectAdminOrganization(organization.id);
    setStatus(recovered ? 'Создание подтверждено по коду организации.' : 'Организация создана.', 'success', null, { focus: false });
  };
  const readCreateOutcome = async () => {
    const pending = organizationCreatePending;
    try {
      const data = await requestOrganizations('/users/admin/organizations',
        { method: 'GET', cache: 'no-store' }, 'Не удалось проверить создание организации.', { isCurrent });
      if (!isCurrent()) return;
      if (!data?.is_superadmin || !Array.isArray(data.items)) throw new Error('Исход создания неизвестен.');
      const match = findOrganizationByCode(data, pending.code);
      rememberCreateAttempt(null);
      if (match?.name === pending.name) openCreated(match, true);
      else if (match) setCreateStatus('Этот код уже используется другой организацией.', 'error');
      else setCreateStatus('Организация с этим кодом пока не найдена. Можно повторить создание.', 'muted');
    } catch (_error) {
      setCreateStatus('Исход создания пока неизвестен. Проверьте организацию по тому же коду.', 'error');
    }
  };
  organizationCreateInFlight = true;
  showOrganizationCreateAttempt();
  try {
    if (organizationCreatePending) return await readCreateOutcome();
    if (!organizationsReadStale && findOrganizationByCode(state.adminOrganizations, code)) {
      setCreateStatus('Организация с таким кодом уже существует.', 'error');
      return;
    }
    rememberCreateAttempt({ code, name });
    const data = await requestOrganizations(
      '/users/admin/organizations',
      { method: 'POST', body: JSON.stringify({ name, code }) },
      'Не удалось создать организацию.',
      { isCurrent },
    );
    if (!isCurrent()) return;
    const created = findOrganizationByCode(data, code);
    if (!created || created.name !== name) throw new Error('Сервер не подтвердил создание.');
    openCreated(created, false);
  } catch (error) {
    if (!isCurrent()) return;
    if (error.status && error.status < 500) {
      rememberCreateAttempt(null);
      setCreateStatus(error.status === 409 ? 'Организация с таким кодом уже существует.' : error.message, 'error');
    } else {
      showOrganizationCreateAttempt();
      await readCreateOutcome();
    }
  } finally {
    if (isCurrent()) {
      organizationCreateInFlight = false;
      showOrganizationCreateAttempt();
    }
  }
};

export const selectAdminOrganization = (organizationId, { view = 'card', anchor } = {}) => {
  assignmentViewGeneration += 1;
  clearProgramConnectionFeedback();
  captureAdminOrganizationsDraft();
  if (Number(selectedOrganizationId) !== Number(organizationId)) clearSelfParticipationForm();
  selectedOrganizationId = Number(organizationId) || null;
  if (state.adminOrganizations?.is_superadmin && selectedOrganizationId) {
    platformOrganizationView = view;
    syncUrlState('admin-organizations', {
      organizationId: selectedOrganizationId, organizationView: view, organizationAnchor: anchor,
    });
    setStatus('');
  }
  saveManagementSelection();
  renderAdminOrganizations();
};

export const selectAdminOrganizationView = (organizationId, view) => {
  if (state.adminOrganizations?.is_superadmin) return;
  const restoreFocus = document.activeElement?.matches('[data-action="show-admin-view"]');
  assignmentViewGeneration += 1;
  captureAdminOrganizationsDraft();
  organizationViews.set(Number(organizationId), managementSections.includes(view) ? view : 'people');
  saveManagementSelection();
  renderAdminOrganizations();
  if (restoreFocus) adminOrganizationsList.querySelector('.admin-organization-step.current')?.focus({ preventScroll: true });
};

export const selectAdminOrganizationAssessment = (organizationId, form, assessmentRef, previousRef = '') => {
  assignmentViewGeneration += 1;
  const nextRef = String(assessmentRef || '').trim();
  const oldRef = String(previousRef || selectedAssessmentRefs.get(organizationKey(organizationId)) || '').trim();
  if (oldRef && oldRef !== nextRef) {
    captureFormDraft(organizationId, form, { assessmentRef: oldRef, updateSelected: false });
  }
  selectedAssessmentRefs.set(organizationKey(organizationId), nextRef);
  saveManagementSelection();
  const card = form.closest('[data-organization-id]');
  const revision = (questionnaireRevisions.get(organizationKey(organizationId)) || [])
    .find((item) => String(item.assignment_ref || '').trim() === nextRef);
  card?.querySelectorAll('form[data-action="preview-early-data"], form[data-action="preview-questionnaire"]')
    .forEach((assessmentForm) => {
      const assignmentField = assessmentForm.querySelector('[name="assignment_ref"]');
      if (assignmentField) assignmentField.value = nextRef;
      if (oldRef === nextRef) return;
      editableFields(assessmentForm).forEach((field) => {
        if (field.name === 'assignment_ref') return;
        if (['checkbox', 'radio'].includes(field.type)) field.checked = false;
        else field.value = '';
      });
      const restoredDraft = restoreFormDraft(organizationId, assessmentForm);
      if (!restoredDraft) restoreConfirmedRevisionForm(assessmentForm, revision);
      renderedFormSignatures.set(assessmentForm, formSignature(assessmentForm));
    });
  card?.querySelectorAll('.admin-questionnaire-preview').forEach((preview) => preview.remove());
  card?.querySelectorAll('[data-admin-view="questionnaire"] .admin-readiness-panel').forEach((panel) => {
    panel.outerHTML = readinessMarkup(nextRef, readinessForProgram(revision?.readiness,
      organizationById(organizationId)?.assessment_program));
  });
  updateOrganizationDataForm(organizationDataForm(organizationId));
};

export const getSelectedAdminOrganizationAssessment = (organizationId) =>
  selectedAssessmentRefs.get(organizationKey(organizationId)) ||
  (questionnaireRevisions.get(organizationKey(organizationId)) || [])[0]?.assignment_ref || '';

export const markAdminOrganizationQuestionnairePreviewStale = (organizationId, assessmentRef = '') => {
  const selectedRef = String(assessmentRef || getSelectedAdminOrganizationAssessment(organizationId)).trim();
  const key = assessmentKey(organizationId, selectedRef);
  if (questionnairePreviews.has(key)) {
    staleQuestionnairePreviews.add(key);
    const preview = organizationDataForm(organizationId)?.querySelector('.admin-questionnaire-preview');
    const stale = preview?.querySelector('[data-preview-stale]');
    if (stale) stale.hidden = false;
  }
  updateOrganizationDataForm(organizationDataForm(organizationId));
};

export const updateAdminOrganizationQuestionnaireConfirmState = (organizationId, preview) => {
  if (!preview) return;
  const busy = questionnaireConfirmRequestsInFlight.has(assessmentKey(organizationId, preview.dataset.assessmentRef));
  const outcome = questionnaireConfirmOutcomes.get(assessmentKey(organizationId, preview.dataset.assessmentRef));
  const scope = organizationProgramState(organizationId);
  const confirmButton = preview.querySelector('[data-action="confirm-questionnaire"]');
  if (confirmButton) confirmButton.disabled = busy || confirmationNeedsReadback(outcome) ||
    scope.status !== 'confirmed' || scope.assessmentRef !== preview.dataset.assessmentRef ||
    staleQuestionnairePreviews.has(assessmentKey(organizationId, preview.dataset.assessmentRef));
};

export const updateAdminOrganizationProfile = async (organizationId, payload) => {
  try {
    selectedOrganizationId = Number(organizationId);
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId,
      { method: 'PATCH', body: JSON.stringify(payload) },
      'Не удалось сохранить карточку организации.',
    );
    setStatus('Карточка организации сохранена.', 'success');
  } catch (error) {
    setStatus(error.message || 'Не удалось сохранить карточку организации.', 'error');
  }
};

export const addAdminOrganizationDomain = async (organizationId, domain) => {
  const normalizedDomain = String(domain || '').trim();
  if (!normalizedDomain) {
    setStatus('Укажите домен организации.', 'error');
    return;
  }
  try {
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/domains',
      { method: 'POST', body: JSON.stringify({ domain: normalizedDomain }) },
      'Не удалось добавить домен.',
    );
    setStatus('Домен добавлен.', 'success');
  } catch (error) {
    setStatus(error.message || 'Не удалось добавить домен.', 'error');
  }
};

export const deleteAdminOrganizationDomain = async (organizationId, domain) => {
  try {
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/domains?domain=' + encodeURIComponent(domain),
      { method: 'DELETE', headers: {} },
      'Не удалось удалить домен.',
    );
    setStatus('Домен удален.', 'success');
  } catch (error) {
    setStatus(error.message || 'Не удалось удалить домен.', 'error');
  }
};

const organizationAdminSection = (organizationId) => adminOrganizationsList?.querySelector(
  '[data-organization-id="' + Number(organizationId) + '"] [data-organization-admins]',
);

export const addAdminOrganizationAdmin = async (organizationId, { email, full_name }) => {
  const normalizedEmail = String(email || '').trim();
  if (!normalizedEmail) return false;
  const fallback = 'Не удалось добавить администратора.';
  setStatus('Добавляем администратора…', 'loading', organizationAdminSection(organizationId));
  try {
    const identityEpoch = state.identityEpoch;
    const identityKey = currentIdentityKey();
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/admins',
      { method: 'POST', body: JSON.stringify({ email: normalizedEmail, full_name: full_name || null }) },
      fallback,
    );
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
        !await refreshAdminOrganizationsSafely()) return false;
    const section = organizationAdminSection(organizationId);
    const form = section?.querySelector('form[data-action="add-admin"]');
    if (form?.elements.email.value.trim() === normalizedEmail &&
        form.elements.full_name.value.trim() === full_name) form.reset();
    setStatus('Администратор добавлен.', 'success', section);
    return true;
  } catch (error) {
    setStatus(membershipErrorMessage(error, fallback), 'error', organizationAdminSection(organizationId));
    return false;
  }
};

export const deleteAdminOrganizationAdmin = async (organizationId, email) => {
  const fallback = 'Не удалось снять права администратора.';
  setStatus('Снимаем права администратора…', 'loading', organizationAdminSection(organizationId));
  try {
    const identityEpoch = state.identityEpoch;
    const identityKey = currentIdentityKey();
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/admins?email=' + encodeURIComponent(email),
      { method: 'DELETE', headers: {} },
      fallback,
    );
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
        !await refreshAdminOrganizationsSafely()) return;
    setStatus('Права администратора сняты.', 'success', organizationAdminSection(organizationId));
  } catch (error) {
    setStatus(membershipErrorMessage(error, fallback), 'error', organizationAdminSection(organizationId));
  }
};

const selfParticipationFormInList = (action = 'add-self-participant', visible = true) =>
  adminOrganizationsList.querySelector('[data-admin-view="people"]' + (visible ? ':not(.hidden)' : '') +
    ' form[data-action="' + action + '"]');

const participationFeedback = (organizationId) =>
  matchesSelfParticipationScope(selfParticipationOperation, organizationId) ? selfParticipationOperation : null;

const restoreSelfParticipationFeedback = () => {
  const operation = participationFeedback(selectedOrganizationId);
  if (!operation) return;
  setLocalOperationStatus(selfParticipationFormInList(operation.action, false), operation.message, operation.tone);
};

export const showAdminSelfParticipation = (organizationId, show) => {
  if (state.currentScreen !== 'admin-organizations' || Number(selectedOrganizationId) !== organizationId ||
      participationFeedback(organizationId)?.busy) return;
  captureAdminOrganizationsDraft();
  clearSelfParticipationForm();
  if (show) selfParticipationForm = { key: selfParticipationDraftKey(organizationId), session: getSessionGeneration() };
  renderAdminOrganizations();
  if (show) selfParticipationFormInList()?.querySelector('h4')?.focus();
  else (adminOrganizationsList.querySelector('[data-action="show-self-participation"]') ||
    selfParticipationFormInList('add-member')?.elements.email)?.focus();
};

const ownAdminOf = (organization) => organization?.admins?.find((admin) => admin.user_id === state.pendingUser?.id);

const confirmSelfParticipation = (organizationId, operation, admin, draft, currentSignature) => {
  const ordinary = selfParticipationFormInList('add-member', false);
  const explicit = operation.action === 'add-self-participant';
  if (!explicit && ordinary && formSignature(ordinary) === operation.signature) {
    ordinary.reset();
    managementDrafts.delete(formDraftKey(organizationId, ordinary));
    renderedFormSignatures.set(ordinary, formSignature(ordinary));
  }
  const persistedDetails = {
    full_name: admin.participant_full_name,
    role_description: admin.participant_position,
  };
  const hasUnsavedDraft = explicit && ((operation.signature !== undefined && currentSignature !== operation.signature) ||
    Object.entries(draft).some(([field, value]) => value.trim() !== String(persistedDetails[field] ?? '').trim()));
  if (hasUnsavedDraft) {
    operation.confirmedDraft = draft;
    operation.message = 'Вы добавлены в участники. Изменения, внесённые после отправки, не сохранены.';
  } else {
    clearSelfParticipationForm();
    operation.action = 'add-member';
    operation.message = 'Вы добавлены в участники. Назначьте себе оценку в списке участников, когда организация будет готова';
  }
  operation.unconfirmed = false;
  operation.tone = 'success';
  selfParticipationOperation = operation;
  if (appealsFilterOrganizations.delete(organizationId)) {
    managementDrafts.delete(participantSelectionKey(organizationId));
  }
};

const acceptSelfParticipationReadback = (organizationId) => {
  if (!matchesSelfParticipationScope(selfParticipationForm, organizationId)) return;
  const admin = ownAdminOf(organizationById(organizationId));
  const operation = participationFeedback(organizationId) || {
    ...selfParticipationForm, action: 'add-self-participant', busy: false,
  };
  if (operation.busy) {
    operation.observedAdmin = admin?.is_participant === true ? admin : null;
    return;
  }
  if (admin?.is_participant !== true || operation.confirmedDraft) return;
  const draft = selfParticipationDetails(organizationId);
  confirmSelfParticipation(organizationId, operation, admin, draft, selfParticipationSignature(draft));
};

export const addAdminSelfParticipant = async (organizationId, form, { checkOnly = false } = {}) => {
  if (state.currentScreen !== 'admin-organizations' || Number(selectedOrganizationId) !== organizationId || !form) return;
  const { action } = form.dataset;
  const previous = participationFeedback(organizationId);
  if (form !== selfParticipationFormInList(action) || previous?.busy || previous?.confirmedDraft ||
      (checkOnly && (!previous?.unconfirmed || previous.action !== action))) return;
  const identity = currentIdentityKey();
  const epoch = state.identityEpoch;
  const session = getSessionGeneration();
  const fields = new FormData(form);
  const draft = {};
  const details = {};
  for (const name of ['full_name', 'role_description']) {
    const value = fields.get(name);
    if (typeof value !== 'string') continue;
    draft[name] = value;
    if (value.trim()) details[name] = value.trim();
  }
  const email = state.pendingUser.email;
  const explicit = action === 'add-self-participant';
  const currentSignature = explicit ? selfParticipationSignature(draft) : formSignature(form);
  const signature = checkOnly ? previous.signature : currentSignature;
  const command = explicit ? { email, self_participation: true, missing_details: details } : { email, ...details };
  const operation = {
    key: selfParticipationDraftKey(organizationId), session, action, signature, busy: true, unconfirmed: checkOnly,
    message: checkOnly ? 'Проверяем добавление…' : 'Добавляем вас в участники…', tone: 'loading',
  };
  selfParticipationOperation = operation;
  const current = () => selfParticipationOperation === operation &&
    epoch === state.identityEpoch && identity === currentIdentityKey() && session === getSessionGeneration() &&
    Number(selectedOrganizationId) === organizationId;
  const readAdmin = (data) => ownAdminOf(data?.items?.find((org) => Number(org.id) === organizationId));
  const fallback = 'Не удалось добавить себя в участники.';
  captureAdminOrganizationsDraft();
  renderAdminOrganizations();
  let confirmedAdmin;
  try {
    if (!checkOnly) {
      try {
        const saved = await requestOrganizations(
          '/users/admin/organizations/' + organizationId + '/members',
          { method: 'POST', body: JSON.stringify(command) }, fallback, { isCurrent: current },
        );
        const admin = readAdmin(saved);
        if (admin?.is_participant === true) confirmedAdmin = admin;
      } catch (error) {
        if (!error.outcomeUnknown && error.status >= 400 && error.status < 500 && error.status !== 408) throw error;
      }
    }
    if (!current()) return;
    if (!confirmedAdmin && !operation.observedAdmin) {
      try {
        const data = await requestOrganizations('/users/admin/organizations',
          { method: 'GET', headers: {}, cache: 'no-store' }, 'Не удалось проверить добавление.', { isCurrent: current });
        const admin = readAdmin(data);
        if (admin?.is_participant === true) confirmedAdmin = admin;
        operation.message = admin?.is_participant === false
          ? 'Участие пока не подтверждено. Можно проверить ещё раз или повторить добавление.'
          : 'Не удалось подтвердить добавление. Проверьте результат ещё раз.';
      } catch {
        operation.message = 'Не удалось подтвердить добавление. Проверьте результат ещё раз.';
      }
      operation.unconfirmed = !confirmedAdmin;
      operation.tone = 'error';
    }
  } catch (error) {
    operation.message = membershipErrorMessage(error, fallback);
    operation.tone = 'error';
  } finally {
    if (current()) {
      operation.busy = false;
      captureAdminOrganizationsDraft();
      confirmedAdmin ||= operation.observedAdmin;
      if (confirmedAdmin) confirmSelfParticipation(organizationId, operation, confirmedAdmin, draft, currentSignature);
      renderAdminOrganizations();
      const resultForm = selfParticipationFormInList(operation.action);
      if (state.currentScreen === 'admin-organizations' && resultForm) {
        const row = confirmedAdmin && resultForm.closest('[data-organization-id]')
          ?.querySelector('[data-member-user-id="' + Number(identity) + '"] [data-action="open-member-card"]');
        (row || resultForm.querySelector('[data-operation-status]'))?.focus({ preventScroll: true });
      }
    }
  }
};

const isStudentProgram = (program) => program?.program_status === 'published' && program.roles?.length === 1 &&
  program.roles[0].code === 'student' && program.source_refs_json?.participant_context_questionnaire?.artifact_id === 'participant-context-student';

export const addAdminOrganizationMember = async (organizationId, payload) => {
  const ownFeedback = participationFeedback(organizationId);
  if (ownFeedback?.action === 'add-member') {
    if (ownFeedback.busy) return false;
    selfParticipationOperation = null;
  }
  const normalizedEmail = String(payload?.email || '').trim();
  const fullName = String(payload?.full_name || '').trim();
  const roleDescription = String(payload?.role_description || '').trim();
  const student = isStudentProgram(organizationProgramState(organizationId).program);
  if (!normalizedEmail || !fullName || (!student && !roleDescription)) {
    setStatus(student ? 'Укажите email и ФИО участника.' : 'Укажите email, ФИО и должность участника.', 'error');
    return false;
  }
  try {
    const result = await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/members',
      {
        method: 'POST',
        body: JSON.stringify({
          email: normalizedEmail,
          full_name: fullName,
          role_description: roleDescription,
          job_instructions: String(payload?.job_instructions || '').trim() || null,
        }),
      },
      'Не удалось привязать участника.',
      { refreshAfterSupersededWrite: true },
    );
    if (!result) return false;
    const form = operationRoot();
    if (!state.adminOrganizations?.is_superadmin && form?.matches('form[data-action="add-member"]') &&
        Number(form.closest('[data-organization-id]').dataset.organizationId) === organizationId &&
        form.elements.email.value.trim() === normalizedEmail && form.elements.full_name.value.trim() === fullName &&
        (form.elements.role_description?.value.trim() || '') === roleDescription) {
      form.reset();
      managementDrafts.delete(formDraftKey(organizationId, form));
      renderedFormSignatures.set(form, formSignature(form));
    }
    setStatus('Участник привязан к организации.', 'success');
    return true;
  } catch (error) {
    setStatus(membershipErrorMessage(error, 'Не удалось привязать участника.'), 'error');
    return false;
  }
};

export const resetAdminOrganizationMemberPassword = async (organizationId, email) => {
  try {
    await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/members/reset-password?email=' + encodeURIComponent(email),
      { method: 'POST', headers: {} },
      'Не удалось сбросить пароль участника.',
    );
    setStatus('Пароль участника сброшен. При следующем входе пользователь задаст новый пароль.', 'success');
  } catch (error) {
    setStatus(error.message || 'Не удалось сбросить пароль участника.', 'error');
  }
};

export const sendAdminOrganizationMemberInvitation = async (
  organizationId, emailOrEmails, assignmentRef, { readOnly = false } = {},
) => {
  const emails = [...new Set((Array.isArray(emailOrEmails) ? emailOrEmails : [emailOrEmails])
    .map((email) => String(email || '').trim().toLowerCase())
    .filter(Boolean))].sort();
  const assessment = String(assignmentRef || '').trim();
  if (!assessment) {
    setStatus('Сначала выберите оценку в данных организации', 'error');
    offerAssessmentDataNavigation(organizationId, assessment);
    return;
  }
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const viewGeneration = assignmentViewGeneration;
  const currentScreen = state.currentScreen;
  const requestKey = identityKey + ':' + Number(organizationId) + ':' + assessment + ':' + emails.join(',');
  const inFlightKey = identityEpoch + ':' + requestKey;
  if (!emails.length) { setStatus('Выберите участников для приглашения', 'error'); return; }
  if (!identityKey || invitationRequestsInFlight.has(inFlightKey)) return;
  const isCurrent = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
    Number(selectedOrganizationId) === Number(organizationId) && assignmentViewGeneration === viewGeneration &&
    state.currentScreen === currentScreen;
  const existing = pendingInvitationOperations(identityKey).find((item) => item.requestKey === requestKey);
  const overlap = pendingInvitationOperations(identityKey).find(item => item.requestKey !== requestKey &&
    item.organizationId === Number(organizationId) && item.assignmentRef === assessment &&
    item.emails.some(email => emails.includes(email) && !item.results?.some(result => result.email === email && invitationFacts(result).outcome === 'failed')));
  if (overlap) {
    if (isCurrent()) setStatus('Не удалось подтвердить отправку. Проверьте прежнюю попытку для выбранных участников.', 'error');
    return;
  }
  if (readOnly && !existing) return;
  const operationId = existing?.operationId || createOperationId();
  const attemptCreatedAt = existing?.createdAt || new Date().toISOString();
  if (!existing && !savePendingInvitationOperation({ requestKey, operationId, organizationId: Number(organizationId),
    assignmentRef: assessment, emails, createdAt: attemptCreatedAt }, identityKey)) {
    clearPendingInvitationOperation(requestKey, identityKey);
    if (isCurrent()) setStatus('Не удалось подготовить отправку. Приглашения ещё не отправлялись', 'error');
    return;
  }
  const readback = async () => {
    const query = new URLSearchParams({ assignment_ref: assessment });
    emails.forEach((email) => query.append('email', email));
    const response = await fetch('/users/admin/organizations/' + organizationId + '/personal-invitations/operations/' +
      encodeURIComponent(operationId) + '?' + query.toString(), { credentials: 'same-origin' });
    return readApiResponse(response, 'Исход отправки пока неизвестен.');
  };
  let readingPrevious = Boolean(existing);
  let confirmedItems = Array.isArray(existing?.results) ? existing.results.map(safeInvitationItem) : [];
  const exactItems = (result) => {
    const items = exactInvitationItems(result, emails, confirmedItems, operationId);
    const complete = Array.isArray(result?.items) && result.items.length === emails.length &&
      emails.every(email => result.items.filter(item => String(item?.email || '').trim().toLowerCase() === email).length === 1);
    if (!complete) {
      // Preserve attributable facts from a partial receipt, then read this same
      // command. An extra recipient cannot establish any new batch outcome.
      confirmedItems = items;
      savePendingInvitationOperation({ requestKey, operationId, organizationId: Number(organizationId),
        assignmentRef: assessment, emails, createdAt: attemptCreatedAt, results: items }, identityKey);
      throw new Error('INVITATION_RESPONSE_INCOMPLETE');
    }
    return items;
  };
  const showItems = async (items) => {
    confirmedItems = items;
    const unresolved = items.some((item) => ['unknown', 'pending'].includes(invitationFacts(item).outcome));
    if (unresolved) savePendingInvitationOperation({ requestKey, operationId, organizationId: Number(organizationId),
      assignmentRef: assessment, emails, createdAt: attemptCreatedAt, results: items }, identityKey);
    if (!unresolved) clearPendingInvitationOperation(requestKey, identityKey);
    if (!isCurrent()) return;
    items.forEach(item => {
      const key = invitationResultKey(organizationId, assessment, item.email);
      const current = invitationResults.get(key);
      const created = item.created_at || attemptCreatedAt;
      if (current?.operation_id !== operationId && (Number(current?.invitation_id) > Number(item.invitation_id || 0) ||
          (current?.created_at && new Date(current.created_at) > new Date(created)))) return;
      invitationResults.set(key, { ...item, operation_id: operationId, created_at: created });
    });
    const outcome = (items.some(item => item.status === 'uncertain' && !item.invitation_id) ? 'Не удалось подтвердить исход для всех выбранных участников. ' : '') + invitationOutcomeText(organizationId, items);
    try {
      await loadAdminOrganizations({ isCurrent });
      if (isCurrent()) setStatus(outcome, unresolved || items.some((item) => item.status === 'error')
        ? 'error' : items.some((item) => item.status === 'queued') ? 'muted' : 'success');
    } catch (_refreshError) {
      if (isCurrent()) renderAdminOrganizations();
      if (isCurrent()) setStatus(outcome + (items.some(item => invitationFacts(item).outcome === 'accepted')
        ? ' Письмо принято сервисом. Список участников пока не обновлён.' : ' Не удалось обновить список; показанные данные могут быть устаревшими.'),
        unresolved ? 'error' : 'muted');
    }
  };
  try {
    invitationRequestsInFlight.add(inFlightKey);
    if (isCurrent() && !existing) {
      emails.forEach(email => invitationResults.set(invitationResultKey(organizationId, assessment, email),
        { email, status: 'in_flight', operation_id: operationId }));
      renderAdminOrganizations();
      setStatus('Отправляем приглашение', 'loading');
    }
    if (existing) {
      try {
        const items = exactItems(await readback());
        if (!items) throw new Error('INVITATION_READBACK_INCOMPLETE');
        await showItems(items);
        return;
      } catch (error) {
        if (error?.status !== 404) throw error;
        if (readOnly) {
          if (isCurrent()) setStatus('Результат этой попытки пока не найден', 'error');
          return;
        }
        // A repeated send reuses the same identity when no receipt exists yet.
      }
    }
    if (!isCurrent()) return;
    readingPrevious = false;
    const response = await fetch('/users/admin/organizations/' + organizationId + '/personal-invitations', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': operationId },
      body: JSON.stringify({ emails, assignment_ref: assessment, operation_id: operationId }),
    });
    const items = exactItems(await readApiResponse(response, 'Не удалось отправить приглашение.'));
    if (!items) throw new Error('INVITATION_RESPONSE_INCOMPLETE');
    await showItems(items);
  } catch (error) {
    const unknown = readingPrevious || error?.name === 'RequestDeadlineError' || error instanceof TypeError ||
      (error?.status >= 500 && error?.code !== 'EMAIL_PROVIDER_NOT_CONFIGURED') || !error?.status ||
      ['Failed to fetch', 'INVITATION_RESPONSE_INCOMPLETE',
        'INVITATION_READBACK_INCOMPLETE'].includes(error?.message);
    if (unknown) {
      try {
        const items = exactItems(await readback());
        if (!items) throw new Error('INVITATION_READBACK_INCOMPLETE');
        await showItems(items);
      } catch (_readbackError) {
        if (isCurrent()) {
          const items = emails.map(email => confirmedItems.find(item => item.email === email) ||
            { email, status: 'uncertain', operation_id: operationId,
              reason_code: _readbackError?.status === 404 ? 'operation_not_found' : 'delivery_unknown' });
          items.forEach(item => invitationResults.set(invitationResultKey(organizationId, assessment, item.email), item));
          renderAdminOrganizations();
          const message = error?.message === 'INVITATION_RESPONSE_INCOMPLETE'
            ? 'Сервер вернул неполный или противоречивый результат приглашения. Исход отправки пока неизвестен. Проверьте состояние операции перед повтором.'
            : 'Исход отправки пока неизвестен. Проверьте ту же операцию перед новой отправкой.';
          setStatus(message + ' ' + invitationOutcomeText(organizationId, items), 'error');
        }
      }
    } else {
      clearPendingInvitationOperation(requestKey, identityKey);
      if (isCurrent()) {
        const reason_code = error?.code === 'EMAIL_PROVIDER_NOT_CONFIGURED' ? 'mail_not_configured' :
          error?.code === 'INVITATION_OPERATION_MISMATCH' ? 'operation_mismatch' :
          error?.status === 401 ? 'session_expired' : error?.status === 403 ? 'permission_denied' :
          [400, 422].includes(error?.status) ? 'invalid_request' : 'failed_unclassified';
        const items = emails.map(email => ({ email, status: 'error', reason_code }));
        items.forEach(item => invitationResults.set(invitationResultKey(organizationId, assessment, item.email), item));
        renderAdminOrganizations();
        setStatus(invitationSummary(items), 'error');
      }
    }
  } finally {
    invitationRequestsInFlight.delete(inFlightKey);
    if (isCurrent()) renderAdminOrganizations();
  }
};

export const recoverAdminOrganizationInvitation = async (requestKey, options) => {
  const operation = pendingInvitationOperations().find((item) => item.requestKey === requestKey);
  if (!operation || Number(selectedOrganizationId) !== operation.organizationId) return;
  await sendAdminOrganizationMemberInvitation(operation.organizationId, operation.emails, operation.assignmentRef, options);
};

export const assignAdminOrganizationAssessment = async (organizationId, userIds, assignmentRef, roleProfileVersionId = null) => {
  const selected = [...new Set((userIds || []).map(Number).filter(Boolean))];
  const assessment = String(assignmentRef || '').trim();
  if (!requireOrganizationProgramScope(organizationId, assessment)) return false;
  if (!selected.length) {
    setStatus('Выберите хотя бы одного участника.', 'error');
    return false;
  }
  if (!assessment) {
    setStatus('Сначала выберите оценку в разделе «Данные организации».', 'error');
    offerAssessmentDataNavigation(organizationId, assessment);
    return false;
  }
  const requestKey = assessmentKey(organizationId, assessment);
  const programId = Number(organizationById(organizationId)?.assessment_program?.program_definition_id || 0);
  const operationKey = requestKey + ':' + selected.slice().sort((left, right) => left - right).join(',') +
    ':role:' + String(Number(roleProfileVersionId) || 'auto') + ':program:' + String(programId);
  const operationId = assignmentOperationIds.get(operationKey) || createOperationId();
  assignmentOperationIds.set(operationKey, operationId);
  if (assignmentSourceRequests.has(requestKey)) return false;
  const requestToken = Symbol('assignment');
  assignmentSourceRequests.set(requestKey, requestToken);
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const screen = state.currentScreen;
  const selectedOrganization = Number(selectedOrganizationId);
  const viewGeneration = assignmentViewGeneration;
  const sameView = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
    state.currentScreen === screen && Number(selectedOrganizationId) === selectedOrganization &&
    selectedOrganization === Number(organizationId) && assignmentViewGeneration === viewGeneration &&
    assignmentSourceRequests.get(requestKey) === requestToken;
  const isCurrent = () => sameView() &&
    String(getSelectedAdminOrganizationAssessment(organizationId) || '').trim() === assessment &&
    Number(organizationById(organizationId)?.assessment_program?.program_definition_id || 0) === programId;
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/assessment-assignments', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_ids: selected, assignment_ref: assessment, operation_id: operationId,
        ...(programId ? { program_definition_id: programId } : {}),
        ...(roleProfileVersionId ? { role_profile_version_id: Number(roleProfileVersionId) } : {}) }),
    });
    const result = await readApiResponse(response, 'Не удалось назначить оценку.');
    if (!isCurrent()) return false;
    const items = Array.isArray(result.items) ? result.items : [];
    const requestedIds = new Set(selected);
    const returnedIds = items.map((item) => Number(item.user_id));
    const uniqueReturnedIds = new Set(returnedIds);
    const responseMatchesRequest = items.length === selected.length &&
      uniqueReturnedIds.size === selected.length &&
      returnedIds.every((userId) => requestedIds.has(userId)) &&
      items.every((item) => ['assigned', 'already_assigned', 'not_assigned'].includes(item.status));
    if (!responseMatchesRequest) {
      setStatus('Сервер вернул неполный или противоречивый результат назначения. Обновите список перед безопасным повтором.', 'error');
      return false;
    }
    const failed = items.filter((item) => item.status === 'not_assigned');
    assignmentOperationIds.delete(operationKey);
    const outcome = items.map((item) => participantLabel(organizationId, item) + ': ' + ({ assigned: 'оценка назначена',
        already_assigned: 'эта оценка уже назначена', not_assigned: 'не назначена' })[item.status] +
        (item.error ? ' — ' + item.error : '')).join('. ') + '.';
    try {
      await loadAdminOrganizations({ isCurrent });
      if (!isCurrent()) return false;
      setStatus(outcome, failed.length ? 'error' : 'success');
    } catch (_refreshError) {
      if (!isCurrent()) return false;
      setStatus(outcome + ' Не удалось обновить список; показанные данные могут быть устаревшими. Используйте «Обновить».',
        failed.length ? 'error' : 'success');
    }
    return failed.length === 0;
  } catch (error) {
    if (!isCurrent()) return false;
    if (error.code === 'PROGRAM_SOURCE_SELECTION_STALE' || isRetiredSpecialistError(error)) {
      try {
        await loadAdminOrganizations({ isCurrent: sameView });
      } catch {
        if (sameView()) setStatus('Программа изменилась. Не удалось обновить список. Обновите карточку перед назначением.', 'error');
        return false;
      }
      if (sameView()) setStatus('Программа изменилась. Проверьте версию и подтвердите назначение ещё раз.', 'error');
      return false;
    }
    if (['ASSIGNMENT_OPERATION_RETIRED', 'ASSIGNMENT_OPERATION_SCOPE_MISMATCH'].includes(error.code)) {
      setStatus(error.message, 'error');
      return false;
    }
    const isUnknown = error?.name === 'RequestDeadlineError' || error instanceof TypeError || error?.message === 'Failed to fetch';
    if (isUnknown) {
      try {
        const query = new URLSearchParams({ assignment_ref: assessment, user_ids: selected.join(','),
          ...(programId ? { program_definition_id: String(programId) } : {}),
          ...(roleProfileVersionId ? { role_profile_version_id: String(roleProfileVersionId) } : {}) });
        const readbackUrl = '/users/admin/organizations/' + organizationId + '/assessment-assignments/operations/' +
          encodeURIComponent(operationId) + '?' + query.toString();
        for (let attempt = 0; attempt < 4; attempt += 1) {
          if (!isCurrent()) return false;
          let response;
          try {
            response = await fetch(readbackUrl, { credentials: 'same-origin' });
          } catch (readError) {
            if (!(readError instanceof TypeError) || attempt === 3) throw readError;
          }
          if (response && response.status !== 404) {
            const result = await readApiResponse(response, 'Итог назначения пока неизвестен.');
            if (!isCurrent()) return false;
            const items = Array.isArray(result.items) ? result.items : [];
            if (exactBatch(items, selected, (item) => Number(item?.user_id ?? item), ['assigned', 'already_assigned', 'not_assigned']) &&
              items.every((item) => item.status !== 'not_assigned')) {
              assignmentOperationIds.delete(operationKey);
              setStatus(items.map((item) => participantLabel(organizationId, item) +
                ': назначение подтверждено точным чтением операции').join('. ') + '.', 'success');
              return true;
            }
            break;
          }
          if (attempt < 3) await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)));
        }
        setStatus('Итог назначения пока неизвестен. Обновите список и повторите проверку; новая операция не создаётся.', 'error');
      } catch (_readbackError) {
        if (!isCurrent()) return false;
        setStatus('Итог назначения пока неизвестен. Обновите список и повторите проверку; новая операция не создаётся.', 'error');
      }
    } else {
      const messages = {
        ASSIGNMENT_QUESTIONNAIRE_NOT_CONFIRMED: 'Проверьте и подтвердите сведения перед назначением.',
        PROGRAM_ROLE_SELECTION_REQUIRED: 'Выберите роль в оценке.',
        PROGRAM_ROLE_NOT_AVAILABLE: 'Выберите доступную роль в оценке.',
        PROGRAM_NOT_CONNECTED: 'Оценка пока недоступна для назначения. Обратитесь к суперадминистратору.',
        PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS: 'Эта программа сейчас недоступна для новых назначений. Обратитесь к суперадминистратору.',
        PROGRAM_ASSIGNMENT_REF_MISMATCH: 'Не удалось сопоставить сведения с доступной оценкой. Обновите данные.',
        PROGRAM_CONFIGURATION_NOT_AVAILABLE: 'Настройка оценки не завершена. Обратитесь к суперадминистратору.',
        ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN: 'У участника есть действующее назначение другой версии программы.',
        ASSIGNMENT_OPERATION_IDEMPOTENCY_CONFLICT: 'Операция уже относится к другому набору участников. Обновите список перед новой попыткой.',
      };
      const code = Object.keys(messages).find((item) => String(error?.message || '').includes(item));
      setStatus(code ? messages[code] : (error.message || 'Не удалось назначить оценку.'), 'error');
      offerAssessmentDataNavigation(organizationId, assessment);
    }
    return false;
  } finally {
    if (assignmentSourceRequests.get(requestKey) === requestToken) assignmentSourceRequests.delete(requestKey);
  }
};

export const cancelAdminOrganizationAssessment = async (
  organizationId, assignmentId, assessmentRefOverride = '', programDefinitionId = connectedProgramId(organizationId),
) => {
  if (connectedProgramId(organizationId) !== programDefinitionId) return false;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const viewGeneration = assignmentViewGeneration;
  const selectedOrganization = Number(selectedOrganizationId);
  const assessmentRef = String(assessmentRefOverride || getSelectedAdminOrganizationAssessment(organizationId) || '').trim();
  const key = identityKey + ':' + Number(organizationId) + ':' + Number(assignmentId);
  const operationId = cancellationOperationIds.get(key) || createOperationId();
  cancellationOperationIds.set(key, operationId);
  if (cancellationRequestsInFlight.has(key)) return false;
  cancellationRequestsInFlight.add(key);
  setStatus('Выполняем действие…', 'loading');
  const contextIsCurrent = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
    state.currentScreen === 'admin-organizations' && assignmentViewGeneration === viewGeneration &&
    Number(selectedOrganizationId) === selectedOrganization && selectedOrganization === Number(organizationId) &&
    String(getSelectedAdminOrganizationAssessment(organizationId) || '').trim() === assessmentRef &&
    connectedProgramId(organizationId) === programDefinitionId;
  const restoreButton = () => {
    if (!contextIsCurrent()) return;
    const button = adminOrganizationsList.querySelector(
      '[data-organization-id="' + Number(organizationId) + '"] ' +
      '[data-action="cancel-member-assignment"][data-assignment-id="' + Number(assignmentId) + '"]',
    );
    if (button) button.disabled = false;
  };
  const refreshExactAssignment = async () => {
    const data = await requestOrganizations(
      '/users/admin/organizations',
      { method: 'GET', headers: {} },
      'Не удалось проверить состояние назначения.', { isCurrent: contextIsCurrent },
    );
    if (!data || !contextIsCurrent()) return undefined;
    const organization = (data.items || []).find((item) => Number(item.id) === Number(organizationId));
    if (!organization) return null;
    if (Number(organization.assessment_program?.program_definition_id || 0) !== programDefinitionId) return null;
    const stages = (organization.members || [])
      .map((member) => assessmentStageForProgram(member, assessmentRef, organization.assessment_program)).filter(Boolean);
    return stages.find((stage) => Number(stage.assignment_id) === Number(assignmentId)) || null;
  };
  try {
    const response = await fetch(
      '/users/admin/organizations/' + Number(organizationId) + '/assessment-assignments/' + Number(assignmentId) + '/cancel',
      {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ operation_id: operationId }),
      },
    );
    const command = await readApiResponse(response, 'Не удалось отменить назначение оценки.');
    if (Number(command?.assignment_id || assignmentId) !== Number(assignmentId)) {
      throw new Error('Сервер вернул результат для другого назначения.');
    }
    if (!contextIsCurrent()) return false;
    try {
      const readback = await refreshExactAssignment();
      if (!contextIsCurrent()) return false;
      if (readback?.code === 'cancelled') {
        cancellationOperationIds.delete(key);
        setStatus('Назначение оценки отменено. Участник и его история сохранены.', 'success');
      } else {
        markOrganizationsReadStale('Команда отмены подтверждена, но точное состояние назначения не подтверждено чтением.');
        setStatus('Отмена подтверждена сервером, но список может быть устаревшим. Обновите состояние перед следующим действием.', 'muted');
      }
    } catch (error) {
      if (!contextIsCurrent()) return false;
      markOrganizationsReadStale(error.message || 'Не удалось обновить список после отмены.');
      setStatus('Назначение отменено, но обновить список не удалось. Последние показанные данные устарели.', 'muted');
    }
    return true;
  } catch (error) {
    if (!contextIsCurrent()) return false;
    if (['ASSIGNMENT_CANCEL_OPERATION_RETIRED', 'ASSIGNMENT_CANCEL_IDEMPOTENCY_CONFLICT'].includes(error.code)) {
      setStatus(error.message, 'error');
      return false;
    }
    if (Number(error?.status) === 409) {
      let refreshed = false;
      try {
        refreshed = await refreshExactAssignment() !== undefined;
      } catch (refreshError) {
        if (contextIsCurrent()) markOrganizationsReadStale(refreshError.message || 'Не удалось обновить назначение после конфликта.');
      }
      if (contextIsCurrent()) setStatus(refreshed
        ? 'Назначение уже изменилось и больше не может быть отменено. Показано актуальное состояние.'
        : 'Сервер отклонил отмену. Проверьте состояние назначения перед повтором.', 'error');
    } else if (error?.name === 'RequestDeadlineError' || error instanceof TypeError) {
      try {
        const readback = await refreshExactAssignment();
        if (!contextIsCurrent()) return false;
        if (readback?.code === 'cancelled') {
          cancellationOperationIds.delete(key);
          setStatus('Отмена подтверждена чтением после потери ответа команды.', 'success');
          return true;
        }
        markOrganizationsReadStale('Ответ команды потерян, а чтение не подтвердило её итог.');
        setStatus('Итог отмены пока неизвестен. Не создавайте новую отмену; обновите состояние или повторите с тем же ключом.', 'error');
      } catch (refreshError) {
        if (contextIsCurrent()) {
          markOrganizationsReadStale(refreshError.message || 'Не удалось выяснить итог отмены.');
          setStatus('Итог отмены неизвестен. Повтор использует тот же operation_id.', 'error');
        }
      }
    } else {
      setStatus(error.message || 'Не удалось отменить назначение оценки.', 'error');
    }
    return false;
  } finally {
    cancellationRequestsInFlight.delete(key);
    restoreButton();
  }
};

const offerAssessmentDataNavigation = (organizationId, assessmentRef) => {
  const target = operationRoot()?.querySelector('[data-operation-status]') || adminOrganizationsStatus;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'text-button';
  button.textContent = assessmentRef ? 'Открыть данные выбранной оценки' : 'Выбрать программу и подготовить сведения';
  button.onclick = () => {
    if (assessmentRef) selectedAssessmentRefs.set(organizationKey(organizationId), assessmentRef);
    selectAdminOrganizationView(organizationId, 'organization-data');
  };
  target?.append(button);
};

export const revokeAdminOrganizationMemberInvitation = async (organizationId, invitationId) => {
  setStatus('Выполняем действие…', 'loading');
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/personal-invitations/' + invitationId, {
      method: 'DELETE',
      credentials: 'same-origin',
    });
    await readApiResponse(response, 'Не удалось отозвать приглашение.');
    await loadAdminOrganizations();
    setStatus('Приглашение отозвано.', 'success');
  } catch (error) {
    const message = invitationRevokeErrorMessage(error);
    try {
      await loadAdminOrganizations();
    } catch (_refreshError) {
      // Preserve the command result even when the follow-up read is unavailable.
    }
    setStatus(message, 'error');
  }
};



const renderOrganizationBatchProgress = (organizationId) => {
  const batch = state.adminOrganizationPreparationBatches?.[organizationId];
  if (!batch || batch.status !== 'in_progress') {
    return '';
  }
  const current = batch.current_participant;
  const currentLabel = current
    ? (current.full_name || current.email) +
      (current.progress_title ? ' · ' + current.progress_title : '') +
      (current.progress_message ? ' · ' + current.progress_message : '')
    : 'Ожидание запуска';
  const percent = batch.total_participants
    ? Math.round((Number(batch.processed_participants || 0) / Number(batch.total_participants)) * 100)
    : 100;
  return (
    '<div class="admin-organization-batch-progress">' +
    '<div class="admin-organization-batch-progress-head"><strong>Массовая подготовка кейсов</strong><span>' +
    Number(batch.processed_participants || 0) +
    ' из ' +
    Number(batch.total_participants || 0) +
    '</span></div>' +
    '<div class="admin-organization-batch-progress-track"><span style="width:' +
    percent +
    '%"></span></div>' +
    '<p>' +
    escapeHtml(currentLabel) +
    '</p><small>Осталось: ' +
    Number(batch.remaining_participants || 0) +
    ' · Готово: ' +
    Number(batch.completed_participants || 0) +
    ' · Ошибки: ' +
    Number(batch.failed_participants || 0) +
    ' · Пропущено: ' +
    Number(batch.skipped_participants || 0) +
    '</small></div>'
  );
};

export const importAdminOrganizationMembers = async (organizationId, source, form) => {
  const picker = form?.querySelector('[data-choose-member-file]');
  const status = form?.querySelector('[data-member-import-status]');
  const submit = form?.querySelector('button[type="submit"]');
  if (form && (!form.isConnected || submit.disabled)) return null;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const sameIdentity = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey;
  const report = (message, tone) => {
    if (!sameIdentity()) return;
    if (!picker) {
      setStatus(message, tone);
      return;
    }
    if (!form.isConnected) return;
    status.textContent = message;
    status.dataset.tone = tone;
    status.classList.remove('hidden');
    if (tone !== 'loading' && form.closest('details').open && !form.closest('[data-admin-view]').classList.contains('hidden') &&
        (document.activeElement === document.body || form.contains(document.activeElement))) {
      status.focus();
    }
  };

  if (picker) {
    picker.disabled = submit.disabled = true;
    report('Загружаем список…', 'loading');
  }
  try {
    let text;
    try {
      text = (typeof source === 'string' ? source : await source.text()).trim();
    } catch {
      report('Не удалось прочитать файл. Выберите CSV-файл повторно.', 'error');
      return null;
    }
    if (!sameIdentity() || (form && !form.isConnected)) return null;
    if (!text) {
      report(picker ? 'CSV-файл пуст. Заполните шаблон и выберите файл снова.' : 'Выберите CSV-файл с участниками.', 'error');
      return null;
    }
    const result = await requestOrganizations(
      '/users/admin/organizations/' + organizationId + '/members/import',
      { method: 'POST', body: JSON.stringify({ csv_text: text }) },
      'Не удалось импортировать участников.',
      { refreshAfterSupersededWrite: Boolean(picker) },
    );
    if (!result || !sameIdentity()) return null;
    const imported = Number(result.imported_count || 0);
    const skipped = Number(result.skipped_count || 0);
    if (picker && !imported && !skipped) {
      report('В CSV-файле нет строк участников. Заполните шаблон и выберите файл снова.', 'error');
      return result;
    }
    if (picker && !skipped) {
      form.reset();
      form.querySelector('[data-member-file-name]').textContent = '';
    }
    const errors = Array.isArray(result.errors) ? result.errors.slice(0, 3) : [];
    report('Импортировано: ' + imported + '. Пропущено: ' + skipped + '.' +
      (errors.length ? ' ' + errors.join('. ') : ''), skipped ? 'error' : 'success');
    return result;
  } catch (error) {
    report(membershipErrorMessage(error, 'Не удалось импортировать участников.'), 'error');
    return null;
  } finally {
    if (picker) {
      picker.disabled = false;
      submit.disabled = !form.elements.csv.files?.length;
    }
  }
};

export const previewAdminOrganizationQuestionnaire = async (organizationId, payload) => {
  if (state.adminOrganizations?.is_superadmin) return false;
  if (!requireOrganizationProgramScope(organizationId, payload?.assignment_ref) ||
      questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied) return false;
  const earlyData = payload.channel === 'product_form';
  const action = earlyData ? 'preview-early-data' : 'preview-questionnaire';
  const submittedRef = String(payload.assignment_ref).trim();
  const scopeKey = assessmentKey(organizationId, submittedRef);
  const viewGeneration = assignmentViewGeneration;
  let attempt;
  if (earlyData) {
    if (confirmationNeedsReadback(questionnaireConfirmOutcomes.get(scopeKey)) ||
        questionnaireConfirmRequestsInFlight.has(scopeKey)) return;
    const previous = earlyDataPreviewAttempts.get(scopeKey);
    if (previous?.inFlight) return;
    const answers = JSON.stringify(payload.answers);
    attempt = { answers, idempotencyKey: previous?.answers === answers ? previous.idempotencyKey : createOperationId(), inFlight: true };
    earlyDataPreviewAttempts.set(scopeKey, attempt);
    updateOrganizationDataForm(organizationDataForm(organizationId));
    setOrganizationDataStatus(organizationId, submittedRef, '', 'muted');
  }
  const submittedForm = adminOrganizationsList.querySelector(
    '[data-organization-id="' + Number(organizationId) + '"] form[data-action="' + action + '"]',
  );
  const submittedSignature = questionnaireInputSignature(organizationId, action);
  captureAdminOrganizationsDraft();
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const requestGeneration = (questionnairePreviewRequestGenerations.get(scopeKey) || 0) + 1;
  questionnairePreviewRequestGenerations.set(scopeKey, requestGeneration);
  const isCurrent = () => state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
    questionnairePreviewRequestGenerations.get(scopeKey) === requestGeneration;
  let storageKey;
  try {
    if (attempt) {
      storageKey = await previewOperationStorageKey(scopeKey, payload);
      if (!isCurrent() || questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied ||
          !requireOrganizationProgramScope(organizationId, submittedRef)) return;
      const storedKey = storageKey && readSessionOperation(storageKey);
      attempt.idempotencyKey = storedKey || attempt.idempotencyKey;
      writeSessionOperation(storageKey, attempt.idempotencyKey);
      payload = { ...payload, idempotency_key: attempt.idempotencyKey };
    }
    const response = await fetch('/users/admin/organizations/' + organizationId + '/questionnaire/preview', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const preview = await readApiResponse(response, 'Не удалось распознать анкету.');
    if (!isCurrent() || questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied) return;
    if (!(Number(preview?.id) > 0) || preview.assignment_ref !== submittedRef) {
      throw new Error('Не удалось проверить ответ сервера по этой редакции.');
    }
    if (attempt && earlyDataPreviewAttempts.get(scopeKey) === attempt) {
      earlyDataPreviewAttempts.delete(scopeKey);
      writeSessionOperation(storageKey, null);
    }
    const connection = organizationProgramState(organizationId);
    if (connection.status !== 'confirmed' || connection.assessmentRef !== submittedRef) return;
    const currentForm = adminOrganizationsList.querySelector(
      '[data-organization-id="' + Number(organizationId) + '"] form[data-action="' + action + '"]',
    );
    const draftKey = organizationKey(organizationId) + ':' + action + ':' + String(payload?.assignment_ref || '').trim();
    const inputChanged = questionnaireInputSignature(organizationId, action) !== submittedSignature;
    if (currentForm && inputChanged) captureFormDraft(organizationId, currentForm);
    else if (!managementDrafts.has(draftKey) && submittedForm) captureFormDraft(organizationId, submittedForm);
    questionnairePreviews.set(scopeKey, preview);
    if (payload?.channel === 'csv') organizationViews.set(Number(organizationId), 'organization-data');
    if (inputChanged) staleQuestionnairePreviews.add(scopeKey);
    else staleQuestionnairePreviews.delete(scopeKey);
    renderAdminOrganizations();
    const ready = preview.status === 'ready_for_confirmation';
    if (earlyData) {
      const proposedName = preview.participant_preview?.organization_name || payload.answers.C01?.name;
      const expectedName = preview.expected_organization_name ?? organizationById(organizationId)?.name;
      const renamesOrganization = proposedName && proposedName !== expectedName;
      if (ready && !inputChanged && !renamesOrganization && viewGeneration === assignmentViewGeneration &&
          organizationDataIsVisible(organizationId, submittedRef)) {
        await confirmAdminOrganizationQuestionnaire(organizationId, Number(preview.id), submittedRef);
      } else if (ready && !inputChanged && organizationDataIsVisible(organizationId, submittedRef)) {
        organizationDataForm(organizationId)?.querySelector('[data-action="confirm-questionnaire"]')?.focus();
      }
      return;
    }
    setStatus(inputChanged ? 'Данные изменились во время предпросмотра. Обновите предпросмотр перед подтверждением.' :
      ready ? 'Анкета загружена. Проверьте сведения, изменения и источник перед подтверждением.' :
        'Черновик сохранён. Исправьте перечисленные ошибки или заполните обязательные поля.',
    !inputChanged && ready ? 'success' : 'error');
  } catch (error) {
    if (!isCurrent()) return;
    if (attempt && error?.status && error.status < 500) {
      earlyDataPreviewAttempts.delete(scopeKey);
      writeSessionOperation(storageKey, null);
    }
    const message = error instanceof TypeError || error?.name === 'RequestDeadlineError'
      ? 'Не удалось получить ответ. Повторите проверку сведений.'
      : questionnaireErrorMessage(error, 'Не удалось проверить сведения.');
    if (earlyData) setOrganizationDataStatus(organizationId, submittedRef, message, 'error');
    else if (getSelectedAdminOrganizationAssessment(organizationId) === submittedRef) setStatus(message, 'error');
  } finally {
    if (attempt && earlyDataPreviewAttempts.get(scopeKey) === attempt) attempt.inFlight = false;
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey) {
      updateOrganizationDataForm(organizationDataForm(organizationId));
    }
  }
};

export const confirmAdminOrganizationQuestionnaire = async (organizationId, revisionId, assessmentRef) => {
  if (state.adminOrganizations?.is_superadmin) return;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const card = adminOrganizationsList.querySelector('[data-organization-id="' + Number(organizationId) + '"]');
  const confirmButton = card?.querySelector('[data-action="confirm-questionnaire"][data-value="' + Number(revisionId) + '"]');
  const submittedRef = assessmentRef || confirmButton?.closest('.admin-questionnaire-preview')?.dataset.assessmentRef || '';
  if (!requireOrganizationProgramScope(organizationId, submittedRef) ||
      questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied) return false;
  const preview = questionnairePreviews.get(assessmentKey(organizationId, submittedRef));
  if (Number(preview?.id) !== Number(revisionId) || preview?.status !== 'ready_for_confirmation' ||
      staleQuestionnairePreviews.has(assessmentKey(organizationId, submittedRef))) {
    setStatus('Обновите предпросмотр перед подтверждением сведений.', 'error');
    return false;
  }
  const submittedForms = new Map([...card?.querySelectorAll(
    'form[data-action="preview-early-data"], form[data-action="preview-questionnaire"]',
  ) || []].map((form) => [String(form.dataset.action), { form, signature: formSignature(form) }]));
  captureAdminOrganizationsDraft();
  const requestKey = assessmentKey(organizationId, submittedRef);
  const priorOutcome = questionnaireConfirmOutcomes.get(requestKey);
  if (questionnaireConfirmRequestsInFlight.has(requestKey) || confirmationNeedsReadback(priorOutcome)) return;
  questionnaireConfirmRequestsInFlight.add(requestKey);
  updateOrganizationDataForm(organizationDataForm(organizationId));
  if (confirmButton) {
    confirmButton.disabled = true;
    confirmButton.textContent = 'Подтверждаем…';
  }
  const requestGeneration = (questionnaireConfirmRequestGenerations.get(requestKey) || 0) + 1;
  questionnaireConfirmRequestGenerations.set(requestKey, requestGeneration);
  const storageKey = confirmationStorageKey(requestKey);
  writeSessionOperation(storageKey, revisionId);
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/questionnaire/' + revisionId + '/confirm', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const confirmed = await readApiResponse(response, 'Не удалось подтвердить анкету.');
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return;
    const confirmedRef = String(confirmed?.assignment_ref || '').trim();
    const confirmedKey = assessmentKey(organizationId, confirmedRef);
    if (questionnaireConfirmRequestGenerations.get(requestKey) !== requestGeneration) return;
    if (Number(confirmed?.id) !== Number(revisionId) || confirmed.status !== 'confirmed' || confirmedRef !== submittedRef) {
      throw new Error('Не удалось проверить ответ подтверждения.');
    }
    writeSessionOperation(storageKey, null);
    const changedActions = new Set();
    const currentCard = adminOrganizationsList.querySelector(
      '[data-organization-id="' + Number(organizationId) + '"]',
    );
    submittedForms.forEach(({ signature }, action) => {
      const form = currentCard?.querySelector('form[data-action="' + action + '"]');
      if (!form || formSignature(form) === signature) return;
      changedActions.add(action);
      captureFormDraft(organizationId, form);
    });
    const revisionsKey = organizationKey(organizationId);
    const revisions = questionnaireRevisions.get(revisionsKey) || [];
    const cachedRevision = revisions.find((item) => String(item.assignment_ref || '').trim() === confirmedRef);
    const currentRevision = cachedRevision;
    if (currentRevision && isQuestionnaireRevisionNewer(currentRevision, confirmed)) {
      questionnaireRevisions.set(revisionsKey, [mergeQuestionnaireRevision(confirmed, currentRevision),
        ...revisions.filter((item) => String(item.assignment_ref || '').trim() !== confirmedRef)]);
      renderAdminOrganizations();
      setOrganizationDataStatus(organizationId, submittedRef,
        'Сведения сохранены. Показана более новая серверная редакция.', 'muted');
      return;
    }
    questionnaireRevisions.set(revisionsKey,
      [mergeQuestionnaireRevision(confirmed, cachedRevision),
        ...revisions.filter((item) => String(item.assignment_ref || '').trim() !== confirmedRef)]);
    reflectConfirmedOrganizationName(organizationId, confirmed);
    const currentPreview = questionnairePreviews.get(confirmedKey);
    if (!currentPreview || Number(currentPreview.id) === Number(revisionId)) {
      questionnairePreviews.delete(confirmedKey);
      staleQuestionnairePreviews.delete(confirmedKey);
    }
    for (const action of ['preview-early-data', 'preview-questionnaire']) {
      if (!changedActions.has(action) && (!currentPreview || Number(currentPreview.id) === Number(revisionId))) {
        managementDrafts.delete(organizationKey(organizationId) + ':' + action + ':' + confirmedRef);
      }
    }
    const outcome = { status: 'confirmed', revisionId, assignmentRef: submittedRef };
    questionnaireConfirmOutcomes.set(requestKey, outcome);
    questionnaireConfirmRequestsInFlight.delete(requestKey);
    renderAdminOrganizations();
    setOrganizationDataStatus(organizationId, submittedRef, '', 'muted');
    focusOrganizationDataAction(organizationId, submittedRef);
    void refreshConfirmedReadiness(organizationId, outcome, { identityEpoch, identityKey, requestKey, requestGeneration });
  } catch (error) {
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return;
    if (questionnaireConfirmRequestGenerations.get(requestKey) !== requestGeneration) return;
    const status = !error?.status || error.status >= 500 ? 'unknown' :
      error.status === 409 ? 'conflict' : 'rejected';
    if (status !== 'unknown') writeSessionOperation(storageKey, null);
    const message = status === 'unknown'
      ? 'Ответ сервера не получен. Проверьте, сохранилась ли эта редакция.'
      : questionnaireErrorMessage(error, 'Не удалось подтвердить сведения.');
    questionnaireConfirmOutcomes.set(requestKey, { status, revisionId, assignmentRef: submittedRef, message });
    captureAdminOrganizationsDraft();
    renderAdminOrganizations();
  } finally {
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
      questionnaireConfirmRequestGenerations.get(requestKey) === requestGeneration) {
      questionnaireConfirmRequestsInFlight.delete(requestKey);
      const currentButton = adminOrganizationsList.querySelector(
        '[data-organization-id="' + Number(organizationId) + '"] [data-action="confirm-questionnaire"][data-value="' + Number(revisionId) + '"]',
      );
      if (currentButton) {
        currentButton.textContent = 'Подтвердить сведения';
      }
      updateOrganizationDataForm(organizationDataForm(organizationId));
      focusOrganizationDataAction(organizationId, submittedRef);
    }
  }
};

const refreshConfirmedReadiness = async (organizationId, outcome, context) => {
  const isCurrent = () => state.identityEpoch === context.identityEpoch && currentIdentityKey() === context.identityKey &&
    questionnaireConfirmRequestGenerations.get(context.requestKey) === context.requestGeneration;
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/questionnaire', { credentials: 'same-origin' });
    const result = await readApiResponse(response, 'Не удалось обновить готовность.');
    if (!isCurrent()) return;
    if (!Array.isArray(result.items)) throw new Error('Не удалось обновить готовность.');
    const refreshed = result.items.find((item) => item.assignment_ref === outcome.assignmentRef);
    if (Number(refreshed?.effective_confirmed?.id || 0) < Number(outcome.revisionId) || !refreshed?.readiness) {
      throw new Error('Готовность подтверждённой редакции ещё недоступна.');
    }
    const key = organizationKey(organizationId);
    const cached = questionnaireRevisions.get(key) || [];
    const merged = new Map(cached.map((item) => [item.assignment_ref, item]));
    for (const item of result.items) {
      const prior = merged.get(item.assignment_ref);
      merged.set(item.assignment_ref, mergeQuestionnaireRevision(item, prior));
    }
    captureAdminOrganizationsDraft();
    questionnaireRevisions.set(key, [...merged.values()]);
    questionnaireConfirmOutcomes.delete(context.requestKey);
    renderAdminOrganizations();
    if (Number(refreshed.id) > Number(outcome.revisionId)) {
      setOrganizationDataStatus(organizationId, outcome.assignmentRef,
        'Сведения сохранены. Показана более новая серверная редакция.', 'muted');
    }
  } catch {
    if (!isCurrent()) return;
    outcome.status = 'refresh_failed';
    captureAdminOrganizationsDraft();
    renderAdminOrganizations();
  }
};

export const checkAdminOrganizationConfirmation = async (organizationId, revisionId) => {
  if (state.adminOrganizations?.is_superadmin) return;
  const connection = organizationProgramState(organizationId);
  if (connection.status !== 'confirmed' || questionnaireLoadStates.get(organizationKey(organizationId))?.accessDenied) return;
  const requestKey = assessmentKey(organizationId, connection.assessmentRef);
  const outcome = questionnaireConfirmOutcomes.get(requestKey);
  if (outcome?.revisionId !== revisionId || questionnaireConfirmRequestsInFlight.has(requestKey)) return;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const requestGeneration = questionnaireConfirmRequestGenerations.get(requestKey);
  questionnaireConfirmRequestsInFlight.add(requestKey);
  updateOrganizationDataForm(organizationDataForm(organizationId));
  setOrganizationDataStatus(organizationId, outcome.assignmentRef, 'Проверяем сохранённую редакцию…', 'loading');
  try {
    const response = await fetch('/users/admin/organizations/' + organizationId + '/questionnaire/' + revisionId, { credentials: 'same-origin' });
    const saved = await readApiResponse(response, 'Не удалось проверить подтверждение.');
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey ||
      questionnaireConfirmOutcomes.get(requestKey) !== outcome) return;
    if (Number(saved.id) !== revisionId || saved.assignment_ref !== outcome.assignmentRef ||
        !['confirmed', 'ready_for_confirmation', 'draft', 'invalid'].includes(saved.status)) {
      throw new Error('Не удалось проверить состояние этой редакции.');
    }
    writeSessionOperation(confirmationStorageKey(requestKey), null);
    captureAdminOrganizationsDraft();
    reflectConfirmedOrganizationName(organizationId, saved);
    if (saved.status !== 'confirmed') {
      if (outcome.status === 'conflict') {
        await loadQuestionnaireRevisions(organizationId, { render: false });
        if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return;
        captureAdminOrganizationsDraft();
      }
      questionnaireConfirmOutcomes.delete(requestKey);
      if (outcome.status === 'conflict' || saved.status !== 'ready_for_confirmation') {
        staleQuestionnairePreviews.add(requestKey);
      } else if (outcome.restored && !managementDrafts.has(organizationKey(organizationId) + ':preview-early-data:' + outcome.assignmentRef)) {
        const latest = questionnaireRevisions.get(organizationKey(organizationId))
          ?.find((revision) => revision.assignment_ref === saved.assignment_ref);
        if (!isQuestionnaireRevisionNewer(latest, saved)) questionnairePreviews.set(requestKey, saved);
      }
      renderAdminOrganizations();
      setOrganizationDataStatus(organizationId, outcome.assignmentRef,
        outcome.status === 'conflict' ? 'Редакция не сохранена. Сверьте текущие сведения и подтвердите черновик заново.' :
          'Редакция пока не подтверждена. Можно повторить подтверждение.', 'muted');
      return;
    }
    const revisionsKey = organizationKey(organizationId);
    const revisions = questionnaireRevisions.get(revisionsKey) || [];
    const latest = revisions.find((item) => item.assignment_ref === saved.assignment_ref);
    questionnaireRevisions.set(revisionsKey, [mergeQuestionnaireRevision(saved, latest),
      ...revisions.filter((item) => item.assignment_ref !== saved.assignment_ref)]);
    const preview = questionnairePreviews.get(requestKey);
    if (Number(preview?.id) === Number(revisionId)) {
      questionnairePreviews.delete(requestKey);
      staleQuestionnairePreviews.delete(requestKey);
    }
    outcome.status = 'confirmed';
    renderAdminOrganizations();
    setOrganizationDataStatus(organizationId, outcome.assignmentRef, '', 'muted');
    void refreshConfirmedReadiness(organizationId, outcome, { identityEpoch, identityKey, requestKey, requestGeneration });
  } catch {
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey) {
      setOrganizationDataStatus(organizationId, outcome.assignmentRef, 'Не удалось проверить результат. Повторите проверку.', 'error');
    }
  } finally {
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey) {
      questionnaireConfirmRequestsInFlight.delete(requestKey);
      updateOrganizationDataForm(organizationDataForm(organizationId));
      focusOrganizationDataAction(organizationId, outcome.assignmentRef);
    }
  }
};

const readAdminOrganizationProgram = async (organizationId, identityEpoch, identityKey) => {
  const readGeneration = organizationsRequestGeneration;
  const response = await fetch('/users/admin/organizations/' + organizationId + '/assessment-program', {
    method: 'GET', credentials: 'same-origin', cache: 'no-store',
  });
  const result = await readApiResponse(response, 'Не удалось проверить подключённую версию программы.');
  if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return null;
  if (readGeneration !== organizationsRequestGeneration) {
    throw new Error('Состояние организации изменилось во время проверки. Проверьте подключение повторно.');
  }
  if (!result || !Object.hasOwn(result, 'connection') ||
      (result.connection !== null && (Number(result.connection?.organization_id) !== Number(organizationId) ||
        !Number(result.connection?.program_definition_id) || !String(result.connection?.assignment_ref || '').trim()))) {
    throw new Error('Не удалось подтвердить состояние подключения программы.');
  }
  return result.connection;
};

const applyAdminOrganizationProgramReadback = (organizationId, connection) => {
  const organizations = state.adminOrganizations;
  if (!organizations || !Array.isArray(organizations.items)) return;
  const organization = organizations.items.find((item) => Number(item.id) === Number(organizationId));
  if (!organization) return;
  const showsCard = state.currentScreen === 'admin-organizations' && Number(selectedOrganizationId) === Number(organizationId) &&
    (!organizations.is_superadmin || platformOrganizationView === 'card');
  if (showsCard) captureAdminOrganizationsDraft();
  // An older collection GET must not replace this later exact readback.
  organizationsRequestGeneration += 1;
  if (Number(organization.assessment_program?.program_definition_id || 0) !== Number(connection?.program_definition_id || 0)) {
    assignmentViewGeneration += 1;
  }
  organization.assessment_program = connection;
  persistAssessmentContext();
  if (showsCard) renderAdminOrganizations();
  else if (state.currentScreen === 'admin-organizations' && platformOrganizationView === 'registry') renderOrganizationRegistry();
};

const refreshAdminOrganizationQuestionnaireInBackground = (organizationId, identityEpoch, identityKey) => {
  if (!state.adminOrganizations?.is_superadmin) {
    const programDefinitionId = connectedProgramId(organizationId);
    void loadQuestionnaireRevisions(organizationId, { identityEpoch, identityKey, render: false,
      isCurrent: () => connectedProgramId(organizationId) === programDefinitionId }).then((items) => {
      if (items && state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey &&
          connectedProgramId(organizationId) === programDefinitionId &&
          state.currentScreen === 'admin-organizations' && Number(selectedOrganizationId) === Number(organizationId)) {
        captureAdminOrganizationsDraft();
        renderAdminOrganizations();
      }
    });
  }
};

const isExactProgramConnection = (connection, organizationId, programDefinitionId) =>
  !isRetiredSpecialist(connection) &&
  Number(connection?.organization_id) === Number(organizationId) &&
  Number(connection?.program_definition_id) === Number(programDefinitionId) &&
  Boolean(String(connection?.assignment_ref || '').trim());

const programOperationKey = (organizationId) => 'agent4k.programConnection.' + organizationKey(organizationId);
const pendingProgramConnection = (organizationId) => {
  const key = organizationKey(organizationId);
  if (programConnectionAttempts.has(key)) return programConnectionAttempts.get(key);
  try {
    const saved = JSON.parse(readSessionOperation(programOperationKey(organizationId)));
    if (saved?.organizationId === Number(organizationId) && Number.isSafeInteger(saved.programDefinitionId) &&
        saved.programDefinitionId > 0 && typeof saved.operationId === 'string' && saved.operationId) return saved;
  } catch { /* Malformed local navigation data has no authority over the connection. */ }
  return null;
};
const saveProgramConnectionAttempt = (organizationId, attempt) => {
  const key = organizationKey(organizationId);
  if (attempt) programConnectionAttempts.set(key, attempt);
  else programConnectionAttempts.delete(key);
  writeSessionOperation(programOperationKey(organizationId), attempt ? JSON.stringify(attempt) : null);
};
const describeProgramReadback = (connection, attempt) => {
  if (!connection) return { message: 'Проверено: программа не подключена.', tone: 'muted' };
  if (isRetiredSpecialist(connection)) return {
    message: 'Сохранённое подключение больше не позволяет назначать оценки.', tone: 'error',
  };
  if (attempt && !isExactProgramConnection(connection, attempt.organizationId, attempt.programDefinitionId)) {
    return { message: 'Подключена другая версия: ' + connection.program_name + ' · версия ' + connection.program_version + '.', tone: 'error' };
  }
  return { message: 'Состояние подключения программы подтверждено.', tone: 'success' };
};

export const checkAdminOrganizationProgram = async (organizationId) => {
  const key = organizationKey(organizationId);
  if (programConnectionRequestsInFlight.has(key)) return false;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  const feedbackGeneration = programConnectionFeedbackGeneration;
  const attempt = pendingProgramConnection(organizationId);
  const isVisible = () => Number(selectedOrganizationId) === Number(organizationId) &&
    (!state.adminOrganizations?.is_superadmin || platformOrganizationView === 'card') &&
    feedbackGeneration === programConnectionFeedbackGeneration && state.currentScreen === 'admin-organizations';
  captureAdminOrganizationsDraft();
  programConnectionRequestsInFlight.add(key);
  unverifiedProgramConnections.add(key);
  renderAdminOrganizations();
  try {
    if (organizationsReadStale && !await refreshAdminOrganizationsSafely()) return false;
    const connection = await readAdminOrganizationProgram(organizationId, identityEpoch, identityKey);
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
    unverifiedProgramConnections.delete(key);
    saveProgramConnectionAttempt(organizationId, connection || !attempt ? null : { ...attempt, awaitingRead: false });
    applyAdminOrganizationProgramReadback(organizationId, connection);
    const { message, tone } = describeProgramReadback(connection, attempt);
    if (isVisible()) setStatus(message, tone, programConnectionForm(organizationId) || operationRoot());
    refreshAdminOrganizationQuestionnaireInBackground(organizationId, identityEpoch, identityKey);
    return true;
  } catch (_error) {
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
    if (isVisible()) {
      captureAdminOrganizationsDraft();
      renderAdminOrganizations();
      setStatus('Чтение подключения недоступно. Проверьте состояние повторно.', 'error',
        programConnectionForm(organizationId) || operationRoot());
    }
    return false;
  } finally {
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey) programConnectionRequestsInFlight.delete(key);
  }
};

const programConnectionStateMarkup = (organizationId, connection) =>
  '<p data-program-connection-state>' + (organizationProgramState(organizationId).status === 'unknown'
    ? 'Результат подключения пока не подтверждён.'
    : isRetiredSpecialist(connection) ? 'Прежняя программа недоступна. Выберите действующую программу.'
    : connection ? 'Подключено: <strong>' + escapeHtml(connection.program_name) + ' · ' +
      escapeHtml(connection.program_version) + '</strong>' : 'Программа ещё не подключена.') + '</p>';

export const connectAdminOrganizationProgram = async (organizationId, programDefinitionId) => {
  const pending = pendingProgramConnection(organizationId);
  if (!state.adminOrganizations?.is_superadmin || !organizationById(organizationId) ||
      organizationById(organizationId).is_active === false ||
      !selectablePrograms(state.adminOrganizations).some((program) => Number(program.id) === Number(programDefinitionId))) return false;
  if (pending?.awaitingRead) {
    setStatus('Сначала проверьте состояние подключения ранее выбранной версии.', 'error', programConnectionForm(organizationId));
    return false;
  }
  const connectionKey = organizationKey(organizationId);
  if (programConnectionRequestsInFlight.has(connectionKey)) return false;
  programConnectionRequestsInFlight.add(connectionKey);
  organizationsRequestGeneration += 1;
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  clearProgramConnectionFeedback();
  const feedbackGeneration = programConnectionFeedbackGeneration;
  const setOutcome = (message, tone) => {
    const form = programConnectionForm(organizationId);
    if (feedbackGeneration !== programConnectionFeedbackGeneration ||
        identityEpoch !== state.identityEpoch || identityKey !== currentIdentityKey() ||
        platformOrganizationView !== 'card' || state.currentScreen !== 'admin-organizations' ||
        Number(selectedOrganizationId) !== Number(organizationId) ||
        Number(form?.elements.program_definition_id?.value) !== Number(programDefinitionId)) return;
    programConnectionOutcome = { identityEpoch, identityKey, organizationId: Number(organizationId),
      programDefinitionId: Number(programDefinitionId), connectedProgramDefinitionId: connectedProgramId(organizationId),
      message, tone };
    setStatus(message, tone, form);
  };
  const operationId = pending?.programDefinitionId === Number(programDefinitionId) ? pending.operationId : createOperationId();
  const attempt = { organizationId: Number(organizationId), programDefinitionId: Number(programDefinitionId), operationId, awaitingRead: true };
  saveProgramConnectionAttempt(organizationId, attempt);
  captureAdminOrganizationsDraft();
  unverifiedProgramConnections.add(organizationKey(organizationId));
  renderAdminOrganizations();
  setStatus('Проверяем результат подключения…', 'loading', programConnectionForm(organizationId));
  let commandConfirmed = false;
  try {
    try {
      const response = await fetch('/users/admin/organizations/' + organizationId + '/assessment-program', {
        method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ program_definition_id: attempt.programDefinitionId, operation_id: operationId }),
      });
      const result = await readApiResponse(response, 'Не удалось подключить программу оценки.');
      const commandConnection = result?.connection;
      commandConfirmed = isExactProgramConnection(commandConnection, organizationId, programDefinitionId);
    } catch (error) {
      if (['PROGRAM_CONNECTION_OPERATION_RETIRED', 'PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT'].includes(error.code)) {
        if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
        saveProgramConnectionAttempt(organizationId, { ...attempt, awaitingRead: false });
        renderAdminOrganizations();
        setOutcome(error.message, 'error');
        return false;
      }
      // При потере ответа результат подтверждает только точное чтение подключения.
    }
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
    const readback = await readAdminOrganizationProgram(organizationId, identityEpoch, identityKey);
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
    unverifiedProgramConnections.delete(organizationKey(organizationId));
    saveProgramConnectionAttempt(organizationId, readback ? null : { ...attempt, awaitingRead: false });
    applyAdminOrganizationProgramReadback(organizationId, readback);
    refreshAdminOrganizationQuestionnaireInBackground(organizationId, identityEpoch, identityKey);
    if (!isExactProgramConnection(readback, organizationId, programDefinitionId)) {
      const { message, tone } = describeProgramReadback(readback, attempt);
      setOutcome(message, tone);
      return false;
    }
    setOutcome(commandConfirmed ? 'Опубликованная версия программы подключена к организации.'
      : 'Подключение подтверждено повторным чтением после потери ответа команды.', 'success');
    return true;
  } catch (_error) {
    if (state.identityEpoch !== identityEpoch || currentIdentityKey() !== identityKey) return false;
    setOutcome('Результат подключения не подтверждён. Чтение недоступно, проверьте состояние повторно.', 'error');
    return false;
  } finally {
    if (state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey) programConnectionRequestsInFlight.delete(connectionKey);
  }
};

export const pendingAdminAccountPurges = () => getPendingAccountPurges(Number(currentIdentityKey()));

export const showAdminAccountPurgeError = (error, phase = 'execute', actorId = currentIdentityKey()) => {
  if (String(actorId) !== currentIdentityKey()) return;
  renderAdminOrganizations();
  setStatus(accountPurgeErrorMessage(error, { phase }), 'error');
};

export const previewAdminAccountPurge = (userId) => previewAccountPurge(userId);

const performConfirmedAccountPurge = async (operation, actorId) => {
  setStatus('Проверяем результат удаления человека…', 'loading');
  try {
    await executeAccountPurge(operation, { actorId: Number(actorId) });
  } catch (error) {
    showAdminAccountPurgeError(error, 'execute', actorId);
    return;
  }
  if (String(actorId) !== currentIdentityKey()) return;
  try {
    await loadAdminOrganizations();
  } catch (_error) {
    if (String(actorId) !== currentIdentityKey()) return;
    setStatus('Удаление аккаунта подтверждено. Не удалось обновить список; обновите страницу.', 'success');
    return;
  }
  if (String(actorId) === currentIdentityKey()) {
    setStatus('Аккаунт «' + operation.email + '» и связанные данные полностью удалены.', 'success');
  }
};

export const purgeAdminAccount = async (userId, email, previewFingerprint) => {
  const actorId = currentIdentityKey();
  try {
    const operation = confirmAccountPurge({ actorId, targetUserId: Number(userId), email, fingerprint: previewFingerprint });
    await performConfirmedAccountPurge(operation, actorId);
  } catch (error) {
    showAdminAccountPurgeError(error, 'execute', actorId);
  }
};

export const recoverAdminAccountPurge = async (userId) => {
  const actorId = currentIdentityKey();
  const operation = pendingAdminAccountPurges().find((item) => item.targetUserId === Number(userId));
  if (!operation) {
    setStatus('Подтверждённая операция не найдена для текущего аккаунта входа. Обновите список.', 'error');
    return;
  }
  await performConfirmedAccountPurge(operation, actorId);
};

const renderAccountPurgeButton = (account, { available = false } = {}) => {
  const userId = Number(account.user_id);
  const pending = pendingAdminAccountPurges().some((item) => item.targetUserId === userId);
  if (!userId || userId === Number(currentIdentityKey()) || (!pending && !available)) return '';
  return '<button class="admin-organization-remove-button" type="button" data-action="' +
    (pending ? 'recover-purge-account' : 'purge-account') + '" data-user-id="' + userId +
    '" data-email="' + escapeHtml(account.email) + '">' + (pending ? 'Проверить удаление' : 'Удалить человека') + '</button>';
};

export const mountAdminMemberPurge = (dialog, organizationId, userId) => {
  const item = findOrganizationMember(organizationId, userId);
  if (!item) return;
  const action = renderAccountPurgeButton(item, { available: state.adminOrganizations?.purge_preview_available === true });
  if (action) {
    const zone = dialog.querySelector('[data-card-delete]');
    zone.innerHTML = '<h4>Удаление аккаунта</h4>' + action;
    zone.hidden = false;
  }
};

const renderOrganizationAdmins = (org) => {
  const admins = org.admins || [];
  const active = org.is_active !== false;
  const note = !active ? 'Организация неактивна. Изменение доступа станет доступно после восстановления.'
    : '';
  const rows = admins.map((item) => {
    const name = escapeHtml(item.full_name || item.email);
    const email = escapeHtml(item.email);
    const participation = item.is_participant === true ? 'Также участник оценки'
      : item.is_participant === false ? 'Только административный доступ' : 'Участие не указано';
    const accessData = ' data-value="' + email + '" data-participant="' + String(item.is_participant) +
      '" data-person-name="' + name + '"';
    const viewAccessData = ' type="button" data-action="view-admin-access"' + accessData + ' data-active="' + active + '"';
    const identity = '<button class="text-button admin-access-name"' + viewAccessData + '>' + name + '</button>';
    const view = '<button class="text-button admin-access-link"' + viewAccessData +
      ' aria-label="Права доступа · ' + name + '">Права доступа</button>';
    const revoke = active ? '<button class="ghost-button compact-ghost" type="button" data-action="delete-admin" data-last-admin="' +
      String(admins.length === 1) + '"' + accessData + '>Снять права</button>' : '';
    return '<li class="admin-access-row"><div>' + identity +
      (item.full_name ? '<p>' + email + '</p>' : '') + '</div>' +
      '<div><strong class="admin-access-role' + (active ? '' : ' is-paused') + '">' +
      (active ? 'Администратор' : 'Доступ приостановлен') + '</strong><p>' + participation + '</p></div>' +
      '<div class="admin-access-actions">' + view +
      (revoke ? renderMemberMenu(revoke, 'Другие действия · ' + (item.full_name || item.email)) : '') + '</div></li>';
  }).join('');
  return '<section class="admin-access-workspace' + (active ? '' : ' is-paused') + '" data-organization-admins>' +
    '<div class="admin-access-panel"><h4 id="platform-org-admins-heading" tabindex="-1">Администраторы организации</h4>' +
    (rows ? '<ul class="admin-access-list">' + rows + '</ul>'
      : '<p class="admin-organizations-empty">Администраторов пока нет.</p>') +
    (note ? '<p class="admin-access-note">' + note + '</p>' : '') + '</div>' +
    (active ? '<form class="admin-access-panel admin-access-form" data-action="add-admin">' +
      '<h4 id="platform-org-add-admin" tabindex="-1">Добавить администратора</h4><label><span>Рабочая почта</span>' +
      '<input type="email" name="email" placeholder="name@example.test" maxlength="254" ' +
      'aria-describedby="platform-org-add-admin-email-error" required></label>' +
      '<p id="platform-org-add-admin-email-error" class="admin-access-email-error" data-admin-email-error role="alert"></p>' +
      '<label><span>ФИО, если известно</span><input name="full_name" maxlength="180"></label>' +
      '<p class="admin-access-note">Укажите именную почту сотрудника. Ему будут доступны анкета и все отчёты организации, включая прежние.</p>' +
      '<button class="primary-button compact-primary" type="submit">Добавить</button></form>' : '') + '</section>';
};

const assessmentStageForProgram = (member, assessmentRef, program) => {
  const stage = member?.assessment_stages?.[assessmentRef];
  if (stage?.runtime_kind === 'assessment' || program?.runtime_kind === 'assessment') {
    return stage?.runtime_kind === 'assessment' &&
      Number(stage.program_definition_id) === Number(program?.program_definition_id) &&
      stage.program_version === program?.program_version ? stage : null;
  }
  return stage || null;
};

const stageLabels = {
  assigned: 'Оценка назначена', acquaintance: 'Знакомство', acquaintance_complete: 'Знакомство завершено',
  preparing: 'Готовится оценка', preparation_failed: 'Подготовка заблокирована',
  preparation_complete: 'Подготовка завершена, старт ещё не подтверждён', start_blocked: 'Старт оценки заблокирован',
  ready_to_start: 'Готов к прохождению оценки', active: 'Оценка выполняется', paused: 'Оценка приостановлена',
  interrupted: 'Оценка прервана', processing: 'Готовится отчёт',
  report_ready: 'Отчёт готов', failed: 'Обработка завершилась с ошибкой', cancelled: 'Назначение отменено',
};

const observedPreparation = (stage) => {
  // A historical preparation cannot override cancellation or a start blocker.
  const model = stage?.preparation;
  if (!model) return null;
  if (['preparing', 'preparation_failed'].includes(stage.code) && model.kind !== 'report') return model;
  return ['active', 'paused', 'interrupted'].includes(stage.code) && model.kind === 'next' ? model : null;
};

const preparationFailed = (stage) => stage?.code === 'preparation_failed' || observedPreparation(stage)?.status === 'failed';

const canCheckPreparation = (stage) => {
  const model = observedPreparation(stage);
  return stage?.action === 'check_preparation' || preparationFailed(stage) || model?.allowed_actions?.includes('check');
};

const situationCount = new Intl.PluralRules('ru');

const assessmentStageView = (stage, hasAssignment) => {
  const code = stage?.code;
  const label = stage?.label || stageLabels[stage?.code] || stage?.code ||
    (hasAssignment ? 'Оценка назначена' : 'Оценка не назначена');
  const fallback = code === 'cancelled' ? 'Назначение отменено.' :
    stage || hasAssignment ? 'Ожидаем следующего действия участника или системы.' : 'Для выбранной оценки назначения нет.';
  const critical = ['preparation_failed', 'start_blocked', 'failed'].includes(code);
  const model = observedPreparation(stage);
  const preparation = model ? preparationPresentation(model, { readError: organizationsReadStale }) : null;
  const planned = stage?.progress?.planned;
  const progress = planned > 0 ? `Завершено ${stage.progress.completed} из ${planned} ${
    situationCount.select(planned) === 'one' ? 'ситуации' : 'ситуаций'}.` : '';
  const continuation = [code === 'paused' && 'Оценка приостановлена.', progress].filter(Boolean).join(' ');
  if (code === 'failed' || (code === 'report_ready' && stage?.failure_stage)) {
    const failure = adminFailureCopy(stage?.failure_stage);
    const description = [progress, code === 'report_ready' && 'Доступна сохранённая версия отчёта.']
      .filter(Boolean).join(' ');
    return { label: failure.title, description: description || failure.detail, critical: true };
  }
  if (preparationFailed(stage)) {
    if (model?.kind === 'next') {
      return { label: 'Не удалось завершить подготовку следующей ситуации',
        description: continuation || 'Требуется проверка подготовки следующей ситуации.', critical: true };
    }
    const firstFailure = model?.stage_started_at && model.kind === 'assessment' && {
      first: 'Подготовка первой ситуации прервалась.', checking: 'Требуется проверка материалов первой ситуации.',
    }[model.stage_code];
    return { label: 'Не удалось подготовить оценку',
      description: firstFailure || 'Требуется проверка подготовки оценки.', critical: true };
  }
  if (code === 'processing') return { label, description: stage.runtime_kind === 'assessment'
    ? progress || 'Сбор ответов закрыт.' : 'Прохождение завершено. Готовится отчёт.', critical };
  if (preparation) {
    const detail = (model.kind === 'next' && continuation) || (!preparation.uncertain && preparation.explanation);
    const notice = preparation.notices[0];
    return { label: preparation.stage, description: [notice && notice + '.', detail].filter(Boolean).join(' '),
      critical: preparation.uncertain && (organizationsReadStale || model.freshness !== 'unconfirmed') };
  }
  if (code === 'preparing') {
    return organizationsReadStale
      ? { label: 'Последнее известное состояние: подготовка оценки', description: 'Не удалось обновить сведения.', critical: true }
      : { label, description: progress || stage.description || 'Подробности этапа пока недоступны.', critical };
  }
  const result = stage?.result_summary?.label;
  const summary = [progress, result ? result + '.' : stage?.runtime_kind === 'assessment' && stage.description,
    code === 'start_blocked' && stage.blocker?.reason, stage?.result_summary?.technical_failure &&
    'Есть техническое ограничение обработки.'].filter(Boolean).join(' ');
  const detail = {
    report_ready: 'Оценка завершена.', paused: 'Оценка поставлена на паузу.',
    interrupted: 'Для продолжения требуется восстановить сессию.',
    start_blocked: 'Условия старта ещё не подтверждены.',
  }[code];
  return { label, description: summary || stage?.description || detail || fallback, critical };
};

const renderMemberMenu = (items, label = 'Другие действия') =>
  '<details class="admin-organization-member-menu"><summary aria-label="' + escapeHtml(label) +
  '" aria-haspopup="menu" aria-expanded="false">⋯</summary><div role="menu" aria-label="' + escapeHtml(label) + '">' +
  items.replaceAll(' role="menuitem"', '').replaceAll('<button ', '<button role="menuitem" ') + '</div></details>';

const renderMemberReportButton = (stage, isSuperadmin) =>
  stage?.action === 'open_report' && stage.report_id &&
    (isSuperadmin || ((stage.assessment_id || stage.cycle_id) && stage.report_access === 'customer'))
    ? '<button type="button" data-action="open-member-report" data-report-id="' + escapeHtml(stage.report_id) +
      '" data-assessment-id="' + escapeHtml(stage.assessment_id || '') +
      '" data-cycle-id="' + escapeHtml(stage.cycle_id || '') + '" data-report-access="' +
      escapeHtml(stage.report_access || '') + '">' +
      (['insufficient', 'without_score'].includes(stage.result_summary?.kind) ? 'Открыть пояснение' : 'Открыть отчёт') + '</button>'
    : '';

const renderMemberList = (items, {
  canAssign = false, activeOrganization = true,
  selectedAssessmentRef = '', selectedAssessmentLabel = '', selectedProgram = null, organizationId = selectedOrganizationId, appealsOnly = false,
  assignmentHelp = '',
} = {}) => {
  if (!items.length) {
    return { markup: '<p class="admin-organizations-empty">' +
      (appealsOnly ? 'Участников с обращениями нет.' : 'Участников пока нет.') + '</p>' };
  }
  const pendingOperations = pendingInvitationOperations().filter((operation) =>
    operation.organizationId === Number(organizationId) && operation.assignmentRef === selectedAssessmentRef);
  let batchInvite = false;
  let batchAssign = false;
  const markup = '<div class="admin-organization-members">' +
    items
      .map((item) => {
        const email = String(item.email || '');
        const participantName = item.full_name || email;
        const issueCount = Number(item.issue_count || 0);
        const issueButton = issueCount > 0
          ? '<button class="admin-organization-member-issues" type="button" data-action="open-member-appeals" aria-haspopup="dialog">' +
            (issueCount === 1 ? 'Есть обращение' : 'Обращения · ' + issueCount) + '</button>'
          : '';
        const details = item.raw_position || item.job_description || item.role_description || item.raw_duties || '';
        const scopedStage = assessmentStageForProgram(item, selectedAssessmentRef, selectedProgram);
        const programId = Number(selectedProgram?.program_definition_id || 0);
        const preparationStatus = String(scopedStage?.code || '');
        const failedPreparation = preparationFailed(scopedStage);
        const invitation = invitationFor(organizationId, selectedAssessmentRef, item);
        const invitationStatus = String(item.invitation_status || 'not_sent');
        const invitationExpiry = localDateTime(invitation.expires_at || item.invitation_expires_at);
        const registrationLabel = item.registration_status === 'registered' ? 'Регистрация: завершена' : 'Регистрация: ожидается';
        const linkLabel = invitationLinkMessage(invitation.link_status || item.invitation_link_status, invitationExpiry);
        // The admission constraint spans active assignments sharing this ref.
        const hasActiveAssignment = (item.assessment_assignments || []).includes(selectedAssessmentRef);
        const otherVersion = Boolean(programId && (item.assessment_history || []).some((entry) =>
          entry.assignment_ref === selectedAssessmentRef && entry.assignment_status === 'active' &&
          entry.program_definition_id != null && Number(entry.program_definition_id) !== programId));
        const executionUnavailable = hasActiveAssignment && !scopedStage && (item.assessment_history || []).some((entry) =>
          entry.assignment_ref === selectedAssessmentRef && entry.assignment_status === 'active' &&
          !entry.assignment_revoked_at && entry.execution_available === false);
        const hasAssignment = hasActiveAssignment && !otherVersion && !executionUnavailable &&
          (selectedProgram?.runtime_kind !== 'assessment' || Boolean(scopedStage));
        const stageView = executionUnavailable ? {
          label: 'Прохождение оценки недоступно',
          description: 'У участника есть прежнее назначение без действующей оценки. Обратитесь к суперадминистратору.',
          critical: true,
        } : assessmentStageView(scopedStage, hasAssignment);
        const { label: currentStage, critical } = stageView;
        const stageDescription = otherVersion
          ? 'У участника есть действующее назначение другой версии программы.' : stageView.description;
        const assignmentHistory = (item.assessment_history || [])
          .filter((entry) => (!selectedAssessmentRef || entry.assignment_ref === selectedAssessmentRef) &&
            (entry.program_definition_id != null ? Number(entry.program_definition_id) === programId
              : selectedProgram?.runtime_kind !== 'assessment' || entry.execution_available === false))
          .map((entry) => {
            const status = entry.assignment_status === 'active' ? 'назначено' :
              entry.assignment_status === 'revoked' ? 'отменено' : entry.assignment_status || 'статус неизвестен';
            const created = localDateTime(entry.assignment_created_at);
            const revoked = localDateTime(entry.assignment_revoked_at);
            const cycle = entry.assessment_status ? (entry.assessment_id
              ? 'Assessment ' + entry.assessment_id + ' (' + entry.assessment_status + ')' : '')
              : entry.cycle_id ? 'Cycle ' + entry.cycle_id +
              (entry.cycle_status ? ' (' + entry.cycle_status + ')' : '') : 'Действующая оценка отсутствует';
            return ['Назначение #' + entry.assignment_id + ': ' + status, created ? 'создано ' + created : '',
              revoked ? 'отменено ' + revoked : '', cycle].filter(Boolean).join(', ');
          }).join(' · ') || 'История точного назначения отсутствует';
        const pendingInvitation = pendingOperations.find((operation) => operation.emails.includes(email.toLowerCase()));
        const pendingCheck = pendingInvitation
          ? '<button type="button" data-action="recover-member-invitation" data-receipt-only data-request-key="' +
            escapeHtml(pendingInvitation.requestKey) + '"' +
            (invitationRequestsInFlight.has(state.identityEpoch + ':' + pendingInvitation.requestKey) ? ' disabled' : '') +
            '>Проверить отправку</button>' : '';
        const saved = savedInvitation(item);
        const receiptRef = String(item.invitation_assignment_ref || '').trim();
        const separateReceipt = saved.invitation_id && (!receiptRef || receiptRef !== selectedAssessmentRef);
        const savedReceiptUnresolved = ['unknown', 'pending'].includes(invitationFacts(saved).outcome);
        const savedCheck = saved.invitation_id && saved.operation_id && receiptRef && savedReceiptUnresolved
          ? '<button type="button" data-action="check-member-invitation" data-value="' + escapeHtml(saved.email) +
            '" data-operation-id="' + escapeHtml(saved.operation_id) + '" data-assignment-ref="' + escapeHtml(receiptRef) +
            '" data-invitation-id="' + saved.invitation_id + '">Проверить отправку</button>' : '';
        const cancellableStage = ['assigned', 'acquaintance', 'acquaintance_complete', 'preparing', 'preparation_failed', 'preparation_complete', 'start_blocked', 'ready_to_start'].includes(preparationStatus);
        const cancelButton = scopedStage?.assignment_id && cancellableStage && scopedStage.can_cancel === true
          ? '<button type="button" role="menuitem" data-action="cancel-member-assignment" data-assignment-id="' + Number(scopedStage.assignment_id) + '" data-assessment-program-id="' + programId + '" data-participant-name="' + escapeHtml(participantName) + '" data-assessment-ref="' + escapeHtml(selectedAssessmentRef) + '" data-assessment-label="' + escapeHtml(selectedAssessmentLabel || 'выбранная оценка') + '" data-value="' + escapeHtml(email) + '">Отменить назначение оценки</button>'
          : '';
        const reportButton = renderMemberReportButton(scopedStage, false);
        const checkPreparationButton = canCheckPreparation(scopedStage)
          ? '<button type="button" data-action="check-member-preparation" aria-haspopup="dialog">Проверить состояние</button>' : '';
        const failure = preparationStatus === 'failed' || scopedStage?.failure_stage
          ? adminFailureCopy(scopedStage?.failure_stage) : null;
        const processingButton = scopedStage?.action === 'open_processing' || failure
          ? '<button type="button" data-action="open-member-processing" aria-haspopup="dialog" data-assignment-id="' +
            escapeHtml(scopedStage.assignment_id || '') + '" data-processing-title="' +
            escapeHtml(failure?.title || 'Обработка результата') + '" data-stage-description="' +
            escapeHtml(failure?.detail || stageDescription) + '">Подробнее об обработке</button>' : '';
        const link = ['used', 'revoked', 'expired'].includes(item.invitation_link_status)
          ? item.invitation_link_status : invitation.link_status || item.invitation_link_status;
        const registered = link === 'used' || item.registration_status === 'registered' || item.has_password === true;
        const delivery = invitationFacts(invitation).outcome;
        const linkInvitation = invitation.invitation_id ? invitation : saved;
        const invitationId = Number(linkInvitation.invitation_id || 0);
        const linkClosed = ['revoked', 'expired', 'used'].includes(link);
        const checkInvitation = (!linkClosed && ['unknown', 'pending', 'not_attempted'].includes(delivery)
          ? pendingCheck : '') || savedCheck;
        const resend = delivery === 'accepted' && link === 'active' && invitationId;
        const awaitingParticipant = !scopedStage || ['assigned', 'cancelled'].includes(preparationStatus);
        const invitationCandidate = activeOrganization && !registered && awaitingParticipant && !otherVersion && !executionUnavailable &&
          !checkInvitation && !(separateReceipt && savedReceiptUnresolved && !linkClosed) &&
          (!['unknown', 'pending'].includes(delivery) || linkClosed);
        const canSend = invitationCandidate && selectedAssessmentRef;
        const send = canSend ? '<button type="button" data-action="send-member-invitation" data-value="' + escapeHtml(email) + '">' +
          (resend ? 'Отправить письмо повторно' : ['revoked', 'expired'].includes(link) ? 'Пригласить снова' :
            delivery === 'failed' ? 'Повторить отправку' : 'Пригласить') + '</button>' : '';
        const acquaintanceStarted = scopedStage?.acquaintance_status &&
          !['not_started', 'unknown'].includes(scopedStage.acquaintance_status);
        const revoke = !otherVersion && !linkClosed && !acquaintanceStarted && invitationId &&
          ['accepted', 'queued', 'sending'].includes(linkInvitation.delivery_status || invitationStatus)
          ? '<button type="button" data-action="revoke-member-invitation" data-participant-name="' + escapeHtml(participantName) +
            '" data-invitation-id="' + invitationId + '" data-value="' + escapeHtml(email) + '">Отозвать приглашение</button>' : '';
        const assignmentCandidate = activeOrganization && !hasActiveAssignment && (!scopedStage || preparationStatus === 'cancelled');
        const canAssignMember = canAssign && assignmentCandidate;
        const assign = canAssignMember ? '<button type="button" data-action="open-member-assignment" data-user-id="' + Number(item.user_id) +
            '" data-assessment-ref="' + escapeHtml(selectedAssessmentRef) + '">Назначить оценку</button>' : '';
        const primary = checkPreparationButton || processingButton || checkInvitation || (resend ? assign : send || assign);

        const invitationStage = !otherVersion && !executionUnavailable && !separateReceipt && !registered && !scopedStage && !hasAssignment && (link === 'revoked' ? 'Приглашение отозвано' :
          link === 'expired' ? 'Срок ссылки истёк' : delivery === 'accepted' ? 'Письмо отправлено' :
          delivery === 'failed' ? 'Не удалось отправить приглашение' : delivery === 'pending' ? 'Приглашение отправляется' :
          checkInvitation || delivery === 'unknown' ? 'Исход отправки уточняется' : !assign ? 'Не приглашён' : '');
        const invitationNote = registered ? (link === 'used' ? 'Ссылка использована · ' : '') + 'Регистрация: завершена' :
          separateReceipt ? [linkLabel, registrationLabel].join(' · ') :
          resend ? [linkLabel, registrationLabel].join(' · ') :
          linkClosed ? 'Можно отправить новое приглашение.' :
          delivery !== 'not_attempted' ? invitationMessage(invitation, { compact: true }) : '';
        const cardDescription = invitationStage
          ? resend ? linkLabel : invitationNote || (send ? 'Отправьте участнику письмо со ссылкой для входа.' : stageDescription)
          : stageDescription;
        const showInvitationNote = !failedPreparation && !reportButton && preparationStatus !== 'report_ready' &&
          (!scopedStage || preparationStatus === 'assigned' || checkInvitation) && invitationNote;
        const previousReceipt = !failedPreparation && separateReceipt && (receiptRef
          ? 'Отправка по другой оценке (' + receiptRef + ') · ' + invitationMessage(saved, { compact: true })
          : 'Не удалось подтвердить, к какой оценке относится отправка.');
        const priorInvitationInCard = failedPreparation && separateReceipt;
        const unboundRegistration = priorInvitationInCard && !receiptRef
          ? ({ registered: 'Завершена', pending: 'Ожидается' })[item.registration_status] || 'Статус не подтверждён'
          : '';
        const reviewOrganization = invitation.next_action === 'review_organization' && (showInvitationNote || checkInvitation)
          ? '<button type="button" data-action="review-invitation-organization">Проверить сведения организации</button>' : '';
        const extraActions = [checkInvitation, send, assign, revoke, cancelButton, reviewOrganization]
          .filter((action) => action && action !== primary).join('');
        const actions = failedPreparation ? checkPreparationButton
          : reportButton || primary + (extraActions ? renderMemberMenu(extraActions, 'Действия для ' + participantName) : '');

        const compactStageMarkup = '<div class="admin-organization-member-stage"><strong class="admin-organization-current-stage' +
          (critical || delivery === 'failed' && invitationStage ? ' is-critical' : '') + '">' +
          escapeHtml(invitationStage || currentStage) + '</strong>' +
          (showInvitationNote ? '<span class="admin-organization-member-invitation">' + escapeHtml(invitationNote) + '</span>' : '') +
          (previousReceipt ? '<span class="admin-organization-member-invitation">' + escapeHtml(previousReceipt) + '</span>' : '') +
          ((!invitationStage || !showInvitationNote) ? '<span>' + escapeHtml(invitationStage && send
            ? 'Отправьте участнику письмо со ссылкой для входа.' : stageDescription) + '</span>' : '') + '</div>';
        // An active link can still be resent from its row. A bulk send targets new or failed invitations.
        const canInviteInBatch = Boolean(canSend && (linkClosed || ['not_attempted', 'failed'].includes(delivery)));
        batchInvite ||= canInviteInBatch;
        batchAssign ||= canAssignMember;
        const bulkFor = [canInviteInBatch && 'invite', canAssignMember && 'assign'].filter(Boolean).join(' ');
        const selection = bulkFor
          ? '<label class="admin-organization-member-select"><input type="checkbox" name="invitation_email" value="' +
            escapeHtml(email) + '" data-user-id="' + Number(item.user_id) + '" data-bulk-for="' + bulkFor +
            '" aria-label="Выбрать ' + escapeHtml(participantName) + '"></label>'
          : '';
        const assignmentBlocked = assignmentCandidate && !canAssign && assignmentHelp;
        const invitationBlocked = invitationCandidate && !selectedAssessmentRef;
        const actionHelp = assignmentBlocked
          ? '<details class="admin-member-action-help"><summary>' + (invitationBlocked
            ? 'Приглашение и назначение недоступны' : 'Назначение недоступно') + '</summary>' + assignmentHelp + '</details>'
          : '';
        const name = '<button type="button" class="admin-organization-member-name" data-action="open-member-card" data-user-id="' +
          Number(item.user_id) + '" data-participant-name="' + escapeHtml(participantName) + '" data-email="' + escapeHtml(email) +
          '" data-position="' + escapeHtml(details) + '" data-stage="' + escapeHtml(invitationStage || currentStage) +
          '" data-stage-description="' + escapeHtml(cardDescription) + '" data-assignment-history="' +
          escapeHtml(assignmentHistory) + '" data-admission="' + escapeHtml(item.admission_status === 'denied' ? 'Запрещён' : 'Разрешён') +
          '" data-invitation-info="' + escapeHtml(JSON.stringify(priorInvitationInCard ? saved : invitation)) +
          '" data-invitation-assessment="' + escapeHtml(priorInvitationInCard ? receiptRef : selectedAssessmentRef) +
          '" data-invitation-registration="' + escapeHtml(unboundRegistration) +
          '" data-assignment-id="' + escapeHtml(scopedStage?.assignment_id) + '" data-assessment-ref="' + escapeHtml(selectedAssessmentRef) +
          '" data-assessment-program-id="' + programId + '" data-assessment-label="' + escapeHtml(selectedAssessmentLabel) +
          '">' + escapeHtml(participantName) + '</button>';
        return (
          '<article class="admin-organization-member" data-member-user-id="' + Number(item.user_id) + '">' +
          '<div class="admin-organization-member-main"><div class="admin-organization-member-name-line">' +
          selection + name + '</div><span class="admin-organization-member-email">' + escapeHtml(email) + '</span>' +
          (details ? '<span class="admin-organization-member-position">' + escapeHtml(details) + '</span>' : '') +
          issueButton +
          '</div>' + compactStageMarkup + '<div class="admin-organization-member-actions">' + actions + '</div>' +
          actionHelp + '</article>'
        );
      })
      .join('') + '</div>';
  return { markup, batchInvite, batchAssign };
};

const findOrganizationMember = (organizationId, userId) =>
  organizationById(organizationId)?.members?.find((item) => Number(item.user_id) === Number(userId));

export const mountAdminMemberAssessment = (dialog, organizationId, trigger, { checkOnOpen, confirmCancellation }) => {
  const { userId, assignmentId, assessmentRef, assessmentProgramId } = trigger.dataset;
  const programId = Number(assessmentProgramId || 0);
  const member = () => findOrganizationMember(organizationId, userId);
  const stageFor = (item) => assessmentStageForProgram(item, assessmentRef, organizationById(organizationId)?.assessment_program);
  const epoch = state.identityEpoch;
  const viewGeneration = assignmentViewGeneration;
  const isViewCurrent = () => dialog.open && epoch === state.identityEpoch && state.currentScreen === 'admin-organizations' &&
    Number(selectedOrganizationId) === organizationId && assignmentViewGeneration === viewGeneration;
  const isCurrent = () => isViewCurrent() && getSelectedAdminOrganizationAssessment(organizationId) === assessmentRef &&
    connectedProgramId(organizationId) === programId;
  const isOriginalAssignment = (item) => item && String(stageFor(item)?.assignment_id ?? '') === assignmentId;
  const incident = dialog.querySelector('[data-card-incident]');
  const lastStage = incident.querySelector('[data-card-last-stage]');
  const caseLine = incident.querySelector('[data-card-case]');
  const caseNumber = caseLine.querySelector('code');
  const caseHint = incident.querySelector('[data-card-case-hint]');
  const check = incident.querySelector('[data-card-check]');
  const copy = incident.querySelector('[data-card-copy]');
  const cancel = dialog.querySelector('[data-card-cancel-assignment]');
  const feedback = dialog.querySelector('[data-card-check-feedback]');
  const technical = dialog.querySelector('[data-card-technical]');
  const profile = dialog.querySelector('[data-card-profile]');
  const start = dialog.querySelector('[data-card-start]');
  const stageLabel = dialog.querySelector('[data-card-stage]');
  const description = dialog.querySelector('[data-card-description]');
  const resultCheck = document.createElement('button');
  const resultOpen = document.createElement('button');
  resultCheck.type = resultOpen.type = 'button';
  resultCheck.className = resultOpen.className = 'ghost-button hidden';
  resultCheck.textContent = 'Проверить состояние';
  resultCheck.hidden = resultOpen.hidden = true;
  dialog.querySelector('[data-card-actions]').append(resultCheck, resultOpen);
  let checking = false;

  const update = (stage) => {
    const model = observedPreparation(stage);
    const canCheck = canCheckPreparation(stage);
    const failed = preparationFailed(stage);
    const reference = failed ? model?.reference || '' : '';
    const hasKnownStage = Boolean(model?.stage_label && model.stage_started_at && model.stage_code !== null);
    incident.hidden = !canCheck && !reference;
    check.hidden = !canCheck;
    resultCheck.hidden = stage?.status !== 'collection_closed' || stage.action !== 'open_processing';
    resultOpen.hidden = stage?.status !== 'collection_closed' || !stage.report_id || stage.report_access !== 'customer';
    resultCheck.classList.toggle('hidden', resultCheck.hidden);
    resultOpen.classList.toggle('hidden', resultOpen.hidden);
    resultOpen.textContent = ['insufficient', 'without_score'].includes(stage?.result_summary?.kind)
      ? 'Открыть пояснение' : 'Открыть отчёт';
    lastStage.hidden = !hasKnownStage;
    lastStage.textContent = lastStage.hidden ? '' : 'Последний подтверждённый этап · ' + model.stage_label;
    caseNumber.textContent = reference;
    caseLine.hidden = caseHint.hidden = copy.hidden = !reference;
    cancel.hidden = !assignmentId || !failed || stage?.can_cancel !== true;
    profile.textContent = stage?.profile_readiness?.status === 'ready' ? 'Заполнены' :
      stage?.profile_readiness?.status === 'blocked' ? 'Требуют уточнения' : 'Нет подтверждённых сведений';
    start.textContent = stage?.start_accepted === true || stage?.start_readiness?.can_start === true || stage?.code === 'ready_to_start' ? 'Подтверждён' :
      stage?.code === 'start_blocked' || (stage?.runtime_kind !== 'assessment' && stage?.start_readiness?.can_start === false) ? 'Заблокирован' : 'Нет подтверждённых сведений';
    technical.hidden = !model;
    if (model) renderPreparation(technical, model, { readError: organizationsReadStale });
  };

  const initial = member();
  if (isOriginalAssignment(initial)) update(stageFor(initial));
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(caseNumber.textContent);
      feedback.textContent = 'Номер скопирован.';
    } catch {
      feedback.textContent = 'Не удалось скопировать номер.';
    }
  });
  const showChangedAssignment = () => {
    if (incident.contains(document.activeElement) || document.activeElement === cancel) dialog.querySelector('.dialog-close')?.focus();
    incident.hidden = cancel.hidden = technical.hidden = resultOpen.hidden = resultCheck.hidden = true;
    resultOpen.classList.add('hidden');
    resultCheck.classList.add('hidden');
    feedback.textContent = 'Назначение изменилось. Откройте карточку заново.';
  };
  const checkState = async (control = check) => {
    if (checking || control.hidden || !isViewCurrent()) return;
    if (!isCurrent() || !isOriginalAssignment(member())) {
      showChangedAssignment();
      return;
    }
    checking = true;
    control.setAttribute('aria-disabled', 'true');
    cancel.disabled = true;
    feedback.textContent = 'Проверяем состояние…';
    const refreshed = await refreshAdminOrganizationsSafely({ isCurrent });
    checking = false;
    control.removeAttribute('aria-disabled');
    cancel.disabled = false;
    if (!isViewCurrent()) return;
    const current = member();
    if (!isCurrent() || !isOriginalAssignment(current)) {
      showChangedAssignment();
      return;
    }
    const stage = stageFor(current);
    const view = assessmentStageView(stage, Boolean(stage) && current.assessment_assignments?.includes(assessmentRef));
    const focusWasOnCheck = document.activeElement === control;
    stageLabel.textContent = view.label;
    description.textContent = view.description;
    update(stage);
    feedback.textContent = refreshed ? 'Состояние обновлено.' : 'Не удалось обновить состояние. Показаны последние полученные сведения.';
    if (control.hidden && focusWasOnCheck) {
      (resultOpen.hidden ? dialog.querySelector('.dialog-close') : resultOpen)?.focus();
    }
  };
  check.addEventListener('click', () => void checkState());
  resultCheck.addEventListener('click', () => void checkState(resultCheck));
  resultOpen.addEventListener('click', async () => {
    const { openReport } = await import('../report.js');
    if (!isCurrent() || !isOriginalAssignment(member())) return;
    const stage = stageFor(member());
    if (resultOpen.hidden || !stage?.report_id || stage.report_access !== 'customer') return;
    const managementNavigation = { ...saveAdminOrganizationsNavigation(), memberCard: {
      userId: Number(userId), assignmentId: stage.assignment_id, assessmentId: stage.assessment_id, programId,
    } };
    dialog.close();
    openReport({ m8AssessmentId: stage.assessment_id, m8ReportId: stage.report_id,
      returnTarget: 'admin-organizations', customerAccess: true, managementNavigation });
  });
  cancel.addEventListener('click', () => {
    confirmCancellation(cancel, () => {
      if (!isViewCurrent()) return;
      const current = member();
      if (!isCurrent() || !isOriginalAssignment(current)) {
        showChangedAssignment();
        return;
      }
      if (checking || cancel.hidden || stageFor(current)?.can_cancel !== true) return;
      dialog.close();
      operationAnchor = { identity: currentIdentityKey(), organizationId, selector: '[data-admin-view="people"]' };
      return cancelAdminOrganizationAssessment(organizationId, Number(assignmentId), assessmentRef, programId);
    });
  });
  if (checkOnOpen) void checkState();
};

const restoreMemberMenuFocus = ({ control, wasOpen }) => {
  const previousMenu = control.closest('.admin-organization-member-menu');
  const previousRow = previousMenu.closest('[data-member-user-id]');
  const organizationId = previousRow.closest('[data-organization-id]').dataset.organizationId;
  const row = adminOrganizationsList.querySelector(
    '[data-organization-id="' + CSS.escape(organizationId) + '"] ' +
    '[data-member-user-id="' + CSS.escape(previousRow.dataset.memberUserId) + '"]',
  );
  const cardButton = row?.querySelector('[data-action="open-member-card"]');
  const menu = row?.querySelector('.admin-organization-member-menu');
  const previousAssessment = previousRow.querySelector('[data-action="open-member-card"]').dataset.invitationAssessment;
  const item = menu && wasOpen && previousAssessment === cardButton?.dataset.invitationAssessment
    ? [...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')].find((candidate) => candidate.isEqualNode(control))
    : null;
  if (item) menu.open = true;
  (item || menu?.querySelector('summary') || cardButton)?.focus({ preventScroll: true });
};

const renderAdminOrganizationAccount = (organizationName, isSuperadmin = false) => {
  const summary = document.getElementById('admin-organizations-account-name');
  if (!summary) return;
  const fullName = state.pendingUser?.full_name?.trim().replace(/\s+/g, ' ');
  const name = fullName || state.pendingUser?.email?.trim() || 'Аккаунт';
  summary.setAttribute('aria-label', 'Меню аккаунта: ' + name + (isSuperadmin ? ' · Суперадминистратор' : ''));
  summary.title = name;
  summary.querySelector('.org-admin-account-name').textContent = name;
  summary.querySelector('.org-admin-account-avatar').dataset.initials = buildInitials(name);
  summary.querySelector('.platform-account-role').textContent = isSuperadmin ? 'Суперадминистратор' : '';
  document.getElementById('admin-organizations-menu-name').textContent = name;
  document.getElementById('admin-organizations-menu-role').textContent = isSuperadmin ? 'Суперадминистратор платформы'
    : organizationName ? 'Администратор ' + organizationName : 'Администратор';
};

const registry = document.getElementById('platform-org-registry');
const registryQuery = document.getElementById('platform-org-query');
const registryFilter = document.getElementById('platform-org-filter');
const registryRows = document.getElementById('platform-org-rows');
const registryCount = document.getElementById('platform-org-count');
const organizationPageUrl = (id) => '/?screen=admin-organizations&org=' + Number(id);
const platformOrganizationLink = (id, view, anchor = '') =>
  ' href="' + organizationPageUrl(id) + (view === 'card' ? '' : '&amp;view=' + view) +
  (anchor ? '#' + anchor : '') + '" data-platform-org-view="' + view + '" data-org-id="' + id + '"' +
  (view === 'admins' ? ' data-org-admins' : '');
const platformOrganizationTabs = (id, view) =>
  '<nav class="platform-org-card-nav" aria-label="Разделы организации">' +
  [['card', 'Обзор'], ['admins', 'Администраторы'], ['history', 'Журнал и операции']].map(([target, label]) =>
    '<a' + platformOrganizationLink(id, target) + (view === target ? ' aria-current="page"' : '') + '>' + label + '</a>',
  ).join('') + '</nav>';
const preparationProblemsUrl = (id) => '/?screen=admin-platform-problems&org=' + Number(id);
const problemQuantity = new Intl.PluralRules('ru');
const problemCount = (id) => {
  if (preparationProblemCounts === null) return '—';
  const count = preparationProblemCounts.get(Number(id)) || 0;
  const noun = { one: 'проблема', few: 'проблемы', many: 'проблем' };
  return count ? count + ' ' + noun[problemQuantity.select(count)] : 'Нет проблем';
};
const updateProblemCount = (element) => {
  const count = problemCount(element.dataset.orgProblemCount);
  const label = element.dataset.problemLabel;
  const accessibleCount = count === '—' ? 'Количество проблем недоступно' : count;
  element.textContent = label ? count : accessibleCount;
  if (label) {
    element.setAttribute('aria-label', label + '. ' + accessibleCount);
  }
};
const renderPreparationProblemCounts = () => {
  adminOrganizationsPanel.querySelectorAll('[data-org-problem-count]').forEach(updateProblemCount);
};
const organizationStateBadge = (org) => '<span class="platform-org-state' + (org.is_active === false ? ' is-inactive' : '') +
  '">' + (org.is_active === false ? 'Неактивна' : 'Активна') + '</span>';

const renderPlatformOrganizationProgram = (org, publishedPrograms) => {
  const id = Number(org.id);
  const program = organizationProgramState(id);
  const current = org.assessment_program;
  return '<section class="platform-org-summary-panel"><h3>Программа оценки</h3>' +
    '<form class="admin-organization-inline-form admin-organization-program-form" data-action="connect-assessment-program">' +
    programConnectionStateMarkup(id, current) +
    (program.status === 'unknown' ? '<button type="button" class="text-button" data-action="check-program-connection">Проверить состояние подключения</button>' : '') +
    (org.is_active !== false ? '<label><span>Опубликованная версия</span><select name="program_definition_id" required>' +
    '<option value="">Выберите опубликованную версию</option>' + publishedPrograms.map((version) =>
      '<option value="' + Number(version.id) + '"' +
      (Number(current?.program_definition_id) === Number(version.id) ? ' selected' : '') + '>' +
      'Версия ' + escapeHtml(version.version) + ' · ' + escapeHtml(version.name) + programLength(version) + '</option>').join('') +
    '</select></label><button class="primary-button compact-primary" type="submit"' +
    (pendingProgramConnection(id)?.awaitingRead || !publishedPrograms.length ? ' disabled' : '') + '>Подключить</button>' +
    (current ? '<p class="platform-org-note">При смене версии новые назначения используют её. Прежние оценки сохраняют свои снимки.</p>'
      : '<p class="platform-org-note">Подключите опубликованную программу для назначения участников.</p>')
      : '<p class="platform-org-note">Восстановите организацию, чтобы подключить программу.</p>') +
    '</form>' + (program.status === 'confirmed' && current?.program_definition_id ?
      '<p><a class="text-link" href="' + escapeHtml(checksUrl({ profile: 'assessment', release: current.program_definition_id })) +
      '">Проверить версию программы</a></p>' : '') + '</section>';
};

const renderPlatformOrganizationOverview = (org, publishedPrograms) => {
  const id = Number(org.id);
  return '<div class="platform-org-summary" id="platform-org-overview" tabindex="-1">' +
    '<div class="platform-org-pair">' + renderPlatformOrganizationProgram(org, publishedPrograms) +
    '<section class="platform-org-summary-panel"><h3>Администраторы</h3><p>' +
    ((org.admins || []).map((admin) => escapeHtml(admin.full_name || admin.email)).join(', ') || 'Администраторов пока нет') +
    '</p><div><a class="text-link"' + platformOrganizationLink(id, 'admins') + '>Управлять доступом</a></div></section></div>' +
    '<section class="platform-org-summary-panel"><div class="platform-org-summary-heading"><h3>Проблемы организации</h3>' +
    '<a class="text-link" href="' + escapeHtml(preparationProblemsUrl(id)) + '">Открыть список</a></div>' +
    '<p data-org-problem-count="' + id + '"></p></section>' +
    '<section class="platform-org-summary-panel"><h3>Доступ к отчётам и анкете</h3><p>Опубликованные отчёты за всё время: <strong>' +
    (Number.isSafeInteger(org.reports_count) ? org.reports_count : 'нет данных') + '</strong>.</p>' +
    '<p class="platform-org-note">Анкету загружает администратор в своём кабинете. Чтобы помочь с анкетой, ' +
    (org.is_active !== false ? '<a class="text-link"' + platformOrganizationLink(id, 'admins', 'platform-org-add-admin') +
      '>добавьте сотрудника вашей команды</a>' : 'после восстановления добавьте сотрудника вашей команды') +
    ' по его именной рабочей почте.</p></section>' +
    '<div><a class="ghost-button compact-ghost danger platform-org-purge-link"' +
    platformOrganizationLink(id, 'history', 'org-purge-heading') + '>Удалить организацию</a></div></div>';
};

const mountOrganizationAccountActions = (root, org, available, previousHistory) => {
  const members = org.members || [];
  const people = new Map([...(org.admins || []), ...members]
    .filter((person) => Number(person.user_id) && person.email)
    .map((person) => [person.email.toLowerCase(), person]));
  const support = (person) => {
    const email = escapeHtml(person.email);
    const stage = assessmentStageForProgram(person, org.assessment_program?.assignment_ref, org.assessment_program);
    return (person.has_password === true ? '<button type="button" class="ghost-button compact-ghost" ' +
      'data-action="reset-member-password" data-value="' + email + '">Сбросить пароль</button>' : '') +
      (Number(person.issue_count) > 0 ? '<button type="button" class="ghost-button compact-ghost" ' +
        'data-action="open-organization-account-appeals" data-user-id="' + Number(person.user_id) +
        '" data-value="' + escapeHtml(person.full_name || person.email) + '">Открыть обращения</button>' : '') +
      renderMemberReportButton(stage, true);
  };
  const panels = [
    ['purge', 'Удаление человека и его аккаунта', 'Введите точную почту участника или администратора этой организации.',
      (person) => renderAccountPurgeButton(person, { available })],
    ['support', 'Поддержка аккаунта', 'Введите точную почту сотрудника этой организации.', support],
  ];
  for (const [key, title, help, actions] of panels) {
    const details = document.createElement('details');
    details.className = 'org-history-details';
    details.dataset.orgAccountActions = key;
    details.innerHTML = '<summary>' + title + '</summary><p>' + help + '</p>' +
      '<label>Рабочая почта<input type="search" inputmode="email" maxlength="254" autocomplete="off"></label>' +
      '<div data-org-account-result aria-live="polite"></div>';
    const old = previousHistory?.querySelector('[data-org-account-actions="' + key + '"]');
    const query = details.querySelector('input');
    const result = details.querySelector('[data-org-account-result]');
    if (old) {
      details.open = old.open;
      query.value = old.querySelector('input').value;
    }
    const update = () => {
      const email = query.value.trim().toLowerCase();
      const person = people.get(email);
      if (!person) {
        result.textContent = email.includes('@') ? 'Аккаунт с такой почтой не найден в этой организации.' : '';
        return;
      }
      result.innerHTML = '<p><strong>' + escapeHtml(person.full_name || person.email) + '</strong></p><div class="org-history-actions">' +
        (actions(person) || '<p>Действия для этого аккаунта недоступны.</p>') + '</div>';
    };
    root.append(details);
    query.addEventListener('input', update);
    update();
  }
};

const renderOrganizationRegistry = () => {
  if (!registryRows || !state.adminOrganizations?.is_superadmin) return;
  const query = registryQuery.value.trim().toLocaleLowerCase('ru');
  const filter = registryFilter.value;
  const organizations = state.adminOrganizations.items || [];
  const items = organizations.map((org, index) => ({ org, hue: index % 3 })).filter(({ org }) =>
    (!filter || (org.is_active === false ? 'inactive' : 'active') === filter) &&
    (org.name + ' ' + org.code).toLocaleLowerCase('ru').includes(query));
  const focused = registryRows.contains(document.activeElement) ? document.activeElement : null;
  registryRows.innerHTML = items.map(({ org, hue }) => {
    const id = Number(org.id);
    const program = organizationProgramState(id);
    const name = escapeHtml(org.name);
    const badge = escapeHtml(Array.from(org.name.match(/«([^»]+)/u)?.[1] || org.name)[0]?.toLocaleUpperCase('ru'));
    const programText = program.status === 'confirmed' ? program.program.program_name + ' · версия ' + program.program.program_version
      : program.status === 'absent' ? 'Не подключена' : 'Подключение не подтверждено';
    return '<tr><th scope="row"><span class="platform-org-name"><span class="platform-org-symbol hue-' + hue + '" aria-hidden="true">' + badge +
      '</span><span><a class="text-link"' + platformOrganizationLink(id, 'card') + '>' + name + '</a><small>' + escapeHtml(org.code) +
      '</small></span></span></th><td data-label="Статус">' + organizationStateBadge(org) +
      '</td><td data-label="Программа">' + escapeHtml(programText) +
      '</td><td data-label="Администраторы"><a class="text-link"' + platformOrganizationLink(id, 'admins') +
      ' aria-label="Администраторы · ' + name + ' · ' + (org.admins?.length || 0) + '">' +
      (org.admins?.length || 0) + '</a></td><td data-label="Проблемы"><a class="text-link" href="' +
      escapeHtml(preparationProblemsUrl(id)) + '" data-org-problem-count="' + id + '" data-problem-label="Проблемы · ' + name +
      '"></a></td></tr>';
  }).join('') || '<tr><td colspan="5" class="platform-org-empty"><strong>Организации не найдены</strong><p>' +
    (query || filter ? 'Измените название, код или фильтр статуса.' : 'Создайте первую организацию.') + '</p></td></tr>';
  registryCount.textContent = 'Найдено организаций: ' + items.length;
  registryRows.querySelectorAll('[data-org-problem-count]').forEach(updateProblemCount);
  if (focused && document.activeElement === document.body) {
    [...registryRows.querySelectorAll('a')].find((link) => link.getAttribute('href') === focused.getAttribute('href'))
      ?.focus({ preventScroll: true });
  }
};
registryQuery?.addEventListener('input', renderOrganizationRegistry);
registryFilter?.addEventListener('change', renderOrganizationRegistry);

const loadPreparationProblemCounts = async (isCurrent) => {
  preparationProblemCountRead?.abort();
  const controller = new AbortController();
  preparationProblemCountRead = controller;
  const { signal } = controller;
  const counts = new Map();
  let before = null;
  try {
    do {
      const response = await fetch('/users/admin/support/preparation' + (before === null ? '' : '?before=' + before),
        { credentials: 'same-origin', cache: 'no-store', signal });
      const data = await readApiResponse(response, 'Не удалось прочитать проблемы организаций.');
      if (!isCurrent() || signal.aborted || !Array.isArray(data?.items)) return;
      for (const item of data.items) {
        const id = Number(item.organization_id);
        if (id > 0) counts.set(id, (counts.get(id) || 0) + 1);
      }
      const next = data.next_before;
      if (next !== null && (!Number.isSafeInteger(next) || next <= 0 || (before !== null && next >= before))) return;
      before = next;
    } while (before !== null);
    preparationProblemCounts = counts;
    renderPreparationProblemCounts();
  } catch { /* The queue link is available even if its case count cannot be read. */ }
  finally {
    if (preparationProblemCountRead === controller) preparationProblemCountRead = null;
  }
};

adminOrganizationsPanel?.addEventListener('click', (event) => {
  const link = event.target.closest('a[data-platform-org-view]');
  if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
      !state.adminOrganizations?.is_superadmin) return;
  event.preventDefault();
  if (link.getAttribute('aria-current') === 'page') return;
  const view = link.dataset.platformOrgView;
  const anchor = link.hash.slice(1);
  if (link.dataset.orgId) {
    selectAdminOrganization(link.dataset.orgId, { view, anchor });
  } else {
    captureAdminOrganizationsDraft();
    assignmentViewGeneration += 1;
    clearProgramConnectionFeedback();
    setStatus('');
    platformOrganizationView = view;
    syncUrlState('admin-organizations', { organizationView: view });
    renderAdminOrganizations();
  }
  const target = anchor || { admins: 'platform-org-admins-heading', history: 'org-history-heading' }[view];
  (document.getElementById(target) || adminOrganizationsTitle)?.focus();
});

const setActivePlatformSection = (section, isSuperadmin) => {
  adminOrganizationsPanel.dataset.superadmin = String(isSuperadmin);
  adminOrganizationsPanel.querySelectorAll('[data-platform-section]').forEach((link) => {
    if (isSuperadmin && link.dataset.platformSection === section) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
};

const showAdminOrganizationsPanel = () => {
  if (adminOrganizationsPanel.classList.contains('hidden')) {
    hideAllPanels();
    adminOrganizationsPanel.classList.remove('hidden');
  }
};

export const renderAdminOrganizations = () => {
  if (state.currentScreen.startsWith('admin-platform-')) return;
  restoreManagementSelection();
  const data = state.adminOrganizations;
  if (!adminOrganizationsList) return;
  const organizations = Array.isArray(data?.items) ? data.items : [];
  clearInaccessibleOrganizationState(organizations);
  const isSuperadmin = Boolean(data?.is_superadmin ?? state.adminDashboard?.is_superadmin);
  const isHistory = isSuperadmin && platformOrganizationView === 'history';
  const isOrganizationView = isSuperadmin && ['card', 'admins', 'history'].includes(platformOrganizationView);
  const selectedOrganization = organizations.find((org) => Number(org.id) === Number(selectedOrganizationId))
    || (isOrganizationView ? null
      : organizations.find((org) => org.is_active !== false) || organizations[0]);
  const nextOrganizationId = selectedOrganization ? Number(selectedOrganization.id) : null;
  clearOtherSelfParticipation(nextOrganizationId);
  selectedOrganizationId = nextOrganizationId;
  const view = managementCopy[organizationViews.get(selectedOrganizationId) || 'people'];
  renderAdminOrganizationAccount(selectedOrganization?.name, isSuperadmin);
  const showingCreate = isSuperadmin && data && platformOrganizationView === 'create';
  const showingCard = isOrganizationView && selectedOrganization;
  const showingRegistry = isSuperadmin && !showingCreate && !showingCard;
  if (adminOrganizationsTitle) adminOrganizationsTitle.textContent = showingCreate ? 'Создать организацию' :
    showingCard ? selectedOrganization.name : isSuperadmin ? 'Организации' : view.title;
  if (adminOrganizationsSubtitle) adminOrganizationsSubtitle.textContent = showingCreate
    ? 'После создания можно подключить программу и добавить администратора.' : showingCard
      ? 'Код организации · ' + selectedOrganization.code : isSuperadmin
        ? 'Программы оценки, администраторы и проблемы организаций.' : view.subtitle;
  const stateBadge = adminOrganizationsPanel.querySelector('[data-platform-org-state]');
  if (stateBadge) stateBadge.innerHTML = showingCard ? organizationStateBadge(selectedOrganization) : '';
  const physicalPurgeAvailable = Boolean(data?.physical_purge_available);
  const purgePreviewAvailable = Boolean(data?.purge_preview_available);
  const actorId = Number(currentIdentityKey());
  const identityEpoch = state.identityEpoch;
  const isCurrent = () => Number(currentIdentityKey()) === actorId && state.identityEpoch === identityEpoch &&
    state.adminOrganizations?.is_superadmin === true;
  const onPurged = (id) => {
    if (!isCurrent()) return;
    state.adminOrganizations.items = state.adminOrganizations.items.filter((item) => Number(item.id) !== id);
    persistAssessmentContext();
    if (state.currentScreen !== 'admin-organizations') return;
    if (Number(selectedOrganizationId) === id && platformOrganizationView !== 'registry') {
      platformOrganizationView = 'registry';
      syncUrlState('admin-organizations', { replace: true });
    } else if (platformOrganizationView !== 'registry') {
      return;
    }
    renderAdminOrganizations();
    setStatus('Полное удаление организации подтверждено квитанцией.', 'success', null);
  };
  const pendingOrganizations = isSuperadmin ? pendingOrganizationPurges(actorId) : [];
  const organizationPurgeRecoveryMarkup = pendingOrganizations.map((command) =>
    '<section class="platform-org-summary-panel" data-org-purge-recovery="' + command.organizationId +
    '"><h3>Удаление организации · ' +
    escapeHtml(command.organizationName || organizationById(command.organizationId)?.name || '№ ' + command.organizationId) +
    '</h3><div></div></section>',
  ).join('');
  const pendingPurges = pendingAdminAccountPurges();
  const purgeRecoveryMarkup = pendingPurges.length ? '<section class="card card--inset admin-purge-recovery" role="status">' +
    '<h3>Проверка полного удаления</h3><p>Исход подтверждённой операции пока не установлен. ' +
    'Проверьте результат той же операции перед другими действиями с аккаунтом.</p>' +
    pendingPurges.map((operation) => '<div class="admin-account-row"><span>' + escapeHtml(operation.email) +
      '</span><button class="ghost-button compact-ghost" type="button" data-action="recover-purge-account" data-user-id="' +
      operation.targetUserId + '">Проверить результат удаления</button></div>').join('') + '</section>' : '';
  const staleMarkup = organizationsReadStale ? '<div class="form-status error" role="status" data-organizations-stale>' +
    '<strong>' + (data ? 'Показано последнее подтверждённое состояние.' : 'Реестр организаций недоступен.') + '</strong> ' +
    escapeHtml(organizationsReadStaleReason) +
    ' <button type="button" class="text-button" data-action="refresh-admin-organizations">Обновить безопасно</button></div>' : '';
  setActivePlatformSection('organizations', isSuperadmin);
  const problems = document.getElementById('platform-problems');
  problems?.classList.add('hidden');
  problems?.replaceChildren();
  document.getElementById('platform-checks')?.classList.add('hidden');
  adminOrganizationsPanel.querySelector('.admin-organizations-shell')?.classList.remove('hidden');
  document.querySelector('[data-admin-area="assessment"]')?.classList.toggle('hidden', isSuperadmin);
  document.getElementById('admin-organization-create-form')?.closest('section')?.classList.toggle('hidden', !showingCreate);
  adminOrganizationsPanel.querySelector('.admin-organizations-hero [data-platform-org-view="create"]')?.classList.toggle('hidden', !showingRegistry || !data);
  const breadcrumb = adminOrganizationsPanel.querySelector('.platform-org-breadcrumb');
  breadcrumb?.classList.toggle('hidden', !showingCreate && !showingCard);
  if (breadcrumb) breadcrumb.querySelector('[data-platform-org-location]').textContent = showingCreate ? 'Создание' : selectedOrganization?.name || '';
  registry?.classList.toggle('hidden', !showingRegistry || !data);
  if (showingRegistry && data) renderOrganizationRegistry();
  const listCard = adminOrganizationsList.closest('.admin-organizations-list-card');
  listCard?.classList.toggle('hidden', showingCreate || (showingRegistry && !staleMarkup && !purgeRecoveryMarkup && !organizationPurgeRecoveryMarkup));
  document.querySelector('.admin-organization-picker')?.classList.toggle('hidden', isSuperadmin || organizations.length <= 1);
  if (showingCreate || showingRegistry) {
    adminOrganizationsList.innerHTML = showingRegistry ? organizationPurgeRecoveryMarkup + purgeRecoveryMarkup + staleMarkup : '';
    if (showingRegistry) for (const command of pendingOrganizations) {
      mountOrganizationPurgeRecovery(adminOrganizationsList.querySelector('[data-org-purge-recovery="' +
        command.organizationId + '"] > div'), command, {
        isCurrent, onPurged, allowRetry: physicalPurgeAvailable && purgePreviewAvailable,
      });
    }
    if (showingCreate) showOrganizationCreateAttempt();
    return;
  }
  if (!organizations.length) {
    if (adminOrganizationSelect) adminOrganizationSelect.innerHTML = '<option value="">Нет организаций</option>';
    adminOrganizationsList.innerHTML = purgeRecoveryMarkup + staleMarkup + '<p class="report-empty-state">' + (isSuperadmin
      ? 'Организации пока не созданы.'
      : 'Закреплённая организация недоступна или доступ отозван. Обратитесь к администратору платформы.') + '</p>';
    return;
  }
  const pendingInvitations = pendingInvitationOperations().filter((operation) =>
    operation.organizationId === Number(selectedOrganizationId));
  const invitationRecoveryMarkup = pendingInvitations.length
    ? '<section class="card card--inset admin-invitation-recovery" role="status"><h3>Проверка приглашений</h3>' +
      '<p>Исход предыдущей отправки ещё не подтверждён. Проверьте ту же операцию.</p>' +
      pendingInvitations.map((operation) => {
        const previousScope = !isSuperadmin && operation.assignmentRef !== organizationProgramState(operation.organizationId).assessmentRef;
        return '<div class="admin-account-row"><span>' +
          escapeHtml(operation.emails.map((email) => participantLabel(operation.organizationId, { email })).join(', ')) +
          '</span><button class="ghost-button compact-ghost" type="button" data-action="recover-member-invitation" data-request-key="' +
          escapeHtml(operation.requestKey) + '"' + (previousScope ? ' data-receipt-only' : '') + '>' +
          (isSuperadmin ? 'Проверить исход' : previousScope ? 'Проверить прежнюю попытку' : 'Восстановить отправку') +
          '</button></div>';
      }).join('') + '</section>' : '';
  if (showingCard) {
    const id = Number(selectedOrganization.id);
    const previousHistory = adminOrganizationsList.querySelector('[data-organization-id="' + id + '"] .organization-history');
    const page = isHistory ? '<div class="platform-org-summary organization-history"></div>'
      : platformOrganizationView === 'admins' ? renderOrganizationAdmins(selectedOrganization)
        : renderPlatformOrganizationOverview(selectedOrganization, selectablePrograms(data));
    adminOrganizationsList.innerHTML = staleMarkup +
      '<article class="admin-organization-card" data-organization-id="' + id + '">' +
      platformOrganizationTabs(id, platformOrganizationView) + page +
      (isHistory ? invitationRecoveryMarkup + purgeRecoveryMarkup : '') + '</article>';
    if (isHistory) {
      const history = adminOrganizationsList.querySelector('.organization-history');
      mountOrganizationHistory(history, selectedOrganization, {
        actorId, isCurrent, onPurged, purgePreviewAvailable, physicalPurgeAvailable,
        isAvailabilityVisible: () => state.currentScreen === 'admin-organizations' &&
          platformOrganizationView === 'history' && selectedOrganizationId === id,
        onAvailability: (organizationId, isActive) => {
          const item = organizationById(organizationId);
          if (!item) return;
          item.is_active = isActive;
          persistAssessmentContext();
          if (stateBadge) stateBadge.innerHTML = organizationStateBadge(item);
        },
      });
      mountOrganizationAccountActions(history, selectedOrganization, purgePreviewAvailable, previousHistory);
    }
    renderPreparationProblemCounts();
    restoreAdminOrganizationsDraft();
    restoreProgramConnectionFeedback();
    adminOrganizationsList.querySelectorAll('form[data-action]')
      .forEach((form) => renderedFormSignatures.set(form, formSignature(form)));
    return;
  }
  if (adminOrganizationSelect) {
    adminOrganizationSelect.innerHTML = organizations
      .map(
        (org) =>
          '<option value="' + Number(org.id) + '"' +
          (Number(org.id) === Number(selectedOrganizationId) ? ' selected' : '') + '>' +
          escapeHtml(org.name) + ' · ' + escapeHtml(org.code) + (org.is_active === false ? ' — неактивна' : '') +
          '</option>',
      )
      .join('');
  }
  const preparationRoots = new Map(Array.from(adminOrganizationsList.querySelectorAll('[data-preparation-status]'), (node) => [node.dataset.preparationReferenceId, node]));
  const batchStatus = adminOrganizationsList.querySelector('[data-people-batch-status]');
  const focusedBatchStatus = batchStatus?.contains(document.activeElement) ? document.activeElement : null;
  const memberImport = adminOrganizationsList.querySelector('[data-member-import]');
  const focusedImportControl = memberImport?.contains(document.activeElement) ? document.activeElement : null;
  const focusedPreparationControl = document.activeElement?.closest?.('[data-preparation-status]') ? document.activeElement : null;
  const focusedCheckUser = document.activeElement?.matches?.('[data-action="check-member-preparation"]') ? document.activeElement.closest('.admin-organization-member')?.querySelector('[data-user-id]')?.dataset.userId : null;
  const focusedAppealControl = document.activeElement?.closest?.('[data-action="toggle-appeals-filter"], [data-action="open-member-appeals"]');
  const focusedConfirmation = document.activeElement?.matches?.('[data-organization-confirmed]');
  const focusedMenu = document.activeElement?.closest?.('.admin-organization-member-menu');
  // Replacing the list can dispatch focusout and close the old menu synchronously.
  const menuFocus = focusedMenu ? { control: document.activeElement, wasOpen: focusedMenu.open } : null;
  let confirmationToRestore;
  adminOrganizationsList.innerHTML = purgeRecoveryMarkup + invitationRecoveryMarkup + staleMarkup + organizations
    .filter((org) => Number(org.id) === Number(selectedOrganizationId))
    .map((org) => {
      const orgId = Number(org.id);
      const isActive = org.is_active !== false;
      const revisions = questionnaireRevisions.get(organizationKey(orgId)) || [];
      const currentProgram = org.assessment_program || null;
      const programState = organizationProgramState(orgId);
      const programConnectionUnverified = programState.status === 'unknown';
      const programConfirmed = programState.status === 'confirmed';
      const reportProgram = programConfirmed && currentProgram.pilot_plan_ref ? currentProgram : null;
      const connectedRef = String(currentProgram?.assignment_ref || '').trim();
      const storedRef = selectedAssessmentRefs.get(organizationKey(orgId)) || '';
      const selectedRef = connectedRef || storedRef || revisions[0]?.assignment_ref || '';
      if (programConfirmed && !storedRef) {
        // Local input before the first connection can move into its first scope.
        // A draft belonging to another program never moves.
        for (const action of ['preview-early-data', 'preview-questionnaire']) {
          const unscopedKey = organizationKey(orgId) + ':' + action + ':';
          const scopedKey = unscopedKey + connectedRef;
          if (managementDrafts.has(unscopedKey) && !managementDrafts.has(scopedKey)) {
            managementDrafts.set(scopedKey, managementDrafts.get(unscopedKey));
            managementDrafts.delete(unscopedKey);
          }
        }
      }
      if (connectedRef && storedRef !== connectedRef) {
        selectedAssessmentRefs.set(organizationKey(orgId), connectedRef);
      }
      const questionnairePreview = questionnairePreviews.get(assessmentKey(orgId, selectedRef));
      const savedRevision = (selectedRef ? revisions.find((item) => item.assignment_ref === selectedRef) : revisions[0]) || null;
      const currentRevision = questionnairePreview || savedRevision;
      const readiness = readinessForProgram(currentRevision?.readiness, currentProgram) ||
        readinessForProgram(savedRevision?.readiness, currentProgram);
      const currentReadinessMarkup = programConfirmed ? readinessMarkup(selectedRef, readiness) : '';
      const questionnaireLoadState = questionnaireLoadStates.get(organizationKey(orgId));
      const questionnaireLoadMarkup = questionnaireLoadState?.status === 'error'
        ? '<div class="admin-questionnaire-load-state error" role="alert"><span>' +
          escapeHtml(questionnaireLoadState.message) + '</span><button type="button" class="text-button" data-action="retry-questionnaire-load">Повторить</button></div>'
        : questionnaireLoadState?.status === 'loading'
          ? '<div class="admin-questionnaire-load-state" role="status">Загружаем сохранённые анкеты…</div>'
          : questionnaireLoadState?.status === 'empty'
            ? '<div class="admin-questionnaire-load-state">Для этой организации ещё нет сохранённых анкет.</div>' : '';
      const questionnaireValidation = questionnairePreview?.validation_json || {};
      const questionnaireProblems = [...(questionnaireValidation.errors || []),
        ...(questionnaireValidation.missing || [])];
      const activeView = organizationViews.get(orgId) || 'people';
      const allowedRoles = Array.isArray(currentProgram?.roles) ? currentProgram.roles : [];
      const roleCapabilities = Array.isArray(currentProgram?.role_capabilities)
        ? currentProgram.role_capabilities : allowedRoles.map((role) => ({ ...role, is_available: true }));
      const publishedRevision = revisions.find((item) => item.assignment_ref === selectedRef && item.effective_confirmed);
      const questionnaireAssignment = programConfirmed
        ? questionnaireAssignmentState(questionnaireLoadState, Boolean(publishedRevision))
        : { canAssign: false, label: 'ещё не проверена для программы' };
      if (questionnaireAssignment.canAssign && publishedRevision && (questionnairePreview || currentRevision)?.status !== 'confirmed') {
        questionnaireAssignment.label = 'действует подтверждённая редакция #' +
          publishedRevision.effective_confirmed.id + '; новый черновик ещё не подтверждён';
      }
      const rolesKnown = programConfirmed && Array.isArray(currentProgram?.roles);
      const roleAvailable = rolesKnown && roleCapabilities.some((role) => role.is_available === true && Number(role.version_id) > 0);
      const assignmentRoleLabel = !programConfirmed ? 'ещё не проверена для программы'
        : !rolesKnown ? 'актуальность не проверена'
        : allowedRoles.length ? roleIdentity(allowedRoles) + (roleAvailable ? '' : ' · недоступна') : 'недоступна';
      const assignmentBlockers = [];
      if (!programConfirmed) {
        assignmentBlockers.push(programState.message);
      } else {
        if (currentProgram.assignment_ref !== selectedRef) {
          assignmentBlockers.push('Выбранная оценка не соответствует подключённой программе.');
        }
        if (!questionnaireAssignment.canAssign) assignmentBlockers.push(questionnaireAssignment.blocker);
        if (!rolesKnown) {
          assignmentBlockers.push('Не удалось проверить доступные роли подключённой программы. Проверьте состояние подключения.');
        } else if (!roleAvailable) {
          const reasons = [...new Set(roleCapabilities.map((role) => role.unavailable_reason).filter(Boolean))];
          assignmentBlockers.push(reasons.length
            ? 'Роль в подключённой программе недоступна: ' + reasons.join('; ')
            : 'В подключённой программе нет доступной роли для назначения.');
        }
      }
      const checkProgram = '<button type="button" class="text-button" data-action="check-program-connection">Проверить состояние подключения</button>';
      const blockerItems = assignmentBlockers.map((blocker) => '<li>' + escapeHtml(blocker) + '</li>').join('');
      const recoveryActions = [];
      if (programConnectionUnverified || (programConfirmed && (!rolesKnown || currentProgram.assignment_ref !== selectedRef))) {
        recoveryActions.push(checkProgram);
      }
      if (programConfirmed && !questionnaireAssignment.canAssign) {
        if (questionnaireLoadState?.status === 'error' && !questionnaireLoadState.accessDenied) {
          recoveryActions.push('<button type="button" class="text-button" data-action="retry-questionnaire-load">Повторить загрузку</button>');
        } else if (['ready', 'empty'].includes(questionnaireLoadState?.status)) {
          recoveryActions.push('<button type="button" class="text-button" data-action="show-admin-view" data-view="organization-data">Открыть данные организации</button>');
        }
      }
      const assignmentHelp = !assignmentBlockers.length ? '' :
        (assignmentBlockers.length === 1 ? '<p>' + escapeHtml(assignmentBlockers[0]) + '</p>' : '<ul>' + blockerItems + '</ul>') +
        recoveryActions.join(' ') + (rolesKnown && !roleAvailable ? '<p>Обратитесь к суперадминистратору.</p>' : '');
      const roleSelectionMarkup = roleCapabilities.length
        ? '<label><span>Роль в оценке</span><select name="role_profile_version_id" required' +
          (rolesKnown ? '' : ' disabled') + '><option value="">Выберите роль</option>' +
          roleCapabilities.map((role) => {
            const selectable = role.is_available === true && Number(role.version_id) > 0;
            return '<option value="' + (selectable ? Number(role.version_id) : '') + '"' +
            (selectable ? '' : ' disabled') + (selectable && allowedRoles.length === 1 ? ' selected' : '') + '>' +
            escapeHtml(role.name || role.code) + (role.is_available ? '' : ' — ' + escapeHtml(role.unavailable_reason || 'Недоступно')) +
            '</option>';
          }).join('') + '</select></label>' : '';
      const assessmentFieldMarkup = programConfirmed
        ? '<section class="admin-assessment-identity" aria-label="Выбранная оценка программы"><strong>' +
          escapeHtml(programIdentity(currentProgram)) + '</strong><dl>' +
          '<dt>Версия программы</dt><dd>' + escapeHtml(currentProgram.program_version) + '</dd>' +
          '<dt>Роль в оценке</dt><dd>' + escapeHtml(assignmentRoleLabel) + '</dd></dl>' +
          '<input name="assignment_ref" type="hidden" value="' + escapeHtml(connectedRef) + '"></section>'
        : '<div class="form-status" role="status" data-questionnaire-program-state="' + programState.status + '">' +
          '<p>' + escapeHtml(programState.message) + '</p>' +
          (programConnectionUnverified ? '<button type="button" class="text-button" data-action="check-program-connection">Проверить состояние подключения</button>' : '') + '</div>';
      const revisionAnswers = currentRevision?.answers_json || {};
      const answer = (questionId, field) => escapeHtml(revisionAnswers?.[questionId]?.[field] || '');
      const confirmedForm = programConfirmed && currentRevision?.status === 'confirmed' &&
        (revisionAnswers.C01?.name ?? org.name) === org.name;
      const organizationName = escapeHtml(currentRevision?.status === 'confirmed'
        ? org.name : revisionAnswers.C01?.name || org.name);
      const legacyProfile = String(org.profile || '').trim();
      const currentActivityDescription = String(revisionAnswers?.C01?.activity_description || '').trim();
      const legacyProfileMarkup = !legacyProfile ? '' :
        '<details class="admin-organization-legacy-profile"><summary>Сохранённое описание из прежней карточки</summary>' +
        '<p>' + escapeHtml(legacyProfile) + '</p>' +
        (currentActivityDescription
          ? '<p class="admin-organization-legacy-profile-note">В текущем черновике C01 уже есть описание деятельности. Старое значение оставлено только для сверки и не перезаписывает подтверждённые сведения.</p>'
          : '<button type="button" class="ghost-button compact-ghost" data-action="use-legacy-profile">Перенести в описание деятельности</button>') +
        '</details>';
      const viewButton = (view) => '<button type="button" class="admin-organization-step' +
        (activeView === view ? ' current' : '') + '" data-action="show-admin-view" data-view="' + view +
        '" aria-pressed="' + String(activeView === view) + '">' + managementCopy[view].title + '</button>';
      const key = assessmentKey(orgId, selectedRef);
      const previewIsStale = !programConfirmed || staleQuestionnairePreviews.has(key);
      let confirmationOutcome = questionnaireConfirmOutcomes.get(key);
      if (!confirmationOutcome && state.currentScreen === 'admin-organizations' && activeView === 'organization-data' &&
          programConfirmed && currentIdentityKey() &&
          !questionnaireLoadState?.accessDenied && !questionnaireConfirmRequestsInFlight.has(key)) {
        const revisionId = Number(readSessionOperation(confirmationStorageKey(key)));
        if (Number.isSafeInteger(revisionId) && revisionId > 0) {
          confirmationOutcome = {
            revisionId, assignmentRef: selectedRef, status: 'unknown', restored: true,
            message: 'Проверьте, сохранилась ли эта редакция.',
          };
          questionnaireConfirmOutcomes.set(key, confirmationOutcome);
          confirmationToRestore = { organizationId: orgId, revisionId, assessmentRef: selectedRef };
        }
      }
      const requiresReadback = confirmationNeedsReadback(confirmationOutcome);
      const savedChoiceError = (currentRevision?.validation_json?.errors || []).find(
        (error) => error.code === 'CONTEXT_CHOICE_UNSUPPORTED' ||
          String(error.code).startsWith('ADMIN_CONTEXT_CHOICES_') ||
          String(error.code).startsWith('QUESTIONNAIRE_LEGACY_CHOICES_'));
      const savedChoiceIssue = savedChoiceError
        ? (savedChoiceError.code === 'CONTEXT_CHOICE_UNSUPPORTED'
          ? 'неподдерживаемое значение: ' + (savedChoiceError.field === 'case_reality_level'
            ? 'близость ситуаций к реальной работе' : 'использование названия организации')
          : 'не удалось проверить утверждённые варианты; повторите после восстановления правил')
        : '';
      const savedChoiceWarning = savedChoiceIssue && !questionnairePreview
        ? '<p class="form-status error" role="alert" data-context-choice-warning>Проверьте: ' +
          escapeHtml(savedChoiceIssue) + '.</p>' : '';
      const revisionAttribution = (revision) => '<p class="admin-questionnaire-uploader" data-questionnaire-revision-id="' +
        Number(revision.id) + '">Внёс данные: ' + escapeHtml(revision.uploaded_by_name || revision.uploaded_by_email ||
          (Number(revision.uploaded_by_user_id) > 0 ? 'аккаунт #' + Number(revision.uploaded_by_user_id) : 'сведения не сохранены')) + '</p>';
      const resultCheck = requiresReadback || confirmationOutcome?.status === 'refresh_failed'
        ? '<div class="admin-data-confirmation-recovery" role="status">' +
          (confirmationOutcome.status === 'unknown' ? '<strong>Итог подтверждения неизвестен</strong>' : '') +
          '<p>' + escapeHtml(confirmationOutcome.message || 'Не удалось обновить готовность оценки.') + '</p>' +
          '<button type="button" class="ghost-button compact-ghost" data-action="check-questionnaire-confirmation" data-value="' +
          Number(confirmationOutcome.revisionId) + '">Проверить результат</button></div>' : '';
      const participant = questionnairePreview?.participant_preview || {};
      const fieldLabels = { organization_name: 'Название организации', organization_type: 'Тип организации',
        industry: 'Сфера деятельности', activity_description: 'Чем занимается организация', purpose: 'Зачем проводится оценка',
        results_usage: 'Как будут использоваться результаты' };
      const validationLabels = { C01: 'сведения об организации', C02a: 'цель оценки', C03: 'использование результатов',
        C17: 'правила кейсов' };
      const changes = Array.isArray(questionnairePreview?.changes) ? questionnairePreview.changes : [];
      const changesMarkup = questionnairePreview?.is_first_publication
        ? '<p><strong>Пока нет подтверждённых сведений.</strong> Эта редакция станет текущей после подтверждения.</p>'
        : (changes.length ? '<ul>' + changes.map((change) => '<li><strong>' +
          escapeHtml(fieldLabels[change.field] || change.field) + ':</strong> «' + escapeHtml(change.before || 'не указано') +
          '» → «' + escapeHtml(change.after || 'не указано') + '»</li>').join('') + '</ul>' :
          '<p>Изменений относительно текущей подтверждённой редакции нет.</p>');
      const choiceLabels = { case_reality_level: 'близость ситуаций к реальной работе',
        organization_name_usage_rules: 'использование названия организации' };
      const humanProblems = questionnaireProblems.map((item) => {
        if (item?.code === 'CONTEXT_CHOICE_UNSUPPORTED')
          return 'неподдерживаемое значение: ' + (choiceLabels[item.field] || 'правила кейсов');
        const code = typeof item === 'string' ? item : item?.code;
        if (String(code).startsWith('ADMIN_CONTEXT_CHOICES_') ||
            String(code).startsWith('QUESTIONNAIRE_LEGACY_CHOICES_'))
          return 'не удалось проверить утверждённые варианты; повторите после восстановления правил';
        return validationLabels[code] ||
          (String(code).includes('duplicate') ? 'повторяющиеся поля' : 'некорректно заполненные поля');
      });
      const csvPreview = questionnairePreview?.channel === 'csv';
      const proposedName = participant.organization_name || questionnairePreview?.answers_json?.C01?.name;
      const expectedName = questionnairePreview?.expected_organization_name ?? org.name;
      const nameMismatch = proposedName && proposedName !== expectedName;
      const readyForConfirmation = questionnairePreview?.status === 'ready_for_confirmation';
      const previewMarkup = questionnairePreview ? '<div class="admin-questionnaire-preview" data-draft-action="questionnaire-preview" data-assessment-ref="' +
        escapeHtml(selectedRef) + '" data-preview-action="' + (csvPreview ? 'preview-questionnaire' : 'preview-early-data') +
        '" data-questionnaire-revision-id="' + Number(questionnairePreview.id) + '">' +
        '<p class="form-status error" data-preview-stale' + (previewIsStale ? '' : ' hidden') +
        '>' + (csvPreview ? 'Данные изменились. ' +
          '<button type="button" class="text-button" data-action="refresh-questionnaire-preview">Загрузить файл повторно</button>'
          : 'Форма изменилась после проверки. Подтвердите текущие сведения.') + '</p>' +
        (humanProblems.length ? '<p class="form-status error" role="alert">Проверьте: ' +
          escapeHtml([...new Set(humanProblems)].join(', ')) + '.</p>' : '') +
        (readyForConfirmation && nameMismatch ? '<p data-organization-rename>Название изменится с «' + escapeHtml(expectedName) +
          '» на «' + escapeHtml(proposedName) + '». Подтвердите переименование организации.</p>' : '') +
        (csvPreview ? '<details><summary>Сведения из загруженной анкеты</summary>' +
          revisionAttribution(questionnairePreview) + '<dl>' +
          Object.entries(fieldLabels).filter(([field]) => participant[field]).map(([field, label]) =>
            '<dt>' + escapeHtml(label) + '</dt><dd>' + escapeHtml(participant[field]) + '</dd>').join('') +
          '</dl>' + changesMarkup + '</details>' : '') +
        (readyForConfirmation ? '<button type="button" class="primary-button compact-primary" data-action="confirm-questionnaire" data-value="' +
          Number(questionnairePreview.id) + '">Подтвердить сведения</button>' : '') + '</div>' : '';
      const sourceRevision = publishedRevision || savedRevision;
      const sourceMarkup = sourceRevision ? revisionAttribution(sourceRevision) : '';
      const confirmationMarkup = '<div class="admin-questionnaire-confirmation">' +
        '<p data-organization-confirmed role="status" tabindex="-1" hidden>' +
        '<span class="admin-data-confirmed-icon" aria-hidden="true">✓</span><span>Сведения подтверждены</span></p>' +
        resultCheck + savedChoiceWarning + previewMarkup +
        '<button class="primary-button compact-primary" type="submit" data-early-data-submit>Подтвердить сведения</button>' +
        (publishedRevision ? '<p data-previous-organization-revision hidden>Действуют ранее подтверждённые сведения, пока вы не подтвердите изменения.</p>' : '') +
        '</div>';
      const purposeHintId = 'admin-data-purpose-hint-' + orgId;
      const tabsMarkup = '<nav class="admin-organization-steps" aria-label="Разделы управления">' +
        managementSections.map(viewButton).join('') + '</nav>';
      const reportsLink = isActive ? '<button type="button" class="text-button admin-organization-reports-link" data-action="open-organization-reports" data-program-definition-id="' +
        (reportProgram ? Number(reportProgram.program_definition_id) : '') + '" data-program-label="' +
        escapeHtml(reportProgram ? [reportProgram.program_name, reportProgram.program_version].filter(Boolean).join(' · ') : '') +
        '">Отчёты организации</button>' : '';
      const programName = escapeHtml(programIdentity(currentProgram));
      const programLine = programConnectionUnverified ? 'Подключение не подтверждено'
        : isRetiredSpecialist(currentProgram) ? 'Прежняя программа недоступна для назначения' : currentProgram
        ? 'Программа «' + programName + '»' + ' · версия ' + escapeHtml(currentProgram.program_version) + programLength(currentProgram)
        : 'Программа не подключена';
      const peopleContext = '<section class="admin-organization-head" aria-label="Выбранная оценка">' +
        '<div><h3>Оценка сотрудников</h3><p>' + escapeHtml(org.name) + ' · ' + programLine + '</p></div>' +
        reportsLink + '</section>';
      const allMembers = org.members || [];
      const membersWithAppeals = allMembers.filter((item) => Number(item.issue_count || 0) > 0);
      const appealsOnly = appealsFilterOrganizations.has(orgId);
      const visibleMembers = appealsOnly ? membersWithAppeals : allMembers;
      const appealsLabel = appealsOnly ? 'Все участники' :
        'С обращениями' + (membersWithAppeals.length ? ' · ' + membersWithAppeals.length : '');
      const appealsFilter = '<button type="button" class="admin-appeals-filter text-button" data-action="toggle-appeals-filter" aria-pressed="' + appealsOnly + '"' +
        (appealsOnly ? ' aria-describedby="admin-people-title-' + orgId + '"' : '') + '>' + appealsLabel + '</button>';
      const peopleTitle = appealsOnly ? 'Участники с обращениями' : 'Участники';
      const members = renderMemberList(visibleMembers, {
        appealsOnly,
        assignmentHelp,
        organizationId: orgId,
        activeOrganization: isActive,
        canAssign: isActive && !assignmentBlockers.length,
        selectedAssessmentRef: selectedRef,
        selectedProgram: currentProgram,
        selectedAssessmentLabel: currentProgram
          ? programIdentity(currentProgram) + ' · ' + roleIdentity(allowedRoles)
          : 'выбранная оценка',
      });
      const inviteForm = '<form class="admin-organization-bulk-invitation-form" data-action="send-member-invitations" data-bulk-for="invite">' +
        '<button class="text-button" type="submit" disabled>Отправить приглашения</button>' +
        '<p data-bulk-recipients role="status" hidden></p></form>';
      const assignForm = '<form class="admin-organization-bulk-assignment-form" data-action="assign-member-assessment" data-bulk-for="assign">' +
        roleSelectionMarkup + '<button class="text-button" type="submit" disabled>Назначить оценку</button>' +
        '<p data-bulk-recipients role="status" hidden></p></form>';
      const participantTools = members.batchInvite || members.batchAssign
        ? '<div class="admin-organization-bulk-actions admin-people-batch" data-bulk-actions><label class="admin-people-select"><input type="checkbox" name="select_all_participants"> Выбрать доступных</label>' +
          (members.batchInvite ? inviteForm : '') + (members.batchAssign ? assignForm : '') + '</div>' : '';
      const invitationFeedback = renderInvitationFeedback(orgId, selectedRef, visibleMembers);
      const account = state.pendingUser;
      const ownAdmin = ownAdminOf(org);
      const canAddSelf = !organizationsReadStale && isActive && Boolean(account?.email) && ownAdmin?.is_participant === false;
      const selfOperation = participationFeedback(orgId);
      const showSelfForm = Boolean(ownAdmin) && matchesSelfParticipationScope(selfParticipationForm, orgId);
      const localDraft = showSelfForm ? selfParticipationDetails(orgId) : {};
      const selfBusy = selfOperation?.busy ? ' disabled' : '';
      const selfReadonly = selfOperation?.busy ? ' readonly' : '';
      const checkSelf = selfOperation?.unconfirmed
        ? '<button class="text-button admin-self-participation-toggle" type="button" data-action="check-self-participation"' +
          selfBusy + '>Проверить добавление</button>' : '';
      const selfField = (label, name, value, maxLength) => '<label><span>' + label + '</span><input type="text"' +
        (value && !Object.hasOwn(localDraft, name) ? ' readonly value="' + escapeHtml(value) + '"' :
          ' name="' + name + '" maxlength="' + maxLength + '" required' + selfReadonly) +
        '></label>';
      const draftField = (label, value) => typeof value === 'string'
        ? '<label><span>' + label + '</span><input type="text" readonly value="' + escapeHtml(value) + '"></label>' : '';
      const selfFormActions = selfOperation?.confirmedDraft
        ? draftField('ФИО', selfOperation.confirmedDraft.full_name) +
          draftField('Должность', selfOperation.confirmedDraft.role_description) +
          '<button class="text-button admin-self-participation-toggle" type="button" data-action="cancel-self-participation">Закрыть черновик</button>'
        : selfField('ФИО', 'full_name', ownAdmin?.participant_full_name, 200) +
          (isStudentProgram(currentProgram) ? '' : selfField('Должность', 'role_description', ownAdmin?.participant_position, 300)) +
          '<p>Добавить ' + escapeHtml(account?.email) + ' в участники организации «' + escapeHtml(org.name) + '»?</p>' +
          '<button class="primary-button compact-primary" type="submit"' +
          (selfBusy || (!canAddSelf && !selfOperation?.unconfirmed) ? ' disabled' : '') + '>Добавить себя</button>' +
          checkSelf + '<button class="text-button admin-self-participation-toggle" type="button" data-action="cancel-self-participation"' +
          selfBusy + '>Отмена</button>';
      const addMemberForm = showSelfForm
        ? '<form class="admin-organization-member-form" data-action="add-self-participant">' +
          '<h4 tabindex="-1">Добавить участника</h4>' +
          '<label><span>Email</span><input type="email" readonly value="' + escapeHtml(account.email) + '"></label>' +
          selfFormActions + '</form>'
        : '<form class="admin-organization-member-form" data-action="add-member">' +
          '<h4>Добавить участника</h4>' +
          '<label><span>Email</span><input name="email" type="email" required' + selfReadonly + '></label>' +
          '<label><span>ФИО</span><input name="full_name" type="text" required' + selfReadonly + '></label>' +
          (isStudentProgram(currentProgram) ? '' : '<label><span>Должность</span><input name="role_description" type="text" required' + selfReadonly + '></label>') +
          '<button class="primary-button compact-primary" type="submit"' + selfBusy + '>Добавить</button>' +
          checkSelf + (canAddSelf
            ? '<button class="text-button admin-self-participation-toggle" type="button" data-action="show-self-participation"' +
              selfBusy + '>Добавить себя в участники</button>' : '') + '</form>';
      const importMembersForm = '<form class="admin-organization-import-form" data-action="import-members">' +
        '<input name="csv" type="file" aria-label="Файл списка участников" accept=".csv,text/csv" hidden>' +
        '<a class="text-link" href="/web/assets/templates/participants.csv" download="participants.csv">Скачать шаблон</a>' +
        '<button class="ghost-button compact-ghost" type="button" data-choose-member-file aria-describedby="member-file-' + orgId + '">Выбрать файл</button>' +
        '<span data-member-file-name id="member-file-' + orgId + '" aria-live="polite"></span>' +
        '<button class="primary-button compact-primary" type="submit" disabled>Загрузить</button>' +
        '<p class="admin-organizations-status hidden" data-member-import-status role="status" aria-live="polite" tabindex="-1"></p></form>';

      const questionnaireUpload = '<form class="admin-organization-import-form" data-action="preview-questionnaire" data-assessment-ref="' +
        escapeHtml(selectedRef) + '">' + assessmentFieldMarkup +
        '<input name="csv" type="file" accept=".csv,text/csv" required>' +
        '<button class="ghost-button compact-ghost" type="submit"' +
        (programConfirmed ? '' : ' disabled') + '>Загрузить заполненную анкету</button></form>' +
        '<p><a class="text-link" href="/users/admin/organizations/' + orgId + '/questionnaire/template">Скачать шаблон</a></p>' +
        (questionnairePreview?.channel === 'csv' ? '<p class="form-status success" role="status">Анкета загружена. Подтвердите сведения в «Данных организации».</p>' : '');
      const questionnaireTitle = '<h4>Корпоративная анкета</h4>';

      return (
        '<article class="card card--inset admin-organization-card" data-organization-id="' +
        orgId +
        '" data-organization-code="' + escapeHtml(org.code) +
        '" data-organization-active="' +
        (isActive ? 'true' : 'false') +
        '">' +
        tabsMarkup + (activeView === 'people' ? peopleContext : '') + renderOrganizationBatchProgress(orgId) +
        '<section class="admin-organization-members-section' + (activeView === 'people' ? '' : ' hidden') + '" data-admin-view="people">' +
        '<section class="admin-people-list" aria-labelledby="admin-people-title-' + orgId + '"><div class="admin-people-list-heading">' +
            '<h4 id="admin-people-title-' + orgId + '">' + peopleTitle + '</h4>' + appealsFilter + '</div>' +
            participantTools + '<div data-people-batch-status="' + escapeHtml(assessmentKey(orgId, selectedRef)) + '"></div>' +
            invitationFeedback + members.markup +
            '<details data-assessment-problems><summary>Проблемы обработки оценок</summary>' +
            '<p role="status"></p><ul></ul><button class="ghost-button compact-ghost" type="button">Проверить состояние</button>' +
            '</details></section>' +
            '<aside class="admin-people-add">' + addMemberForm + '<details class="admin-people-import" data-member-import="' +
            escapeHtml(organizationKey(orgId)) + '"><summary>Импорт списка</summary>' + importMembersForm + '</details></aside>' +
        '</section>' +
        '<section class="admin-organization-members-section' + (activeView === 'organization-data' ? '' : ' hidden') +
        '" data-admin-view="organization-data">' + (questionnaireLoadState?.status === 'empty' ? '' : questionnaireLoadMarkup) +
        '<div class="admin-data-overview">' + organizationDataReadiness(programState, readiness, assignmentRoleLabel,
          questionnaireAssignment.label, sourceMarkup) +
        (activeView === 'organization-data' ? reportsLink : '') + '</div>' +
        '<div class="admin-organization-data-layout"><form class="admin-organization-early-data-form" data-action="preview-early-data" data-assessment-ref="' +
        escapeHtml(selectedRef) + '"' + (confirmedForm ? ' data-confirmed-form' : '') +
        (!programConfirmed || questionnaireLoadState?.accessDenied ? ' data-confirmation-unavailable' : '') + '>' +
        (programConfirmed ? '<input name="assignment_ref" type="hidden" value="' + escapeHtml(connectedRef) + '">' : '') +
        '<fieldset class="admin-questionnaire-field-group"><legend>Об организации</legend>' +
        '<label><span>Название организации</span><input name="organization_name" value="' + organizationName + '" required></label>' +
        '<div class="admin-data-basic-fields"><label><span>Тип организации</span><input name="organization_type" value="' + answer('C01', 'organization_type') + '"></label>' +
        '<label><span>Сфера деятельности</span><input name="industry" value="' + answer('C01', 'industry') + '"></label></div>' +
        '<label><span>Чем занимается организация</span><textarea name="activity_description" rows="2">' + answer('C01', 'activity_description') + '</textarea></label>' +
        legacyProfileMarkup + '</fieldset>' +
        '<fieldset class="admin-questionnaire-field-group"><legend>Сведения для знакомства</legend>' +
        '<p>Участники увидят эти тексты перед началом оценки.</p>' +
        '<div class="admin-data-purpose-field"><label><span>Зачем проводится оценка</span><textarea name="purpose" rows="2" aria-describedby="' +
        purposeHintId + '">' + answer('C02a', 'participant_text') + '</textarea></label>' +
        '<small id="' + purposeHintId + '">Коротко и понятным участнику языком.</small></div>' +
        '<label><span>Как будут использоваться результаты</span><textarea name="results_usage" rows="2">' + answer('C03', 'participant_text') + '</textarea></label></fieldset>' +
        '<fieldset class="admin-questionnaire-field-group"><legend>Настройки контекста для ситуаций</legend>' +
        '<label><span>Близость ситуаций к реальной работе</span>' + contextChoiceSelect('case_reality_level', revisionAnswers?.C17?.case_reality_level) + '</label>' +
        '<label><span>Название организации в ситуациях</span>' + contextChoiceSelect('organization_name_usage_rules', revisionAnswers?.C17?.organization_name_usage_rules) + '</label></fieldset>' +
        confirmationMarkup + '</form>' + participantPreviewMarkup + '</div></section>' +
        '<section class="admin-organization-members-section' + (activeView === 'questionnaire' ? '' : ' hidden') +
        '" data-admin-view="questionnaire">' + questionnaireLoadMarkup + '<div class="admin-questionnaire-upload"><div class="admin-questionnaire-upload-heading">' +
            questionnaireTitle + (activeView === 'questionnaire' ? reportsLink : '') + '</div>' +
            questionnaireUpload + '</div>' + currentReadinessMarkup + '</section>' +
        '</article>'
      );
    })
    .join('');
  const newImport = adminOrganizationsList.querySelector('[data-member-import]');
  if (memberImport && newImport?.dataset.memberImport === memberImport.dataset.memberImport) {
    // Keep the actual input and its File across reads for this organization.
    newImport.replaceWith(memberImport);
  }
  for (const root of adminOrganizationsList.querySelectorAll('[data-assessment-problems]')) {
    mountOrganizationAssessmentProblems(root);
  }
  const newBatchStatus = adminOrganizationsList.querySelector('[data-people-batch-status]');
  if (batchStatus?.dataset.peopleBatchStatus === newBatchStatus?.dataset.peopleBatchStatus && newBatchStatus) {
    newBatchStatus.replaceWith(batchStatus);
  }
  for (const freshRoot of adminOrganizationsList.querySelectorAll('[data-preparation-status]')) {
    const previousRoot = preparationRoots.get(freshRoot.dataset.preparationReferenceId);
    if (previousRoot) freshRoot.replaceWith(previousRoot);
  }
  for (const organization of organizations) for (const member of organization.members || []) {
    for (const stage of Object.values(member.assessment_stages || {})) {
      const model = stage.preparation;
      if (model) for (const root of adminOrganizationsList.querySelectorAll('[data-preparation-status]')) {
        if (root.dataset.preparationReferenceId === model.reference) renderPreparation(root, model, { readError: organizationsReadStale });
      }
    }
  }
  restoreAdminOrganizationsDraft();
  restoreSelfParticipationFeedback();
  restoreProgramConnectionFeedback();
  updateOrganizationDataForm(organizationDataForm(selectedOrganizationId));
  if (menuFocus) restoreMemberMenuFocus(menuFocus);
  else if (focusedBatchStatus?.isConnected) focusedBatchStatus.focus({ preventScroll: true });
  else if (focusedImportControl?.isConnected) focusedImportControl.focus({ preventScroll: true });
  else if (focusedConfirmation) organizationDataForm(selectedOrganizationId)
    ?.querySelector('[data-organization-confirmed]:not([hidden])')?.focus({ preventScroll: true });
  else if (focusedPreparationControl?.isConnected) focusedPreparationControl.focus({ preventScroll: true });
  else if (focusedCheckUser) adminOrganizationsList.querySelector('[data-user-id="' + CSS.escape(focusedCheckUser) + '"]')?.closest('.admin-organization-member')?.querySelector('[data-action="check-member-preparation"]')?.focus({ preventScroll: true });
  else if (focusedAppealControl) {
    const organizationId = Number(focusedAppealControl.closest('[data-organization-id]')?.dataset.organizationId);
    const userId = Number(focusedAppealControl.closest('[data-member-user-id]')?.dataset.memberUserId);
    const scope = '[data-organization-id="' + organizationId + '"] ' + (userId ? '[data-member-user-id="' + userId + '"] ' : '');
    adminOrganizationsList.querySelector(scope + '[data-action="' + focusedAppealControl.dataset.action + '"]')
      ?.focus({ preventScroll: true });
  }
  adminOrganizationsList.querySelectorAll('form[data-action], .admin-questionnaire-preview')
    .forEach((form) => renderedFormSignatures.set(form, formSignature(form)));
  if (state.currentScreen === 'admin-organizations' && window.history.state?.screen === 'admin-organizations') {
    window.history.replaceState({ ...window.history.state, managementNavigation: managementNavigation() }, '');
  }
  if (confirmationToRestore && organizationDataIsVisible(confirmationToRestore.organizationId, confirmationToRestore.assessmentRef)) {
    void checkAdminOrganizationConfirmation(confirmationToRestore.organizationId, confirmationToRestore.revisionId);
  }
};

function mountOrganizationAssessmentProblems(root) {
  const orgId = root.closest('[data-organization-id]').dataset.organizationId;
  const status = root.querySelector('[role="status"]');
  const list = root.querySelector('ul');
  const control = root.querySelector('button');
  const generation = getSessionGeneration();
  const isCurrent = () => root.isConnected && generation === getSessionGeneration();
  const load = async () => {
    if (control.disabled) return;
    control.disabled = true;
    status.textContent = 'Проверяем состояние…';
    try {
      const response = await fetch('/users/admin/organizations/' + encodeURIComponent(orgId) + '/assessment-problems',
        { credentials: 'same-origin', cache: 'no-store' }, 10000);
      const data = await readApiResponse(response, 'Не удалось прочитать проблемы.');
      if (!isCurrent()) return;
      if (!Array.isArray(data?.items)) throw new Error('Invalid problem list');
      const items = data.items.map((item) => {
        const row = document.createElement('li');
        const outcome = item.state === 'recovering' ? 'Обработка возобновлена' : 'Требуется внимание';
        row.textContent = [item.stage_label, outcome, item.message,
          'Назначение №' + item.assignment_id, item.reference].filter(Boolean).join(' · ');
        if (item.allowed_actions?.includes('escalate_to_platform_support')) {
          const action = document.createElement('p');
          action.textContent = 'Передайте номер проблемы в поддержку.';
          row.append(action);
        }
        return row;
      });
      list.replaceChildren(...items);
      status.textContent = items.length ? '' : 'Активных проблем нет.';
    } catch {
      if (isCurrent()) status.textContent = 'Не удалось проверить состояние проблем. Повторите запрос.';
    } finally {
      control.disabled = false;
    }
  };
  root.addEventListener('toggle', () => { if (root.open) void load(); });
  control.addEventListener('click', () => { void load(); });
}

export const toggleAppealsFilter = (organizationId) => {
  if (Number(selectedOrganizationId) !== organizationId) return;
  captureAdminOrganizationsDraft();
  if (!appealsFilterOrganizations.delete(organizationId)) appealsFilterOrganizations.add(organizationId);
  if (!state.adminOrganizations?.is_superadmin) managementDrafts.delete(participantSelectionKey(organizationId));
  renderAdminOrganizations();
  adminOrganizationsList.querySelector('[data-organization-id="' + organizationId + '"] [data-action="toggle-appeals-filter"]')
    ?.focus({ preventScroll: true });
};

export const saveAdminOrganizationsNavigation = () => {
  captureAdminOrganizationsDraft();
  saveManagementSelection();
  return managementNavigation();
};

export const openAdminOrganizations = async ({
  preserveView = false, navigation = preserveView ? window.history.state?.managementNavigation : null,
  openRegistry = false, preserveUrl = false,
} = {}) => {
  closePlatformAvailability();
  platformRead = new AbortController();
  const { signal } = platformRead;
  const screenGeneration = ++platformScreenGeneration;
  const sessionGeneration = getSessionGeneration();
  captureAdminOrganizationsDraft();
  assignmentViewGeneration += 1;
  restoreManagementSelection();
  if (!preserveView) organizationViews.clear();
  restoreManagementNavigation(navigation);
  const params = new URLSearchParams(window.location.search);
  const organizationParam = openRegistry ? null : params.get('org');
  const platformAccess = Boolean(state.adminDashboard?.is_superadmin ?? state.adminOrganizations?.is_superadmin);
  const requestedOrganization = platformAccess && /^[1-9][0-9]*$/.test(organizationParam || '')
    && Number.isSafeInteger(Number(organizationParam)) ? Number(organizationParam) : null;
  const requestedView = params.get('view');
  const hash = window.location.hash.slice(1);
  const previousAdminsLink = !requestedView && ['platform-org-admins-heading', 'platform-org-add-admin'].includes(hash);
  platformOrganizationView = requestedOrganization ? (previousAdminsLink ? 'admins'
    : ['admins', 'history'].includes(requestedView) ? requestedView : 'card')
    : !openRegistry && platformAccess && requestedView === 'create' ? 'create' : 'registry';
  const anchor = requestedOrganization &&
    { card: ['platform-org-overview'], admins: ['platform-org-admins-heading', 'platform-org-add-admin'],
      history: ['org-purge-heading'] }[platformOrganizationView]?.includes(hash) ? hash : '';
  if (requestedOrganization) selectedOrganizationId = requestedOrganization;
  clearOtherSelfParticipation(selectedOrganizationId);
  const identityEpoch = state.identityEpoch;
  const identityKey = currentIdentityKey();
  state.activeArea = 'management';
  state.isAdmin = Boolean(state.canAdmin || state.isAdmin);
  setCurrentScreen('admin-organizations');
  persistAssessmentContext();
  if (!preserveUrl && (openRegistry || params.get('screen') !== 'admin-organizations' || (requestedOrganization && previousAdminsLink))) {
    syncUrlState('admin-organizations', { organizationId: requestedOrganization, organizationView: platformOrganizationView,
      organizationAnchor: anchor, replace: Boolean(requestedOrganization && previousAdminsLink) });
  }
  const accountMenu = adminOrganizationsPanel.querySelector('.org-admin-account-menu');
  if (accountMenu) accountMenu.open = false;
  setActivePlatformSection('organizations', platformAccess);
  renderAdminOrganizationAccount(undefined, platformAccess);
  setStatus('');
  registry?.classList.add('hidden');
  adminOrganizationsPanel.querySelector('.admin-organizations-shell')?.classList.remove('hidden');
  adminOrganizationsList.closest('.admin-organizations-list-card')?.classList.remove('hidden');
  document.getElementById('admin-organization-create-form')?.closest('section')?.classList.add('hidden');
  if (platformAccess) {
    preparationProblemCounts = null;
    document.getElementById('platform-problems')?.classList.add('hidden');
    document.getElementById('platform-checks')?.classList.add('hidden');
    adminOrganizationsTitle.textContent = platformOrganizationView === 'create' ? 'Создать организацию' : 'Организации';
    adminOrganizationsSubtitle.textContent = '';
    adminOrganizationsPanel.querySelector('[data-platform-org-state]')?.replaceChildren();
    adminOrganizationsPanel.querySelector('.platform-org-breadcrumb')?.classList.add('hidden');
    adminOrganizationsPanel.querySelector('.admin-organizations-hero [data-platform-org-view="create"]')?.classList.add('hidden');
  }
  adminOrganizationsList.innerHTML = '<p class="report-empty-state" role="status">Загружаем организации...</p>';
  showAdminOrganizationsPanel();
  const isCurrent = () => !signal.aborted && screenGeneration === platformScreenGeneration && sessionGeneration === getSessionGeneration() &&
    state.identityEpoch === identityEpoch && currentIdentityKey() === identityKey && state.currentScreen === 'admin-organizations';
  try {
    const data = await loadAdminOrganizations({ isCurrent, signal });
    if (!data || !isCurrent()) return;
    if (requestedOrganization && data.is_superadmin && !data.items?.some((org) => Number(org.id) === requestedOrganization)) {
      platformOrganizationView = 'registry';
      if (!preserveUrl) syncUrlState('admin-organizations', { replace: true });
      setStatus('Организация не найдена.', 'error');
    }
    if (data.is_superadmin) void loadPreparationProblemCounts(isCurrent);
  } catch (error) {
    if (!isCurrent()) return;
    const recoveringParticipation = matchesSelfParticipationScope(selfParticipationForm, selectedOrganizationId) ||
      participationFeedback(selectedOrganizationId)?.unconfirmed;
    if (!platformAccess && (!recoveringParticipation || [401, 403].includes(error?.status))) {
      if (recoveringParticipation) clearSelfParticipationForm();
      adminOrganizationsList.innerHTML = '<p class="report-empty-state">' + escapeHtml(organizationsReadError(error)) + '</p>';
    }
    return;
  }
  renderAdminOrganizations();
  if (anchor) document.getElementById(anchor)?.focus();
  const savedCard = navigation?.memberCard;
  if (isCurrent() && navigation?.ownerId === identityKey && savedCard && !state.adminOrganizations?.is_superadmin
      && Number(selectedOrganizationId) === navigation.organizationId && Number.isSafeInteger(savedCard.userId)) {
    const member = findOrganizationMember(navigation.organizationId, savedCard.userId);
    const program = organizationById(navigation.organizationId)?.assessment_program;
    const stage = assessmentStageForProgram(member, navigation.assessmentRef, program);
    if (stage?.assignment_id === savedCard.assignmentId && stage.assessment_id === savedCard.assessmentId
        && program?.program_definition_id === savedCard.programId) {
      adminOrganizationsList.querySelector('[data-organization-id="' + navigation.organizationId +
        '"] [data-member-user-id="' + savedCard.userId + '"] [data-action="open-member-card"]')?.click();
    }
  }
};

export const openPlatformAvailability = (section, { isRouteCurrent, navigate }) => {
  const screen = 'admin-platform-' + section;
  if (section === 'problems' && state.currentScreen === screen &&
    restoreProblemView?.(isRouteCurrent)) return;
  closePlatformAvailability();
  platformRead = new AbortController();
  const { signal } = platformRead;
  const screenGeneration = ++platformScreenGeneration;
  const sessionGeneration = getSessionGeneration();
  const identityEpoch = state.identityEpoch;
  const actorId = currentIdentityKey();
  const isCurrent = () => screenGeneration === platformScreenGeneration && sessionGeneration === getSessionGeneration() &&
    state.identityEpoch === identityEpoch && currentIdentityKey() === actorId &&
    state.currentScreen === screen && !adminOrganizationsPanel.classList.contains('hidden');
  state.activeArea = 'management';
  state.isAdmin = true;
  setCurrentScreen(screen);
  persistAssessmentContext();
  setActivePlatformSection(section, true);
  renderAdminOrganizationAccount(undefined, true);
  adminOrganizationsPanel.querySelector('.admin-organizations-shell')?.classList.add('hidden');
  const checks = document.getElementById('platform-checks');
  const problems = document.getElementById('platform-problems');
  checks.classList.toggle('hidden', section !== 'checks');
  problems.classList.toggle('hidden', section !== 'problems');
  showAdminOrganizationsPanel();
  if (section === 'problems') {
    checks.replaceChildren();
    restoreProblemView = mountPreparationProblems(problems, { isCurrent, isRouteCurrent, signal });
  } else {
    problems.replaceChildren();
    stopPlatformChecks = mountPlatformChecks(checks, {
      actorId, isCurrent: () => isCurrent() && isRouteCurrent(), navigate,
    });
  }
};
