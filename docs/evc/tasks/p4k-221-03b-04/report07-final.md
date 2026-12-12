# №07 · Итог единой архитектуры и выпуска на общий TEST

Технический сквозной прогон Specialist и STUD завершён на штатной 2.2.6.
PR [#355](https://github.com/VadikB/4K_MBTI/pull/355), проверенный head
1ebb4a1ed2198796783600654f21695ea7fbdeb1, main
71cad2f779c9688c5f2525ff7694a434e92eba1f. CI48965444623,
Full48965444589 и штатная автовыкладка48966342577 — SUCCESS.
TEST HTTPS version2.2.6, readiness/database ready, llm_enabled=true,
gateway_mode=provider. Автовыкладка восстановлена и действует.
Машинная квитанция: [release07-receipt.json](release07-receipt.json).

## Причина адресации и сохранённая проверка

Владелец согласовал 2.2.6/дальнейшую приёмку конкретного head и поручил review,
полный CI, merge/deploy и продолжение существующего Specialist. Техническое review
проверило причину: director получал паспортный R_SPECIALIST при отсутствии явных
runtime recipient/actor/audience bindings в execution_constraints. Контекст теперь
передаёт participant_id, recipient_ids и точные actor/audience/recipients из той
же frozen AS. Исходные AS, prompts, события и ответы не переписываются.

Смысл guard сохранён: fixed требует точного адресата, actual — непустого допустимого
подмножества; отдельно остаются проверки автора, evidence, repeatability, transfer,
видимости и конца. R_SPECIALIST не преобразуется в participant в коде. Регрессия
сохраняет три rejected ответа, отсутствие события и восстановление через retry.
На TEST исходный work61f74c87-6ff9-4f9d-9871-6b1164d7911a принят на attempt7 —
первой попытке после нового контекста: raw recipient уже [participant],
wire_normalization=false, реальный provider request_id присутствует.

## Существующий Specialist сохранён и завершён

Assessment6873c85b-be97-4850-8d5b-5651b86da862, assignment52 продолжен штатным retry
в том же AS9 e3955f8d-8c18-4358-8e2b-c1ba74fa48c8. Восемь пройденных Case не
пересоздавались. До/после сверены прежние 8 закрытых AS, 50 принятых результатов
М6, 130 исходных попыток: ID/содержательные checksums/исходные responses неизменны.
Также совпадают профиль, план и input/generated checksums всех девяти AS.

Итог: 9/9 Case, 55/55 пар «конкретная AS × целевой IndicatorID», все work completed,
plan_completed=true; revision20c5424f-4ae7-4036-9507-4af67871f25e,
report1851c55e-8bcb-45dc-8e2f-9ff2cc6f4e3f. Descriptive ready/semantic accepted.
STUD остаётся в том же Assessment152c681f-8996-4e1b-b979-4aac29b72f4d,
assignment53: 5/5 Case, 39/39 М6, revision8d075223-721e-47fe-a7e1-f4d8f3dc8013,
report2635ae2d-3e37-4d43-9b6a-3575d2a44ad0, descriptive ready/semantic accepted.

## Штатный LLM, очередь, таймер, Problems и расчёт

На обоих synthetic путях используется реальный DeepSeek/deepseek-flash, без
controlled gateway: 138/76 сохранённых AS/М6 attempts имеют provider request_id,
sent/model/usage. Ошибки и retries сохранены; это итог с восстановлением, не
заявление first-pass успеха. Штатный сервис сформировал оба описательных отчёта
с принятой семантической проверкой.

В durable work подтверждены три приоритета: dialogue/character1,
prepare/review2, М6/report/technical retry3. М6 наблюдался во время AS2 обоих
Assessment. Draft/reentry/timer проверены на обоих; итоговое учитываемое время
13/11 секунд при бюджетах7200/3600. Длительное ожидание LLM/восстановления не
списано как работа участника. События Problems доставлены в штатный реестр:
17 Specialist и 6 STUD, delivered_revision=revision, last_error NULL.

Независимый read-only Fraction-пересчёт совпал с Total по порядку
Indicator → Component → Skill, с равным весом всех принятых L0–L3 одного IndicatorID.
Specialist: 22 уровневых наблюдения (L0=6/L1=11/L2=5), 20 числовых индикаторов,
17 компонентов/12 навыков; 33 нечисловых исхода исключены из среднего.
STUD: 9 уровневых наблюдений (L0=6/L1=2/L2=1), 9 индикаторов/9 компонентов/6 навыков;
30 нечисловых исходов исключены. Основания/покрытие сохранены, L0 учитывается как0.
Новые результаты не имеют старого Cycle/calculation/c46 источника.

## UI, PDF, публикация и история

Native browser непосредственно на TEST2.2.6: оба отчёта 1440/390/320 PASS;
radar12/6 points на desktop, mobile14 bars, горизонтального overflow нет,
PDF200 на каждой ширине. Оба PDF — 6 A4 страниц; все 12 страниц отрисованы Poppler
и визуально проверены, текст/графики читаются, clipping/overlap отсутствуют.
Токены использованы только на TEST. Отдельно получены только PDF новых synthetic
субъектов после exact SQL namespace/email/name/org/Assessment и native owner ACL.

Specialist2.3 опубликован штатной TEST-командой: ID7/checksum
d1889c9be34a51c1b6caad840a03f3c7cd7d38274db0a3ffc929023d6f6751b8.
STUD1.0 ID4/checksum b449ddf479a1b7f0a776085a55370c9c63f888406366613370283668f8535814
подтверждён существующим. Оба published/readback сохранены; уже опубликованные
версии не редактировались. Реальные прежние организации/назначения не перепривязаны.

Финальная read-only сверка: прежние 16 assignment refs/statuses неизменны;
14 Cycle target/manifest, 13 AS snapshot, 6 result revision и 4 report checksums
совпадают с исходными. Все девять прежних незавершённых назначений оставлены
историей по решению владельца. Старый исполнитель не восстанавливался;
retirement/HTTP проверки входят в полный backend/CI. Шесть созданных тестовых
web-сессий закрыты; credential-поля private state очищены. Новые synthetic
назначения, материалы, результаты, попытки и отчёты сохранены.

## Проверки и передача

Код: backend1270, integration243, HTTP197, frontend300 PASS;
ready:prepare2.2.6, lint/build, release/artifact guards PASS; полный CI точного
head и deploy SUCCESS. Источники/архив v3/границы/предыдущие сбои и решения —
[task07.md](task07.md), [task07-reveal.md](task07-reveal.md),
[task07-bindings.md](task07-bindings.md) и промежуточные отчёты.
Эта запись фиксирует факты принятого выпуска; runtime/методология/версия не меняются.
Для документального receipt выполняется отдельный обязательный CI перед слиянием.
Откат приложения — прежняя принятая 2.2.5 main8812f11a с сохранением новых данных;
у выпуска нет разрушающей миграции. Production/pilot не затрагивались.
Рабочее дерево сохраняется для передачи/восстановления; снятие без согласия не выполняется.
