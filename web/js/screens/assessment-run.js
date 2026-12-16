import { installAssessmentClipboardPolicy } from '../assessment-clipboard.js';
import { ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED } from '../config.js';
import { state } from '../state.js';
import { hideAllPanels } from '../router.js';
import { readApiResponse, fetchWithDeadline as fetch } from '../api.js';

const escape = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
let generation = 0;

export async function openAssessmentRun(identity) {
  const epoch = ++generation,owner=state.pendingUser?.id,identityEpoch=state.identityEpoch;
  hideAllPanels(); state.currentScreen = 'assessment-run';
  let panel = document.getElementById('assessment-run-panel');
  if (!panel) {
    panel = document.createElement('section'); panel.id = 'assessment-run-panel'; panel.className = 'panel assessment-run-panel';
    document.getElementById('onboarding-panel').parentElement.insertBefore(panel, document.querySelector('.app-footer'));
  }
  installAssessmentClipboardPolicy(panel,{enabled:ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED,isActive:()=>state.currentScreen==='assessment-run' && !panel.classList.contains('hidden')});
  panel.classList.remove('hidden');
  window.history.replaceState({ screen: 'assessment-run' }, '', '/?screen=assessment-run&assessment_id=' + encodeURIComponent(identity));
  let model; let saving = Promise.resolve(); let pending = null; let busy = false; let draftVersion = 0; let inputCase = null;
  const current = () => epoch === generation && state.pendingUser?.id===owner && state.identityEpoch===identityEpoch && state.currentScreen === 'assessment-run' && !panel.classList.contains('hidden');
  const url = '/users/assessment/' + encodeURIComponent(identity) + '/runtime';
  const api = async (suffix = '', options = {}) => {
    if (!current()) throw new Error('Сессия изменилась.');
    const result = await readApiResponse(await fetch(url + suffix, {
      credentials: 'same-origin', ...options, headers: { 'Content-Type': 'application/json' },
    }), 'Не удалось прочитать состояние оценки.');
    if (!current()) throw new Error('Сессия изменилась.');
    return result;
  };
  const feedback = (text) => { if (!current()) return; const element = panel.querySelector('[role=status]'); if (element) element.textContent = text; };
  const render = () => {
    if (!current()) return;
    const as = model.current_situation;
    const key = as?.situation_id;
    const hasComposer = key === inputCase && Boolean(panel.querySelector('textarea'));
    const text = hasComposer ? panel.querySelector('textarea').value : as?.draft?.text;
    const selected = hasComposer ? [...panel.querySelectorAll('input[type=checkbox]:checked')].map((x) => x.value) : as?.draft?.recipients;
    inputCase = key; draftVersion = as?.draft?.version || 0;
    const active = model.state === 'active' && as?.state === 'active';
    const waiting = model.pending_action?.state === 'pending';
    const blocked = as?.state === 'failed' || model.pending_action?.state === 'failed';
    const disabled = waiting || (model.research && blocked);
    panel.innerHTML = '<h1>Оценка 4К</h1><p>Ситуаций в плане: ' + model.planned_total + '</p><p data-timer></p><p role="status" aria-live="polite"></p>' +
      (model.waiting_for_result ? '<h2>Ответы сохранены</h2><p>Ожидаем результаты оценки.</p><button class="primary-button" data-result>Перейти к результату</button>' +
          (model.research ? '<a href="/users/assessment/' + encodeURIComponent(identity) + '/research-export" download>Скачать разбор (HTML и JSON)</a>' : '') :
        active ? '<h2>Ситуация ' + (as.position + 1) + '</h2><p data-assessment-material style="white-space:pre-wrap">' + escape(as.scene) + '</p><p data-assessment-material style="white-space:pre-wrap">' + escape(as.assignment) + '</p>' +
          '<div>' + Object.entries(as.materials).map(([id, value]) => '<details data-assessment-material open><summary>' + escape(id) + '</summary><p style="white-space:pre-wrap">' + escape(value) + '</p></details>').join('') + '</div>' +
          '<ol>' + as.history.filter((x) => x.kind === 'turn').map((x) => '<li data-assessment-role="' + (x.author === 'participant' ? 'own' : 'other') + '"><strong>' + escape(x.author === 'participant' ? 'Вы' : as.actors.find((a) => a.id === x.author)?.name || 'Ведущий') + '</strong> → ' + escape(x.recipients.join(', ')) + '<p style="white-space:pre-wrap">' + escape(x.text) + '</p></li>').join('') + '</ol>' +
          '<label>Ваш ответ<textarea rows="6" maxlength="100000">' + escape(text || '') + '</textarea></label><fieldset><legend>Адресаты</legend>' +
          [...as.actors, { id: 'participant', name: 'Письменный итог' }].map((a) => '<label><input type="checkbox" value="' + escape(a.id) + '" ' + ((Array.isArray(selected) ? selected : as.default_recipients).includes(a.id) ? 'checked' : '') + '>' + escape(a.name) + '</label>').join('') + '</fieldset>' +
          '<button class="ghost-button" data-command="turn" ' + (disabled ? 'disabled' : '') + '>Отправить</button><button class="primary-button" data-command="submit" ' + (disabled ? 'disabled' : '') + '>Сдать итог ситуации</button>' :
          '<p>' + (as?.state === 'failed' ? 'Материалы не удалось подготовить. Повторите обработку сохранённого шага.' : ['preparing', 'waiting'].includes(model.state) ? 'Готовим материалы ситуации.' : model.state === 'between' ? 'Перерыв. Таймер ответов остановлен.' : 'Материалы готовы.') + '</p>' +
          (as?.state === 'failed' ? '' : '<button data-command="' + (model.position === 0 ? 'start' : 'next') + '">' + (model.research && model.position === 0 ? 'Начать оценку' : 'Открыть ситуацию') + '</button>')) +
      (!model.waiting_for_result ? '<button data-command="finish">Завершить оценку с сохранёнными ответами</button>' : '') +
      (model.pending_action?.state === 'failed' || as?.state === 'failed' ? '<button data-command="retry">Повторить обработку сохранённого шага</button>' : '') +
      (model.research && blocked ? '<button data-command="skip">Пропустить ситуацию и перейти дальше</button>' : '') +
      '<button class="ghost-button" data-refresh>Проверить состояние</button><button class="ghost-button" data-home>Мои оценки</button>';
    panel.querySelector('[data-timer]').textContent = 'Осталось ' + Math.ceil(model.remaining_seconds / 60) + ' мин.' + (model.calendar_deadline ? ' Срок: ' + new Date(model.calendar_deadline).toLocaleString('ru-RU') : ' Время начнётся при открытии первой ситуации.');
    if (waiting) feedback('Ответ сохранён. Ожидаем ответ собеседников.');
    if (model.pending_action?.state === 'failed') feedback('Ответ сохранён. Обработка не завершилась; повторите сохранённый шаг.');
    if (model.research && blocked) feedback('Введённые ответы сохранены. Таймер ответов остановлен. Повторите шаг или явно пропустите ситуацию.');
    const problem = model.problems?.[0];
    if (problem) {
      const action = problem.allowed_actions.includes('retry_saved_step') &&
        (model.pending_action?.state === 'failed' || as?.state === 'failed')
        ? ' Повторите обработку сохранённого шага.'
        : problem.allowed_actions.length ? ' Обратитесь к администратору оценки.' : '';
      feedback(problem.message + action);
    }
    panel.querySelector('[data-home]').onclick = async () => {
      const { loadDashboard } = await import('../screen-loaders.js');
      const { openDashboard } = await loadDashboard();
      if (current()) openDashboard();
    };
    panel.querySelector('[data-result]')?.addEventListener('click', async () => {
      const { loadProcessing } = await import('../screen-loaders.js');
      const { openProcessing } = await loadProcessing();
      if (current()) openProcessing({ cycleId: identity, confirmedCollection: { collection_status: 'collection_closed', close_reason: model.close_reason } });
    });
    panel.querySelector('[data-refresh]').onclick = () => { void refresh(); };
    panel.querySelectorAll('[data-command]').forEach((button) => { button.onclick = () => { void command(button.dataset.command); }; });
    panel.querySelector('textarea')?.addEventListener('input', save);
    panel.querySelectorAll('input[type=checkbox]').forEach((x) => x.addEventListener('change', save));
  };
  const contentKey = (value) => JSON.stringify([value.research, value.state, value.position, value.pending_action, value.problems, value.current_situation?.situation_id, value.current_situation?.revision, value.current_situation?.history.map((x) => x.id), value.current_situation?.materials]);
  const refresh = async () => {
    if (busy || !current()) return;
    try { await saving; const next = await api(); const changed = !model || contentKey(next) !== contentKey(model); model = next;
      if (changed) render();
      else panel.querySelector('[data-timer]').textContent = 'Осталось ' + Math.ceil(model.remaining_seconds / 60) + ' мин.' + (model.calendar_deadline ? ' Срок: ' + new Date(model.calendar_deadline).toLocaleString('ru-RU') : ' Время начнётся при открытии первой ситуации.'); }
    catch (error) { feedback(error.message); }
  };
  const readInput = () => ({ text: panel.querySelector('textarea')?.value || '', recipients: [...panel.querySelectorAll('input[type=checkbox]:checked')].map((x) => x.value) });
  const save = () => {
    const value = readInput(); const as = model.current_situation;
    saving = saving.then(async () => {
      const saved = await api('/' + as.situation_id + '/draft', { method: 'PUT', body: JSON.stringify({ ...value, expected_version: draftVersion }) });
      draftVersion = saved.version; if (model.current_situation?.situation_id === as.situation_id) model.current_situation.draft = saved;
    }).catch((error) => { feedback('Черновик не сохранён: ' + error.message); throw error; });
    saving.catch(() => {});
  };
  const command = async (kind) => {
    if (busy || !current()) return;
    if (kind === 'skip' && !window.confirm('Пропустить эту ситуацию? Введённое сохранится, но ситуация не будет считаться сданной.')) return;
    if (kind === 'finish' && !window.confirm('Завершить оценку? Будут сохранены уже предъявленные ситуации и ответы.')) return;
    if (pending && pending.kind !== kind) { feedback('Сначала повторите предыдущее действие для проверки сохранённого запроса.'); return; }
    busy = true;
    try {
      await saving;
      if (!pending) pending = { request_id: crypto.randomUUID(), kind, expected_position: model.position, situation_id: model.current_situation?.situation_id, expected_revision: model.current_situation?.revision,
        turn_id: crypto.randomUUID(), ...readInput() };
      let retryConflict = false;
      try {
        await api('/commands', { method: 'POST', body: JSON.stringify(pending) });
      } catch (error) {
        if (kind !== 'retry' || error.status !== 409) throw error;
        retryConflict = true;
      }
      pending = null;
      model = await api(); render();
      if (retryConflict) {
        const status = panel.querySelector('[role=status]')?.textContent;
        feedback('Условия повтора изменились. ' + (status || 'Состояние оценки обновлено.'));
      }
    } catch (error) { feedback(error.message + (pending ? ' Повторите действие для проверки сохранённого запроса.' : '')); }
    finally { busy = false; }
  };
  panel.innerHTML = '<h1>Оценка 4К</h1><p role="status">Проверяем сохранённое состояние…</p>';
  try { model = await api('/prepare', { method: 'POST' }); render(); }
  catch (error) { feedback(error.message); }
  const poll = window.setInterval(() => { if (!current()) window.clearInterval(poll); else void refresh(); }, 3000);
}

export async function openAssignedAssessment() {
  const owner = state.pendingUser?.id; const epoch = state.identityEpoch;
  if (!owner) return;
  const model = await readApiResponse(await fetch('/users/' + owner + '/acquaintance', { credentials: 'same-origin' }), 'Не удалось прочитать назначение оценки.');
  if (state.pendingUser?.id !== owner || state.identityEpoch !== epoch) return;
  if (model.assigned_assessment && model.assigned_assessment.status !== 'awaiting_profile') {
    await openAssessmentRun(model.assigned_assessment.assessment_id);
  } else {
    const { openOnboardingScreen } = await import('../screen-loaders.js');
    await openOnboardingScreen();
  }
}
