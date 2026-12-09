# Agent4K

Сервис оценки 4К-компетенций через персонализированное кейсовое интервью. Пользователь проходит ассессмент, система подбирает кейсы под роль и контекст, оценивает ответы, формирует отчет и административную аналитику по организациям.

## Текущее состояние

- Backend: `FastAPI`, `PostgreSQL`.
- Frontend: plain `HTML/CSS/JavaScript`, сборка в `web/dist`.
- Авторизация: рабочий email, подтверждение адреса, пароль и восстановление через почту.
- Роли доступа: суперадмин, администратор организации, участник организации.
- Организации: создание, домены, админы, участники, CSV-импорт участников.
- Оценивание: персонализированные кейсы, диалоговый режим, таймеры, авто/ручное завершение кейсов.
- Отчеты: пользовательский отчет, админские детальные отчеты, PDF/ZIP exports.
- Регрессионные тесты в суперадминке: быстрый smoke и полный assessment-прогон.

## Репозиторий и ветки

Основной репозиторий:

```bash
git clone https://github.com/VadikB/Agent4K.git
cd Agent4K
```

Рабочая схема:

- `main` — основная ветка разработки и деплоя.
- `dev/andrey` — ветка Андрея, синхронизируется с `main` по договоренности.
- Серверный проект подтягивает `main`.

Перед началом работы:

```bash
git checkout main
git pull --ff-only
```

## Версионирование

Версия приложения увеличивается один раз при подготовке кандидата для
тестового контура, а не на каждый рабочий коммит. Командный Git-процесс,
правила Pull Request и продвижения между контурами описаны в
`CONTRIBUTING.md`.

Один раз после клонирования включите git hooks:

```bash
./scripts/setup_git_hooks.sh
```

После этого `git commit` проверяет формат staged diff и отклоняет попадание
собранного `web/dist` в индекс.

Каноническая подготовка PATCH-кандидата перед `Ready for review` сначала обновляет
`origin/main` и остановится, если рабочая ветка основана на устаревшем commit:

```bash
npm run ready:prepare -- --candidate 2.0.53
```

Команда назначает версию и пересобирает frontend. Отдельно запускать другой bump
для того же релиза нельзя. После удалённого merge обновите локальный `main` через
`git switch main && git pull --ff-only`.

После деплоя версии нужен рестарт backend-процесса, потому что `/users/version` читает версию из `pyproject.toml` и кеширует ее в процессе приложения.

## Сборка frontend

Используйте Node 22 и зависимости из `package-lock.json`. После клонирования
или изменения lock-файла:

```bash
npm ci --include=dev
npm run build:web
```

Сборка создаёт отсутствующий `web/dist`. После изменений в `web/js` повторите
`npm run build:web`. Для запуска с пересборкой при изменениях используйте
`npm run dev:web`. Читать документацию и исходные материалы можно без Node.

## Локальный запуск

### 1. Виртуальное окружение

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Настройка `.env`

Можно начать с шаблона:

```bash
cp .env.local.example .env
```

Ключевые параметры:

```env
DB_HOST=127.0.0.1
DB_PORT=5432
DB_NAME=agent4k
DB_USER=app_user
DB_PASSWORD=...

DEEPSEEK_API_KEYS=key_1,key_2,key_3
DEEPSEEK_BASE_URL=...
DEEPSEEK_MAX_CONCURRENCY=10
DEEPSEEK_QUEUE_TIMEOUT_SECONDS=30
ASSESSMENT_UNIVERSAL_LLM_ENABLED=false
ASSESSMENT_UNIVERSAL_LLM_SHADOW_ENABLED=false
ASSESSMENT_INDICATOR_SHADOW_ENABLED=false
ASSESSMENT_PREPARATION_MAX_CONCURRENCY=2
ASSESSMENT_PREPARATION_QUEUE_TIMEOUT_SECONDS=10
ASSESSMENT_QUEUE_WORKER_THREADS=1
ASSESSMENT_QUEUE_POLL_INTERVAL_SECONDS=1
ASSESSMENT_QUEUE_LEASE_TIMEOUT_SECONDS=900
ASSESSMENT_QUEUE_MAX_ATTEMPTS=3
ASSESSMENT_EQUIVALENT_GENERATION_LEASE_SECONDS=120
ASSESSMENT_EQUIVALENT_GENERATION_MAX_ATTEMPTS=3
ASSESSMENT_QUEUE_RETENTION_HOURS=168
ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED=false
CASE_SET_REUSE_MODE=off
CASE_SET_REUSE_MIN_SCORE=0.88
CASE_SET_REUSE_MAX_AGE_DAYS=90
CASE_SET_REUSE_CANDIDATE_LIMIT=100

DB_POOL_MIN_SIZE=1
DB_POOL_MAX_SIZE=15
DB_POOL_TIMEOUT_SECONDS=10

SUPERADMIN_EMAILS=your@email

APP_BASE_URL=https://app.example.com
AUTH_MAGIC_LINK_DEV_MODE=false
AUTH_EMAIL_VERIFICATION_REQUIRED=true
AUTH_PASSWORD_RESET_ENABLED=true
AUTH_ACTION_TOKEN_TTL_MINUTES=30
AUTH_SESSION_SECURE_COOKIE=true
EMAIL_PROVIDER=postmark
POSTMARK_SERVER_TOKEN=...

```

`SUPERADMIN_EMAILS` задает суперадминов через email. Несколько адресов можно перечислить через запятую или точку с запятой.

В production `AUTH_MAGIC_LINK_DEV_MODE` должен быть `false`: новый пользователь
сначала получает одноразовую ссылку подтверждения email и только после нее задает
пароль. Ссылка восстановления также одноразовая; после смены пароля все активные
сессии пользователя отзываются. `APP_BASE_URL` должен указывать на публичный HTTPS
адрес приложения, а `AUTH_SESSION_SECURE_COOKIE` — быть `true`.

`DEEPSEEK_API_KEYS` задает пул ключей через запятую. Клиент равномерно
распределяет разные пользовательские сессии по пулу и при ошибке автоматически
пробует следующий ключ. Для обратной совместимости поддерживаются
`DEEPSEEK_API_KEY`, `DEEPSEEK_API_KEY_2` и `DEEPSEEK_API_KEY_3`; дубликаты
удаляются автоматически.

Модель выбирает версионируемый provider contract, а не `.env`. Для нового вызова
без явной operation используется проверенный
`assessment_definitions/providers/deepseek/v1/manifest.json`; для начатого прогона —
модель сохранённой operation/snapshot. `.env` предоставляет credentials, сетевую
инфраструктуру и concurrency, но не переопределяет модель. Старая переменная
`DEEPSEEK_MODEL` игнорируется; удалять или «исправлять» её в рабочем `.env` для
применения этого правила не требуется. Недоступный обязательный контракт даёт
ошибку без встроенного/env fallback. Это разделение не публикует draft-пакеты
и не меняет snapshots уже начатых оценок.

Бесплатный preflight runner сохраняет эффективную модель, источник, версию и checksum
контракта; для legacy env-переменной — только признак присутствия/игнорирования,
без её значения. READY не означает успешный платный LLM или полный PATH.

`DEEPSEEK_MAX_CONCURRENCY` ограничивает число одновременных LLM-запросов
в одном API worker-процессе. Для production-конфигурации из четырех workers
рекомендуется значение `3`, чтобы суммарно выполнять не более 12 LLM-запросов.
`DB_POOL_MAX_SIZE=15` при четырех workers ограничивает приложение 60
соединениями PostgreSQL и оставляет запас для административных операций.
`ASSESSMENT_UNIVERSAL_LLM_ENABLED` — аварийный kill switch универсальных
оценочных агентов. По умолчанию и в production он должен оставаться `false`;
включение имеет эффект только для опубликованных AgentDefinition с
`runtime.mode=universal_llm`. Legacy-агенты от этого флага не зависят.
`ASSESSMENT_UNIVERSAL_LLM_SHADOW_ENABLED` отдельно разрешает только shadow-запуск;
он требует также включённый universal switch и frozen `shadow_evaluation` в
методологии. Shadow никогда не заменяет официальный результат.
`ASSESSMENT_INDICATOR_SHADOW_ENABLED` отдельно разрешает contract-v2 shadow для
методологии с Indicators. По умолчанию он выключен и не меняет официальный
skill-level результат или отчёт.
`ASSESSMENT_PREPARATION_MAX_CONCURRENCY` отдельно ограничивает тяжелую
персонализацию новых сессий, чтобы массовый старт не занял все LLM-слоты.
Перед каждым сетевым запросом к DeepSeek активная транзакция фиксируется,
а PostgreSQL connection возвращается в пул. После ответа следующий SQL-запрос
автоматически получает connection заново. Поэтому длительное ожидание LLM
не уменьшает доступную емкость пула соединений.

Подготовка assessment-сессий выполняется через постоянную очередь
`assessment_preparation_jobs` в PostgreSQL. POST `/users/{user_id}/assessment/start`
возвращает `202 Accepted` и `operation_id`, а результат читается через
`/users/assessment/preparation/{operation_id}`. Несколько API workers атомарно
забирают задания через `FOR UPDATE SKIP LOCKED`. Если процесс завершился во
время подготовки, lease истечет и задание вернется в очередь. Временные ошибки
повторяются с экспоненциальной задержкой до `ASSESSMENT_QUEUE_MAX_ATTEMPTS`.

### 3. База данных

Для локальной разработки используйте актуальный дамп или пустую БД с нужными справочниками и методологией.

Пример восстановления:

```bash
pg_restore -h localhost -p 5432 -U app_user -d agent4k dump_file.dump
```

### 4. Backend

```bash
npm ci --include=dev
npm run start:web
```

`npm run start:web` сначала собирает frontend и запускает приложение
на http://127.0.0.1:18000. Для локального синтетического просмотра отчётов
методологом или продуктологом используйте `npm run preview:reports` после
установки Node- и Python-зависимостей.

Swagger:

- http://127.0.0.1:18000/docs

Если видите старый процесс на другом порту, проверьте:

```bash
ps aux | grep uvicorn
```

### 5. Frontend

`web/index.html` грузит собранный `web/dist/main.js`. После изменений в `web/js` нужна сборка:

```bash
npm run build:web
```

Для watch-режима:

```bash
npm run dev:web
```

CSS из `web/styles` подключается напрямую, обычно достаточно обновить страницу. Для обхода кеша удобно добавлять query string:

```text
http://127.0.0.1:18000/?ui=dev
```

## Администрирование

### Суперадмин

Суперадмин определяется через `SUPERADMIN_EMAILS` в `.env`.

Может:

- создавать организации;
- добавлять домены организаций;
- назначать админов организаций;
- импортировать участников через CSV;
- видеть сводные отчеты по всем организациям;
- управлять методологией и кейсами;
- запускать регрессионные тесты.

### Сброс пароля суперадмина

Если суперадмин забыл пароль, сброс выполняется серверной командой. Скрипт работает только для email, который перечислен в `SUPERADMIN_EMAILS`; для остальных пользователей он откажется выполнять сброс.

На сервере:

```bash
cd /home/user1/projects/Agent4K
source .venv/bin/activate
python scripts/reset_password.py --email superadmin@example.com

### Админ организации

Админ организации видит только данные своей организации. Он может:

- добавлять участников своей организации;
- импортировать участников через CSV;
- смотреть отчеты по своей организации;
- проходить оценивание сам через кнопку **Пройти оценивание** в админской панели.

### Участники

Участники привязываются к организации:

- по email-домену организации;
- вручную админом;
- через CSV-импорт.

Аккаунты с платформенными полномочиями не добавляются в организацию через форму,
CSV или назначение администратора. Администратор организации может одновременно
быть участником оценки; роль в оценке сама по себе не выдаёт права администратора.

## Внутренние прогоны оценки

Для помеченного назначения продукт сохраняет служебную историю и отдельный
автономный HTML. Команды регистрации, получения по номеру и повторной выгрузки
версии описаны в [инструкции для Codex](docs/evc/tasks/p4k-cycle-review.md).

## CSV-импорт участников

Ожидаемый формат:

```csv
email,full_name,role_description,job_instructions
user@example.com,Иван Иванов,Руководитель поддержки,Описание обязанностей
```

Обязательное поле только `email`. Остальные поля опциональны.

Поддерживаемые синонимы заголовков:

- `email`, `e-mail`, `mail`
- `full_name`, `name`, `fio`, `фио`
- `role_description`, `position`, `job_title`, `role`, `должность`, `роль`
- `job_instructions`, `duties`, `instructions`, `job_description`, `обязанности`, `инструкции`

Защита от дублей:

- email нормализуется;
- существующий пользователь переиспользуется;
- повторная привязка к той же организации не создает дубль membership.

Если один и тот же человек должен быть админом организации, сначала можно импортировать его как участника, затем добавить тот же email в поле администратора организации.

## Регрессионные тесты

Раздел доступен суперадмину: **Админка → Регрессионные тесты**.

Есть два режима:

- **Запустить smoke** — быстрый тест без реального LLM-прохождения кейсов. Создает тестовую организацию, 3 пользователей, технические completed-сессии, проверяет отчеты и очищается вручную кнопкой очистки.
- **Полный прогон** — создает `__autotest__` организацию и 3 пользователей, запускает реальные assessment-сессии через основной `assessment_service`, отвечает автоответами по кейсам, завершает сессии и проверяет результаты кейсов.

Перед полным прогоном интерфейс просит подтверждение, потому что режим делает реальные LLM-вызовы и может занять несколько минут.

Тестовые данные имеют префикс:

```text
__autotest__
```

Их можно удалить кнопкой **Очистить __autotest__**.

## Деплой

Текущий production/pilot сервер:

```bash
ssh -i ~/.ssh/mobius_ssh.key user1@176.123.166.242
cd /home/user1/projects/Agent4K
```

Сайт:

- http://pilot.4k-assistant.ru/

Типовой деплой:

```bash
git pull --ff-only
sudo systemctl restart agent4k.service
systemctl is-active agent4k.service
curl -fsS http://127.0.0.1:8000/users/version
```

Пример unit-файла с четырьмя worker-процессами находится в
`deploy/agent4k.service.example`. Перед включением проверьте пользователя,
рабочий каталог и путь к `.env`, затем выполните `systemctl daemon-reload`.
Прогресс длительных операций хранится в PostgreSQL, поэтому polling продолжает
работать, даже если последовательные запросы попадают в разные workers.

Штатный test-deploy автоматически создаёт PII-free deletion ledger в
`.runtime/deletion-ledger/deletion-intents.jsonl` и добавляет абсолютный
`DELETION_LEDGER_PATH` в серверный `.env`, если собственный путь ещё не настроен.
Каталог `.runtime/` исключён из Git и переживает штатный fast-forward. При
rollback исходный `.env` восстанавливается. Для production используйте
постоянный каталог вне release checkout, например `/var/lib/agent4k/deletion-ledger`.

Публичная проверка:

```bash
curl -fsS http://pilot.4k-assistant.ru/users/version
```

Если менялся frontend в `web/js`, перед коммитом обязательно:

```bash
npm run build:web
git add web/index.html web/js web/styles
```

`web/dist` исключён из Git. Штатный deploy-test собирает точный коммит
в изолированном каталоге и сверяет комплект по манифесту до переключения и
после запуска. Квитанция подтверждённого выпуска в `.runtime/frontend-release.json`
сохраняет происхождение чанков, доступных старым вкладкам в течение 14 дней.

## Версия

Текущий runtime endpoint:

```text
/users/version
```

Единая версия приложения имеет вид `MAJOR.MINOR.PATCH` (например, `2.0.10`).
MAJOR — новое поколение продукта, MINOR — существенная функция, PATCH — исправление
или небольшое изменение. У MINOR обнуляется PATCH, у MAJOR — MINOR и PATCH.
Тип существенного выпуска утверждает владелец. Новую версию получает новый набор
изменений продукта, но не каждый коммит, повторный CI или повторный деплой той же
сборки. Продвижение той же сборки с test на pilot сохраняет номер.

Исходный номер находится в `pyproject.toml`; операция синхронизирует также корневой
пакет `uv.lock`, `APP_RELEASE` и версии ссылок на assets. Для подготовки кандидата:

```bash
./.venv/bin/python scripts/prepare_release.py patch --dry-run
./.venv/bin/python scripts/prepare_release.py patch --candidate 2.0.2
npm run build:web
```

или:

```bash
npm run bump:version -- minor --candidate 2.1.0
```

Для нового поколения используйте `major --candidate 3.0.0`. Повтор той же команды
для уже подготовленного кандидата ничего не меняет. Одноразовый утверждённый
переход с исторического `2.1.37` на начало новой последовательности `2.0.1`
выполнен в REL-VERSION-01; старые commit/tag и сохранённые оценки не переименованы.
Старый прямой `scripts/bump_version.py` оставлен для совместимости, штатный выпуск
делайте через `prepare_release.py`. CI сверяет источники и номер с актуальной базой
PR. При параллельных ветках обновите ветку от свежего `main` и пересчитайте номер.
Деплой перезапускает backend и проверяет фактически отдаваемые API/assets.

## Важные файлы

- `main.py` — точка входа FastAPI.
- `Api/routes.py` — HTTP API.
- `Api/agent.py` — логика профилирования и интервьюера.
- `Api/assessment_service.py` — подбор кейсов, assessment-сессии, обработка ответов.
- `Api/regression_tests.py` — smoke/full регрессионные тесты.
- `Api/org_access.py` — организации, scope, суперадмины.
- `Api/pdf_report_service.py` — пользовательский PDF.
- `Api/admin_report_*` — админские PDF/экспорты.
- `web/index.html` — основная HTML-страница.
- `web/js/` — модульный frontend.
- `web/styles/` — стили.
- `web/dist/` — локально сгенерированный frontend, исключён из Git.

## Логи

Рекомендуемые production-настройки:

```env
LOG_LEVEL=INFO
LOG_TO_STDOUT=true
LOG_TO_FILE=true
LOG_DIR=./logs
LOG_FILENAME=agent4k.log
LOG_ERROR_FILENAME=agent4k-error.log
LOG_ROTATION_WHEN=midnight
LOG_BACKUP_COUNT=14
AUDIT_LOGS_TO_DB=true
RUNTIME_LOGS_TO_DB=false
```

## Автоматические тесты

Установка:

```bash
.venv/bin/pip install -r requirements-test.txt
```

Быстрый прогон без внешних сервисов:

```bash
npm run test:backend
```

Integration-тесты запускаются только с отдельной PostgreSQL, имя которой
содержит `test` или `pytest`:

```bash
export TEST_DATABASE_URL='postgresql://app_user:password@127.0.0.1:5432/agent4k_pytest'
npm run test:backend:integration
```

Подробные правила и структура находятся в `tests/README.md`. GitHub Actions
запускает unit- и integration-наборы автоматически при push и pull request.

Runtime-логи пишутся в `logs/`, audit-события остаются в таблице `system_logs`.
