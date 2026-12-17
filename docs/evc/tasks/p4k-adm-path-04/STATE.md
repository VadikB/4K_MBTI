# ADM-PATH-04 v3 · Состояние

База `07bb04ce7d074c512411c5126a1123c2423f2813`. Включение ADM03 подтверждено
[полным CI](https://github.com/VadikB/4K_MBTI/actions/runs/49905808497) и
[выкладкой 2.2.26](https://github.com/VadikB/4K_MBTI/actions/runs/49909946862/job/153820107142).
A04 и A05 включены в базу коммитами `b120b783` и `b70f4544`.

Источники — Change 01 И-5/6 (C-46/56/67, PM-05/06/07), ADR-002, Assessment
contract №04, M8 v1.2 §§7–8 (FROZEN), M8 Results/Report и Partial Result Contract,
дополнение A05 v5. Запись Results и выдача Report имеют разные идентификаторы.
Краткий результат сохраняет факты и ограничения выбранной редакции, ноль
считается числом. Отдельная публикация методологии в задаче не выполняется.

На базе ADM03 закрытая Assessment уже появляется в `completed_assessments`,
одновременно исчезая из активных. Её карточка использует общее сообщение
«Ответы сохранены» без состояния M8. В `Api/assessment/results.py` чтение history
соединяет все ревизии, а latest Report пока не отбирает разрешённую редакцию.
В `Api/routes.py` customer latest lookup использует старый Cycle. Реестр уже
имеет Assessment-ветку и ACL по организации.

## Зафиксированная реализация

- AC-1. `Api/assessment/current.py` сохраняет точную identity и план ADM03.
  Закрытие до старта, экспериментальный маршрут и противоречивый scope не
  становятся завершёнными карточками. Дата закрытия задаёт порядок. Старое
  закрытое назначение больше не блокирует выбор единственного открытого для
  знакомства (`Api/acquaintance.py`). При нескольких открытых выбор остаётся
  неопределённым. Выдача назначений и исполнение не изменены.
- AC-2–3. `Api/assessment/results.py` выбирает допустимый C‑67 детерминированно,
  по убыванию номера Results revision и Report revision. Карточка, status GET и
  реестр используют одну политику. Краткий итог читается из связанной Results
  revision. Более новая неопубликованная или неуспешная редакция не вытесняет
  ранее доступный Report. Pagination и фильтр работают по Assessment и точному
  ProgramDefinition, а не по числу ревизий или имени программы.
- AC-4. `Api/m8_report_access.py`, `Api/routes.py` и существующий PDF проверяют
  владельца либо действующую роль администратора организации. История владельца
  учитывает прежнюю организацию из назначения. Customer-доступ отзывается
  независимо от открытой ссылки. Новый customer latest имеет явный Assessment ID.
  Суперадминистратор сохраняет свой контур поддержки. Аудит Report/PDF сохраняется.
- AC-5. `tests/browser/assessment-u02-live.mjs` использует собранный frontend
  и штатные HTTP на локальном PostgreSQL. Управляемые AS/M6/Report транспорты
  обрабатывают синтетические материалы, status/dashboard/registry JSON не
  подменяются. В full-verification добавлено отдельное браузерное задание ADM04
  с артефактом. Существующие fast и runtime-шарды сохранены.

## Наблюдения на базе

- HTTP: после `participant_finished` Assessment уже ушёл из активных и появился
  один раз в завершённых. Карточка вернула `collection_closed`, а строка
  администратора — `processing`. Адресная регрессия на базе завершилась с FAIL.
- Chromium «Тест 27»: после двух завершённых ситуаций и принятого finish
  на базе `07bb04ce` сервер вернул прежний `collection_closed` вместо
  состояния обработки. Стенд использовал исходную сборку базы, изменения
  ограничивались браузерным сценарием и его управляемой фикстурой для воспроизведения.

## Остатки совместимости

- L02: чтения активного legacy-прохождения и общая административная сводка
  остаются в `Api/routes.py`, `Api/admin_assignment_projection.py` и
  `Api/participant_dashboard.py`. Закрытые legacy-записи отсутствуют в
  обычной завершённой истории и в реестре организации.
- L03: совместимый transport `/assessment/m8/cycles/{id}/status`, общий
  исторический `/assessment/m8/history`, прямые ссылки Cycle Report и
  `Api/m8_report_corrections.py` остаются для прежних потребителей.
  Кабинет Assessment запрашивает ограниченную историю. Для нового Report
  пользовательский интерфейс не вызывает legacy-сравнение или correction lookup.
- L04: физическое удаление legacy и сопоставимость между разными Assessment
  не выполнялись. A05 сохраняет контракты опубликованных программ и C‑67.
  Откат — revert с восстановлением прежнего `web/dist`, без смены схемы.

## Версии входов

| Источник | SHA-256 |
| --- | --- |
| Постановка ADM-PATH-04 v3 от 16.12.2026 | `a4930839b3b1b3542e67eb362a288c01ad1c6b5fce5b8f5839596ad897e2938f` |
| `docs/methodology/source-sets/2026-10-01/manifest.json` | `f95a390f1257f4adbccf61be59bdcb0b99396501ca34cf117eb0efc10b237db8` |
| `docs/methodology/source-sets/2026-10-01/derived/M8-v1.2.md` | `f0272e304f36dc2d58777080b753a5fcc55578d22947e3afbae308b8afb71e0e` |
| `docs/architecture/product-4k/1.0/updates/2026-10-01/source.md` | `ee03f59d78e441f69964352bcd94a1e7c375c2ce306433a8d0cd056ba3af93d2` |
| `docs/evc/tasks/p4k-postw02-04/evidence/glossary-sections.txt` | `0fddb7ca393795512c2e82229a10da5c0f02848f1bb463f6c965d472c2368658` |

## Проверки продуктового дерева

Продуктовый коммит `fca6306cb72a1d390b8ab7e78edbfea24dc5effc`.
[Квитанция Chromium и PostgreSQL](evidence/cabinet-path.json) содержит точные
Assessment, assignment, ProgramDefinition, Results, Results revision и Report,
факты предъявления, причину завершения, счётчик finish и checksum ответов.
В Specialist сохранены 2 из 9, в Student — 1 из 5. SPEC.03 не предъявлялась.
При отказе в подтверждении finish не отправлялся. Из закрытого рабочего экрана
открывались ожидание и затем тот же Report. Старая редакция и её PDF читаются
по точным ID после публикации новой. Аудит customer-чтений сохранён.

| Команда или сценарий | Фактический результат |
| --- | --- |
| `npm run lint:js`, `node --test tests/frontend/*.test.mjs` | PASS, 301 тест |
| `npm run build:web`, `git diff --exit-code -- web/dist`, `scripts/frontend_manifest.py --compare-git` | PASS. Node.js 22.23.5, 85 assets, сборка совпала с Git |
| `pytest -m 'not integration and not e2e and not llm'` | PASS, 1419. Повтор с доступом к localhost и тестовым файлам после локального ограничения sandbox |
| `pytest -m e2e tests/e2e` | PASS, 206 |
| `pytest --run-integration` для completed cabinets, ADM03, Assessment Results, customer ACL и отмены | PASS, 38 на продуктовом коммите. Две настоящие оценки одного владельца, две редакции, ACL и отказ после снятия прав, фильтр, pagination, таймер и отмена до старта |
| Chromium + HTTP + PostgreSQL через `assessment-u02-live.mjs` | PASS, 9 на продуктовом коммите, включая Specialist/Student, ADM03 и ADM02 |
| Playwright ADM-UI, ADM-VIS, Assessment, Report и PDF | Все сценарии успешны в адресном наборе из 92 и повторе трёх исправленных проверок. ADM-UI сохраняет точную программу и «Все программы», прежний Cycle отсутствует в реестре |
| `git diff --check` | PASS |
| GitHub Full verification | До Ready не запускается. Необходим после независимой приёмки |

Нативная PostgreSQL 15 использовалась только на localhost с отдельной
`p4k_adm04_pytest`. На GitHub задан PostgreSQL 16 из закреплённого ECR.
Реальных вызовов LLM и писем нет. Отдельный выпуск приложения не выполнялся.

Полный локальный набор `pytest --run-integration -q -m integration` дал
400 PASS на рабочем составе до финальной сверки границ доступа. После уточнения
личного архива и customer-доступа повторены 38 адресных интеграционных тестов
на продуктовом SHA. Отдельный повтор HTTP и контрактных unit дал 240 PASS.
Сборка и сквозная квитанция привязаны к продуктовому коммиту. Последующий коммит
содержит только этот отчёт и артефакт доказательств.

## Повторная проверка AC-3/AC-4

Ветка `codex/p4k-adm-path-04`, [Draft PR №379](https://github.com/VadikB/4K_MBTI/pull/379).
Точка продолжения `a0f57d26c9d941c54213f0f6eb28ebee936f1a41`. Продуктовый
коммит `a6a36e51ce10c4ae9e23d30746b250c746c46a03`. Применимые входы и версии перечислены выше.
Допуск владельца отзывается по действующим правилам сессии. Для завершённого
Assessment с действующей сессией принадлежность личного архива определяется
закреплённым назначением.

На исходном SHA новая PostgreSQL/HTTP-регрессия воспроизвела два расхождения.
После перехода участника в B администратор активной A открывал latest, JSON и PDF,
а реестр A возвращал пустой список. При противоречии между `assignment_ref`
назначения и закреплённой программой реестр и личная история скрывали строку,
а status возвращал ID отчёта. Исходный запуск пяти сценариев дал 2 FAIL и 3 PASS.
Деактивация отдельно проверяется на уровне Report ACL и на уровне HTTP-сессии.

- `Api/assessment/assignment.py` задаёт общую сверку владельца, назначения,
  точной опубликованной или снятой редакции программы, каталога и замороженного
  профиля исходной организации. `Api/assessment/results.py` применяет её вместе
  с завершением коллекции и допустимостью маршрута в status, latest и прямом
  чтении JSON/PDF. При противоречии status даёт `not_created` без данных Results
  и Report. Явные чтения закрыты. Порядок выбора разрешённых редакций сохранён.
- `Api/assessment/current.py` применяет тот же критерий к реестру завершённых.
  Архив A доступен действующему администратору активной A после перехода
  участника в B. Личная история, status, latest, JSON и PDF владельца указывают
  на ту же редакцию. Текущая принадлежность участника по-прежнему проверяется
  при работе с активной оценкой.
- `tests/integration/test_completed_assessment_cabinets_db.py` отдельно
  проверяет переход участника, чужого администратора, отзыв роли,
  деактивацию и противоречивую привязку. Тест сверяет audit по ID отчёта,
  оператору и каналам `api`/`pdf`. Запрещённые чтения не создают события.
  Specialist и Student повторяют проверку доступности прежней опубликованной
  редакции по её ID после выпуска следующей. В двух смежных тестах
  `test_assessment_results_db.py` подставлена согласованная фикстура назначения.

В [квитанции повторного Chromium-прогона](evidence/archive-browser.json)
сохранены четыре сценария. ADM04 Specialist завершил 2 из 9 ситуаций, Student
1 из 5. Карточка и реестр прошли от ожидания к одному Report. Два сценария
ADM03 подтвердили точную редакцию программы в кабинетах. При браузерном
прогоне использовано то же продуктовое дерево. Последующая правка уточнила
проверку деактивации в PostgreSQL/HTTP-тесте.

| Повторная проверка | Фактический результат |
| --- | --- |
| `pytest --run-integration -ra -q tests/integration/test_completed_assessment_cabinets_db.py` | PASS, 11 на итоговом продуктовом составе. Архив A, права владельца, отказы, прежняя редакция, PDF и аудит |
| Адресный PostgreSQL-набор completed cabinets, ADM03, Results, отмены и customer ACL | PASS, 43. После усиления теста деактивации набор completed cabinets повторён отдельно |
| `pytest -m e2e tests/e2e` | PASS, 206 |
| `node tests/browser/assessment-u02-live.mjs adm04-specialist-finish adm04-student-finish adm03-specialist-between adm03-student-resume` | PASS, 4 на Chromium 153 |
| `git diff --check` | PASS |

Локальные интеграционные проверки использовали PostgreSQL 15 и отдельную
`p4k_adm04_acl_pytest` на localhost. Предметные ответы и Report синтетические.

Откат исправления выполняется через revert `a6a36e51ce10c4ae9e23d30746b250c746c46a03`.
Изменения затрагивают серверные запросы чтения и тесты. Схема, сохранённые
материалы, сборка frontend и конфигурация выкладки сохранены. Full verification
в GitHub Actions запускается после Ready. Следующий шаг — повторная приёмка
AC-3/AC-4 владельцем.

## Подготовка Ready 2.2.27

Владелец разрешил подготовить 2.2.27 и перевести [PR №379](https://github.com/VadikB/4K_MBTI/pull/379)
в Ready без назначения ревьюеров. Начальный HEAD `be9effef1e0660a502279172e70b1adb443163c9`.
Свежий `origin/main` на `07bb04ce7d074c512411c5126a1123c2423f2813` содержит 2.2.26
и входит в историю кандидата.

`branch_push=true`, `pr=true`, `version_bump=true`, `merge=false`,
`deploy=false`, `artifact_publish=false`. Штатный `npm run ready:prepare -- --candidate 2.2.27`
согласовал четыре файла версии и пересобрал `web/dist`. Проверка версии от
`origin/main`, JS lint, 301 frontend-тест и `git diff --check` прошли.
Откат этапа до слияния выполняется возвратом в Draft и revert коммита кандидата.
Результаты обязательных проверок привязаны к HEAD в разделе Checks PR.
