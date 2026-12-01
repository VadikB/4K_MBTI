# SPEC.02 · Основание рекомендации M06, 29.11.2026

01.12.2026. Корпоративная SPEC.02 в программе 2.1 закрепляет правила v9 в
новом Cycle. Операция один раз выбирает и сохраняет исходные числа, роли
проверяют содержание по тем же записям. Участник видит P00 и шесть
проверенных документов. Сравнение идёт по действующим июльским планам,
а M03 меняет срок только на подтверждённый замер завершённой серии.

Ветка `codex/spec02-m06-comparable-advantage` от `cd8827d8` / 2.1.99, PR №320.
Кандидат приложения 2.1.100. Удалена серверная подстановка M06 по цитатам.
При допуске участник получает текст M06, проверенный обеими ролями.
Генерация и единственный ремонт SPEC.02 сверяют замену в M03 и заново проверяют
основание M06. Tester и Challenger независимо проверяют статус величин и
арифметику. [Карточка](docs/evc/tasks/spec02-m06-comparable-advantage.md) фиксирует
архивный обмен, границы, проверки и откат.

Допуск I02 после `v18c/fresh` проверяет численное преимущество A по требованию
M01. Новый Cycle закрепляет `m5_spec02_materials/v2`. Прежние два `PASS` за
подтверждённость срока воспроизведены и оставляют карточку закрытой. Проверка
сопоставимых планов пропускает дословный M06.

Продолжение PR №320 закрепляет `m5_spec02_materials/v3` в новом Cycle.
I02 получает отдельный ответ каждой роли с собственной цитатой A и B.
Эквивалентные базы можно описать разными словами. В смешанном сравнении
участник видит статус замера, статус плана и границу вывода. Причина
двух неполных JSON на `v19b/fresh` в трассе не установлена.
В живом `v20/fresh` участник не открыл карточку. Несопоставимый довод
сравнивал замер за 1–11 апреля с планом на весь апрель. Повтор сохранённых
обоснований после исправления распознаёт это как предметную причину ремонта.

Апрельские проверки PR №320 сверяют период у процитированной величины.
Одинаковые границы могут быть записаны разными способами. Общий год или
дата другой проверки не заменяют точный интервал. Явно разные интервалы
уходят в один штатный ремонт с датами из документов.

На `v21/fresh` в ремонт ушёл дефект довода M06 о 84% против 90%. Модель
сама изменила подтверждённые 84% на 94%, основания в запросе нет. Правила
v4 сохраняют исходный подтверждённый M03 при ремонте довода. I02 требует
от каждой роли отдельно процитировать число и его статус в своём источнике.
Знак `%` и словесные формы процента сверяются как одна единица.

После `v22/fresh` I02 связывает период с конкретной строкой показателя
или её заголовком и сравнивает календарные границы. Правила v5 описывают
отдельную цитату периода. Сохранённые ответы обеих ролей для 94% и 88%
проходят дословно. Майский период замера 3,6 дня отклоняется для плана 94%.

После `v23/fresh` полный офлайн-повтор даёт 22 PASS у каждой роли
на сохранённом SHA ситуации с дословным M06. Основание I02 из самой строки
или её `adversarial_review` проходит одну проверку. Предлог «в» и союз «а»
не меняют вариант. Календарные границы квартала сверяются с указанными
датами, а конфликт даёт адресное замечание для штатного ремонта.

После `v24/fresh` формула доли сверяется по записи величины и заголовку,
а `basis` может пояснять её своими словами. Проверенные за июнь заявки
дают одинаковую базу без слова «все». Разные охваты и числители уходят
в штатный ремонт с цитатами из источников. Все сохранённые пакеты после
ремонта дают допуск, исходный кандидат с подменой статуса остаётся закрыт.

После `v25/fresh` I02 сверяет статус по связанным заголовку и строке.
Отсутствующий критерий попадания заявки в период даёт предметное
замечание для штатного ремонта с исходными выдержками. При старых числах
нужна подтверждённая исходная база. Полный и неполный комплект различаются
по числителю. Архивный допуск `v24` после ремонта сохранён.

После `v26/fresh` одинаковые датированные базы поступивших заявок
проходят с «за период» и «за этот период». Дословный период можно
процитировать из формулы той же записи. Соседняя запись и другая сторона
остаются вне её области. В обоих архивных раундах обе роли дают PASS.
Неизвестное событие отбора из `v25` по-прежнему запускает штатный ремонт.

После `v27/fresh` правила v8 проверяют весь M06, включая доводы за пределами
цитаты рецензента. Дата M03 и конец подтверждённого замера проверяются
отдельно. Замечание к календарю указывает точный источник. Штатный ремонт
сохраняет M03 при исправлении M06 и требует исходного основания для
исправления календарной записи.

# M6 Evidence · Повтор после M6_SIMPLE_BASIS, 29.11.2026

Ветка `codex/m6-simple-basis-retry` от `eee4e3e8` / 2.1.98. Архивный
`E03` принят штатным валидатором после удаления ложной записи пересмотра
из копии ответа. `m6_evidence/1.0.4` уточняет оформление Composite и
сохранение связей в единственном повторе. Один живой ответ DeepSeek Flash
принят с обоими наблюдениями. Backend — 1696 passed, интеграция — 80 passed.
[Карточка](docs/evc/tasks/m6-simple-basis-retry.md) содержит исходные
отказы, отрицательные контроли и откат. Владелец поручил выпуск 2.1.99
через PR №319 после обязательного CI, затем приёмку на Mac.

# Продолжение задания 16 · Структурированные ответы M5

PR №318 в ветке `codex/task16-m5-structured-responses` обновлён от `8c512a24` после PR №317. Кандидат приложения 2.1.98. [Карточка задания 16](docs/evc/tasks/task16-m5-saved-turn.md#полный-адресный-фрагмент-в-pr-318) фиксирует архивную разметку №39, полный запрос C1, изоляцию C3 и проверки повтора и M04. Слияние запускает владелец, после штатной выкладки выполняется новая живая проверка программы 2.0.

Если единственный адресный фрагмент содержит только имя и уточнение не проходит проверку, участник видит подсказку ведущего по сохранённому ходу. Проверка границ учитывает явные обращения, а доступ к ответу на общую и личную части зависит от аудитории обеих частей.

# Задание 15 · Свидетельства итогового уровня M6, 28.11.2026

PR №317 поверх `68def6ae`. Новый Cycle закрепляет
`m6_indicator_assessment/1.0.2` для final. Первый запрос и единственный повтор
требуют собственного основания для L1–L3. Повтор сообщает индикатор и поле при
смысловом отказе. Локальное назначение №1 программы 2.1 остановилось до допуска
SPEC.02 после штатной доработки материалов. Владелец поручил слияние после
обязательного CI. [Карточка](docs/evc/tasks/task15-m6-final-indicator-evidence.md)

# Задание 16 · Сохранённый ход SPEC.03, 28.11.2026

Ветка `codex/task16-m5-saved-turn` от `c3620299` / 2.1.94. В трассе назначения №38 `SCENARIO_CONTROL` отклонил `CONTINUE` из-за транспортного `type`. В [карточке](docs/evc/tasks/task16-m5-saved-turn.md) зафиксированы исходная пара, узкая совместимость классификатора, повтор и приёмка программы 2.0 после штатного выпуска.

# Задание 13 · Адресный пересмотр связи M6, 28.11.2026

Ветка codex/task13-m6-attribution-repair от bdf23d73 (2.1.91, PR №310). Сверены оба ответа и замечание №37. Механизм 1.0.3 переносит дословные поля M2 в сборку и сохраняет проверенный материал при пересмотре связи, в том числе в final_as. [Карточка задачи](docs/evc/tasks/task13-m6-link-repair.md) содержит архивные границы, контроли задания 12 и откат. Общий TEST проверяется одним новым обычным назначением программы 2.0.

После слияния PR №314 ветка обновлена от 63bb01f7. Кандидат приложения — 2.1.94. Владелец разрешил слияние №313 после успешных frontend, pytest и full-verification на точном SHA и один обычный синтетический прогон программы 2.0 в общем TEST.

# Задание 12 · Перенос M5 v0.6 на main, 28.11.2026

Кандидат приложения 2.1.93 переносит батарею из закрытого PR №311 поверх слитого №312. Новый Cycle 2.1 закрепляет персонализацию 2.0.0, сохранённый Cycle 2.0 продолжает работать с прежним манифестом. Открытое условие публикации программы и проверка штатной выкладки описаны в [карточке переноса](docs/evc/tasks/m5-battery-v06/transfer-main.md).

# Задание 12 · Приёмка M5 v0.6, 28.11.2026

PR №311 продолжен от `52b483a0` на проверенной версии №312 `d18575c1`. Программа 2.1 закрепляет каталог 1.4.5, сценарий 1.10.4 и контракт содержания 2.1.4. Исправления материалов SPEC.02 и SPEC.03, путь уточнения профиля и границы изолированной приёмки описаны в [карточке](docs/evc/tasks/m5-battery-v06/STATE.md).

# Задание 11 · Профессиональная функция и полномочия в AS, 28.11.2026

Ветка `codex/task11-participant-grounding` от `bdf23d73` / 2.1.91. Новый Cycle опубликованной программы закрепляет версию правил персонализации. SPEC.02 начинается с письменной задачи, генерация и проверка получают одни основания M4. Диагностика TEST, подставной и живой прогоны, First/Next и repair описаны в [карточке](docs/evc/tasks/task11-m5-participant-grounding.md).

Адресное уточнение для PR №312 учитывает автора и получателя свободного текста. Два примера владельца и подмена профессии проверены с пакетом `2.0.0`. После полного CI этого кандидата владелец разрешил отдельное слияние и штатный TEST.

# Задание 10 · Уточнение ответа рецензента M5, 28.11.2026

Ветка `codex/task10-m5-review-clarification` от `4b1154e5` / 2.1.90 после PR №309.
Диагностика №36, контролируемая SPEC.02 и проверка обычной подготовки First/Next
описаны в [карточке](docs/evc/tasks/task10-m5-review-clarification.md).
Далее обязательный CI, штатный выпуск на TEST и живой маршрут нового назначения.

# Задание 9 · Передача диалога и выданных документов в M6, 27.11.2026

Ветка `codex/task9-dialogue-handoff` от `fafd085f` / 2.1.89, [PR №309](https://github.com/VadikB/4K_MBTI/pull/309). Исходный HTTP-тест на PostgreSQL воспроизвёл четыре отказа из пяти. С исправлением проходят все пять исходных ветвей. Проверки C‑45, хеши, совместимость и условия приёмки TEST описаны в [карточке](docs/evc/tasks/task9-dialogue-handoff.md).

Кандидат 2.1.90 подготовлен от `main` по поручению владельца на выпуск PR №309. Приложенный патч сверяет адресатов реплик с сохранённой аудиторией хода в C‑45. После обязательного CI и deploy приёмка на TEST продолжает сохранённую SPEC.03 назначения №35.

# Задание 5 · Полное замечание в повторе M6, 27.11.2026

Ветка `codex/task5-m6-bundle-repair` от `5d42abc2` / 2.1.88 после PR №305 и №307. Один повтор сообщает ошибки цитат и пропущенные `indicator_id`. На `m6_evidence/1.0.1` и `1.0.2` синтетический SPEC.02 прошёл от 0/9 до 9/9, C‑54 и `NO_QUESTION`. Сохранение корректной цепочки, отрицательные контроли, чтение TEST №33 и полномочия draft PR зафиксированы в [карточке](docs/evc/tasks/task5-m6-bundle-repair.md).

В [PR №308](https://github.com/VadikB/4K_MBTI/pull/308) добавлена серверная защита проверенной цепочки в `1.0.1` и `1.0.2` с точным полем отказа. Сохранён обоснованный пересмотр по №305. Приложенный тест на `6ef0ce00` дал 3 failed, на исправлении все 6 passed. Кандидат `2.1.89` подготовлен для Ready и полного CI. TEST доступен для чтения.

На `211d3e83` полный локальный integration дал 660 passed. Два запуска GitHub остановились на 15‑минутном лимите integration, все браузерные проверки прошли. Лимит integration увеличен до 20 минут для полного прогона.

Продолжение от `3c8069fe` сохраняет корректную сводку индикатора при повторе M6 Evidence. Исправление самой сводки допустимо при её ошибке, новом валидном свидетельстве или пересмотре по №305. На обоих контрактах прошли 26 приложенных и 6 прежних проверок, в изолированной PostgreSQL — 18 адресных интеграционных проверок. Подробности в [карточке](docs/evc/tasks/task5-m6-bundle-repair.md#сохранение-сводки-индикатора-при-повторе).

# Задание 7 · Границы цитаты на сервере M6, 27.11.2026

Ветка `codex/task7-m6-server-quote-spans` от `026576a0` / 2.1.85. Новый Cycle закрепляет `m6_evidence/1.0.2`. Сервер вычисляет границы точной цитаты и проверяет полную цепочку свидетельств. Синтетическое сравнение, проверки, совместимость и откат описаны в [карточке задачи](docs/evc/tasks/task7-m6-server-quote-spans.md).

Продолжение в PR №305 подготовлено поверх `5cdcc30c` / 2.1.86. Повтор M6 проверяет сохранение основания при schema-ошибке и при исправлении цитаты, включая явный пересмотр атрибуции. Владелец поручил выпустить следующий PATCH после обязательного CI до `main` и TEST.

PR №306 занял 2.1.87. База обновлена до `632a0bbd` для нового кандидата 2.1.88 и повторного CI.

# Задание 6 · Ошибка обработки ответа и итогового отчёта, 27.11.2026

Ветка `codex/task6-processing-status` от `026576a0` / 2.1.85. Проекции участника и администратора различают сбой M6, расчёта и выпуска отчёта по сохранённым данным назначения. Оба кода M6 проверены на синтетической программе 2.0 с отдельной PostgreSQL. [Сравнение до и после, проверка и откат](docs/evc/tasks/task6-processing-status.md).

Проверка №33 дополнена для M6 Evidence и M6 Assessment. Повторное чтение не создаёт работу, восстановление снимает ошибку у обеих ролей, M7 открывает завершение ситуации, сохранённый ход остаётся в одном экземпляре. Ошибка отчёта отдельно воспроизведена на №34. PostgreSQL 2 PASS, Chromium 3 PASS.

Владелец разрешил один Ready PR в `main`, squash merge после обязательных проверок и штатный TEST. Кандидат 2.1.87 от `5cdcc30` / 2.1.86 после слияния задания 5, локальный preflight PASS.

---

# Задание 5 · Адресный повтор промежуточного M6 Evidence, 27.11.2026

Локальная ветка `codex/task5-m6-interim-retry` от `026576a0` / TEST 2.1.85. Реализованы проверка текущего C-45, идемпотентный захват через штатную аренду и уточнение диагностики диапазона цитаты. Синтетический повтор сохранил один ход, прошёл C-54 и M7 и предъявил SPEC.03 один раз. На TEST проведены читающие проверки назначения №33. Команда, проверки и условия выпуска зафиксированы в [карточке](docs/evc/tasks/task5-m6-interim-retry.md).

# P4K-SUP-UX-FIX-01 · Реестр и карточка организации, 26.11.2026

Редакция 1.1 перенесена в `codex/p4k-sup-ux-fix-01` на `97d53ca` / 2.1.80. AC1–AC5 охватывают реестр, отдельные разделы карточки, снятие роли у последнего администратора и вход в полное удаление. AC6 добавляет сообщение у поля рабочей почты при попытке выдать роль себе. Проверки и снимки относятся к локальной сборке и выделенному синтетическому контуру. [Карточка и условия выпуска](docs/evc/tasks/p4k-sup-ux-fix-01.md)

Владелец принял редакцию 1.1 и поручил слить её в `main`. Релизная база `99dc482` / 2.1.81. Готовится кандидат 2.1.82 с проверками точного SHA перед squash merge и штатным развёртыванием на TEST.

Для [PR №301](https://github.com/VadikB/4K_MBTI/pull/301) браузерные регрессии используют новые маршруты платформы и кабинет администратора. Исправлено переполнение ссылки удаления и меню снятия прав при ширине 320 px и увеличенном тексте.

# P4K-SUP-UX-03 · Администраторы и участие в оценке, 21.11.2026

Локальный результат в ветке `codex/p4k-sup-ux-03` от проверенной `origin/main` `7b5f0f55` / 2.1.57. Для ручной и настроенной роли выдача сохраняет членство участника, новый администратор получает только административный доступ. Сервер сериализует отзывы, сохраняет последнего администратора и приостанавливает выдачу/отзыв у неактивной организации. Проверены новый именной вход, прежний архив, прямой URL и PDF, отзыв при той же сессии и сохранность собственных отчёта и назначения. На 1440 / 390 / 320 px приложены пары с локальным эталоном v1.6. Два внешних экрана ответили HTTP 401. Подключение внешнего каркаса зависит от карточки 02. Адресный повтор после обновления старого сценария защиты последнего администратора прошёл. Полномочия выпуска отдельно. [Отчёт](docs/evc/tasks/p4k-sup-ux-03.md).

Draft PR #280 обновлён от `dea4d565` / 2.1.58. Конфликты разрешены пересборкой `web/dist` из объединённых исходников. Локально 539 frontend/harness, 34 адресных HTTP/unit и 4 Chromium PASS. Актуальный быстрый CI фиксируется в [PR #280](https://github.com/VadikB/4K_MBTI/pull/280).

Владелец разрешил кандидат `2.1.59`, Ready и полный CI для PR #280. Канонический preflight PASS на базе `dea4d565` / 2.1.58, версия и сборка согласованы. Слияние и развёртывание требуют отдельного поручения. [PR #280](https://github.com/VadikB/4K_MBTI/pull/280).

Полный CI `55661589` выявил устаревший Playwright-сценарий F23/F10/F11. Адресное исправление прошло на выделенной PostgreSQL. PR #281 занял 2.1.59 в `main`; новый номер требует решения владельца.

Владелец разрешил 2.1.60. Ветка обновлена от `db4abf7e` / 2.1.59, конфликт авторизации и сборки разрешён. Preflight PASS. Локально 539 frontend/harness, 53 Python и 5 Chromium PASS. Полный CI нового кандидата ведётся в [PR #280](https://github.com/VadikB/4K_MBTI/pull/280).

---

# Admin 03 — обращение участника, 19.11.2026

20.11.2026 владелец явно разрешил кандидат `2.1.40` и порядок миграции «остановить старые writers → применить схему → развернуть новый API → возобновить запись». Восстановление — новая версия или совместимый hotfix с сохранением данных; откат только кода 2.1.39 несовместим. Подготовка Ready и полный CI разрешены; merge/deploy требуют отдельного решения. Текущий PR — #256.

Владелец прямо поручил реализовать Admin 03 из архива SHA-256 `a3c20e10509772bc263c5d6fd44983210dff49d876183e3317d4f0b7b240405d` и подготовить отдельный PR. Ветка `codex/admin-appeals-03` создана от `d17fba64` / main 2.1.38 и перенесена на `302bf576` / main 2.1.39. Реализованы tenant/owner HTTP-доступ, запись обращения в контексте назначения, атомарное взятие в работу, отдельный неизменяемый ответ и readback в «Мои оценки». Старые записи остаются с неизвестным назначением. Адресные integration/HTTP на изолированной PostgreSQL — 7 PASS; frontend — 476 PASS, HTTP — 218 PASS, backend — 1299 PASS; браузерный fixture — 2 PASS, визуальные снимки 1440/390 px проверены. Сквозной browser UI→HTTP→PG с новым входом участника — PASS на изолированной БД; GET готовности заменён синтетическим fixture. Draft PR #256 создан, быстрый CI точного первого head — 2 PASS / 4 ожидаемых SKIP. Миграция снимает старый unique и требует остановить старые writers; откат одного кода 2.1.39 несовместим. Перед Ready нужен явный допуск владельца на порядок миграции и кандидат версии. `branch_push/pr=true`, `merge/deploy/version_bump/artifact_publish=false`. [Отчёт](docs/evc/tasks/admin-appeals-03.md).

---

# Admin 02 — решение владельца о слиянии, 19.11.2026

PR #252 Ready, base `1c7fcb9c` / 2.1.37, кандидат 2.1.38. Head `e79a55ee` прошёл frontend, pytest, integration, fast browser, четыре runtime shards и итоговый full-verification; GitHub показал 9 PASS, штатный deploy-test SKIP и отсутствие конфликтов. `origin/main` повторно сверен. Владелец ответил «ревью считаем пройденным, продолжаем» после передачи PR с указанием, что следующий шаг — review и отдельное решение о слиянии. Это принято как приёмка результата и разрешение на squash merge с автоматическим deploy на `test`; `branch_push/pr/version_bump/merge/deploy=true`, `artifact_publish=false`. Активно: CI нового документального head, повторная сверка main и слияние PR, затем проверка автоматического deploy. [Отчёт](docs/evc/tasks/admin-organization-02.md).

---

# P4K_ASSESSMENT_REFUSAL_UI_01 — выпуск 2.1.36

Владелец принял локальный результат и поручил создать PR, выполнить полные
проверки и слить в main после успеха. Base `592527e5` (2.1.35).
Причина отказа Next сохраняется при повторном чтении, reload и возврате
из «Моих оценок». Ветка `codex/p4k-assessment-refusal-ui-01-release`.
Готовность к слиянию подтверждают обязательные проверки CI на PR.
[Карточка задачи](docs/evc/tasks/p4k-assessment-refusal-ui-01.md).

---

# P4K_CASE_ADMISSION_01 / PR251 — исправлена гонка browser-fixture, 19.11.2026

На af4a2918 frontend/pytest/integration/4 runtime shards PASS; fast browser FAIL
в неизменённом QA04 scroll-position assert320px. Локально воспроизведено1/10.
Только test setup использует instant scrollTo350 и строгий assert350 вместо
присваивания scrollTop с CSS smooth. Продуктовые JS/CSS, допуски и gates не менялись.
QA04 целиком6 PASS/1 reference SKIP; исходный320px20 повторов PASS.
Версия2.1.35 сохраняется; полный CI нового head обязателен. Допуск владельца на
push/PR/merge после успеха и штатный TEST deploy сохраняется.
Активно: idempotent ready:prepare → test-fix commit/push → весь CI нового head →
свежая база → squash merge → TEST deploy. PR: https://github.com/VadikB/4K_MBTI/pull/251.

---

# P4K_CASE_ADMISSION_01 — разрешён PR и merge, 19.11.2026

Прямой ответ владельца: «Результат принимаю. Создавай PR, запускай полные проверки
и после их успешного завершения сливай в main».
По CONTRIBUTING-MERGE-AUTH-01: branch_push/pr/version_bump/Ready/merge=true,
merge только после успешных обязательных checks актуального head; deploy=test
через штатный workflow. artifact_publish/pilot/production/paid LLM/mail=false.
Destination: публичный VadikB/4K_MBTI, текущий code/tests/docs/synthetic evidence.
Принят локальный кандидат b7657bb06e0b3d639cbfd82d04c332bde0af53ff;
backend1294/HTTP218/integration468 PASS, 2 real-provider SKIP, адресно130 PASS.
Свежий main fd6d4e0c/2.1.34; следующий PATCH2.1.35 разрешён этим поручением.
ready:prepare2.1.35/build/release/lint/frontend/harness/audit-high PASS.
Активно: release commit/push → Ready PR → полный CI → merge → штатный TEST deploy. Прежние false flags ниже относятся к завершённому локальному
этапу и заменены этим прямым допуском в указанной области.
Карточка: docs/evc/tasks/p4k-case-admission-01.md.

---

# P4K_CASE_ADMISSION_01 — локальное исправление допуска, 19.11.2026

База: `fd6d4e0c24981246a939199de42672322d1999b5`, Product 4K 2.1.34.
Ветка: `codex/p4k-case-admission-01`, отдельный worktree `/private/tmp/p4k-case-admission-01`.
Карточка: [P4K_CASE_ADMISSION_01](docs/evc/tasks/p4k-case-admission-01.md).

Исправлены AC-1–AC-5: структурированная ошибка проверки отделена от дефекта AS;
Tester/Challenger сохраняются независимо; блок не теряется при неполном Challenger;
JSON exhaustion машинно различим; кандидаты с неверной формой проверяются без
исключений типов; безопасный отказ читается по той же операции и в runtime Cycle.
Синтетические HTTP подтверждают прежнюю закрытую AS/Turns/план/оба лимита/deadline,
два чтения и два параллельных обращения без повторной AS. Приёмка адресно130 PASS.
Первичные backend1289/HTTP218 PASS; причины первого integration и адресные повторы
зафиксированы в карточке. Финальные base/candidate/tested SHA и полный повтор
зафиксированного кандидата — в FINAL_REPORT.md и manifest локальной поставки.

Продуктовые артефакты, старые snapshots, правила M7 и версия приложения не менялись.
ready:prepare подтвердил базу и вернул2: выпуск потребовал бы версии2.1.35.
branch_push/pr/merge/deploy/version_bump/artifact_publish=false; остановка на
локальном кандидате. CI/real LLM/методологическая приёмка/выпуск NOT_RUN.
Откат — revert собственного локального коммита. Следующий этап — ревью владельца;
для публикации и выпуска нужно отдельное поручение.

---

# QA-04 — уточнены оба штатных исхода статуса, 18.11.2026

PR248/2.1.32: test helper допускает нейтральный accepted receipt или очищенную
зону после character reply. Errors/unknown не считаются успехом; server trace,
POST count и авторство сохранены. Продуктовые исходники прежние.
Локально539 +3 owned DB/browser cases PASS, включая character и stalled body;
предыдущие4 runtime cases также PASS. Ресурсы закрыты. Активно: полный CI нового
head → squash merge → штатный TEST deploy. Допуск владельца сохраняется.

---

# QA-04 — PR248: исправлены CI assertions, 18.11.2026

Кандидат2.1.32, main/e67cf7a. Старый CI ошибочно требовал скрывать status zone
после accepted ответа; обновлены test consumers. Product source неизменён.
Локально539 +4 controlled DB/runtime browser PASS. Свои ресурсы закрыты.
Активно: полный CI нового head → merge → штатный TEST deploy.
[QA04 PR](docs/evc/tasks/p4k-postw02-qa-04/PR.md).

---

# QA-04 — разрешён выпуск после QA03, 18.11.2026

Владелец подтвердил точный состав и публичный VadikB/4K_MBTI:
«Разрешаю этот состав и публичный репозиторий». Это ответ на вопрос о публикации
кода/tests/web-dist/report/synthetic screenshots/logs QA04, PR в main и merge
после CI. Также: «третье задание слито в main. перепроверь и приступи к своей
выгрузке на main». Зависимость проверена: PR247 MERGED/e67cf7a, main2.1.31.
branch_push/pr/version_bump/Ready/merge=true, deploy=test штатным workflow;
artifact_publish/pilot/production/real LLM/mail=false. Прежний отказ снят новым
прямым допуском; старые записи ниже исторические. Кандидат QA04 —2.1.32.
Кандидат2.1.32: ready/frontend539/HTTP3/browser22/lint/audit-high/build48/diff PASS.
Активно: публикация PR → полный CI точного head → squash merge → TEST deploy.

---

# QA-03 — Ready и merge разрешены, 18.11.2026

Прямое поручение владельца: «Переводи PR #247 в Ready for review, запускай
полные проверки и после их успешного завершения сливай в main».
По CONTRIBUTING-MERGE-AUTH-01 разрешены branch_push/pr/version_bump/Ready/merge=true,
deploy=test штатным workflow после merge; artifact_publish/pilot/production=false.
Main997e4eb /2.1.30 актуален; кандидат — непосредственный PATCH2.1.31.
Границы QA-03 сохраняются; реализация interview.js8b3ca49 не меняется.
Активно: canonical ready:prepare → release commit/push → Ready → все обязательные
CI точного head → свежая база → squash merge → наблюдение штатного TEST deploy.
Старые false flags ниже относятся к прежним этапам и заменены этим поручением.


---

# QA-04 — публикация остановлена automatic review, 18.11.2026

Готовый payload862c36a; push в публичный VadikB/4K_MBTI отклонён: reviewer
требует точного согласия на destination и код/tests/dist/report/synthetic evidence.
Remote ветки/PR нет, обхода/повтора нет. Запрошен точный допуск публикации;
отдельно ожидается решение QA03 prerequisite. Локальные проверки остаются PASS.
Полное основание: [QA04 PR](docs/evc/tasks/p4k-postw02-qa-04/PR.md).

---

# QA-04 — разрешён PR и merge, 18.11.2026

Владелец: «результаты приняты. выпускай PR и сливай его в main».
branch_push/pr/merge/version_bump=true, deploy=test через штатный workflow.
QA03 PR247 ещё OPEN; fresh main997e4eb. Уточняется отдельный допуск QA03;
независимая подготовка draft QA04 продолжается. Merge QA04 до dependency/CI запрещён.
Текущий этап: [QA04 PR](docs/evc/tasks/p4k-postw02-qa-04/PR.md).

---

# QA-04 — локальная реализация завершена, 18.11.2026

Код/tests/dist и финальный UI head a134d58, собственная ветка codex/p4k-postw02-qa-04.
Последовательная локальная база QA03/8930e64 + main997e4eb, версия2.1.30.
C1–C8 PASS: frontend473/HTTP3/browser22, после placeholder/типографики/blocked-label — QA04 browser7;
lint/build/dist48/diff PASS. Все свои ресурсы закрыты, LLM/mail0.
branch_push/pr/merge/deploy/version_bump/artifact_publish=false.
Отчёт и следующий шаг: [QA04 STATE](docs/evc/tasks/p4k-postw02-qa-04/STATE.md).
Ниже сохранена история прежних этапов QA03; их разрешения не перенесены на QA04.

---

# QA-03 — публикация прямо разрешена, 18.11.2026

Владелец прямо подтвердил: «Да, разрешаю опубликовать ветку QA-03 с кодом,
тестами, отчётом и синтетическими снимками в VadikB/4K_MBTI и создать draft PR
в main». Это новый точный допуск destination/payload, снимающий прежнее ожидание
после отказа automatic approval review. branch_push/pr=true;
merge/deploy/version_bump/artifact_publish=false. Собственная ветка:
codex/p4k-postw02-qa-03; destination https://github.com/VadikB/4K_MBTI; base main.
Fresh main997e4eb неизменён. Код/тесты/dist после проверок не менялись;
frontend463/HTTP3/browser12/lint/build/diff PASS сохраняют применимость.
Текущий шаг: push → один draft PR → наблюдение быстрого CI точного head.
Ниже сохранён журнал предыдущих этапов; старый блокер снят новым поручением.

---

# STATE — QA-03: push отклонён automatic review, 18.11.2026

Локальная подготовка PR завершена, merged base997e4eb, tests463/HTTP3/browser12
PASS. Automatic approval review отклонил push58fff10 в VadikB/4K_MBTI: не
подтверждено явное разрешение на этот конкретный destination и payload.
Remote ветка/PR/CI не созданы; повтор/обход запрещён и не выполнялся.
Ожидается точное подтверждение публикации ветки/одного draft PR в этот repo.
merge/deploy/version_bump=false. Состояние/основание — QA-03/PR.md.

---

# STATE — QA-03: публикация PR, 18.11.2026

Владелец прямо поручил: «выполни PR в main». Разрешены push собственной ветки
`codex/p4k-postw02-qa-03` и создание PR в `VadikB/4K_MBTI`, base `main`, с кодом,
тестами, отчётом и синтетическими evidence. `branch_push/pr=true`.
Поручение на PR не является поручением на merge: `merge/deploy/version_bump/
artifact_publish=false`. Подготовка — draft по CONTRIBUTING до release-этапа.
Интегрируется main `997e4eb` /2.1.30; исходники QA-03 не конфликтуют,
STATE сохраняет истории, dist пересобирается из объединённых источников.
Совместимость PASS: frontend463/HTTP3/browser12/lint/build45/diff.
Активно: commit/push → draft PR и быстрый CI; детали — QA-03/PR.md.

---

# STATE — P4K-POSTW02-QA-03, 17.11.2026

Локальная [QA-03](docs/evc/tasks/p4k-postw02-qa-03/TASK.md) завершена в
`codex/p4k-postw02-qa-03`, база/main71a9c53 /2.1.28.
Код/tests/dist `8b3ca49d9398366b42ffea736dfeab885712fa93`; отчёт и доказательства —
[REPORT](docs/evc/tasks/p4k-postw02-qa-03/REPORT.md),
[STATE](docs/evc/tasks/p4k-postw02-qa-03/STATE.md).
Runtime single-flight, восстановление текущей Next-кнопки и подтверждённое время
проверены: frontend431/HTTP3/ownedDB3/browser12 +lint/build45/diff PASS.
Рабочие данные/API/методология неизменны; свои ресурсы остановлены.
Публикация/PR/merge/deploy/version_bump/artifact_publish=false, CI NOT_RUN.
Следующий этап — приёмка владельцем. QA-04 не запускалась.
Ниже история прежних задач; её полномочия сюда не переносятся.


---

# STATE — P4K-REPORT-FIX-02, 17.11.2026

Локальная реализация завершена: [TASK](docs/evc/tasks/p4k-report-fix-02/TASK.md),
[STATE](docs/evc/tasks/p4k-report-fix-02/STATE.md), [CHECKS](docs/evc/tasks/p4k-report-fix-02/CHECKS.md).
Base/FIX-01 `71a9c535`, code candidate/tested `9422308cce138fd39330412ee7a89021797a678f`,
2.1.28, ветка `codex/p4k-report-fix-02`. Обе полноты/исходы и основания в сравнении
1.2.0; две серии радара, панель/пара/reload; серверный PDF v3; оболочка POSTW02;
`npm run preview:reports` P01–P06. Итог: backend1224/HTTP202/frontend404/browser38,
lint/build/diff PASS. Четыре снимка/два PDF; реальные БД/LLM/письма=0, свои процессы
остановлены. [Как посмотреть](docs/evc/tasks/p4k-report-fix-02/HOW_TO_VIEW.md):
`http://127.0.0.1:18972/__reports/`, Ctrl+C, TTL15 минут.
Владелец принял результат: «принято, заливай на main».
`branch_push/pr/merge/version_bump=true`, `deploy=test`, `artifact_publish=false`.
Свежий origin/main `71a9c535` / 2.1.28; кандидат PATCH 2.1.29.
Следующий шаг — canonical Ready/PR/обязательный CI точного head/squash merge и
штатный TEST deploy. REPORT-11 не изменялся. Исторические полномочия ниже
не переносятся.
PR [#245](https://github.com/VadikB/4K_MBTI/pull/245): после первого CI владелец
разрешил ограниченный dev-fix. Knip сохранён; exact fork override закрывает все
цепочки picomatch в npm/Bun, audit с прежним high-порогом PASS. Совместимость и
неуспешный первый CI — [DEPS](docs/evc/tasks/p4k-report-fix-02/DEPS.md).
Локально frontend407/browser6/lint/build PASS; активен полный CI обновлённого head.

---

# STATE — P4K-REPORT-FIX-01, 17.11.2026

Активная карточка: [P4K-REPORT-FIX-01](docs/evc/tasks/p4k-report-fix-01/TASK.md).
База `0aadde0` (2.1.27), кандидат `2.1.28`, ветка `codex/p4k-report-fix-01`. Локально исправлены
F01/F04/F05: очистка выбранного отчёта/контекста графика, единая загрузка PDF с
ошибкой/повтором и защитой выбора, совместимые публичные подписи API/UI/PDF.
Results/C-67 и рабочая БД не изменялись; миграции, LLM и письма не использовались.
[CHECKS и снимки](docs/evc/tasks/p4k-report-fix-01/CHECKS.md).
`branch_push/pr/merge/version_bump=true`, `deploy=test`, `artifact_publish=false`: прямое
поручение владельца «выкладывай на main» после передачи `32ecd71`.
Следующий шаг — PATCH/Ready/PR, обязательный CI и штатный squash merge/test deploy; FIX-02 и REPORT-11 не запускались.
Ниже сохранена история; её полномочия не переносятся на эту задачу.

---

# STATE — P4K-REPORT-09, 17.11.2026

Активная карточка: [P4K-REPORT-09](docs/evc/tasks/p4k-report-09/TASK.md). База `44349d57` (REPORT-08), ветка `codex/p4k-report-09`, кандидат `2.1.24`. Адресная коррекция опубликованного M8 Report подготовлена локально: immutable original, проверенный кандидат, атомарный указатель, защищённая разница и личный экран. Результат, источники, проверки и откат — в [STATE](docs/evc/tasks/p4k-report-09/STATE.md) и [CHECKS](docs/evc/tasks/p4k-report-09/CHECKS.md). Локальные backend/HTTP/frontend/browser и полный integration на изолированной PostgreSQL прошли; PR CI и приёмка владельца впереди. `branch_push/pr/version_bump=true`, `merge/deploy/artifact_publish=false`. Ниже история прежних карточек; их полномочия не переносятся.

# STATE — P4K-W02-01 / ADD01, 14.11.2026

Активная карточка: [P4K-W02-01](docs/evc/tasks/p4k-w02-01/TASK.md), дополнениеADD01.
Исходный head47d11f7, base/mainb0bf7a4; версия2.1.7 сохранена.
Восемь визуальных правок завершены; контрольный снимок и первичные проверки —
в task STATE/CHECKS/evidence/add01. Local324frontend,4targetedbrowser,
повторW02послеCSSfix1PASS, actualPATH29HTTP/ownPG1PASS. Свои ресурсы остановлены.
Активно: обновлениеPR221/mandatoryCI новогоhead; humanreviewPENDING.
Ручная приёмка длинного ответа/формы/телефона отложена послеmain/TEST поADD01.
merge/deploy/artifact_publish=false. Следующая карточка отдельно.
Ниже история прежних задач; их полномочия сюда не переносятся.

# STATE — F02, локальная передача11.11.2026

Текущая карточка: [F02 — удаление человека](docs/evc/tasks/f02-delete-person/TASK.md).
Исходник/детальное состояние/доказательства — в том же каталоге (SOURCE.txt,
STATE.md, CHECKS.md, evidence/). Одна ветка `codex/f02-delete-person`,
code SHA `15232259d5915d564c7c9551dd80941862c3cd9a`, база/main748be43/2.0.97.
Прямое удаление/отдельное снятие прав, server scope+configured/self/last-admin,
actor receipt/R01/auth locks и concurrent dependency closure реализованы.
Final local: backend1086/HTTP144/frontend261/integration385+2SKIP/browser3 PASS,
lint/build/idempotent dist/diff-check PASS. AC01–AC05 PASS на собственном synthetic
UI→HTTP→PostgreSQL контуре; user data/.env/paid LLM/реальные письма не затронуты.
Owned cleanup/absence и stop PostgreSQL выполнены; legacy false не мигрированы.
После передачи владелец прямо поручил «выложи на main»: push/один PR/необходимый
PATCH/mandatory CI/merge/штатный TEST разрешены; publication/pilot false.
Активно: PATCH2.0.98 → PR/CI → main/TEST; `f02-delete-person/RELEASE.md`.
GitHub actor `bvvfructus-jpg`, fresh main748be43. Human visual PENDING.
Разрешения других задач не переносятся.
Следующую карточку автоматически не запускать.

Ниже сохранённая история; её активные формулировки относятся к прежним задачам.

# STATE — AC18-FINAL-REL-01

07.11.2026. После приёмки branch PATH владелец «делаем»: готовим один финальный
выпуск, без промежуточного test deploy и без нового LLM. Fresh origin/main339aff9/
2.0.74, чистая codex/ac18-auth-readiness38bf8244; foreign root и3 untracked сохранены.
Canonical ready preflight exit2 сохранён; затем владелец прямо утвердил2.0.75(PATCH).
Bump/push/PR/mandatoryCI разрешены; merge/deployfalse, human review NOT_RUN.
Actual full branch PATH8336eef3… PASS:10 операций/749363 tokens, admissionPASS,
repairfalse, explicitstart201/ASdcaa65f1…/ответов0,4widths+visualPASS; owned cleanup
и independent absent readback PASS. Primary64 files теперь сохраняются в Git:
docs/evc/evidence/ac18-branch38-path; общий пакет SHAe6dd3a0e… передан владельцу.
Новые runner/release units24 PASS, verifier64/link10/diff-check PASS; передача
подготовки фиксируется docs-only commit, runtime38bf8244 не меняется.
Canonical2.0.75 PASS дважды,45dist idempotent; newfrontend146/receipt66/Python24/
browser9 PASS, lint/release/evidence PASS.18 runtime hashes прежние,45 normalized
module/import graph совпадает с paid38bf; только4 metadata release values изменены.
Активно: release commit/push → PR/mandatoryCI →
humanreview → отдельный merge/deploy допуск. PREP-DIAG-01 UNKNOWN отдельно.
Карточка/отчёт: ac18-final-release. Ниже история, не текущий запрет/результат.

# История — AC18-AUTH-READY-01

07.11.2026. Отдельная локальная `codex/ac18-auth-readiness`, база339aff9/main/test2.0.74.
Владелец разрешил узкий UI/harness fix и бесплатные проверки; release flags всеfalse.
Run2835475f… завершён FAIL до LLM на auth step1 вместо2; owned cleanup/absent readback
PASS, исходные evidence сохранены. Причина именно run UNKNOWN, causal identity с
воспроизведённой readiness-гонкой NOT_PROVEN; PREP-DIAG-01 отдельно UNKNOWN.
Реализованы pending hidden/disabled/submit guard, отдельное validation generation,
semantic-ready exact-email helper и safe failure capture активной вкладки.
Before2 FAIL; первая targeted5 PASS; frontend146/backend956/HTTP108 PASS;
широкий browser126 PASS/1 ошибка нового test expectation URL, исправлена только
проверка; финальный полный повтор127 PASS, flaky0/retries0. Build45 byte-idempotent/lint PASS.
Продуктовые Api/схема/артефакты/admission/repair не менялись; CI/новый deploy/LLM NOT_RUN.
Implementation c4a6a0cb1e28cda7a4188ac8d4efef33c237999c, итоговый handoff docs-only.
Карточка/отчёт/evidence: ac18-auth-readiness. Локальная проверка и передача завершены;
выпуск и новый AC18 требуют отдельных разрешений. Однократный run уже израсходован,
heartbeat PAUSED. Main339aff9/test2.0.74 не содержат эту правку.

# История — PROVIDER-ROLES-01

## R2 — 07.11: кандидат2.0.74, разрешены bump/push/PR/CI/review

Владелец «да» на конкретный scope2.0.74 PATCH. `version_bump/branch_push/pr=true`,
`merge/deploy/artifact_publish=false`. `.env` сервера, рабочая БД, программа и paid
AC18 исключены. Canonical ready preparation2.0.74 и повтор PASS,49 hashes одинаковы;
frontend145/receipt66/Python116/lint/release/evidence checks PASS. Функциональные
source bytes1666f921 неизменны; backend956/HTTP108 применимы. Активно: release commit,
exact head push/Ready PR/mandatory CI, затем human review (ещё NOT_DONE). Source1666f921
и handoff19bc6ad0 сохранены; release metadata не объявляет продуктовый PATH PASS.
Вся история ниже сохраняется; старое ожидание номера R1 уже снято ответом владельца.

## R1 — 07.11: подготовка выпуска, ожидание утверждённого номера

Владелец «делаем» после локальной передачи19bc6ad0. Fresh origin/main44802660/2.0.73;
штатный `npm run ready:prepare` exit2: требуется approved PATCH2.0.74. Bump/build,
push/PR/CI/merge/deploy/публикация/БД/LLM не выполнялись. CHECK18 hashes/4 JUnit PASS.
Ждём конкретное решение версии и scope PR/CI/review; merge/deploy и AC18 исключены.
Новые R1 docs/evidence пока uncommitted поверх19bc6ad0, runtime не менялся.
Карточка и первичный release-preflight receipt — в PROVIDER-ROLES-01. Ниже локальный
implementation handoff; его тесты применимы к неизменённым исходным bytes.

07.11.2026. Владелец: контракт управляет моделью, `.env` — секретами/инфраструктурой.
Отдельная локальная `codex/provider-contract-env-roles`, база свежего main44802660/
2.0.73. Implementation1666f92114c3118305324309bc3e922643865c23; handoff — только docs.
Модель default gateway/settings view берётся из существующего контракта;
frozen explicit operation сохраняется. Runner/stand не копируют DEEPSEEK_MODEL,
preflight показывает source/version/checksum и только boolean legacy presence.
Ни серверный `.env`, ни опубликованные определения, snapshots, admission/repair
не менялись. Foreign root branch/untracked files сохранены.

Проверки: targeted52/backend956/HTTP108 PASS; scoped immutable diff и diff-check PASS.
Синтетические ownership units/HTTP не являются actual machine/PG/real-provider PATH.
Все release flags=false; CI/new machine/LLM NOT_RUN, этот diff NOT_DEPLOYED.
Следующий шаг — локальная приёмка и отдельный release допуск. AC18 только после
окончательного deploy/readback/preflight и нового прямого разрешения платного run.
PREP-DIAG-01 UNKNOWN отдельно. Карточка: docs/evc/tasks/provider-contract-env-roles.md;
evidence: docs/evc/evidence/provider-contract-env-roles. Старый2072 sidecar не использовать
для нового кандидата. Ниже — унаследованная история, не активное разрешение.

# История — PATH-PLAN-DIAGNOSTICS

## R1 — активная подготовка приложения2.0.65

Владелец: «Да, 2.0.65: PR/CI → review → main/test». Разрешены push/PR и PATCH2.0.65;
merge/deploy только после обязательного CI актуального head/base и человеческого
review. Публикация/активация программы и paid PATH запрещены этим этапом.
Ветка codex/path-pilot-start-admission; исходный handoff38dd551, schema sidecard8ae403.
Release preflight/проверки PASS; ветка отправлена, PR170 открыт через браузер.
Первый headb75d155: frontend/pytest/integration PASS, browser fast/runtime FAIL
на старых неподтверждённых LIMITED component-входах. Merge/deploy не выполнялись.
Tests-only исправление сохраняет downstream-покрытие явной synthetic upstream
plan-policy границей, не продуктовым допуском; real provider/full PATH исключены.
Отдельный настоящий assessment browser gate без подстановки: UI block/HTTP409,
prepared/calendar_deadline=null PASS. Guards+seed-order+start/stages57 Python PASS,
legacy PATH29 component PASS. Локальный runtime13PASS/2FAIL сохранён; после
исправления порядка seed (лимит до AS, не новая revision после AS) C1/C2 отдельно2PASS.
Api/схема/методология/admission/repair не менялись; это harness-only исправление.
Финальный backend862 PASS; HTTP108 PASS применим (его источники не менялись).
Ready preflight2.0.65 повторно PASS; owned-БД/контейнер удалены после evidence.
Новый полный CI выполняется после push исправленного кандидата.
Evidence: docs/evc/evidence/path-pilot-release-2065/README.md. Далее новый head/full CI
и человеческое review (пока NOT_DONE). Main2dc98c6/2.0.64 и test этим R1 не изменены;
свежий deployment readback ещё NOT_RUN. Старые статусы ниже — история.

## Финальный schema preflight05.11 — PASS, без изменений рабочей БД

После handoff38dd551 владелец разрешил продолжить ранее согласованную READ ONLY
сверку серверного Agent4K-Test/.env. EXACT_SCOPED_SCHEMA_MATCH:32 таблицы,
353 колонки/191 constraint/84 index/16 trigger; missing/changed/extra0.
Primary metadata/comparison/regression/cleanup:
docs/evc/evidence/path-pilot-schema-readback/README.md.1 позитив/11 mutations/4
invalid-record negatives PASS. Новый эталон получен штатным bootstrap в owned
локальной pytest-БД без seed/LLM; штатно удалён после сохранения metadata.
Рабочая БД только pg_catalog SELECT/SHOW в READ ONLY/rollback; бизнес-строк не читали.
Миграция для этого изменения не требуется. Runtime38dd551/tested199e7c3 прежний,
пакет38dd551 сохранён. Fresh remote main и server checkout2dc98c6/2.0.64.
CI NOT_RUN; публикации/активации/paid PATH/push/PR/merge/deploy не выполнялись.
Следующий шаг требует R1: release version и полномочия на PR/CI/main/test отдельно.
Ниже — история прежней передачи, где schema check ещё был отложен.

## PATH-PILOT-02 — локальная реализация и проверка завершены

Код679cc2f + исправление ревью199e7c351a2d985c0173f845574c4de5dc80775a.
Для199e7c3 backend835/HTTP108/integration217 PASS; адресные SQL18 PASS, browser98 PASS.
Frontend140/receipt46/persistence1/lint/build/dist PASS переиспользуются с679cc2f:
git diff подтверждает byte-identical frontend/Node consumers. Первичные логи/JUnit,
readbacks и cleanup: docs/evc/evidence/path-pilot-start-admission. Owned контейнер
33e6f86… штатно удалён после сохранения/проверки evidence, tmpfs test data удалены.
Собственная .venv-ссылка убрана, общий root .venv сохранён.
На ревью воспроизведён и исправлен DDL lock timeout в connect; старый10.5/M4 fixture
теперь сначала проверяет реальный отказ, затем явно подставляет upstream permission
только для M4 component starts. Полный gate проверяется отдельной SQL suite без подмены.
Сверка схемы серверной Agent4K-Test/.env разрешена только READ ONLY и по указанию
владельца отложена до финального pre-merge. Сейчас рабочая БД не читалась/не менялась.
Публикация/активация/paid PATH/push/PR/merge/deploy не выполняются; CI NOT_RUN,
main/test по последнему наблюдению2dc98c6/2.0.64. Старые снимки/QA/M0–M8 сохранены.
Отчёт: docs/evc/reports/path-pilot-start-admission.md. Реализация T1 передана локально;
следующий зависимый шаг R1/согласование выпуска и CI, затем публикация и отдельно
разрешённый платный PATH. Не считать автоматическим разрешением этих действий.
Ниже история реализации и промежуточных проверок.

## PATH-PILOT-02 — активная локальная реализация T1

Владелец: «принимаем идем дальше» после передачи T1/запроса реализации.
T1 принят, бесплатная локальная реализация разрешена. Отдельная ветка/worktree
codex/path-pilot-start-admission от2a9ef94f6d306a036dc123930b4d2dbefa7d1507;
диагностическая codex/path-plan-diagnostics сохранена. Реализованы draft snapshot
новой ProgramDefinition, exact plan binding и server start readiness, UI/admin/runner,
privacy projection; legacy first-start не обходит gate. Исторические Cycles/источники
не переписываются, M2 полный61/план39/вне22. Активно: проверки/ревью/локальная передача.
Новые SQL/HTTP6 и прежние SQL62 PASS на owned контейнере33e6f86… PostgreSQL16;
backend828/HTTP108/frontend140 промежуточные PASS, final exact-SHA ещё ожидает фиксации.
Реального LLM0, постоянная БД не трогалась, все release flags=false.
Новый CI NOT_RUN; main/test по последнему наблюдению2dc98c6/2.0.64.
Карточка: docs/evc/tasks/path-pilot-start-admission.md. PREP-DIAG-01 отдельно UNKNOWN.
Ниже история, не текущий блокер P/M или T1.

## Принятие проекта05.11.2026 — актуальный статус

После передачи exact8c900f9727bae75c5dd78aedc4201a2dbd0bffbe владелец ответил
«все подтверждаю» на раздельный вопрос P1–P3/M1–M4, включая принятие им
методологической части. P/M по v0.1 приняты; повторного вопроса нет.
Payload883c025cfa0ea43ad17922bc4818f05a0aaaa62bf02817690a3d07f171cfec06;
исходный draft/матрица/отчёт и прежний пакет не переписаны. Запись:
docs/evc/evidence/path-pilot-owner-decision-2026-11-05.json.
Полный M2=61, утверждённый план39/22 вне; маршрут02→03→04→07→05→01→06→08,
SPEC09 неавтоматический пул; исходные условия/ограничения приняты без новых норм.
T1 подготовлен для технического review, НЕ принят человеком; R1 не дан.
Карточка передачи: docs/evc/tasks/path-pilot-approved-design.md.
Runtime authorization=NONE; реализация gate, DB/LLM/publication/push/PR/merge/deploy
не выполняются. Code implementation1bc9d36, local main/origin-main2dc98c6/2.0.64;
новый CI NOT_RUN, test по последнему readback прежний. PREP-DIAG-01 UNKNOWN отдельно.
Следующий зависимый шаг — T1 и отдельное разрешение реализации, затем R1/прогон.
PENDING ниже относится к исторической подготовке проекта, не текущим решениям.

## Действующее поручение05.11.2026 — PATH-PILOT-01

Владелец возобновил ограниченную работу: девять существующих Cases, M2 остаётся61,
расширение каталога исключено. Старый выбор CAT-COVERAGE-01 заменён; карточка
SUPERSEDED_NOT_STARTED, исходные uncommitted edits vs de3b831 сохранены resume patches.
Это решения о направлении, НЕ методологический допуск конкретного плана.
Найдены ARCH-A05/PILOT-120 (120 минут/72 часа) и ARCH30-ADD01; проверена
преемственность авторских Case/AS и target pairs0.3→0.5, hashes published release.
Подготовлен DRAFT_FOR_REVIEW docs/evc/reports/path-pilot-admission-proposal.md:
восемь позиций-кандидатов, все61 Indicator/55 условий,39 предлагаемых целей/22 вне
каталога. Approvals=PENDING/runtime_authorization=NONE, любые LIMITED не разрешены.
Подготовка проекта завершена: offline replay источников/матрицы и10 negative
mutations PASS;21 primary evidence file и оба uncompressed patch hashes сохранены.
Пакет включает MANIFEST/verifier и Git diff/bundle exact handoff SHA. Следующий
зависимый шаг — рассмотрение конкретного проекта, а не автоматический старт.
Main2dc98c6/2.0.64,
implementation1bc9d36 прежние; DB/LLM/publication/push/merge/deploy не выполняются.
PREP-DIAG-01 UNKNOWN отдельно. Ниже история, не действующее направление расширения.

## Решение владельца 05.11.2026

«Сохранить полный M2; отдельно доработать покрытие каталога». Вопрос направления
закрыт; сокращение целей и разрешение LIMITED не согласованы. Текущая бесплатная
доработка диагностики завершена. Следующая постановка docs/evc/tasks/catalog-coverage-01.md
сохранена как DRAFT_NEXT_TASK_NOT_STARTED; не исполнялась, LLM/публикаций нет.
Прежний BLOCKED_DECISION ниже — история до ответа; текущий PATH ждёт отдельного
задания по каталогу, а не уменьшения требований. Проверенный collector implementation
1bc9d36, новый итоговый SHA — docs/evidence commits этой ветки. Main/test/CI прежние.

## Checkpoint 05.11.2026 — бесплатное продолжение

Финал технической диагностики: implementation1bc9d36834262ee9ad4591227d5ec876fea8e648,
backend773/HTTP108/targeted Python48/Node38 и actual PostgreSQL43 PASS.
Run43d5ca0…: provider disabled/LLM0, revision2 export сохранён до exact owned cleanup,
тот же файл после удаления DB/state, без FORCE. Primary evidence/отчёт:
docs/evc/reports/path-plan-diagnostics.md. Все новые runtime changes отсутствуют.
Новая база усиленного collector — эта ветка, не автоматически main. Зависимое
исправление старта BLOCKED_DECISION; вопрос о полном M2 либо точном сокращённом
пилотном составе передан владельцу. READY не ослаблен, новый paid PATH не разрешён.
Main/test2dc98c6 / 2.0.64, active/public ready после cleanup; CI новой ветки NOT_RUN,
PR/push/merge/deploy/version/artifact publication=false. Ниже история checkpoint.

Отдельная `codex/path-plan-diagnostics` от b5b7ba3; runtime/main2dc98c6 / 2.0.64.
Tests-only plan export: revision/hash readback и отдельная allowlisted диагностика
targets/gaps/route/catalog/reasons, без active profile/ответов/prompts/секретов.
Изменения ещё uncommitted. Новые unit7 before FAIL → after PASS; harness Python45,
Node38, backend770 PASS/324 deselected. Actual PostgreSQL export/cleanup regression,
HTTP и финальное review ещё NOT_RUN. Локально нет postgres server, Docker socket
недоступен; можно использовать существующий owned remote test stand без LLM.
Задача: docs/evc/tasks/path-plan-diagnostics.md. Следующий шаг: завершить бесплатную
SQL/persistence/cleanup проверку и отчёт. Новых LLM calls=0, все release flags false,
CI NOT_RUN/PR нет/main и deployed test не изменены. READY gate не ослаблялся.
Зависимое изменение старта BLOCKED_DECISION: M7 требует допустимый начальный маршрут
и предварительное обоснование сокращённого состава; для этого LIMITED pilot плана
такое решение не найдено. Не выбирать политику по одному только поведению кода.
Ниже сохранена история завершённого отрицательного paid run.

# Исторический STATE — PATH-START-2DC

## Итог 05.11.2026

Один разрешённый paid run выполнен на clean exact2dc98c6 / 2.0.64:
run96abd1c7e28e4316bcceb069520273e6, operation1d994d19-9ada-4dcb-92b9-4f4e41a096e0.
Generation1/tester5/challenger4, admission PASS, AS9aedb9b7… сохранена; repair не
понадобился, его реальное исполнение не проверено. 10 операций / 747550 tokens.
Итог PATH FAIL_PLAN_NOT_READY: LIMITED вместо READY в assertion runner до start.
Start/presentation NOT_RUN, оценочных ответов0. Фактический отказ продукта на start
не доказан. Source coverage61→39/минимум22 gaps, полный frozen plan не экспортирован.
Отчёт/остаток PATH-PLAN-01: docs/evc/reports/path-start-2dc98c6-run.md.
14 primary files + lifecycle audit + offline VERIFY PASS сохранены, owned cleanup
PASS после terminal fsync/readback. Второго прогона нет. Следующий отдельный шаг:
бесплатная сверка контракта READY/LIMITED/NO_ROUTE/API/UI/validator и safe plan export,
без нового смысла/смены target set/admission/prompts. PREP-DIAG-01 UNKNOWN.
Main/test2dc98c6 / 2.0.64 неизменны, active/readiness200; отчётная ветка local-only,
новый CI NOT_RUN/PR нет, все release flags false. История допуска ниже.

## Один согласованный real-provider прогон — 04.11.2026

Владелец: «Да, один контролируемый прогон». База exact main/test
2dc98c6b5b2637c6c505a90686e82f5e4274e763 / 2.0.64. Новый clean server checkout,
новая owned-БД, exact published-pilot, штатные generation/tester/challenger/repair;
при допуске explicit first start/AS/0 answers, при отказе evidence/stop без rerun.
План: docs/evc/tasks/path-start-2dc98c6-run.md. Активно: запуск существующего runner.
Preflight8/8 READY, до запуска LLM0. Source/prompts/admission/repair/перманентная
БД неизменны. branch_push/pr/merge/deploy/version_bump/artifact_publish=false.
Локальная ветка codex/path-start-2dc98c6-run — только план/отчёт/evidence;
исполняемый code SHA2dc98c6 не меняется. PREP-DIAG-01 UNKNOWN. Ниже история выпуска.

# Исторический STATE — PM03-REPAIR-CONTRACT

## Активный выпуск 04.11.2026 — 2.0.64

- Владелец подтвердил оба PATCH/merge/test-deploy после CI: 2.0.63 (#168), затем
  2.0.64 (#169). branch_push/pr/merge/deploy/version_bump=true; artifact_publish=false.
- #168 merged: main 2ba7c02 / 2.0.63; fast CI41903653105 и full41903653030 PASS.
  Исходный fast browser FAIL41902176961 локализован и исправлен (ST-R1 anchor),
  auth/admin browser98/frontend139 PASS. Исторические записи ниже не текущий статус.
- PM03-only четыре коммита перенесены на actual main2ba7c02 без конфликтов;
  head до выпуска86cbff2, source/tests/evidence идентичны3152c5e. Backup-ветка
  codex/pm03-before-release-3152c5e сохранена. Активно: повтор backend/HTTP,
  preflight2.0.64, PR169→main/Ready, полный CI → merge → deploy/readback.
- Повтор на actual base: backend763/HTTP108 PASS, frontend139/lint/diff PASS;
  canonical preflight2.0.64 PASS. Предыдущий test-deploy41904412114 PASS:
  сервер2ba7c02/2.0.63, service active/readiness200, public main.js hash совпал.
  2.0.64 ещё не merged/deployed; следующий шаг — обновить PR169 и обязательный CI.
- Никаких новых LLM-вызовов/артефактов/потерь данных. PATH BLOCKED_PM03,
  PREP-DIAG-01 UNKNOWN; реальное качество генерации техническим fix не доказано.

## Штатная передача 04.11.2026

- Владелец явно разрешил передать repair тот же frozen generation contract и
  добавить регрессии. Prompts/admission/лимит repair/платный LLM неизменны.
- База `11b2a94e164b97b95a0ef8f9a806ab2becf2b1a9` из draft PR #168;
  отдельная локальная ветка `codex/pm03-repair-contract`. Исходная ветка/PR не меняются.
- Задача: [PM03-REPAIR-CONTRACT](docs/evc/tasks/pm03-repair-contract.md).
  Implementation `d97625d7d6b1dba214890d8165791c3e2a9850b6`: две строки сборки.
  Before: новые проверки 5 FAIL/1 PASS; after service/snapshot 23 PASS, backend
  763 PASS/323 deselected, HTTP108 PASS/12 deselected. Self-review/diff/links PASS.
  Primary logs/identity: `docs/evc/evidence/pm03-repair-contract-2026-11-04/`.
  Последующий docs/evidence commit не меняет проверенный Api/tests.
- По продолжению владельца «идем дальше» после локальной сдачи 04fcfdc:
  branch_push/pr=true для отдельного draft PR поверх `codex/path-start-01` / #168.
  Merge/deploy/version bump/artifact publication=false; реальный LLM не запускается.
  Включён только обычный следующий шаг передачи по CONTRIBUTING.
- PATH BLOCKED_PM03, пять содержательных FAIL не объясняются этим расхождением
  без доказательства; PREP-DIAG-01 UNKNOWN. История ниже относится к передаче PATH.
- Новых LLM calls/DB lifecycle runs = 0. Нормы/артефакты/queue/admission/лимит
  repair неизменны. Main/test не обновлялись, PR #168 не изменён.
- Передача выполнена: ветка опубликована, отдельный [draft PR #169](https://github.com/VadikB/4K_MBTI/pull/169)
  с base `codex/path-start-01` / #168 создан. В diff только 9 PM03 файлов, runtime
  две строки. Fast CI проверяется на окончательном head PR и фиксируется итоговым
  комментарием; эта документальная запись Api/tests не меняет. Далее человеческое review,
  отдельное решение выпуска либо обоснованного real-provider эксперимента. Не заявлять качество
  AS или полный PATH PASS по синтетическим unit fixtures. Новая база с fix —
  `codex/pm03-repair-contract` (d97625d + docs/evidence commit), не main/PR #168.
- Перед push remote main7221671, PATH11b2a94 подтверждены read-only. После squash
  #168 перед отдельным выпуском PM03 перенести только PM03 changes на фактический
  main и повторить проверки; не ограничиваться автоматическим retarget PR.

# Исторический STATE — PATH-START-01

## Активный выпуск 04.11.2026

Владелец подтвердил последовательные PATCH: PR #168 → 2.0.63, затем PM03-only
PR #169 → 2.0.64 на фактическом новом main. `branch_push/pr/merge/deploy/
version_bump=true`, `artifact_publish=false`; deploy только test и после CI.
База main/test перед началом — 7221671 / 2.0.62, readiness 200; PATH head 11b2a94.
Активно: canonical preflight 2.0.63 → commit/push/Ready → обязательный полный CI
→ squash merge → deploy-test/readback. Затем обновление базы PM03, его отдельные
preflight/CI/merge/deploy. Старые false/NOT_RUN ниже — история до согласования.
Первый Ready head 32c0b28: fast frontend/pytest PASS; full CI 41902176961 FAIL
из-за четырёх R06 local-status browser регрессий ST-R1; integration и runtime4 PASS.
Слияния нет. Исправляется только собственная регрессия anchor/loading;
before новая+существующие регрессии 5 FAIL/4 PASS, без БД/LLM. После fix весь
auth/admin browser98 PASS, frontend139/lint/preflight/diff PASS. Перед merge
требуется новый успешный обязательный CI; source Api/DB не менялся.
Новых LLM-вызовов, нормативной публикации или изменений постоянной БД нет.
Полный PATH остаётся BLOCKED_PM03; пять content FAIL и PREP-DIAG-01 UNKNOWN
не объявляются устранёнными техническим исправлением входа repair.

## Текущий checkpoint 04.11.2026 — PATH 1.3

Итог текущей передачи: **BLOCKED_PM03**, не PATH PASS. Владелец выбрал:
«Передать исправления PATH с точным блокером; доработку генерации согласовать
отдельным заданием». Последующие пункты ниже — история checkpoint, не новый план
платного повторения.

- База следующего согласованного задания: `codex/path-start-01`, implementation
  `136b8587346c2728014570f755fa98321a223b25` плюс документальные/evidence-коммиты
  передачи. Точный final SHA — head PR и MANIFEST пакета. Target runner/seed и fixes
  находятся в этой ветке; main автоматически их не получил.
- Backend 757 PASS; HTTP 108 PASS; frontend 139 PASS; Node 38 PASS; targeted Python
  52 PASS. Full real PostgreSQL на clean 2c813f2: 209 PASS; новый collector + exact
  lineage на 136b858: 4 PASS. Api/web между этими SHA побайтово неизменны.
- Export regression и новый published-pilot minimal bootstrap на 136b858 PASS,
  LLM=0, terminal fsync/readback и owned cleanup PASS. Две промежуточные ошибки
  task-wrapper защит окружения сохранены; конечный repeat — 4 PASS без ослаблений.
- Actual entry/dist browser 15 PASS с mocked HTTP, viewports 1440/320/390/768;
  это не full final PATH. Evidence/команды/границы — в единой AC-матрице задачи.
- PM-03 blocker: run aa2cbb221fdd458a8bb75e9a0faeb8b2 на a8d8fcf, final repair
  candidate FAIL по K4.I13/I14/I16/I17 и critical_prohibition:02. AS нет, start null,
  answers 0. Предметные prompts/admission/repair не изменены. PREP-DIAG-01 UNKNOWN.
- Main и permanent test остаются `7221671fbd9b16192a86b04b6eec36773f2dbf99` /
  2.0.62; нового merge/deploy/version bump нет. PR передаётся draft, CI отдельно;
  full-verification/Ready и deployed PATH acceptance NOT_RUN до допуска выпуска.
- Следующий шаг только после отдельного согласования: исследование качества PM-03
  по [блокеру](docs/evc/reports/path-start-01-pm03-blocker.md), затем обоснованный
  полный PATH repeat. Исправления не назначаются причиной исторического INCOMPLETE.

### История промежуточных checkpoint PATH

- Основание: команда владельца «делаем» и задание PATH-START-01 редакции 1.3,
  SHA-256 29ada88402576a5cb36a89df12039f1a45bcfc58c41385a733ffef3c7b933749.
- Новая ветка `codex/path-start-01`, base/fetched main
  `7221671fbd9b16192a86b04b6eec36773f2dbf99`, 2.0.62. Root untracked документы
  не трогаются; ветка настройки не восстанавливается.
- Выпуск инструмента PR #167 / CI / deploy/readback PASS подтверждён предыдущим
  результатом; profile/runner уже в main/test. Handoff обновлён адресно, история
  приёмки/2f0a5a0 сохранена. Это не PATH PASS.
- План/AC01…18: `docs/evc/tasks/path-start-01.md`. Read-only test readback подтвердил
  specialist_pilot@1.1, program 1 / config 11 / catalog 2, исходные 9 Cases и 27 QA.
  Receipt: `tests/browser/fixtures/path-start-release.json`; permanent target
  agent4k_test через 55432, internal 5432; runtime SHA 7221671. Новая публикация не нужна.
- Existing runner расширен explicit `--program-source published-pilot`; новый seed
  сверяет исходные QA/checksum, не подменяет human review. Product Api/web неизменны.
  Локально: backend 743 PASS (после исправления пути новой fixture), HTTP 106 PASS,
  Node receipt 27 PASS, frontend 131 PASS, lint/build/diff PASS. Это не browser PASS.
- Bootstrap 1efe5c7 PASS (LLM=0/cleanup PASS). Исходный UI run eb3c762 подтвердил
  PG-R2: GET 503 после подтверждения → ложное «анкета не подтверждена» в назначении.
  Первичные safe receipts/скриншот сохранены в `docs/evc/evidence/path-start-01/initial-eb3c762/`.
- Исправлен PG-R2 (UI projection/read generations); frontend 139 PASS, lint/build/diff
  PASS. Run a8d8fcf прошёл PS-02/retry и дошёл до настоящей подготовки.
- Новый run aa2cbb221fdd458a8bb75e9a0faeb8b2 / op 687295f9-7635-4fa6-b083-4db724749e92:
  конечный FAIL после штатного repair, 20 unique provider operations / 1 505 441 tokens.
  Пять содержательных blocking checks, protocol errors/incomplete пусты. AS нет,
  Cycle/Session prepared, started_at=null, ответов 0. Terminal receipt сохранён,
  owned cleanup PASS. Evidence `docs/evc/evidence/path-start-01/preparation-a8d8fcf/`.
- ST-R1/ST-R4: исходно browser 3 FAIL, адресные исправления actual dist → 3 PASS.
  PG-R1: исходно 5 unit FAIL; точная причина/сообщение и запрет чужого legacy fallback
  исправлены → адресно 19 PASS; backend 752 PASS, HTTP 106 PASS, frontend 139 PASS.
- Активно: PostgreSQL initial ST-R3 с двумя назначениями одной конфигурации и
  более поздним чужим job выполнен: 3 FAIL на 9f9b7b8. Исправлена exact lineage/
  product job projection, flat ambiguous metadata → unknown, без новой схемы.
  Проекция start также больше не считает READY plan без admitted AS готовностью.
  Unit before FAIL → after 8 PASS; backend 755 PASS, HTTP 106 PASS.
- Следующий шаг: real PostgreSQL repeat/full integration, viewport browser и
  передача фактического остатка. Владелец получил вопрос о границе дальнейшей PM-03
  доработки; независимые проверки продолжаются. Случайный LLM rerun не запускается.
- Повтор ST-R3 real PG: 3 PASS. Full integration: 205 PASS / 4 environment FAIL
  (pytest отсутствовал в child interpreter). Исправлено только test environment:
  частная копия runtime/pytest в ignored worktree venv, не в venv сервиса.
- UI entry: 15 PASS включая R10/PG-R1/viewport4; warning на 320 визуально исправлен
  scoped CSS, до/после сохранены. Новые HTTP 2 PASS; 15/15 stored artifact checksum
  readbacks match. Активно: финальная бесплатная EVC проверка в исправленном test env.
- Дальше: точный approved release в owned-БД → исходный run/первый разрыв →
  адресные PS-01…05/регрессии → полный повтор/evidence. PREP-DIAG-01 UNKNOWN,
  DB-PERSIST-01 не переоткрывается. Cleanup guards и terminal export сохраняются.
- branch_push/pr=true после локального минимума; merge/deploy/version_bump=false;
  artifact_publish=false для PATH. Схема/нормы/admission/repair не ослабляются.

# Исторический STATE — настройка синтетического контура

## Checkpoint 04.11.2026

- Новый активный шаг после технической приёмки: владелец разрешил merge в main
  и обновление test; отдельно подтвердил PATCH 2.0.62. Флаги branch_push/pr/merge/
  deploy/version_bump=true, artifact_publish=false. Исторические NOT_RUN/false
  ниже относятся к приёмке до этого разрешения.
- Свежий origin/main — 053d1a58 / 2.0.61; ready preflight 2.0.62 PASS.
  Дальше PR через авторизованный браузер, обязательный CI без bypass, squash merge,
  deploy-test и readback. До этого main/test не считаются обновлёнными.
- Принятый ZIP 2f0a5a0 не меняется. LLM/PATH/публикация программы не запускаются;
  PREP-DIAG-01 UNKNOWN и защита постоянной БД остаются без изменений.

- Текущая задача `docs/evc/tasks/assessment-first-case-contour.md` технически
  **ACCEPTED / завершена владельцем**: независимая проверка пакета 2f0a5a018473,
  VERIFY.py PASS, Python 49 PASS, Node 27 PASS; оба дефекта harness закрыты.
- Принятый код и обязательная база следующего задания:
  `2f0a5a018473679cd9ff57605c83f08640f95b0b`, `codex/assessment-first-case`.
  Профиль/runner находятся здесь, а НЕ автоматически в текущем main. Docs-коммит
  закрытия следует после этого SHA и не меняет инструмент/принятый ZIP.
- Передача: `docs/evc/assessment-first-case-handoff.md`; принятый пакет и bundle
  в Downloads `4K_Synthetic_Contour_2f0a5a018473*` остаются неизменными.
- Статусы раздельны: ветка — локальная, технически принята; CI — NOT_RUN, PR нет;
  main — `053d1a58b46b5cfa7784d3d9ba6fd4785efed769`, без merge этой ветки;
  развёртывание — не изменялось, последняя read-only проверка 053d1a58 / 2.0.61.
- PREP-DIAG-01 остаётся продуктовым остатком с root_cause=UNKNOWN, без доказанной
  связи с ошибками harness. PATH-START-01 и публикация программы — отдельные задания.
  Восстановление БД решено отдельно; защита постоянной БД от cleanup сохраняется.
  Новая платная генерация для закрытия не нужна и не выполняется.
- Следующий минимальный шаг: владелец задаёт отдельную работу; её исполнитель
  проверяет базу 2f0a5a0 и использует готовый профиль без повторной настройки.
  Интеграция в main/release не включается приёмкой технического инструмента.

## История настройки до приёмки (записи ниже не являются текущими ожиданиями)

- Завершающая доработка после независимо проверенного cf6175e: устранены ложный
  PASS summarize_runs и отклонение допустимого PASS_WITH_WARNINGS. Общий validator
  browser/summary сохраняет stages/final candidate/repair/checksum/start/presentation
  проверки; добавлены completion/hash, фактический process exit и fail-closed summary.
- Текущая область не включает восстановление БД или его расследование. Cleanup
  guards постоянной БД, Api/, методология/admission/repair не менялись. PREP-DIAG-01
  остаётся UNKNOWN; причинной связи с ошибками harness не установлено. PATH не начат.
- На clean `cccf24ae223eb7a0b92235d27538cf4f85340300`: Python targeted 49 PASS,
  backend 734 PASS / 318 deselected, Node 27 PASS, frontend 131 PASS, lint/build/
  syntax/discovery/diff PASS. Output и before/after двух дефектов сохранены в
  `docs/evc/evidence/assessment-contour-2026-11-04/harness-regression/verification.json`.
  Бесплатные регрессии используют явную synthetic success fixture, не LLM PASS.
- Новая передача включает diff после cf6175e и 4bab723, manifest, Git bundle и
  самостоятельный VERIFY.py с проверкой source/evidence/runner hashes. Финальный SHA
  задан MANIFEST/HANDOFF. Main и read-only deployment — 053d1a58 / 2.0.61;
  CI NOT_RUN, push/PR/merge/deploy не выполнялись. Следующий шаг — приёмка владельцем.

- Активная задача: `docs/evc/tasks/assessment-first-case-contour.md`;
  ветка `codex/assessment-first-case`, base/main `053d1a58b46b5cfa7784d3d9ba6fd4785efed769`.
- Область — настройка runner/fixtures/профиля; PATH-START-01 не передан в исполнение.
- Минимальный seed и lifecycle новой owned-БД проверены без LLM, cleanup PASS.
  Причина старого hash: изменены два status-поля; package hash использует import envelope.
- Реализация: a4a2157; исправление канонизации/учёта: 4bab723. Финальная диагностика
  на чистом 4bab723 остановлена штатным `M5_FUNCTIONAL_AS_NOT_ADMITTED:INCOMPLETE`.
  Generation + 5 tester + 4 challenger, 10 operations/11 completed HTTP requests;
  AS/start отсутствуют, ответов 0; cleanup PASS. PREP-DIAG-01 зарегистрирован.
- Backend 703 PASS, HTTP 106 PASS, stand/evidence 19 PASS; бесплатная legacy PATH29
  browser regression PASS (27.2s). Новые платные повторы ради PASS не выполняются.
- Evidence и соответствие всем пунктам первоначального запроса:
  `docs/evc/tasks/assessment-first-case-contour.md`,
  `docs/evc/evidence/assessment-contour-2026-11-04/`.
- Следующий шаг: приёмка постоянной настройки владельцем; продуктовый отказ и PATH —
  последующий пакет. Последние изменения — только полнота failure export и отчёт.
- Завершение передачи: clean `9e659bd` прошёл бесплатную DB-регрессию collector →
  check IDs/status/reasons/candidate refs → fsync/readback → owned DROP → чтение
  того же receipt. LLM_CALLS=0, hash `163083b768dbdcdf2599934bfc4784909244c59d099c7f569a475ad8aed6160a`.
  Backend 704 PASS; Node persistence test PASS. PREP-DIAG-01 остаётся UNKNOWN по
  конкретному check/первопричине; синтетическая регрессия его не реконструирует.
- Передача независимо от worktree: `scripts/package_assessment_contour.py` создаёт
  ZIP из committed HEAD: профиль/runner, первичные JSON, diff после 4bab723,
  Git bundle, SHA-256 manifest и автономный VERIFY.py; копия передаётся в Downloads.
- Merge/deploy/version_bump/artifact_publish=false. Продуктовые исправления отложены.

# Исторический STATE — ARCH30

## Текущий checkpoint ARCH30, 30.10.2026

- Worktree: `.codex/worktrees/arch30/4K`, ветка `codex/arch30`, base
  `e08c6f51acaf5a59b08b73cc98f05e9d03be0bd4`.
- Решения владельца по ProgramDefinition, полному purge и переносу зафиксированы
  в `docs/adr/003-arch30-program-and-deletion-lifecycle.md`.
- Реализованы ранее независимые ARCH30-02/03/05/06/07 и минимальный
  ProgramDefinition: immutable published/retired, история подключения, точные
  config/catalog/role refs, API/UI суперадминистратора, release-команда.
- Текущие проверки: стандартный backend 755 PASS / 186 deselected,
  frontend 102 PASS, объединённый ARCH30 DB 11 PASS; финальная пересборка,
  py_compile и diff PASS.
- Полный browser discovery: 71 PASS; 16 owned-backend сценариев NOT_RUN, потому
  что для destructive/real-stand контура явно не задан `STAND_ADMIN_URL`.
  Продуктовых browser FAIL в этом запуске нет.
- Dependency preview и изолированное доказательство purge организации/отдельного
  detached account завершены. External ledger + DB receipts + fail-closed startup
  + replay и product execution endpoints реализованы; production fail-closed
  ждёт provisioned эксплуатационный путь вне общего PostgreSQL backup.
- Preview помечает текущий и заданные конфигурацией аккаунты как сохраняемые;
  purge организации останавливается до изменения конфигурации, если такой
  аккаунт иначе пришлось бы удалить. Detached-account UI доступен и при нуле
  организаций; блокирующая причина показывается до ввода необратимого
  подтверждения.
- Исполнение purge строит план на своём DB-соединении, сверяет fingerprint и
  только после успешной сверки синхронно сохраняет внешний intent перед первым
  удалением. Устаревший preview не оставляет ложный intent для replay.
- После исправления execution endpoint повторён стандартный backend без
  integration/e2e/llm: 671 PASS / 273 deselected; предупреждение только
  Starlette deprecation.
- Финальный HTTP/e2e: 86 PASS / 858 deselected; JS lint `--quiet` PASS.
- `branch_push=true`, `pr=true` (`#131`), `version_bump=true` (`2.0.39`),
  `merge=false`, `deploy=false`, `artifact_publish=false`; реальное удаление не
  выполнялось.
- Локальная реализация и применимая матрица завершены. Следующий внешний gate:
  человеческий review и, только после разрешения владельца, commit/PR и exact-head CI.

## Историческое состояние UX-PATH29

## Текущий checkpoint после возобновления

- PR #124, опубликованный head `49e6693a903c06bcdb65d51ce936ecdabc41d972`,
  один кандидат 2.0.35. Владелец принял review этого head; запись в PR
  [6498103561](https://github.com/VadikB/4K_MBTI/pull/124#issuecomment-6498103561).
- Полный возобновлённый integration: **170 PASS / 2 explicit llm SKIP**, exit 0,
  917.48s. Unit 646 / HTTP 81 PASS относятся к тому же неизменённому backend.
- Полный browser: **80 PASS / 1 FAIL / 3 NOT_RUN**, exit 1, 12.3m. S10.4:
  PATCH Telegram вернул 200, повторный profile-summary очистил статус успеха.
  Доказана гонка старого helper: при задержке lazy bundle 350ms он открывает
  профиль трижды. Регрессия до исправления FAIL (3 GET вместо 1).
- Текущий адресный шаг меняет только browser helper/регрессию и отчёт: один клик,
  ожидание экрана без повторной команды; ни product profile, ни dist не меняются.
  Адресный повтор: **3 PASS / 1.5m**, exit 0; новый полный browser запущен.
  CI `40881550481` на 49e6693 — frontend/pytest PASS (pytest 12m39s), но
  локальный helper FAIL требует отдельной регрессии и нового head. Следующий head требует
  нового человеческого review и обязательного CI, даже если CI 49e6693 зелёный.
- Merge/deploy НЕ выполнены. Разрешение на squash merge/штатный deploy только test
  действует после gates; real-provider smoke **NOT_RUN**, каталог отдельно.
  Исторические checkpoints ниже не отменяют этот статус.

Возобновлено 29.10.2026 по следующей прямой команде владельца «продолжаем».
Старые тестовые процессы завершены; полные прогоны запускаются заново, не с места
прерывания. Сохранённые результаты остановки: integration exit 2 / 84 PASS до
KeyboardInterrupt; browser exit 130 / 73 PASS, 1 interrupted, 10 NOT_RUN.
Это не полные PASS. Новые логи: `/private/tmp/path29-resumed-integration.log`,
`/private/tmp/path29-resumed-browser.log`. Ниже — историческая запись паузы.

## Пауза по команде владельца 29.10.2026

Владелец: «останови тестирование, я закрываю крышку. возобновим по моей команде».
Локальные полные integration/browser прогоны прерваны; их частичные результаты
не являются PASS. Не возобновлять проверки, push, merge, deploy или LLM без новой
команды владельца. Все исходники и логи сохранены, destructive cleanup не нужен.

Исторический checkpoint паузы: worktree `/Users/vadim_bogachev/.codex/worktrees/ux-adm28-add01-v2/4K`,
ветка `codex/ux-path29-participant`; remote/PR #124 head `f0bac11`, кандидат 2.0.35.
CI run 40872272091 завершён FAIL (83 browser PASS / 1 FAIL); merge/deploy не было.
Uncommitted: 4 строки в `Api/m7_clarification.py`, конкурентная регрессия в
`tests/integration/test_m6_evidence_db.py`, ожидание POST/start + 6s fault injection
в `tests/browser/runtime.spec.mjs`, STATE/задача/verification report.

Доказано до паузы: новая regression до исправления FAIL/UniqueViolation, после
sequential/concurrent 2 PASS; unit 646 PASS; HTTP 81 PASS; delayed-start S10-A
3 PASS / 4.3m. После возобновления проверить фактическое состояние ресурсов и
повторить прерванные полные наборы, не переиспользовать их как завершённые.
Логи: `/private/tmp/path29-ci-fix-integration.log`, `/private/tmp/path29-ci-fix-browser.log`.
Затем отчёт/changed-paths, рабочий commit и push в тот же PR, новое review точного
head и обязательный CI. Разрешение test merge/deploy действует только после gates.
Real-provider smoke оставлен NOT_RUN по отдельному решению владельца; каталог
согласовать отдельно. Новых LLM-вызовов/публикаций не было.

## Состояние до паузы

- Base: свежий `origin/main` `a86775ff011a51831f9f86596be3dd776de79d11`, 2.0.34.
- Ветка `codex/ux-path29-participant`, изолированный worktree; пользовательская
  основная копия и её untracked не затронуты. Все четыре задания — один PR.
- Владелец 29.10 подтвердил один PATCH-кандидат 2.0.35. Bump выполнен один раз.
- С разрешения владельца read-only journal/БД test подтвердили шесть отказов
  28.10 22:40–22:46 МСК: `M4_PROFILE_NOT_READY`, нет выбранной роли/M4;
  confirmation/consent сохранены. Provider не вызывался на этом пути отказа.
  [Безопасное доказательство](docs/evc/tasks/artifacts/ux-path29/incident-2026-10-28.md).
- TASK01 локально: единый trusted origin, public-only deployment config без
  чтения/перезаписи secret dotenv, URL builders и rollback/smoke origin.
- TASK02–04 реализованы локально: явные scoped config/role refs, восстановление
  ответов/consent, canonical M4 без global/default; W01 chat; независимая durable
  подготовка и явный старт того же prepared Cycle. Frozen history не переписывается.
- Backend кандидата `89f4f26` (после него не менялся): 646 PASS, HTTP 81 PASS,
  integration 169 PASS / 2 explicit llm SKIP. Frontend 85 PASS, lint/build PASS.
  owned browser positive path 1 PASS (все 6 viewport/short/zoom200, две вкладки,
  failed PUT/reload, один UUID/M4/Cycle, нет раннего времени, первая AS в чате).
  Ранние два fixture FAIL исправлены и закрыты полным повтором 169 PASS.
  S10-A до saved Report/PDF PASS после исправления lazy-init первого сообщения.
  Возврат с dashboard исправлен через journey, начальная загрузка блокирует старые
  действия. Expanded U02 PASS / 48.1s: все reload точки и новая auth-сессия.
  Полный browser 84 PASS / 13.6m до последней review-mode правки.
  Следующий прогон прерван clamshell sleep 13:53:03–15:00:39 МСК;
  без правок повтор E01 3 PASS и полный auth 68 PASS / 1.0m.
  Последний сквозной review-mode PATH29 — 1 PASS / 51.9s: тот же M4/Cycle,
  started=1 после возврата; новый frontend повтор 85 PASS, lint PASS.
  Новый CI/deploy NOT_RUN.
- Единый [PR #124](https://github.com/VadikB/4K_MBTI/pull/124), head f0bac11.
  Владелец принял review этого head и разрешил squash merge/штатный test deploy
  только после зелёного CI. CI run 40872272091: frontend PASS; backend unit/HTTP/
  integration PASS; browser 83 PASS / 1 FAIL (S10-A, duplicate clarification Turn).
- Активный шаг: адресное устранение CI-гонки в M7.present (pre-lock read →
  повторное чтение delivery под Cycle → AS lock). Конкурентная регрессия:
  до исправления UniqueViolation FAIL, после sequential/concurrent 2 PASS.
  Отдельно доказан 5s timeout browser-helper на реальном start; helper теперь ждёт
  POST/start ack, synthetic задержка ответа 6s остаётся регрессией.
  Полные unit 646 PASS / HTTP 81 PASS; S10-A с delayed start — 3 PASS / 4.3m.
  Полные integration/browser были прерваны по команде владельца и после «продолжаем»
  запущены заново. В рабочем checkpoint они RUNNING; окончательные результаты и CI
  точного head фиксируются в PR #124, локальный частичный успех не равен допуску.
  Тот же PR/2.0.35;
  новое review окончательного head потребуется, f0bac11 approval не переносится.
- Read-only test preflight: единственный каталог e102-controlled/1.0 — technical
  synthetic fixture, scoped, 2 cases; configs 1/2 без catalog. Владелец решил
  продолжить deploy после gates, smoke оставить NOT_RUN, каталог согласовать отдельно.
  Новых LLM-вызовов/публикации артефактов нет; P0 генерации не объявлен закрытым.
  [Общий план и откат](docs/evc/tasks/ux-path29-participant.md).
- [Подробные команды, traceability, U01–U07 и ограничения](docs/evc/tasks/artifacts/ux-path29/verification.md).
- Исходный backend в `89f4f26`, UI/test/report в `f0bac11`; следующий рабочий
  checkpoint фиксирует узкое runtime-исправление M7 и регрессии.
  Передача — единый PR; его URL и окончательный head фиксируются в PR/сообщении.
  Новые review/CI gates обязательны; прежние PR122/123 reviews не применяются.
  Локальная готовность к review не равна приёмке или допуску deploy.

## Предыдущий результат — TEST-DEPLOY-28

- Base: `84467d12814196b3196e72f841d462de1a7f8223`, свежий origin/main, 2.0.33.
- Ветка: `codex/test-deploy-current-checkout`; отдельный инфраструктурный PR
  и один PATCH 2.0.34 явно разрешены владельцем 28.10.2026 после merge #122.
- Реализованы bootstrap по CI SHA в фактическом test checkout,
  отказы dirty/behind/divergent и rollback; кандидат 2.0.34 собран.
- Read-only inventory: User=vadim_bogachev, WorkingDirectory=
  `/home/vadim_bogachev/projects/Agent4K-Test`, чистый HEAD 0b44c26;
  прежние /home/user1 test-пути отсутствуют. HOST исправлен с разрешения;
  CI теперь проходит host key gate, но получает Permission denied (publickey).
- PASS: 615 backend unit, 25 адресных deploy/retention/release,
  lint/82 frontend/build/release consistency, shell/YAML/diff.
  Следующий шаг: PR и обязательный CI; CI user/key и новое человеческое review
  остаются внешними gates. Приватные ключи не читаются и не переносятся.
- План, границы, откат: [карточка](docs/evc/tasks/test-deploy-current-checkout.md).

## Предыдущий результат — UX-ADM28-ADD01 v2

- Base: `9d7c9eaacf101fd3c48d7059bd68a96cf7176d87` (`origin/main`, 2.0.32).
- Ветка: `codex/ux-adm28-add01-v2`; кандидат приложения 2.0.33.
- TASK01–03 реализованы. Код и локальные проверки: `c4d6debc916e861b11e53de6cdc3a95437bcb5d6`
  (предшествующий рабочий commit `d62166b`).
- Локально PASS: 599 unit, 81 HTTP, 167 PostgreSQL integration / 2 explicit llm SKIP,
  82 frontend, 63 browser; lint/build/reproducible dist/release/shell/YAML/diff.
- Единственный [PR #122](https://github.com/VadikB/4K_MBTI/pull/122).
  Обязательный CI проверяет актуальный head PR; результаты и ограничения —
  [в отчёте](docs/evc/tasks/ux-adm28-add01-v2.md).
- Следующий шаг: зелёный CI точного head и человеческое review, затем разрешённые
  merge и deploy только на test с повторной HTTPS-проверкой. Сообщение владельца
  «идем дальше» подтверждает продолжение работы, но не заявляет выполненное review.
- HTTPS до выпуска: 2.0.31, 71/71 asset совпадает с `0b44c26`; main deploy остановился
  на Configure SSH. После выпуска HTTPS, полная матрица платформ и визуальная
  приёмка владельца/маркетолога ещё не проверены. Pilot/production не затронуты.

## Предыдущая серия — Case / Cycle R00–R10

- Base: `b3bbdc9e78880879e1d4fc930ef8c9cc9f200524` (`origin/main`, приложение `2.0.28`).
- Ветка: `codex/case-cycle-r1`.
- Активная карточка: R10 — пилот C01/Sales завершён `AS_ADMISSION_FAIL`; зависимая
  серия остановлена по gate карточки.
- Завершённые commits: R00 — `aea9bf3`; R01 — `30fc6a0`; R02 — `420a315`;
  R03 — `e1d1dc0`; R04 — `2117b50`; R05 — `09b8944`; R06 — `bf3aeb7`;
  R07 — `dc781d9`; R08 — `b4070db`; R09 — `3506bd5`; R10 — evidence commit
  текущего head.
- Проверки R00 на рабочем дереве: `git diff --check` — PASS; ссылки/пути — PASS;
  YAML parse и release checker — PASS. Продуктовые тесты не применимы.
- Блокеры: `gh` отсутствует, поэтому PR остановленной ветки не подтверждён локально;
  R00 не блокирует.
- Проверки R01 на рабочем дереве: 30 unit/contract tests — PASS; package 0.5 build —
  PASS, 9 Case / 55 targets, checksum
  `4c127cbb8ed3573885cccdadfc9ae8199b6f266bd3f8077644b45a3d7c8e486c`.
- Ограничение R01: DB-сохранение композиции проверяется вместе с R02/R03 на
  изолированном PostgreSQL; real-provider — R10.
- Проверки R02: 31 unit/contract — PASS; 2 package/runtime PostgreSQL integration —
  PASS; 6 вариантов штатного product preparation/fencing — PASS. Runtime bindings
  `1.2.0` дают counts `1,0,3,3,2,6,0,6,2`; Case 02/07 остаются actorless.
- Решение R03 по identity: авторская пара `case_id/case_version` и её содержимое не
  переписываются; владение исполняемой записью задаёт
  `(package_id, case_id, case_version)`, runtime binding отдельно фиксирует checksum
  Case и source package version. Каталог и Cycle продолжают ссылаться на конкретный
  `case_version_id`; reader подготовки разрешает Case через frozen catalog membership.
- Inventory R03: доступен только изолированный synthetic PostgreSQL-контур; общая test
  БД и её неперсональные агрегаты не предоставлены, live migration не выполнялась.
  В изолированном контуре проверены установки `0.2 → 0.5` и `0.3 → 0.5`, по два
  пакета / 18 CaseVersion и раздельные реальные catalog relations.
- Проверки R03: 27 unit — PASS; 3 package/runtime PostgreSQL integration — PASS;
  16 product-path PostgreSQL integration — PASS; `git diff --check` — PASS.
  Повторный импорт идемпотентен, изменение содержимого существующего package version
  отклоняется, hashes старого пакета до/после импорта совпадают.
- Миграция/восстановление R03: перед применением на общей БД нужен адресный допуск и
  read-only inventory ссылок catalog/Cycle/AS/results. DDL только снимает две глобальные
  uniqueness и добавляет package-scoped unique index; откат приложения — вернуть
  предыдущий commit, не удаляя новые строки. Возврат глобальных constraints допустим
  лишь после retirement новых package memberships, без удаления истории и подмены hashes.
- R04, схема фаз: (1) короткая транзакция блокирует Cycle/AS, фиксирует неизменный
  assessee Turn, `m5_turn_operations.pending`, attempt token и state revision, закрывает
  collecting interval и открывает `blocking_system_wait`; (2) semantic/character provider
  вызываются без выданного runtime DB connection; (3) новая транзакция сверяет token,
  статус AS/Cycle и revision, закрывает wait и атомарно применяет decisions/materials/
  character turns/state, после чего сохраняет `applied`. Timeout фиксируется как `failed`
  и допускает fenced retry; смена состояния — `rejected_late`, без применения output.
- Восстановление R04: replay того же request возвращает сохранённый `applied`; `failed`
  получает новый attempt token/номер; зависший `pending` может быть перехвачен после
  двухминутного lease. Исторический participant Turn не удаляется. Откат приложения
  оставляет таблицу операций и интервалы аудита; незакрытый wait завершается штатным
  retry/операторским recovery, а не удалением Evidence.
- Проверки R04: 13 unit/HTTP — PASS; 3 runtime PostgreSQL integration — PASS. Отдельная
  trace через штатный `DeepSeekSemanticAdapter` с подставным transport подтвердила:
  во время вызова нет backend connection runtime-фазы в `pg_stat_activity`; timeout→retry
  даёт один Turn и attempt 2; concurrent pause даёт `rejected_late`; открытых blocking
  intervals после завершения нет. Real-provider не вызывался.
- R05, фазы потребителей:

  | Потребитель | DB до provider | Проверка при записи |
  |---|---|---|
  | M7 clarification | C54 payload/hash, boundary, AS/Cycle/time, mechanism input | тот же latest C54, payload hash, boundary и открытая AS |
  | M6 admission | точный C46 composition, final IA observations, material contexts, mechanism checksum | повторный `_inputs`, тот же composition и полный input hash |
  | M8 description | точный Results revision/payload, resolved evidence basis, два prompt packages | тот же immutable Results revision/payload checksum и request key |

- Routes и M10 orchestration используют detached entrypoints; прежние синхронные
  функции сохранены для совместимости внутренних/QA callers. Timeout clarification
  остаётся `WAIT_TECHNICAL`; admission processing failure и M8 descriptive failure не
  превращаются в содержательный результат или participant FAIL. Retry идемпотентен по
  ключу, новая попытка обработки использует новый recovery/regeneration key.
- Проверки R05: 35 unit — PASS; 35 исходных integration clarification/admission/M8 —
  PASS; 2 новых PostgreSQL phase traces — PASS; 7 HTTP — PASS; 16 product orchestration
  integration — PASS. Provider fixtures видели ноль активных DB contexts; M8 выполнил
  обе внешние фазы и сохранил точный `results_revision_id`. Real-provider не вызывался.
- Откат R05: detached entrypoints можно снять возвратом commit; созданные immutable
  C54/admission/Results/Report revisions сохраняются. Поздний output, не прошедший
  revision/composition fence, не публикуется и не требует удаления истории.
- R06, consumer map:

  | Consumer | Frozen dependency / resolution |
  |---|---|
  | functional generator/tester/repair | `m5_functional_package`, `m5_functional_protocol`, `m5_functional_repair` через Cycle manifest; refs/checksums входят в generation snapshot |
  | runtime event bindings | `m5_functional_runtime` через Cycle manifest и Case checksum/package-version binding |
  | M5 semantic/character/technical C45 | `m5_semantic_decision`, `m5_character_response`, `m5_technical_c45`, `provider_contract`; safe operation identity сохраняется в AS |
  | M7 planning/return/clarification | `m7_cycle_plan`, `m7_return_integration`, `m7_clarification`, `source_set`, `provider_contract` |
  | M6 Evidence/IA/admission/aggregation | `m6_evidence`, `m6_indicator_assessment`, `m6_substantive_admission`, `m6_cycle_aggregation`, `m2_methodology`, `source_set`, `provider_contract` |
  | M8 projection/description/validator/recommendations | `m8_report_projection`, `m8_descriptive_report`, `m8_recommendations`, frozen Results/evidence refs |

- Manifest schema 2 фиксирует новые prompt/runtime dependencies; default нового Cycle —
  functional package `0.5` и runtime `1.2.0`. Schema 1 читается через закрытую
  compatibility map только для четырёх ранее неименованных versioned prompt paths;
  произвольный fallback/current запрещён. Повреждение или отсутствие явно pinned path
  остаётся `CYCLE_DEPENDENCY_*` technical failure.
- Provider snapshot содержит requested provider/endpoint/model/thinking/response formats
  и checksum контракта, но не credential. Ротация ключа не меняет semantic identity.
  Reported provider model/revision сохраняется trace; веса за alias не объявляются
  воспроизводимыми.
- Проверки R06: 56 unit — PASS; 6 Cycle/runtime/package PostgreSQL tests — PASS;
  16 product-path integration — PASS. V1/V2 trace: старый Cycle после смены defaults
  создал следующую AS с semantic/character prompt `1.0.0` и runtime `1.1.0`; новый
  Cycle — prompt `v2`, package `0.5`, runtime `1.2.0`; provider checksum совпал,
  `api_key` в snapshots отсутствует.
- Откат R06: вернуть resolver/schema/defaults предыдущего commit; schema-2 manifests и
  AS остаются immutable данными. Старое приложение их не должно исполнять без поддержки
  schema 2; удалять или переписывать созданные refs нельзя.
- R07, диагностика `M6_CONTEXT_REFERENCE`: приложенный архив не содержит raw M6
  input/output отказавшей попытки, поэтому историческая причина не приписана по одному
  error code. Текущий resolver сохраняет ID предъявленных C45 Turns, events и materials
  без преобразования и исключает непредъявленные materials; `initial_presentation`
  передаётся отдельно и не является namespace context ref. Validator корректно
  отклоняет чужой/несуществующий ID и ссылку в будущее.
- Подтверждённый дефект R07 был в recovery-контракте: retry после
  `M6_CONTEXT_REFERENCE` не сообщал закрытый список разрешённых `{kind,id}`. Feedback
  теперь перечисляет только фактические `turn/event/material` IDs входа и запрещает
  speaker/fragment/BS/evidence/initial-presentation IDs, не удаляет ошибочный ref и не
  подменяет его произвольным допустимым. Prompt package и предметные правила не менялись.
- Проверки R07: 29 unit M6 Evidence — PASS, включая Unicode span, корректную цепочку,
  чужую/несуществующую/будущую ссылку и точный retry allowlist; 3 PostgreSQL
  integration — PASS: непустой Evidence readback, пустой/недостаточный bundle и
  timeout→failed attempt→идемпотентный retry. Тесты используют штатные C45/enqueue,
  без ручного INSERT Turn. Product API Evidence/IA входит в общий R09 path;
  real-provider остаётся задачей R10 и не объявлен PASS.
- Откат R07: вернуть изменение retry feedback; строгая валидация и сохранённые
  Evidence/IA не меняются. Исправление не требует миграции или публикации prompt.
- R08: `revise_prepared_parameters` приведён к семантике `create_plan`: статус зависит
  от покрытия/наличия route, но не от суммы `planned_max_seconds`. Плановые суммы 60,
  120 и 189 минут не урезаются и при полном покрытии остаются `READY`; неполное
  покрытие остаётся `LIMITED`. Число 189 не введено в runtime как порог.
- Pilot-120 readback на изолированной БД: опубликованная идемпотентная program revision
  для назначенной configuration разрешается как `7200/259200`, её revision/checksum
  попадают в новый Cycle; последующая revision не меняет начатый snapshot. Method
  default `3600` сохранён. Общая organization/program revision не изменялась: конкретная
  live organization/configuration не дана, поэтому live publication — NOT_RUN, без
  влияния на локальную реализацию и synthetic deployment-independent readback.
- Проверки R08: 10 PostgreSQL integration — PASS (включая 7199/7200/7201 секунд,
  calendar expiry paused Cycle и blocking wait); 1 browser — PASS. На 7199 collection
  разрешён, на 7200/7201 `assert_collecting` закрывает Cycle с
  `M7_TIME_LIMIT_REACHED`; UI показывает frozen budget `120 мин.`, не planned sum
  `189 мин.`. Pause/blocking wait не продлевают calendar deadline.
- Откат R08: вернуть одну формулу plan status и тесты; DB schema/данные не меняются.
  Уже начатые Cycle сохраняют свои frozen parameter snapshots.
- R09: единый application candidate `2.0.29`; version targets и hashed web assets
  синхронизированы. Предметные версии независимы: functional package `0.5`, compiler
  `0.5.0`, runtime bindings `1.2.0`, Cycle manifest schema `2`, M6 Evidence prompt
  `1.0.1`, SourceSet `2026-10-01`. SHA-256 manifest files соответственно:
  `fddb7bbbb036b2054126f65fd034656b52b0178dd33ae6e0615c904607746722`,
  `8e2077bf27a87748102951cb6a1a444139134f6aba5901f339b7169ea60d4d56`,
  `a0bb42457fe372abfcf0ff4c3c00a39e6ed78b969ccab70f3193b20667f3bb31`,
  `f95a390f1257f4adbccf61be59bdcb0b99396501ca34cf117eb0efc10b237db8`.
- R09 выявил concurrent regression в detached M7 clarification: новая C54 могла
  выиграть fence во время provider-фазы; late output отклонялся, но orchestration
  повторно выбирала старую revision и аварийно прекращала drain. Теперь выбирается
  только newest interim C54; `M7_STALE_C54`/`M7_CLARIFICATION_STATE_CHANGED` остаются
  отказом публикации late output и запускают следующий orchestration pass. S10-A
  Report/PDF после исправления PASS; отдельный unit подтверждает recovery.
- Полный локальный CI-контур R09 на содержимом кандидата: release guard — PASS;
  backend unit `592 PASS`; HTTP `69 PASS`; PostgreSQL integration `167 PASS`,
  `1 SKIP` только explicit real-provider; frontend lint — PASS; frontend content
  `75 PASS`; build — PASS; browser `63 PASS` за ~10 минут. Controlled 27-row runner
  собирает все Case/function строки package `0.5`; package/runtime, actorless 02/07,
  reaction counts 04/05/06/08/09, hidden materials, time expiry, pause/resume,
  additional Session, late worker/replay и полный synthetic Evidence→IA→M8 покрыты
  адресными/общими наборами. Controlled LLM не является методологической приёмкой.
- R09 внешние gates: PR не создан и CI URL отсутствует, поскольку `gh` недоступен и
  ветка не отправлялась; merge/deploy не выполнялись. Поэтому обязательные remote CI
  exact-head и human review остаются `NOT_RUN`, несмотря на локальный PASS. Live
  program revision/publish также `NOT_RUN`. Откат кандидата: revert R09 commit и
  вернуть приложение `2.0.28`; immutable snapshots/package history не удалять.
- R10 readiness после подключения credential: `DeepSeekGateway.enabled=true`;
  общая `.env` содержит legacy model `deepseek-chat`, поэтому запуск явно закрепил
  опубликованную identity `deepseek/deepseek-flash`, contract `1.0.0`
  (`a9b20456...951c8c`). Ключ не читался и не выводился.
- Real-provider pilot `A06.C01.SALES` на candidate `0ead559a...` выполнил generation,
  tester, challenger и одну предусмотренную repair-фазу; transport всех четырёх
  операций PASS. Итог `AS_ADMISSION_FAIL`: repair-кандидат потерял обязательные refs
  adapted indicator layer, а tester сохранил blocking-находки по остаточным имени и
  предмету авторского примера в Sales observability. Дефектная AS не предъявлялась;
  runtime, Evidence/IA, substantive admission и M8 — `NOT_RUN`.
- По R10 gate зависимые 27 preparations / 9 API paths / 3 browser paths остановлены:
  не выполнялись дополнительные regeneration, ослабление tester или подмена AS.
  Safe trace: `docs/evc/evidence/r10-c01-sales-real-provider-2026-10-26.json`; полный
  синтетический raw trace сохранён вне Git в `/tmp/p4k-r10-0ead559a-pilot/`.
- R10 remediation локализовала две разные причины. Исходная generation имела
  корректный Sales adapted-layer с Артёмом и полными refs; «Елена» находилась только
  в обязательном immutable author provenance. Tester/challenger ошибочно оценивали
  bound author-view как concrete AS — дефект передачи входа. Repair затем получил
  тот же bound view без полного двухслойного контракта и действительно потерял refs —
  дефект repair input/generation; compiler не запускался. Semantic consumers теперь
  получают concrete adapted-view и отдельные author/adapted layers; repair также
  получает versioned contract и обязательные поля. Admission не ослаблен.
- Сохранён полный synthetic raw trace (без credential) в
  `docs/evc/evidence/r10-c01-sales-real-provider-attempt-raw-2026-10-26.json`, SHA-256
  `a9af0eee...c0530`; классификация с фрагментами — в
  `docs/evc/evidence/r10-c01-sales-blocker-analysis-2026-10-26.md`.
- Адресные проверки remediation: 41 functional/package/ARCH-A06 unit PASS;
  `py_compile` PASS; `git diff --check` PASS. Следующий gate — commit исправления и
  один повтор C01/Sales на exact SHA; 27/9/3 до успеха не запускать.
- Remediation commit `9f6d958174645754f4744842ca3eb184d1f5b7a7`. Повтор
  `A06.C01.SALES` real-provider: generation/tester/challenger/admission PASS без repair;
  input `f828a55e...b0467db`, candidate `f103d1e7...b9f1a`.
- Checkpoint 27 preparations продолжен: 8 результатов сохранены; 6 admission PASS
  (C01 Sales/HR/IT, C02 Sales/HR, C03 Sales), C02/IT — подтверждённый AS FAIL после
  одной repair (несогласованное преимущество A и неполная IT-подстановка), C03/HR —
  `INCOMPLETE` из-за 23 protected checks без adversarial review, C03/IT — дважды
  `LlmGatewayError`. После повторного технического blocker оставшиеся 18 не запускались.
- Raw checkpoint сохранён в `docs/evc/evidence/r10-matrix-9f6d958-checkpoint-2026-10-26.tar.gz`,
  SHA-256 `585f397b...18a84`; safe manifest — одноимённый `.json`. Full API и browser
  paths пока `NOT_RUN`; методологический PASS/Reliability не присвоены.
- Runner исправлен отдельно от admission: outcome теперь сохраняет точный aggregation
  status (`INCOMPLETE` не маскируется как `FAIL`). Следующий независимый шаг — создать
  и проверить штатный API/runtime runner на уже принятых AS; зависимый preparation
  checkpoint ожидает локализации повторного provider failure C03/IT.
- Safe provider diagnostics commit `8eccc60`: адресный C03/IT retry доказал HTTP 502
  на `generation_repair` после 162943.7 ms; request messages checksum
  `7a72d5dd...a5f29`, credential/prompt body не сохранялись. Строка остаётся
  `BLOCKED_PROVIDER_502`, последующие повторы без изменения причины запрещены.
- Независимый checkpoint продолжен: C04 Sales/HR/IT — admission FAIL, C05/Sales —
  admission PASS. Итого 12 завершённых preparations: 7 PASS, 4 FAIL, 1 INCOMPLETE;
  C03/IT — отдельный technical blocker; 14 строк NOT_RUN. C05/HR был прерван до
  результата и не считается завершённой попыткой. Обновлённый raw archive SHA-256:
  `cb462afc...e77634`.
- Следующий checkpoint: C05/HR, C05/IT, C06/HR и C06/IT — admission PASS;
  C06/Sales — admission FAIL. Итого 17 завершённых preparations: 11 PASS, 5 FAIL,
  1 INCOMPLETE; C03/IT отдельно `BLOCKED_PROVIDER_502`; C07–C09 (9 строк) NOT_RUN.
  Начавшийся C07/Sales прерван до результата и не учитывается. Raw archive SHA-256
  `ac53c953...5bb85b`.
- CASE.SPEC.07 Sales/HR/IT — admission PASS. Итого 20 завершённых preparations:
  14 PASS, 5 FAIL, 1 INCOMPLETE; C03/IT отдельно `BLOCKED_PROVIDER_502`; C08–C09
  (6 строк) NOT_RUN. Начавшийся C08/Sales прерван до результата и не учитывается.
  Raw archive SHA-256 `2bb01332...21480`.
- CASE.SPEC.08 Sales/HR/IT — admission PASS. Итого 23 завершённых preparations:
  17 PASS, 5 FAIL, 1 INCOMPLETE; C03/IT отдельно `BLOCKED_PROVIDER_502`; только C09
  (3 строки) NOT_RUN. Raw archive SHA-256 `c25fdd0c...e70dee`.
- CASE.SPEC.09 Sales/HR — admission PASS; C09/IT — INCOMPLETE. N01 исчерпан:
  26 сохранённых результатов (19 PASS, 5 FAIL, 2 INCOMPLETE) и C03/IT как отдельный
  `BLOCKED_PROVIDER_502`; `NOT_RUN=0`. Raw archive SHA-256 `59a286a9...1e39284`.
- Единый пакет кандидата, фактическая матрица, безопасные trace locations, rollback и
  точное следующее действие сохранены в
  `docs/evc/evidence/case-cycle-r1-2026-10-26.md`. Existing real-cycle pytest не принят
  как R10 proof: он вручную вставляет Turn и нарушает критерий штатного API пути.
- Следующий шаг: строить штатные API/runtime пути только для admission PASS AS;
  C03/IT не повторять без изменения доказанной причины HTTP 502. FAIL/INCOMPLETE AS
  не предъявлять. Merge/deploy/publish не выполнять.
- N02 предварительный owner-API pilot больше не использует ручной `INSERT Turn`:
  participant Turn и завершение Cycle выполнены через `/users/assessment/...`;
  real-provider Evidence и IA завершились `succeeded`, pipeline — `report_ready`,
  M8 — `C-67`, Reliability — `not_verified`. Тест: `1 passed` за 45.41 s.
  Это ограниченный PASS на `CASE-TDISC-01`, а не зачёт функциональной матрицы N02.
  Safe manifest и raw synthetic trace: `docs/evc/evidence/r10-api-m8-pilot-2026-10-26.*`;
  архив SHA-256 `5e4336c1...8cfcf`. Следующий шаг — тот же owner HTTP контур на
  сохранённой admission-PASS `CASE.SPEC.01` с проверкой точной profile/case identity.
- Попытка прямого reuse `A06.C01.SALES` остановлена до LLM: matrix-профиль N01
  (`460fbfa6...770a3`) не является воспроизводимым frozen M4 snapshot и штатно
  отклоняется `M4_CHECKSUM_MISMATCH`; перепривязка принятой AS к другому profile
  запрещена. Поэтому N02 запущен заново через owner `/cycles/prepare` с валидным
  `specialist_expert` M4 profile. M4 и M7 selection `CASE.SPEC.01` PASS; реальная
  generation/tester завершилась `M5_FUNCTIONAL_AS_NOT_ADMITTED:INCOMPLETE` за
  127.98 s. Runtime/M6/M8 — `NOT_RUN`; содержательный FAIL не присваивается.
- Test harness не экспортировал `failure_result` до удаления isolated schema, поэтому
  точные INCOMPLETE checks этой попытки утрачены. Runner исправлен: будущая ошибка
  сохраняется как `.preparation-failure.json` до assertion. Без изменения причины
  provider-повтор запрещён. Safe запись попытки:
  `docs/evc/evidence/r10-functional-api-c01-attempt-2026-10-26.json`.
- Независимая product-valid попытка `CASE.SPEC.02` с исправленным capture локализовала
  причину: generation deterministic PASS, repair не использован, provider transport
  PASS/`finish_reason=stop`, но один tester request вернул полноценный PASS только для
  13 из 33 checks; 20 обязательных protected checks остались без adversarial review и
  были корректно нормализованы в `TECHNICAL_ERROR`. Итог `INCOMPLETE`; AS не
  предъявлялась, runtime/M6/M8 `NOT_RUN`. Это дефект передачи tester workload одним
  запросом, а не содержательный FAIL AS и не ошибочное требование tester.
- Исправление делит точный required-check set tester/challenger на детерминированные
  партии максимум по 8, сохраняет trace каждой партии и агрегирует только после
  восстановления полного набора exact IDs. Admission не ослаблен. Адресные unit:
  `30 passed`; `py_compile` и `git diff --check` PASS. Evidence:
  `docs/evc/evidence/r10-functional-api-c02-attempt-2026-10-26.{json,tar.gz}`,
  archive SHA-256 `52433870...06d1c6`. Следующий gate — commit и один C02 retry на
  исправленном exact candidate; C01 без собственного trace не повторять.
- Exact candidate `bb2fb7f`: первый C02 retry после batching дошёл до admission PASS,
  но test harness остановился после `/cycles/start` на неверном ожидании внутреннего
  `assessment_situation_id` в participant projection; Turn ещё не отправлялся.
  Assertion переведён на `runtime.current_situation`, completed preparation теперь
  сохраняется до start. Единственный post-harness repeat завершил весь путь PASS:
  product M4 → owner HTTP prepare/start/Turn/completion → real Evidence `succeeded`
  → IA `succeeded` → pipeline `report_ready` → M8 `C-67`; `1 passed in 304.15s`.
  Reliability `not_verified`, methodology `NOT_RUN`. Candidate AS
  `dcccceed...72fd4`, profile `3a70f214...68ba3`, AS snapshot `4c7668c0...06f1a`.
  Evidence `docs/evc/evidence/r10-functional-api-c02-pass-2026-10-26.{json,tar.gz}`,
  archive SHA-256 `c538c19e...a9802`. N02: 1/9 functional paths PASS; C01 remains
  INCOMPLETE without reusable trace and не повторяется. Следующие captures включают
  полный persisted `functional_personalization_trace`.
- `CASE.SPEC.03` на candidate `3cfed3f` завершил полный product путь PASS без repair:
  PM-03 tester PASS (4 batches), challenger (4 batches), owner HTTP
  prepare/start/Turn/completion, Evidence и IA `succeeded`, pipeline `report_ready`,
  M8 `C-67`; `1 passed in 554.93s`. Candidate `ac7bf97c...2f32a`, AS snapshot
  `92765972...b1318`. Полный persisted PM-03 trace сохранён. Reliability
  `not_verified`, methodology `NOT_RUN`. Evidence:
  `docs/evc/evidence/r10-functional-api-c03-pass-2026-10-26.{json,tar.gz}`,
  archive SHA-256 `dd0b1c1b...641e39`. N02 functional: 2/9 PASS; C01 INCOMPLETE,
  C04–C09 NOT_RUN.
- `CASE.SPEC.04` на `3c6311b`: generation/compilation deterministic PASS, одна repair,
  final tester FAIL по трём blocking checks; runtime/M6/M8 `NOT_RUN`. Все три находки
  нарушают технический двухслойный контракт tester: требование заменить имя в
  immutable author provenance при уже корректной adapted «Марина»; требования
  поместить hidden facts `F01–F05` в `material_refs`, чей закрытый namespace допускает
  только `Материалы[].MaterialID`. Это ошибочные требования tester, не доказанный
  дефект AS. Полный raw trace:
  `docs/evc/evidence/r10-functional-api-c04-attempt-2026-10-26.tar.gz`, SHA-256
  `a76e9f37...02922a`; safe classification — одноимённый `.json`.
- Tester/challenger payload явно закрепил: author-only имена являются provenance и
  не изменяются; `material_refs`/`event_refs`/`character_refs` имеют закрытые
  namespaces; hidden facts проверяются семантически через conditions/events, а не
  как MaterialID. Admission не ослаблен. Адресные unit `30 PASS`, `py_compile` и
  `git diff --check` PASS. Следующий gate — commit и один C04 retry на exact SHA.
- Единственный C04 retry на candidate `e82802f` снова завершился admission FAIL после
  одной repair. Точный tester payload содержит «Марина» и в concrete
  `IndicatorObservability`, и в adapted layer; `IndicatorTargetLayers` отсутствует,
  а «Алексей» находится только в явно размеченном immutable author layer. Блокеры
  `common.professional_consistency` и `quality.clarity`, утверждающие обратное, —
  `ERRONEOUS_TESTER_REQUIREMENT`; дефекта generation/compiler/transfer не подтверждено.
  Runtime/M6/M8 — `NOT_RUN`; новых C04 retries без новой причины не выполнять.
  Evidence `docs/evc/evidence/r10-functional-api-c04-retry-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `fd9a6fce...cb0ae0`. Следующий независимый путь — C05.
- `CASE.SPEC.05` на `413bada`: generation и deterministic validation PASS, repair не
  использован, transport tester завершён `finish_reason=stop`, но PASS защищённого
  `common.confidentiality` не содержал обязательный adversarial review. Валидатор
  корректно нормализовал его в `TECHNICAL_ERROR`, aggregation `INCOMPLETE`; это
  неполный protocol response tester, не содержательный FAIL AS. Runtime/M6/M8 —
  `NOT_RUN`; без изменения причины C05 не повторять. Evidence:
  `docs/evc/evidence/r10-functional-api-c05-attempt-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `3bb88b44...97cd80`. N02: C02/C03 PASS; C01/C05 INCOMPLETE;
  C04 erroneous tester requirement; C06–C09 `NOT_RUN`.
- `CASE.SPEC.06` на `72fee15` остановлен техническим provider blocker через 447.17 s:
  при challenger retest после одной repair строгий JSON parser исчерпал один retry и
  получил `JSONDecodeError` (`position=6419`), итог
  `M5_FUNCTIONAL_PROVIDER_JSON_INVALID`. Частичный JSON не восстанавливался; это не
  содержательный FAIL AS. Из-за исключения до возврата `prepare` queue сохранила
  operation/error, но не phase trace; raw response после teardown недоступен — явное
  ограничение evidence. Admission не завершён, runtime/M6/M8 `NOT_RUN`; C06 не
  повторять. Evidence `docs/evc/evidence/r10-functional-api-c06-attempt-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `85d38b5a...c4be0a`.
- `CASE.SPEC.07` на `94d3963` завершил полный product путь PASS за 270.42 s:
  product M4 → owner HTTP prepare/start/Turn/completion → real-provider Evidence и IA
  `succeeded` → pipeline/report `ready`. Candidate `06113b8c...96bb7`, AS snapshot
  `d4ad0ae3...425c8`. Reliability `not_verified`, methodology `NOT_RUN`. Evidence:
  `docs/evc/evidence/r10-functional-api-c07-pass-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `1994a76b...abcec7`. N02 functional: C02/C03/C07 PASS (3/9);
  C01/C05 INCOMPLETE, C04 tester-contract FAIL, C06 provider blocker, C08/C09 NOT_RUN.
- `CASE.SPEC.08` на `1e2bd67` прошёл product M4, functional AS admission и owner HTTP
  prepare/start/Turn/completion, но M6 Evidence request завершился `failed`; IA не
  создана, M8 `NOT_RUN`. Runner не экспортировал attempt error/trace до teardown,
  поэтому точная причина недоступна и содержательный FAIL не присваивается; C08 без
  подтверждённой причины не повторять. Capture исправлен только для следующих строк:
  при отсутствии IA сохраняются status/error/trace последней M6 attempt. Адресная
  проверка: `py_compile` PASS, real-provider test без opt-in SKIP. Evidence:
  `docs/evc/evidence/r10-functional-api-c08-attempt-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `766270d9...f1dd19`.
- `CASE.SPEC.09` на `b568c8c`: generation/deterministic PASS, repair не использован;
  tester вернул повторяющиеся protected check IDs `K4.I12` и `K4.I16`, хотя exact
  workload содержит каждый required ID один раз. Aggregator корректно нормализовал
  их в `TECHNICAL_ERROR`, итог `INCOMPLETE` без содержательного FAIL. Runtime/M6/M8
  `NOT_RUN`, C09 без новой причины не повторять. Evidence:
  `docs/evc/evidence/r10-functional-api-c09-attempt-2026-10-26.{json,tar.gz}`;
  archive SHA-256 `3dd36f5d...e23313`.
- N02 исчерпан: 3/9 full functional PASS (C02, C03, C07); C01, C05, C09 —
  `INCOMPLETE`; C04 — erroneous tester requirements; C06 — provider malformed JSON;
  C08 — M6 Evidence failed с утраченной точной причиной. `NOT_RUN=0`; случайные
  повторы запрещены. Methodology `NOT_RUN`, Reliability `not_verified`.
- N03 real-provider browser — `BLOCKED_INFRASTRUCTURE`: owned browser stand имеет
  только guarded `acceptance-v1` controlled gateway/catalog и не умеет импортировать
  admitted functional AS, выбирать Sales/HR/IT profiles и сохранять real-provider
  trace через UI lifecycle. Controlled результат не повышен до real-provider PASS.
  На exact head `6fea0a8` три полных controlled пути повторены: S10-A/T11-10 +
  clarification/Report/PDF, interruption + Additional Session, recovery + two tabs +
  owner boundaries — `3 passed in 2.1m`. Первый запуск без `BROWSER_PYTHON` остановился
  до создания stand и не является product result. Safe manifest:
  `docs/evc/evidence/r10-browser-boundary-2026-10-26.json`.
- Финальный локальный CI на содержимом кандидата после R10 remediation: release guard
  `2.0.29` PASS; backend `597 PASS`; HTTP `69 PASS`; PostgreSQL integration
  `167 PASS, 2 SKIP` только explicit real-provider (выполнен отдельно); frontend lint
  PASS, content `75 PASS`, build PASS. Полный browser: `62 PASS`, один REV-02 timeout
  при 200 responses и без server ERROR; единственный адресный повтор на чистой DB —
  PASS за 1.0m. Устаревший negative-matrix oracle исправлен: он теперь вычисляет
  ожидаемое число tester/challenger batches и проверяет лимит `1..8`; адресно 3 PASS.
- N04 real multi-case с тремя generated functional AS остаётся
  `BLOCKED_INFRASTRUCTURE`: существующий real runner создаёт один Case на одноразовый
  Cycle, а controlled multi-case нельзя повышать до real-provider. N05 подтверждает
  real-provider различия контекста на N01, но runtime глубина только для Sales и
  остаётся PARTIAL. N06 recovery полный только controlled; real positive результаты
  C02/C03/C07 сохранены отдельно. N07 live publish/deploy `NOT_RUN`: нет подключённого
  общего test stand/PR/remote CI; локальная PILOT-120 граница PASS. N08 PASS TECH;
  N09 PASS TECH, methodology `NOT_RUN`.

## ADMIN-CABINET-01 · 19.11.2026

- Основание: прямое «делаем» к архиву
  `P4K_Admin_01_Cabinet_2026-11-19.zip`; требования/границы и полный отчёт —
  `docs/evc/tasks/admin-cabinet-01.md`. Внешний `TASK.md` сам не разрешает push,
  PR, bump, merge или deploy.
- Ветка/worktree: `codex/admin-cabinet-01` / `worktrees/admin-cabinet-01`,
  база и повторно проверенный `origin/main`:
  `83468687d48b585f2cfb3d655dd805c15c25f065` (`2.1.33`).
- Реализовано: меню аккаунта со штатным выходом, вход «Управление» в участников,
  действия строки по состоянию, карточка без общего блока регистрации,
  проверка прежней подготовки, точный допустимый report ID по приоритету реестра.
  Изменены `Api/routes.py`, затронутые `web/` и тесты; `web/dist` пересобран.
- Проверено: `git diff --check`, JS lint/build, frontend 473 PASS, backend
  1255 PASS, HTTP 218 PASS, M8 access HTTP 3 PASS, SQL integration 9 PASS,
  PATH-admin owned stand 18 PASS, actual browser HTTP/PG 1 PASS,
  адресный browser-набор 10 PASS и сценарии выхода 3 PASS. Docker PostgreSQL 16
  и marker-owned БД удалены. Не выполнялись реальные письма, LLM и визуальная
  приёмка по изображениям.
- Откат: revert UI bundle и SQL-проекции; записи о приглашениях, назначениях и
  публикациях сохраняются. `bump:version -- patch --dry-run` предложил `2.1.34`;
  владелец прямо подтвердил версию и PR 19.11.2026. `ready:prepare` PASS,
  `2.1.34` назначена, `web/dist` пересобран. PR #250 создан. На head `03488cdb`
  CI `frontend`, `pytest`, `integration` и четыре runtime browser shard — PASS;
  `browser (fast)` отменён после лимита 15 минут, `full-verification` — FAIL.
  Повтор на `8e6d74e0` завершил fast lane: 12 FAIL, 41 SKIP, 355 PASS; остальные
  jobs PASS. Все 12 отказов — устаревшие селекторы после изменения UI; адресные
  12 сценариев исправлены и локально PASS. Промежуточный лимит 35 минут возвращён
  к исходным 15. Следующий шаг: новый CI точного head и review; merge/deploy отдельно.

## P4K_M5_BANK_PUBLISH_01 v1.1

- Карточка и границы в [задаче](docs/evc/tasks/p4k-m5-bank-publish-01.md).
- База `fd6d4e0c24981246a939199de42672322d1999b5`, ветка
  `codex/p4k-m5-bank-publish-01`. AUD-01 воспроизведён штатными CLI-командами.
- Выпуск получает собственные идентичности пакета, Case и runtime.
  WORKING и исторические snapshots проверяются отдельно от выпуска.
- Приёмка AC-1–AC-3 выполняется в выделенном PostgreSQL. Точные SHA и результаты
  прогонов входят в передаваемый STATE. Откат описан в карточке.
- Draft PR #255 обновляется с `main@1c7fcb9cd79dbfc75bae623ea72d0bb431a6f4aa`
  (2.1.37). Разрешение конфликта сохраняет проверку CaseTypeID до записи и
  идемпотентность импорта с проверкой checksum пакета и правил. Регрессия выпуска
  проверяет `case_type_catalog_ref` в readback. Повторная приёмка публикуется
  в описании PR для проверенного SHA.

## ADM-FIX-02 — результат команды и повторное назначение

- База `dcd876f23036d0750b516e9eccf60f54daaae224` (2.1.42), ветка
  `codex/adm-fix-02-assignment-operation`; [карточка](docs/evc/tasks/adm-fix-02-assignment-operation.md).
- Владелец разрешил совместимое расширение append-only квитанций и additive
  reason_code/uncertain; текущий допуск — реализация и изолированные проверки.
  Push/PR/версия/merge/deploy/публикация предметных артефактов не разрешены.
- Реализованы атомарный immutable outcome и replay POST/GET, доказуемый legacy
  readback, точный bind нового назначения и собственный confirmation/profile Б.
  Исторические профили/квитанции сохраняются, запрет отмены после старта прежний.
- Код/tests `8784088f54630336989b32955f7a3fbf1fb8a6a4`: backend 1305 PASS,
  HTTP 219 PASS, integration 486 PASS / 2 explicit real-LLM SKIPPED, frontend
  476 PASS, адресный SQL/HTTP 43 PASS. Все финальные exit 0; история повторов в карточке.
- Readonly-модель Б не наследует mandatory_complete А; новые ответы и свой M4
  проходят штатный W02. Общий scope работает и в изолированном PM-02 без Cycle.
- Собственный PostgreSQL остановлен, временная .venv-ссылка удалена; main
  перепроверен и остаётся dcd876f2. Техническое review и текст одного PR готовы.
- Следующий этап: человеческое review и отдельный допуск публикации. Автоматический
  CI потребуется перед merge; версия и TEST не менялись.

ADM-FIX-02: после решения владельца «считаем ревью пройденным, продолжаем»
ветка опубликована, draft PR #259 создан через встроенный браузер. Точный код
8784088f; локальный полный набор PASS. Следующий gate — CI; выпуск отдельно.

## ADM-FIX-03 — рабочая реализация 20.11.2026

Ветка codex/adm-fix-03-appeal-binding; база 3cc4934c (main 2.1.43).
Карточка docs/evc/tasks/adm-fix-03-appeal-binding.md. Владелец разрешил совместимое
расширение схемы/API/full_name, только ветка + изолированные проверки, без выпуска.
Дефект воспроизведён реальными HTTP/PG (А23→Б24, старый POST записал Б).
Реализованы exact pair + immutable command receipt, recovery по ключу, атрибуция ответа.
Адресные 10 PASS, backend 1305 PASS, frontend 476 PASS, lint/build PASS, browser8 PASS,
live UI/HTTP/PG PASS. Полные HTTP/integration выполняются; далее отчёт и handoff.
Push/PR/version/merge/deploy/artifact_publish=false; визуальная приёмка — владелец.


Завершение локального ADM-FIX-03: runtime 03dc1e3f, final fetch main=3cc4934c.
Backend1305/HTTP219/frontend476 PASS; integration488 PASS/2 real-LLM SKIPPED;
адресный повтор10 PASS, browser8 PASS, live новая сессия/исходный текст/имя/дата PASS.
Полный журнал и rollback — в карточке; изолированная PG остановлена, .venv-ссылка
удалена. Далее человеческое review/визуальная приёмка и решение по PR; публикация,
CI/Ready, version bump и выпуск не выполнялись. Открытых технических блокеров нет.

Продолжение ADM-FIX-03 по «продолжаем»: ветка отправлена в origin;
через встроенный браузер создан draft PR https://github.com/VadikB/4K_MBTI/pull/261 .
Base3cc4934c, исходный head9ba9225d; код03dc1e3f не менялся. branch_push/pr=true,
version_bump/Ready/merge/deploy/artifact_publish=false. Следующий шаг: быстрый CI
окончательного head и человеческое review/визуальная приёмка; Draft full CI не PASS.

## ASUX-05 — завершение и результат выбранной оценки

- [Карточка](docs/evc/tasks/asux-05/TASK.md), база `66458599` (2.1.44), ветка
  `codex/asux-05-outcome`, PATCH `2.1.45`.
- В Chromium воспроизведён перенос готовности А на Б. Карточка читает адресный
  статус Cycle, отдельно показывает подтверждение завершения, сбой чтения и
  техническую ошибку, открывает подтверждённый Report.
- Адресные проверки и визуальное сравнение при 1440/390 ведутся в разделе
  «Проверка» одного PR. Полномочия и откат зафиксированы в карточке.
- Доработка 05.3 сохраняет состояние и прогресс отдельно для каждого Cycle
  участника при возврате из кабинета. Сравнение потери связи приложено к PR #260.

## ASUX-04 — переход между ситуациями

- [Карточка задачи](docs/evc/tasks/asux-04/TASK.md), ветка `codex/asux-04-next`,
  база `4f037ba5` (2.1.46, TGBOT-05). Кандидат 2.1.47.
- После подтверждённого закрытия позиция один раз ставится в очередь. Допуск
  сохраняет AS до явного предъявления. Отказ, истечение срока и последняя
  позиция читаются из состояния проверяемого Cycle.
- Доказательства 04.1–04.5 и проверки точного SHA находятся в PR. Допуск
  владельца включает push, PR, PATCH, Ready и CI. Слияние и развёртывание запрещены.

## ASUX‑02/03 · Рабочий экран и ответ участника

После ASUX‑04 (#263) база обновлена до `d3f6358e` (ADM-FIX-04, #266). Карточка и доказательства находятся в
[задаче ASUX‑02/03](docs/evc/tasks/asux-02-03/TASK.md). Кандидат 2.1.49.
Полномочия включают Ready, обязательный CI, squash merge и автоматический
деплой на `test`. Итоговые результаты относятся к SHA в разделе «Проверка» PR.

## ASUX-01 · Подготовка, первый старт и возврат

- [PR #264](https://github.com/VadikB/4K_MBTI/pull/264) и [карточка](docs/evc/tasks/asux-01-start-return.md).
  Кандидат 2.1.52 на `88e959ba` использует общую оболочку ASUX-02/03.
- [Сверка](docs/evc/evidence/asux-01/README.md) включает потерю квитанции первого
  старта и возврат к сохранённой AS на локальном сервере. Адресные проверки
  подтверждают допущенную замену и сохранённый отказ Next.
- Поручение владельца «выкладывай на main» разрешает squash merge после CI
  и автоматический `deploy-test`. Публикация предметных артефактов выключена.

## ASUX-06 — кабинет участника

- [Карточка](docs/evc/tasks/asux-06/TASK.md), ветка `codex/asux-06-cabinet`, исходная база `3cc4934c`, кандидат 2.1.53 на `79147b93` после входа ASUX-01 и ASUX-02/03.
- Кабинет использует сохранённый план Cycle, различает доступность прошлых отчётов, показывает контакт по организации назначения и сохранённый ответ. Выход из участнической оболочки подтверждается явно.
- Точный SHA, сценарии 06.1–06.5 и CI фиксируются в PR. Владелец разрешил squash merge и штатный `deploy-test` после обязательного CI. `artifact_publish=false`.

## ADM-UI-01 · Кабинет администратора организации

- [Карточка и воспроизведение](docs/evc/tasks/adm-ui-01/TASK.md). Ветка
  `codex/adm-ui-01-cabinet`, база `869c88e1` (2.1.53).
- Собраны контекст оценки, список с адресными действиями и отдельная форма.
  Карточка раскрывает историю и факты подготовки. Реестр открывается с
  фильтрами организации и программы, отчёт возвращает в исходный контекст.
- Приёмка на синтетических данных через Chromium, HTTP и изолированный
  PostgreSQL. Результаты и SHA фиксируются в [PR #272](https://github.com/VadikB/4K_MBTI/pull/272).
- По поручению владельца от 21.11.2026 для Ready подготовлен PATCH `2.1.54`
  от актуального `869c88e1`. Preflight пройден, полный CI фиксируется в PR.
  Откат — revert коммитов интерфейса со сборкой и версией.
- Продолжение от `eb637504`: AC-1–AC-4 связывают чтение отправки с исходной
  операцией, профиль с выбранным назначением, итог с публикацией, а реестр
  с редакцией программы и историей вкладки. Кандидат `2.1.54`. Воспроизведение
  и откат продолжения указаны в [карточке](docs/evc/tasks/adm-ui-01/TASK.md).
- Исправление AC-4 от `6bc10b15`: по `pilot_plan_ref` кабинет выбирает точную
  редакцию в реестре. Для обычной программы открывается общий реестр организации.
- AC-4 принят на `55984aa5`. После PR №274 база обновлена до `07419b95`
  (2.1.54) merge-коммитом `6b1c8253`. Штатная команда подготовила кандидат
  `2.1.55`. Проверки нового HEAD зафиксированы в PR №272.

## ADM-UI-02 · Данные организации и предпросмотр

- [Карточка и воспроизведение](docs/evc/tasks/adm-ui-02/TASK.md). Ветка
  `codex/adm-ui-02-organization-data`, база `01787898` (2.1.55, UI-01 #272).
- Три карточки и живой предпросмотр работают на штатном экране. Подтверждение
  использует точную серверную редакцию, при переименовании выводит оба имени.
- Приёмка на синтетических данных через Chromium, HTTP и отдельный PostgreSQL.
  Точный SHA, сценарии, CI и откат передаются в одном draft PR.

- Повторная проверка PR #276 от `384322f2` сохраняет последний ввод при
  сверке после 409. Ключ черновика и ID подтверждения восстанавливаются после
  перезагрузки в исходном аккаунте, организации и оценке. Обе потери ответа
  проверены после записи в изолированный PostgreSQL. Результаты и SHA в Draft.

## ADM-UI-03 · Обращения и ответ в кабинете

- [Карточка и воспроизведение](docs/evc/tasks/adm-ui-03/TASK.md). Ветка
  `codex/adm-ui-03-appeals-ui`, база `f9588596` (2.1.56).
- В списке работает фильтр обращений, отметка открывает нужный раздел карточки.
  ADM-FIX-03 поставляет проверяемое имя автора. Новая сессия участника читает ответ
  и время. Оба исхода потери ответа подтверждены на изолированной PostgreSQL.
- 472 frontend, 7 browser и 9 адресных HTTP/PG тестов прошли. Сквозной прогон
  UI → HTTP → PostgreSQL → кабинет участника прошёл. SHA и быстрый CI передаются
  в одном draft PR. Откат — revert интерфейса и сборки с сохранением записей.

- Доработка по повторному ревью [PR №277](https://github.com/VadikB/4K_MBTI/pull/277)
  на базе `7b5f0f55` (2.1.57). Из незавершённого знакомства доступно чтение
  собственных ответов с названием из сохранённой привязки. Обычный вход по паролю
  в новой сессии, чтение и возврат к сохранённому шагу проверены на штатном
  приложении и отдельной PostgreSQL до создания PersonalizedProfile.
- 1342 backend, 236 HTTP, 472 frontend, 16 Chromium и 10 адресных SQL/HTTP
  проверок прошли. PR остаётся в Draft.

## M5-03 — согласованность SPEC.02 и K1.I09

- [Карточка и проверки](docs/evc/tasks/m5-03-spec02-k1i09/STATE.md). Доработка PR #278 проверяет основания допуска и стартовые ссылки K1.I09 на `main 2abc3b75` с учебными ролями #283.
- Пакет подготовки AS 2.0.0 закрепляет требования к предмету, шести источникам и двум полям K1.I09. Tester и Challenger проверяют применимость к той же AS. Повторный допуск выполняется для исправленной AS.
- Приёмка проведена на синтетическом шлюзе с изолированной PostgreSQL. Оценочный выпуск требует проверки живой модели и отдельного решения.

## ADM-VIS-02 · Статус, сбой и действия в строке участника

- База `541f9c96` (2.1.65), ветка `codex/p4k-adm-vis-02`. Три группы строки сверяются с пятью локальными сценами редакции 3.
- Карточка показывает подтверждённый сбой подготовки и разрешённую отмену конкретного назначения. Проверка читает проекцию по действующему GET. Сбой обработки ведёт к своему пояснению.
- Локальная передача в Git bundle. Критерии, команды, сценарии и откат описаны в [карточке ADM-VIS-02](docs/evc/tasks/adm-vis-02/TASK.md).

- Повторное ревью AC-1 на базе `810ca7b` включает PR #288. Приглашение без подтверждённой оценки отображается в карточке сбоя с отдельными фактами отправки, ссылки и регистрации. Адресная регрессия проверяет повторное чтение карточки и точный запрос для известной привязки.

## ADM-VIS-03 · Список и добавление участников

- База 697aa210 (2.1.72), ветка codex/adm-vis-03-participants. Список, фильтр обращений, ручное добавление и свернутый импорт сверены с локальной редакцией 3.
- Пакетные команды берут подходящие выбранные строки текущей организации. Условия сервера и обработка результатов проверяются через штатные HTTP и изолированный PostgreSQL.
- Локальная доработка от `9d98e284` добавляет CSV-шаблон и результат в блоке импорта, компактную ссылку на обращения и одно основное действие с меню в строке. Новые сцены передаются в отдельной редакции эталона.
- Доработка от `f75f880` перечитывает список штатным GET после задержанной успешной записи. Браузерная регрессия на изолированной PostgreSQL покрывает оба порядка завершения и задержанный снимок списка.
- [Карточка задания и воспроизведение](docs/evc/tasks/adm-vis-03/TASK.md). Передача на ревью через Git bundle.
