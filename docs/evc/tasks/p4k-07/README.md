# №07. Продолжение маршрута после сбоя

База `2f890a705694d6b6af37bf060800e232a4c45172`, squash PR №340, приложение `2.1.116`.
Ветка `codex/p4k-07-route-recovery`. Постановка `P4K_07_Codex.md`, SHA-256
`3ae9f44db436a7dd8586c03fc63672353e8ab73f14dcb34738cf33f1e1c5be62`.
`git fetch origin` подтвердил ту же базу. Основной рабочий каталог сохранён отдельно.
Изменения предназначены для локальной независимой приёмки.

## Допуск выпуска на TEST

Владелец принял `a247454bdc1964090a014d680a437e9cb1a5b37d` и поручил отдельный выпуск №07.
Заключение `P4K_07_Acceptance_a247454b.md` фиксирует 442 PASS независимой приёмки на Linux.
SHA-256 комплекта `P4K_07_Independent_a247454b.zip`
`d2dd09fab3e01ea349e31a1b52b747ec67a94f7b3ef9179cf0a76eff897d50c4`.
SHA-256 постановки `P4K_07_Release_Codex.md`
`6c6c903e9a9401b01e878e4e9c869ae7685879e4904d26df377d0b1ec60424b0`.
Разрешены `branch_push`, `pr`, `merge` и `deploy` на TEST. `version_bump` применяется по штатной
проверке. `artifact_publish=false`. Проверка `npm run ready:prepare` для базы `2.1.116`
потребовала ближайший PATCH `2.1.117`. Результаты CI выпуска фиксируются в PR для его финального SHA.

## Основания

- [Карта №03](../p4k-03/execution-map.md) и [повторная приёмка №331](../specialist-confirmed-route/review-331.md)
  описывают более ранние закрепления. Новые синтетические назначения проверены через действующий издатель,
  HTTP и БД. [Контракт ProgramDefinition](../../../adr/003-arch30-program-and-deletion-lifecycle.md)
  разделяет публикацию, назначение и допуск AS.
- [№05](../p4k-05/README.md) определяет проверку профиля и рабочей задачи.
  [№06](../p4k-06/NARROW_RECHECK.md) определяет бюджет технической коррекции и неизменность AS.
  У нового Cycle `specialist_pilot@2.2 → specialist-pilot@1.4.6 → 0.10-pilot.1`,
  [политика подготовки 1.3](../../../../assessment_definitions/planning/specialist_preparation/1.3/rules.json),
  SHA-256 `63f392a529b695ffebe4272e59d2372917e10a4005865e01ef34516af344ccca`.
- [Проекция маршрута](../../../../Api/pilot_plan_admission.py) и [выбор следующей ситуации](../../../../Api/m7_cycle_planner.py)
  задают порядок выдачи. `continue_if_nonempty` разрешает неполный охват по правилам закреплённой
  программы. Проверка AS выполняется отдельно, в том числе повторно при старте.
  [Проверка старта](../../../../Api/assessment_start_readiness.py)
- [Очередь](../../../../Api/product_cycle_preparation_queue.py) фиксирует отказ по этапу и применяет
  классификацию повтора. [Политика №01](../../../../Api/m5_situation_review_policy.py) различает
  `standard@1` и `advisory@1`. [Проекция «Проблем»](../../../../Api/support_preparation.py)
  читает подтверждённые операции. Оповещения после кратковременного отказа записи восстанавливаются
  из сохранённого пакета событий. [Доставка оповещений](../../../../Api/preparation_alarms.py)
- [Честное покрытие ARCH-A05](../../decision-register.md) различает цели программы, возможности,
  наблюдения и вклады в итог. В коротком маршруте это проверяется на сохранённых M6–M8.

## Порядок и охват

| Условия профиля | Порядок по плану и HTTP | Число AS | Достижимо из 39 | Сигнал маршрута |
|---|---|---:|---:|---|
| SPEC.02 и SPEC.09 доступны | 02 → 03 → 04 → 07 → 05 → 01 → 06 → 08 | 8 | 39 | Нет |
| Недоступна SPEC.09 | 02 → 03 → 04 → 07 → 05 → 01 → 06 → 08 | 8 | 39 | Есть |
| Недоступна SPEC.02 | 03 → 04 → 07 → 05 → 09 → 06 → 01 → 08 | 8 | 32 | Есть |
| Недоступны SPEC.02 и SPEC.09 | 03 → 04 → 07 → 05 → 01 → 06 → 08 | 7 | 30 | Есть |

Для полной строки SPEC.09 имеет `targets_already_covered`. При содержательном исключении
SPEC.09 маршрут сохраняет 39/39, а причина и событие «Проблем» сохраняются. При исключении
только SPEC.02 участник сдаёт SPEC.09 на пятой позиции и открывает SPEC.06 на шестой.

На 32/39 недостижимы `K1.I06`, `K1.I09`, `K4.I03`, `K4.I05`, `K4.I13`, `K4.I14`, `K4.I17`.
`K4.I12` и `K4.I16` в этом варианте сохраняет SPEC.09. На 30/39 эти две цели тоже выпадают.
В квитанциях маршрутов указаны CaseID и CaseVersion, позиции, предъявленные AS, контрольные суммы
и handoff C46. Матрица проверяет вычисленный порядок и подтверждённую выдачу, включая завершение.

На коротком маршруте PostgreSQL сохранил семь закрытых AS и восемь отправленных реплик.
Сверены связи и контрольные суммы C46, C56 и C67. Зафиксированы 17 возможностей наблюдения
и одна итоговая IA с числовым вкладом `K4.I02` уровня L1 по дословной реплике участника.
По девяти недостижимым ID отсутствуют Evidence, IA, вклады и L0. M8 и PDF сохранили
30/39 достижимых и 1/30 проверенных целей и перечислили девять причин дефицита.
`K1.I01`, `K1.I16` и `K1.I17` сохранились через SPEC.01, SPEC.04 и SPEC.03 соответственно.

## Решение о выдаче и следующий шаг

| Условие | Код и этап | Состояние и разрешённое действие |
|---|---|---|
| Не хватает подтверждённого основания | `18/profile_fit`, `clarification_required`, `case_profile_data_insufficient` | Исключение и дефицит сохраняются. Знакомство сохраняет состав вопросов. Следующей доступной по плану становится SPEC.03. |
| Прямое противоречие личному действию | `18/profile_fit`, `incompatible`, `case_not_applicable` | Причина исключения сохраняется. Паспорт исключён по профилю, цели пересчитаны, открывается SPEC.03. Повтор старта возвращает ту же AS. |
| Негодное основание SPEC.02 или исчерпан бюджет | `18/work_task`, `M5_BATTERY_WORK_TASK_EVIDENCE_INVALID` или `OPERATION_ATTEMPT_LIMIT` | Операция останавливается до Cycle. «Проблемы» не показывают это как дефицит профиля. Автоматического списания кейса нет. |
| Негодная оболочка, источник или подмена AS | `functional_materials`, `M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID` с отдельно сохранённой причиной | Один технический повтор в общем бюджете. Коррекция формы и адреса сохраняет кандидата. Подмена блокирует выдачу в обоих режимах. При переходе остаётся прежняя закрытая AS. |
| Отрицательная рецензия после допустимого repair | `functional_tester_admission`, `STANDARD_REVIEW_BLOCKED` или `ADVISORY_REVIEW` | При исправной серверной проверке `standard` блокирует выдачу. `advisory` предъявляет проверенную версию с предупреждением. |
| Временный транспортный отказ | `functional_materials`, `TimeoutError`, `ASSESSMENT_CYCLE_PREPARATION_TECHNICAL_FAILURE` | Старый HTTP-ключ возвращает сохранённый отказ. Разрешённый новый ключ наследует `preparation_key` и тот же логический переход. Повтор не создаёт лишний Cycle, AS или оценку. |
| AS уже открыта | `WAITING_CURRENT_AS`, `M7_CURRENT_AS_UNFINISHED` | Возобновляется та же AS и версия. Повтор сохранённого хода возвращает сохранённое событие, запись ответа существует в одном экземпляре. |
| Пустой маршрут | `NO_ROUTE` в плане и на проверке готовности | Нет предъявленной ситуации и искусственного результата. Проверено отдельно на изолированном контрактном каталоге. У публикуемой батареи профильные исключения ограничены SPEC.02 и SPEC.09. |
| Доступный ранее набор исчерпан | `NO_ADMISSIBLE_CASE`, `M7_NO_ADMISSIBLE_CASE` на выборе M7 | На изолированном контракте прежняя AS сохранена, повтор решения не создаёт следующую AS и оценки. В четырёх обычных маршрутах HTTP после последней ситуации штатно закрывает сбор. |

После технического отказа в уже предъявленной AS действующее правило позволяет вернуться к той же ситуации
и сохранённым ходам. В контроле SPEC.03 ход уже записал ответ и выдал M04, когда потерялась HTTP-квитанция.
Повтор вернул те же события и оставил AS открытой. SPEC.04 стала доступна после отдельной сдачи SPEC.03.
Для владельца перед №10 остаётся случай, когда после такого хода восстановление окончательно невозможно.
Требуется решить, когда закрывать открытую AS, какие сохранённые ответы передавать M6 и как обозначать
утраченные возможности. Параметр `continue_if_nonempty` этого решения не задаёт.
Постоянный серверный отказ на следующей AS не превращается в исключение по профилю.

## Повторение

В независимом клоне проверьте `SHA256SUMS.txt`, затем `git bundle verify candidate.bundle` из репозитория,
который уже содержит базу. Импортируйте ветку из bundle или примените патч на точной базе. Тесты интеграции
запускайте на отдельном PostgreSQL. `TEST_DATABASE_URL` должен указывать на БД `*test*` или `*pytest*`,
`STAND_ADMIN_URL` нужен учебному стенду. Изолированная БД используется для всех команд со шлюзом.

```bash
export PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0
E=/absolute/path/to/recheck
mkdir -p "$E"
export P4K07_EVIDENCE="$E"
export P4K07_ROUTE_MATRIX_EVIDENCE="$E"
export P4K07_RECOVERY_EVIDENCE="$E"
export SPECIALIST_PREPARATION_RECOVERY_EVIDENCE="$E"
export SPECIALIST_SHORT_ROUTE_EVIDENCE="$E"
python -m pytest -q tests/unit/test_specialist_program_route.py --junitxml="$E/route-unit.xml"
python -m pytest -q --run-integration \
  tests/integration/test_specialist_ranked_route_db.py \
  tests/integration/test_specialist_short_route_db.py \
  tests/integration/test_specialist_preparation_alarms_db.py \
  tests/integration/test_specialist_preparation_recovery_db.py \
  --junitxml="$E/existing-db.xml"
python -m pytest -q --run-integration tests/integration/test_p4k07_admission_route_db.py \
  tests/integration/test_p4k07_route_matrix_db.py tests/integration/test_p4k07_participant_recovery_db.py \
  --junitxml="$E/p4k07-db.xml"
python -m pytest -q --run-integration \
  tests/integration/test_specialist_pilot_release_db.py::test_v07_release_preserves_the_v09_cycle_and_eight_case_versions \
  tests/integration/test_m5_student_assignment_owned_stand.py \
  tests/integration/test_p4k05_profile_retry_db.py \
  'tests/integration/test_p4k06_supplements_db.py::test_analogue_48_admits_the_same_verified_as_both_reviewers_received[bare-then-correct-marked]' \
  --junitxml="$E/compatibility.xml"
```

Суммарные результаты, команды дополнительных наборов и чёткие границы проверок находятся
в `00_START.md` и `matrix.tsv` комплекта. Для отката локального результата используется исходный `2f890a70`.

## Передача перед №10

- №07 проверяет продолжение маршрута, повтор и сохранённый прогресс. Для объединения с №08–09
  сверить тот же CaseVersion, AS ID, событие и редакцию предложения после возобновления.
- Открытый дефект `test_spec08[wrong-index]` остаётся FAIL по решению №06. Он относится к принадлежности
  факта. Фактический маршрут с SPEC.08 проверяется и сохраняет эту ситуацию.
- Методологическая проверка ответов реальной модели и сквозной прогон общего TEST остаются вне №07.
