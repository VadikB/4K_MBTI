import assert from 'node:assert/strict';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

const repo = path.resolve(import.meta.dirname, '../..');

async function checkout(t) {
  const root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'p4k-build-')));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  await fs.mkdir(path.join(root, 'scripts'));
  await fs.mkdir(path.join(root, 'web/js'), { recursive: true });
  await fs.copyFile(path.join(repo, 'scripts/build_web.mjs'), path.join(root, 'scripts/build_web.mjs'));
  await fs.symlink(path.join(repo, 'node_modules'), path.join(root, 'node_modules'), 'dir');
  await fs.writeFile(path.join(root, 'web/js/main.js'), 'export const late = () => import("./late.js");');
  await fs.writeFile(path.join(root, 'web/js/late.js'), 'export const value = 42;');
  return root;
}

const run = root => spawnSync(process.execPath, ['scripts/build_web.mjs'], { cwd: root, encoding: 'utf8' });
const build = root => execFileSync(process.execPath, ['scripts/build_web.mjs'], { cwd: root });
async function assets(root) {
  const dist = path.join(root, 'web/dist');
  const names = (await fs.readdir(dist)).sort();
  return Promise.all(names.map(async name => [name, await fs.readFile(path.join(dist, name), 'utf8')]));
}

test('build creates dist and produces the same graph from an empty directory', async t => {
  const root = await checkout(t);
  build(root);
  const first = await assets(root);
  assert.equal(first.length, 2);
  assert.match(first.find(([name]) => name === 'main.js')[1], /import\("\/web\/dist\/late-[A-Z0-9]{8}\.js"\)/);
  await fs.rm(path.join(root, 'web/dist'), { recursive: true });
  await fs.mkdir(path.join(root, 'web/dist'));
  build(root);
  assert.deepEqual(await assets(root), first);
  build(root);
  assert.deepEqual(await assets(root), first);
});

test('build rejects unknown contents without deleting files and preserves the previous bundle on compiler error', async t => {
  const root = await checkout(t);
  build(root);
  const first = await assets(root);
  const sentinel = path.join(root, 'web/dist/keep-ABCDEFGH.js');
  await fs.writeFile(sentinel, 'sentinel');
  assert.match(run(root).stderr, /вне графа/);
  assert.equal(await fs.readFile(sentinel, 'utf8'), 'sentinel');
  await fs.unlink(sentinel);
  await fs.unlink(path.join(root, 'web/js/late.js'));
  assert.notEqual(run(root).status, 0);
  assert.deepEqual(await assets(root), first);
  assert.deepEqual((await fs.readdir(path.join(root, 'web'))).sort(), ['dist', 'js']);
});

for (const target of ['web', 'web/dist']) {
  test(`build rejects a symlink at ${target}`, async t => {
    const root = await checkout(t);
    const outside = path.join(root, 'outside');
    await fs.mkdir(outside);
    await fs.writeFile(path.join(outside, 'sentinel'), 'sentinel');
    if (target === 'web') await fs.rename(path.join(root, target), path.join(root, 'original-web'));
    await fs.symlink(outside, path.join(root, target), 'dir');
    assert.match(run(root).stderr, /физический каталог/);
    assert.deepEqual(await fs.readdir(outside), ['sentinel']);
    assert.equal(await fs.readFile(path.join(outside, 'sentinel'), 'utf8'), 'sentinel');
  });
}

test('interrupting the compiler keeps the serving directory', { timeout: 5000 }, async t => {
  const root = await checkout(t);
  build(root);
  const first = await assets(root);
  await fs.unlink(path.join(root, 'node_modules'));
  const compiler = path.join(root, 'node_modules/esbuild');
  await fs.mkdir(compiler, { recursive: true });
  await fs.writeFile(path.join(compiler, 'package.json'), '{"type":"module","exports":"./index.js"}');
  await fs.writeFile(path.join(compiler, 'index.js'), [
    'export let context;',
    'export async function build() {',
    '  console.log("compiling");',
    '  await new Promise(resolve => setTimeout(resolve, 60000));',
    '}',
  ].join('\n'));
  const child = spawn(process.execPath, ['scripts/build_web.mjs'], { cwd: root });
  t.after(() => child.kill());
  const closed = once(child, 'close');
  const [message] = await once(child.stdout, 'data');
  assert.match(String(message), /compiling/);
  child.kill('SIGTERM');
  assert.deepEqual(await closed, [null, 'SIGTERM']);
  assert.deepEqual(await assets(root), first);
});
