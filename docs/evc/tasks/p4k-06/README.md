# Задание №06 · Генерация AS до предметного рецензирования

## Исходная версия

База `af267cd725dd2dcc36cc61ccd871ae4dfec7b51e` включает №05 через squash PR №338.
У принятого коммита `6f2dbfd6` и объединённого `main` общая проверенная цепочка через head
PR `ca171b9be777f4c701d1127ffa527398659bd1a8`. Деревья head и squash совпадают
(`b786bf019e752b5efd3f70f1c7c24c65c56c85c9`). Предшествующий релиз TEST `2.1.115`
подтверждён серверным SHA и публичной проверкой готовности. Работа №06 выполнена в отдельной
локальной ветке `codex/p4k-06-as-supplements`.

Источники работы — `P4K_06_Codex.md` (SHA-256 `1ffd38b7c8b11516578e68991c7afed0c6d2151dfc85f3c377e0622ab6237513`),
[№05 и повторная приёмка](../p4k-05/RECHECK.md), [порядок завершения и закрытая история №02](../p4k-cycle-review.md),
[Change 01](../../../architecture/product-4k/1.0/updates/2026-10-01/README.md) и
[контракт исполнения](../../../adr/002-cycle-as-dialogue-contracts.md). Версии пакетов берутся из
закреплённой программы `specialist_pilot@2.2`, каталога `specialist-pilot@1.4.6`
и банка `0.10-pilot.1`. В контрольных ответах используются реконструкции №04 и диагностики 21111,
а для №48 — новое локальное назначение с синтетическим профилем HR-партнёра.

## Реализация

- Для новых назначений `2.2` политика `1.3` задаёт закрытый корень `candidate_as` + `supplements`.
  Список полей AS передаётся как отдельная вложенная схема во всех запросах генерации,
  содержательного исправления и технической коррекции. Версии `1.0`, `1.1` и `1.2`
  сохраняют чтение по исходным ссылкам и контрольным суммам.
- Сервер проверяет путь и цитату подтверждённого источника и точный фрагмент материала после
  сборки AS. При технической коррекции он закрепляет распознаваемую AS и валидные дополнения.
  Один повтор разделяет бюджет с синтаксической и транспортной обработкой каждого вызова.
  Терминальный отказ сохраняется со стадией, причиной и путём. Для обычной диагностики эти поля
  не содержат исходный текст ответа.
- Содержательный repair проверяет заново изменённую AS, её дополнения и стабильные ключи.
  При непригодном исправлении используется исходный пакет и решение пересчитывается по
  закреплённому `standard@1` или `advisory@1`. Квитанция и заключения связаны с выбранной AS.
- Профиль и рабочее задание SPEC.02 проходят по проверенным ссылкам №05. Проверка применимости
  SPEC.09 остаётся самостоятельной. Схема БД, банк, паспорта, методология допуска, маршруты,
  диалоги и отчёт не требуют обновления.

## Повторение проверок

В независимом клоне сначала проверьте `git bundle verify candidate.bundle`, выполните
`git fetch /path/to/candidate.bundle refs/heads/codex/p4k-06-as-supplements` и переключитесь на `FETCH_HEAD`.
Архив содержит JUnit, JSON-квитанции управляемых ответов и сравнительный список расхождений.
Команды выполняются из корня проверяемого checkout с зависимостями репозитория.

```bash
# Первый вызов — из точной базы af267cd7. Остальные — из кандидата.
PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0 python /path/to/candidate/docs/evc/tasks/p4k-06/reproduce_before.py \
  --fixture /path/to/candidate/tests/p4k06_fixture.py --output /path/to/evidence/before.json

PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0 AGENT4K_SYNTHETIC_ONLY=1 \
  P4K06_EVIDENCE=/path/to/evidence python -m pytest -q \
  tests/unit/test_p4k06_controlled_matrix.py tests/unit/test_p4k06_generation_retry.py \
  tests/unit/test_m5_specialist_supplements.py tests/unit/test_m5_spec02_v010_preparation.py \
  tests/unit/test_m5_participant_grounding.py tests/unit/test_p4k05_profile_references.py \
  tests/unit/test_p4k05_profile_context.py tests/unit/test_cycle_execution_manifest.py \
  tests/unit/test_m5_student_battery_runtime.py --junitxml=/path/to/evidence/targeted.xml

# TEST_DATABASE_URL и STAND_ADMIN_URL должны указывать на изолированный PostgreSQL.
PYTHON_DOTENV_DISABLED=1 AGENT4K_SYNTHETIC_ONLY=1 P4K06_EVIDENCE=/path/to/evidence \
  python -m pytest -q --run-integration \
  tests/integration/test_p4k06_supplements_db.py \
  tests/integration/test_m5_battery_v06_scenarios_db.py \
  tests/integration/test_m5_student_assignment_owned_stand.py \
  tests/integration/test_m5_spec02_v010_product_db.py tests/integration/test_p4k05_profile_retry_db.py \
  tests/integration/test_specialist_ranked_route_db.py tests/integration/test_specialist_short_route_db.py \
  tests/integration/test_specialist_pilot_release_db.py::test_v07_release_preserves_the_v09_cycle_and_eight_case_versions

python -m pytest -m 'not integration and not e2e and not llm'
python -m pytest -m e2e tests/e2e
```

## Откат и передача

Для отката локального кандидата переключитесь на `af267cd7`. После самостоятельного принятия
изменений в общий код откат выполняется отдельным `git revert` коммита №06. Файл политики `1.3`
нужно сохранить, если хотя бы один цикл уже закрепил его. Сохранённые ссылки не переиздавать.
Локальная приёмка №06 выполнена на управляемых ответах. Для №07 остаются проверка маршрута и
покрытия. Для №12 остаются матрица из 14 реальных генераций и сквозной прогон до M8, радара и PDF.
[Открытый дефект SPEC.08](NARROW_RECHECK.md#приёмка-ed7245ca-и-открытый-дефект-spec08) переносится
на этап после №12 по решению владельца.
