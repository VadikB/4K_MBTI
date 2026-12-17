# P4K-61-A01 · Разбор общего прогона на Windows

15 декабря 2026 года выполнены два полных прогона селектора `test:backend`.
Сравнивались база `237221cb83b26e69caa34a70a85e13ed4cf2e55d` и кандидат
`d6e657a55d8f48ba365fd15effc2476749b723f2`. Оба прогона использовали Windows,
Python 3.12.14, Git 2.56.0.windows.4, одинаковые PATH, PYTHONPATH, Git-настройки
и `origin/main`, отдельные рабочие копии и каталоги pytest. Локальная настройка
вывода `PYTHONUTF8=1` передавалась обеим сторонам. Общая база TEST и платные
вызовы провайдера в этих прогонах не использовались.

```text
python -B -X utf8 -m pytest -q -p no:cacheprovider -m "not integration and not e2e and not llm" --tb=short --junitxml=<отчёт> --basetemp=<отдельный каталог>
```

| Прогон | PASS | FAIL | ERROR | Deselected | Exit code |
| --- | ---: | ---: | ---: | ---: | ---: |
| Первоначальный кандидат на Windows | 1294 | 36 | 35 | 488 | 1 |
| Исходная база в парном сравнении | 1302 | 28 | 35 | 488 | 1 |
| Кандидат в парном сравнении | 1306 | 28 | 35 | 488 | 1 |

Все 63 неуспеха совпали по `nodeid`, типу исхода и сообщению после нормализации
временных путей. Четыре новых теста А01 прошли. Восемь оставшихся FAIL прежнего
прогона разобраны ниже. Все сбои относятся к ограничениям
Windows, окружения дочернего процесса либо правам на временный checkout,
которые воспроизводятся без изменений А01.

Контрольные суммы исходных XML-отчётов парного прогона.

- База — `e59c9177846d8f2ac34d050fdfe0cd722dc701e99ca7adb1c17025585bdea334`.
- Кандидат — `5909607acaf040f7ac403df5b0ad6542f59b6ec96cc4e9f547dc49d5399ee3f2`.

## Причины и затронутые тесты

### Git/MSYS в синтетическом deploy

35 ERROR возникают до тела теста. Фикстура делает `git push` в локальный bare-репозиторий. Дочерний Git/MSYS завершается с `0xC0000022` при создании объекта MSYS.

`tests/unit/test_test_deploy_bootstrap.py`

- `test_admin03_transition_stops_old_writers_and_never_restores_incompatible_code[False]`
- `test_admin03_transition_stops_old_writers_and_never_restores_incompatible_code[True]`
- `test_bootstrap_uses_checked_git_script_not_stale_checkout`
- `test_commit_outside_main_is_rejected`
- `test_compare_git_checks_each_manifest_input[package-lock.json]`
- `test_compare_git_checks_each_manifest_input[web/fonts/test.woff2]`
- `test_compare_git_checks_each_manifest_input[web/index.html]`
- `test_compare_git_checks_each_manifest_input[web/style.css]`
- `test_deploy_accepts_system_temp_directory_alias`
- `test_deploy_expires_only_verified_historical_chunks`
- `test_deploy_refuses_unproven_dist_chunk_even_if_name_looks_generated[expired-12345678.js]`
- `test_deploy_refuses_unproven_dist_chunk_even_if_name_looks_generated[real-12345678.js]`
- `test_deploy_refuses_unproven_dist_chunk_even_if_name_looks_generated[recent-12345678.js]`
- `test_dirty_checkout_is_rejected_without_mutation_or_restart`
- `test_effective_origin_mismatch_rolls_back_public_config_without_touching_dotenv[None]`
- `test_effective_origin_mismatch_rolls_back_public_config_without_touching_dotenv[{"schema_version":1,"mode":"public","origin":"https://old.example.com"}]`
- `test_failed_rollback_verification_keeps_private_backups[database]`
- `test_failed_rollback_verification_keeps_private_backups[origin]`
- `test_failed_rollback_verification_keeps_private_backups[static]`
- `test_failed_rollback_verification_keeps_private_backups[version]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-False]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-True]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[abc; touch bad-False]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[abc; touch bad-True]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[ffffffffffffffffffffffffffffffffffffffff-False]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[ffffffffffffffffffffffffffffffffffffffff-True]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[main-False]`
- `test_invalid_or_missing_commit_is_rejected_before_deploy[main-True]`
- `test_legacy_invocation_without_commit_still_fast_forwards_main`
- `test_older_target_is_rejected_without_restart`
- `test_post_switch_failure_rolls_back_without_network`
- `test_preflight_failure_does_not_switch_or_restart[SYNTHETIC_BUILD_FAIL]`
- `test_preflight_failure_does_not_switch_or_restart[SYNTHETIC_GITHUB_FAIL]`
- `test_preflight_failure_does_not_switch_or_restart[SYNTHETIC_NPM_FAIL]`
- `test_preflight_failure_does_not_switch_or_restart[SYNTHETIC_PYPI_FAIL]`

### Запуск `sh` на Windows

Пять тестов получают `WinError 2` при запуске `sh`, которого нет в исходном PATH. Проверка защиты workflow отдельно прошла с доступным Git Bash.

`tests/unit/test_frontend_asset_retention.py`

- `test_active_manifest_starts_retention_when_a_chunk_is_replaced`
- `test_deploy_refuses_unknown_checkout_before_touching_git_or_service`
- `test_expired_hashed_chunk_is_removed`
- `test_previous_hashed_chunk_is_retained_without_replacing_current_entrypoint`

`tests/unit/test_test_deploy_bootstrap.py`

- `test_workflow_preserves_ssh_security_and_pins_ci_commit`

### Операции с файлами и симлинками

Восемь FAIL. `test_assessment_completion_evidence` получает `WinError 32` на атомарной замене файла, `test_assessment_plan_receipt` падает при `fsync` каталога Node с `EPERM`, остальные шесть получают `WinError 1314` на создании симлинка.

`tests/unit/test_assessment_completion_evidence.py`

- `test_executor_replaces_live_progress_if_final_binding_is_invalid`

`tests/unit/test_assessment_plan_receipt.py`

- `test_plan_diagnosis_survives_durable_export_before_source_cleanup`

`tests/unit/test_git01_fix02.py`

- `test_historical_replay_is_bound_to_the_trusted_result[original-34-0]`
- `test_historical_replay_is_bound_to_the_trusted_result[reversed-0-34]`
- `test_historical_replay_is_bound_to_the_trusted_result[schema-0-34]`
- `test_historical_replay_is_bound_to_the_trusted_result[trace-33-1]`

`tests/unit/test_git01_matrix_replay.py`

- `test_external_manifest_paths_are_rebased_without_falling_back`

`tests/unit/test_run_evidence.py`

- `test_explicit_run_and_physical_boundaries`

### POSIX-группы процессов

Десять FAIL. Окружение Windows не даёт ожидаемые `os.killpg` и `os.getpgrp`; в отдельных сценариях `synthetic_limits` перед этим также падает запуск POSIX-команды.

`tests/unit/test_m8_pdf_export.py`

- `test_typst_timeout_kills_its_process_group`

`tests/unit/test_synthetic_limits.py`

- `test_actual_check_sigint_stops_audit_descendant`
- `test_export_failure_stops_compute_preserves_state`
- `test_owned_tree_and_foreign_control[exit]`
- `test_owned_tree_and_foreign_control[wait]`
- `test_recover_after_runner_crash`
- `test_registration_failure_does_not_leave_worker`
- `test_runner_limits_ignore_heartbeat[0.15-2-RUN_DEADLINE_EXCEEDED]`
- `test_runner_limits_ignore_heartbeat[2-0.15-RUN_NO_PROGRESS_EXCEEDED]`
- `test_runner_positive_cleanup`

### Окружение дочернего Python

Пять FAIL. Тесты формируют собственное окружение дочернего Python, в котором
теряется путь к зависимостям. Четыре теста модели теряют `dotenv`, проверка
тестового контура теряет `psycopg`.
В отдельном venv с доступными зависимостями передача `SYSTEMROOT` и
`PYTHONUTF8=1` дочернему процессу дала 5 PASS на каждой ревизии.
Это диагностический запуск, статус общего прогона выше.

`tests/unit/test_provider_model_ownership.py`

- `test_fresh_process_defaults_use_contract_not_env[None]`
- `test_fresh_process_defaults_use_contract_not_env[]`
- `test_fresh_process_defaults_use_contract_not_env[deepseek-chat]`
- `test_fresh_process_defaults_use_contract_not_env[synthetic-env-model]`

`tests/unit/test_test_stand.py`

- `test_real_provider_absent_is_explicit_error_in_fresh_process`

### Кодировка вывода QA04

Семь прежних FAIL стали PASS на обеих ревизиях. Без `PYTHONUTF8` дочерний Python пишет русские сообщения в CP1251, а родитель с `-X utf8` декодирует их как UTF-8. Те же семь FAIL воспроизведены на обеих ревизиях в старых условиях. Отдельная подстановка `PYTHONUTF8=1` дала 7 PASS на каждой ревизии без других изменений окружения дочернего процесса.

`tests/unit/test_restore_qa04_evidence.py`

- `test_rejects_invalid_sources_before_creating_output[corrupt_png-\u041d\u0435 \u0441\u043e\u0432\u043f\u0430\u0434\u0430\u044e\u0442 \u0440\u0430\u0437\u043c\u0435\u0440 \u0438\u043b\u0438 SHA-256]`
- `test_rejects_invalid_sources_before_creating_output[missing_duplicate-\u0412 \u0438\u043d\u0434\u0435\u043a\u0441\u0435 QA04 \u0434\u043e\u043b\u0436\u043d\u043e \u0431\u044b\u0442\u044c 19 \u0434\u0443\u0431\u043b\u0435\u0439]`
- `test_rejects_invalid_sources_before_creating_output[missing_png-\u041e\u0442\u0441\u0443\u0442\u0441\u0442\u0432\u0443\u0435\u0442 \u0438\u0441\u0445\u043e\u0434\u043d\u044b\u0439 PNG]`
- `test_rejects_invalid_sources_before_creating_output[wrong_path-\u041d\u0435\u0434\u043e\u043f\u0443\u0441\u0442\u0438\u043c\u044b\u0435 \u043a\u0430\u0442\u0430\u043b\u043e\u0433\u0438 \u0432 \u0438\u043d\u0434\u0435\u043a\u0441\u0435 QA04]`
- `test_rejects_missing_manifest_entry[manifest0-prefix0]`
- `test_rejects_missing_manifest_entry[manifest1-prefix1]`
- `test_restores_all_qa04_pngs`

### Запись рабочей копии для portable-теста

Один прежний FAIL стал PASS на обеих ревизиях в доступных на запись копиях. В исходной рабочей копии на `C:` кандидат снова получает `WinError 5` при создании `.test-stand` после успешного внешнего этапа из 34 сценариев.

`tests/unit/test_git01_fix02.py`

- `test_new_bundle_portable_between_local_external_and_moved`

## Условие готовности

Сравнение подтверждает отсутствие новых сбоев в этом прогоне Windows.
Для Ready и слияния нужны актуальный кандидат, обязательные `frontend`, `pytest`
и `full-verification` на точном актуальном head, а также техническое ревью
изменений по проектному чек-листу. Прямое принятие владельцем и полномочия
на выпуск А01 зафиксированы в [карточке задания](p4k-61-a01.md).
