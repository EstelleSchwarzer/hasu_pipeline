import { createHash } from 'node:crypto';
import { lstatSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';

export const name = 'dsh-image-lock';
export const inject = ['tools'];

const TOOL = 'codex_image_generate';
const SHA256 = /^[0-9a-f]{64}$/;
const utf8 = new TextDecoder('utf-8', { fatal: true });
const matches = (value, pattern) => typeof value === 'string' && pattern.test(value);
const nonempty = value => typeof value === 'string' && value.trim().length > 0;
const positive = n => Number.isSafeInteger(n) && n > 0;

// 即使误批准了含路径的锁，也不允许用可变文件代替内容寻址的附件。
function validRequest(args) {
  const refs = args?.referenceImages;
  const hasQuality = args != null && Object.hasOwn(args, 'quality');
  return Array.isArray(refs) && refs.length === 5 && Object.keys(args).length === (hasQuality ? 6 : 5)
    && nonempty(args.prompt) && matches(args.model, /^gpt-image-[\w.-]{1,48}$/)
    && matches(args.size, /^[1-9]\d{0,4}x[1-9]\d{0,4}$/)
    && (!hasQuality || ['auto', 'low', 'medium', 'high', 'xhigh', 'max'].includes(args.quality))
    && ['auto', 'opaque', 'transparent'].includes(args.background)
    && refs.every(ref => matches(ref?.attachmentId, /^sha256:[0-9a-f]{64}$/) && Object.keys(ref).length === 1)
    && new Set(refs.map(ref => ref.attachmentId)).size === refs.length;
}

function matchBeat({ lockPath, lockSha256, beats }, args) {
  if (!nonempty(lockPath) || !isAbsolute(lockPath) || !matches(lockSha256, SHA256)
      || !beats.length || new Set(beats).size !== beats.length || !validRequest(args)) return;

  // guard 必须同步；限制同步读取量。先验原始字节，再从同一份字节解码。
  const stat = lstatSync(lockPath);
  if (!stat.isFile() || stat.size > 1024 * 1024) return;
  const bytes = readFileSync(lockPath);
  if (createHash('sha256').update(bytes).digest('hex') !== lockSha256) return;
  const lock = JSON.parse(utf8.decode(bytes));
  const requests = lock?.requests;
  if (lock?.schema !== 'hasu.keyart/v1' || lock.tool !== TOOL || !nonempty(lock.shot) || !nonempty(lock.revision)
      || !requests || typeof requests !== 'object' || Array.isArray(requests)
      || !beats.every(b => matches(b, /^[A-Za-z][A-Za-z0-9_-]{0,31}$/) && Object.hasOwn(requests, b))) return;

  // 参数内不加拍号；完全相同的两拍无法区分，即使只批准了其中一拍也拒绝。
  const keys = Object.keys(requests).filter(key => isDeepStrictEqual(requests[key], args));
  if (keys.length === 1 && beats.includes(keys[0])) return keys[0];
}

function receiptDir(lockPath) {
  let dir = dirname(lockPath);
  for (const part of ['private', 'receipts']) {
    dir = join(dir, part);
    const stat = lstatSync(dir, { throwIfNoEntry: false });
    if (!stat) mkdirSync(dir, { mode: 0o700 });
    else if (!stat.isDirectory() || stat.uid !== process.geteuid() || (stat.mode & 0o777) !== 0o700) {
      throw new Error('回执目录不私有');
    }
  }
  return dir;
}

function makeReceipt(pin, beat, args, value) {
  const { assetId, sha256, width, height } = value?.original ?? {};
  if (!matches(assetId, /^img_[0-9a-f]{32}$/) || !matches(sha256, SHA256) || !positive(width) || !positive(height)
      || value.requestedModel !== args.model || value.requestedSize !== args.size
      || (value.size !== undefined && value.size !== `${width}x${height}`)) return;

  // 只接受简短的元数据标识，不转存路径、自由文本、对象或附件。
  const labels = [value.reportedModel, value.quality, value.background];
  const label = /^(?!(?:sk|session)-)[\w.-]{1,128}$/i;
  if (labels.some(v => v != null && (v === pin.sessionId || !matches(v, label)))) return;
  return {
    schema: 'hasu.receipt/v1',
    lock_sha256: pin.lockSha256,
    beat,
    asset_id: assetId,
    sha256,
    size: [width, height],
    requested_model: value.requestedModel,
    requested_size: value.requestedSize,
    reported_model: value.reportedModel ?? null,
    reported_quality: value.quality ?? null,
    reported_background: value.background ?? null,
  };
}

export function apply(ctx, { sessionId, lockPath, lockSha256, beats } = {}) {
  if (!nonempty(sessionId) || sessionId.length > 512 || sessionId.trim() !== sessionId) {
    throw new TypeError('必须指定单个有效 sessionId');
  }
  const pin = { sessionId, lockPath, lockSha256, beats: Array.isArray(beats) ? [...beats] : [] };
  const target = exec => exec.name === TOOL && exec.agent?.id === sessionId;
  const accepted = new WeakMap(); // 同一个 ToolRuntime exec，不信任可复用的 callId。
  const held = new Set(); // 当前实例中执行中或已经成功的拍。

  ctx.tools.guard(exec => {
    if (!target(exec)) return;
    try {
      const beat = matchBeat(pin, exec.arguments);
      if (!beat) return '原画锁：锁无效或请求未唯一匹配授权拍。';
      if (held.has(beat)) return '原画锁：该拍正在执行或已成功，请先核对回执。';
      receiptDir(lockPath); // 在产生费用前检查私有目录；落盘时再检查一次。
      accepted.set(exec, beat);
      held.add(beat);
    } catch {
      return '原画锁：无法校验锁或准备私有回执目录。';
    }
  });

  ctx.on('tools/result', (exec, result) => {
    const beat = accepted.get(exec);
    if (!beat) return;
    accepted.delete(exec);
    if (result.isError !== false) {
      held.delete(beat);
      return;
    }
    try {
      if (!target(exec) || matchBeat(pin, exec.arguments) !== beat) return;
      const receipt = makeReceipt(pin, beat, exec.arguments, result.value);
      if (!receipt) return;
      const path = join(receiptDir(lockPath), `${receipt.asset_id}.json`);
      writeFileSync(path, JSON.stringify(receipt) + '\n', { flag: 'wx', mode: 0o600 });
    } catch {
      // result 是最终通知，不能撤销成功。保留已用标记，不向宿主转发含路径的文件系统异常。
    }
  });
}
