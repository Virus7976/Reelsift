"""#102: FFmpeg's messages must not go through Python (a damaged video froze the whole worker)."""
import types

from reelsift import media


def fake(version):
    did = []
    log = types.SimpleNamespace(set_level=lambda x: did.append(x), restore_default_callback=lambda: did.append("ffmpeg's own"), PANIC=0)
    return types.SimpleNamespace(__version__=version, logging=log), did


def test_ffmpegs_messages_never_go_through_python():
    for version, want in (("16.1.0", None), ("13.0.0", None), ("12.3.0", "ffmpeg's own")):
        av, did = fake(version)
        media._quiet(av)
        assert did == [want]


def test_it_is_so_with_the_real_library():
    if media.av is not None:
        assert media.av.logging.get_level() is None
