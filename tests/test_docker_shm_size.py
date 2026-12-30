"""The worker owner's Docker shared-memory setting reaches the job container."""

import contextlib
import io
import json
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_security import DockerCase
from test_service import ServiceCase
from workercase import WorkerCase

from runthere import RunthereError, cli, service


class ContainerTests(DockerCase):
    def run_line(self, **options):
        self.path(str(self.bin), os.environ["PATH"])
        jobs = self.manager(docker_image="image", **options)
        job = self.start(jobs, ["echo", "--shm-size", "job-argument"])
        self.assertEqual(self.finished(job), "succeeded")
        line = next(entry for entry in (self.log / "argv").read_text().splitlines()
                    if " run " in entry)
        return line.split()

    def test_passed_to_docker_not_to_the_job(self):
        words = self.run_line(docker_shm_size="1g")
        options, command = words[:words.index("image")], words[words.index("image"):]
        self.assertEqual(options[options.index("--shm-size") + 1], "1g")
        self.assertEqual(options.count("--shm-size"), 1)
        self.assertEqual(command, ["image", "echo", "--shm-size", "job-argument"])

    def test_omitted_leaves_the_default_alone(self):
        words = self.run_line()
        self.assertNotIn("--shm-size", words[:words.index("image")])

    def test_without_an_image_refused(self):
        with self.assertRaisesRegex(RunthereError, "together with --docker"):
            self.manager(docker_shm_size="1g")

    def test_invalid_size_refused(self):
        for value in ("", "zero", "0m", "-1g", "0.5b", "1g\n--privileged", "9000000000000000000g"):
            with self.subTest(size=value), self.assertRaisesRegex(RunthereError, "positive size"):
                self.manager(docker_image="image", docker_shm_size=value)

    def test_common_size_forms(self):
        for value in ("64", "512m", "1.5g", "256MiB", "1 GiB"):
            with self.subTest(size=value):
                manager = self.manager(docker_image="image", docker_shm_size=value)
                self.assertEqual(manager.docker_shm_size, value)
                manager.shutdown()


class WorkerWiringTests(WorkerCase):
    server_options = {"docker_image": "img", "docker_shm_size": "512m"}

    def test_setting_reaches_jobs(self):
        self.assertEqual(self.server.jobs.docker_shm_size, "512m")


class CommandLineTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_hint_preserves_setting(self):
        args = self.parse("serve", "--docker", "img", "--docker-shm-size", "1g")
        self.assertEqual(cli.service_command(args),
                         "runthere service install --docker img --docker-shm-size 1g")

    def test_service_command_passes_setting(self):
        args = self.parse("service", "install", "--docker", "img", "--docker-shm-size", "1g")
        with mock.patch.object(service, "install", return_value=0) as install:
            self.assertEqual(args.handler(args), 0)
        self.assertEqual(install.call_args.args[0].docker_shm_size, "1g")

    def test_serve_refuses_setting_without_docker_before_listening(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}), \
                    mock.patch("runthere.server.WorkerServer") as server, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                result = cli.main(["serve", "--docker-shm-size", "1g", "--no-code"])
            self.assertEqual(result, cli.EXIT_RUNTHERE_ERROR)
            self.assertIn("--docker-shm-size only makes sense together with --docker",
                          err.getvalue())
            server.assert_not_called()
            self.assertFalse(home.exists())

    def test_serve_passes_setting_to_server(self):
        class ReachedServer(Exception):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            args = self.parse("serve", "--docker", "img", "--docker-shm-size", "512m",
                              "--no-keep-awake", "--no-code")
            real_open = open
            opened = []

            def track_open(*args, **kwargs):
                handle = real_open(*args, **kwargs)
                opened.append(handle)
                return handle

            try:
                with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}), \
                        mock.patch("builtins.open", side_effect=track_open), \
                        mock.patch.object(cli, "find_docker", return_value="/fake/docker"), \
                        mock.patch.object(cli.limits, "cannot_enforce", return_value=None), \
                        mock.patch("runthere.server.WorkerServer", side_effect=ReachedServer) as server:
                    with self.assertRaises(ReachedServer):
                        cli.cmd_serve(args)
                self.assertEqual(server.call_args.kwargs["docker_shm_size"], "512m")
            finally:
                for handle in opened:
                    handle.close()


class ServiceTests(ServiceCase):
    def unit(self):
        return (self.config / "systemd" / "user" / "runthere.service").read_text()

    def record(self):
        return json.loads((self.server / "service.json").read_text())

    def test_config_survives_reinstall_and_can_be_changed(self):
        self.assertEqual(self.install(docker="img", docker_shm_size="1g"), 0)
        self.assertIn('"--docker-shm-size" "1g"', self.unit())
        self.assertEqual(self.record()["docker_shm_size"], "1g")
        self.assertEqual(self.install(docker_shm_size="512 MiB"), 0)
        self.assertEqual(self.install(), 0)
        self.assertIn('"--docker-shm-size" "512 MiB"', self.unit())
        self.assertEqual(self.record()["docker_shm_size"], "512 MiB")
        with mock.patch.object(service, "Host", return_value=self.host), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["service", "status", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["data"]["docker_shm_size"], "512 MiB")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(service.show_status(self.host), 0)
        self.assertIn("shared memory: 512 MiB", out.getvalue())

    def test_turning_off_docker_drops_its_size(self):
        self.assertEqual(self.install(docker="img", docker_shm_size="1g"), 0)
        self.assertEqual(self.install(docker=False), 0)
        self.assertNotIn("--docker-shm-size", self.unit())
        self.assertIsNone(self.record()["docker_shm_size"])

    def test_reset_uses_docker_default(self):
        self.assertEqual(self.install(docker="img", docker_shm_size="1g"), 0)
        self.assertEqual(self.install(docker="img", reset=True), 0)
        self.assertNotIn("--docker-shm-size", self.unit())
        self.assertIsNone(self.record()["docker_shm_size"])
        self.assertIsNone(service.gather_status(self.host)["docker_shm_size"])

    def test_refused_without_docker_or_with_invalid_size(self):
        self.assert_refused("together with --docker", docker_shm_size="1g")
        self.assert_refused("positive size", docker="img", docker_shm_size="0m")
        self.assertEqual(self.install(docker="img", docker_shm_size="1g"), 0)
        self.assert_refused("together with --docker", docker=False, docker_shm_size="512m")

    def test_older_record_has_no_size_and_keeps_docker_default(self):
        self.assertEqual(self.install(docker="img"), 0)
        old = self.record()
        del old["docker_shm_size"]
        (self.server / "service.json").write_text(json.dumps(old))
        self.assertIsNone(service.gather_status(self.host)["docker_shm_size"])
        self.assertEqual(self.install(), 0)
        self.assertIsNone(self.record()["docker_shm_size"])
        self.assertNotIn("--docker-shm-size", self.unit())


class LaunchdTests(ServiceCase):
    platform = "darwin"

    def test_launch_agent_gets_the_option(self):
        self.assertEqual(self.install(docker="img", docker_shm_size="1 GiB"), 0)
        path = self.home / "Library" / "LaunchAgents" / "runthere.worker.plist"
        argv = plistlib.loads(path.read_bytes())["ProgramArguments"]
        self.assertEqual(argv[argv.index("--docker-shm-size") + 1], "1 GiB")
