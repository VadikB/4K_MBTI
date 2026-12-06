# №03. Паспорта и общие правила исполнения

Сверены 14 CaseID. TEST прочитан 6 декабря 2026 года в 13:02:17 мск. Версия приложения **2.1.112**, SHA `3e96a0d63b92fd50004e63233c5597c933d1b360`. Рабочая ветка `codex/p4k-03-passport-rules` основана на том же SHA. Результат включает форматы, примеры, проверку ссылок и реестр правил. Откат ветки состоит из удаления или возврата её коммита с артефактами в рабочей копии. Опубликованные источники и сохранённые циклы использованы в режиме чтения.

- [Реестр 17.1–17.4 с исходными ссылками и проверкой входов](passport-rules.json)
- [Формат ссылок и стыковка с №02](references.md), [JSON Schema](references.schema.json), [примеры SPEC.02, SPEC.06 и STUD.03](references.examples.json)
- [Карта решений сервера и вопросы методологу](execution-map.md)
- [Квитанция чтения TEST](test-readback.json). Входы для воспроизведения находятся в `inputs/` архива `P4K_03_acceptance_411c76d.zip`

## Опубликованные версии TEST

| Программа | Каталог | Пакет CaseVersion | Сценарный пакет | Пакет генерации и рецензирования |
| --- | --- | --- | --- | --- |
| `specialist_pilot` 1.1 и 1.2 | `specialist-pilot` 1.0, ID 2 | 0.5 | В каталоге отсутствует `scenario_ref` | `review_package` отсутствует |
| `specialist_pilot` 2.0 | `specialist-pilot` 1.4.4, ID 3 | 0.8-pilot.1 | 1.8.4 | 7.0.0 |
| `specialist_pilot` 2.1 | `specialist-pilot` 1.4.5, ID 5 | 0.9-pilot.1 | 1.10.4 | 7.0.0 |
| **`specialist_pilot` 2.2** | **`specialist-pilot` 1.4.6, ID 6** | **0.10-pilot.1** | **1.11.1** | **9.0.0** |
| **`student_pilot` 1.0** | **`student-pilot` 1.0, ID 4** | **0.2-student-pilot.1** | **1.12.0** | **8.0.0** |
| Отдельный каталог | `e102-controlled` 1.0, ID 1 | 0.1 | В каталоге отсутствует `scenario_ref` | `review_package` отсутствует |

В пяти версиях программы специалиста опубликован BaseRole `specialist_expert` версии 1. У студенческой программы BaseRole `student` версии 1. Версии привязок каталога к правилам (`m5_runtime_rule_versions`) у выбранных SPEC равны 1.13.1, у выбранных STUD — 1.11.1. Версии сценарных пакетов взяты из `catalog.manifest_json.scenario_ref`. Версия общей конфигурации `standard_4k_interview` равна 1 для всех шести программ. [Квитанция](test-readback.json)

## Реестр расхождений

Для всех 14 кейсов совпали поля 6, 11, 14, 17 и 22 между архивным и опубликованным паспортами. Это включает BaseRole, участников, применимость, порядок старта, видимость, текст реакций, финал и цели. В локально перехваченном запросе генератора во всех 14 случаях подтверждены точные опубликованные паспорт, версия и цели. Порядок старта и роли сценарного пакета указаны в таблице.

| CaseID | WORKING → опубликованная CaseVersion | Роли сценария | Старт | Реакций 17.3 | Целей 22 | Изменившиеся поля паспорта |
| --- | --- | --- | --- | ---: | ---: | --- |
| SPEC.01 | v0.8 → v0.8-pilot.1 | `CUSTOMER` | P00, M01 | 5 | 4 | 7 |
| SPEC.02 | v0.10 → v0.10-pilot.1 | `FACILITATOR` | P00, M01, M02, M03, M04, M05, M06 | 2 | 9 | 7 |
| SPEC.03 | v0.6 → v0.6-pilot.1 | `C1`, `C2`, `C3` | P00, M01, M02, M03 | 5 | 9 | 7 |
| SPEC.04 | v0.8 → v0.8-pilot.1 | `CUSTOMER` | P00, M01, M02, M03, M04, M05 | 5 | 7 | 7 |
| SPEC.05 | v0.7 → v0.7-pilot.1 | `C1` | P00, M01, M02, M03, M04, M05 | 4 | 6 | 7 |
| SPEC.06 | v0.6 → v0.6-pilot.1 | `C1`, `C2`, `C3` | P00, M01, M02, M03 | 4 | 5 | 7 |
| SPEC.07 | v0.7 → v0.7-pilot.1 | `FACILITATOR` | P00, M01, M02, M03, M04 | 2 | 6 | 7 |
| SPEC.08 | v0.7 → v0.7-pilot.1 | `R_AUTHOR`, `R_RECIPIENT` | P00, M01, M02, M03 | 5 | 4 | 7 |
| SPEC.09 | v0.7 → v0.7-pilot.1 | `R_MANAGER` | P00, M01, M02, M03 | 2 | 5 | 7 |
| STUD.01 | v0.3 → v0.2-pilot.1 | `NINA`, `TIMUR` | M01, M02, M03 | 8 | 8 | 7, 19, 23 |
| STUD.02 | v0.3 → v0.2-pilot.1 | `FACILITATOR` | M01, M02, M03 | 3 | 7 | 7, 18, 19, 23 |
| STUD.03 | v0.3 → v0.2-pilot.1 | `ARTEM`, `DASHA` | M01, M02, M07, M03, M04 | 9 | 8 | 7, 19, 23 |
| STUD.04 | v0.3 → v0.2-pilot.1 | `KOSTYA`, `NIKA`, `OLEG` | M01, M02 | 8 | 7 | 7, 23 |
| STUD.05 | v0.3 → v0.2-pilot.1 | `DANIIL`, `MARINA` | M01, M02, M03 | 7 | 9 | 7, 18, 19, 23 |

SHA-256 девяти исходных файлов SPEC совпал с опубликованными ссылками на источники. Маркер `-pilot.1` добавлен опубликованной CaseVersion. Пять STUD имеют другой SHA-256 исходника. Поле 23 «Замысел кейса» есть в **5/5 WORKING STUD v0.3**, в **0/5 опубликованных STUD v0.2** и в **0/5 их перехваченных входов**. Для SPEC оно отсутствует на всех трёх уровнях. Компилятор паспорта 1.2 принимает точный набор из полей 1–22. Добавление поля 23 к каждой из пяти опубликованных STUD привело к отказу `Паспорт/поля и идентичность`. [Компилятор](../../../../Api/m5_passport.py)

Раздел 17.4 зафиксирован для каждого кейса. `E02_SUBMISSION` взят из 17.4 SPEC.02 и SPEC.07. Одинаковый ID разрешается по CaseID и версии. Для 12 остальных кейсов 17.4 содержит авторские условия без ID. `SCENARIO_COMPLETION` берётся из серверного проецирования. [Реестр правил](passport-rules.json)

**Сохранённые входы на TEST.** Для выбранных каталогов `specialist-pilot` 1.4.6 и `student-pilot` 1.0 запрос вернул 0 сохранённых AS с `usage_scope='assessment'` по проверяемым CaseID. В старых каталогах обнаружено 11 сохранённых входов генератора. У всех 11 совпал паспорт. В 10 из них сохранены и совпали цели и BaseRole. У SPEC.02 v0.6 в каталоге 1.0 снимок содержит паспорт и чек-сумму запроса, поля целей и BaseRole в проекции входа отсутствуют. Для 14 текущих кейсов колонка `generator_input` основана на перехвате штатного запроса на том же SHA с синтетическим профилем. Она показывает фактическое содержимое, сформированное кодом до вызова модели, и включает контрольную сумму запроса. [Реестр](passport-rules.json), [счётчики TEST](test-readback.json)

Порядок ключей `material_sources` у пяти STUD зависит от порядка обхода множества в Python. При смене `PYTHONHASHSEED` содержимое входа и `payload_sha256` сохраняются, а `request_sha256` меняется. Для побайтового повтора сохранённого локального перехвата закреплён `PYTHONHASHSEED=0`. Для сравнения содержания используется `payload_sha256`, для проверки записи №02 — checksum фактически отправленных сообщений. [Проекция запроса](../../../../Api/m5_passport_generation.py), [формирование сценарного пакета](../../../../Api/m5_battery_contract.py)

## Как читать происхождение правил

Каждая запись `rules` содержит раздел, исходный `source_id`, `pointer` опубликованного источника и `working_pointer` архива. Версии, пути и SHA-256 обоих источников лежат в `published` и `working_passport`. Для строки, у которой версии расходятся по содержанию, реестр хранит `working_rule`. Поле `working_only` показывает правила, доступные только в архивном наборе. В текущей сверке все четыре раздела совпали во всех 14 кейсах. Внутренние номера строк TSV используются при воспроизведении архива. Для соединения с продуктом применяются CaseID, версия, номер раздела и исходный ID.

`execution_overlay` фиксирует серверную проекцию старта, доступности, реакции и финала из закреплённого сценарного пакета. Текст условия реакции взят из паспорта. Наличие записи в реестре подтверждает привязку правила и способ его вызова. Семантическое распознавание в открытом диалоге требует отдельного прогона №04. Версия справочника ссылок для №02, №04–06 и №08–11 находится в рабочей ветке вместе с примерами. [Формат ссылок](references.md), [карта решений](execution-map.md)

Порядок реакций в запросе генератора отличается от порядка 17.3 у SPEC.01, SPEC.03, SPEC.04, SPEC.05, SPEC.06, SPEC.08 и SPEC.09. Набор ID совпадает. В SPEC.06 первый ID паспорта `E01_DISCUSS`, а список сценария начинается с `E02_LIMIT`. При сверке №04 связывайте правила по CaseID, версии, разделу и исходному ID. Причину расхождений определяют по фактическому ходу и последствиям. [Реестр](passport-rules.json)

## Проверки

| Контур | Фактический результат |
| --- | --- |
| Управляемая модель из предоставленного архива | **PASS.** 14 кейсов, 71 ход, 69 правил реакций, 793 программные проверки, из них 26 дополнительных проверок ветвей. Воспроизведён намеренный пробел проверки полномочий |
| Запросы продукта с управляемыми профилями | **PASS.** 14/14 перехваченных запросов с опубликованной CaseVersion и сохранёнными порядком старта, ролями и целями. Перехват завершён на границе gateway до ответа модели |
| Схема и разрешение ссылок | **PASS.** 6 валидных примеров и 6 отказов. Проверены чужая AS, другая редакция той же AS, пространства F01 и границы фрагмента |
| Unit | **PASS.** 95 проверок сценариев, каталогов и генерации и ещё 35 проверок применимости, манифеста и handoff |
| Интеграция и HTTP с управляемыми ответами | **PASS.** 15 проверок на отдельном PostgreSQL в локальной VM. Старый Cycle 2.1 после переключения на 2.2 сохранил CaseVersion SPEC.02 v0.9-pilot.1 и вернул прежнюю карточку по HTTP. Первый запуск через Unix socket выявил требование фикстуры STUD к loopback. После повтора через `127.0.0.1` все 15 прошли |
| Механизм №02 | Формат сопоставлен со схемой журнала и полями исходного коммита `4a1b127f2494a0b47c20834531eccd37a94f026c`. Сохранённая версия отчёта читается собственным механизмом №02. Включение `scope.reference` в процесс записи является точкой интеграции |
| Реальная LLM | **NOT_RUN.** Качество распознавания, генерации и реплик на живой модели остаётся предметом №04 |
| Браузер | **NOT_RUN.** Приёмка этой ветки подтверждает данные, схему и штатный HTTP-ответ старого цикла |

### Воспроизведение из архива приёмки

Запуск из корня репозитория через Python 3.12 с установленными зависимостями проекта. Для валидации формата используется `jsonschema==4.25.1`. Переменная `acceptance_archive` указывает на `P4K_03_acceptance_411c76d.zip`.

```bash
task_dir=docs/evc/tasks/p4k-03
acceptance_root=P4K_03_acceptance_411c76d
check_dir=$(mktemp -d)
unzip -p "$acceptance_archive" "$acceptance_root/inputs/P4K_SPEC_STUD_replay.zip" > "$check_dir/replay.zip"
unzip -p "$acceptance_archive" "$acceptance_root/inputs/test-cases.sanitized.json.gz" > "$check_dir/test.json.gz"
unzip -q "$check_dir/replay.zip" -d "$check_dir/replay"
(cd "$check_dir/replay" && python -B run.py && python -B build.py)
gzip -dc "$check_dir/test.json.gz" > "$check_dir/test.json"
DB_POOL_MIN_SIZE=0 PYTHONHASHSEED=0 PYTHONPATH=. python -B "$task_dir/build_audit.py" \
  "$check_dir/replay.zip" "$check_dir/test.json" "$check_dir/verified"
python -B - "$task_dir/passport-rules.json" "$check_dir/verified/passport-rules.json" <<'PY'
import json
import sys
from pathlib import Path

original, replayed = [json.loads(Path(path).read_bytes()) for path in sys.argv[1:]]
for key in ("schema_version", "test_release", "local_generator_capture", "cases"):
    assert original[key] == replayed[key], key
assert original["archive"]["replay_sha256"] == replayed["archive"]["sha256"]
print("PASS · 14 CaseVersion")
PY
python -B "$task_dir/verify_contract.py"
```

В актуальном комплекте постановок рабочий replay находится в `control/P4K_SPEC_STUD_replay.zip`. Его SHA-256 совпадает с `inputs/P4K_SPEC_STUD_replay.zip` из архива приёмки. Для повтора с комплектом постановок извлеките внутренний ZIP по пути `control/` и передайте его в `build_audit.py`. Поле `archive` фиксирует непосредственно открытый ZIP. Обезличенный снимок из `inputs/` включает 14 выбранных CaseVersion. Квитанция `test-readback.json` дополнительно содержит метаданные исторических членств каталогов.

Для обновления квитанции `read_test.py` запускается в checkout TEST через настроенный доступ. Скрипт проверяет источник версии и имя БД, читает опубликованные определения и агрегаты входов в read-only транзакции. Команда для нового снимка записывает только методические данные и счётчики.

```bash
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes product4k-test \
  'cd /home/vadim_bogachev/projects/Agent4K-Test && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -' \
  < "$task_dir/read_test.py" > "$check_dir/test-fresh.json"
```

```bash
python -B -m pytest -q -p no:cacheprovider \
  tests/unit/test_m5_functional_generation_service.py tests/unit/test_m5_scenario_runtime.py \
  tests/unit/test_m5_student_battery_runtime.py tests/unit/test_m5_student_battery_bank.py \
  tests/unit/test_m5_catalog_integrity.py
python -B -m pytest -q -p no:cacheprovider \
  tests/unit/test_cycle_execution_manifest.py tests/unit/test_m5_specialist_profile.py \
  tests/unit/test_m5_battery_v06_profile_fit.py tests/unit/test_m5_battery_v06_handoff.py
# TEST_DATABASE_URL указывает на отдельную БД с test или pytest в имени и адресом 127.0.0.1
python -B -m pytest -q -p no:cacheprovider --run-integration \
  tests/integration/test_specialist_pilot_release_db.py tests/integration/test_student_pilot_release_db.py \
  tests/integration/test_m5_battery_v06_scenarios_db.py \
  -k 'preserves_the_v09_cycle or started_specialist_card or test_v06_case_matrix or next_preserve_confirmed_m4 or saved_turn_uses_the_pinned_control or test_unmarked_cycle_still_blocks'
```
