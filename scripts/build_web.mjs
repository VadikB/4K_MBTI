import { build, context } from 'esbuild';
import { lstatSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url)).replace(/\/$/, '');
const web = join(root, 'web');
const dist = join(web, 'dist');

function directory(target, optional = false) {
  const stat = lstatSync(target, { throwIfNoEntry: false });
  if (!stat && optional) return false;
  if (!stat?.isDirectory() || realpathSync(target) !== target) {
    throw new Error(`Ожидался физический каталог: ${target}`);
  }
  return true;
}

const chunk = /^[\w-]+-[A-Z0-9]{8}\.js$/;
const importPath = /["'](?:\/web\/dist\/|\.\/)([\w-]+\.js)["']/g;

function ownedBuild() {
  directory(web);
  if (!directory(dist, true)) return false;
  const entries = readdirSync(dist, { withFileTypes: true });
  const files = new Set(entries.map(entry => entry.name));
  if (entries.length === 0) return true;
  const reachable = new Set();
  const pending = ['main.js'];
  if (entries.some(entry => !entry.isFile() || (entry.name !== 'main.js' && !chunk.test(entry.name)))) {
    throw new Error('В web/dist есть неизвестные файлы или ссылки');
  }
  while (pending.length) {
    const name = pending.pop();
    if (reachable.has(name)) continue;
    if (!files.has(name)) throw new Error(`Неполная существующая сборка: ${name}`);
    reachable.add(name);
    for (const [, imported] of readFileSync(join(dist, name), 'utf8').matchAll(importPath)) pending.push(imported);
  }
  if (reachable.size !== files.size) throw new Error('В web/dist есть файлы вне графа сборки');
  return true;
}

function publish(result) {
  if (result.errors.length) return;
  const exists = ownedBuild();
  const temporary = mkdtempSync(join(web, '.dist-build-'));
  const next = join(temporary, 'next');
  const previous = join(temporary, 'previous');
  let backedUp = false;
  try {
    mkdirSync(next);
    for (const output of result.outputFiles) {
      writeFileSync(join(next, basename(output.path)), output.contents, { flag: 'wx' });
    }
    if (exists) {
      renameSync(dist, previous);
      backedUp = true;
    }
    try {
      renameSync(next, dist);
    } catch (error) {
      if (backedUp) renameSync(previous, dist);
      throw error;
    }
  } finally {
    // A failed restoration leaves the only backup in place for recovery.
    if (!backedUp || lstatSync(dist, { throwIfNoEntry: false })) rmSync(temporary, { recursive: true, force: true });
  }
}

const options = {
  absWorkingDir: root, entryPoints: ['web/js/main.js'], outdir: 'web/dist', target: 'es2020',
  format: 'esm', splitting: true, publicPath: '/web/dist/', entryNames: '[name]',
  chunkNames: '[name]-[hash]', bundle: true, write: false,
};
ownedBuild();
if (process.argv[2] === '--watch') {
  const watcher = await context({
    ...options,
    plugins: [{ name: 'publish-web', setup(builder) { builder.onEnd(publish); } }],
  });
  await watcher.watch();
} else {
  publish(await build({ ...options, minify: true }));
}
