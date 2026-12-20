"""Build an offline reviewer copy. Never use review JPEGs as generation inputs."""
from base64 import b64encode
from io import BytesIO
from pathlib import Path

from PIL import Image

from .archive import candidate, decision, location, validate_png
from .recipe import compare_args, digest, encode, parse, require, write_once


def preview(data, width):
    with Image.open(BytesIO(data)) as im:
        im = im.convert('RGB')
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.Resampling.LANCZOS
                           if hasattr(Image, 'Resampling') else Image.LANCZOS)
        jpeg = BytesIO()
        im.save(jpeg, 'JPEG', quality=94, subsampling=0, optimize=True)
    return 'data:image/jpeg;base64,' + b64encode(jpeg.getvalue()).decode('ascii')


def render(recipe):
    def asset(row, width):
        return {**{k: v for k, v in row.items() if k != 'file'},
                'src': preview(recipe.asset(row).read_bytes(), width)}

    board = {'lock': recipe.lock, 'sha': recipe.sha,
             'refs': [asset(x, 1200) for x in recipe.art['references']],
             'live': {k: asset(row, 1500) for k, row in recipe.frames.items()},
             'masters': [asset(x, 1400) for x in recipe.art['review_only']], 'candidates': [], 'trials': []}
    # A manual study is visual evidence only. Never mix it into the approval queue.
    if recipe.frames:
        selection = recipe.style_selection()
        for path in sorted(location(recipe, 'output').glob('*-trial-*/*.json')):
            record = location(recipe, 'output', path.parent.name, path.name)
            row = parse(record.read_bytes())
            require(row['schema'] == 'hasu.manual-trial/v1' and row['production_receipt'] is False
                    and row['preflight_lock_sha256'] == recipe.sha, '试样记录与锁不符')
            beat = row['beat']
            compare_args(recipe.request(beat), row['arguments_as_entered'])
            png = location(recipe, 'output', path.parent.name, row['original']['file'])
            require(png == record.with_suffix('.png'), '试样与记录必须同名')
            data = png.read_bytes()
            validate_png(row['original'], data)
            reference = bool(selection and selection['beat'] == beat and
                             selection['original']['sha256'] == row['original']['sha256'])
            kind = '画风基准' if reference else '现场构图试样'
            board['trials'].append({'beat': beat, 'src': preview(data, 1672), 'trial': True, 'style': reference,
                                    'label': f'{beat} · {kind} {row["original"]["sha256"][:8]}'})
        board['trials'].sort(key=lambda row: not row['style'])
    for path in sorted(location(recipe, 'private', 'originals').glob('img_*.png')):
        row, data = candidate(recipe, path.stem)
        board['candidates'].append({**row, 'src': preview(data, 1400), 'review': decision(recipe, row)})
    order = list(recipe.lock['beats'])
    board['candidates'].sort(key=lambda item: (order.index(item['beat']),
                              (item['review'] or {}).get('decision') != 'approve'))
    template = Path(__file__).with_name('board.html').read_text(encoding='utf-8')
    payload = encode(board).decode().replace('<', r'\u003c')
    html = template.replace('/*__BOARD__*/null', payload).encode()
    path = location(recipe, 'output', 'review-' + digest(html)[:12] + '.html')
    write_once(path, html)
    return path
