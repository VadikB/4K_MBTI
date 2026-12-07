# Узкая повторная приёмка №06

Ветка `codex/p4k-06-as-supplements`, исходный коммит `218cbb101beb6fdea7ae2b859571e32a0923a1ef`,
первоначальная база `af267cd725dd2dcc36cc61ccd871ae4dfec7b51e`.
Прочитаны `00_START.md` и `P4K_06_Review_218cbb10.md` из независимого комплекта.
SHA-256 входного архива `4320f88496fa7877ac96a50b2a3545663d3ca565851203e6f872895804aabfd9`.
Проверены CRC и все 98 записей ведомости SHA-256. Исполняемые файлы использованы в исходном виде.

## Границы изменений

- Сохранение AS при технической коррекции применяется к полной однозначно распознаваемой структуре,
  в том числе под ошибочным внешним ключом. Строгий формат первичного ответа и общий бюджет
  от этого не меняются. Запятая перед закрывающей скобкой остаётся ошибкой JSON. Восстановление
  полной структуры в таком диагностическом случае используется только для сравнения с повтором.
- Представление распознанных дополнений может быть исправлено. Состав и подтверждённое содержимое
  сохраняются. Явно пустой результат не может заменить однозначно выделенные записи из неверно
  сформированного контейнера. Недостаточная определённость фиксируется как причина отказа.
- Проверка полномочий отличает кадровое решение участника от решения руководителя и от обычной
  профессиональной рекомендации. Привязка следует существующему правилу о владельце действия.

`test_spec08[wrong-index]` проверяет подмену рабочего объекта при одинаковом фрагменте
«из рабочего журнала». Обе строки остаются синтаксически и структурно допустимыми, а дефект
относится к принадлежности факта. Он оставлен в отчёте со статусом FAIL. Это отдельная область
семантической обработки, которую текущая доработка не расширяет.

## Повторение исходных наборов

Сначала проверяется исходный коммит, затем кандидат. Для побайтового Windows-checkout
используется `git -c core.autocrlf=false worktree add --detach ... <SHA>`.
Команды выполняются из корня проекта. Для `TEST_DATABASE_URL` и `STAND_ADMIN_URL` используется
одноразовая PostgreSQL. Свидетели записывают квитанции рядом с копиями тестов.

```bash
export PYTHONPATH=. PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0
C=/path/to/review218/checks
E=/path/to/evidence
python -m pytest -q "$C/extra_refs" "$C/extra_repair" "$C/extra_retry" --junitxml="$E/original84.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/proof_db" --junitxml="$E/proof.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/retry_db" --junitxml="$E/witness.xml"
P4K06_NARROW_CHECKS="$C" P4K06_EVIDENCE="$E" python -m pytest -p tests.conftest \
  --run-integration -q "$(dirname "$C")/observe_retry_db.py" --junitxml="$E/witness-receipt.xml"
python -m pytest -q "$C/authority" --junitxml="$E/authority.xml"
python -m pytest -q "$C/ext_refs" "$C/ext_retry" "$C/ext_repair" \
  "$C/ext_trace/test_readiness.py" --junitxml="$E/independent.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/ext_db" --junitxml="$E/fact.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/ext_trace/db_receipt.py" --junitxml="$E/trace-db.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/legacy" --junitxml="$E/legacy.xml"
```

Результаты комплектов учитываются раздельно. Два сценария исходного `trace-db` с намеренной
подменой проверяются также парными тестами аналога №48. Для них требуется ранний отказ
`PILOT_PLAN_FINAL_REPAIR_MISMATCH`, HTTP 409 и отсутствие сохранённой AS. Команды остальных
сценариев указаны в [предыдущем протоколе](FACT_RECHECK.md) и [карточке задания](README.md).
Для сравнения широкого Windows-прогона используется ранее полученный в том же окружении
JUnit точного `218cbb10`. Linux-результаты независимого автора приведены отдельно в его комплекте.

Патч проверяется из `218cbb10`. Bundle содержит цепочку локальных коммитов №06 поверх `af267cd7`.
Для локального отката используется `218cbb10`. Для повторного анализа используются синтетические
данные, существующий контракт и прежние закреплённые версии политики и паспортов.
