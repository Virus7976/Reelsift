"""scripts/version.py keeps the version the same in every place it lives."""
import importlib.util
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("version_script", os.path.join(ROOT, "scripts", "version.py"))
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)


def copy_repo(tmp_path):
    for rel in list(vs.PLACES) + ["docs/releases"]:
        src, dst = os.path.join(ROOT, rel), tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)
    return str(tmp_path)


def test_this_repo_is_consistent():
    assert vs.check() == []


def test_bump_sets_every_place_once(tmp_path):
    root = copy_repo(tmp_path)
    code = int(vs.re.search(r"versionCode = (\d+)", open(os.path.join(root, vs.GRADLE)).read()).group(1))
    changed = vs.bump("9.8.7", root)
    assert set(changed) == set(vs.PLACES) | {"docs/releases/v9.8.7.md"}
    assert set(vs.versions(root).values()) == {"9.8.7"}
    assert f"versionCode = {code + 1}" in open(os.path.join(root, vs.GRADLE)).read()
    assert vs.bump("9.8.7", root) == []                       # again: nothing more changes
    assert vs.check("v9.8.7", root) == [] and vs.check("v9.8.8", root)


def test_a_version_left_behind_is_caught(tmp_path):
    root = copy_repo(tmp_path)
    vs.bump("9.8.7", root)
    p = os.path.join(root, "reelsift/__init__.py")
    text = open(p).read()
    open(p, "w").write(text.replace("9.8.7", "9.8.6"))
    assert any("isn't the same everywhere" in x for x in vs.check(None, root))
