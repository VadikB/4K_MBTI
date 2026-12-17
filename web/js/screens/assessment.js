import { state } from '../state.js';
import {
  assessmentPreparing,
  assessmentActionButton,
  assessmentStatusLabel,
  assessmentProgressBar,
  assessmentPreparingPercent,
  welcomeAssessmentPreparing,
  startFirstAssessmentButton,
  welcomeAssessmentTitle,
  welcomeAssessmentText,
  welcomeAssessmentRing,
  welcomeAssessmentPercent,
  libraryAssessmentPreparing,
  libraryStartButton,
  libraryAssessmentRing,
  libraryAssessmentPercent,
  prechatStartButton,
  prechatAssessmentPreparing,
  prechatAssessmentTitle,
  prechatAssessmentText,
  prechatAssessmentRing,
  prechatAssessmentPercent,
} from '../dom.js';
import { hasIncompleteAssessment } from './dashboard.js';

export const canReusePreparedAssessment = () => {
  if (hasIncompleteAssessment()) {
    return true;
  }
  return Boolean(state.preparedAssessmentStartResponse);
};

const updatePreparingRing = (ring, percentNode, progressPercent) => {
  if (!ring || !percentNode) {
    return;
  }
  const normalized = Math.max(0, Math.min(100, Number(progressPercent || 0)));
  ring.style.setProperty('--progress', normalized + '%');
  percentNode.textContent = normalized + '%';
};

export const renderAssessmentPreparationState = () => {
  const status = state.assessmentPreparationStatus;
  const progressPercent = Math.max(0, Math.min(100, Number(state.assessmentPreparationProgressPercent || 0)));
  const title = state.assessmentPreparationTitle || 'Подготавливаем кейсы';
  const message = state.assessmentPreparationMessage || 'Система собирает персонализированный набор кейсов.';
  const ready = canReusePreparedAssessment();
  const failed = status === 'failed';
  const preparing = status === 'preparing';
  const backendLabel = String(state.dashboard?.active_assessment?.button_label || '').toLowerCase();
  const shouldRepeat = !hasIncompleteAssessment() && (Boolean(state.dashboard?.completed_assessments?.length) || backendLabel.includes('снова'));
  const welcomeDefaultLabel = shouldRepeat ? 'Пройти ассессмент снова' : 'Начать первый ассессмент';
  const libraryDefaultLabel = shouldRepeat ? 'Снова' : 'Начать';

  if (assessmentPreparing) {
    assessmentPreparing.classList.toggle('hidden', !preparing);
  }
  if (assessmentActionButton) {
    assessmentActionButton.classList.toggle('hidden', preparing);
    assessmentActionButton.disabled = preparing;
    assessmentActionButton.textContent = ready
      ? 'Перейти к кейсам'
      : failed
        ? 'Попробовать снова'
        : state.dashboard?.active_assessment?.button_label || 'Начать';
  }
  if (ready && assessmentStatusLabel) {
    assessmentStatusLabel.textContent = title;
  }
  if (ready && assessmentProgressBar) {
    assessmentProgressBar.style.width = progressPercent + '%';
  }
  updatePreparingRing(assessmentPreparing, assessmentPreparingPercent, preparing ? progressPercent : 0);

  if (welcomeAssessmentPreparing) {
    welcomeAssessmentPreparing.classList.toggle('hidden', !preparing);
  }
  if (startFirstAssessmentButton) {
    startFirstAssessmentButton.classList.toggle('hidden', preparing);
    startFirstAssessmentButton.disabled = preparing;
    const welcomeButtonLabel = ready ? 'Перейти к кейсам' : failed ? 'Попробовать снова' : welcomeDefaultLabel;
    startFirstAssessmentButton.innerHTML =
      '<span>' +
      welcomeButtonLabel +
      '</span><img class="button-arrow" src="/web/assets/icons/forward-arrow-white-icon.svg" alt="" aria-hidden="true">';
  }
  if (welcomeAssessmentTitle) {
    welcomeAssessmentTitle.textContent = title;
  }
  if (welcomeAssessmentText) {
    welcomeAssessmentText.textContent = message;
  }
  updatePreparingRing(welcomeAssessmentRing, welcomeAssessmentPercent, preparing ? progressPercent : 0);

  if (libraryAssessmentPreparing) {
    libraryAssessmentPreparing.classList.toggle('hidden', !preparing);
  }
  if (libraryStartButton) {
    libraryStartButton.classList.toggle('hidden', preparing);
    libraryStartButton.disabled = preparing;
    libraryStartButton.textContent = ready ? 'К кейсам' : failed ? 'Попробовать снова' : libraryDefaultLabel;
  }
  updatePreparingRing(libraryAssessmentRing, libraryAssessmentPercent, preparing ? progressPercent : 0);

  const dashboardMiniStart = document.getElementById('dashboard-mini-start');
  const dashboardMiniPreparing = document.getElementById('dashboard-mini-preparing');
  const dashboardMiniRing = document.getElementById('dashboard-mini-ring');
  const dashboardMiniPercent = document.getElementById('dashboard-mini-percent');
  if (dashboardMiniPreparing) {
    dashboardMiniPreparing.classList.toggle('hidden', !preparing);
  }
  if (dashboardMiniStart) {
    dashboardMiniStart.classList.toggle('hidden', preparing);
    dashboardMiniStart.disabled = preparing;
    dashboardMiniStart.textContent = ready ? 'К кейсам' : failed ? 'Попробовать снова' : 'Начать';
  }
  updatePreparingRing(dashboardMiniRing, dashboardMiniPercent, preparing ? progressPercent : 0);

  if (prechatStartButton) {
    prechatStartButton.classList.toggle('hidden', preparing);
    prechatStartButton.disabled = preparing;
    prechatStartButton.textContent = ready ? 'Начать' : failed ? 'Попробовать снова' : 'Начать';
  }
  if (prechatAssessmentPreparing) {
    prechatAssessmentPreparing.classList.toggle('hidden', !preparing);
  }
  if (prechatAssessmentTitle) {
    prechatAssessmentTitle.textContent = title;
  }
  if (prechatAssessmentText) {
    prechatAssessmentText.textContent = message;
  }
  updatePreparingRing(prechatAssessmentRing, prechatAssessmentPercent, preparing ? progressPercent : 0);
};

export const beginAssessmentPreparation = () => {
  if (state.pendingUser?.id && !state.isAdmin) renderAssessmentPreparationState();
};
