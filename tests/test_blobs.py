from __future__ import annotations

import gzip
import hashlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, blobs, manifest

LIMIT = 1 << 20


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def frame(data: bytes, offset: int = 0, digest: str | None = None) -> bytes:
    return blobs.header(digest or sha(data), len(data) - offset, offset) + data[offset:]


def body(raw: bytes, compressed: bool = False, cut: int = 0) -> blobs.Body:
    """A request body; `cut` drops that many bytes, as a lost connection would."""
    data = gzip.compress(raw, 1) if compressed else raw
    return blobs.Body(io.BytesIO(data[:len(data) - cut]), len(data), compressed)


def files_of(*contents: bytes) -> list:
    return [[f"f{n}", len(data), 0o644, 1_000_000_000, sha(data)] for n, data in enumerate(contents)]


class StoreCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = blobs.BlobStore(self.root / "blobs", quota=2 * LIMIT)

    def send(self, raw: bytes, token: str = "one", compressed: bool = False, **kwargs) -> dict:
        return self.store.receive(token, body(raw, compressed, **kwargs), LIMIT)

    def missing(self, *contents: bytes, token: str = "one") -> list:
        return self.store.missing(token, files_of(*contents))

    def left_over(self) -> list:
        return [p.name for p in (self.root / "blobs").rglob("*")
                if p.name.startswith("tmp-") or p.name.endswith(".part")]


class FrameTests(StoreCase):
    def test_blobs_are_stored_compressed_or_not(self):
        for compressed, data in ((False, b"plain"), (True, b"squeezed" * 100)):
            reply = self.send(frame(data), compressed=compressed)
            self.assertEqual(reply, {"stored": [sha(data)], "failed": []})
            self.assertEqual(self.store.path("one", sha(data)).read_bytes(), data)
            self.assertEqual(self.missing(data), [])

    def test_the_empty_file_is_always_present(self):
        self.assertEqual(self.missing(b""), [])

    def test_hash_mismatch_is_reported_and_nothing_is_kept(self):
        wanted, sent = b"what was promised", b"something else!!!"
        reply = self.send(frame(sent, digest=sha(wanted)) + frame(b"good"))
        self.assertEqual(reply["stored"], [sha(b"good")])
        self.assertEqual(reply["failed"], [{"h": sha(wanted), "reason": "hash"}])
        self.assertEqual(self.missing(wanted), [[sha(wanted), 0]])
        self.assertEqual(self.left_over(), [])

    def test_hostile_frames_are_rejected(self):
        digest = sha(b"x")
        hostile = [
            b"not json\n",
            b"[1]\n",
            b'{"h": "%s"}\n' % digest.encode(),
            b'{"h": "../../escape", "n": 1, "o": 0}\nx',
            b'{"h": "%s", "n": -1, "o": 0}\n' % digest.encode(),
            b'{"h": "%s", "n": true, "o": 0}\nx' % digest.encode(),
            b'{"h": "%s", "n": 1.0, "o": 0}\nx' % digest.encode(),
            blobs.header(digest, LIMIT + 1, 0),
            blobs.header(digest, 1, LIMIT),
            blobs.header(digest, LIMIT, 0) + bytes(LIMIT) + blobs.header(digest, 1, 0) + b"x",
            b"{" + b" " * 300 + b"}\n",
            b"x" * 1000,
            b"[" * 200 + b"\n",
        ]
        for raw in hostile:
            with self.assertRaises(blobs.FrameError, msg=raw[:80]):
                self.send(raw)
        self.assertEqual(self.left_over(), [])
        self.assertFalse((self.root / "escape").exists())

    def test_a_compression_bomb_is_not_inflated(self):
        bomb = body(bytes(200 * LIMIT), compressed=True)
        with self.assertRaises(blobs.FrameError):
            self.store.receive("one", bomb, LIMIT)
        self.assertLess(len(bomb.buffer), 4 * LIMIT)
        greedy = body(blobs.header(sha(b"x"), 100 * LIMIT, 0) + bytes(100 * LIMIT), compressed=True)
        with self.assertRaises(blobs.FrameError):
            self.store.receive("one", greedy, LIMIT)
        stored = sum(p.stat().st_size for p in (self.root / "blobs").rglob("*") if p.is_file())
        self.assertEqual(stored, 0)

    def test_corrupt_compression_is_an_error(self):
        broken = blobs.Body(io.BytesIO(b"definitely not gzip"), 19, True)
        with self.assertRaises(blobs.FrameError):
            self.store.receive("one", broken, LIMIT)


class ResumeTests(StoreCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(blobs, "PARTIAL_MIN", 1000)
        patch.start()
        self.addCleanup(patch.stop)

    def test_finished_blobs_and_large_partials_survive_a_cut(self):
        small, large = b"s" * 10, os.urandom(5000)
        with self.assertRaises(blobs.Truncated):
            self.send(frame(small) + frame(large), cut=2000)
        self.assertEqual(self.missing(small, large), [[sha(large), 3000]])
        reply = self.send(frame(large, offset=3000))
        self.assertEqual(reply["stored"], [sha(large)])
        self.assertEqual(self.store.path("one", sha(large)).read_bytes(), large)
        self.assertEqual(self.left_over(), [])

    def test_small_partials_are_deleted(self):
        data = os.urandom(900)
        with self.assertRaises(blobs.Truncated):
            self.send(frame(data), cut=100)
        self.assertEqual(self.missing(data), [[sha(data), 0]])
        self.assertEqual(self.left_over(), [])

    def test_a_wrong_offset_is_refused_and_zero_starts_over(self):
        data = os.urandom(5000)
        with self.assertRaises(blobs.Truncated):
            self.send(frame(data), cut=2000)
        reply = self.send(frame(data, offset=1234) + frame(b"next"))
        self.assertEqual(reply["failed"], [{"h": sha(data), "reason": "offset"}])
        self.assertEqual(reply["stored"], [sha(b"next")])
        self.assertEqual(self.send(frame(data))["stored"], [sha(data)])
        self.assertEqual(self.left_over(), [])

    def test_a_wrong_resume_does_not_become_a_blob(self):
        data = os.urandom(5000)
        with self.assertRaises(blobs.Truncated):
            self.send(frame(data), cut=2000)
        other = data[:3000] + bytes(2000)
        reply = self.send(frame(other, offset=3000, digest=sha(data)))
        self.assertEqual(reply["failed"], [{"h": sha(data), "reason": "hash"}])
        self.assertEqual(self.missing(data), [[sha(data), 0]])


class OwnershipTests(StoreCase):
    def test_one_token_cannot_use_or_probe_anothers_blobs(self):
        secret = b"the first token's source code"
        self.send(frame(secret), token="one")
        self.assertEqual(self.missing(secret, token="two"), [[sha(secret), 0]])
        work = self.root / "work"
        work.mkdir()
        _, bad = self.store.materialise("two", files_of(secret), [], work)
        self.assertEqual(bad, [sha(secret)])
        self.assertFalse((work / "f0").exists())

    def test_revocation_stops_an_upload_between_frames(self):
        answers = iter([True, False])
        with self.assertRaises(blobs.Revoked):
            self.store.receive("one", body(frame(b"before") + frame(b"after")), LIMIT,
                               lambda: next(answers))
        self.assertEqual(self.missing(b"before", b"after"), [[sha(b"after"), 0]])

    def test_revocation_is_noticed_inside_a_large_frame(self):
        data = os.urandom(LIMIT)
        answers = iter([True])  # alive when the frame starts, revoked while it arrives
        with mock.patch.object(blobs, "RECHECK_BYTES", 1 << 16):
            with self.assertRaises(blobs.Revoked):
                self.store.receive("one", body(frame(data)), LIMIT, lambda: next(answers, False))
            self.assertEqual(self.missing(data), [[sha(data), 0]])
            self.assertEqual(self.left_over(), [])
            self.assertEqual(self.send(frame(data))["stored"], [sha(data)])

    def test_a_revoked_token_leaves_no_partial_upload(self):
        data = os.urandom(LIMIT)
        answers = iter([True])
        with mock.patch.object(blobs, "RECHECK_BYTES", 1 << 16), \
                mock.patch.object(blobs, "PARTIAL_MIN", 1000):
            with self.assertRaises(blobs.Revoked):
                self.store.receive("one", body(frame(data)), LIMIT, lambda: next(answers, False))
        self.assertEqual(self.left_over(), [])
        self.assertEqual(self.store._used["one"], 0)

    def test_a_crash_leaves_no_temporary_files_behind(self):
        self.send(frame(b"kept"))
        (self.root / "blobs" / "one" / "tmp-crashed").write_bytes(bytes(100))
        # The next worker to start must not wait for this token to upload again.
        self.store = blobs.BlobStore(self.root / "blobs", quota=2 * LIMIT)
        self.assertEqual(self.left_over(), [])
        self.assertEqual(self.missing(b"kept"), [])


class QuotaTests(StoreCase):
    def setUp(self):
        super().setUp()
        # Room for three small files, which are charged 4 KiB each.
        self.store = blobs.BlobStore(self.root / "blobs", quota=3 * 4096)

    def age(self, data: bytes, seconds: float) -> None:
        then = time.time() - seconds
        os.utime(self.store.path("one", sha(data)), (then, then))

    def test_the_oldest_blobs_make_room(self):
        for age, data in ((300, b"a"), (200, b"b"), (100, b"c")):
            self.send(frame(data))
            self.age(data, age)
        self.send(frame(b"d"))
        self.assertEqual(self.missing(b"a", b"b", b"c", b"d"), [[sha(b"a"), 0]])

    def test_what_cannot_fit_is_too_large(self):
        data = bytes(range(256)) * 64  # 16 KiB
        reply = self.send(frame(data) + frame(b"small"))
        self.assertEqual(reply["failed"], [{"h": sha(data), "reason": "too_large"}])
        self.assertEqual(reply["stored"], [sha(b"small")])

    def test_the_quota_survives_a_restart(self):
        for age, data in ((300, b"a"), (200, b"b"), (100, b"c")):
            self.send(frame(data))
            self.age(data, age)
        leftover = self.root / "blobs" / "one" / "tmp-crashed"
        leftover.write_bytes(bytes(100))
        self.store = blobs.BlobStore(self.root / "blobs", quota=3 * 4096)
        self.send(frame(b"d"))
        self.assertFalse(leftover.exists())
        self.assertEqual(self.missing(b"a", b"b", b"c", b"d"), [[sha(b"a"), 0]])

    def test_collection_drops_old_blobs_and_dead_tokens(self):
        self.send(frame(b"old"))
        self.send(frame(b"new"))
        self.send(frame(b"gone"), token="revoked")
        self.age(b"old", 3 * 86400)
        self.store.collect(2, lambda token_id: token_id == "one")
        self.assertEqual(self.missing(b"old", b"new"), [[sha(b"old"), 0]])
        self.assertFalse((self.root / "blobs" / "revoked").exists())


class MaterialiseTests(StoreCase):
    def test_copies_keep_mode_time_empty_files_and_folders(self):
        script = b"#!/bin/sh\n"
        self.send(frame(script))
        files = [["bin/run.sh", len(script), 0o755, 1_234_567_890_000_000_000, sha(script)],
                 ["copy", len(script), 0o6777, 5, sha(script)],
                 ["nothing", 0, 0o644, 7_000_000_000, manifest.EMPTY]]
        work = self.root / "work"
        work.mkdir()
        record, bad = self.store.materialise("one", files, ["empty/inner"], work)
        self.assertEqual(bad, [])
        self.assertEqual((work / "bin/run.sh").read_bytes(), script)
        self.assertEqual((work / "bin/run.sh").stat().st_mode & 0o7777, 0o755)
        self.assertEqual((work / "bin/run.sh").stat().st_mtime_ns, 1_234_567_890_000_000_000)
        self.assertEqual((work / "copy").stat().st_mode & 0o7777, 0o755)
        self.assertEqual((work / "nothing").read_bytes(), b"")
        self.assertTrue((work / "empty" / "inner").is_dir())
        self.assertEqual(record[0], ["bin/run.sh", len(script), sha(script),
                                     1_234_567_890_000_000_000])
        # A job that edits its files must not change what is stored.
        self.assertEqual((work / "copy").stat().st_nlink, 1)
        self.assertEqual(self.store.path("one", sha(script)).stat().st_nlink, 1)

    def test_only_large_blobs_are_forced_to_disk(self):
        synced = []
        with mock.patch.object(blobs, "SYNC_MIN", 8), \
                mock.patch.object(blobs.os, "fsync", synced.append):
            self.send(frame(b"small"))
            self.assertEqual(synced, [])
            self.send(frame(b"long enough"))
        self.assertEqual(len(synced), 1)

    def test_a_blob_cut_short_by_a_crash_is_asked_for_again(self):
        data = b"never forced to disk"
        self.send(frame(data))
        self.store.path("one", sha(data)).write_bytes(b"")
        self.assertEqual(self.store.missing("one", files_of(data)), [[sha(data), 0]])

    def test_a_damaged_or_replaced_blob_is_dropped(self):
        work = self.root / "work"
        for n, damage in enumerate(("content", "link")):
            data = f"good {n}".encode()
            self.send(frame(data))
            blob = self.store.path("one", sha(data))
            if damage == "content":
                blob.write_bytes(b"evil!!")
            else:
                blob.unlink()
                (self.root / "planted").write_bytes(data)
                blob.symlink_to(self.root / "planted")
            work = self.root / f"work{n}"
            work.mkdir()
            _, bad = self.store.materialise("one", files_of(data), [], work)
            self.assertEqual(bad, [sha(data)], damage)
            self.assertFalse(os.path.lexists(blob), damage)


if __name__ == "__main__":
    unittest.main()
