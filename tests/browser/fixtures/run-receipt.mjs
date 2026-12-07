import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { evidencePath } from './run-evidence.mjs';

export default class RunReceipt {
  onBegin(config, suite) {
    this.output = evidencePath(config.projects[0].outputDir);
    this.count = suite.allTests().length;
  }

  onEnd(result) {
    const output = evidencePath(this.output);
    mkdirSync(output, { recursive: true });
    const status = `${JSON.stringify({ tests: this.count, status: result.status })}\n`;
    writeFileSync(evidencePath(path.join(output, 'run-status.json')), status, { flag: 'wx' });
    const commit = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
    const metadata = { task: 'browser', commit, mode: process.env.BROWSER_SUITE || 'local',
      outcome: result.status === 'passed' ? 'PASS' : 'FAIL',
      files: [{ path: 'run-status.json', sha256: createHash('sha256').update(status).digest('hex') }] };
    writeFileSync(evidencePath(path.join(output, 'run-receipt.json')), `${JSON.stringify(metadata, null, 2)}\n`, { flag: 'wx' });
  }
}
