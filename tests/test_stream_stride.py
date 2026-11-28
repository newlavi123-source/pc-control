"""QA A-2: BGRA capture → PyAV frame must work when width*4 is not the plane's line_size
(1366×768, 1600×900 …); then the frame converts to yuv420p as in /screen/h264_stream."""

import unittest

try:
    import av
    import numpy as np
except ImportError:  # pragma: no cover
    av = None

from modules.streaming import copy_bgra_into_plane


@unittest.skipIf(av is None, "PyAV not installed")
class StrideCopyTests(unittest.TestCase):
    def check(self, w, h):
        img = (np.arange(w * h * 4, dtype=np.uint32) % 251).astype(np.uint8)
        vf = av.VideoFrame(w, h, "bgra")
        copy_bgra_into_plane(vf.planes[0], img.tobytes(), w, h)
        got = vf.to_ndarray()  # (h, w, 4) without the row padding
        self.assertTrue(np.array_equal(got.reshape(-1), img), f"{w}x{h} pixels differ")
        yuv = vf.reformat(width=(w // 2) * 2, height=(h // 2) * 2, format="yuv420p")
        self.assertEqual((yuv.width, yuv.height), ((w // 2) * 2, (h // 2) * 2))

    def test_padded_widths(self):
        for w, h in ((1366, 768), (1600, 900), (1366, 767), (1920, 1080), (2560, 1440)):
            with self.subTest(size=f"{w}x{h}"):
                self.check(w, h)

    def test_ctypes_buffer_source(self):
        import ctypes
        w, h = 1366, 768
        buf = (ctypes.c_char * (w * h * 4))()
        ctypes.memset(buf, 7, w * h * 4)
        vf = av.VideoFrame(w, h, "bgra")
        copy_bgra_into_plane(vf.planes[0], buf, w, h)  # the DIB section path passes a ctypes array
        self.assertTrue((vf.to_ndarray() == 7).all())


if __name__ == "__main__":
    unittest.main()
