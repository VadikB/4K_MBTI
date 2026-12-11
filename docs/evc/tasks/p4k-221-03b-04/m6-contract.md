# Assessment M6, контракт 1

Основание — №05 v3, М6 v1.9 WORKING §§1–4, CURRENT=NO. PM-05 разбирает факты
только закрытой AS. Числовое агрегирование и отчёт — №06. Реальные LLM и
методологическая приёмка не подменяются техническими controlled-проверками.

## Вход и очередь

Событие `assessment_work(kind=m6,priority=3)` с `assessment-closed-as/1` из №04
содержит закрытый снимок/checksum. Fan-out сверяет его с immutable AS и планом,
разрешает опубликованный конструкт М2 именно этой программы и фиксирует по одной
`assessment_m6_pairs` на `(situation_id,indicator_id)` в порядке целей паспорта.
Корневое событие завершается после атомарного создания всех пар, не после LLM.
Каждая пара ссылается на работу `kind=m6_indicator,priority=3`; внутри AS
следующая ожидает окончания/технического failed предыдущей. Между AS используется
та же общая мощность и выбор 1→2→3, без прерывания начатого запроса.

`input_json/input_checksum` неизменяемы: одна AS, реальный context роли, история
с ID/авторами/адресатами/временем и материалами, подготовленные и фактически
выданные тексты различены, причина конца, состояние, partial draft, дефекты.
Цель — IndicatorID/версия М2, полные Место/Условие/Самостоятельное действие.
Критерий — название, Evidence Pattern, L0–L3, Skill/Component и publication/matrix
refs. Фиксируются внешние инструкции М6, provider/endpoint/model/parameters.
Полные профиль, identity, анкета и самооценка не передаются. Неотправленный
черновик сохранён как факт, но не получает ID фактически отправленного хода.

Одна попытка пары — один provider request на весь этот вход. Отдельных Evidence,
IA/admission, C-54 и оценочных ASK нет. Никакая отметка об условной ветви не удаляет
цель: возможность и альтернативу определяет LLM по полной записи, затем сервер
проверяет поля, ссылки/авторство и дословность цитат.

## Результат пары

`assessment_m6_results` хранит один immutable `assessment-m6-result/1`:
assessment_id, as_id, CaseID/версия/checksum, source_checksum закрытой записи,
input_checksum, criterion_ref, mechanism_ref и result. Повтор работы не создаёт
нового наблюдения и не заменяет принятую запись.

`result` содержит:
- indicator_id/m2_version;
- outcome: `level`, `no_opportunity`, `insufficient_data`;
- level: L0–L3 при `level`, иначе null;
- opportunity: status (`present/absent/unknown`), basis, history_ids;
- fragments: turn_id, start/end (Unicode, начало включительно/конец исключительно),
  дословная quote; только реальный participant turn этой AS, хронологический порядок;
- rationale: краткое объяснение результата.

L0 без цитат требует ссылки на фактический эпизод возможности. Фактическое L0
сохраняет цитаты. No-opportunity не означает L0. Insufficient-data требует спорных
фрагментов/обоснования. `technical_failure` в ответе LLM не принимается как личный
результат: сохраняется raw attempt и техническое состояние queued/failed.
Невалидная цитата, неизвестный ID/версия, чужое авторство или утрата записи —
технические ошибки. Попытки сохраняются в общей append-only assessment_llm_attempts.
Токен lease ограждает применение: поздний ответ — discarded, без замены результата.

## Передача №06

`assessment-m6-collection/1` содержит assessment_id, plan_checksum,
collection_checksum/collection_closed, expected_pairs/accepted_pairs,
ready_for_total, closed_as и close_events. Каждый AS включает source_checksum,
CaseID/версию, все expected_targets, records с pair ID/input checksum, закреплёнными
целью/критерием и принятым result_json/result_checksum либо техническим состоянием.
Повторный IndicatorID в другой AS остаётся отдельной записью.

`ready_for_total=true` только после конца сбора, завершённого fan-out и принятия
всех пар всех фактически закрытых AS. Непредъявленные позиции не анализируются;
исходный immutable plan остаётся основанием покрытия в №06, не заменяется фактическим
составом. Готовые записи не пересчитываются. Поздние находки Problems возвращаются
отдельно у AS; уже закреплённый вход/результат не переписывается автоматически.
Исправление ранее принятого результата — отдельный прослеживаемый порядок, не retry.

HTTP диагностики (только суперадмин): GET `/users/assessment/{id}/m6`,
POST `/users/assessment/{id}/m6/{work_id}/retry`. Retry допускает только failed
корень/пару, сохраняет источник, расширяет техническое окно попыток. Participant
не управляет М6 и не получает промежуточные оценки через этот интерфейс.

Прежние M6/C-54 читаются через legacy_m6, включая checksum/schema/quote checks,
и прежние GET-маршруты. Старых producers, workers, write endpoints и prompts нет.
