import time
import unittest

from openmcp.errors import InvalidInput
from openmcp.images import gif
from openmcp.images.raster import decode_png, png_size, thumbnail
from openmcp.util import jwt
from openmcp.util.ids import uuid7
from openmcp.util.media import decode_data_url, encode_data_url, image_mime
from tests.helpers import gif_frames, lzw_decode, rgb_png, token


class UtilTests(unittest.TestCase):
    def test_uuid7_layout_and_time(self):
        now = int(time.time() * 1000)
        value = uuid7(now)
        self.assertRegex(value, r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        self.assertEqual(int(value.replace("-", "")[:12], 16), now)

    def test_jwt(self):
        tok = token(expires_in=600)
        self.assertTrue(jwt.is_fresh(tok, 300))
        self.assertFalse(jwt.is_fresh(tok, 900))
        self.assertEqual(jwt.claims("bozuk"), {})

    def test_media(self):
        png = rgb_png(2, 2, lambda x, y: (1, 2, 3))
        self.assertEqual(image_mime(png), "image/png")
        self.assertEqual(image_mime(b"RIFF\0\0\0\0WEBPxxxx"), "image/webp")
        with self.assertRaises(InvalidInput):
            image_mime(b"not an image")
        data, mime = decode_data_url(encode_data_url(png, "image/png"))
        self.assertEqual((data, mime), (png, "image/png"))


class RasterTests(unittest.TestCase):
    def test_png_roundtrip_and_thumbnail(self):
        png = rgb_png(64, 32, lambda x, y: (x * 4, y * 8, 100))
        image = decode_png(png)
        self.assertEqual((image.width, image.height), (64, 32))
        self.assertEqual(image.planes[0][5], 20)
        thumb = thumbnail(image, 16)
        self.assertEqual(png_size(thumb), (16, 8))
        self.assertEqual(decode_png(thumb).width, 16)

    def test_lzw_roundtrip(self):
        data = bytes((i * 7) % 256 for i in range(20000)) + bytes(5000)
        self.assertEqual(lzw_decode(gif.lzw_encode(data)), data)

    def test_sprite_sheet_to_gif(self):
        colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
        layout = gif.layout(4)

        def pixel(x, y):
            # 2×2 ızgara + hücre kenarlarında 2 px beyaz ayırıcı (kırpılmalı)
            cx, cy = x % 32, y % 32
            if cx < 2 or cy < 2:
                return (255, 255, 255)
            return colors[(y // 32) * 2 + x // 32]
        anim = gif.animate_sheet(rgb_png(64, 64, pixel), layout, delay_ms=100)
        self.assertEqual(anim.frames, 4)
        self.assertEqual(anim.edge, 30)
        frames = gif_frames(anim.gif)
        self.assertEqual(len(frames), 4)
        self.assertTrue(all(len(f) == 30 * 30 for f in frames))
        self.assertEqual(len({f[0] for f in frames}), 4)  # her kare farklı renk
        self.assertEqual(gif.gif_size(anim.gif), (30, 30))

    def test_layout_validation(self):
        self.assertEqual(gif.layout(9).size, "1536x1536")
        self.assertIn("3 sütun × 3 satır", gif.layout(9).directive())
        with self.assertRaises(InvalidInput):
            gif.layout(5)


if __name__ == "__main__":
    unittest.main()
