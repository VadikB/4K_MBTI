# Обновление frontend-зависимостей для npm audit

Основание — прямое поручение владельца от 05.12.2026 открыть отдельный draft PR от актуального `main` и проверить аудит, сборку и frontend-тесты. Исходная база `94721652512f07c39a6b867dd75a06d3f01a4b8d`, ветка `codex/frontend-dependency-audit`. Сбой найден в [CI отдельного PR #332](https://github.com/VadikB/4K_MBTI/actions/runs/47540393838/job/145737137355) и воспроизведён с файлами `package.json` и `package-lock.json` текущего `main`.

## Область и источники

Меняется разрешение уже объявленных frontend-зависимостей в `package-lock.json`. Обновление относится к инструментам frontend и CI. Change 01, M1–M8, PM/LU, данные и предметные артефакты к данному изменению неприменимы. Источники проверки — `README.md`, `CONTRIBUTING.md`, рабочий цикл и матрица EVC, действующий workflow `.github/workflows/backend-tests.yml`, npm audit и существующий набор `tests/frontend`.

Стоп-условий по предметному смыслу, схемам, данным, правам и выпуску в контур в пределах draft PR нет. Допуск владельца охватывает `branch_push=true` и `pr=true`. `merge=false`, `deploy=false`, `version_bump=false`, `artifact_publish=false`.

## План и проверки

1. Воспроизвести аудит на базе и обновить lockfile через npm.
2. Выполнить чистый `npm ci`, `npm audit --audit-level=high`, `npm run lint:js`, frontend- и receipt-тесты и `npm run build:web`. Сверить `web/dist` и проверить `git diff --check`.
3. Зафиксировать результаты и открыть отдельный draft PR. Выпуск проходит отдельное решение и действующие CI gates.

Откат изменений lockfile — revert коммита кандидата. Восстановление исходного lockfile также вернёт исходные замечания npm audit.

## Результат

`npm audit fix --package-lock-only --ignore-scripts` обновил `cross-spawn` с 7.1.0 до 7.1.2, `eslint` с 10.4.1 до 10.16.0 и `minimatch` с 10.2.5 до 11.0.10 вместе с необходимыми транзитивными зависимостями. `package.json` остался побайтово прежним.

## Результаты проверок

Среда Node.js 22.23.5 и npm 11.12.1.

| Команда | Результат |
| --- | --- |
| `npm ci` | PASS, выход 0 |
| `npm audit --audit-level=high` | PASS, выход 0, 0 уязвимостей |
| `npm run lint:js` | PASS, выход 0 |
| `node --test tests/frontend/*.test.mjs` | PASS, выход 0, 476 тестов |
| `node --test tests/unit/test_assessment_preparation_receipt.mjs tests/unit/test_assessment_receipt_file.mjs` | PASS, выход 0, 66 тестов |
| `npm run build:web` и `git diff --exit-code -- web/dist` | PASS, сборка совпала с Git |
| `git diff --check` | PASS, выход 0 |

Локальные backend- и браузерные прогоны — NOT RUN, изменение ограничено frontend-зависимостями. Обязательные CI gates действуют при продвижении кандидата. Для PR #332 исходный блокер будет снят после включения обновления в `main` и синхронизации его ветки.
