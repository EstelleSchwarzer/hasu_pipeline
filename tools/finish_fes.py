#!/usr/bin/env python3
"""Encode a consecutive native H3 PNG batch against the original OP song; discard only padding."""
import argparse
from io import BytesIO
from pathlib import Path
import re
import subprocess
import wave

from PIL import Image

from h3_fes import timeline
from keyart_v1.recipe import DEFAULT_SHOT, digest, parse, require


def batch(first, length, size):
    match = re.fullmatch(r'(.*?)([0-9]+)(_?\.png)', first.name)
    require(match, '请提供 SaveImage 批次的第一张 PNG')
    prefix, serial, suffix = match.groups()
    frames = []
    for i in range(length):
        path = first.with_name(f'{prefix}{int(serial)+i:0{len(serial)}d}{suffix}')
        raw = path.read_bytes()
        with Image.open(BytesIO(raw)) as im:
            require(im.format == 'PNG' and not im.is_animated and list(im.size) == size,
                    f'无效帧：{path.name}')
            im.verify()
        frames.append(raw)
    return frames


def finish(shot, first, master, target):
    cfg = parse((shot / 'h3/timing.json').read_bytes())
    inputs = parse((shot / 'h3/inputs.lock.json').read_bytes())
    style = parse((shot / 'style-selection.json').read_bytes())
    part = parse((shot / 'part.json').read_bytes())
    count, length, anchor = timeline(part, cfg, style)
    require(inputs['lock_sha256'] == style['lock_sha256'] == digest((shot / 'request.lock.json').read_bytes()),
            '原画版本不符')
    require((inputs['kept'], inputs['pad'], inputs['anchor']) == (count, length-count, anchor), '时间映射与输入不符')
    require(master.suffix.lower() == '.wav' and digest(master.read_bytes()) == inputs['master_sha256'],
            '需要原速母带，不是条件音')
    with wave.open(str(master), 'rb') as src:
        start, stop = cfg['song']['samples']
        require(src.getparams()[:4] == (2, 2, 48000, stop-start), '原声采样不符')
    require(target.suffix.lower() == '.mp4' and not target.exists(), '需要新的 MP4 目标文件')
    frames = batch(first, length, cfg['delivery_size'])
    rate = '%d/%d' % tuple(cfg['delivery_fps'])
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'image2pipe', '-framerate', rate,
                    '-vcodec', 'png', '-i', 'pipe:0', '-i', str(master), '-map', '0:v', '-map', '1:a',
                    '-vf', 'scale=iw:ih:out_color_matrix=bt709:out_range=tv,format=yuv420p',
                    '-c:v', 'libx264', '-preset', 'slow', '-crf', '13', '-threads', '6', '-colorspace', 'bt709',
                    '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv', '-c:a', 'aac',
                    '-ar', '48000', '-ac', '2', '-b:a', '256k', '-movflags', '+faststart', str(target)],
                   input=b''.join(frames[:count]), check=True)
    print(f'{length} → {count} frames at {rate} · {digest(target.read_bytes())} · {target}')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--shot', type=Path, default=DEFAULT_SHOT)
    cli.add_argument('first', type=Path)
    cli.add_argument('master', type=Path)
    cli.add_argument('target', type=Path)
    args = cli.parse_args()
    finish(args.shot, args.first, args.master, args.target)
