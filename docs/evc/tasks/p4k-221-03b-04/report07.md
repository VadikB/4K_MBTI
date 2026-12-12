# №07 · Приёмочный кандидат 2.2.4

Актуальный итог №07: [report07-final.md](report07-final.md); ниже сохранён ход соответствующего этапа.

Статус: локальная проверка кандидата; PR/CI/приёмка/общий TEST ещё не завершены.
База d931b3d35672aa078a80edf142bdf1a6cce17f2f, ветка codex/p4k-224-07.
Источники/полномочия/границы/откат — task07.md; методология не переопределялась.

## Реализация и связь с проверками

- Один Assessment из №03–06 остаётся единственным исполнительным механизмом.
  Удалены остаточные writers прежних drafts, bind_role_profile_to_session,
  schedule_context_replacement и его binding query. Исторические таблицы/записи,
  owner-scoped чтение, общие роли/Problems/отчёт сохранены. Старые GET history не
  разрешают продолжение оценки. M8 cycle_id остаётся публичным alias UUID Assessment.
  Старые M8 readers/коррекции сохранённых отчётов не являются планировщиком оценки.
- По реальным отказам LLM добавлен draft prompt assessment-case 1.1.0 в v2;
  v1 неизменён. Новые AS закрепляют v2, начатые AS продолжают свой snapshot.
  Технические constraints и причина отклонения передаются в повтор того же шага:
  реальные ID адресатов, уже ответившие персонажи, пустые fragments для reveal.
  Предметные условия события/конца и строгие guards не ослаблены.
- М6 восстанавливает только координаты единственной дословной цитаты в указанной
  реальной реплике участника. Не меняет цитату, автора, IndicatorID, opportunity,
  level или rationale. Неоднозначные/чужие цитаты отклоняются. Координаты модели
  и восстановленные позиции сохранены в fragment_alignment. Raw ответы immutable.
- Superadmin POST /users/assessment/{id}/m6/{work}/revalidate проверяет последний
  фактический ответ этой работы на том же frozen input, без нового LLM-запроса.
  Проверка всех семантических guards обязательна. Повторная validation attempt
  с accepted_response_ref/replay.network_call=false не считается новым вызовом.
  Нельзя заменить уже принятый результат или выбрать удобный уровень из попыток.
- Исправлено зависание общего пула при двух AS: очередь БД и FIFO пула могут иметь
  разный порядок после разблокирования очередной пары AS1 при ожидающей AS2.
  Dispatcher продолжает поиск доступного ticket, сохраняя приоритеты 1→2→3.
  Регрессия test_assessment_dispatch_order воспроизводит исходный deadlock.
- release_specialist_test — offline preview по умолчанию, явный publish только
  из установленного Linux TEST checkout с guard origin/database/loopback из
  действующей команды STUD. Штатный lifecycle №03, все 9 repository passports,
  опубликованные точные М2 и роль; immutable readback, повторяемость. Никакой
  публикации при отсутствующих зависимостях или изменении опубликованной версии.
- assessment_test_inventory — отдельная read-only сверка без users/анкет/диалогов:
  счётчики, технические Cycle refs, хешированные assignment refs. Незавершённые
  прежние исполнения требуют решения владельца до переключения; перенос не выполнен.

## Штатный LLM, только owned synthetic данные

assessment_release_acceptance.py проходит публикацию, выбор суперадмином,
подключение, обычное назначение, M4, подготовку первой/следующей AS, черновик,
возврат, таймер, диалог, частичную сдачу, фоновый М6 во время AS2, finish,
Total, штатный отчёт и PDF через native HTTP/auth/PG/main startup.
Платный прогон ограничен двумя предъявленными AS на программу; полный маршрут
9/5 и варианты используют контролируемые доказательства №03–06 + регрессии №07.
Это не заявление о платном прохождении всех 9/5 кейсов или валидности методологии.

| Программа | Assessment | М6 | Ревизия / отчёт |
| --- | --- | --- | --- |
| Specialist 2.3 | 7718db68-f77e-484c-9d15-4cdd7d0984b7 | 13/13 | c6d5b8cd-50b7-4264-9b7d-4f890687d8d7 / da3cf72e-a377-416e-a501-b35132dfece2 |
| STUD 1.0 | 468c400d-62d2-49ec-a421-b2daa1c0df64 | 15/15 | 5db2cc04-7df0-40bf-8479-6a03a7708509 / 951932ab-6f36-44a7-a299-b9320f02a216 |

Реальный DeepSeek deepseek-flash, сохранены sent/response/model/request_id/usage.
Specialist: 42 фактических вызова в assessment_llm_attempts + 4 offline validation;
STUD: 28 фактических вызовов. Два вызова штатного descriptive report на каждую
программу фиксируются отдельно сервисом отчёта, не включены в эти 42/28.
Старые отказы не скрыты: Specialist 5 source pointer, 2 audience, 3 duplicate
character, 12 quote offsets, 1 output schema; STUD 3 reveal binding.
Первая seed-попытка Specialist остановилась до LLM из-за конфигурации synthetic
superadmin email. До исправления STUD queue прогон прерван без активного LLM,
тот же DB/Assessment продолжен; уже принятые пары не пересчитывались.

Приватные evidence dirs (0700), токены только state.json (0600), в Git их нет:
/private/tmp/p4k07-real-specialist-b и /private/tmp/p4k07-real-student.
Recording SHA256 соответственно:
f2e9e1d1bf6a2f3c6ebedc7925526a4e73da0bf08abb963551457ede54599b10,
2b0a63e72dc8b84abe488c3fe602eb5ab4e0f32b29a6b46dde179254981620d4.
Owned DB product4k_pytest_0630cfae07fa41028bd7b3c7ca1e4660 и
product4k_pytest_0530aeff72f1492b87d7b8fe1a204ff9 сохранены для проверки.
Новые browser screenshots/report PDFs относятся к тем же сохранённым отчётам,
без HTTP mocks и повторного LLM; ширины 1440/390/320.

## Оставшиеся gates и передача

Полный backend/HTTP/integration, frontend и browser кандидата проверяются отдельно;
предварительные адресные PASS не заменяют итоговый набор. CI и человеческая приёмка
обязательны. Автовыкладка пока отключена. Автоматический approval review отклонил
преждевременную подготовку с включённым deploy; изменение workflow отменено.
Включение выполняется после приёмки и успешного CI, затем CI нового head и merge.

Общий TEST HTTPS отвечает 2.1.124. Указанный владельцем SSH key/IP использован,
но сервер не отдаёт SSH banner до авторизации. Remote команды не выполнялись,
сверка назначений, backup/deploy, публикация/readback и native TEST smoke NOT_RUN.
Владельцу передан запрос восстановить SSH/дать работающий маршрут; этот gate
нельзя заменить локальной synthetic БД, HTTP health или зелёным CI.

Дополнение аудита: старый scripts/release_specialist_pilot.py больше не содержит
publication/build_plan/main и исполняемого старого конструктора каталога. Оставлено
только checksum-проверяемое чтение прежнего frozen release; текущая TEST-команда
выбирает точный принятый Specialist 2.2 как baseline, проверяет его опубликованные
М2/роль и сохраняет продуктовое имя вместо технического имени QA-конфигурации.
ranked_route остаётся чистой проверкой опубликованных источников STUD, не runner.
Исторический answer-status больше не берёт старые Cycle/AS orchestration locks;
проверки сохраняют факты принятого ответа/ownership, проверяя именно read-only режим.

Inventory дополнен только техническими refs опубликованных программ/версий/
checksums и bindings config/role. Любой прежний Cycle без calculated и активное
назначение без нового Assessment либо завершённого старого результата требуют
отдельного решения владельца; нет автоматической миграции по одному совпадению роли.
Регрессия не допускает SELECT * / users / email / answers/history JSON.

## Итоговый локальный кандидат · 12.12.2026

Кодовая точка 2f6e4104de3a243f76c59bdf70eacf73374713bd, версия 2.2.4.
Последующее дополнение содержит только acceptance tests и этот отчёт/STATE;
основа исполнения после этой кодовой точки не менялась.

| Проверка | Фактический результат | Evidence |
| --- | --- | --- |
| `PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0 STAND_ADMIN_URL=<owned localhost postgres> npm run test:backend` | 1261 PASS | /private/tmp/p4k07-backend-candidate.log |
| `TEST_DATABASE_URL=<isolated test> STAND_ADMIN_URL=<owned localhost postgres> npm run test:backend:integration` | 240 PASS, без skips | /private/tmp/p4k07-integration-final.log |
| `npm run test:backend:http` | 195 PASS + 2 адресных PASS нового revalidate ACL | /private/tmp/p4k07-http.log; p4k07-revalidation-http.log |
| Полные маршруты STUD5 и Specialist9 до штатного отчёта/PDF | 2 PASS, новые дополненные acceptance tests | /private/tmp/p4k07-complete-routes.log |
| `npm run lint:js`; `node --test tests/frontend/*.test.mjs` | PASS; 300 PASS | native tool receipt |
| `npm run build:web`; `git diff --exit-code -- web/dist` | PASS, сборка совпала | native tool receipt |
| Playwright assessment-run/runtime/path29-participant | 8 PASS | /private/tmp/p4k07-browser-regression.log |
| Native отчёты сохранённых real LLM Specialist/STUD, 1440/390/320 | 6 viewport PASS; radar 4/3 точки, mobile 14 шкал; PDF HTTP 200 | private browser-summary.json каждого owned прогона |
| PDF Poppler + визуальный просмотр | оба A4 по 5 страниц, без наложений/обрезаний/пустых glyphs | private pdf-page-1..5.png / pdf-contact.png |
| Независимые Fraction средние по accepted М6 | PASS обе программы; L0 Specialist включён как 0 | private numeric-recheck.json |
| Ready preflight 2.2.4 / release gate / artifact guard / diff-check | PASS | /private/tmp/p4k07-final-ready.log; native tool receipt |

Полный Specialist: 9 закрытых AS, 55 принятых пар, 39 IndicatorID, SPEC.06=5;
полный STUD: 5 закрытых AS, все цели собственного сохранённого маршрута.
Оба используют новый Total и штатный report/PDF без m5_cycles/m6_cycle_calculations.
Эти controlled прогоны подтверждают полный путь, не качество методологии/LLM.

Ранние FAIL не скрыты: integration 6 FAIL/6 skipped без STAND_ADMIN_URL; повтор
с явно заданным maintenance URL — 240 PASS. Backend без доступа к ps был прерван;
повтор с нужными правами выявил только 5 прежних ожиданий Cycle locks в readback.
Они заменены read-only ожиданием (остальные проверки сохранены); окончательный
полный backend — 1261 PASS. Подставной seed, paid технические отказы/повторы и
временное зависание STUD queue описаны выше; первоначальный PASS не заявляется.

В real LLM recording поле code_sha обозначает тогдашний HEAD d931b3d3: вызовы
выполнялись на рабочем patch до первого коммита №07. Это не доказательство
исполнения неизменённого main. Frozen prompts/входы/попытки/ответы сохранены;
исправления подтверждены текущими регрессиями, итоговый native UI — 2.2.4.
Ref текущего prompt 1.1.0: 29b8af0ae242516c967a6caccea802a72ef95c8ca00202ad91f01a89a7d6d9c9.
v1 не изменён. Новых методологических решений и fallback не вводилось.

Повторный SSH с данным владельцем mws_key к 178.236.26.203:22 снова завершился
banner timeout до auth. Remote SHA/назначения/публикация не прочитаны и не изменены.
Приёмка/CI/merge/restore deploy/общий TEST — отдельные оставшиеся gates.

Ready [PR #353](https://github.com/VadikB/4K_MBTI/pull/353), первоначальный кодовый
head 70b7312dfa5287e17ace43874acdcb2e0aa6a737. После этой точки меняются только
PR/STATE receipts. [Проверки актуального head](https://github.com/VadikB/4K_MBTI/pull/353/checks)
обязательны перед merge; CI прежнего SHA не подменяет текущий. Независимые
незавершённые gates — человеческая приёмка и read-only TEST inventory через
работающий SSH. Автовыкладка остаётся выключенной; данные TEST не изменены.

Полный CI head 19acfc32e128b40b28c7f8f98542bc3d2a743bb5:
[CI](https://github.com/VadikB/4K_MBTI/actions/runs/48875977210) SUCCESS и
[Full verification](https://github.com/VadikB/4K_MBTI/actions/runs/48875977220) SUCCESS,
включая итоговый full-verification. PR deploy-test ожидаемо SKIPPED.
Последующий документационный head требует своих обязательных checks; status
проверяется по PR checks, без переноса PASS на другой SHA.

Операторская сверка не сводится к switch_gate скрипта: он описывает Cycle и
назначения. Отдельно проверить агрегированные legacy Session статусы, историю и
при незавершённых Session получить хешированные refs для решения владельца.
Никакая synthetic проверка или отсутствие Cycle не заменяет эту часть сверки.
Частная recovery копия — /private/tmp/p4k07-review-archive-k9nd9r4r, проверена
по SHA256; worktree и локальные/удалённые ветки сохранены для открытого выпуска.

## Фактический TEST inventory · 12.12.2026

SSH с ожиданием banner до 45 секунд успешно выполнен; прежний blocker доступа
снят. TEST main=9ec43e8e4cdd802d59374971759564c64f82f019, checkout чистый,
сервис active/running; sudo read-only check успешен. Проверенные legacy queues
имеют только completed/failed/applied. Данных/конфигурации/кода сервера не меняли.

READ ONLY metadata: 16 назначений (15 active / 1 revoked), 14 Cycle
(6 calculated / 6 prepared / 2 collection_closed), 14 Cycle Session, 13 AS,
0 user_sessions; сохранены checksums 14 Cycle, 13 AS, 6 revisions, 4 reports.
Имен, email, анкет, текста профилей/ответов/диалогов и секретов не читали.
9 active назначений требуют решения: 7 неначатых (5 prepared без AS/started_at,
2 без Cycle), 2 закрыли сбор по прежним AS, но старый расчёт не завершён.
Для последних двух сохранены 3 AS старых версий / 4 participant turns, без чтения
текстов. Один дополнительный prepared Cycle уже revoked и не является действующим.

Owner disposition запрошена, ответа пока нет. Варианты: оставить все 9 только
историей, сохранив все ID/статусы/данные без автопереноса/новых назначений, либо
сначала реализовать согласованный перенос 7 неначатых с сохранением идентичности,
а 2 с материалом оставить историей. Не выдавать новую AS за старую, не обходить
ASSIGNMENT_ALREADY_STARTED, не считать неизвестный ответ согласованием.
Refs и детали сохранены в /private/tmp/p4k07-test-inventory-summary.md;
SHA исходных metadata указаны в STATE. Remote deploy ожидает это решение и
человеческую приёмку. Штатный merge/deploy/publish ранее поручены, нового допуска
на эти действия не запрашивали.

CI a20db954:
[CI 48878180409](https://github.com/VadikB/4K_MBTI/actions/runs/48878180409) SUCCESS,
[Full verification 48878180398](https://github.com/VadikB/4K_MBTI/actions/runs/48878180398) SUCCESS.
Эта последующая запись меняет только отчёт/STATE; финальный head проверяется своим CI.

## Решение владельца по данным · 12.12.2026

Владелец прямо согласовал оставить все девять прежних назначений историей,
сохранив собранные материалы, результаты и существующие отчёты. Никакого переноса,
отмены или автоматической замены этих назначений. Их IDs/статусы/снимки/история
не переписываются; после выкладки проверить сохранённые checksums. Для сквозного
прогона создать новые synthetic назначения, как прямо поручено владельцем.
Данные больше не блокируют переключение. Остаются приёмка №07, CI последнего head,
восстановление workflow после этих gates и фактический выпуск/публикация на TEST.

Head d8d2b2b4 полностью проверен:
[CI48881053027](https://github.com/VadikB/4K_MBTI/actions/runs/48881053027) SUCCESS,
[Full48881052943](https://github.com/VadikB/4K_MBTI/actions/runs/48881052943) SUCCESS.
Текущая запись — только решение/receipt; проверенный исполняемый код не меняется.

## Приёмка кандидата и восстановление release workflow

Владелец явно подтвердил review/приёмку PR #353 head 55d62310, полный CI которого
SUCCESS (CI48886924153 / Full48886924155). Прямо разрешены восстановление штатной
автовыкладки, CI итогового head, merge, TEST, публикация и новые назначения.
В workflow снят только временный `&& false` и актуализирован комментарий;
проверки целевого main SHA, release, host key и rollback не ослабляются.
Итоговый head проверяется полным CI до merge; прежний PASS не присваивается ему.

## Фактическое продвижение на TEST 12.12.2026

Человеческая приёмка head55d62310 получена. В итоговом head466be39b восстановлено
только штатное условие deploy-test; 36 deploy-regressions и полный CI
48894487146/48894487150 SUCCESS. PR #353 squash-merged в main d2735a8f;
штатный deploy48896073729 SUCCESS. HTTPS version=2.2.4/readiness=ready,
LLM enabled, gateway_mode=provider. Specialist2.3 опубликован ID7/readback PASS;
STUD1.0 ID4 подтверждён существующим. Квитанции SHA256:
Specialist 5b82e1a1e84aa044e91033d8f8058e4a501f9d66ee55b6873817c6169bd461e7;
STUD 122be11ff981a093c92a8ce8c1990e7da26f2f3857facdc5baa162c1246f7ee9.

Read-only сверка после выкладки: все исходные 16 assignment refs/statuses и
14 Cycle/13 AS/6 result revision/4 report checksums совпадают; количество старых
Cycle/CycleSession/AS/results/reports неизменно. Девять старых назначений сохранены
историей согласно решению владельца. Старый исполнитель не восстанавливался.

Новые synthetic назначения реально используют штатный DeepSeek deepseek-flash.
Specialist завершил 5 из 9 AS; STUD начал 1 из 5. Draft/reentry/timer и М6 во время
AS2 Specialist наблюдались. Полный TEST E2E НЕ PASS: стабильный отказ dialogue
AS_REVEAL_BINDING_CHANGED на Specialist AS6/STUD AS1 сохранился после одного retry
(по 6 исходных provider attempts). Материалы, ответы, проблемы и неуспешные
попытки сохранены. Следующая работа — адресное wire-исправление по
[task07-reveal.md](task07-reveal.md), новое review/CI и продолжение тех же назначений.
Пока нет результата всех кейсов, нового Total/report/radar/PDF общего TEST;
ранее принятые owned-local результаты не выдаются за этот TEST-прогон.
