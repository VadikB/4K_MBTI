import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { evidencePath } from './run-evidence.mjs';

export default class RunReceipt {
  constructor(options = {}) {
    this.publication = options.publication;
    this.attempts = { passed: 0, failed: 0, timedOut: 0, skipped: 0, interrupted: 0 };
  }

  printsToStdio() {
    // CI uses only this reporter. Prevent Playwright from adding its raw fallback reporter.
    return Boolean(this.publication);
  }

  onBegin(config, suite) {
    this.output = evidencePath(this.publication || config.projects[0].outputDir);
    this.count = suite.allTests().length;
  }

  onTestEnd(_test, result) {
    if (Object.hasOwn(this.attempts, result.status)) this.attempts[result.status] += 1;
  }

  onEnd(result) {
    const output = evidencePath(this.output);
    mkdirSync(output, { recursive: true });
    const status = `${JSON.stringify({ tests: this.count, status: result.status })}\n`;
    writeFileSync(evidencePath(path.join(output, 'run-status.json')), status, { flag: 'wx' });
    if (this.publication) {
      // Only fixed status fields are copied. The built-in JSON reporter includes raw errors and output.
      writeFileSync(evidencePath(path.join(output, 'browser-results.json')),
        `${JSON.stringify({ tests: this.count, status: result.status, attempts: this.attempts })}\n`, { flag: 'wx' });
    }
    const commit = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
    const metadata = { task: 'browser', commit, mode: process.env.BROWSER_SUITE || 'local',
      outcome: result.status === 'passed' ? 'PASS' : 'FAIL',
      files: [{ path: 'run-status.json', sha256: createHash('sha256').update(status).digest('hex') }] };
    writeFileSync(evidencePath(path.join(output, 'run-receipt.json')), `${JSON.stringify(metadata, null, 2)}\n`, { flag: 'wx' });
  }
}
