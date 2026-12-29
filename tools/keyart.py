#!/usr/bin/env python3
"""GPT Image 原画生产 · 默认现场构图版，编译、预检和交接，永不发起生成请求。"""
import argparse
from pathlib import Path
import sys

from keyart_v1 import archive
from keyart_v1.recipe import (DEFAULT_SHOT, TEAM, compare_args, compile_recipe, encode,
                              parse, require, text)


def arguments():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--shot', type=Path, default=DEFAULT_SHOT, help='镜头修订目录，默认 DB103_B/v2，旧版双人试验需显式指定 v1')
    cli.add_argument('--workspace', type=Path, default=TEAM.parent, help='仓外素材根目录')
    cmds = cli.add_subparsers(dest='cmd', required=True)
    cmds.add_parser('freeze', help='校验五张参考并首次冻结；绝不覆盖已有锁')
    check = cmds.add_parser('check', help='重新编译并对比锁与五张实图')
    check.add_argument('--sources-only', action='store_true', help='仅核对文本源与锁，不能据此出图')
    cmds.add_parser('refs', help='列出当前会话需要 read_image 的附件').add_argument('beat', nargs='?', help='含现场帧时必填')
    cmds.add_parser('board', help='生成只读离线审片台，包含画风参考、拍位、精确请求与候选')
    cmds.add_parser('request', help='输出单拍完整 DSH 参数 JSON').add_argument('beat')
    verify = cmds.add_parser('verify', help='核对待发参数，文件用 - 表示标准输入')
    verify.add_argument('beat')
    verify.add_argument('file')
    config = cmds.add_parser('guard-config', help='仅打印 DSH 插件的会话配置，不安装、不启用')
    config.add_argument('--session-id', required=True)
    config.add_argument('beats', nargs='+')
    ingest = cmds.add_parser('ingest', help='按插件回执接收 DSH 返回的原始 PNG')
    ingest.add_argument('asset', help='img_ 开头的 DSH 原图标识')
    ingest.add_argument('original', type=Path, help='工具返回的 original 原件，非预览')
    review = cmds.add_parser('review', help='记录人工决定，只能写入一次')
    review.add_argument('asset')
    review.add_argument('decision', choices=('approve', 'reject'))
    review.add_argument('--reviewer', required=True)
    review.add_argument('--reason', required=True)
    cmds.add_parser('handoff', help='全部审定后导出 ComfyUI 输入、清单及预览 API 图')
    return cli


def output(obj):
    sys.stdout.buffer.write(encode(obj))


def run(args):
    recipe = compile_recipe(args.shot, args.workspace)
    action = args.cmd
    sources_only = getattr(args, 'sources_only', False)
    recipe.verify(sources_only=sources_only, freeze=action == 'freeze')
    if action in ('check', 'freeze'):
        print(f"{recipe.lock['shot']} / {recipe.lock['revision']} · {' '.join(recipe.lock['beats'])}")
        print('文本与锁一致；未核对仓外图像' if sources_only else
              f'文本与锁一致 · 每拍五图 · 共 {len(recipe.assets())} 张原图 SHA-256 通过')
        print('lock SHA-256:', recipe.sha)
        if selection := recipe.style_selection():
            print('已确认画风 · 非生产回执：', selection['original']['media_id'])
    elif action == 'refs':
        output([{'slot': item['slot'], 'read_image': str(recipe.asset(item)),
                 'attachmentId': 'sha256:' + item['sha256']} for item in recipe.references(args.beat)])
    elif action == 'request':
        output(recipe.request(args.beat))
    elif action == 'verify':
        raw = sys.stdin.buffer.read() if args.file == '-' else Path(args.file).read_bytes()
        compare_args(recipe.request(args.beat), parse(raw))
        print(f'{args.beat}：请求逐项一致 · 未发送')
    elif action == 'guard-config':
        for beat in args.beats:
            recipe.request(beat)
        require(len(set(args.beats)) == len(args.beats), '不要重复授权同一拍')
        require(len(args.session_id) <= 512, 'sessionId 过长')
        for path in archive.location(recipe, 'private', 'receipts').glob('*.json'):
            beat = archive.receipt(recipe, path.stem)['beat']
            require(beat not in args.beats, f'{beat} 已有成功回执；请先核查原件，重拍须另建版本')
        output({'sessionId': text(args.session_id, 'sessionId'), 'lockPath': str(recipe.lock_path),
                'lockSha256': recipe.sha, 'beats': args.beats})
    elif action == 'ingest':
        print(archive.ingest(recipe, args.asset, args.original))
    elif action == 'review':
        print(archive.decide(recipe, args.asset, args.decision, args.reviewer, args.reason))
    elif action == 'handoff':
        print(archive.handoff(recipe))
    elif action == 'board':
        from keyart_v1.board import render
        print(render(recipe))


if __name__ == '__main__':
    parser = arguments()
    try:
        run(parser.parse_args())
    except (OSError, ValueError, TypeError, SyntaxError, KeyError, AttributeError, ImportError) as exc:
        parser.error(str(exc))
