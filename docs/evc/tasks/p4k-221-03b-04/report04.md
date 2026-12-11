# №04 · Отчёт кандидата 2.2.1

## Результат

Новый Assessment исполняет опубликованные Specialist/STUD через один контракт:
подготовка и допуск AS, письменные/диалоговые/многоролевые ходы, адресные материалы,
сдача, часы, Problems, immutable closed snapshot и ранняя работа М6. М6 не выполняется
до №05. Старый Session/Cycle, генераторы и browser interview не возвращаются.
Подробный журнал, точные SHA/CI и локальные данные передачи — [STATE.md](STATE.md).

## Изменённые файлы

`Api/assessment/{passport,validation,runtime,storage,worker,clock,problems,routes}.py`
реализуют новый контракт. `Api/llm/priority.py` и gateway разделяют общую мощность.
`assessment_definitions/prompts/assessment_case/v1` содержит внешние инструкции
с manifest и checksum; AS фиксирует их тексты, версию и провайдера до первого вызова.
`web/js/screens/assessment-run.js` и существующий PromptLab/Problems — адаптеры UI;
Telegram вызывает тот же runtime. В `assessment-contract.md` описан HTTP/snapshot.

Удаление старого исполнителя и потребителей составляет основную часть diff:
AssessmentService, preparation queue, case_generation/interview mixins,
functional generation/Tester/Challenger/supplements/F-факты, старые turn planners,
Session-команды/QA, browser interview и их тесты. Авторские опубликованные источники,
хранимая история, read-only отчёты, M4, auth sessions, транспорт и расчёты сохранены.
Некоторые checksum-loaders старых пакетов остаются зависимостями публикации и
исторических читателей; они не генерируют и не проводят AS.

## Источники и решения

Вход: архив №03–07 v3, SHA-256 и прочитанные пути — [task04.md](task04.md).
Основание — прямое поручение владельца; базовый main `297215b9`, версия 2.2.1.
M1 v1.4 FROZEN/CURRENT=NO не переутверждается. PM-03 готовит/допускает AS,
PM-04 проводит и фиксирует факты; PM-05 получит closed-AS/1 в №05.
Новые цели, нормы оценивания, дополнительная оценочная ASK или authority fallback
не вводятся. Полные паспортные цели передаются в spec.body.

| Требование №04 | Реализация | Проверка |
| --- | --- | --- |
| Один body+items; полный паспорт/профиль, raw assistant и допуск | passport, validation, worker, llm_attempts | case_contract; runtime_db repair/context; stock gateway с подставным HTTP |
| Один исполнитель; фактические автор/аудитория/материалы | runtime + worker.director/character | SPEC.01 M03/M02, SPEC.02 адресные итоги, SPEC.03 private M04/fragment |
| Явная/частичная сдача; SPEC.08 по состоявшимся ответам | command/close_case/director | все девять сдач, два окончания SPEC.08, пустая сдача с partial draft |
| Immutable close и один ранний М6, независимое продвижение | storage triggers + close_case/advance | девять AS/девять M6, checksum, late raw-only, две вкладки/старая позиция |
| Общая очередь 1/2/3, без прерывания, один следующий AS | shared_slots + Dispatcher | unit priority concurrency/FIFO, HTTP single attempt, prefetch DB |
| Бюджет/календарь; отсутствие и объединение блокировок | clock intervals + expiry/sweeper | clock unit; отсутствие 10 минут, expiry partial, break/background, replay |
| Existing Problems; история и восстановимая доставка | outbox → preparation_observations/alarm | dedup, delivery fault/recovery, до/после closed snapshot, owner/superadmin HTTP |
| Обычный вход, тот же Assessment/AS/черновик | assigned Assessment + новый экран | assignment_db Specialist/STUD; browser widths/reload/submit; сохранённые БД №03 |

## Проверки (команда → результат)

Итоговые результаты, полный CI кандидата ef89b3f2 и ссылки на прогоны записаны в STATE.
Локальные backend, HTTP и integration используют только собственный PostgreSQL
localhost:55439 и временные test/pytest БД. Browser runtime проверяет реальный
HTTP/PG без внешнего LLM; fast lane подставляет синтетические HTTP-проекции.
Итоговый CI проверяет неизменяемый head PR на PostgreSQL 16.

## Непроверенное

Реальный внешний LLM не запускался: платный прогон не разрешён. Управляемый
provider и штатный gateway с mock HTTP проверяют контракт, не качество текста
реального провайдера и не методологическую валидность оценки. Новый prompt package
остаётся интеграционным draft; публикация официальной default configuration или
новой методологии не заявляется. Человеческое review пакета/результата требуется.

Общий TEST/production и реальные персональные данные не читались. Обезличенная
сверка прежних активных назначений согласована до №07. Deploy не запускался.
Интерпретация/оценивание М6, итоговый отчёт и приёмка №05–07 сюда не входят.

## Риски: конфиг / схема / деплой / безопасность / откат

Схема аддитивна: прежние таблицы/записи не удаляются, новый runtime имеет собственные
неизменяемые снимки. Связи с исходным опубликованным планом проверяются по checksum.
Преднамеренно сняты исполняемые Session endpoints; их GET-история сохраняется.
Откат приложения — предыдущий 2.2.0 с сохранением новых таблиц/данных и закрытыми
новыми маршрутами до повторного допуска; не запускать прежний Cycle вместо Assessment.

Автовыкладка отключена `&& false` до №07. Новых секретов/env/платных сервисов нет.
Долг общих М4/М6/М8 prompts не расширен и не объявлен погашенным. Полный CI и
человеческая приёмка конкретного PR обязательны; технический PASS не заменяет их.

## Следующий минимальный шаг

Ready PR #350 создан, полный CI кодового кандидата успешен. Получить review
владельца и зелёный CI финального коммита отчётности, выполнить порученный squash merge. Сохранить дерево и обе синтетические
БД для №05; №05 начинать только отдельной задачей от обновлённого main.

## Открытые вопросы (блокеры)

До слияния нужны успешные checks точного head и человеческая приёмка №04.
Дополнительных предметных решений для текущего контракта не требуется.
