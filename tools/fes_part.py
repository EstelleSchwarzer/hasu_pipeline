#!/usr/bin/env python3
"""Prepare DB103_B reference plates from a verified local cut; never render a new still."""
import argparse
from io import BytesIO
from pathlib import Path

import av
from PIL import Image

from keyart_v1.recipe import DEFAULT_SHOT, TEAM, digest, parse, require, under, write_once


def sequence(media, part):
    path = under(media, part['file'])
    require(digest(path.read_bytes()) == part['sha256'], '不是已登记的现场原片')
    fps, start, stop = part['fps'], part['start'], part['end_exclusive']
    ids = part['samples']
    require(len(ids) == 9 and ids == sorted(set(ids)) and ids[0] == start and ids[-1] == stop-1,
            '顺序图必须覆盖本镜头且不越切点')
    cells = Image.new('RGB', (1920, 1080))
    checked = []
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        require(stream.average_rate == fps and stream.start_time == 0, '原片帧率或起点不符')
        video.seek(int(start / stream.time_base / fps), stream=stream)
        for frame in video.decode(stream):
            t = frame.pts * stream.time_base * fps
            require(t.denominator == 1, '时间戳不在原片网格上')
            n = int(t)
            if n < start:
                continue
            if n >= stop:
                break
            checked.append(n)
            if n not in ids:
                continue
            im = frame.to_image()
            if str(n) in part['frames']:
                raw = (path.parent / f'live_{n}.png').read_bytes()
                require(digest(raw) == part['frames'][str(n)], f'现场截图 {n} 指纹不符')
                with Image.open(BytesIO(raw)) as cached:
                    require(im.size == cached.size and im.tobytes() == cached.convert('RGB').tobytes(),
                            f'现场截图与原片 PTS {n} 不一致')
            index = ids.index(n)
            cells.paste(im.resize((640, 360), getattr(Image, 'Resampling', Image).LANCZOS),
                        (640*(index % 3), 360*(index // 3)))
    require(checked == list(range(start, stop)), '镜头内有缺帧或重复帧')
    require(set(part['frames']) <= set(map(str, ids)), '有入选拍不在顺序图内')
    print(f'{start}–{stop-1} / {fps} fps · {len(checked)} 帧 · {len(part["frames"])} 张目标帧逐像素一致')
    return cells


def prepare(media, shot):
    part = parse((shot / 'part.json').read_bytes())
    panels = parse((shot / 'panels.json').read_bytes())
    out = under(media, panels['root'])

    def save(name, image):
        payload = BytesIO()
        image.save(payload, 'PNG')
        write_once(out / name, payload.getvalue())
        print(digest(payload.getvalue()), name)

    def strip(items, w, h):
        result = Image.new('RGB', (w * len(items), h), 'white')
        for i, item in enumerate(items):
            raw = under(media, item['file']).read_bytes()
            require(digest(raw) == item['sha256'], f'拼版原件已变化：{item["file"]}')
            with Image.open(BytesIO(raw)) as source:
                im = source.convert('RGB')
                if 'crop' in item:
                    x, y, r, b = item['crop']
                    require(0 <= x < r <= im.width and 0 <= y < b <= im.height, '裁切越界')
                    im = im.crop((x, y, r, b))
                require(im.size == (w, h), '拼版不拉伸')
                result.paste(im, (i*w, 0))
        return result

    save('timeline.png', sequence(media, part))
    save('faces.png', strip(panels['faces'], 680, 640))
    save('costumes.png', strip(panels['costumes'], 480, 1080))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--workspace', type=Path, default=TEAM.parent)
    cli.add_argument('--shot', type=Path, default=DEFAULT_SHOT)
    args = cli.parse_args()
    prepare(args.workspace, args.shot)
