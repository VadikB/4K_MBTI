import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFile } from 'node:fs/promises';

const report = await readFile(new URL('../../web/js/screens/report.js', import.meta.url), 'utf8');
const wiring = await readFile(new URL('../../web/js/wiring.js', import.meta.url), 'utf8');
const markup = await readFile(new URL('../../web/index.html', import.meta.url), 'utf8');
const download = await readFile(new URL('../../web/js/utils/report-download.js', import.meta.url), 'utf8');
const projection = await readFile(new URL('../../Api/m8_report_access.py', import.meta.url), 'utf8');
const styles = await readFile(new URL('../../web/styles/screens/report.css', import.meta.url), 'utf8');

test('REP01 presents the four M8 outcomes without derived levels or competency scores', () => {
  assert.match(report, /Результат по полному составу навыка/);
  assert.match(report, /Результат по части навыка/);
  assert.match(report, /Есть наблюдения без общего балла по навыку/);
  assert.match(report, /Недостаточно оснований для результата/);
  assert.match(projection, /Числовой показатель не определяет общий уровень владения навыком/);
  assert.doesNotMatch(report, /Полный результат со Score|Частный результат со Score|Нет Skill Result/);
});

test('REP01 groups saved skills and hides technical trace identifiers from participant markup', () => {
  assert.match(markup, /id="m8-report-tabs"/);
  assert.match(markup, /id="m8-report-tab-select"/);
  assert.match(report, /skill\.competency_id/);
  assert.match(report, /Почему сделан такой вывод/);
  assert.doesNotMatch(report, /Indicator:|IA:|Turn:|Fragment:/);
  assert.match(report, /Результат требует проверки/);
});

test('REP02 presents saved descriptions and explicit non-blocking states without advice', () => {
  assert.match(markup, /Главное из вашей оценки/);
  assert.match(markup, /Ваши результаты/);
  assert.match(markup, /Что удалось оценить и где данных недостаточно/);
  assert.match(report, /Пояснение готовится/);
  assert.match(report, /Пояснение временно недоступно/);
  assert.match(report, /descriptive\.claims/);
  assert.doesNotMatch(markup, /Что можно развивать|Рекомендации по развитию/);
});

test('REP01 keeps exact report binding and handles PDF failure locally', () => {
  assert.match(report, /reportId = status.report_id;\s*comparisonOptions.selectReport\(reportId\)/);
  assert.match(report, /String\(report\.id\) !== String\(reportId\)/);
  assert.match(wiring, /module\.downloadSelectedReportPdf\(\)/);
  assert.match(report, /'\/users\/assessment\/m8\/reports\/'/);
  assert.match(download, /Не удалось скачать PDF\. Попробуйте ещё раз\./);
  assert.match(styles, /@media \(max-width: 720px\)[\s\S]*report-tab-select/);
  assert.match(styles, /min-height:\s*48px/);
});

test('A05 separates catalog, assessment tasks and factual coverage from the score', () => {
  assert.match(report, /Возможность каталога в выбранном составе/);
  assert.match(report, /Задания этой оценки/);
  assert.match(report, /не являются баллом/);
  assert.match(report, /не гарантируют, что навык удалось наблюдать/);
  assert.match(report, /Навыки, предусмотренные методикой/);
  assert.doesNotMatch(report, /Нормативный состав M2|План этого Cycle|получение Evidence/);
});


test('REP01 describes the new plan cut as indicators and keeps the historical copy', () => {
  const labels = report.slice(report.indexOf('const coverageLabels'), report.indexOf('let m8ChartMode'));
  const markup = report.slice(report.indexOf("  const coverage = document.getElementById('m8-report-coverage')"),
    report.indexOf("  document.getElementById('m8-report-limitations')"));
  const c67 = { coverage: { cycle_plan: { admissible_contributions: { numerator: 28, denominator: 29 } } } };
  const rendered = {};
  const render = () => vm.runInNewContext(`${labels}
${markup}`, {
    c67,
    document: { getElementById: () => rendered },
    escapeHtml: String,
    coverageLabel: (cut) => `${cut.numerator}/${cut.denominator}`,
  });
  render();
  assert.match(rendered.innerHTML, /Ответы, которые можно учесть в результате<\/strong>: 28\/29/);
  c67.coverage_context = { assessment_plan: { complete_components: { numerator: 21, denominator: 22 } } };
  render();
  assert.match(rendered.innerHTML, /Индикаторы, учтённые в расчёте баллов<\/strong>: 28\/29/);
  assert.doesNotMatch(rendered.innerHTML, /Ответы, которые можно учесть/);
});
