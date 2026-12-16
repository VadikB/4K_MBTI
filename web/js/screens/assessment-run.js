import { installAssessmentClipboardPolicy } from '../assessment-clipboard.js';
import { ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED } from '../config.js';
import { state } from '../state.js';
import { hideAllPanels } from '../router.js';
import { readApiResponse, fetchWithDeadline as fetch } from '../api.js';

const escape = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const answerKinds = ['turn', 'submit'];
const emptyAudience = { allowed: [], default: [] };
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
  let model;
  let editor = null;
  let saving = Promise.resolve();
  let pending = null;
  let busy = false;
  let notice = '';
  let draftNotice = '';
  let readSequence = 0;
  let appliedRead = 0;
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
  const allowed = (kind) => Array.isArray(model?.allowed_actions) && model.allowed_actions.includes(kind) &&
    (kind !== 'retry' || Boolean(model.retry_target &&
      model.retry_target.situation_id === model.current_situation?.situation_id));
  const audienceOptions = (as, kind) => as?.recipient_options?.[kind] ?? emptyAudience;
  const invalidAudience = (kind) => editor?.choices[kind].some((id) => !audienceOptions(model.current_situation, kind).allowed.includes(id));
  const canSend = (kind) => allowed(kind) && !busy && (!pending || pending.request.kind === kind) &&
    (!answerKinds.includes(kind) || Boolean(editor && !invalidAudience(kind)));
  const syncControls = () => {
    if (!current()) return;
    for (const button of panel.querySelectorAll('[data-command]')) button.disabled = !canSend(button.dataset.command);
    for (const kind of answerKinds) {
      panel.querySelector(`[data-audience="${kind}"] [data-audience-warning]`)?.classList.toggle('hidden', !invalidAudience(kind));
    }
    const receiptButton = panel.querySelector('[data-receipt]');
    if (receiptButton) {
      receiptButton.classList.toggle('hidden', !pending);
      receiptButton.disabled = busy;
    }
    feedback([notice, model?.status_message || draftNotice].filter(Boolean).join(' '));
  };
  const timer = () => {
    panel.querySelector('[data-timer]').textContent = 'Осталось ' + Math.ceil(model.remaining_seconds / 60) + ' мин.' +
      (model.calendar_deadline ? ' Срок: ' + new Date(model.calendar_deadline).toLocaleString('ru-RU') : ' Время начнётся при открытии первой ситуации.');
  };
  const renderAudience = (as, kind, legend) => {
    const options = audienceOptions(as, kind).allowed;
    if (!options.length && !invalidAudience(kind)) return '';
    const fields = options.map((id) => {
      const name = id === 'participant' ? (kind === 'turn' ? 'Себе' : 'Письменный итог') : as.actors.find((item) => item.id === id)?.name || id;
      return '<label><input type="checkbox" value="' + escape(id) + '" ' +
        (editor.choices[kind].includes(id) ? 'checked' : '') + '>' + escape(name) + '</label>';
    }).join('');
    return '<fieldset data-audience="' + kind + '"><legend>' + legend + '</legend>' + fields +
      '<div class="hidden" data-audience-warning><p>Прежний список недоступен. Выберите получателей заново.</p>' +
      '<button class="ghost-button" data-clear-audience>Очистить прежний выбор</button></div></fieldset>';
  };
  const render = () => {
    if (!current()) return;
    const as = model.current_situation;
    const active = model.state === 'active' && as?.state === 'active';
    if (active) syncEditor(as);
    else editor = null;
    const opening = model.position === 0 ? 'start' : 'next';
    panel.innerHTML = '<h1>Оценка 4К</h1><p>Ситуаций в плане: ' + model.planned_total + '</p><p data-timer></p><p role="status" aria-live="polite"></p>' +
      (model.waiting_for_result ? '<h2>Ответы сохранены</h2><p>Ожидаем результаты оценки.</p><button class="primary-button" data-result>Перейти к результату</button>' +
          (model.research ? '<a href="/users/assessment/' + encodeURIComponent(identity) + '/research-export" download>Скачать разбор (HTML и JSON)</a>' : '') :
        active ? '<h2>Ситуация ' + (as.position + 1) + '</h2><p data-assessment-material style="white-space:pre-wrap">' + escape(as.scene) + '</p><p data-assessment-material style="white-space:pre-wrap">' + escape(as.assignment) + '</p>' +
          '<div>' + Object.entries(as.materials).map(([id, value]) => '<details data-assessment-material open><summary>' + escape(id) + '</summary><p style="white-space:pre-wrap">' + escape(value) + '</p></details>').join('') + '</div>' +
          '<ol>' + as.history.filter((x) => x.kind === 'turn').map((x) => '<li data-assessment-role="' + (x.author === 'participant' ? 'own' : 'other') + '"><strong>' + escape(x.author === 'participant' ? 'Вы' : as.actors.find((a) => a.id === x.author)?.name || 'Ведущий') + '</strong> → ' + escape(x.recipients.join(', ')) + '<p style="white-space:pre-wrap">' + escape(x.text) + '</p></li>').join('') + '</ol>' +
          '<label>Ваш ответ<textarea rows="6" maxlength="100000">' + escape(editor.text) + '</textarea></label>' +
          renderAudience(as, 'turn', 'Адресаты хода') + renderAudience(as, 'submit', 'Получатели итога') +
          '<button class="ghost-button" data-command="turn" ' + (allowed('turn') ? '' : 'disabled') + '>Отправить</button>' +
          '<button class="primary-button" data-command="submit" ' + (allowed('submit') ? '' : 'disabled') + '>Сдать итог ситуации</button>' :
          (model.state === 'between' && !model.status_message ? '<p>Перерыв. Таймер ответов остановлен.</p>' : '') +
          (allowed(opening) ? '<button data-command="' + opening + '">' +
            (model.research && opening === 'start' ? 'Начать оценку' : 'Открыть ситуацию') + '</button>' : '')) +
      (allowed('finish') ? '<button data-command="finish">Завершить оценку с сохранёнными ответами</button>' : '') +
      (allowed('retry') ? '<button data-command="retry">Повторить обработку сохранённого шага</button>' : '') +
      (allowed('skip') ? '<button data-command="skip">Пропустить ситуацию и перейти дальше</button>' : '') +
      '<button class="ghost-button hidden" data-receipt>Проверить отправку</button>' +
      '<button class="ghost-button" data-refresh>Проверить состояние</button><button class="ghost-button" data-home>Мои оценки</button>';
    timer();
    syncControls();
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
    panel.querySelector('[data-receipt]').onclick = () => { if (pending) void runExclusive(() => verifyReceipt(true)); };
    panel.querySelectorAll('[data-command]').forEach((button) => { button.onclick = () => { void command(button.dataset.command); }; });
    panel.querySelector('textarea')?.addEventListener('input', () => save());
    for (const group of panel.querySelectorAll('[data-audience]')) {
      const kind = group.dataset.audience;
      group.addEventListener('change', () => save(kind));
      group.querySelector('[data-clear-audience]').onclick = () => {
        for (const field of group.querySelectorAll('input[type=checkbox]:checked')) field.checked = false;
        save(kind);
      };
    }
  };
  const contentKey = (value) => JSON.stringify([
    value.research, value.state, value.position, value.pending_action,
    value.allowed_actions, value.status_message, value.retry_target,
    value.current_situation?.situation_id, value.current_situation?.state, value.current_situation?.revision,
    value.current_situation?.draft?.version, value.current_situation?.recipient_options,
    value.current_situation?.history.map((x) => x.id), value.current_situation?.materials,
  ]);
  const showUnavailable = (error) => {
    if (!current() || !model || ![401, 403, 404].includes(error.status)) return false;
    pending = null;
    notice = '';
    model = { ...model, state: 'unavailable', current_situation: null, pending_action: null,
      waiting_for_result: false, allowed_actions: [], retry_target: null, status_message: 'Оценка недоступна.' };
    render();
    return true;
  };
  const readModel = async () => {
    const reading = ++readSequence;
    try {
      const next = await api();
      if (reading <= appliedRead) return;
      const before = model?.current_situation;
      const after = next.current_situation;
      if (model && (next.position < model.position ||
          (model.waiting_for_result && !next.waiting_for_result) ||
          (!next.waiting_for_result && next.position === model.position && before &&
            (after?.situation_id !== before.situation_id || after.revision < before.revision)))) return;
      if (before && after?.situation_id === before.situation_id && after.revision === before.revision &&
          (after.draft?.version ?? 0) < (before.draft?.version ?? 0)) {
        after.draft = before.draft;
      }
      appliedRead = reading;
      const changed = !model || contentKey(next) !== contentKey(model);
      model = next;
      if (changed) render();
      else timer();
    } catch (error) {
      if (reading <= appliedRead) return;
      if (showUnavailable(error)) {
        appliedRead = reading;
        return;
      }
      throw error;
    }
  };
  const refresh = async () => {
    if (busy || !current()) return;
    try { await readModel(); }
    catch (error) { feedback(error.message); }
  };
  const readText = () => panel.querySelector('textarea')?.value ?? '';
  const readRecipients = (kind) => [...panel.querySelectorAll(`[data-audience="${kind}"] input[type=checkbox]:checked`)].map((field) => field.value);
  const queueDraft = (draft) => {
    const revision = draft.revision;
    const value = { text: draft.text, recipients: draft.choices.turn, recipient_choices: draft.choices,
      edit_id: draft.editId, expected_revision: revision };
    const sameScope = () => current() && editor === draft && draft.revision === revision;
    saving = saving.then(async () => {
      if (!sameScope() || !draft.dirty || draft.editId !== value.edit_id) return;
      try {
        const saved = await api('/' + draft.situationId + '/draft', {
          method: 'PUT', body: JSON.stringify({ ...value, expected_version: draft.version }),
        });
        if (!sameScope() || draft.confirmedRevision === revision || saved.version < draft.version) return;
        draft.version = saved.version;
        model.current_situation.draft = saved;
        if (draft.editId === value.edit_id) {
          draft.dirty = false;
          draftNotice = '';
          syncControls();
        }
      } catch (error) {
        if (!sameScope() || draft.editId !== value.edit_id) return;
        if (showUnavailable(error)) return;
        draftNotice = 'Черновик пока не сохранён.';
        syncControls();
        if (error.status === 409) void refresh();
      }
    });
  };
  const syncEditor = (as) => {
    const stored = as.draft ?? {};
    const choices = Object.fromEntries(answerKinds.map((kind) => [kind,
      stored.recipient_choices?.[kind] ?? stored.recipients ?? audienceOptions(as, kind).default]));
    const value = { text: stored.text ?? '', choices, editId: stored.edit_id ?? null };
    const version = stored.version ?? 0;
    if (editor?.situationId !== as.situation_id) {
      editor = { ...value, situationId: as.situation_id, revision: as.revision, version, dirty: false, confirmedRevision: null };
      draftNotice = '';
      return;
    }
    const revisionChanged = editor.revision !== as.revision;
    editor.revision = as.revision;
    const waitingForReceipt = pending?.request.situation_id === as.situation_id && Boolean(pending.request.text);
    if (!editor.dirty && !waitingForReceipt && editor.confirmedRevision !== as.revision && version >= editor.version) {
      Object.assign(editor, value, { confirmedRevision: null });
    }
    editor.version = Math.max(editor.version, version);
    if (revisionChanged && editor.dirty) queueDraft(editor);
  };
  const save = (kind) => {
    if (!editor) return;
    if (kind) editor.choices = { ...editor.choices, [kind]: readRecipients(kind) };
    Object.assign(editor, { text: readText(), editId: crypto.randomUUID(), dirty: true });
    syncControls();
    queueDraft(editor);
  };
  const accepted = async (sent) => {
    pending = null;
    notice = '';
    const { request } = sent;
    if (request.text && editor && editor === sent.editor && editor.editId === sent.editId && editor.text === request.text) {
      Object.assign(editor, { text: '', editId: null, dirty: false, confirmedRevision: request.expected_revision });
      draftNotice = '';
      render();
    }
    await readModel();
  };
  const conflictMessage = (kind, code) => {
    if (code === 'ASSESSMENT_COLLECTION_CLOSED') return 'Сбор ответов завершён.';
    if (kind === 'retry') return 'Условия повтора изменились.';
    if (code === 'ASSESSMENT_AUDIENCE_INVALID') return 'Некоторые получатели недоступны. Выберите получателей заново.';
    if (code === 'ASSESSMENT_ACTION_PENDING') return 'Предыдущая команда уже принята.';
    if (code === 'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT') return 'Этот ключ уже связан с другой командой.';
    return 'Команда отклонена. Проверьте текущее состояние.';
  };
  const rejected = async (sent, error) => {
    pending = null;
    if (showUnavailable(error)) return;
    if (sent.request.text && editor && editor === sent.editor) editor.dirty = true;
    if (error.status === 409) {
      notice = conflictMessage(sent.request.kind, error.code ?? error.message);
      await readModel();
    } else {
      notice = 'Не удалось выполнить команду.';
    }
  };
  const deliver = async (sent, checkAfterUncertain) => {
    try {
      await api('/commands', { method: 'POST', body: sent.body });
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408 && !error.outcomeUnknown) {
        await rejected(sent, error);
      } else {
        notice = 'Отправка пока не подтверждена.';
        if (checkAfterUncertain) await verifyReceipt(false);
      }
      return;
    }
    await accepted(sent);
  };
  const verifyReceipt = async (allowDelivery) => {
    const sent = pending;
    if (!sent) return;
    const id = sent.request.request_id;
    const receipt = await api('/receipt?request_id=' + encodeURIComponent(id), { cache: 'no-store' });
    if (receipt.request_id !== id || typeof receipt.accepted !== 'boolean') throw new Error('Не удалось проверить отправку.');
    if (receipt.accepted) {
      if (receipt.kind && receipt.kind !== sent.request.kind) throw new Error('Не удалось проверить отправку.');
      await accepted(sent);
    } else if (allowDelivery) {
      await deliver(sent, false);
    } else {
      await readModel();
    }
  };
  const runExclusive = async (operation) => {
    if (busy || !current()) return;
    busy = true;
    appliedRead = ++readSequence;
    syncControls();
    try {
      await operation();
    } catch (error) {
      if (!showUnavailable(error)) notice = pending ? 'Не удалось проверить отправку.' : 'Не удалось обновить состояние оценки.';
    } finally {
      busy = false;
      syncControls();
    }
  };
  const command = async (kind) => {
    if (!current() || !canSend(kind)) return;
    if (pending) {
      await runExclusive(() => verifyReceipt(true));
      return;
    }
    if (kind === 'skip' && !window.confirm('Пропустить эту ситуацию? Введённое сохранится, но ситуация не будет считаться сданной.')) return;
    if (kind === 'finish' && !window.confirm('Завершить оценку? Будут сохранены уже предъявленные ситуации и ответы.')) return;
    const as = model.current_situation;
    const request = { request_id: crypto.randomUUID(), kind, expected_position: model.position,
      situation_id: as?.situation_id, expected_revision: as?.revision };
    if (kind === 'retry') {
      const { work_id, action_id, failure_version } = model.retry_target;
      Object.assign(request, { work_id, action_id, failure_version });
    } else if (answerKinds.includes(kind)) {
      const input = { text: readText(), recipients: readRecipients(kind) };
      const selected = editor.choices[kind];
      if (input.text !== editor.text || input.recipients.length !== selected.length ||
          input.recipients.some((id) => !selected.includes(id))) {
        Object.assign(editor, { text: input.text, choices: { ...editor.choices, [kind]: input.recipients },
          editId: crypto.randomUUID(), dirty: true });
      }
      Object.assign(request, input, { turn_id: crypto.randomUUID(), draft_version: editor.version });
      if (editor.editId) request.draft_edit_id = editor.editId;
    }
    pending = { request, body: JSON.stringify(request), editor, editId: editor?.editId };
    notice = 'Отправляем команду.';
    await runExclusive(() => deliver(pending, true));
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
