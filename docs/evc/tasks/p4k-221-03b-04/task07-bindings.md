# №07 · Точные event bindings в техническом контексте LLM

Прямое поручение — довести №07 до завершения на общем TEST, сохранив старую историю
и используя новые назначения. Принятое исправление 2.2.5 (PR #354 head7105dca2)
прошло CI48900010450/Full48900010628, слито как main8812f11a;
deploy48962245227 SUCCESS, HTTPS version2.2.5. Владелец отдельно подтвердил версию
и review. Старые frozen AS и данные не переписывались.

## Фактический результат и новый дефект

STUD: все 5 AS, 39/39 принятых пар М6, Total/report/PDF получены;
Assessment152c681f-8996-4e1b-b979-4aac29b72f4d,
report2635ae2d-3e37-4d43-9b6a-3575d2a44ad0. Specialist: 8/9 AS, 50/50 пар М6;
Assessment6873c85b-be97-4850-8d5b-5651b86da862. В AS8 обычный retry восстановил
невалидного адресата; в AS9 шесть исходных provider attempts устойчиво возвращают
R_SPECIALIST вместо единственного frozen fixed recipient participant.
Строгий AS_EVENT_BINDING_CHANGED сохранён. Другой адресат не подставлялся вручную.

В технических execution_constraints уже передавались ID события, kind, items,
fragments, допустимые respondents; явные participant ID, recipient IDs и
actor/audience/recipients каждого frozen события отсутствовали. Модель опиралась
на паспортный идентификатор роли вместо runtime-ID. Исправление передаёт эти
фактические поля из той же generated_json/body. Оно не меняет ни событие, ни
адресата ответа модели, ни director/нормализатор, ни frozen input/prompts.
Character получает прежний ограниченный visible context.

## Источники и границы

Повторно применены неизменённые AGENTS, README, CONTRIBUTING, agent-workflow,
verification-matrix, artifact-recipe, архитектурные context/Registry/Change01,
task manifest и task07/task07-reveal. Прочитаны worker.context/director/process,
passport.messages, runtime recipient/visible scopes и integration runtime.
Предметное основание — frozen event rules и история текущей AS; новых норм нет.

Ветка codex/p4k-226-07-bindings от принятого main8812f11a. Изменение — только
техническая проекция уже закреплённых ID/привязок в LLM-request и регрессия.
Номер следующего PATCH2.2.6 предлагается в готовом draft-кандидате для решения
владельца; это не принятый и не выпущенный номер. До одобрения номера/конкретного
review — не Ready, не merge/deploy. branch_push/pr=true, публикации программ уже
выполнены, production/pilot=false. Владелец принимает конкретный новый кандидат;
после его приёмки обязательны полный CI и штатная автовыкладка.

## Проверки и восстановление

Адресный integration: три попытки с неизвестным R_SPECIALIST остаются rejected,
событие не применено; обычный retry читает точные frozen bindings, provider
возвращает participant, операция завершается. Raw rejected responses, исходные
checksums и тот же AS сохраняются. Общие backend/integration/HTTP на изолированной
test/pytest DB; версия/build/lint/frontend, diff/artifact guards; полный CI после
Ready. Live TEST не выдаётся за PASS до продолжения последнего Specialist.

Откат — main8812f11a/2.2.5. Схема, исторические назначения, материалы и отчёты
не меняются. Токены TEST-сессий остаются на TEST. После отклонения автоматической
проверкой выгрузки архива с owner_token используется headless browser на самом
TEST, наружу — безопасные метрики. Отдельно экспортирован только собственный
synthetic PDF после exact SQL/owner ACL, без state/cookies; он отрисован Poppler
для визуальной проверки. Обход запрета экспорта токена не выполняется.
