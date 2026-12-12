# №07 · Технические event bindings и результат STUD на общем TEST

Актуальный итог №07: [report07-final.md](report07-final.md); ниже сохранён ход соответствующего этапа.

Исходный main8812f11a (принятая 2.2.5), рабочая ветка codex/p4k-226-07-bindings.
Источник/границы/откат — [task07-bindings.md](task07-bindings.md).
STUD завершён; №07 целиком пока НЕ PASS: Specialist остановлен на последнем Case.
Предлагаемый новый PATCH2.2.6 подготавливается как draft для совмещённого решения
владельца о номере и review; не выпускать до этого решения и полного CI.

## Связь источника, кода и проверки

Frozen generated_json/body/actors + body/events → execution_constraints точных
runtime-ID и привязок события → worker.context → прежняя строгая director validation.
Добавлены participant_id, recipient_ids и actor/audience/recipients каждого события.
Все значения технические либо напрямую взяты из того же frozen body; источник,
методология, prompt, actor/recipient самого ответа модели и snapshots не меняются.
Character видит прежний ограниченный контекст. Нормализатор reveal не расширен.

Регрессия CASE.SPEC.09 воспроизводит R_SPECIALIST вместо participant. Три исходных
невалидных ответа остаются rejected с AS_EVENT_BINDING_CHANGED, событие отсутствует.
Обычный retry получает точные frozen bindings; controlled provider возвращает
корректный participant, операция завершается. Сохранены raw rejected ответы,
тот же AS/input/generated checksum. Это проверка восстановления, не подмена адресата.

Адресный integration runtime19 PASS; backend1270 PASS; HTTP197 PASS.
Полный integration243 PASS, frontend300 PASS, lint/build PASS. Предлагаемая
2.2.6 подготовлена локально для review; Ready/full CI только после решения владельца.
Реальный вызов
нового исправления пока NOT_RUN — общий TEST остаётся на принятой 2.2.5.

## STUD: фактический TEST PASS

Assessment152c681f-8996-4e1b-b979-4aac29b72f4d, assignment53,
revision8d075223-721e-47fe-a7e1-f4d8f3dc8013,
report2635ae2d-3e37-4d43-9b6a-3575d2a44ad0.
Все 5 кейсов, 39/39 принятых пар М6, plan_completed=true. Фоновый М6 во время AS2,
сохранение draft/reentry/timer наблюдались. Штатный provider DeepSeek/deepseek-flash,
исходные sent/request_id/usage сохраняются на TEST; controlled gateway не включался.
Невалидные ответы модели и штатные retries не выдаются за first-pass успех.

Независимая read-only проверка точными Fraction подтвердила уровни → Indicator →
Component → Skill: 9 числовых индикаторов, 9 компонентов, 6 навыков; L0=6/L1=2/L2=1,
30 no_opportunity/insufficient_data исключены из числового среднего и сохранены
в основаниях/покрытии. Нулевых подстановок вместо отсутствующего результата нет.
Нового старого Cycle нет, старые calculation/c46 ссылки у нового результата NULL.
Первая диагностическая попытка read-only вызвала FOR UPDATE внутри m6.collection
и была отвергнута самой БД; проверка переписана на чистые SELECT без снятия READ ONLY.

Native browser непосредственно на TEST: 1440/390/320 PASS, radar points6 на desktop,
14 bars на mobile, горизонтального overflow нет, PDF200 на каждой ширине.
Cookie использован только на сервере и не экспортирован. Отдельно получен только
PDF собственного synthetic STUD после SQL-проверки exact namespace/email/name/org/
Assessment и native owner ACL; никакого state/token архива. Poppler: 6 A4 pages,
все страницы отрисованы и визуально проверены — читаемые подписи/текст/графики,
без clipping/overlap. Это безопасная альтернатива отклонённому экспорту токена,
а не обход отказа. Содержимое отчёта только новых synthetic субъектов.

## Остаток

Specialist6873c85b-be97-4850-8d5b-5651b86da862: 8/9 Case, 50/50 пар М6;
AS9 dialogue6 rejected attempts с неверным паспортным R_SPECIALIST.
После решения владельца о конкретном кандидате: Ready/full CI, merge/deploy,
штатный retry того же AS9, закрытие последнего Case, новые М6/Total/report/radar/PDF;
повторная сверка прежних historical checksums и окончательная запись STATE.
Откат к main8812f11a/2.2.5, миграций/новых программ/схемы нет.
