# Повторная приёмка №06 · Факты и полномочия

Ветка `codex/p4k-06-as-supplements`, вход `bc60a2e1941e1ca415dfaf752afe845eb804855b`,
первоначальная база №06 `af267cd725dd2dcc36cc61ccd871ae4dfec7b51e`.
Изучены `00_START.md` доставленного комплекта для `bc60a2e1`,
[предыдущий протокол](RECHECK.md) и заключение `P4K_06_Review_bc60a2e1.md`
с SHA-256 `f2c5069ad395ec41e84706bbe7ce02dc9d6b2300731a84cb8ea24c556e4b9d2c`.
Новая серия из 90 тестов представлена в доступном заключении итогами и примерами.
Исполняемые файлы этой серии отсутствуют среди переданных материалов. Новые проверки
в комплекте — управляемые реконструкции описанных условий, случаев и положительных пар.

## Контракт обработки

- Цитата связывается с рабочим объектом в охватывающей фразе. Одинаковая длительность
  сама по себе не подтверждает тождество двух предметов. Правило учитывает ограничения
  и запреты в той же фразе. Полномочие связывается с исполнителем действия, поэтому
  право руководителя принять решение совместимо с рекомендацией участника. Сведения
  из поля участника о праве руководителя сохраняют своего владельца и при цитировании.
- При технической коррекции однозначно прочитанная AS и доказуемые части квитанции
  сохраняются. Испорченный адрес материала не разрешает заменять его факт. Восстановление
  оболочки, поля источника или адреса остаётся одним техническим повтором в прежнем бюджете.
- Сохранность при содержательном repair проверяется по исходному и новому материалу.
  Для сопоставления используются контекст утверждения, единое представление Unicode и
  формы «ё» и «е». Текст квитанции, путь к источнику и контрольная сумма AS сверяются с
  фактическими данными без нормализации этих полей. Та же длительность другой работы
  не мешает удалить исходное условие. При недостаточной квитанции сохраняется исходный
  пакет и применяется закреплённое правило допуска.
- При выдаче и повторном открытии сервер проверяет выбранную AS, раунд рецензирования и
  применённые дополнения. Для исправленного материала восстановленная точная запись
  сохраняется и отражается в «Проблемах». Если запись снова пропущена при сохраняющемся
  факте, исправленная AS не предъявляется.

Решения №01, №02 и №05 используются через существующие проверки допуска, историю и
подтверждённое задание. Файлы закреплённых политик `1.0`–`1.3`, паспорта и версии
`specialist_pilot@2.2 → specialist-pilot@1.4.6 → 0.10-pilot.1` сохранены.
Сопоставление опирается на явные связи и фразы, доступные в модели данных. Произвольный
пересказ без достаточных оснований сам по себе не устанавливает происхождение факта.

## Повторение

JUnit, сравнение исходов по тестам и синтетические квитанции находятся в ZIP. Запускать
из корня проверяемого checkout с зависимостями репозитория. Для Windows использовать
`git -c core.autocrlf=false worktree add --detach ... <SHA>` для точного checkout.

```bash
export PYTHONPATH=. PYTHON_DOTENV_DISABLED=1 DB_POOL_MIN_SIZE=0
C=/path/to/extracted/review06/checks
E=/path/to/evidence
P4K06_EVIDENCE="$E" python -m pytest -q \
  tests/unit/test_p4k06_fact_provenance.py tests/unit/test_p4k06_fact_retention.py \
  tests/unit/test_p4k06_correction_anchors.py tests/unit/test_p4k06_fact_context.py \
  --junitxml="$E/facts.xml"

# TEST_DATABASE_URL и STAND_ADMIN_URL должны указывать на одноразовую PostgreSQL.
P4K06_EVIDENCE="$E" P4K06_FACT_ACCEPTANCE_EVIDENCE="$E" python -m pytest --run-integration -q \
  tests/integration/test_p4k06_fact_reception_db.py \
  tests/integration/test_p4k06_supplements_db.py tests/integration/test_p4k06_repair_retention_db.py \
  --junitxml="$E/fact-reception.xml"

python -m pytest -q "$C/ext_refs" "$C/ext_retry" "$C/ext_repair" \
  "$C/ext_trace/test_readiness.py" --junitxml="$E/independent.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/ext_db/test_fact_db.py" --junitxml="$E/fact.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/ext_trace/db_receipt.py" --junitxml="$E/trace-db.xml"
python -m pytest -p tests.conftest --run-integration -q "$C/legacy" --junitxml="$E/legacy.xml"

unset AGENT4K_SYNTHETIC_ONLY TEST_DATABASE_URL STAND_ADMIN_URL
python -m pytest -q -m 'not integration and not e2e and not llm' --junitxml="$E/backend.xml"
python -m pytest -q -m e2e tests/e2e --junitxml="$E/http.xml"
```

На исходном `bc60a2e1` новые файлы тестов передаются pytest по внешнему пути без правки
продуктового дерева. Старый наблюдатель `ext_trace/db_receipt.py` оставлен без правок.
Два его намеренно рассогласованных сценария проверяются также парными тестами с ранним
отказом и нулём сохранённых AS. Остальные команды и контрольные наборы приведены
в [карточке задания](README.md) и [предыдущем протоколе](RECHECK.md).

Патч проверяется из `bc60a2e1` с `git apply --check`. Откат этой локальной доработки
выполняется переключением на `bc60a2e1` или отдельным revert после её принятия.
