import { readApiResponse } from '../../api.js';
import { escapeHtml as escape } from '../../utils/format.js';
let initialized = false;

export const initializeM5Lab = async () => {
  const root = document.getElementById('m5-lab');
  if (!root || initialized) return;
  initialized = true;
  root.innerHTML = '<h2>Assessment · Проверка материала</h2><p>Просмотр закреплённого паспорта и фактической истории. Замечание сохраняется в разделе «Проблемы».</p>' +
    '<form data-review><label>Номер Assessment<input name="assessment" required></label><button>Открыть оценку</button></form><p role="status"></p><div data-cases></div>';
  const status = root.querySelector('[role=status]');
  const api = async (url, options = {}) => readApiResponse(await fetch(url, { credentials: 'same-origin', ...options }), 'Не удалось прочитать оценку.');
  root.querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const identity = new FormData(event.currentTarget).get('assessment').trim();
    try {
      const model = await api('/users/assessment/' + encodeURIComponent(identity) + '/review');
      root.querySelector('[data-cases]').innerHTML = model.situations.map((as) => '<article class="card card--lg"><h3>' + escape(as.case_id) + ' · ' + escape(as.case_version) + '</h3><p>' + escape(as.state) + ' · ' + escape(as.situation_id) + '</p>' +
        '<details><summary>Закреплённый паспорт и допуск</summary><pre style="white-space:pre-wrap">' + escape(JSON.stringify({ passport: as.passport, admission: as.admission_json }, null, 2)) + '</pre></details>' +
        '<form data-problem="' + escape(as.situation_id) + '"><fieldset><legend>Фактические записи, на которых основано замечание</legend>' + as.history.map((h) => '<label><input type="checkbox" name="history" value="' + escape(h.id) + '">' + escape([h.occurred_at, h.author, (h.recipients || []).join(', '), h.text || JSON.stringify(h.payload)].join(' · ')) + '</label>').join('') + '</fieldset>' +
        '<label>Код причины<input name="cause" required maxlength="160"></label><label>Требование паспорта<textarea name="requirement" required></textarea></label><label>Обнаруженное расхождение<textarea name="premise" required></textarea></label><label>Последствие<textarea name="consequence" required></textarea></label><label>Проверенные источники<textarea name="sources" required></textarea></label><button>Зарегистрировать проблему</button></form></article>').join('');
      status.textContent = model.situations.length ? 'Материал и история прочитаны.' : 'Предъявленных или подготовленных ситуаций пока нет.';
      root.querySelectorAll('[data-problem]').forEach((form) => form.addEventListener('submit', async (e) => {
        e.preventDefault(); const data = new FormData(form);
        const history = data.getAll('history');
        if (!history.length) { status.textContent = 'Выберите фактические записи для основания замечания.'; return; }
        try {
          await api('/users/assessment/' + encodeURIComponent(identity) + '/runtime/' + encodeURIComponent(form.dataset.problem) + '/problems', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
              cause_key: data.get('cause'), requirement: data.get('requirement'), premise: data.get('premise'),
              consequence: data.get('consequence'), sources_checked: [data.get('sources')], history_ids: history,
            }),
          });
          status.textContent = 'Замечание сохранено. Карточка доступна в разделе «Проблемы».';
        } catch (error) { status.textContent = error.message; }
      }));
    } catch (error) { status.textContent = error.message; }
  });
};
