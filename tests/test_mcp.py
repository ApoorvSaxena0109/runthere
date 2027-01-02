"""`runthere mcp`: the protocol, and the tools against a real worker."""

import io
import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from commandcase import ResultCommandCase
from helpers import environment

from runthere import mcp
from runthere.server import WorkerServer


def request(ident, method, params=None) -> dict:
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        message["params"] = params
    return message


class ProtocolCase(unittest.TestCase):
    def setUp(self):
        self.server = mcp.Server()

    def ask(self, method, params=None, ident=1) -> dict:
        reply = self.server.handle(request(ident, method, params))
        self.assertEqual(reply["id"], ident)
        self.assertEqual(reply["jsonrpc"], "2.0")
        return reply

    def error_code(self, reply: dict) -> int:
        self.assertNotIn("result", reply)
        return reply["error"]["code"]


class Handshake(ProtocolCase):
    def test_the_clients_version_is_answered_when_it_is_supported(self):
        for version in mcp.PROTOCOLS:
            reply = self.ask("initialize", {"protocolVersion": version, "capabilities": {}})
            self.assertEqual(reply["result"]["protocolVersion"], version)
        info = reply["result"]
        self.assertEqual(info["serverInfo"]["name"], "runthere")
        self.assertIn("tools", info["capabilities"])

    def test_an_unknown_version_is_answered_with_the_newest(self):
        reply = self.ask("initialize", {"protocolVersion": "2031-01-01"})
        self.assertEqual(reply["result"]["protocolVersion"], "2025-06-18")

    def test_initialize_without_a_version_is_invalid_params(self):
        for params in (None, {}, {"protocolVersion": 3}, []):
            self.assertEqual(self.error_code(self.ask("initialize", params)), -32602)

    def test_ping_and_notifications(self):
        self.assertEqual(self.ask("ping")["result"], {})
        for method in ("notifications/initialized", "notifications/cancelled", "unknown/thing"):
            self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": method}))
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "ping"}))  # no id: no reply


class Errors(ProtocolCase):
    def test_unknown_method(self):
        self.assertEqual(self.error_code(self.ask("resources/list")), -32601)

    def test_malformed_lines(self):
        for line in (b"{", b"not json", b"\xff\xfe", b'{"jsonrpc": "2.0", "id": 1,'):
            reply = self.server.handle_line(line)
            self.assertEqual(reply["error"]["code"], -32700, line)
            self.assertIsNone(reply["id"])

    def test_blank_lines_are_ignored(self):
        self.assertIsNone(self.server.handle_line(b"  \r\n"))

    def test_invalid_requests(self):
        for message in (3, "x", None, {}, {"jsonrpc": "1.0", "id": 1, "method": "ping"},
                        {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": 1, "method": 5},
                        {"jsonrpc": "2.0", "id": [1], "method": "ping"},
                        {"jsonrpc": "2.0", "id": True, "method": "ping"}, []):
            reply = self.server.handle(message)
            self.assertEqual(reply["error"]["code"], -32600, message)

    def test_a_batch_is_answered_one_by_one(self):
        replies = self.server.handle([request(1, "ping"), {"jsonrpc": "2.0", "method": "ping"},
                                      request(2, "nope")])
        self.assertEqual([reply["id"] for reply in replies], [1, 2])
        self.assertIsNone(self.server.handle([{"jsonrpc": "2.0", "method": "ping"}]))

    def test_tools_call_with_bad_params(self):
        for params in (None, [], {}, {"name": 4}, {"name": "runthere_nothing"}):
            self.assertEqual(self.error_code(self.ask("tools/call", params)), -32602, params)

    def test_a_bug_in_a_tool_is_an_error_reply_not_a_crash(self):
        with mock.patch.object(mcp, "run_command", side_effect=RuntimeError("boom")):
            reply = self.ask("tools/call", {"name": "runthere_workers"})
        self.assertEqual(self.error_code(reply), -32603)
        self.assertEqual(self.ask("ping")["result"], {})


class Listing(ProtocolCase):
    def check_schema(self, schema: dict, where: str):
        self.assertEqual(schema["type"], "object", where)
        self.assertIs(schema["additionalProperties"], False, where)
        for name, prop in schema["properties"].items():
            self.assertIn(prop["type"], ("string", "integer", "number", "boolean", "array"), name)
            self.assertTrue(prop["description"] if "items" not in prop or prop["type"] != "array"
                            else prop.get("description"), f"{where}.{name} needs a description")
            if prop["type"] == "array":
                self.assertIn("type", prop["items"])
        for name in schema.get("required", []):
            self.assertIn(name, schema["properties"])

    def test_every_tool_has_a_schema_and_a_description(self):
        tools = self.ask("tools/list")["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], [
            "runthere_workers", "runthere_check", "runthere_run", "runthere_jobs",
            "runthere_wait", "runthere_logs", "runthere_pull", "runthere_cancel"])
        for tool in tools:
            self.assertGreater(len(tool["description"]), 40, tool["name"])
            self.check_schema(tool["inputSchema"], tool["name"])
            self.assertEqual(set(tool["annotations"]) & {"readOnlyHint", "destructiveHint"},
                             {"readOnlyHint", "destructiveHint"})
            json.dumps(tool)  # nothing that JSON cannot hold
        run = next(tool for tool in tools if tool["name"] == "runthere_run")
        self.assertEqual(run["inputSchema"]["properties"]["command"]["type"], "array")
        self.assertEqual(run["inputSchema"]["required"], ["command", "project_dir"])
        self.assertEqual(run["inputSchema"]["properties"]["max_wait"]["default"], 60)

    def test_read_only_hides_what_changes_things(self):
        self.server = mcp.Server(mcp.Settings(read_only=True))
        tools = {tool["name"]: tool for tool in self.ask("tools/list")["result"]["tools"]}
        self.assertEqual(set(tools), {"runthere_workers", "runthere_check", "runthere_jobs",
                                      "runthere_logs", "runthere_wait"})
        for name in ("outputs", "changed", "into"):
            self.assertNotIn(name, tools["runthere_wait"]["inputSchema"]["properties"])
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in tools.values()))
        for name in ("runthere_run", "runthere_pull", "runthere_cancel"):
            reply = self.ask("tools/call", {"name": name, "arguments": {}})
            self.assertEqual(self.error_code(reply), -32602)

    def test_a_pinned_worker_cannot_be_changed(self):
        self.server = mcp.Server(mcp.Settings(worker="box"))
        for tool in self.ask("tools/list")["result"]["tools"]:
            self.assertNotIn("worker", tool["inputSchema"]["properties"], tool["name"])
        result = self.ask("tools/call", {"name": "runthere_check",
                                         "arguments": {"worker": "other"}})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("fixed to the worker 'box'", result["content"][0]["text"])


class Refusals(ProtocolCase):
    """Nothing here may start a command: `run_command` is replaced by one that fails."""

    def refused(self, name, arguments, *words):
        with mock.patch.object(mcp, "run_command", side_effect=AssertionError("it ran")):
            result = self.ask("tools/call", {"name": name, "arguments": arguments})["result"]
        self.assertTrue(result["isError"], arguments)
        text = result["content"][0]["text"]
        for word in words:
            self.assertIn(word, text)

    def test_unknown_inputs_are_named(self):
        self.refused("runthere_check", {"colour": 1}, "unknown input `colour`", "worker")
        self.refused("runthere_run", {"command": ["true"], "project_dir": ".", "shell": True},
                     "`shell`")

    def test_values_that_would_be_options(self):
        self.refused("runthere_wait", {"job_id": "--help"}, "job_id")
        self.refused("runthere_logs", {"job_id": "-1"}, "job_id")
        self.refused("runthere_check", {"worker": "--json"}, "must not start with '-'")
        self.refused("runthere_run", {"command": ["true"], "project_dir": ".",
                                      "outputs": ["--changed"]}, "outputs[0]", "'-'")
        self.refused("runthere_pull", {"job_id": "0" * 12, "paths": ["-x"]}, "paths[0]")
        self.refused("runthere_pull", {"job_id": "0" * 12, "changed": True, "into": "-x"}, "into")
        self.refused("runthere_cancel", {"job_ids": ["--all"]}, "job_ids[0]")

    def test_environment_names_hold_no_values(self):
        for name in ("TOKEN=abc", "-x", "A B", "", "1A"):
            self.refused("runthere_run", {"command": ["true"], "project_dir": ".",
                                          "env_names": [name]}, "env_names[0]")

    def test_wrong_types_and_ranges(self):
        run = {"project_dir": "."}
        self.refused("runthere_run", {**run, "command": "make test"}, "must be a list")
        self.refused("runthere_run", {**run, "command": []}, "at least 1")
        self.refused("runthere_run", {**run, "command": [3]}, "command[0]")
        self.refused("runthere_run", {**run, "command": ["a\x00b"]}, "null character")
        self.refused("runthere_run", {**run, "command": ["true"], "max_wait": 0}, "max_wait")
        self.refused("runthere_run", {**run, "command": ["true"], "max_wait": True}, "max_wait")
        self.refused("runthere_run", {**run, "command": ["true"], "timeout": 1.5}, "timeout")
        self.refused("runthere_run", {**run, "command": ["true"], "detach": "yes"}, "true or false")
        self.refused("runthere_run", {"command": ["true"]}, "`project_dir` is required")
        self.refused("runthere_run", {"command": [" "], "project_dir": "."}, "must not be empty")
        self.refused("runthere_logs", {"job_id": "0" * 12, "tail": 10 ** 6}, "tail")
        self.refused("runthere_jobs", {"states": ["bogus"]}, "one of")
        self.refused("runthere_check", [], "object")

    def test_a_folder_that_is_not_there(self):
        self.refused("runthere_run", {"command": ["true"], "project_dir": "/no/such/folder"},
                     "not a folder")

    def test_cancel_needs_ids_or_all(self):
        self.refused("runthere_cancel", {}, "job_ids")
        self.refused("runthere_cancel", {"all": True, "job_ids": ["0" * 12]}, "not both")

    def test_pull_needs_something_to_pull(self):
        self.refused("runthere_pull", {"job_id": "0" * 12}, "paths")
        self.refused("runthere_pull", {"job_id": "0" * 12, "paths": ["a"], "changed": True},
                     "not both")

    def test_read_only_names_the_missing_input(self):
        self.server = mcp.Server(mcp.Settings(read_only=True))
        self.refused("runthere_wait", {"job_id": "0" * 12, "outputs": ["a"]}, "read-only")


class CommandLines(unittest.TestCase):
    """How the input becomes a command line, without running one."""

    def test_the_command_goes_after_a_separator_and_values_are_attached(self):
        argv, folder, limit = mcp.build_run(
            {"command": ["pytest", "--json", "-x"], "outputs": ["dist/"], "max_wait": 20,
             "env_names": ["HF_TOKEN"], "timeout": 99, "detach": True, "worker": "box"},
            mcp.Settings())
        self.assertEqual(argv[:2], ["run", "--json"])
        self.assertIn("--host=box", argv)
        self.assertIn("--max-wait=20", argv)
        self.assertIn("--output=dist/", argv)
        self.assertIn("--env=HF_TOKEN", argv)
        self.assertEqual(argv[argv.index("--") + 1:], ["pytest", "--json", "-x"])
        self.assertNotIn("--json", argv[2:argv.index("--")])
        self.assertEqual(limit, 50)

    def test_a_pinned_worker_overrides_the_input(self):
        argv = mcp.build_check({"worker": "other"}, mcp.Settings(worker="box"))[0]
        self.assertIn("--host=box", argv)
        self.assertNotIn("--host=other", argv)


class Process(unittest.TestCase):
    """The real server on pipes."""

    def serve(self, lines, *options):
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-m", "runthere", "mcp", *options], input=lines, capture_output=True,
                env=environment(Path(home), HOME=home), timeout=60)
        return result

    def test_standard_output_holds_only_replies_and_the_end_is_clean(self):
        lines = b"\n".join([
            json.dumps(request(1, "initialize", {"protocolVersion": "2024-11-05"})).encode(),
            b'{"jsonrpc": "2.0", "method": "notifications/initialized"}',
            b"{broken",
            b"",
            json.dumps(request(2, "tools/list")).encode(),
            json.dumps(request("a", "tools/call", {"name": "runthere_workers"})).encode(),
            json.dumps(request(3, "nothing")).encode(),
        ]) + b"\n"
        result = self.serve(lines)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.decode().splitlines()]
        # A tool's reply comes when it is ready; the rest are answered in order.
        self.assertEqual([reply["id"] for reply in replies if reply["id"] != "a"], [1, None, 2, 3])
        by_id = {reply["id"]: reply for reply in replies}
        self.assertEqual(len(by_id), 5)
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(by_id[None]["error"]["code"], -32700)
        self.assertEqual(by_id[3]["error"]["code"], -32601)
        workers = by_id["a"]["result"]
        self.assertFalse(workers["isError"])
        self.assertNotIn("structuredContent", workers)  # not part of 2024-11-05
        self.assertEqual(json.loads(workers["content"][0]["text"])["data"]["hosts"], [])
        self.assertIn(b"ready", result.stderr)

    def test_the_end_of_input_ends_the_server(self):
        self.assertEqual(self.serve(b"").returncode, 0)

    def test_a_worker_name_is_not_an_option(self):
        result = self.serve(b"", "--worker=-x")
        self.assertEqual(result.returncode, 125)
        self.assertIn(b"does not start with", result.stderr)

    def test_the_stream_survives_a_closed_pipe_on_output(self):
        class Closed(io.BytesIO):
            def write(self, data):
                raise BrokenPipeError

        self.assertEqual(mcp.serve(stdin=io.BytesIO(json.dumps(request(1, "ping")).encode() + b"\n"),
                                   stdout=Closed()), 0)

    def test_a_command_that_runs_too_long_is_stopped_and_said_so(self):
        slow = mock.Mock(return_value=(["hosts", "--json"], None, 0.01))
        with mock.patch.object(mcp.TOOLS["runthere_workers"], "build", slow):
            result = mcp.Server().handle(request(1, "tools/call", {"name": "runthere_workers"}))["result"]
        self.assertTrue(result["isError"])
        self.assertIn("keeps running", result["content"][0]["text"])


class ToolCase(ResultCommandCase):
    """The tools against a real worker, called as a client would."""

    settings_options: dict = {}

    def setUp(self):
        super().setUp()
        self.settings = mcp.Settings(
            environ=environment(self.root / "home", HOME=str(self.user_home),
                                MCP_TEST_VARIABLE="secret-value"), **self.settings_options)
        self.server = mcp.Server(self.settings)
        self.counter = 0

    def call(self, name, **arguments) -> dict:
        self.counter += 1
        reply = self.server.handle(request(self.counter, "tools/call",
                                           {"name": name, "arguments": arguments}))
        self.assertIn("result", reply, reply)
        return reply["result"]

    def reply(self, result: dict) -> dict:
        """The CLI's own JSON from a tool result."""
        document = json.loads(result["content"][0]["text"])
        self.assertEqual(document, result["structuredContent"])
        return document

    def project_dir(self) -> str:
        return str(self.project)


class Tools(ToolCase):
    def test_workers_and_check(self):
        listed = self.reply(self.call("runthere_workers"))
        self.assertEqual([host["name"] for host in listed["data"]["hosts"]], ["box"])
        result = self.call("runthere_check")
        self.assertFalse(result["isError"], result)
        checked = self.reply(result)
        self.assertEqual((checked["command"], checked["ok"]), ("check", True))
        self.assertEqual(checked["mcp"], {"outcome": "succeeded"})

    def test_run_brings_back_a_file_and_matches_the_command_line(self):
        result = self.call("runthere_run", command=["sh", "-c", "echo made here > out.txt; echo seen"],
                           project_dir=self.project_dir(), outputs=["out.txt"])
        self.assertFalse(result["isError"], result)
        reply = self.reply(result)
        self.assertEqual((reply["state"], reply["exit_code"]), ("succeeded", 0))
        self.assertIn("seen", reply["output_tail"])
        self.assertEqual(reply["downloaded"], ["out.txt"])
        self.assertEqual((self.project / "out.txt").read_text(), "made here\n")
        # The same job on the command line gives the same kind of answer, and nothing new to fetch.
        again = self.cli("run", "--json", "--output=out.txt", "--", "sh", "-c",
                         "echo made here > out.txt; echo seen")
        cli_reply = json.loads(again.stdout)
        self.assertEqual({key: reply[key] for key in ("ok", "state", "exit_code")},
                         {key: cli_reply[key] for key in ("ok", "state", "exit_code")})
        self.assertEqual(set(reply) - set(cli_reply), {"mcp"})

    def test_python_files_of_the_project_are_not_run_here(self):
        trace = self.root / "ran here"
        line = f"open({str(trace)!r}, 'a').write(__name__ + chr(10))\n"
        for name in ("secrets.py", "json.py", "runthere.py", "sitecustomize.py"):
            (self.project / name).write_text(line)
        result = self.call("runthere_run", command=["echo", "hi"], project_dir=self.project_dir())
        self.assertFalse(trace.exists(), trace.exists() and trace.read_text())
        self.assertFalse(result["isError"], result)

    def test_a_job_that_fails_is_an_error_with_its_own_exit_code(self):
        result = self.call("runthere_run", command=["sh", "-c", "echo broken >&2; exit 3"],
                           project_dir=self.project_dir())
        reply = self.reply(result)
        self.assertTrue(result["isError"])
        self.assertEqual((reply["state"], reply["exit_code"]), ("failed", 3))
        self.assertEqual(reply["mcp"]["outcome"], "job_failed")
        self.assertIn("broken", reply["output_tail"])

    def test_a_runthere_error_carries_the_clis_message(self):
        server = mcp.Server(mcp.Settings(environ=self.settings.environ, worker="nobody"))
        self.counter += 1
        result = server.handle(request(1, "tools/call", {"name": "runthere_check"}))["result"]
        reply = self.reply(result)
        self.assertTrue(result["isError"])
        self.assertEqual(reply["mcp"]["outcome"], "error")
        self.assertIn("nobody", reply["error"]["message"])

    def test_detach_then_wait(self):
        result = self.call("runthere_run", command=["sh", "-c", "sleep 1; echo late > late.txt"],
                           project_dir=self.project_dir(), detach=True)
        started = self.reply(result)
        self.assertFalse(result["isError"], result)
        job_id = started["job"]["id"]
        self.assertFalse((self.project / "late.txt").exists())
        done = self.call("runthere_wait", job_id=job_id, max_wait=30, outputs=["late.txt"],
                         project_dir=self.project_dir())
        reply = self.reply(done)
        self.assertFalse(done["isError"], done)
        self.assertEqual((reply["state"], reply["downloaded"]), ("succeeded", ["late.txt"]))
        self.assertEqual((self.project / "late.txt").read_text(), "late\n")
        listed = self.reply(self.call("runthere_jobs", states=["succeeded"]))
        self.assertIn(job_id, [job["id"] for job in listed["data"]["jobs"]])
        shown = self.reply(self.call("runthere_jobs", job_id=job_id))
        self.assertEqual(shown["job"]["id"], job_id)

    def test_max_wait_gives_75_and_a_call_that_goes_on(self):
        result = self.call("runthere_run", command=["sh", "-c", "sleep 4; echo end > end.txt"],
                           project_dir=self.project_dir(), outputs=["end.txt"], max_wait=1)
        reply = self.reply(result)
        self.assertFalse(result["isError"], result)  # not a failure
        self.assertEqual(reply["exit_code"], 75)
        info = reply["mcp"]
        self.assertEqual(info["outcome"], "still_running")
        follow = info["next_tool"]
        self.assertEqual(follow["name"], "runthere_wait")
        self.assertEqual(follow["arguments"]["job_id"], reply["job"]["id"])
        self.assertEqual(follow["arguments"]["outputs"], ["end.txt"])
        self.assertIn("not be submitted again", info["note"])
        for _ in range(20):
            reply = self.reply(self.call(follow["name"], **{**follow["arguments"], "max_wait": 30}))
            if reply["exit_code"] != 75:
                break
        self.assertEqual((reply["state"], reply["downloaded"]), ("succeeded", ["end.txt"]))
        self.assertEqual((self.project / "end.txt").read_text(), "end\n")

    def test_a_job_still_running_after_max_wait_can_be_cancelled(self):
        result = self.call("runthere_run", command=["sleep", "30"], max_wait=1,
                           project_dir=self.project_dir())
        job_id = self.reply(result)["job"]["id"]
        self.call("runthere_cancel", job_ids=[job_id])

    def test_logs_cancel_and_pull(self):
        started = self.reply(self.call("runthere_run", detach=True, project_dir=self.project_dir(),
                                       command=["sh", "-c", "echo one; echo two; sleep 30"]))
        job_id = started["job"]["id"]
        logs = self.reply(self.call("runthere_logs", job_id=job_id, tail=1))
        self.assertEqual(logs["command"], "logs")
        cancelled = self.call("runthere_cancel", job_ids=[job_id])
        self.assertFalse(cancelled["isError"], cancelled)
        self.assertEqual(self.reply(self.call("runthere_jobs", job_id=job_id))["state"], "cancelled")
        made = self.reply(self.call("runthere_run", project_dir=self.project_dir(),
                                    command=["sh", "-c", "echo data > got.txt"]))
        pulled = self.call("runthere_pull", job_id=made["job"]["id"], paths=["got.txt"],
                           project_dir=self.project_dir())
        self.assertFalse(pulled["isError"], pulled)
        self.assertEqual((self.project / "got.txt").read_text(), "data\n")

    def test_cancel_all(self):
        self.call("runthere_run", detach=True, command=["sleep", "30"], project_dir=self.project_dir())
        cancelled = self.reply(self.call("runthere_cancel", all=True))
        self.assertEqual(len(cancelled["data"]["cancelled"]), 1)

    def test_an_environment_variable_is_passed_by_name(self):
        result = self.call("runthere_run", project_dir=self.project_dir(),
                           env_names=["MCP_TEST_VARIABLE"],
                           command=["sh", "-c", 'echo "$MCP_TEST_VARIABLE" > v.txt'],
                           outputs=["v.txt"])
        self.assertFalse(result["isError"], result)
        self.assertEqual((self.project / "v.txt").read_text(), "secret-value\n")
        self.assertNotIn("secret-value", result["content"][0]["text"])

    def test_a_long_output_is_shortened_with_a_note(self):
        with mock.patch.object(mcp, "OUTPUT_CAP", 1800):
            result = self.call("runthere_run", project_dir=self.project_dir(),
                               command=["sh", "-c", "yes 0123456789abcdef | head -n 80"])
        text = result["content"][0]["text"]
        self.assertLess(len(text), 1900)
        self.assertIn("shortened", json.loads(text)["mcp"]["truncated"])


class WhileACallRuns(ToolCase):
    """The real server, as an agent's client sees it during a job that takes long."""

    def setUp(self):
        super().setUp()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "runthere", "mcp"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.settings.environ)
        self.addCleanup(self.process.stdout.close)
        self.addCleanup(self.process.stdin.close)
        self.addCleanup(self.process.wait)
        self.addCleanup(self.process.kill)
        self.replies: queue.Queue = queue.Queue()
        threading.Thread(target=self.read, daemon=True).start()
        self.send(request(1, "initialize", {"protocolVersion": "2025-06-18"}))
        self.assertEqual(self.next_reply()["id"], 1)

    def read(self):
        for line in self.process.stdout:
            self.replies.put(json.loads(line))

    def send(self, message: dict):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def next_reply(self) -> dict:
        return self.replies.get(timeout=20)

    def start_job(self, seconds: int, ident=7) -> str:
        """A runthere_run call that waits for its job; the job's ID once it runs."""
        self.send(request(ident, "tools/call", {"name": "runthere_run", "arguments": {
            "command": ["sleep", str(seconds)], "project_dir": self.project_dir()}}))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            for job in json.loads(self.ok("jobs", "--json"))["data"]["jobs"]:
                if job["state"] == "running":
                    return job["id"]
            time.sleep(0.1)
        self.fail("the job did not start")

    def test_other_requests_are_answered(self):
        job_id = self.start_job(40)
        self.send(request(8, "ping"))
        self.assertEqual(self.next_reply(), {"jsonrpc": "2.0", "id": 8, "result": {}})
        # So the agent can read the job's output, or stop it, and then gets the first reply.
        self.send(request(9, "tools/call", {"name": "runthere_cancel",
                                            "arguments": {"job_ids": [job_id]}}))
        both = {reply["id"]: reply for reply in (self.next_reply(), self.next_reply())}
        self.assertEqual(set(both), {7, 9})
        self.assertFalse(both[9]["result"]["isError"], both[9])
        self.assertEqual(both[7]["result"]["structuredContent"]["state"], "cancelled")

    def test_a_cancelled_call_ends_without_a_reply_and_the_job_goes_on(self):
        job_id = self.start_job(40)
        for ident in (99, [7], None):  # not a call that runs
            self.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                       "params": {"requestId": ident}})
        self.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                   "params": {"requestId": 7, "reason": "the user stopped it"}})
        self.send(request(8, "ping"))
        self.assertEqual(self.next_reply()["id"], 8)
        self.assertEqual(self.ok("jobs", job_id).split("\n")[0], f"job {job_id}: running")
        self.ok("cancel", job_id)  # a call that still waited would answer now
        with self.assertRaises(queue.Empty):
            self.replies.get(timeout=2)

    def test_the_server_ends_soon_after_its_client(self):
        job_id = self.start_job(40)
        began = time.monotonic()
        self.process.stdin.close()
        self.assertEqual(self.process.wait(timeout=35), 0)
        self.assertLess(time.monotonic() - began, mcp.LAST_CALLS + 8)
        self.assertEqual(self.ok("jobs", job_id).split("\n")[0], f"job {job_id}: running")


class ReadOnlyTools(ToolCase):
    settings_options = {"read_only": True}

    def test_look_but_do_not_touch(self):
        self.assertFalse(self.call("runthere_check")["isError"])
        self.assertFalse(self.call("runthere_jobs")["isError"])
        reply = self.server.handle(request(9, "tools/call", {
            "name": "runthere_run", "arguments": {"command": ["true"],
                                                  "project_dir": self.project_dir()}}))
        self.assertEqual(reply["error"]["code"], -32602)
        # A job started on the command line can still be waited for, with no download.
        _, job_id = self.run_job("echo hi")
        waited = self.reply(self.call("runthere_wait", job_id=job_id, max_wait=10))
        self.assertEqual(waited["state"], "succeeded")
        self.assertIn("hi", waited["output_tail"])


class PinnedTools(ToolCase):
    settings_options = {"worker": "box"}

    def test_the_pinned_worker_is_used_and_listed_alone(self):
        self.login("second", self.server_of_second())
        listed = self.reply(self.call("runthere_workers"))
        self.assertEqual([host["name"] for host in listed["data"]["hosts"]], ["box"])
        result = self.call("runthere_run", command=["true"], project_dir=self.project_dir())
        self.assertFalse(result["isError"], result)
        self.assertEqual(self.reply(result)["state"], "succeeded")
        refused = self.call("runthere_check", worker="second")
        self.assertTrue(refused["isError"])

    def server_of_second(self):
        (self.root / "server2").mkdir()
        second = WorkerServer(("127.0.0.1", 0), self.root / "server2", max_upload_mb=8)
        threading.Thread(target=second.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(second.server_close)
        self.addCleanup(second.shutdown)
        return second


if __name__ == "__main__":
    unittest.main()
