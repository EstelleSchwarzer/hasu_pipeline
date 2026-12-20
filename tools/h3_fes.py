#!/usr/bin/env python3
"""Rebuild media for an H3 motion *trial* from a confirmed style still. No network or approval side effects."""
import argparse
from fractions import Fraction
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave

import av
from PIL import Image

from keyart_v1.archive import validate_png
from keyart_v1.recipe import compile_recipe, digest, encode, parse, require, under, write_once, TEAM


def timeline(part, timing, style):
    count = part['end_exclusive'] - part['start']
    length = timing['model_length']
    anchor = style['fes_frame'] - part['start']
    require(timing['delivery_frames'] == [0, count] and 0 <= anchor < count, '成片范围或 B03 锚点越界')
    require(length >= 5 and length % 17 == 5 and count <= length < count + 17, 'H3 需要覆盖本镜的最短 17k+5 网格')
    require(timing['model_fps'] == 24 and timing['pad'] == 'hold_last', 'H3 只能在切点外补尾')
    start, stop = timing['song']['samples']
    rate = Fraction(*timing['delivery_fps'])
    require(stop - start == round(count * 48000 / rate) and start >= 0, '母版取样数不符')
    return count, length, anchor


def sound(pcm):
    buf = BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((2, 2, 48000, 0, 'NONE', ''))
        wav.writeframes(pcm)
    return buf.getvalue()


def live_frames(path, part, size):
    require(digest(path.read_bytes()) == part['sha256'], '现场片源散列不符')
    fps, first, stop = part['fps'], part['start'], part['end_exclusive']
    frames = []
    with av.open(str(path)) as src:
        stream = src.streams.video[0]
        require(stream.average_rate == fps and stream.start_time == 0, '现场时基不符')
        src.seek(int(first / stream.time_base / fps), stream=stream)
        for f in src.decode(stream):
            n = f.pts * stream.time_base * fps
            if n < first:
                continue
            if n >= stop:
                break
            require(n == first + len(frames), '现场丢帧或时间戳错位')
            frames.append(f.to_image().resize(size, getattr(Image, 'Resampling', Image).LANCZOS))
    require(len(frames) == stop-first, '未读完整镜头')
    return frames


def prepare(recipe, still, out):
    recipe.verify(sources_only=True)
    shot = recipe.directory
    part = parse((shot/'part.json').read_bytes())
    style = recipe.style_selection()
    require(style, '未选择画风试样')
    cfg = parse((shot/'h3/timing.json').read_bytes())
    data = still.read_bytes()
    validate_png(style['original'], data)
    count, length, anchor = timeline(part, cfg, style)
    inputs = {}

    def put(name, raw):
        filename = cfg['prefix'] + '_' + name
        require(Path(filename).name == filename, '需要简单文件名')
        write_once(under(out/'input', filename), raw)
        inputs[filename] = digest(raw)

    put(style['beat'] + '.png', data)
    with Image.open(BytesIO(data)) as im:
        for key, box in cfg['portrait_crops'].items():
            x, y, r, b = box
            require(0 <= x < r <= im.width and 0 <= y < b <= im.height, '参考裁切越界')
            buf = BytesIO()
            im.crop(box).convert('RGB').save(buf, 'PNG')
            put(key + '.png', buf.getvalue())

    size = tuple(cfg['reference_size'])
    frames = live_frames(under(recipe.media, part['file']), part, size)
    # Keep one frame per source PTS. The 24 fps conditioning clip is intentionally slower.
    raw = b''.join(frames[min(j,count-1)].tobytes() for j in range(length))
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/'motion.mp4'
        subprocess.run(['ffmpeg','-v','error','-nostdin','-n','-f','rawvideo','-s','%dx%d' % size,
            '-framerate','24','-pix_fmt','rgb24','-i','pipe:0','-an','-c:v','libx264','-crf','10','-preset','fast',
            '-threads','3','-pix_fmt','yuv420p','-movflags','+faststart',str(path)], input=raw, check=True)
        video = path.read_bytes()
    with av.open(BytesIO(video)) as src:
        v = src.streams.video[0]
        require(v.average_rate == 24 and not src.streams.audio and
                [f.pts * v.time_base * 24 for f in src.decode(v)] == list(range(length)), '参考视频时间轴错位')
    put('live.mp4', video)
    song = cfg['song']
    audio = under(recipe.media, song['file']).read_bytes()
    require(digest(audio) == song['sha256'] and song['format'] == 's16le stereo 48000 Hz', '原声不匹配')
    start, stop = song['samples']
    require(len(audio) >= stop*4, '原声长度不足')
    master = sound(audio[start*4:stop*4])
    write_once(out/'master.wav', master)
    speed = 24 / float(Fraction(*cfg['delivery_fps']))
    cue = subprocess.check_output(['ffmpeg','-nostdin','-v','error','-f','s16le','-ar','48000','-ac','2',
        '-i','pipe:0','-af',f'atempo={speed:.12f},apad,atrim=end_sample={2000*length}',
        '-f','s16le','pipe:1'], input=audio[start*4:(start+round(2000*length*speed))*4])
    require(len(cue) == length*2000*4, 'H3 条件音长度不符')
    put('cue.wav', sound(cue))
    manifest = dict(inputs=inputs, master_sha256=digest(master), anchor=anchor,
                    kept=count, pad=length-count, lock_sha256=recipe.sha)
    lock = shot/'h3/inputs.lock.json'
    if lock.exists():
        require(parse(lock.read_bytes()) == manifest, 'H3 输入与冻结版不符，请核对编码器和素材版本')
    write_once(out/'inputs.json', encode(manifest))
    return manifest


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--shot', type=Path, required=True)
    cli.add_argument('--workspace', type=Path, default=TEAM.parent)
    cli.add_argument('--still', required=True, type=Path)
    cli.add_argument('--out', required=True, type=Path)
    args = cli.parse_args()
    print(encode(prepare(compile_recipe(args.shot, args.workspace), args.still, args.out)).decode())
