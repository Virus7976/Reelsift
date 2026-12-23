"""The photo fingerprint a worker sends a hub for duplicates and bursts."""
import pytest

from reelsift import media

pytest.importorskip("PIL")


def _photo(path, w=1200, h=800, orientation=None, when=None):
    import numpy as np
    from PIL import Image
    y, x = np.mgrid[0:h, 0:w]
    a = ((x * 255 // w) ^ (y * 255 // h)).astype("uint8")           # a pattern with edges, not flat
    im = Image.fromarray(np.stack([a, a // 2, 255 - a], -1), "RGB")
    ex = Image.Exif()
    if orientation:
        ex[0x0112] = orientation
    if when:
        ex.get_ifd(0x8769)[36867] = when
        ex.get_ifd(0x8769)[37521] = "25"
    im.save(path, "JPEG", quality=92, exif=ex.tobytes())


def test_fingerprint_numbers(tmp_path):
    p = tmp_path / "a.jpg"
    _photo(p, when="2024:09:01 10:20:30")
    fp = media.fingerprint(str(p))
    assert (fp["w"], fp["h"]) == (1200, 800)
    assert -(1 << 63) <= fp["dhash"] < (1 << 63)
    assert fp["sharp"] > 0
    assert fp["taken"] == pytest.approx(1725186030.25)                # 10:20:30.25 "as if UTC"


def test_same_photo_saved_smaller_has_nearly_the_same_hash(tmp_path):
    big, small = tmp_path / "big.jpg", tmp_path / "small.jpg"
    _photo(big)
    _photo(small, 600, 400)
    a, b = media.fingerprint(str(big)), media.fingerprint(str(small))
    u = lambda v: v + (1 << 64) if v < 0 else v
    assert (u(a["dhash"]) ^ u(b["dhash"])).bit_count() <= 4
    assert b["taken"] is None


def test_rotation_comes_from_exif(tmp_path):
    plain, turned = tmp_path / "plain.jpg", tmp_path / "turned.jpg"
    _photo(plain)
    _photo(turned, orientation=6)                                     # stored sideways, shown upright
    assert media.fingerprint(str(plain))["dhash"] != media.fingerprint(str(turned))["dhash"]


def test_laplacian_matches_opencv():
    import numpy as np
    cv2 = pytest.importorskip("cv2")
    g = np.random.default_rng(1).integers(0, 255, (37, 53)).astype(np.float64)
    assert media.laplacian_var(g) == pytest.approx(float(cv2.Laplacian(g, cv2.CV_64F).var()))
