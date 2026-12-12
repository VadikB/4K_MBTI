# №07 · Адресное исправление reveal: локальный результат

Актуальный итог №07: [report07-final.md](report07-final.md); ниже сохранён ход соответствующего этапа.

Код сохранён в 4f96d108, ветка codex/p4k-225-07-reveal от main d2735a8f.
Владелец отдельно согласовал PATCH2.2.5; штатная ready:prepare выполнена
от актуального main. Кандидат подготовлен для нового человеческого review и CI.
Фактический общий TEST остаётся на успешно выложенной 2.2.4.
Основание и источники: [task07-reveal.md](task07-reveal.md),
общий ход: [STATE.md](STATE.md), выпуск: [report07.md](report07.md).

## Реализация и связь с контрактом

Закреплённая AS/body/events определяет reveal items; material history той же AS
определяет уже состоявшееся предъявление. Api/assessment/reveal_wire.py принимает
только точное дублирование полного frozen item в fragments и пропуск уже полностью
предъявленного item. При пропуске проверяются все адресаты и автор; частичная,
изменённая либо отсутствующая выдача не подходит. Transfer не нормализуется.
worker.process применяет это перед прежним director, который по-прежнему проверяет
событие, автора, аудиторию, основание, repeatability, конец и запрет новой выдачи
после конца. Input/generated/plan/prompt не меняются. Исходный provider content
в assessment_llm_attempts сохранён; wire_normalization содержит отдельный аудит.
Новые предметные правила, prompts, fallback и старый исполнитель не добавлены.

## Проверки

- git diff --check и scripts/check_run_artifacts.py --base origin/main — PASS.
- Адресные unit tests/unit/test_assessment_reveal_wire.py — 9 PASS, включая
  hidden/partial/changed delivery, partial/changed fragments, transfer, foreign
  и duplicate item; входной ответ не мутирует, повторная канонизация идемпотентна.
- Полный backend с PYTHON_DOTENV_DISABLED=1/DB_POOL_MIN_SIZE=0,
  `pytest -m 'not integration and not e2e and not llm' -q` — 1270 PASS.
  Первый ограниченный sandbox-прогон: 1261 PASS/9 FAIL, все девять из-за
  PermissionError(ps) в synthetic_limits. Повтор с доступом к собственным
  процессам целиком PASS; правила тестов не ослаблялись.
- `pytest --run-integration -m integration -q` — 242 PASS, без skips,
  PostgreSQL15 localhost:55439, изолированные test/pytest DB. Первоначальный
  адресный запуск 17 PASS/1 FAIL: новая синтетическая fixture имела пустые
  исходные event items, поэтому не воспроизводила пропуск. Fixture уточнена
  до канонического reveal из трёх уже выданных items; полный набор PASS.
  Реальная цепочка command → queue → controlled provider → attempt → history
  проверяет неизменность frozen checksums, сохранность raw content и аудит.
- `pytest -m e2e tests/e2e -q` — 197 PASS, изолированный PostgreSQL,
  native HTTP/auth/Assessment-контракты; внешнего LLM в автотестах нет.
- На сохранённых собственных synthetic TEST-ответах проверена только wire-форма
  офлайн: 3 события Specialist/2 STUD приводятся к точным frozen bindings,
  raw content неизменен, сетевых вызовов 0. Это не live-runtime/TEST E2E PASS.
- Release gate точного рабочего коммита ожидаемо блокирует продвижение:
  `Product changed but release version remains 2.2.4`. Первоначально номер не менялся
  без ответа владельца. После отдельного согласования подготовлена 2.2.5;
  итоговый release gate проверяется после коммита кандидата.
- Полный CI исправления запускается после Ready, повторный TEST E2E — NOT_RUN
  до review/CI/merge и штатной выкладки. JS/UI не менялись; frontend/browser выполняются
  штатным CI готового кандидата. Предыдущий продуктовый CI не заменяет новый.

После подготовки 2.2.5: ready:prepare/build PASS, lint:js PASS, frontend300 PASS.
Backend/integration/HTTP проверяют неизменённый код 4f96d108; release diff добавляет
версию и воспроизводимую сборку. Полный CI проверяет итоговый head целиком.

## Остаток и восстановление

Версия 2.2.5 согласована, PATCH подготовлен. Далее полный CI точного head,
человеческое review исправления, squash merge, штатный TEST deploy. Продолжить
те же новые назначения с сохранёнными AS/ответами/неуспешными попытками; не создавать
новые вместо зависших. Довести все 9/5 кейсов, М6/Total/report/radar/PDF и сверить
старые checksums ещё раз. Отдельная невалидная пара М6 Specialist повторена через
штатный superadmin retry и принята на пятой исходной попытке (после трёх
отклонённых до retry): state=completed/error_code=null. Первые пять закрытых AS
имеют 35 принятых пар М6. Семантика результата вручную не редактировалась.

Пути приватных материалов: /private/tmp/p4k07-shared-specialist и
/private/tmp/p4k07-shared-student; remote
/home/vadim_bogachev/evidence/p4k07-release-224-20261212. Только новые synthetic
данные, credentials не входят в Git/отчёт. Откат приложения к d2735a8f (2.2.4),
схема не менялась. Дерево остаётся нужно активной задаче, не удаляется.
