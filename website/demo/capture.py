#!/usr/bin/env python3
"""Run the real runthere and save what it prints as the website's terminal transcripts.

    python3 website/demo/capture.py

Needs Linux with unprivileged user namespaces, and `ip` from iproute2. The script restarts itself
in namespaces of its own, where it may invent the host names and addresses that appear on the
website: two workers (`desktop` and `homelab`) and a client, on a network that exists only there.
Nothing outside is changed and every process ends with the script. The home folders are made in a
temporary file system, so no real path or user name can reach the output. The system's power
manager cannot be reached from there, so a stand-in `systemd-inhibit` grants the sleep lock, as an
ordinary desktop session does.
"""

import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "src"
BASE = Path("/srv")
USER = "you"
DESKTOP, HOMELAB = "192.168.1.42", "192.168.1.50"
UNSHARE = ["unshare", "--map-root-user", "--net", "--uts", "--mount", "--pid", "--fork",
           "--mount-proc", "--kill-child"]

# The project that the "train" examples send. It only prints and writes a small file.
TRAIN = """\
import time

for step in (1, 2, 3):
    time.sleep(SECONDS)
    print(f"step {step}/3  loss {1 / (step + 1):.3f}")
open("model.txt", "w").write("trained\\n")
print("saved model.txt")
"""
SLOW_TRAIN = """\
import os, time

for step in (1, 2, 3):
    time.sleep(3)
    print(f"step {step}/3  loss {1 / (step + 1):.3f}")
os.makedirs("results", exist_ok=True)
open("results/model.txt", "w").write("trained\\n")
"""


def run(*command):
    subprocess.run(command, check=True)


def environment(home, packages):
    return {
        "HOME": str(home), "USER": USER, "LOGNAME": USER, "SHELL": "/bin/sh",
        "PATH": "%s:/usr/bin:/bin" % (BASE / "bin"), "LANG": "C.UTF-8", "COLUMNS": "100",
        "PYTHONPATH": packages, "PYTHONDONTWRITEBYTECODE": "1",
    }


def plain(data):
    """What a terminal would still show: a line redrawn with \\r keeps its last drawing."""
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").split("\r")[-1].rstrip() for line in text.split("\n"))


def in_terminal(command, env, cwd, answers=()):
    """Run a command with a terminal for input and output. `answers` is [(prompt, reply)]."""
    master, slave = pty.openpty()
    child = subprocess.Popen(command, env=env, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                             start_new_session=True)
    os.close(slave)
    seen, waiting = b"", list(answers)
    end = time.monotonic() + 90
    while time.monotonic() < end:
        if select.select([master], [], [], 0.2)[0]:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
            if waiting and waiting[0][0].encode() in seen:
                os.write(master, (waiting.pop(0)[1] + "\n").encode())
        elif child.poll() is not None:
            break
    else:
        child.kill()
        raise SystemExit("timed out: %s\n%s" % (command, plain(seen)))
    os.close(master)
    if child.wait(timeout=30):
        raise SystemExit("failed: %s\n%s" % (command, plain(seen)))
    return plain(seen).strip("\n")


def serve(name, address, env):
    """Start a worker in a UTS namespace of its own, so that it has its own host name."""
    log = BASE / (name + ".log")
    with open(log, "wb") as output:
        subprocess.Popen(
            ["unshare", "--uts", "sh", "-c", 'hostname "$0" && exec "$@"', name,
             "runthere", "serve", "--bind", address],
            env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output, cwd=env["HOME"])
    for _ in range(300):
        text = plain(log.read_bytes())
        if "Waiting for jobs" in text:
            return text.strip("\n")
        time.sleep(0.1)
    raise SystemExit("serve did not start:\n" + plain(log.read_bytes()))


def code_in(text):
    return re.search(r"Pairing code: +([A-Z0-9]{4}-[A-Z0-9]{4})", text)[1]


def save(name, title, *lines, columns=False):
    head = "% title: " + title + "\n" + ("% columns\n" if columns else "")
    text = head + "\n".join(lines).rstrip() + "\n"
    (HERE / (name + ".txt")).write_text(text, encoding="utf-8")
    print("wrote %s.txt" % name)


def shortened(reply):
    """A --json reply with only the fields that matter here, on a few lines."""
    keep = {key: reply[key] for key in ("ok", "command", "state", "exit_code")}
    first = json.dumps(keep)[:-1] + ","
    lines = [first, ' "job": {"id": %s, ...},' % json.dumps(reply["job"]["id"])]
    if reply.get("downloaded"):
        lines.append(' "downloaded": %s,' % json.dumps(reply["downloaded"]))
    lines.append(' "next": %s, ...}' % json.dumps(reply["next"]))
    return "\n".join(lines)


def capture(packages):
    run("mount", "-t", "tmpfs", "tmpfs", str(BASE))
    run("mount", "-t", "tmpfs", "tmpfs", "/run")  # hides the sockets of local services
    run("ip", "link", "set", "lo", "up")
    device = "demo0"
    if subprocess.run(["ip", "link", "add", device, "type", "dummy"]).returncode:
        device = "lo"  # some kernels, such as those of cloud containers, have no dummy device
    run("ip", "addr", "add", DESKTOP + "/24", "dev", device)
    run("ip", "addr", "add", HOMELAB + "/24", "dev", device)
    run("ip", "link", "set", device, "up")
    run("ip", "route", "add", "default", "via", "192.168.1.1", "dev", device)
    run("hostname", "laptop")

    (BASE / "bin").mkdir()
    wrapper = BASE / "bin" / "runthere"
    wrapper.write_text('#!/bin/sh\nexec "%s" -m runthere "$@"\n' % sys.executable)
    wrapper.chmod(0o755)
    inhibit = BASE / "bin" / "systemd-inhibit"
    inhibit.write_text('#!/bin/sh\nwhile [ "${1#--}" != "$1" ]; do shift; done\nexec "$@"\n')
    inhibit.chmod(0o755)
    homes = {name: BASE / name for name in ("desktop", "homelab", USER)}
    for home in homes.values():
        home.mkdir()
    envs = {name: environment(home, packages) for name, home in homes.items()}
    client, home = envs[USER], homes[USER]

    desktop = serve("desktop", DESKTOP, envs["desktop"])
    save("serve", "On the machine that will do the work", "$ runthere serve", desktop)

    paired = in_terminal(["runthere", "pair", "--ip", DESKTOP], client, home,
                         [("Pairing code", code_in(desktop))])
    paired = re.sub(r"(rt_\w{8})[\w-]+", r"\1...", paired)
    save("pair", "On the machine where you work", "$ runthere pair --ip " + DESKTOP, paired)

    test = home / "runthere-test"
    test.mkdir()
    first = in_terminal(["runthere", "run", "--", "uname", "-n"], client, test)
    save("first-job", "Your first job", "$ mkdir -p ~/runthere-test && cd ~/runthere-test",
         "$ runthere run -- uname -n", first)

    project = home / "myproject"
    project.mkdir()
    (project / "train.py").write_text(TRAIN.replace("SECONDS", "0.2"))
    hero = in_terminal(["runthere", "run", "-o", "model.txt", "--", "python3", "train.py"],
                       client, project)
    save("hero", "On your laptop, in your project folder",
         "$ runthere run -o model.txt -- python3 train.py", hero)

    (project / "model.txt").unlink()
    (project / "train.py").write_text(SLOW_TRAIN)
    command = "runthere run --json --max-wait 5 -o results/ -- python3 train.py"
    lines = []
    for _ in range(8):
        done = subprocess.run(command.split(), env=client, cwd=project, capture_output=True,
                              timeout=60)
        reply = json.loads(done.stdout)
        lines += ["$ " + command, shortened(reply), ""]
        if not reply["next"]:
            break
        command = reply["next"]
    if not reply["ok"]:
        raise SystemExit("the agent example did not succeed: %s" % reply)
    save("agent", "What a coding agent reads from stdout (some fields left out)", *lines)

    homelab = serve("homelab", HOMELAB, envs["homelab"])
    in_terminal(["runthere", "pair", "--ip", HOMELAB], client, home,
                [("Pairing code", code_in(homelab))])
    table = in_terminal(["runthere", "check"], client, project)
    other = in_terminal(["runthere", "run", "--host", "homelab", "--", "uname", "-n"], client, test)
    save("several", "Two workers, both on one test computer, so the figures match",
         "$ runthere check", table, "$ runthere run --host homelab -- uname -n", other, columns=True)


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--inside":
        capture(sys.argv[2])
        return
    import cryptography

    if not shutil.which("unshare") or not shutil.which("ip"):
        raise SystemExit("this needs unshare and ip (Linux)")
    packages = os.pathsep.join([str(SOURCE), str(Path(cryptography.__file__).parents[1])])
    command = UNSHARE + [sys.executable, str(HERE / "capture.py"), "--inside", packages]
    raise SystemExit(subprocess.run(command).returncode)


if __name__ == "__main__":
    main()
