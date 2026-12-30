"""Put a checked copy in the place of its original on this computer (the hub's "Clean up after a run to a drive").

The media hub had this computer's videos compressed to a drive on the NAS, checked every copy, and somebody there said the
run is good and pressed the button. For one video at a time this:

1. looks whether the original is still exactly the file the copy was made from (size and date);
2. fetches the copy from the hub and compares its SHA-256 with what the hub checked;
3. puts it next to the original under a hidden name, reads it back from there, and compares it again;
4. asks the hub one last time;
5. only then takes the original away. `how` says where it goes, and the hub always says it:
   - "holding": it moves to `_media_holding` on the same drive. Nothing is deleted.
   - "delete": the copy takes its place, and the original is gone for good. For a drive without room for holding.

With the same name, "delete" is one single step of the file system: there is always a whole file under that name. With
another extension the copy gets its name first. Anything that isn't as expected leaves the original as it is.

Every step is in the journal (localjobs.Journal) before it is taken, and each can be run again after a crash.
"""
from __future__ import annotations

import os

from . import localjobs as lj

HOW = ("holding", "delete")
STEPS = ("t_fetch", "t_got", "t_ready", "t_swap", "t_placed")


class Left(Exception):
    """This video stays as it is. changed: the original isn't the file it was. space: what a drive needs."""

    def __init__(self, why: str, changed: bool = False, space: dict | None = None):
        super().__init__(why)
        self.changed, self.space = changed, space


def original_same(job: dict) -> bool:
    """Still the very file the copy was made from; never a link to something else."""
    try:
        if os.path.islink(job["path"]):
            return False
        st = os.stat(job["path"])
    except OSError:
        return False
    return st.st_size == job["size"] and abs(st.st_mtime - float(job["mtime"] or 0)) <= 2


class CopyBack:
    def __init__(self, local):
        self.L, self.w, self.journal = local, local.w, local.journal

    def row(self, fid: int) -> dict | None:
        return next((r for r in self.journal.rows() if r["fid"] == fid), None)

    # ---- one video, from the hub's job
    def run(self, job: dict) -> None:
        fid = job["job_id"]
        if self.row(fid):                       # begun before: finish that, never start over
            return self.go_on(job)
        try:
            self.fetch(job)
        except Left as e:
            self.leave(job, e)
            return
        except Exception:                       # nothing but the fetched copy is there yet
            self.forget(fid)
            raise
        self.go_on(job)

    def fetch(self, job: dict) -> None:
        from .worker import scratch
        fid, path = job["job_id"], job["path"]
        if job.get("how") not in HOW:           # never guess what is meant with somebody's original
            raise Left("this Reelsift doesn't know what to do with the original: nothing was done")
        if not original_same(job):
            raise Left("the original isn't the file the copy was made from: left alone", changed=True)
        need = job["new_size"] + job["margin"]
        if lj.free_bytes(path) < need:
            raise Left(f"{job['drive']} is too full", space={"drive": job["drive"], "need": need})
        sc = scratch()
        if lj.free_bytes(sc) < need:
            raise Left("not enough room to fetch the copy", space={"drive": lj.drive_of(sc, []), "need": need})
        tmp = os.path.join(sc, f"L{fid}-copy{job['ext']}")
        lj._rm(tmp)
        self.journal.set(fid, job, "t_fetch", {"tmp": tmp})
        self.w.fetch_url(self.w.hub.url + job["source"], {"Authorization": "Bearer " + self.w.hub.token}, job["new_size"], tmp, fid,
                         job["progress"], source="hub")
        if lj.sha256(tmp, self.L.alive) != job["sha256"]:
            raise Left("what arrived isn't the copy the hub checked")
        self.L._crash("fetched")
        self.journal.set(fid, job, "t_got", {"tmp": tmp})

    # ---- the rest; also after a restart
    def go_on(self, job: dict) -> None:
        row = self.row(job["job_id"])
        job, step, data = row["job"], row["step"], dict(row["data"])      # the job as it was begun
        try:
            if step == "t_fetch":
                raise Left("the worker stopped while fetching the copy")
            if step == "t_got":
                data = self.stage(job, data)
                step = "t_ready"
            if step == "t_ready":
                self.last_look(job, data)
                step = "t_swap"
                self.journal.set(job["job_id"], job, step, data)
            if step == "t_swap":
                self.swap(job, data)
                self.L._crash("swapped")
                step = "t_placed"
                self.journal.set(job["job_id"], job, step, data)
        except Left as e:
            self.leave(job, e, data)
            return
        self.report(job, data)

    def stage(self, job: dict, data: dict) -> dict:
        path, fid = job["path"], job["job_id"]
        if "staged" not in data:
            same = os.path.splitext(path)[1].lower() == job["ext"].lower()
            final = path if same else lj.free_name(os.path.splitext(path)[0] + job["ext"])
            data.update(final=final, staged=lj.hidden_name(final))
            if job["how"] == "holding":
                data["held"] = lj.free_name(os.path.join(lj.root_of(job["drive"]), job["holding_dir"], lj.rel_on_drive(path, job["drive"])))
            self.journal.set(fid, job, "t_got", data)
        if not os.path.exists(data["staged"]):
            if not os.path.exists(data["tmp"]):
                raise Left("the fetched copy was lost before it was used")
            if lj.free_bytes(path) < job["new_size"] + job["margin"]:
                raise Left(f"{job['drive']} is too full", space={"drive": job["drive"], "need": job["new_size"] + job["margin"]})
            lj.copy_checked(data["tmp"], data["staged"], self.L.alive)
        lj._hide(data["staged"])
        self.L._crash("staged")
        self.journal.set(fid, job, "t_ready", data)
        return data

    def last_look(self, job: dict, data: dict) -> None:
        """Both files once more, and the hub's word. Up to here nothing has happened to the original."""
        try:
            ok = lj.sha256(data["staged"], self.L.alive) == job["sha256"]
        except OSError:
            ok = False
        if not ok:
            raise Left("the copy next to the original isn't the one the hub checked")
        code, r = self.w.hub.call("POST", job["sure"], {"sha256": job["sha256"], "how": job["how"]}, timeout=120)
        if code == 200 and not (r or {}).get("ok"):
            raise Left(str((r or {}).get("why") or "the hub took it back"))
        if code == 404:
            raise Left("the hub took it back")
        if code != 200:
            raise RuntimeError(f"the hub didn't answer before the last step ({code}): nothing was done to the original")
        if not original_same(job):              # last of all: closest to the step itself
            raise Left("the original changed: left alone", changed=True)

    def swap(self, job: dict, data: dict) -> None:
        path, final, staged, st = job["path"], data["final"], data["staged"], (job["mtime"], job["mtime"])
        there = os.path.exists(staged)
        if not there and original_same(job) and (final == path or not os.path.exists(final)):
            raise Left("the copy next to the original is gone")
        if there:
            os.utime(staged, st)                # keeps the original's date
        try:
            if job["how"] == "holding":
                self._hold(job, data, there)
            elif final == path:
                if there:
                    if os.path.lexists(path) and not original_same(job):
                        raise Left("the original changed: left alone", changed=True)
                    os.replace(staged, path)    # one step: there is always a whole file under this name
                    lj.fsync_dir(os.path.dirname(path))
            else:
                if there:
                    lj.move_noclobber(staged, final)
                self.L._crash("beside")
                if os.path.lexists(path):
                    if not original_same(job) or lj.sha256(final, self.L.alive) != job["sha256"]:
                        data["kept"] = True     # both stay: never remove what isn't the original any more
                    else:
                        os.remove(path)
                        lj.fsync_dir(os.path.dirname(path))
        except PermissionError as e:            # open in another program: Windows doesn't let go of it
            if os.path.exists(staged) and original_same(job):
                raise Left("the original is open in another program, or write-protected") from e
            raise
        if not os.path.exists(final) or os.path.getsize(final) != job["new_size"] or lj.sha256(final, self.L.alive) != job["sha256"]:
            raise RuntimeError(f"the copy isn't at {final}: stopped, nothing more done")
        if lj.WINDOWS:
            try:
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(final, 0x80)      # normal (not hidden)
            except Exception:  # noqa: BLE001 - only cosmetic
                pass

    def _hold(self, job: dict, data: dict, there: bool) -> None:
        path, held = job["path"], data["held"]
        if original_same(job):
            if os.path.lexists(held):
                raise Left("something else is in its place in holding")
            lj.move_noclobber(path, held)       # the same drive: a rename
        elif not os.path.exists(held):
            raise Left("the original changed: left alone", changed=True)
        self.L._crash("held")
        if there:
            lj.move_noclobber(data["staged"], data["final"])

    # ---- the ends
    def report(self, job: dict, data: dict) -> None:
        fid = job["job_id"]
        code, r = self.w.hub.call("POST", job["done"], {"new_path": data["final"], "new_size": job["new_size"], "held": data.get("held") or "",
                                                        "kept": bool(data.get("kept"))}, timeout=60)
        if code not in (200, 409):
            return                              # the journal keeps it for next time
        self.journal.drop(fid)
        lj._rm(data.get("tmp"))
        self.L._note(job, "ok", before=job["size"], after=job["new_size"])
        self.L.say(f"copy back of video {fid}: {job['size'] / 1e6:.0f} MB -> {job['new_size'] / 1e6:.0f} MB; " +
                   ("the original changed meanwhile and stays" if data.get("kept") else
                    "original in holding" if data.get("held") else "original deleted"))

    def forget(self, fid: int, data: dict | None = None) -> None:
        row = self.row(fid)
        if row:
            data = data or row["data"]
            lj._rm(data.get("tmp"))
            lj._rm(data.get("staged"))
            self.journal.drop(fid)

    def leave(self, job: dict, e: Left, data: dict | None = None) -> None:
        self.forget(job["job_id"], data)
        self.L.fail(job, str(e), space=e.space, changed=e.changed)
