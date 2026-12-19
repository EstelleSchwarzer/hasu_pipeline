"""Offline consistency check for the single-take H3 guided profile (no media or GPU)."""

import argparse
import hashlib
import json
from pathlib import Path


PROFILE = Path(__file__).resolve().parents[1] / 'profiles' / 'h3-guided.json'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def frame_list(values, length, label):
    require(all(type(v) is int and 0 <= v < length for v in values), f'{label}: 帧号越界')
    require(values == sorted(set(values)), f'{label}: 帧号须严格递增')


def check(directory):
    shot = json.loads((directory / 'shot.json').read_bytes())
    profile = json.loads(PROFILE.read_bytes())
    raw = (directory / 'workflow.api.json').read_bytes()
    require(hashlib.sha256(raw).hexdigest() == shot['workflow_sha256'], 'API 快照 SHA-256 不符')
    graph = json.loads(raw)

    def one(kind):
        nodes = [node['inputs'] for node in graph.values() if node['class_type'] == kind]
        require(len(nodes) == 1, f'本配置需要一个 {kind} 节点')
        return nodes[0]

    def linked(edge, kind):
        node = graph[edge[0]]
        require(node['class_type'] == kind and edge[1] == 0, f'预期连接到 {kind} 的第一个输出')
        return node['inputs']

    require(shot['schema'] == 1 and shot['profile'] == profile['id'], '不支持此镜头卡或配置')
    base = one('MiniMaxH3ReferenceToVideo')
    length = shot['frames']
    require(type(length) is int and length >= 5 and length % 17 == 5, 'H3 帧数必须满足 5 + 17k')
    require(length == base['length'], '模型帧数不符')
    require(shot['seed'] == one('RandomNoise')['noise_seed'], '种子不符')
    lora = one('LoraLoaderModelOnly')
    scheduler = one('BasicScheduler')
    actual = {
        'size': [base['width'], base['height']],
        'fps': [one('CreateVideo')['fps'], 1],
        'model': one('UNETLoader')['unet_name'],
        'text_encoder': one('CLIPLoader')['clip_name'],
        'video_vae': linked(base['vae'], 'VAELoader')['vae_name'],
        'audio_vae': linked(base['audio_vae'], 'VAELoader')['vae_name'],
        'lora': lora['lora_name'], 'strength': lora['strength_model'],
        'sampler': one('KSamplerSelect')['sampler_name'],
        'scheduler': scheduler['scheduler'], 'steps': scheduler['steps'],
    }
    for name, value in actual.items():
        require(value == profile[name], f'配置不符: {name}')

    external = shot['external']
    actor = linked(base['ref_images.ref_image_0'], 'LoadImage')
    motion = linked(base['ref_videos.ref_video_0'], 'GetVideoComponents')
    require(actor['image'] == external['identity']['comfy_input'], '身份图不符')
    video = linked(motion['video'], 'LoadVideo')
    require(video['file'] == external['motion']['comfy_input'], '动作参考不符')

    # Trace the actual conditioning chain, not the JSON serialization order.
    guides = shot['guides']
    require(guides, '缺少定时原画')
    frame_list([g['guide_frame'] for g in guides], length, '原画')
    edge = one('BasicGuider')['conditioning']
    for g in reversed(guides):
        node = linked(edge, 'MiniMaxH3AddGuide')
        require(node['frame_idx'] == g['guide_frame'], f"{g['key']}: 引导帧不符")
        image = linked(node['image'], 'LoadImage')
        require(image['image'] == g['comfy_input'], f"{g['key']}: 原画引用不符")
        edge = node['positive']
    linked(edge, 'MiniMaxH3ReferenceToVideo')

    edit = shot['edit']
    start, end = edit['span']
    frame_list(edit['native_omit'], length, '舍弃表')
    require(0 <= start < end and end - start == length - len(edit['native_omit']), '剪辑帧数不符')
    require(edit['fps'] == profile['fps'], '本配置仅支持同帧率选取')
    return f"{shot['unit_id']} / {shot['take_id']}: {length} → {end-start} 帧，{len(guides)} 张引导；未检查仓外媒体"


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='包含 shot.json 与 workflow.api.json 的镜头目录')
    args = parser.parse_args()
    try:
        print(check(args.directory))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        parser.error(str(error))
