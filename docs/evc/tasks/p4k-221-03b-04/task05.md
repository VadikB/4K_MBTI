# №05 · Фоновый М6 по закрытым AS · 2.2.2

Поручение владельца: №05 v3, отдельная ветка от main efd7bd46, версия 2.2.2,
сохранённые AS/задания №04, один LLM-разбор на AS×IndicatorID, после review/CI
squash merge. branch_push/pr/merge/version_bump=true, deploy=false до №07;
artifact_publish=false для официальных норм/default. Ветка codex/p4k-222-05,
дерево USER_WORKTREES/p4k-222-05. Основной грязный checkout не затрагивается.

## Источники и решения

Архив v3 SHA-256 542a57aa19fc7ecfc6c884ebf5dd5651e40bd743cfa775a33c1bcff7355cbdb6,
прочитаны 00_Architecture_and_order и 05_M6_Background полностью. Требования архива
не подменяют полномочие сообщения владельца. M6_v1.9_WORKING.docx SHA-256
64db8ffb3374160ad0306a06fc011ec8265882c903a8983a62f1546bbfab963c,
прочитан полный текст с таблицей: §§1–4, WORKING/CURRENT=NO, 10.12.2026.
Новая интеграция применяет именно это рабочее основание по постановке владельца,
не переутверждает методологию. Documents skill использован только для чтения.

Прочитаны AGENTS/README/CONTRIBUTING, workflow/verification-matrix, task-template,
decision-register и первичные CONTRIBUTING-MERGE-AUTH-01/SYN-CONTOUR-OWNERSHIP;
неизменённые artifact-recipe/context/Registry/Change01/task manifest и review-checklist
повторно используются из №04. ADR-002 C-45/54 изучен как заменяемый стык: v3 прямо
исключает interim/Evidence/IA/admission/ASK, сохраняет происхождение и версии фактов.
Вход: assessment-closed-as/1, frozen plan, фактическая history и Problems №04.

Read-only проверены только две сохранённые собственные синтетические test-БД
localhost:55439: исходные plan/closed checksums неизменны, M6 queued/priority=3.
Обе программы явно связаны с опубликованной M2 version id=2; источник матрицы
ac2914422dbce427616d489821db98572b702a8e491879b6758d9387eebc511c.
Это факт этих назначений, не универсальная подмена собственного конструкта STUD.
Новый resolver проверяет выбранную publication/definition/source и версии каждой
цели, без fallback на текущую Specialist matrix. Полная анкета, identity и самооценка
в запрос не входят. Роль и контекст — закреплённые условия самой AS.

## Результат и границы

- Один постоянный dispatcher/общий provider resource №04. Факт m6 fan-out без LLM
  создаёт все логические пары в паспортном порядке; одна AS разбирается последовательно.
  Один provider request на попытку пары, один принятый immutable результат; повтор
  только технически неуспешной пары с прежним frozen input, без пересчёта успешных.
- Вход: полная фактическая запись одной closed AS, фактические аудитории/выдачи/конец,
  наблюдательные условия и связанные дефекты; одна цель М5 и один критерий М2 с
  названием/Evidence Pattern/L0–L3. Никакого серверного исключения условной цели.
- JSON для №06: identity Assessment/AS/Indicator, source/criterion/prompt/provider refs,
  уровень либо причина его отсутствия, возможность/основания, дословные цитаты участника
  с ID/позициями, обоснование. Технический failure не является личной оценкой.
- Снимки/история №04 и предыдущие результаты не переписываются. Полное множество
  закрытых AS и readiness передаётся №06, числовой итог и отчёт здесь не реализуются.
- Физическое удаление старых Evidence/IA/admission/C-54/ASK producers, workers,
  маршрутов записи, prompts/флагов и исключённых тестов. Историческое чтение и полезные
  независимые расчёты сохраняются узкими read-only адаптерами до замены расчёта в №06.

## Проверки и откат

Unit: все исходы М6.3, дословность/авторство/ID/порядок цитат, no-opportunity vs
insufficient-data vs technical, версия М2/собственный конструкт, отсутствие PII анкеты.
DB/HTTP: saved №04, AS1 анализируется при AS2, 55 пар/39 уникальных для девяти SPEC,
SPEC.06=5, события/lease/replay/dedup/ошибка одной пары и сохранение остальных,
partial expiry/unpresented, непрерывность P1→P2→P3. Provider controlled и stock HTTP
mock различаются; внешний paid LLM не разрешён. Полный локальный backend/HTTP/integration,
frontend build/tests по изменениям и обязательный CI точного PR head.

Откат: 2.2.1, новые таблицы/записи сохраняются, M6 handler не работает, queued closed-AS
не теряются. Старую цепочку не восстанавливать. Общий TEST остаётся прежним до №07.
Открытых решений для зависимой реализации не выявлено. Реальные назначения/PII,
платные вызовы, новая официальная публикация и №06–07 не входят в допуск.
