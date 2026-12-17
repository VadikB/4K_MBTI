# P4K-LEGACY-03 v3 · Происхождение данных M8 и передача зависимостей

База от 17.12.2026 — `6f25e52c1c73b5b0571dafa5e24d6beb9fbfb77e`, 2.2.29, PR №380. Основания — приложенные `LEGACY-01_evidence/dependency-map.md`, `catalog-evidence.md` и `checks.sql` §07, [дельта LEGACY-02](../p4k-legacy-02/delta.md), [ADM-PATH-04](../p4k-adm-path-04/STATE.md) и [A05 v5](../p4k-61-a05.md).

## Общие данные M8

[Запрос инвентаризации](inventory.sql) выполняет один `SELECT` на изолированной копии в транзакции `READ ONLY`. Для каждой строки он возвращает отношение, ключ, класс и контрольный отпечаток записи. Отпечаток `md5(to_jsonb(row)::text)` сравнивается на одном экземпляре PostgreSQL до и после чтений. Проверки сохранённых checksum C56/C67 и прав выполняются действующими обработчиками Assessment отдельно.

| Набор | KEEP | LEGACY | UNKNOWN |
| --- | --- | --- | --- |
| `m8_results` | Единственный источник `assessment_id`, точный владелец, назначение, закреплённые версии программы, каталога и профиля | Единственный источник `cycle_db_id` с существующим M5 Cycle | Нет доказуемого источника, противоречит связь или снимок |
| `m8_result_revisions` | Родитель KEEP, поля legacy calculation/C46 пусты, идентификаторы и provenance сохранённого C56 согласованы с Assessment | Родитель LEGACY, M6 calculation и C46 принадлежат тому же Cycle | Сирота, смешанный источник, расхождение ID, плана или состава |
| `m8_reports` | Связанная ревизия Results KEEP и согласованные снимки в C67 | Связанная ревизия LEGACY и согласованные ссылки C67 | Расхождение с точным Result/Report или неизвестный источник ревизии |
| `m8_report_access_events` | Связь с точным Report KEEP | Связь с точным Report LEGACY | Report отсутствует либо его источник UNKNOWN |

KEEP включает архивные поколения, исследовательские, неготовые и прежние опубликованные редакции действующего Assessment. Доступность разрешает API по статусу публикации и ACL. Для событий `user_id` определяет актор доступа, принадлежность наследуется по `report_id`. Сохраняются ID, версия, checksums и содержимое C56/C67, порядок редакций и запрещающие изменение триггеры. Для событий сохраняются также канал, момент доступа, версия контракта и FK `ON DELETE RESTRICT`.

### Перекрёстные ссылки

| Связь в исторической строке | Диагностика | Класс |
| --- | --- | --- |
| `m8_result_keys.result_revision_id` указывает на современную ревизию Results | `legacy_result_key_cross_source` | UNKNOWN |
| `m8_published_reports.report_id` указывает на современный Report | `legacy_publish_pointer_cross_source` | UNKNOWN |
| `m8_report_correction_candidates.expected_report_id` указывает на современный Report, `result_revision_id` относится к своему Cycle | `legacy_correction_candidate_cross_source` | UNKNOWN |
| `m8_report_corrections.report_id` указывает на современный Report, `previous_report_id` относится к своему Cycle, кандидат противоречив | `legacy_correction_report_cross_source` | UNKNOWN |

Противоречие блокирует очистку исторической строки и связанных объектов до выяснения происхождения. Доказанная цепочка `Assessment → Results → revision → Report → access event` сохраняет класс KEEP. Входящая ссылка из прежнего Cycle сама по себе не публикует и не исправляет современный Report.

### Проверяемая квитанция AC5

Команда `python -m pytest --run-integration -q tests/integration/test_m8_inventory_db.py` с `TEST_DATABASE_URL` изолированной PostgreSQL 16. [Регрессия](../../../../tests/integration/test_m8_inventory_db.py) проводит Assessment по основе ADM04 с управляемыми AS/M6/описательным провайдером, сохраняет C56/C67 через действующие worker, добавляет синтетический исторический Cycle и четыре связи L01 в фактическую схему. По четырём общим таблицам получилось по одной строке KEEP и LEGACY и ноль UNKNOWN. Каждая перекрёстная диагностика вернула одну UNKNOWN. Смешанная пара отклонена по JSON и PDF с `404 M8_REPORT_NOT_FOUND`, прямое чтение старого C67 администратором вернуло `403`. Разрешённый HTTP-ответ администратора сохранил точные ID Assessment, Report и Results revision и вернул `correction=null`. Отпечатки всех исходных строк и перекрёстных ссылок совпали. Прибавилось одно штатное событие доступа KEEP.

## Объекты и проверки следующего этапа

| Область | Что учитывать |
| --- | --- |
| Прежние назначения и подключения программ | Сверить SQL-ключи `organization_id`, `recipient_user_id`, `assignment_ref`, точные ID и версии ProgramDefinition. Для назначения без Assessment проверить все source bindings, профиль, квитанции и занятые ключи. Для ранее подключённой программы сверить `is_current` и зависимости перед решением об отключении. Сохранить архивные назначения современного Assessment и текущие связи программы. |
| Telegram | Современная смена поколения использует сохранённый C56 и защищает квитанции, `archived_at`, `telegram_current_context_scope`, права и журнал. Операторское условие PR №362 для назначения без Assessment по `m5_cycles.assignment_id` остаётся отдельной зависимостью. `external_cycle_id` — ключ внешней системы. |
| Bootstrap, purge и restore | Проверить `Api/database.py`, `Api/schema_bootstrap.py`, `database/bootstrap`, `scripts/update_deployed_db.py`, организационный и пользовательский purge, `scripts/assessment_test_inventory.py` и `scripts/import_methodology_bundle.py`. Сохранить FK и иммутабельный аудит текущего M8. Проверить nullable ссылки из revisions на M6 calculation и C46, защиту закреплённых версий Case (`prevent_m5_referenced_case_change()` и `m5_qa_evidence.assessment_situation_id`), ограничения, триггеры, представления и индексы. |
| Изменявшиеся схемы | `scripts/migrations/p4k_report_02_{archive,restore}_access.sql` фиксируют оба варианта имён старых `m8_*_legacy_audit`. Проверить прежние имена, `recipient_mapping_json`, фактические FK и версии ограничений. Отдельно сопоставить legacy подготовку, возврат, Case/Session, M5–M7, M10, operator/audit и общие auth/assignment/Assessment-таблицы с картой L01 и дельтой L02. |
| Внешние зависимости | C087/C094/C095/C117/C127/C132/C136 из дельты L02, в том числе внешние cron, jobs, ручные SQL-клиенты и конфигурация хостов. Исторически обновлённые установки и внешние задачи имеют статус `NOT_RUN`. |
| Совместимые ссылки | `/users/assessment/m8/cycles/{assessment_id}/status`, `/results`, `/reports/latest` и `/users/admin/m8-access/cycles/{assessment_id}/reports/latest` остаются alias одноимённых маршрутов `/assessments/{assessment_id}/…`. В сохранённом C67 `cycle_id` содержит ID Assessment. Старый параметр `assessment_only` истории совместим, история всегда относится к Assessment. Сверить оставшихся потребителей перед снятием alias. |

Стоп-условия перед любым решением об очистке — UNKNOWN в графе удаляемого объекта, неоднозначность UUID/ревизии, осиротевшая или межконтурная ссылка, непройденный ACL, расхождение количества строк или их checksums, неподтверждённое `convalidated`, зависимость bootstrap/restore либо действующий внешний потребитель. На отдельно согласованном этапе нужны новая пустая и исторически обновлённая изолированные схемы, повтор штатного пути назначения → Assessment → C56 → C67 → сравнение, проверка rollback и сверка экземпляров до и после. Здесь применена read-only диагностика на синтетических данных.

## Передача RPT-01 и RPT-03

Сверка `origin/main` после №380 и диагностические пробы из `RPT-02_reference/` показывают открытые критерии одиночного PDF и вёрстки. В сравнительном JSON и PDF проверены обе сохранённые стороны и цитаты с ограничениями. Список из 12 ограничений, пагинация, единый формат даты и баллов, mobile tap, наполнение одиночного PDF и исключение служебных строк относятся к смежной приёмке. Unit-примеры с подтверждённым синтетическим основанием проверяют `+0,50`, `+0,25` и `0,00`. Штатная C56 `assessment-results/1.0.0` по договору A05 оставляет `comparison_evidence=null` в C67. Доступная штатная пара отображает два сохранённых результата с `difference=null`.

Для повторения длинной карточки взять `partial-current` и `partial-previous` из `scripts.report_preview_fixture.saved_reports()`. Подать в `compare_reports` отчёты с синтетическим набором ниже в `c67.skills[0].limitations` одной стороны. Для PDF использовать `render_comparison_pdf`. Для браузера подать тот же сравнительный JSON в preview. В локальной выдаче сохранён промежуточный PDF с таким входом для будущей проверки пагинации.

```python
limitations = [
    f"Контрольное ограничение {number:02d}. Наблюдение относится только к сохранённой ситуации. "
    "При переносе карточки эта строка и её продолжение должны оставаться читаемыми."
    for number in range(1, 13)
]
```
