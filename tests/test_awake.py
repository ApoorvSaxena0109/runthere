"""The sleep lock, with stand-ins for systemd-inhibit, caffeinate and pmset.

The real ones are never run: the Keeper is given a `which` that only looks in a
temporary directory.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import runthere
from runthere import awake, system

# Like systemd-inhibit: refuses what the policy denies, else runs its command and waits.
INHIBIT = r'''
import json, os, subprocess, sys, time
from pathlib import Path
root = Path(__file__).resolve().parent.parent
with open(root / "calls.jsonl", "a") as log:
    log.write(json.dumps([Path(sys.argv[0]).name, *sys.argv[1:]]) + "\n")
if (root / "slow").exists():  # a busy system bus
    time.sleep(float((root / "slow").read_text()))
what = sys.argv[1].partition("=")[2]
refused = (root / "refuse").read_text().split() if (root / "refuse").exists() else []
if what in refused:
    sys.exit("Failed to inhibit: Interactive authentication required.")
mine = root / f"holding.{os.getpid()}"
mine.write_text(what)
subprocess.run(["/bin/cat"])
mine.unlink()
'''

CAFFEINATE = r'''
import json, sys, time
from pathlib import Path
root = Path(__file__).resolve().parent.parent
with open(root / "calls.jsonl", "a") as log:
    log.write(json.dumps([Path(sys.argv[0]).name, *sys.argv[1:]]) + "\n")
time.sleep(60)
'''

PMSET = r'''
import sys
from pathlib import Path
print((Path(__file__).resolve().parent.parent / "power").read_text())
'''


def wait_for(condition, seconds=10) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


class KeeperCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, code in (("systemd-inhibit", INHIBIT), ("caffeinate", CAFFEINATE),
                           ("pmset", PMSET)):
            path = self.bin / name
            path.write_text(f"#!{sys.executable} -I\n{code}")
            path.chmod(0o755)
        self.now = 1000.0
        self.mains = True
        self.helpers = []

    def which(self, name):
        return shutil.which(name, path=str(self.bin))

    def spawn(self, *args, **kwargs):
        helper = subprocess.Popen(*args, **kwargs)
        self.helpers.append(helper)
        return helper

    def keeper(self, stay_awake=False, platform="linux", **options):
        options.setdefault("on_mains", lambda: self.mains)
        keeper = awake.Keeper(stay_awake, platform=platform, pid=4321, spawn=self.spawn,
                              which=self.which, clock=lambda: self.now,
                              background=lambda task: task(), **options)
        self.addCleanup(keeper.close)
        return keeper

    def calls(self):
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def until_status(self, keeper, status, busy=True):
        """Call `update` as the server's loop would, until it says `status`."""
        seen = []
        self.assertTrue(wait_for(lambda: seen.append(keeper.update(busy)) or seen[-1] == status),
                        seen[-3:])

    def holding(self):
        """What the newest running stand-in holds."""
        held = []
        for marker in self.root.glob("holding.*"):
            try:
                held.append((marker.stat().st_mtime_ns, marker.read_text()))
            except FileNotFoundError:  # its stand-in has just let go
                pass
        return max(held, key=lambda pair: pair[0])[1] or None if held else None


class LinuxKeeperTests(KeeperCase):
    def test_holds_while_busy_and_releases(self):
        keeper = self.keeper()
        self.assertEqual(keeper.update(False), "not held: idle")
        self.assertEqual(self.helpers, [])
        self.assertEqual(keeper.update(True), "requested")
        self.until_status(keeper, "held: sleep and idle")
        self.assertEqual(self.holding(), "sleep:idle")
        self.assertEqual(self.calls(), [[
            "systemd-inhibit", "--what=sleep:idle", "--who=runthere", "--why=running jobs",
            "--mode=block", "cat"]])
        self.assertEqual(keeper.update(False), "not held: idle")
        self.assertTrue(wait_for(lambda: self.holding() is None))
        self.assertTrue(wait_for(lambda: self.helpers[0].poll() == 0))

    def test_stay_awake_holds_when_idle(self):
        keeper = self.keeper(stay_awake=True)
        keeper.update(False)
        self.assertTrue(wait_for(lambda: self.holding() == "sleep:idle"))
        self.assertIn("--why=kept awake by --stay-awake", self.calls()[0])

    def test_falls_back_to_idle_when_refused(self):
        (self.root / "refuse").write_text("sleep:idle")
        keeper = self.keeper()
        self.assertEqual(keeper.update(True), "requested")
        self.assertTrue(wait_for(lambda: self.helpers[0].poll() is not None))
        self.assertEqual(keeper.update(True), "requested")  # noticed on this later call
        self.until_status(keeper, "held: idle only")
        self.assertEqual(self.holding(), "idle")
        self.assertEqual([c[1] for c in self.calls()], ["--what=sleep:idle", "--what=idle"])

        keeper.update(False)  # the next job does not ask again for what was just refused
        keeper.update(True)
        self.assertTrue(wait_for(lambda: len(self.calls()) == 3))
        self.assertEqual(self.calls()[2][1], "--what=idle")

        keeper.update(False)
        (self.root / "refuse").unlink()
        self.now += awake.RETRY_SECONDS  # someone may have logged in since
        keeper.update(True)
        self.assertTrue(wait_for(lambda: len(self.calls()) == 4))
        self.assertEqual(self.calls()[3][1], "--what=sleep:idle")

    def test_a_held_fallback_is_upgraded_later(self):
        (self.root / "refuse").write_text("sleep:idle")
        keeper = self.keeper(stay_awake=True)
        keeper.update(False)
        self.assertTrue(wait_for(lambda: self.helpers[0].poll() is not None))
        keeper.update(False)
        self.assertTrue(wait_for(lambda: self.holding() == "idle"))
        (self.root / "refuse").unlink()  # a person has logged in
        self.now += awake.RETRY_SECONDS - 1
        keeper.update(False)
        self.assertEqual(len(self.helpers), 2)
        self.now += 1
        self.assertEqual(keeper.update(False), "requested")
        self.until_status(keeper, "held: sleep and idle", busy=False)
        self.assertEqual(self.holding(), "sleep:idle")
        self.assertTrue(wait_for(lambda: self.helpers[1].poll() is not None))

    def test_both_refused_is_not_retried_at_once(self):
        (self.root / "refuse").write_text("sleep:idle idle")
        keeper = self.keeper()
        for expected in (1, 2):
            keeper.update(True)
            self.assertEqual(len(self.helpers), expected)
            self.assertTrue(wait_for(lambda: self.helpers[-1].poll() is not None))
        for _ in range(3):
            self.assertEqual(keeper.update(True), "not held: the lock was refused")
        self.assertEqual(len(self.helpers), 2)

    def test_a_helper_that_dies_later_is_replaced(self):
        keeper = self.keeper()
        self.until_status(keeper, "held: sleep and idle")
        self.helpers[0].kill()
        self.helpers[0].wait()
        self.assertEqual(keeper.update(True), "requested")
        self.assertEqual(len(self.helpers), 2)
        self.assertIn("--what=sleep:idle", self.helpers[1].args)

    def test_a_slow_refusal_is_never_called_held(self):
        (self.root / "slow").write_text("1")
        (self.root / "refuse").write_text("sleep:idle idle")
        keeper = self.keeper()
        for _ in range(2):
            keeper.update(True)
            self.now += 100  # however long it has been running
            self.assertEqual(keeper.update(True), "requested")
            self.assertTrue(wait_for(lambda: self.helpers[-1].poll() is not None))
        self.assertEqual(keeper.update(True), "not held: the lock was refused")

    def test_no_lock_on_battery(self):
        self.mains = False
        keeper = self.keeper(stay_awake=True)
        self.assertEqual(keeper.update(True), "not held: on battery")
        self.assertEqual(self.helpers, [])
        self.mains = True
        self.assertEqual(keeper.update(True), "not held: on battery")  # read 30 s apart
        self.now += 30
        keeper.update(True)  # this call starts the reading, which the next one sees
        self.assertEqual(keeper.update(True), "requested")
        self.assertTrue(wait_for(lambda: self.holding() is not None))
        self.mains = False
        self.now += 30
        keeper.update(True)
        self.assertEqual(keeper.update(True), "not held: on battery")
        self.assertTrue(wait_for(lambda: self.holding() is None))

    def test_the_power_source_is_read_at_most_every_30_seconds(self):
        reads = []
        keeper = self.keeper(on_mains=lambda: reads.append(1) or True)
        for _ in range(60):
            self.now += 0.5
            keeper.update(False)
        self.assertEqual(len(reads), 2)

    def test_a_missing_helper(self):
        (self.bin / "systemd-inhibit").unlink()
        keeper = self.keeper()
        self.assertEqual(keeper.update(True), "not held: systemd-inhibit is not installed")
        self.assertEqual(keeper.startup_line(), "lock not held: systemd-inhibit is not installed")

    def test_update_never_raises(self):
        keeper = self.keeper()

        def broken(*args, **kwargs):
            raise PermissionError(13, "no")

        keeper._spawn = broken
        self.assertIn("cannot start systemd-inhibit", keeper.update(True))
        keeper._spawn = lambda *a, **k: 1 / 0
        self.assertEqual(keeper.update(True), "not held: ZeroDivisionError")

        def no_thread(task):
            raise RuntimeError("can't start new thread")

        keeper._background = no_thread
        self.now += 30
        self.assertEqual(keeper.update(False), "not held: RuntimeError")

    def test_close(self):
        keeper = self.keeper(stay_awake=True)
        keeper.update(False)
        self.assertTrue(wait_for(lambda: self.holding() is not None))
        keeper.close()
        self.assertEqual(self.helpers[0].poll(), 0)
        self.assertIsNone(self.holding())
        self.assertEqual(keeper.update(True), "not held: closed")
        self.assertEqual(len(self.helpers), 1)
        keeper.close()

    def test_the_lock_ends_when_the_worker_is_killed(self):
        script = (
            "import sys, shutil, time\n"
            "from runthere import awake\n"
            "k = awake.Keeper(True, platform='linux', on_mains=lambda: True,\n"
            "                 which=lambda n: shutil.which(n, path=sys.argv[1]))\n"
            "k.update(True); print(flush=True); time.sleep(60)\n"
        )
        environment = {**os.environ,
                       "PYTHONPATH": str(Path(runthere.__file__).resolve().parents[1])}
        worker = subprocess.Popen([sys.executable, "-c", script, str(self.bin)],
                                  env=environment, stdout=subprocess.PIPE)
        self.addCleanup(worker.stdout.close)
        self.addCleanup(worker.wait)
        self.addCleanup(worker.kill)
        worker.stdout.readline()
        self.assertTrue(wait_for(lambda: self.holding() is not None))
        worker.send_signal(signal.SIGKILL)
        self.assertTrue(wait_for(lambda: self.holding() is None))

    def test_startup_line(self):
        def real(stay_awake):
            keeper = awake.Keeper(stay_awake, platform="linux", which=self.which,
                                  on_mains=lambda: self.mains, spawn=self.spawn)
            self.addCleanup(keeper.close)
            return keeper

        self.assertEqual(real(False).startup_line(),
                         "not held now; held while jobs run on mains power (sleep and idle)")
        self.assertTrue(wait_for(lambda: self.holding() is None))
        self.assertEqual(real(True).startup_line(),
                         "lock held (sleep and idle) while on mains power")
        (self.root / "refuse").write_text("sleep:idle")
        self.assertIn("(idle only) while on mains power; a suspend from the desktop",
                      real(True).startup_line(wait=10))
        self.mains = False
        self.assertEqual(real(True).startup_line(), "lock not held: on battery")


class MacKeeperTests(KeeperCase):
    def test_caffeinate(self):
        keeper = self.keeper(platform="darwin")
        self.assertEqual(keeper.update(True), "requested")
        self.assertTrue(wait_for(lambda: self.calls()))
        self.assertEqual(self.calls(), [["caffeinate", "-i", "-s", "-w", "4321"]])
        self.now += 1
        self.assertEqual(keeper.update(True), "held: idle and system sleep")
        self.assertEqual(keeper.update(False), "not held: idle")
        self.assertTrue(wait_for(lambda: self.helpers[0].poll() == -signal.SIGTERM))

    def test_missing_and_ending_helper(self):
        (self.bin / "caffeinate").write_text("#!/bin/sh\nexit 1\n")
        keeper = self.keeper(platform="darwin")
        keeper.update(True)
        self.assertTrue(wait_for(lambda: self.helpers[0].poll() is not None))
        self.assertEqual(keeper.update(True), "not held: the lock was refused")
        (self.bin / "caffeinate").unlink()
        self.now += awake.RETRY_SECONDS
        self.assertEqual(keeper.update(True), "not held: caffeinate is not installed")

    def test_power_from_pmset(self):
        for text, expected in (
                ("Now drawing from 'AC Power'\n -InternalBattery-0 80%; charging", True),
                ("Now drawing from 'Battery Power'\n -InternalBattery-0 80%; discharging", False),
                ("Now drawing from 'UPS Power'", False), ("Now drawing from 'AC Power'", True)):
            (self.root / "power").write_text(text)
            self.assertEqual(awake.mac_on_mains(self.which), expected, text)
        self.assertTrue(awake.mac_on_mains(lambda name: None))


class OtherSystemTests(KeeperCase):
    def test_unsupported(self):
        self.assertEqual(self.keeper(platform="freebsd14").update(True),
                         "not held: not supported on this system")


class PowerSupplyTests(unittest.TestCase):
    def mains(self, **supplies) -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            for name, values in supplies.items():
                (Path(temporary) / name).mkdir()
                for key, value in values.items():
                    (Path(temporary) / name / key).write_text(value + "\n")
            return awake.linux_on_mains(Path(temporary))

    def observed(self, **supplies):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, values in supplies.items():
                (root / name).mkdir()
                for key, value in values.items():
                    (root / name / key).write_text(value + "\n")
            return awake.linux_on_mains(root), system.power(root)["source"]

    def test_power_supplies(self):
        ac = {"type": "Mains", "online": "1"}
        unplugged = {"type": "Mains", "online": "0"}
        full = {"type": "Battery", "status": "Not charging"}
        draining = {"type": "Battery", "status": "Discharging"}
        charging = {"type": "Battery", "status": "Charging"}
        mouse = {"type": "Battery", "status": "Discharging", "scope": "Device"}
        usb = {"type": "USB", "online": "1"}
        self.assertTrue(self.mains())  # a desktop or a virtual machine
        self.assertTrue(self.mains(mouse=mouse))
        self.assertTrue(self.mains(AC=ac, BAT0=full))
        self.assertTrue(self.mains(AC=ac, BAT0=draining))  # a charger too weak for the load
        self.assertFalse(self.mains(AC=unplugged, BAT0=draining))
        self.assertFalse(self.mains(AC=unplugged, BAT0=full))
        self.assertTrue(self.mains(AC=unplugged, BAT0=charging, port=usb))
        self.assertFalse(self.mains(BAT0=draining, port=usb))
        self.assertTrue(self.mains(BAT0=charging))
        self.assertTrue(awake.linux_on_mains(Path("/nonexistent")))
        self.assertEqual(self.observed(BAT0=draining, port=usb), (False, "battery"))
        self.assertEqual(self.observed(UPS={"type": "UPS", "status": "Discharging"}),
                         (False, "battery"))


if __name__ == "__main__":
    unittest.main()
