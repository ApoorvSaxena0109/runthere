"""`--docker-network none`: containers of jobs get no network, or nothing runs."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import free_port
from test_cli import environment
from test_security import DockerCase
from test_service import ServiceCase
from workercase import WorkerCase

from runthere import RunthereError, check, cli


class ContainerTests(DockerCase):
    """What docker is asked to run, with a stand-in for it."""

    def run_line(self, **options) -> list:
        self.path(str(self.bin), os.environ["PATH"])
        jobs = self.manager(docker_image="image", **options)
        job = self.start(jobs, ["echo", "--network", "host"])
        self.assertEqual(self.finished(job), "succeeded")
        line = next(entry for entry in (self.log / "argv").read_text().splitlines()
                    if " run " in entry)
        return line.split()

    def test_none_is_given_to_docker_before_the_image(self):
        words = self.run_line(docker_network="none")
        options, command = words[:words.index("image")], words[words.index("image"):]
        self.assertEqual(options[options.index("--network") + 1], "none")
        self.assertEqual(options.count("--network"), 1)
        self.assertEqual(command, ["image", "echo", "--network", "host"])  # only the job's words

    def test_without_the_option_docker_chooses_the_network(self):
        words = self.run_line()
        self.assertNotIn("--network", words[:words.index("image")])

    def test_nothing_that_gives_access_is_accepted(self):
        for network in ("host", "bridge", "container:other", ""):
            with self.subTest(network=network), self.assertRaisesRegex(RunthereError, "none"):
                self.manager(docker_image="image", docker_network=network)

    def test_without_an_image_it_is_refused(self):
        with self.assertRaisesRegex(RunthereError, "Docker image"):
            self.manager(docker_network="none")


class StatusTests(WorkerCase):
    server_options = {"docker_image": "img", "docker_network": "none"}

    def setUp(self):
        super().setUp()
        self.server.jobs.docker = None  # no real docker is asked about the image

    def test_the_client_is_told(self):
        status = self.worker().status()
        self.assertEqual((status["docker_image"], status["docker_network"]), ("img", "none"))

    def test_check_shows_the_image(self):
        worker = self.worker()
        report = "\n".join(check.render(check.detail(worker, "box", self.project)))
        self.assertIn("Jobs there run in img, without network;", report)
        data = check.overview([("box", True, lambda: worker)], self.project)
        self.assertEqual((data["workers"][0]["docker_image"], data["workers"][0]["docker_network"]),
                         ("img", "none"))
        self.assertIn("    Jobs run in the Docker image img, without network",
                      check.render_overview(data))

    def test_check_tells_a_plain_worker_apart(self):
        self.server.jobs.docker_image = self.server.jobs.docker_network = None
        worker = self.worker()
        data = check.overview([("box", True, lambda: worker)], self.project)
        self.assertIsNone(data["workers"][0]["docker_image"])
        self.assertNotIn("Docker", "\n".join(check.render_overview(data)))
        data["workers"][0]["docker_image"] = "a\x1b[2J"  # what a hostile worker might send
        self.assertIn("    Jobs run in the Docker image a?[2J", check.render_overview(data))


class CommandLineTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def refuse_before_server(self, message, *options, missing_docker=False):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            args = self.parse("serve", *options, "--bind", "127.0.0.1", "--no-code")
            real_open = open
            opened = []

            def track_open(*args, **kwargs):
                handle = real_open(*args, **kwargs)
                opened.append(handle)
                return handle

            try:
                with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}), \
                        mock.patch("builtins.open", side_effect=track_open), \
                        mock.patch.object(cli, "find_docker", return_value=None) as find_docker, \
                        mock.patch("runthere.server.WorkerServer",
                                   side_effect=AssertionError(
                                       "serve must refuse before listening")) as server:
                    with self.assertRaisesRegex(RunthereError, message):
                        cli.cmd_serve(args)
                    server.assert_not_called()
                    if missing_docker:
                        find_docker.assert_called_once_with()
            finally:
                for handle in opened:
                    handle.close()

    def test_only_none_is_understood(self):
        for argv in (["serve"], ["service", "install"]):
            args = self.parse(*argv, "--docker", "img", "--docker-network", "none")
            self.assertEqual(args.docker_network, "none")
            for network in ("host", "bridge"):
                with self.subTest(command=argv, network=network), \
                        contextlib.redirect_stderr(io.StringIO()), \
                        self.assertRaises(cli.UsageExit):
                    self.parse(*argv, "--docker", "img", "--docker-network", network)

    def test_serve_refuses_it_without_docker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = subprocess.run(
                [sys.executable, "-m", "runthere", "serve", "--docker-network", "none",
                 "--bind", "127.0.0.1", "--port", str(free_port()), "--no-code"],
                env=environment(root / "home", HOME=str(root)), capture_output=True, text=True,
                timeout=30,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--docker-network only makes sense together with --docker", result.stderr)

    def test_serve_refuses_docker_gpus_without_docker_before_listening(self):
        self.refuse_before_server("--docker-gpus only makes sense together with --docker",
                                  "--docker-gpus")

    def test_serve_refuses_a_missing_docker_command_before_listening(self):
        self.refuse_before_server("docker command is not installed", "--docker", "image",
                                  missing_docker=True)

    def test_the_service_hint_keeps_it(self):
        args = self.parse("serve", "--docker", "img", "--docker-network", "none")
        self.assertEqual(cli.service_command(args),
                         "runthere service install --docker img --docker-network none")


class ServiceTests(ServiceCase):
    def unit(self) -> str:
        return (self.config / "systemd" / "user" / "runthere.service").read_text()

    def record(self) -> dict:
        return json.loads((self.server / "service.json").read_text())

    def test_the_service_keeps_it_and_says_when_it_is_dropped(self):
        self.install(docker="img", docker_network="none")
        self.assertIn('"--docker" "img" "--docker-network" "none"', self.unit())
        self.assertIn("in the Docker image img, without network", self.text())
        self.assertEqual(self.record()["docker_network"], "none")

        self.said.clear()
        self.install(docker="img", reset=True)
        self.assertIn("containers get network access again", self.text())
        self.assertNotIn("--docker-network", self.unit())
        self.assertIsNone(self.record()["docker_network"])

    def test_it_is_refused_without_docker_or_with_another_value(self):
        self.assert_refused("together with --docker", docker_network="none")
        self.assert_refused("can only be none", docker="img", docker_network="host")


if __name__ == "__main__":
    unittest.main()
