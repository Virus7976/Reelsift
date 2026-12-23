"""Every local drive on a worker, for the hub's pages (free and total space each)."""
import collections
import shutil
import sys
import types

from reelsift import worker

Part = collections.namedtuple("Part", "device mountpoint fstype opts")
DU = collections.namedtuple("DU", "total used free")
GB = 1024 ** 3


def fake(monkeypatch, parts, sizes, windows, scratch):
    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(disk_partitions=lambda all=False: parts))
    monkeypatch.setattr(worker, "WINDOWS", windows)
    monkeypatch.setattr(worker, "scratch", lambda: scratch)
    monkeypatch.setattr(worker.os.path, "realpath", lambda p: p)
    monkeypatch.setattr(shutil, "disk_usage", lambda mp: DU(sizes[mp][0], sizes[mp][0] - sizes[mp][1], sizes[mp][1]))
    monkeypatch.setattr(worker, "_DRIVES", (0.0, []))


def test_windows_drives(monkeypatch):
    fake(monkeypatch, [Part("C:\\", "C:\\", "NTFS", "rw,fixed"), Part("D:\\", "D:\\", "NTFS", "rw,fixed"),
                       Part("E:\\", "E:\\", "", "cdrom"), Part("Z:\\", "Z:\\", "NTFS", "rw,remote"),
                       Part("F:\\", "F:\\", "exFAT", "rw,removable")],
         {"C:\\": (500 * GB, 120 * GB), "D:\\": (2000 * GB, 900 * GB), "F:\\": (64 * GB, 10 * GB)},
         windows=True, scratch="C:\\Users\\someone\\.reelsift\\worker")
    got = worker.drives()
    assert [d["name"] for d in got] == ["D:", "C:", "F:"]          # biggest first; no CD drive or network share
    assert got[1] == {"name": "C:", "free": 120 * GB, "total": 500 * GB, "scratch": True}
    assert "scratch" not in got[0]


def test_linux_drives_count_once(monkeypatch):
    fake(monkeypatch, [Part("/dev/nvme0n1p2", "/", "btrfs", "rw"), Part("/dev/nvme0n1p2", "/home", "btrfs", "rw"),
                       Part("/dev/nvme0n1p1", "/boot", "vfat", "rw"), Part("/dev/sda1", "/mnt/media", "ext4", "rw"),
                       Part("tmpfs", "/tmp", "tmpfs", "rw"), Part("/dev/loop0", "/snap/core", "squashfs", "ro")],
         {"/": (500 * GB, 400 * GB), "/home": (500 * GB, 400 * GB), "/boot": (1 * GB, GB // 2),
          "/mnt/media": (4000 * GB, 1000 * GB), "/tmp": (16 * GB, 16 * GB), "/snap/core": (GB, 0)},
         windows=False, scratch="/home/someone/.reelsift/worker")
    got = worker.drives()
    assert [d["name"] for d in got] == ["/mnt/media", "/"]           # /home is the same drive as /
    assert got[1].get("scratch") is True


def test_read_at_most_every_ten_minutes(monkeypatch):
    fake(monkeypatch, [Part("C:\\", "C:\\", "NTFS", "rw,fixed")], {"C:\\": (500 * GB, 120 * GB)},
         windows=True, scratch="C:\\x")
    first = worker.drives()
    monkeypatch.setattr(shutil, "disk_usage", lambda mp: (_ for _ in ()).throw(AssertionError("woke the disk")))
    assert worker.drives() == first

