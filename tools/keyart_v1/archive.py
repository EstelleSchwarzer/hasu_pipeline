"""Bind original PNGs to guard receipts; only human-selected images reach the handoff."""
from io import BytesIO
import re

from .recipe import HEX, digest, encode, fields, parse, require, text, write_once


def location(recipe, *parts):
    path = recipe.directory
    for part in parts:
        require(part not in ('', '.', '..') and '/' not in part and '\\' not in part, '不合法的归档路径')
        path = path / part
        require(not path.is_symlink(), f'拒绝符号链接：{path}')
    return path


def receipt(recipe, asset):
    require(re.fullmatch(r'img_[0-9a-f]{32}', asset), 'asset_id 格式应为 img_ 后接 32 位小写十六进制')
    path = location(recipe, 'private', 'receipts', asset + '.json')
    require(path.is_file(), f'缺少 DSH 成功回执：{asset}；不要用历史图代替')
    row = parse(path.read_bytes())
    fields(row, 'schema lock_sha256 beat asset_id sha256 size requested_model requested_size '
                'reported_model reported_quality reported_background', 'DSH 回执')
    require(row['schema'] == 'hasu.receipt/v1' and row['asset_id'] == asset and row['lock_sha256'] == recipe.sha,
            '回执与候选、版本或锁不匹配')
    req = recipe.request(row['beat'])
    require(row['requested_model'] == req['model'] and row['requested_size'] == req['size'], '回执请求型号或尺寸不匹配')
    require(re.fullmatch(HEX, row['sha256']), '非法原图指纹')
    require(isinstance(row['size'], list) and len(row['size']) == 2 and
            all(type(x) is int and x > 0 for x in row['size']), '回执缺少有效原图尺寸')
    for key in ('reported_model', 'reported_quality', 'reported_background'):
        if row[key] is not None:
            require(re.fullmatch(r'[A-Za-z0-9._-]{1,128}', row[key]), f'{key} 不是有效标识')
    return row


def validate_png(row, data):
    from PIL import Image
    require(digest(data) == row['sha256'], 'PNG 与原始回执 SHA-256 不符')
    with Image.open(BytesIO(data)) as im:
        require(im.format == 'PNG' and not im.is_animated, '只收静态原始 PNG')
        require(list(im.size) == row['size'], '原始 PNG 与回执尺寸不符')
        w, h = im.size
        require(655360 <= w*h <= 8294400 and abs(w - h*16/9) <= 2, '非预期的 16:9 原画尺寸')
        im.verify()
    with Image.open(BytesIO(data)) as im:
        im.load()
        if 'A' in im.getbands() or 'transparency' in im.info:
            require(im.convert('RGBA').getchannel('A').getextrema() == (255, 255), '要求不透明原画')


def ingest(recipe, asset, source):
    row = receipt(recipe, asset)
    data = source.read_bytes()
    validate_png(row, data)
    dest = location(recipe, 'private', 'originals', asset + '.png')
    write_once(dest, data)
    return dest


def candidate(recipe, asset):
    row = receipt(recipe, asset)
    data = location(recipe, 'private', 'originals', asset + '.png').read_bytes()
    validate_png(row, data)
    return row, data


def review_record(recipe, row, outcome, reviewer, reason):
    require(outcome in ('approve', 'reject'), '审核结论只能是 approve 或 reject')
    if outcome == 'approve':
        req = recipe.request(row['beat'])
        model = row['reported_model']
        require(model is None or re.fullmatch(re.escape(req['model']) + r'(-\d{4}-\d\d-\d\d)?', model),
                '服务端报告了其他型号，不能批准')
        for key in ('quality', 'background'):
            require(req.get(key, 'auto') == 'auto' or row['reported_' + key] in (None, req[key]), f'服务端 {key} 与指定值不符')
    return {**row, 'schema': 'hasu.review/v1', 'decision': outcome,
            'reviewer': text(reviewer, '审核人'), 'reason': text(reason, '审核理由')}


def decision_path(recipe, asset):
    return location(recipe, 'reviews', asset + '.json')


def decide(recipe, asset, outcome, reviewer, reason):
    row, _ = candidate(recipe, asset)
    review = review_record(recipe, row, outcome, reviewer, reason)
    if outcome == 'approve':
        for path in location(recipe, 'reviews').glob('img_*.json'):
            other = parse(path.read_bytes())
            require(other['decision'] != 'approve' or other['beat'] != row['beat'] or other['asset_id'] == asset,
                    '这一拍已有入选原画，新选择请另开修订版')
    path = decision_path(recipe, asset)
    write_once(path, encode(review))
    return path


def decision(recipe, row):
    path = decision_path(recipe, row['asset_id'])
    if not path.exists():
        return None
    saved = parse(path.read_bytes())
    expected = review_record(recipe, row, saved['decision'], saved['reviewer'], saved['reason'])
    require(saved == expected, f'审核记录不匹配：{path.name}')
    return saved


def handoff(recipe):
    """Re-verify all three originals before writing anything. No ComfyUI connection."""
    selected = {}
    for path in location(recipe, 'reviews').glob('*.json'):
        row = receipt(recipe, path.stem)
        review = decision(recipe, row)
        if review['decision'] == 'approve':
            beat = row['beat']
            require(beat not in selected, f'{beat} 有多张入选原画')
            _, data = candidate(recipe, path.stem)
            selected[beat] = (review, data)
    missing = sorted(set(recipe.lock['beats']) - selected.keys())
    require(not missing, '以下拍位尚未批准：' + '、'.join(missing))
    require(len({r['sha256'] for r, _ in selected.values()}) == len(selected), '不同动作误用同一张图')
    prefix = f"{recipe.lock['shot']}_{recipe.lock['revision']}_{recipe.sha[:12]}"
    root = location(recipe, 'output', prefix)
    manifest = {'schema': 'hasu.comfy-plates/v1', 'lock_sha256': recipe.sha, 'plates': []}
    graph = {}
    for index, (beat, timing) in enumerate(recipe.lock['beats'].items()):
        row, data = selected[beat]
        filename = f"{beat}_{row['sha256'][:12]}.png"
        name = f'{prefix}/{filename}'
        write_once(location(recipe, 'output', prefix, 'input', prefix, filename), data)
        manifest['plates'].append({'beat': beat, **timing, 'image': name, 'sha256': row['sha256'],
                                   'size': row['size'], 'review_sha256': digest(encode(row))})
        load = str(index*2 + 1)
        graph[load] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        graph[str(index*2 + 2)] = {'class_type': 'PreviewImage', 'inputs': {'images': [load, 0]}}
    write_once(location(recipe, 'output', prefix, 'preview.api.json'), encode(graph))
    write_once(location(recipe, 'output', prefix, 'plates.json'), encode(manifest))
    return root
