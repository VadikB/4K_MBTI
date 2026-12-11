# №07 · Приёмочный кандидат 2.2.4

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
