import { mkdirSync, renameSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const specs = new Set(['adm-vis-03.spec.mjs', 's01-adm-instrumented.spec.mjs']);
const categories = new Set(['test.step', 'pw:api', 'expect', 'hook', 'fixture']);
const statuses = new Set(['passed', 'failed', 'timedOut', 'skipped', 'interrupted']);
const operationLabels = new Set([
  'stand-create', 'stand-bootstrap', 'stand-seed', 'stand-participants', 'stand-ready',
  'page-open', 'select-organization', 'document-fonts', 'manual-add-response',
  'filechooser', 'download', 'download-path', 'import-response', 'invalid-import-response',
  'legacy-import-response', 'mixed-import-response', 'parallel-route-fetch', 'parallel-first-submit',
  'parallel-route-held', 'parallel-second-submit', 'parallel-immediate-response', 'parallel-delayed-response',
  'invitation-refusal-response', 'stand-prepare-appeal', 'page-reload', 'batch-invitation-response',
  'batch-assignment-response', 'stand-shutdown', 'stand-destroy',
]);

function sourceLine(location) {
  return location && Number.isSafeInteger(location.line) && location.line > 0
    && specs.has(path.basename(location.file || '')) ? location.line : null;
}

function operationLabel(title) {
  const prefix = 's01diag:';
  const option = typeof title === 'string' && title.startsWith(prefix) ? title.slice(prefix.length) : null;
  return operationLabels.has(option) ? option : null;
}

export default class AdmDiagnosticReporter {
  constructor({ publication } = {}) {
    this.publication = publication;
    this.records = [];
  }

  printsToStdio() { return true; }

  report(record) {
    if (this.publication) this.records.push(record);
    else process.stdout.write(JSON.stringify(record) + '\n');
  }

  onTestBegin(test) {
    if (sourceLine(test.location) !== null) this.report({ event: 'test-begin', line: sourceLine(test.location) });
  }

  onStepBegin(test, _result, step) {
    this.step(test, step, 'step-begin');
  }

  onStepEnd(test, _result, step) {
    this.step(test, step, 'step-end');
  }

  step(test, step, event) {
    if (sourceLine(test.location) === null || !categories.has(step.category)) return;
    const line = sourceLine(step.location);
    const operation = operationLabel(step.title);
    if (line === null && operation === null) return;
    const record = { event, category: step.category, line, operation };
    if (event === 'step-end') {
      record.failed = Boolean(step.error);
      record.duration_ms = Math.max(0, Math.round(step.duration));
    }
    this.report(record);
  }

  onTestEnd(test, result) {
    if (sourceLine(test.location) === null) return;
    this.report({ event: 'test-end', line: sourceLine(test.location), duration_ms: Math.round(result.duration),
      status: statuses.has(result.status) ? result.status : 'unknown',
      error_lines: result.errors.map((error) => sourceLine(error.location)).filter((line) => line !== null) });
    this.persist();
  }

  persist() {
    if (!this.publication || !this.records.length) return;
    mkdirSync(this.publication, { recursive: true });
    const target = path.join(this.publication, 's01-adm-steps.json');
    writeFileSync(target + '.tmp', JSON.stringify(this.records) + '\n', { flag: 'wx' });
    renameSync(target + '.tmp', target);
  }
}
