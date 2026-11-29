# M5. Сверка источников студенческой батареи v0.2

Проверен архив от 28 ноября 2026 года с SHA-256 `94efd257239408583f29c9d5b14249a29d78cbdf2938a8034a09653f128a3c6a`. Исходные ZIP, README, manifest, пять JSON и пять XLSX сохранены побайтово в банке. Все пять CaseVersion — `v0.2`, `WORKING`, `CURRENT=false`. Во всех исходниках `Допуск.Обычная оценка=false`. Manifest указывает паспорт Case v1.2 `FROZEN`, редакция Library 4, `CURRENT=false`. [Происхождение](sources.json) · [Исходный архив](../../../../assessment_definitions/cases/competencies_4k/student-battery/0.2-student/sources/M5_Student_Battery_v02.zip) · [README и исходный manifest](../../../../assessment_definitions/cases/competencies_4k/student-battery/0.2-student/sources/)

По значениям ячеек совпали все поля 1–22, включая последовательность и полный текст вводной, материалов, правил, завершения, Applicability и строк целей M2. Сверены статусы и строки допуска. Многострочные значения в XLSX сверены с упорядоченными массивами строк JSON. Для каждого назначения проверены IndicatorID, SkillID, ComponentID и версия матрицы M2. CaseTypeID проверены по действующему каталогу CaseType. [Статический отчёт банка](../../../../assessment_definitions/cases/competencies_4k/student-battery/0.2-student/verification-report.json)

| Паспорт | SHA-256 JSON | SHA-256 XLSX |
| --- | --- | --- |
| STUD.01 | `191964658ca14af0f02751bd4503bbba7cd4396e0425dd0bd5cbfcfdfa74c531` | `33bba69c708518a2b26181ef565256c82daa0ed0ece3514fbedf7c186d299d4b` |
| STUD.02 | `bf6109787535ebff49f5aad7ed5a3a9310f195659a636f714c878304b3f5ed91` | `278cb32fdd78eb5c67990f2d67cf269443ab577a03779c5404550a9c2dd91e84` |
| STUD.03 | `2661d95b907798bd0b68916aba2322df53b26789529d7f18b4cf19a32c08f293` | `93db7ca441d7e93ff1c69937f243a957d9d40d90bd0321a005cb9dd6f579377c` |
| STUD.04 | `d9069d5d22be493452440a02989681dc5455b7584b1a2d12088138fd3d8be221` | `1adf20909c7d21c3134e7f63a28dfba9533b4c7279aa8e1a3a5350b29ad72729` |
| STUD.05 | `ee56cf7972ea50c3ae879832f67e18046baf27d9f753237761774c8c61b163ea` | `115bb43e107cdcb52550f6f181bb1de1d39765d1faa842f3ee8f0774f3e5ca80` |

| Паспорт | Стартовые материалы после вводной 17.1 | Материалы вне стартового пакета | Правила 17.3 | Время поля 20 | Цели |
| --- | --- | --- | --- | ---: | ---: |
| STUD.01 | M01, M02, M03 | M04, M05 | R01–R08 | 10 | 8 |
| STUD.02 | M01, M02, M03 | M04 | R01–R03 | 9 | 7 |
| STUD.03 | M01, M02, M07, M03, M04 | M05, M06 | R01–R09 | 10 | 8 |
| STUD.04 | M01, M02 | M03, M04 | R01–R08 | 12 | 7 |
| STUD.05 | M01, M02, M03 |  | R01–R07 | 9 | 9 |

Текстовые поля 11, 16, 18, 20 и 21 сохранены. В стартовом пакете вводная имеет собственный указатель на 17.1. Порядок берётся из «Последовательности предъявления», включая M07 между M02 и M03 в STUD.03. Правила сохраняют условия, исполнителя, адресата, содержание и ограничения каждой строки 17.3. Способ завершения хранится по отдельному указателю 17.4. Композитные ссылки поля 22 остаются в исходном виде. По ним индексируются перечисленные материалы и события, включая элементы диапазонов. В STUD.02 «Аналитико-рефлексивный» сопоставлен с техническим форматом «Письменный». Условность K3.I10 и K3.I11 отмечена текстом первичного источника. [Индекс паспортов](../../../../assessment_definitions/cases/competencies_4k/student-battery/0.2-student/passport-index.json) · [Связи версий с правилами](../../../../assessment_definitions/cases/competencies_4k/student-battery-runtime/1.11.0/event-bindings.json)

```sh
python -X utf8 scripts/build_m5_passport_bank.py --student-battery-v0.2 \
  assessment_definitions/cases/competencies_4k/student-battery/0.2-student/sources
python -m pytest tests/unit/test_m5_student_battery_bank.py
```

Для первой команды также подходит оригинальный ZIP. Повторная сборка из сохранённых источников возвращает прежний отчёт и сверяет все байты обоих выходных пакетов. Каноническая контрольная сумма банка `0.2-student` — `8997a04d07a40539c688c4df131b3199fcff7859a242703542cf0c41153cef1c`. Версия связей правил — `1.11.0`.
