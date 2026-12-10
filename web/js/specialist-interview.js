import { createOperationId, readApiResponse } from './api.js';

const request = async (path, body) => readApiResponse(await fetch('/users/assessment/' + path, {
  credentials: 'same-origin', method: body ? 'POST' : 'GET',
  headers: { 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}),
}), 'Не удалось сохранить состояние оценки.');

export const runAssignmentAssessment = async ({ container, assignmentId, profileId, isCurrent }) => {
  let assessment = await request(`assignments/${assignmentId}/open`, { personalized_profile_id: profileId });
  const textElement = (tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  const show = async () => {
    if (!isCurrent()) return;
    container.replaceChildren();
    if (assessment.status === 'awaiting_report') {
      container.append(textElement('p', 'Ответы сохранены. Ожидайте отчёт.'));
      return;
    }
    let situation = assessment.current;
    const base = `started/${assessment.assessment_id}/situations/${situation.as_id}`;
    if (['pending', 'preparing'].includes(situation.status)) {
      container.append(textElement('p', 'Подготавливаем ситуацию…'));
      assessment = await request(base + '/prepare', {});
      if (!isCurrent()) return;
      situation = assessment.current;
      if (situation.status === 'preparing') {
        window.setTimeout(async () => {
          if (!isCurrent()) return;
          assessment = await request(`started/${assessment.assessment_id}`);
          await show();
        }, 1000);
        return;
      }
      container.replaceChildren();
    }
    if (situation.status === 'failed') {
      container.append(textElement('p', 'Подготовка остановлена. ' + situation.findings.join(' ')));
      return;
    }
    for (const material of situation.materials || []) {
      const article = document.createElement('article');
      article.append(textElement('h3', `${material.id} — ${material.title}`), textElement('p', material.text));
      container.append(article);
    }
    for (const turn of situation.history || []) {
      if (turn.kind !== 'material_delivery') {
        container.append(textElement('p', `${turn.author === 'participant' ? 'Вы' : (situation.actors || []).find((actor) => actor.id === turn.author)?.name || turn.author} · ${turn.text}`));
      } else if (!(situation.materials || []).some((material) => material.id === turn.material_id)) {
        container.append(textElement('p', `${turn.material_id} · ${turn.text}`));
      }
    }
    const draftKey = `specialist-as-draft:${assignmentId}:${situation.as_id}`;
    const pendingKey = `specialist-as-command:${assignmentId}:${situation.as_id}`;
    const editor = document.createElement('textarea');
    editor.setAttribute('aria-label', 'Ваш ответ');
    editor.className = 'onboarding-answer';
    editor.value = window.sessionStorage.getItem(draftKey) || '';
    editor.addEventListener('input', () => window.sessionStorage.setItem(draftKey, editor.value));
    const recipient = document.createElement('select');
    recipient.setAttribute('aria-label', 'Получатель сообщения');
    recipient.append(new Option('Общий разговор', ''));
    for (const actor of situation.actors || []) recipient.append(new Option(actor.name, actor.id));
    const error = textElement('p', '');
    error.setAttribute('role', 'status');
    const send = textElement('button', 'Отправить реплику');
    const finish = textElement('button', 'Сдать результат');
    send.type = finish.type = 'button';
    send.className = 'secondary-button';
    finish.className = 'primary-button';
    send.hidden = !(situation.actors || []).length;
    recipient.hidden = send.hidden;
    const submit = async (final) => {
      if (!editor.value.trim()) return;
      send.disabled = finish.disabled = true;
      try {
        const pending = JSON.parse(window.sessionStorage.getItem(pendingKey) || 'null') || {
          path: base + (final ? '/submit' : '/turns'), body: { request_id: createOperationId(), content: editor.value,
            ...(!final ? { recipients: recipient.value ? [recipient.value] : (situation.actors || []).map((actor) => actor.id) } : {}) },
        };
        window.sessionStorage.setItem(pendingKey, JSON.stringify(pending));
        assessment = await request(pending.path, pending.body);
        window.sessionStorage.removeItem(pendingKey);
        window.sessionStorage.removeItem(draftKey);
        if (isCurrent()) await show();
      } catch (failure) {
        error.textContent = failure.message;
        send.disabled = finish.disabled = false;
      }
    };
    send.addEventListener('click', () => void submit(false));
    finish.addEventListener('click', () => void submit(true));
    container.append(editor, recipient, send, finish, error);
  };
  await show();
};
