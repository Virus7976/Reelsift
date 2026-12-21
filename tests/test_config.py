import os
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from reelsift import config
from reelsift.compress import quality_args

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_example_lists_every_default():
    with open(os.path.join(ROOT, "reelsift.example.toml"), "rb") as f:
        ex = tomllib.load(f)
    for section, values in config.DEFAULTS.items():
        for key, value in values.items():
            assert ex[section][key] == value, f"reelsift.example.toml [{section}] {key} differs from the default"
    for section, values in ex.items():
        for key in values:
            assert key in config.DEFAULTS[section], f"reelsift.example.toml has an unknown setting [{section}] {key}"


def test_starter_parses():
    assert tomllib.loads(config.starter(["C:\\Videos", "/home/me/Clips"]))["library"]["sources"] == ["C:/Videos", "/home/me/Clips"]


def test_config_with_bom_and_bad_path_hint(tmp_path):
    p = tmp_path / "reelsift.toml"
    p.write_bytes(b"\xef\xbb\xbf[ai]\nenabled = false\n")
    assert config.load(str(p))["ai"]["enabled"] is False
    p.write_text('[library]\nsources = ["D:\\Videos"]\n', encoding="utf-8")
    try:
        config.load(str(p))
        raise AssertionError("a bad escape should be reported")
    except SystemExit as e:
        assert "forward slashes" in str(e)


def test_quality_flag_per_encoder():
    assert quality_args("libx265", 24) == ["-crf", "24"]
    assert "-cq" in quality_args("hevc_nvenc", 24)
    assert quality_args("hevc_qsv", 24) == ["-global_quality", "24"]
    assert quality_args("hevc_videotoolbox", 24) == ["-q:v", "52"]
