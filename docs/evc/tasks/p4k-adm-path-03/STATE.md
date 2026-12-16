# P4K-ADM-PATH-03 v3 · Передача

[Постановка и источники](TASK.md) · [Факты Chromium, HTTP и PostgreSQL](browser-evidence.json)

База `2fe6994e112b3b53e126074fe41fce96da719700` (2.2.25).
Продуктовый коммит `2cbef73f90a1d90d9b59667c26f17617f9e52921`
в `codex/p4k-adm-path-03`. Сводка и diff проверяются относительно этой базы.

## Повторная приёмка точной версии программы

Основание — замечание AC-1/AC-4 к Draft [#377](https://github.com/VadikB/4K_MBTI/pull/377), head
`f7c770e37029739fe559922ac4a7ecf74a0338e5`. Работа ведётся в той же ветке и PR.

Через штатный `PUT /assessment-program` подключена новая опубликованная версия
с теми же названием, `assignment_ref`, конфигурацией и каталогом. В Specialist
проверены 2.3 → 2.3.903, в Student 1.0 → 1.0.903. На `f7c770e3` административная
проекция B показывала активный Assessment и `assignment_id` A, считала профиль A
готовым и отвечала на повторную выдачу B как `already_assigned` с идентификатором A.

В административной проекции, истории назначений и личной карточке используются
`program_definition_id` и `program_version` закреплённого Assessment.
Строка и карточка B не получают стадию, прогресс и действия A. Готовность
участников для Assessment-программы считается по точной опубликованной версии.
Организационные сведения анкеты продолжают жить в существующем контуре
`assignment_ref`. Действующее назначение A занимает прежний допуск к выдаче.
POST B с тем же участником возвращает `409 ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN`.
Новому участнику B назначается по обычному контракту. Личная карточка A сохраняет
точную версию, исходное назначение, план и путь к текущей ситуации.

В проверке «Тест 27» браузер открывает SPEC.03 того же Assessment после возврата
и reload. Для SPEC.01 и SPEC.02 сравниваются `final_checksum` и хеш записей сдачи
из сохранённого `final_json` до возврата, после reload и после открытия SPEC.03.
Тест пересчитывает `final_checksum` из фактического JSON и сверяет его с БД.
Student повторяет проверку с STUD.01. Содержимое ответов в отчёт не выгружается.
[HTTP до исправления и доказательства двух новых прогонов](version-evidence.json)

Быстрые проверки повторяются на новом head. Полный CI запускается после
независимой приёмки и перевода Draft в Ready. Рабочее дерево сохраняется для PR.

Код повторной приёмки закреплён в `86fbb1b1469d17690fa61379e674df3aa5c297a8`.
`Api/assessment/current.py` отдаёт идентичность закреплённой версии.
`Api/routes.py` и `Api/questionnaire_sources.py` связывают стадию и готовность
с выбранной версией. `web/js/screens/admin/organizations.js` сверяет версию
строки, карточки и прочитанной готовности перед показом и действиями.
Откат повторного изменения выполняется revert этого коммита вместе с его
`web/dist`. Схема, сохранённые Assessment и квитанции предыдущих операций совместимы.

| Проверка повторной приёмки | Результат |
| --- | --- |
| `pytest --run-integration -q tests/integration/test_assessment_cabinets_db.py -k connected_successor` на `f7c770e3` с новой регрессией | Воспроизведено, 2 FAIL. Сервер возвращал стадию A после подтверждённого подключения B для обеих программ |
| `npm run lint:js`, `npm run build:web`, `git diff --exit-code -- web/dist`, `git diff --check` | PASS. Повторная сборка Node.js 22.23.5 из lock-файла совпала с версией кандидата |
| `node --test tests/frontend/*.test.mjs` | PASS, 301 |
| `npm run test:backend:http` | PASS, 206 |
| Chromium + FastAPI + PostgreSQL, `adm03-specialist-between adm03-student-resume` | PASS, 2. Сравнение версий, готовности и хешей на штатном пути |
| Playwright `assessment-run.spec.mjs`, `adm-ui-01.spec.mjs`, `adm-vis-02.spec.mjs`, `adm28-real.spec.mjs` | PASS, 62 |
| ADM02 Chromium + FastAPI + PostgreSQL, `resolved-answer-*` и `receipt-after-draft-choice` | PASS, 5 |
| `npm run test:backend` | PASS, 1417 |
| `npm run test:backend:integration` | PASS, 394. Изолированная локальная PostgreSQL 15, согласованные `TEST_DATABASE_URL` и `STAND_ADMIN_URL` |
| [Быстрый CI продуктового коммита](https://github.com/VadikB/4K_MBTI/actions/runs/49887911586) | `frontend` и `pytest` PASS на `86fbb1b1`. Обновление отчёта содержит только Markdown и JSON доказательств |


## Первичная приёмка ADM03

| Критерий | Результат |
| --- | --- |
| AC-1 | Проекция читает привязки назначения, участника, организации, закреплённой версии и профиля. При неопределённой связке команды недоступны. SQL guard в интеграционном тесте исключает старые таблицы в новом читателе. Посторонний Cycle не меняет точную карточку. |
| AC-2 | Bootstrap, journey и личная сводка используют один статус. План, предъявление, закрытие и выполненные AS имеют отдельные поля. Часы читаются по закреплённым правилам. При закрытии сбора карточка выходит из активных и передаёт точный ID штатной обработке. |
| AC-3 | Явная подготовка разрешена для `planned`. При возврате и reload для уже начатой оценки используется GET точного runtime. В проверке Specialist возврат и повторный вход сохраняют назначение, позицию, принятые команды и интервалы. Конфликт черновика и проверка квитанции покрыты отдельными регрессиями. |
| AC-4 | Административная строка и карточка используют ту же стадию и прогресс. Для подтверждённого сбоя доступна адресная проверка текущего назначения. После принятого старта кнопка отмены скрыта, сервер отвечает 409. Готовность анкеты учитывает зафиксированный профиль. |
| AC-5, §7.1 | В Chromium с реальным FastAPI, изолированной PostgreSQL 15 и управляемым провайдером администратор-участник прошёл SPEC.01 и SPEC.02. В обеих сводках сохранены 2 из 9, SPEC.03 в БД была готова и не предъявлена. После возврата и reload принят ровно один новый `next` и появилась исходная SPEC.03. Команд `finish` и записей старых Cycle/Session нет. Student проходит тот же механизм, проверен возврат с 1 из 5. |

На базовом SHA проверка после фиксации плана падала на
`(None, None, preparing)` вместо `(assessment_id, assignment_id, planned)`.
Отдельное воспроизведение SPEC.02 на базовом SHA подтвердило `between` и готовую
SPEC.03 в PostgreSQL. В том же состоянии bootstrap отдавал `preparing` без
идентификаторов, journey возвращал `not_started / show_onboarding`, а
административная строка — `acquaintance_complete / prepare_assessment`.
В разделе `baseline_specialist_http_and_sql` файла доказательств сохранены
ID, факты предъявления, команды и значения HTTP. Оба прогона использовали
чистую изолированную PostgreSQL и управляемый провайдер.
Профили, учётные записи, управляемые ответы и серверные часы в проверках синтетические.
PostgreSQL содержит настоящие сохранённые факты продуктового пуска. Вызовов
внешнего провайдера и отправки писем не было.

## Контракт и совместимость

- `Api/assessment/current.py` даёт факты для личного bootstrap/journey и
  `assessment_stages` администратора. Новые поля `assessment_id`, `assignment_id`,
  `runtime_kind` и точное состояние добавлены к существующим DTO. Административная
  проекция использует скалярные факты. Материалы, ответы, черновик и LLM trace
  в административный ответ не входят.
- `Api/questionnaire_sources.py` использует Assessment выбранного назначения.
  Разрешение отмены продолжает вычисляться существующим SQL ADM01.
- `web/js/screens/assessment-run.js` читает runtime по Assessment ID. Вход в
  обработку использует адаптер в `processing.js` для уже существующего транспорта
  M8 `/assessment/m8/cycles/{id}/status`. Это единственный применённый здесь
  транспортный переход Assessment → существующий M8. Новых записей Cycle нет.
- `web/dist` собран с Node.js 22.23.5 и зависимостями из `package-lock.json`.
  Повторная сборка совпала побайтово с индексом кандидата.

## Проверки

| Команда | Результат |
| --- | --- |
| `git diff origin/main --check`, `npm run lint:js`, `npm run build:web`, `git diff --exit-code -- web/dist` | PASS, exit 0 |
| `node --test tests/frontend/*.test.mjs` | PASS, 301 |
| `node tests/browser/assessment-u02-live.mjs adm03-specialist-between adm03-student-resume resolved-answer-member-keep resolved-answer-admin-use-saved receipt-after-draft-choice` | PASS, 5 |
| `npm run test:browser -- tests/browser/assessment-run.spec.mjs` в адресном запуске | PASS, 59 |
| `pytest --run-integration -q` для `test_assessment_first_case_export_db.py`, `test_assessment_cabinets_db.py`, `test_adm_layout_31_cancellation_db.py` | PASS, 22. Исходный запуск экспорта не задал служебный `STAND_ADMIN_URL`, повтор с явно указанным localhost-стендом прошёл |
| `npm run test:backend` | PASS, 1417 |
| `npm run test:backend:http` | PASS, 206 |
| Playwright `adm-ui-01.spec.mjs`, `adm28-real.spec.mjs`, `adm-vis-02.spec.mjs` | PASS после уточнения фикстуры ADM-VIS-02. Старые стадии проверяются до появления Assessment. Для заведомо неполного плана ожидается безопасная неопределённость вместо отображения legacy-подготовки |
| `npm run test:backend:integration` | Первый запуск exit 1, 379 PASS, 7 FAIL, 6 SKIP. Шесть ошибок и шесть пропусков связаны с настройкой `STAND_ADMIN_URL` и явного пользователя БД. Последняя ошибка была в тесте старой проекции, который ожидал строку после появления Assessment. Повторы с правильным локальным контуром и проверкой общего запрета ADM01 закрыли все 13 случаев. Все 392 сценария имеют успешное выполнение в общем или адресном прогоне |
| Быстрый CI для Draft [#377](https://github.com/VadikB/4K_MBTI/pull/377) | `frontend` и `pytest` прошли на `44d2c386`. Финальное обновление добавляет доказательство базового прогона и адресный тест привязки |
| Полный CI для Ready | NOT_RUN до независимой приёмки |

Проверка межорганизационных прав покрывает отказ штатной сессии другого пользователя
и деактивацию организации. Обычная схема допуска не создаёт одновременно два
активных членства у одного пользователя. Проверку переключателя с двумя реальными
активными членствами не проводили. Старый Cycle внедрялся отдельным отрицательным
DB-тестом. Это проверка независимости читателя, а не физического удаления схемы.

## Границы и откат

Отчёт, PDF, история и этапы M6 после закрытия остаются в области ADM04
(`Api/assessment/results.py`, `web/js/screens/processing.js`, действующие тесты M8).
L02 отделяет сохраняющиеся чтения legacy в общей сводке платформы и старой
ветке разрешения отмены (`Api/routes.py`, `Api/admin_assignment_projection.py`).
A05 владеет публикацией программ и контрактом выдачи M8. Проверки публикаций и
закрепления планов повторно используют `test_assessment_assignment_db.py`.

Схема, конфигурация выпуска и методологические пакеты совместимы с предыдущей
сборкой. Откат приложения выполняется revert коммита вместе с его `web/dist`.
Подмена сохранённых планов, ответов, квитанций и интервалов для отката не требуется.
После независимой приёмки владелец подтверждает переход к Ready и согласует
номер кандидата. Развёртывание относится к отдельному шагу.

## Подготовка кандидата 2.2.26

Владелец согласовал переход PR #377 в Ready от `0fe10ee2b6c68501fee8d8bcddf2b8ec1d8de7f9`
и номер 2.2.26 при версии базы 2.2.25. Свежий `origin/main` на
`2fe6994e112b3b53e126074fe41fce96da719700` подтвердил версию 2.2.25.

- `npm run ready:prepare -- --candidate 2.2.26` — PASS. Штатный preflight
  обновил метки версии, пересобрал `web/dist` и проверил release gate.
- `npm run lint:js` и `node --test tests/frontend/*.test.mjs` — PASS, 301 тест.
  GitHub запускает полный CI для итогового коммита кандидата при переходе в Ready.
- `branch_push=true`, `pr=true`, `version_bump=true`, `merge=false`,
  `deploy=false`, `artifact_publish=false`. Назначение ревьюеров не входит в шаг.
- Откат кандидата выполняется revert коммита подготовки вместе с его `web/dist`.

[Первый Full verification](https://github.com/VadikB/4K_MBTI/actions/runs/49892849422)
на head `2ce16b8399efc3423fb721434b3d5bf8bb42925d` завершился с FAIL в
`browser (fast)`. В четырёх сценариях HTTP-фикстуры готовности не передавали
`program_definition_id` и `program_version`. `integration` и четыре
браузерных runtime-шарда прошли. Исправление соответствует контракту
`Api/questionnaire_sources.py` и затрагивает только фикстуры
`tests/browser/auth-r03.spec.mjs` и `tests/browser/qa02-invitations.spec.mjs`.
Chromium локально воспроизвёл 4 FAIL до правки и 4 PASS после неё.
Повторный `ready:prepare` подтвердил 2.2.26, `git diff --exit-code` подтвердил
совпадение файлов версии и `web/dist`. Полный CI повторяется на новом head.
