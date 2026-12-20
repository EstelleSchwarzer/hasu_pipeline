"""Deterministic GPT Image compilation for Fes shots and legacy two-singer studies."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from string import Template

PIPELINE = Path(__file__).resolve().parents[2]
TEAM = PIPELINE.parent
DEFAULT_SHOT = TEAM / 'event_record_anime_103/episodes/OP/shots/DB103_B/v2'
TOOL = 'codex_image_generate'
SLOTS = ['left_face', 'right_face', 'light_and_ink', 'left_costume', 'right_costume']
FES_SLOTS = ['fes_frame', 'fes_part', 'faces', 'light_and_ink', 'costumes']
HEX = r'[0-9a-f]{64}'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode()


def parse(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 'JSON 有重复键')
        return obj
    return json.loads(raw, object_pairs_hook=unique)


def fields(obj, keys, label):
    require(isinstance(obj, dict), f'{label} 必须是对象')
    diff = sorted(set(obj) ^ set(keys.split()))
    require(not diff, f'{label} 缺少或多余字段：{diff}')


def text(value, label):
    require(isinstance(value, str) and value.strip() == value and value and '\n' not in value
            and '\r' not in value and '\x00' not in value, f'{label} 应为一行非空文字')
    return value


def under(root, relative):
    path = Path(text(relative, '文件路径'))
    require(not path.is_absolute() and '..' not in path.parts and '\\' not in relative,
            f'只接受仓内或素材根下的相对路径：{relative}')
    root = root.resolve()
    resolved = (root / path).resolve()
    require(resolved.is_relative_to(root), f'路径越界：{relative}')
    return resolved


def write_once(path, data):
    """Idempotent retries are fine, silent replacement of a frozen file is not."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink(), f'拒绝符号链接：{path}')
    try:
        with path.open('xb') as f:
            f.write(data)
    except FileExistsError:
        require(path.read_bytes() == data, f'已有不同记录，拒绝覆盖：{path}；请另建修订版')


def compare_args(expected, actual):
    fields(actual, ' '.join(expected), '请求')
    for name in expected.keys() - {'referenceImages'}:
        require(expected[name] == actual[name], f'请求不匹配：{name}')
    refs = actual['referenceImages']
    require(isinstance(refs, list) and len(refs) == len(SLOTS), '请求必须恰好包含五张图')
    for i, (wanted, got) in enumerate(zip(expected['referenceImages'], refs), 1):
        require(got == wanted, f'请求图 {i} 内容、次序或参数不符')


@dataclass(frozen=True)
class Recipe:
    directory: Path
    media: Path
    art: dict
    lock: dict
    frames: dict

    def references(self, beat=None):
        if self.frames:
            require(beat in self.frames, '请指定现场拍位：refs ' + '|'.join(self.frames))
            return [self.frames[beat], *self.art['references']]
        require(beat is None or beat in self.lock['beats'], f'未锁定的拍位：{beat}')
        return self.art['references']

    def assets(self):
        return [*self.frames.values(), *self.art['references']]

    @property
    def lock_path(self):
        return self.directory / 'request.lock.json'

    @property
    def sha(self):
        return digest(encode(self.lock))

    def request(self, beat):
        require(beat in self.lock['requests'], f'未锁定的拍位：{beat}')
        return self.lock['requests'][beat]

    def asset(self, item):
        path = under(self.media, item['file'])
        require(digest(path.read_bytes()) == item['sha256'], f'素材 SHA-256 不符：{item["file"]}')
        return path

    def style_selection(self):
        """A style direction can be confirmed without promoting a manual study to a production plate."""
        path = self.directory / 'style-selection.json'
        if not path.exists():
            return None
        require(not path.is_symlink(), '画风选择不能是符号链接')
        row = parse(path.read_bytes())
        require(row['schema'] == 'hasu.style-selection/v1' and row['decision'] == 'style-confirmed'
                and row['lock_sha256'] == self.sha and row['beat'] in self.lock['beats']
                and row['fes_frame'] == self.lock['beats'][row['beat']]['fes_frame'], '画风选择与锁或拍位不符')
        require(row['origin'] == 'hasu.manual-trial/v1' and row['production_receipt'] is False
                and re.fullmatch(HEX, row['original']['sha256']), '手动基准不能作为生产回执')
        return row

    def verify(self, *, sources_only=False, freeze=False):
        self.style_selection()
        if not sources_only:
            for item in self.assets():
                self.asset(item)
        if freeze:
            require(not sources_only, '未检查五图，不能冻结')
            write_once(self.lock_path, encode(self.lock))
        require(self.lock_path.is_file() and not self.lock_path.is_symlink(), '缺少常规 request.lock.json；新修订版请先 freeze')
        existing = self.lock_path.read_bytes()
        if existing != encode(self.lock):
            old = parse(existing)
            require(isinstance(old, dict), '锁文件结构错误')
            changed = [k for k, v in self.lock['sources'].items() if old.get('sources', {}).get(k) != v]
            raise ValueError('锁与重新编译的请求不符。变化：' + (', '.join(changed) or '锁文件本身') + '；请复核差异，不要自动更新锁')


def compile_recipe(directory=DEFAULT_SHOT, media=TEAM.parent, *, pipeline=PIPELINE, library=TEAM / 'hasu_art_library'):
    directory = directory.resolve()
    sources = {}

    def source(root, relative, label):
        raw = under(root, relative).read_bytes()
        sources[label] = {'file': relative, 'sha256': digest(raw)}
        return raw

    shot = parse(source(directory, 'shot.json', 'shot'))
    fields(shot, 'schema shot revision title profile art source camera beats', '镜头卡')
    live = shot['schema'] == 'hasu.live-fes/v2'
    require(live or shot['schema'] == 'hasu.live-duo/v1', '不支持的镜头卡')
    frames = {}
    if live:
        part = parse(source(directory, 'part.json', 'part'))
        panels = parse(source(directory, 'panels.json', 'panels'))
        fields(part, 'file sha256 fps start end_exclusive op_start samples frames role', '现场段落')
        fields(panels, 'root faces costumes', '拼版清单')
        under(media, part['file'])
        require(re.fullmatch(HEX, part['sha256']) and part['fps'] == 30, '现场片源不符')
        samples = part['samples']
        require(len(samples) == 9 and all(type(n) is int for n in samples)
                and samples == sorted(set(samples)) and samples[0] == part['start'] >= 0
                and samples[-1] == part['end_exclusive'] - 1, '九帧必须按顺序覆盖本镜，不能越过切点')
        require(set(part['frames']) == {str(b['fes_frame']) for b in shot['beats']}
                and len(set(part['frames'].values())) == len(shot['beats']), '目标帧应逐拍对应且不能复用')
        for beat in shot['beats']:
            n = beat['fes_frame']
            require(n in samples and n - part['start'] == beat['op_frame'] - part['op_start'],
                    '现场拍位与本镜时间表不符')
            frames[beat['id']] = {'slot': 'fes_frame', 'role': text(part['role'], '目标帧职责'),
                                   'file': str(Path(part['file']).with_name(f'live_{n}.png')),
                                   'sha256': part['frames'][str(n)]}
    for key in ['shot', 'revision']:
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', shot[key]), f'{key} 无效')
    require(directory.name == shot['revision'] and directory.parent.name == shot['shot'], '目录尾部必须为 <shot>/<revision>')
    profile = parse(source(pipeline, shot['profile'], 'profile'))
    fields(profile, 'schema tool settings slots style template', '出图配置')
    require(profile['schema'] == 'hasu.image-profile/v1' and profile['tool'] == TOOL, '不支持的出图入口')
    settings = profile['settings']
    fields(settings, 'model size background' if live else 'model quality size background', '模型参数')
    require(settings['model'] == 'gpt-image-2' and settings.get('quality', 'auto') in ('auto', 'low', 'medium', 'high')
            and settings['background'] == 'opaque', 'v1 只支持 GPT Image 2 不透明横幅')
    size = re.fullmatch(r'([1-9]\d{2,3})x([1-9]\d{2,3})', settings['size'])
    require(size, '尺寸应为像素宽x高')
    w, h = map(int, size.groups())
    require(w*9 == h*16 and w % 16 == h % 16 == 0 and w <= 3840 and 655360 <= w*h <= 8294400,
            '不支持的 16:9 请求尺寸')
    art = parse(source(library, shot['art'], 'art'))
    fields(art, 'schema id status scope identity references review_only', '美术索引')
    require(art['schema'] == 'hasu.reference-set/v1' and art['status'] in ('reference-only', 'approved'), '不可用的美术索引')
    slots = FES_SLOTS if live else SLOTS
    refs = art['references']
    require(isinstance(refs, list) and profile['slots'] == slots, '出图配置与镜型不符')
    for ref in refs:
        fields(ref, 'slot role file sha256', '图像参考')
        text(ref['role'], '参考职责')
    require([r['slot'] for r in refs] == (slots[1:] if live else slots), '图像职责或次序错误')
    if live:
        for ref, name in zip(refs, ['timeline', 'faces', None, 'costumes']):
            if name:
                require(ref['file'] == str(Path(panels['root']) / (name + '.png')), '拼版路径与镜头不符')
    all_refs = [*frames.values(), *refs]
    hashes = {r['sha256'] for r in all_refs}
    require(len(hashes) == len(all_refs), '不能重复使用同一张图')
    require(isinstance(art['review_only'], list), '审片对照应为列表')
    for ref in art['review_only']:
        fields(ref, 'label file sha256', '审片对照')
        text(ref['label'], '审片对照说明')
        require(ref['sha256'] not in hashes, '不得把审片母版当作生成参考')
    for item in all_refs + art['review_only']:
        require(re.fullmatch(HEX, item['sha256']), '素材指纹格式错误')
        under(media, item['file'])

    style = source(pipeline, profile['style'], 'style').decode().strip()
    template = Template(source(pipeline, profile['template'], 'template').decode().strip())
    roles = ([part['role']] if live else []) + [r['role'] for r in refs]
    values = {'title': text(shot['title'], '曲名'), 'identity': text(art['identity'], '人物'),
              'style': text(style, '画风'), 'camera': text(shot['camera'], '机位'),
              'roles': '\n'.join(f'图{i}：{role}' for i, role in enumerate(roles, 1))}
    slots = [m['braced'] for m in template.pattern.finditer(template.template)]
    require(None not in slots and sorted(slots) == sorted([*values, 'pose', 'expression']),
            '模板须逐一使用全部 ${变量}，不能重复或省略')
    require(template.template.endswith('这一拍：${pose}\n表情与视线：${expression}'), '最后两行须独立列出动作与表情')
    lock = {'schema': 'hasu.keyart/v1', 'tool': TOOL, 'shot': shot['shot'], 'revision': shot['revision'],
            'sources': sources, 'reference_set': art['id'], 'beats': {}, 'requests': {}}
    recipe = Recipe(directory, media, art, lock, frames)
    require(isinstance(shot['beats'], list) and shot['beats'], '没有拍位')
    previous = {'fes_frame': -1, 'op_frame': -1}
    for beat in shot['beats']:
        fields(beat, 'id label fes_frame op_frame pose expression', '拍位')
        key = beat['id']
        require(re.fullmatch(r'[A-Z][0-9]{2,3}', key) and key not in lock['beats'], '拍位 ID 无效或重复')
        for name in ('fes_frame', 'op_frame'):
            require(type(beat[name]) is int and beat[name] > previous[name], f'{key} {name} 应非负且严格递增')
        previous = beat
        for name in ('label', 'pose', 'expression'):
            text(beat[name], f'{key} {name}')
        prompt = template.substitute(**values, pose=beat['pose'], expression=beat['expression'])
        require(all(r['prompt'] != prompt for r in lock['requests'].values()), f'{key} 与其他拍位请求重复')
        lock['beats'][key] = {k: beat[k] for k in ('label', 'fes_frame', 'op_frame')}
        inputs = [{'attachmentId': 'sha256:' + ref['sha256']} for ref in recipe.references(key)]
        lock['requests'][key] = {**settings, 'prompt': prompt, 'referenceImages': inputs}
    return recipe
