import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import {
  appendFileSync, chmodSync, existsSync, mkdirSync, mkdtempDisposableSync, readFileSync,
  readdirSync, statSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { isDeepStrictEqual } from 'node:util';
import * as imageLock from './index.mjs';

const require = createRequire(process.env.DSH_PACKAGE_JSON ? resolve(process.env.DSH_PACKAGE_JSON) : import.meta.url);
const { Context } = require('@deepseek-ai/cordis');
const { ToolRuntime } = require('@deepseek-ai/dsh-tools');
const tool = 'codex_image_generate';
const sessionId = 'offline-test';
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const fixture = {
  schema: 'hasu.keyart/v1', tool, shot: 'DB103_B', revision: 'v1', sources: [],
  requests: Object.fromEntries(['B01', 'B03', 'B06'].map(beat => [beat, {
    model: 'gpt-image-2', quality: 'auto', size: '1792x1008', background: 'opaque', prompt: `测试 ${beat}`,
    referenceImages: Array.from('abcde', c => ({ attachmentId: `sha256:${c.repeat(64)}` })),
  }])),
};
// 外部锁仅以字节读入；从不将原路径传给插件，也不读取 sources 或附件文件。
const source = process.env.HASU_LOCK_PATH;
const bytes = source ? readFileSync(source) : Buffer.from(JSON.stringify(fixture));
const { B01, B03, B06 } = JSON.parse(bytes).requests;
const original = { assetId: `img_${'a'.repeat(32)}`, sha256: 'b'.repeat(64), width: 1792, height: 1008 };
const value = {
  requestedModel: 'gpt-image-2', requestedSize: '1792x1008', size: '1792x1008', original,
  image: { attachmentId: `sha256:${'c'.repeat(64)}`, width: 512, height: 288 },
  localPath: join(tmpdir(), 'not-an-image.png'), extra: { sessionId, token: 'not-a-credential' },
};
const expected = {
  schema: 'hasu.receipt/v1', lock_sha256: hash(bytes), beat: 'B03', asset_id: original.assetId,
  sha256: original.sha256, size: [1792, 1008], requested_model: 'gpt-image-2', requested_size: '1792x1008',
  reported_model: null, reported_quality: null, reported_background: null,
};

async function setup(t, { data = bytes, missing = false, config, body = () => value } = {}) {
  const temp = mkdtempDisposableSync(join(tmpdir(), 'dsh-image-lock-'));
  const ctx = new Context();
  t.after(async () => { await ctx.fiber.dispose(); temp.remove(); });
  const lockPath = join(temp.path, 'request.lock.json');
  if (!missing) writeFileSync(lockPath, data, { flag: 'wx', mode: 0o600 });
  const pin = { sessionId, lockPath, lockSha256: hash(data), beats: ['B03'], ...config };
  ctx.provide('systemPrompt', { tools() {} });
  await ctx.plugin(ToolRuntime, { mode: 'native' });
  const calls = [];
  for (const name of [tool, 'unrelated']) {
    ctx.tools.register({
      name, description: 'offline stub', parameters: { type: 'object' },
      output: { schema: { type: 'object' }, render: () => [{ type: 'text', text: 'offline' }] },
      async execute(args, exec) { calls.push(args); return body(args, exec); },
    });
  }
  const plugin = ctx.plugin(imageLock, pin);
  await plugin;
  const call = (args = B03, options) => ctx.tools.execute({
    arguments: args, name: tool, agent: { id: sessionId }, callId: 'reused',
    signal: new AbortController().signal, ...options,
  });
  const dir = join(temp.path, 'private', 'receipts');
  const path = join(dir, `${original.assetId}.json`);
  const files = () => existsSync(dir) ? readdirSync(dir) : [];
  const receipt = () => JSON.parse(readFileSync(path));
  return { ctx, plugin, pin, call, calls, dir, path, files, receipt };
}

async function denied(promise) {
  const result = await promise;
  assert.equal(result.isError, true);
  assert.match(result.error.message, /^原画锁：/);
}

test(`${source ? '真实锁副本' : '内置 fixture'}：完整请求原样执行，私有回执严格限字段`, async t => {
  const h = await setup(t);
  const args = Object.fromEntries(Object.entries(B03).reverse());
  assert.equal((await h.call(args)).isError, false);
  assert.equal(h.calls.length, 1);
  assert.ok(isDeepStrictEqual(h.calls[0], args));
  assert.deepEqual(h.files(), [`${original.assetId}.json`]);
  assert.deepEqual(h.receipt(), expected);
  for (const dir of [h.dir, join(h.dir, '..')]) assert.equal(statSync(dir).mode & 0o777, 0o700);
  assert.equal(statSync(h.path).mode & 0o777, 0o600);
});

test('报告值不回填请求参数，实际尺寸来自 original 而非预览', async t => {
  const h = await setup(t, { body: () => ({
    ...value, reportedModel: 'gpt-image-2-2026', quality: 'high', background: 'transparent',
    original: { ...original, width: 1536, height: 1024 }, size: '1536x1024',
  }) });
  assert.equal((await h.call()).isError, false);
  assert.deepEqual(h.receipt(), {
    ...expected, size: [1536, 1024], reported_model: 'gpt-image-2-2026',
    reported_quality: 'high', reported_background: 'transparent',
  });
});

test('锁不存在时仅目标会话的指定工具被拒，卸载撤销 guard', async t => {
  const h = await setup(t, { missing: true });
  await denied(h.call());
  for (const options of [{ agent: { id: 'other' } }, { agent: undefined }, { name: 'unrelated' }]) {
    assert.equal((await h.call({}, options)).isError, false);
  }
  await h.plugin.dispose();
  assert.equal((await h.call({})).isError, false);
  assert.equal(h.calls.length, 4);
  assert.deepEqual(h.files(), []);
});

test('只使用装载时批准的拍；相同参数在其他会话不留回执', async t => {
  const h = await setup(t, { config: { beats: ['B06'] } });
  h.pin.beats.push('B03');
  await denied(h.call(B03));
  assert.equal((await h.call(B06, { agent: { id: 'other' } })).isError, false);
  assert.deepEqual(h.files(), []);
  assert.equal((await h.call(B06)).isError, false);
  assert.deepEqual(h.receipt(), { ...expected, beat: 'B06' });
});

test('未授权拍、增删改字段、替换或重排参考图均不进工具', async t => {
  const h = await setup(t);
  const [first, ...rest] = B03.referenceImages;
  const { quality, ...missingQuality } = B03;
  const wrongQuality = quality === undefined ? { ...B03, quality: 'auto' } : missingQuality;
  for (const args of [B01, B06, {}, wrongQuality, { ...B03, beat: 'B03' }, { ...B03, gif: {} },
    { ...B03, prompt: B03.prompt + ' ' }, { ...B03, model: 'other' }, { ...B03, quality: 'high' },
    { ...B03, size: '1024x1024' }, { ...B03, background: 'transparent' },
  ]) await denied(h.call(args));
  for (const ref of [{ filePath: 'swap.png' }, { ...first, filePath: 'swap.png' }, { ...first, width: 1 },
    { attachmentId: first.attachmentId.slice(7) }, { attachmentId: `sha256:${hash('other')}` },
  ]) await denied(h.call({ ...B03, referenceImages: [ref, ...rest] }));
  await denied(h.call({ ...B03, referenceImages: rest }));
  await denied(h.call({ ...B03, referenceImages: B03.referenceImages.toReversed() }));
  assert.equal(h.calls.length, 0);
  assert.deepEqual(h.files(), []);
});

test('目标配置无效不放行，不以缺省会话作全局授权', async t => {
  assert.throws(() => imageLock.apply({}, { sessionId: ' ' }), /sessionId/);
  for (const config of [{ beats: [] }, { beats: undefined }, { beats: ['B03', 'B99'] }, { beats: ['B03', 'B03'] },
    { lockPath: 'relative' }, { lockSha256: hash(bytes).toUpperCase() }, { lockSha256: hash('different') }]) {
    const h = await setup(t, { config });
    await denied(h.call());
    assert.equal(h.calls.length, 0);
  }
});

test('即使指纹相符也拒绝非法锁、歧义拍和已写入锁的路径或额外参数', async t => {
  for (const data of ['{', JSON.stringify({ ...fixture, schema: 'other' }), JSON.stringify({ ...fixture, tool: 'other' }),
    JSON.stringify({ ...fixture, requests: { B03, B01: B03 } })]) {
    const h = await setup(t, { data });
    await denied(h.call());
  }
  for (const args of [{ ...B03, extra: true }, { ...B03, referenceImages: B03.referenceImages.map(() => ({ filePath: 'x' })) }]) {
    const h = await setup(t, { data: JSON.stringify({ ...fixture, requests: { B03: args } }) });
    await denied(h.call(args));
  }
});

test('每次校验原始字节，包括工具返回前的变动', async t => {
  const h = await setup(t, { body() { appendFileSync(h.pin.lockPath, '\n'); return value; } });
  assert.equal((await h.call()).isError, false);
  assert.deepEqual(h.files(), []);
  const other = await setup(t, { config: { beats: ['B01', 'B03'] } });
  assert.equal((await other.call(B01)).isError, false);
  appendFileSync(other.pin.lockPath, '\n');
  await denied(other.call());
  assert.equal(other.calls.length, 1);
});

test('后续 guard 拒绝或工具报错不记回执，失败后可再调用', async t => {
  const h = await setup(t, { body() { if (h.calls.length === 1) throw new Error('fake failure'); return value; } });
  const remove = h.ctx.tools.guard(() => 'other guard');
  assert.equal((await h.call()).isError, true);
  remove();
  assert.equal((await h.call()).isError, true);
  assert.deepEqual(h.files(), []);
  assert.equal((await h.call()).isError, false);
  assert.deepEqual(h.receipt(), expected);
});

test('同拍并发、重复成功均拒，交错同 callId 的不同拍分别关联 exec', async t => {
  const started = Promise.withResolvers();
  const finish = Promise.withResolvers();
  const second = `img_${'d'.repeat(32)}`;
  const h = await setup(t, { config: { beats: ['B01', 'B03'] }, async body(args) {
    if (isDeepStrictEqual(args, B03)) { started.resolve(); await finish.promise; return value; }
    return { ...value, original: { ...original, assetId: second } };
  } });
  const first = h.call();
  await started.promise;
  await denied(h.call());
  assert.equal((await h.call(B01)).isError, false);
  finish.resolve();
  assert.equal((await first).isError, false);
  await denied(h.call());
  assert.equal(h.calls.length, 2);
  assert.deepEqual(h.receipt(), expected);
  assert.deepEqual(JSON.parse(readFileSync(join(h.dir, `${second}.json`))), { ...expected, beat: 'B01', asset_id: second });
});

test('错误的请求回显、原图元数据或非标报告值不落盘', async t => {
  for (const patch of [{ requestedModel: 'other' }, { requestedSize: 'auto' }, { size: '1x1' },
    { original: { ...original, assetId: '../escape' } }, { original: { ...original, sha256: 'bad' } },
    { original: { ...original, width: 0 } }, { quality: {} }, { reportedModel: value.localPath }]) {
    const h = await setup(t, { body: () => ({ ...value, ...patch }) });
    assert.equal((await h.call()).isError, false);
    assert.deepEqual(h.files(), []);
  }
});

test('拒绝不私有目录及软链接；同名回执绝不覆盖', async t => {
  const h = await setup(t, { config: { beats: ['B03', 'B01'] } });
  assert.equal((await h.call()).isError, false);
  assert.equal((await h.call(B01)).isError, false);
  assert.deepEqual(h.receipt(), expected);
  const bad = await setup(t);
  mkdirSync(join(bad.dir, '..'), { mode: 0o700 });
  symlinkSync(h.dir, bad.dir, 'dir');
  await denied(bad.call());
  const open = await setup(t);
  mkdirSync(join(open.dir, '..'), { mode: 0o700 });
  chmodSync(join(open.dir, '..'), 0o755); // 不依赖启动进程的 umask。
  await denied(open.call());
});
