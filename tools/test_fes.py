"""Small synthetic checks for the Fes→H3 frame map. No source video, server, or GPU required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from finish_fes import batch
from h3_fes import timeline


class FesTest(unittest.TestCase):
    def test_cut_and_timing(self):
        part = dict(start=2703, end_exclusive=2769)
        cfg = dict(model_length=73, model_fps=24, pad='hold_last', delivery_frames=[0, 66],
                   delivery_fps=[30000, 1001], song={'samples': [219419, 325125]})
        style = dict(fes_frame=2737)
        self.assertEqual(timeline(part, cfg, style), (66, 73, 34))
        for frame in (2702, 2769):
            with self.assertRaises(ValueError):
                timeline(part, cfg, {'fes_frame': frame})
        for change in [dict(model_length=56), dict(model_length=66), dict(model_length=90),
                       dict(delivery_frames=[0, 73]), dict(model_fps=30), dict(pad='next_cut'),
                       dict(song={'samples': [219419, 325124]})]:
            with self.assertRaises(ValueError):
                timeline(part, {**cfg, **change}, style)

    def test_save_image_serials(self):
        with TemporaryDirectory() as tmp:
            for name in ('T01_raw_00009_.png', 'T01_raw_00010_.png', '000.png', '001.png'):
                Image.new('RGB', (64, 36)).save(Path(tmp)/name)
            for first in ('T01_raw_00009_.png', '000.png'):
                path = Path(tmp)/first
                self.assertEqual(len(batch(path, 2, [64, 36])), 2)
                with self.assertRaises(FileNotFoundError):
                    batch(path, 3, [64, 36])
                with self.assertRaises(ValueError):
                    batch(path, 2, [36, 64])


if __name__ == '__main__':
    unittest.main()
