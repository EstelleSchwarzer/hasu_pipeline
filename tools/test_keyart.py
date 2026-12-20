"""Offline regression tests; no original artwork or service access required."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from keyart_v1 import archive
from keyart_v1.board import render
from keyart_v1.recipe import (PIPELINE, SLOTS, compare_args, compile_recipe, digest,
                              encode, parse, write_once)


def png(colour, size=(1672, 941)):
    buf = BytesIO()
    Image.new('RGB', size, colour).save(buf, 'PNG')
    return buf.getvalue()


class KeyartTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.shot = self.root / 'TEST_B/v1'
        self.pipeline = self.root / 'pipeline'
        profile = 'profiles/gpt_image_v1.json'
        for relative in [profile, 'prompts/style/movie_v01.txt', 'prompts/tasks/live_duo_v01.txt']:
            dest = self.pipeline / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PIPELINE / relative, dest)
        self.shot_data = {
            'schema': 'hasu.live-duo/v1', 'shot': 'TEST_B', 'revision': 'v1', 'title': '测试',
            'profile': profile, 'art': 'art.json', 'source': '手工测试', 'camera': '固定',
            'beats': [{'id': key, 'label': key, 'fes_frame': 10+i, 'op_frame': i,
                       'pose': '动作'+key, 'expression': '表情'+key}
                      for i, key in enumerate(['B01', 'B03', 'B06'])]}
        write_once(self.shot / 'shot.json', encode(self.shot_data))
        refs = []
        for i, slot in enumerate(SLOTS):
            data = png((0, i * 50, 128), (128, 72))
            name = f'{i}.png'
            write_once(self.root / name, data)
            refs.append({'slot': slot, 'file': name, 'role': f'图像{i}', 'sha256': digest(data)})
        self.art = {'schema': 'hasu.reference-set/v1', 'id': 'test', 'status': 'reference-only',
                    'scope': '测试', 'identity': '两人', 'references': refs, 'review_only': []}
        write_once(self.root / 'art.json', encode(self.art))
        self.recipe = self.compile()
        self.recipe.verify(freeze=True)

    def compile(self):
        return compile_recipe(self.shot, self.root, pipeline=self.pipeline, library=self.root)

    def fixture(self, beat='B03', n=1, data=None, **updates):
        key = 'img_' + f'{n:032x}'
        data = data if data is not None else png((n, 1, 2))
        src = self.root / (key + '.png')
        write_once(src, data)
        meta = {'schema': 'hasu.receipt/v1', 'beat': beat, 'asset_id': key, 'sha256': digest(data),
                'size': [1672, 941], 'lock_sha256': self.recipe.sha, 'requested_model': 'gpt-image-2',
                'requested_size': '1792x1008', 'reported_model': None, 'reported_background': None,
                'reported_quality': 'high', **updates}
        write_once(self.shot / 'private/receipts' / (key + '.json'), encode(meta))
        return key, src

    def ready(self, *args, **kwargs):
        key, src = self.fixture(*args, **kwargs)
        archive.ingest(self.recipe, key, src)
        return key

    def test_deterministic_and_only_two_lines_change(self):
        other = self.compile()
        other.verify(freeze=True)
        self.assertEqual(other.sha, self.recipe.sha)
        requests = other.lock['requests']
        self.assertEqual(len({r['prompt'].rsplit('\n', 2)[0] for r in requests.values()}), 1)
        self.assertEqual(len({r['prompt'] for r in requests.values()}), 3)
        self.assertNotIn(str(self.root), other.lock_path.read_text())
        for key, req in requests.items():
            self.assertEqual([r['attachmentId'] for r in req['referenceImages']],
                             ['sha256:'+r['sha256'] for r in self.art['references']])
            compare_args(req, parse(encode(dict(reversed(req.items())))))

    def test_guard_preflight_negative_cases(self):
        b = self.recipe.request('B03')
        for key in b:
            with self.subTest(key=key), self.assertRaises(ValueError):
                compare_args(b, {k: v for k, v in b.items() if k != key})
        for change in [dict(prompt=b['prompt']+' '), dict(model='other'), dict(quality='high'),
                       dict(size='auto'), dict(background='auto'), dict(seed=1),
                       dict(referenceImages=b['referenceImages'][::-1]),
                       dict(referenceImages=b['referenceImages'][1:]),
                       dict(referenceImages=[{'filePath': '1.png'}, *b['referenceImages'][1:]]),
                       self.recipe.request('B06')]:
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                compare_args(b, {**b, **change})
        with self.assertRaisesRegex(ValueError, '重复键'):
            parse('{"prompt":"a","prompt":"b"}')

    def test_missing_or_changed_media(self):
        (self.root / '1.png').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.compile().verify()
        self.compile().verify(sources_only=True)
        with self.assertRaises(ValueError):
            self.compile().verify(sources_only=True, freeze=True)
        with self.assertRaises(FileNotFoundError):
            compile_recipe(self.shot, self.root / 'missing', pipeline=self.pipeline, library=self.root).verify()

    def test_edited_style_cannot_refreeze(self):
        style = self.pipeline / 'prompts/style/movie_v01.txt'
        style.write_text('改掉线条')
        for freeze in (True, False):
            with self.assertRaises(ValueError):
                self.compile().verify(freeze=freeze)
        self.assertEqual(digest(self.recipe.lock_path.read_bytes()), self.recipe.sha)

    def test_bad_sources(self):
        for mutation in ['order', 'duplicate', 'escape', 'new_key']:
            art = deepcopy(self.art)
            refs = art['references']
            if mutation == 'order':
                refs.reverse()
            elif mutation == 'duplicate':
                refs[0]['sha256'] = refs[1]['sha256']
            elif mutation == 'escape':
                refs[0]['file'] = '../other.png'
            else:
                refs[0]['extra'] = True
            (self.root / 'art.json').write_bytes(encode(art))
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.compile()

    def test_bad_shot_beat(self):
        for change in [{'id': 'B03'}, {'op_frame': -1}, {'fes_frame': 999}, {'pose': 'A\nB'},
                       {'model': 'other'}, {'pose': '动作B03', 'expression': '表情B03'}]:
            shot = deepcopy(self.shot_data)
            shot['beats'][0].update(change)
            (self.shot / 'shot.json').write_bytes(encode(shot))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.compile()

    def test_live_frame_tracks_beat_not_just_prompt(self):
        # No video or DSH dependencies: the prepared raw frame IDs must enter the actual tool payload.
        self.shot = self.shot.with_name('v2')
        self.shot_data.update(schema='hasu.live-fes/v2', revision='v2', profile='profiles/gpt_image_fes_v2.json')
        for item, n in zip(self.shot_data['beats'], (10, 14, 18)):
            item.update(fes_frame=n, op_frame=n-10)
        write_once(self.shot/'shot.json', encode(self.shot_data))
        for relative in [self.shot_data['profile'], 'prompts/style/movie_fes_v02.txt', 'prompts/tasks/live_fes_v02.txt']:
            shutil.copyfile(PIPELINE/relative, self.pipeline/relative)
        part = dict(file='movie.mp4', sha256='b'*64, fps=30, start=10, end_exclusive=19,
                    op_start=0, samples=list(range(10, 19)), frames={}, role='现场')
        for i in (10, 14, 18):
            data = png((i, 40, 30), (128, 72))
            write_once(self.root/f'live_{i}.png', data)
            part['frames'][str(i)] = digest(data)
        write_once(self.shot/'part.json', encode(part))
        write_once(self.shot/'panels.json', encode(dict(root='prepared', faces=[], costumes=[])))
        self.art['references'].pop()
        for ref, name, slot in zip(self.art['references'], ['timeline','faces','ink','costumes'],
                                   ['fes_part','faces','light_and_ink','costumes']):
            new = f'prepared/{name}.png'
            write_once(self.root/new, (self.root/ref['file']).read_bytes())
            ref.update(file=new, slot=slot)
        (self.root/'art.json').write_bytes(encode(self.art))
        live = self.compile()
        live.verify(freeze=True)
        with self.assertRaisesRegex(ValueError, '指定现场拍位'):
            live.references()
        for beat, n in zip(['B01','B03','B06'], (10,14,18)):
            self.assertEqual(live.request(beat)['referenceImages'][0]['attachmentId'],
                             'sha256:'+part['frames'][str(n)])
            self.assertEqual(live.references(beat)[1:], self.art['references'])
        req = live.request('B03')
        for changed in [dict(quality='auto'), dict(referenceImages=live.request('B01')['referenceImages'])]:
            with self.assertRaises(ValueError):
                compare_args(req, {**req, **changed})
        for seq in ([9,*range(11,19)], [*range(10,18),19], [10]*9):
            (self.shot/'part.json').write_bytes(encode({**part,'samples':seq}))
            with self.assertRaisesRegex(ValueError, '切点'):
                self.compile()

    def test_style_selection_is_not_a_receipt(self):
        r = self.recipe
        selection = dict(schema='hasu.style-selection/v1', origin='hasu.manual-trial/v1',
                         production_receipt=False, lock_sha256=r.sha, beat='B03',
                         fes_frame=11, decision='style-confirmed', original={'sha256': 'a'*64})
        path = self.shot / 'style-selection.json'
        write_once(path, encode(selection))
        r.verify()
        self.assertEqual(r.style_selection(), selection)
        with self.assertRaisesRegex(ValueError, '尚未批准'):
            archive.handoff(r)
        self.assertFalse((self.shot / 'private').exists())
        for patch in [dict(fes_frame=10), dict(beat='B06'), dict(production_receipt=True),
                      dict(lock_sha256='b'*64), dict(decision='approve')]:
            path.write_bytes(encode({**selection, **patch}))
            with self.assertRaises(ValueError):
                r.verify(sources_only=True)

    def test_lock_corruption(self):
        self.recipe.lock_path.write_bytes(encode(self.recipe.lock) + b' ')
        with self.assertRaisesRegex(ValueError, '锁文件本身'):
            self.compile().verify()

    def test_refuse_wrong_receipt_or_preview(self):
        for n, patch in enumerate([dict(beat='B99'), dict(lock_sha256='f'*64), dict(sha256='f'*64),
                                   dict(size=[1792, 1008]), dict(requested_size='auto'),
                                   dict(requested_model='other'), dict(reported_quality={}),
                                   dict(localPath='not allowed')], 1):
            with self.subTest(patch=patch), self.assertRaises((TypeError, ValueError)):
                self.ready(n=n, **patch)
        with self.assertRaises((ValueError, OSError)):
            self.ready(n=12, data=b'not PNG')
        with self.assertRaises(ValueError):
            self.ready(n=13, data=png('blue', (800, 800)), size=[800, 800])
        self.assertFalse((self.shot / 'private/originals').exists())

    def test_no_receipt_or_escaping_output(self):
        with self.assertRaisesRegex(ValueError, '缺少'):
            archive.receipt(self.recipe, 'img_' + '1'*32)
        with self.assertRaises(ValueError):
            archive.receipt(self.recipe, '../other')
        (self.shot / 'output').symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, '符号链接'):
            render(self.recipe)

    def test_review_and_corrupt_candidate(self):
        key = self.ready()
        with self.assertRaisesRegex(ValueError, '尚未批准'):
            archive.handoff(self.recipe)
        with self.assertRaises(ValueError):
            archive.decide(self.recipe, key, 'approve', 'QA', '')
        archive.decide(self.recipe, key, 'approve', 'QA', 'OK')
        with self.assertRaises(ValueError):
            archive.decide(self.recipe, key, 'reject', 'QA', 'no')
        with self.assertRaisesRegex(ValueError, '已有入选'):
            archive.decide(self.recipe, self.ready(n=5), 'approve', 'QA', 'again')
        (self.shot / 'private/originals' / (key+'.png')).write_bytes(b'edited')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            archive.handoff(self.recipe)
        self.assertFalse((self.shot / 'output').exists())

    def test_reported_mismatch_can_only_reject(self):
        key = self.ready(reported_model='other')
        with self.assertRaises(ValueError):
            archive.decide(self.recipe, key, 'approve', 'QA', 'OK')
        archive.decide(self.recipe, key, 'reject', 'QA', 'model')
        with self.assertRaisesRegex(ValueError, '尚未批准'):
            archive.handoff(self.recipe)

    def test_end_to_end_handoff_and_board(self):
        for n, beat in enumerate(['B01', 'B03', 'B06'], 1):
            key = self.ready(beat, n)
            archive.decide(self.recipe, key, 'approve', 'QA', '用合成色块测试 </script>')
        root = archive.handoff(self.recipe)
        self.assertEqual(root, archive.handoff(self.recipe))
        manifest = parse((root / 'plates.json').read_bytes())
        graph = parse((root / 'preview.api.json').read_bytes())
        self.assertEqual([p['beat'] for p in manifest['plates']], ['B01', 'B03', 'B06'])
        self.assertEqual(len(graph), 6)
        for i, plate in enumerate(manifest['plates']):
            data = (root / 'input' / plate['image']).read_bytes()
            self.assertEqual(digest(data), plate['sha256'])
            self.assertEqual(plate['size'], [1672, 941])
            self.assertEqual(graph[str(2*i+1)]['inputs']['image'], plate['image'])
            self.assertEqual(graph[str(2*i+2)]['inputs']['images'], [str(2*i+1), 0])
        html = render(self.recipe).read_text()
        self.assertEqual(html.count('</script>'), 1)
        self.assertNotIn(str(self.root), html)
        self.assertNotIn('/*__BOARD__*/null', html)


@unittest.skipUnless(os.getenv('DSH_PACKAGE_JSON') and os.getenv('CODEX_IMAGE_MODULE'),
                     '可选的本机订阅插件契约测试，须显式提供两个模块路径')
class LocalContractTest(unittest.TestCase):
    def test_real_serialization_and_mock_transport(self):
        source = compile_recipe(Path(os.environ['HASU_SHOT'])) if os.getenv('HASU_SHOT') else compile_recipe()
        source.verify()
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / source.lock['shot'] / source.lock['revision']
            root.mkdir(parents=True)
            for name in ['shot.json', 'request.lock.json'] + (['part.json', 'panels.json'] if source.frames else []):
                shutil.copyfile(source.directory / name, root / name)
            recipe = compile_recipe(root)
            recipe.verify()
            refs = []
            for ref in recipe.assets():
                path = recipe.asset(ref)
                with Image.open(path) as im:
                    refs.append(dict(attachmentId='sha256:'+ref['sha256'], path=str(path),
                                     mediaType=Image.MIME[im.format], bytes=path.stat().st_size,
                                     width=im.width, height=im.height))
            takes = []
            for n, beat in enumerate(recipe.lock['beats'], 1):
                path = Path(tmp) / f'synthetic-{n}.png'
                write_once(path, png((n, 0, 128)))
                takes.append(dict(beat=beat, path=str(path), id='img_'+f'{n:032x}', args=recipe.request(beat)))
            config = parse(subprocess.check_output([sys.executable, '-B', str(PIPELINE/'tools/keyart.py'),
                           '--shot', str(root), 'guard-config', '--session-id', 'offline-fixture', *recipe.lock['beats']]))
            payload = dict(config=config, takes=takes, refs=refs, receipts=str(root/'private/receipts'))
            subprocess.run(['node', str(PIPELINE/'plugins/dsh-image-lock/contract.mjs')],
                           input=encode(payload), check=True, timeout=45)
            for t in takes:
                archive.ingest(recipe, t['id'], Path(t['path']))
                archive.decide(recipe, t['id'], 'approve', 'QA', '离线测试色块')
            self.assertTrue((archive.handoff(recipe)/'plates.json').is_file())
            duplicate = subprocess.run([sys.executable, '-B', str(PIPELINE/'tools/keyart.py'),
                                        '--shot', str(root), 'guard-config', '--session-id', 'new-fixture', 'B03'],
                                       capture_output=True, text=True)
            self.assertEqual(duplicate.returncode, 2)
            self.assertIn('已有成功回执', duplicate.stderr)
            self.assertEqual(source.sha, digest(source.lock_path.read_bytes()))


if __name__ == '__main__':
    unittest.main()
