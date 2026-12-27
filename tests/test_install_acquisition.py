"""The default installation reaches the engine source across a real network.

Every scenario here runs the real ``install.sh`` and points it at an engine
source served by an HTTP server started inside the test on the loopback
interface. Nothing about the acquisition is substituted: the run asks that
source which release it publishes, fetches the source archive of that release
over the open connection, unpacks it, and locates the engine installer inside
the unpacked tree. The served source answers the release it publishes and that
release's archive only, so a run that reached for a default-branch tree instead
of the release would fetch nothing. The installer the run finds is the
deterministic stand-in for the engine's own installer, which mirrors the
interface the engine publishes with its source: ``--resolve`` prints the version
the source provides without installing anything, a plain run installs it, and the
engine it writes answers ``forgel version --json``.

The served archive carries a top-level directory whose name no run chooses, so a
run that assumed that name would fail here. Faults are injected through what the
server answers: an error response breaks the fetch, a body that is not a gzip
tar breaks the unpack, and a tree without the installer breaks the lookup. Each
faulted run must end with the failure this installation specifies instead of
passing.
"""

from __future__ import annotations

import io
import json
import shlex
import socket
import tarfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.test_install import (
    INSTALL_SH,
    STUB_ENGINE_INSTALL,
    InstallerCase,
    _declared_minimum,
    _run,
)

# The release the served engine source publishes. The run learns it from the
# source itself, then reads the source archive of exactly that release; the
# server answers those two addresses and nothing else.
RELEASE_TAG = "v0.4.0"
RELEASE_PATH = "/releases/latest"
RELEASE_TAG_PATH = "/releases/tag/%s" % RELEASE_TAG
ARCHIVE_PATH = "/archive/refs/tags/%s.tar.gz" % RELEASE_TAG

# The top-level directory the served archive carries. It is deliberately a name
# no run could expect: the installer lives below it, not at a fixed place.
SERVED_TOP = "acquired-engine-tree-8f2c1d"

# Proxy settings would route the loopback connection elsewhere, so a scenario
# never inherits them.
PROXY_NAMES = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
)

# What the served source says when a scenario takes its release away: nothing,
# or an answer that names no release at all.
NO_RELEASE = "none"
MISSING_RELEASE = "missing"


def _serve(payload: bytes, status: int = 200, release: str = "redirect"):
    """Serve ``payload`` on the loopback interface; ``status`` forces an error."""

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the HTTP method name
            requests.append(self.path)
            if status != 200:
                self.send_error(status)
                return
            if self.path == RELEASE_PATH:
                if release == MISSING_RELEASE:
                    self.send_error(404)
                    return
                if release == NO_RELEASE:
                    body = b"<html><body>this source publishes no release</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(302)
                self.send_header("Location", RELEASE_TAG_PATH)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == RELEASE_TAG_PATH:
                body = b"<html><body>the release this source publishes</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path != ARCHIVE_PATH:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d" % httpd.server_address[1], requests


def _closed_port() -> int:
    """A loopback port with nothing listening on it."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _published_installer(inputs_log: Path) -> str:
    """The installer the served source publishes.

    It records the inputs the run hands it and then delegates to the stand-in
    for the engine's own installer, so a scenario can see both what the run
    passed and how the run reacted to the installer's answer.
    """
    lines = [
        "#!/bin/sh",
        "# The engine installer this source publishes: it records the inputs the",
        "# run hands it, then delegates to the installer stand-in.",
        "{",
        "    printf 'CALL\\n'",
        "    printf 'installer=%s\\n' \"$0\"",
        "    printf 'source=%s\\n' \"${FORGEL_SOURCE-}\"",
        "    printf 'ref=%s\\n' \"${FORGEL_REF-}\"",
        "    printf 'args=%s\\n' \"$*\"",
        "} >>" + shlex.quote(str(inputs_log)),
        'exec sh ' + shlex.quote(str(STUB_ENGINE_INSTALL)) + ' "$@"',
    ]
    return "\n".join(lines) + "\n"


def _archive(top: str, installer, decoys=()) -> bytes:
    """A gzipped source archive whose tree is ``top``, with or without the installer."""
    buffer = io.BytesIO()
    seen = set()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:

        def add_directory(name: str) -> None:
            if not name or name in seen:
                return
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            info.mtime = 1700000000
            bundle.addfile(info)
            seen.add(name)

        def add_file(name: str, text: str, mode: int) -> None:
            parent = name.rsplit("/", 1)[0] if "/" in name else ""
            parts = parent.split("/")
            for index in range(1, len(parts) + 1):
                add_directory("/".join(parts[:index]))
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.mtime = 1700000000
            bundle.addfile(info, io.BytesIO(data))

        add_directory(top)
        add_file(top + "/README.md", "# the engine this source publishes\n", 0o644)
        if installer is not None:
            add_file(top + "/install.sh", installer, 0o755)
        for name, text in decoys:
            add_file(top + "/" + name, text, 0o755)
    return buffer.getvalue()


def _recorded_calls(path: Path):
    """Every call the served installer recorded, one dictionary per call."""
    if not path.exists():
        return []
    calls = []
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line == "CALL":
            if current is not None:
                calls.append(current)
            current = {}
            continue
        if current is None:
            continue
        key, _, value = line.partition("=")
        current[key] = value
    if current is not None:
        calls.append(current)
    return calls


class AcquisitionCase(InstallerCase):
    """A default run whose engine source is served from this test."""

    def setUp(self) -> None:
        super().setUp()
        self.inputs_log = Path(self.tmp) / "installer-inputs.log"
        self.engine_path = Path(self.env["FORGEL_ENGINE"])
        self.requests = []
        self.env["FORGEL_STUB_ENGINE_AVAILABLE"] = _declared_minimum()
        for name in PROXY_NAMES:
            self.env.pop(name, None)

    def publish(self, payload: bytes, status: int = 200, release: str = "redirect") -> str:
        """Serve ``payload`` and point the run at that source."""
        httpd, url, requests = _serve(payload, status, release)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.env["FORGEL_ENGINE_SOURCE"] = url
        self.requests = requests
        return url

    def publish_tree(
        self, top: str = SERVED_TOP, installer=True, decoys=(), release="redirect"
    ) -> str:
        """Serve a source tree, with the published installer when asked for it."""
        if installer is True:
            installer = _published_installer(self.inputs_log)
        elif installer is False:
            installer = None
        return self.publish(_archive(top, installer, decoys), release=release)

    def calls(self):
        """Every call the obtained installer received."""
        return _recorded_calls(self.inputs_log)

    def install_calls(self):
        """The recorded calls that asked for the engine to be installed."""
        return [call for call in self.calls() if call.get("args", "") == ""]

    def engine_version(self) -> str:
        """The version the engine in place reports, or ``""`` when absent."""
        if not self.engine_path.exists():
            return ""
        result = _run(
            [str(self.engine_path), "version", "--json"], self.base, self.env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["version"]

    def preinstall(self, version: str) -> None:
        """Place an engine at ``version``, as an earlier installation would."""
        self.engine_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(self.env)
        env["FORGEL_REF"] = version
        env["FORGEL_STUB_ENGINE_AVAILABLE"] = version
        env.pop("FORGEL_STUB_ENGINE_INSTALL_EXIT", None)
        result = _run(["sh", str(STUB_ENGINE_INSTALL)], self.base, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        if self.inputs_log.exists():
            self.inputs_log.unlink()

    def output(self, result) -> str:
        """One run's whole output, wherever a line was written."""
        return result.stdout + result.stderr

    def assert_engine_absent(self) -> None:
        self.assertFalse(
            self.engine_path.exists(), "an engine was installed: %s" % self.engine_path
        )

    def assert_engine_failure(self, result) -> None:
        """The failure this installation specifies when no engine can be obtained."""
        self.assertNotEqual(result.returncode, 0, self.output(result))
        self.assertIn("cannot determine the engine version", result.stderr)
        self.assertIn(
            "required minimum engine version: %s" % _declared_minimum(),
            result.stderr,
        )
        self.assertIn("what you can do:", result.stderr)
        self.assert_engine_absent()


class ServedSourceTest(AcquisitionCase):
    """The default run fetches, unpacks and locates the installer for real."""

    def test_unexpected_top_level_directory_yields_a_working_pair(self) -> None:
        self.publish_tree(top=SERVED_TOP)
        # The working directory has no relation to the unpacked tree.
        result = _run(["sh", str(INSTALL_SH)], self.home, self.env)
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assert_installed()
        self.assertEqual(self.engine_version(), _declared_minimum())
        self.assertIn(
            "Engine: forgel %s installed" % _declared_minimum(), result.stdout
        )
        calls = self.calls()
        self.assertEqual([call["args"] for call in calls], ["--resolve", ""])
        self.assertEqual(Path(calls[0]["installer"]).parent.name, SERVED_TOP)

    def test_client_uses_the_engine_the_run_placed(self) -> None:
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assert_installed()

        # No further installation and no second documented line: the client runs
        # the engine this run placed and the engine answers for itself.
        asked = _run([str(self.launcher), "status", "--json"], self.base, self.env)
        self.assertNotEqual(asked.returncode, 127, asked.stderr)
        self.assertNotIn("could not be started", asked.stderr)
        self.assertNotIn("requires engine version", asked.stderr)
        # The installed client confirmed the engine this run placed; its client
        # operation then reaches the daemon channel, which is not configured in
        # this isolated installer environment.
        self.assertIn("the Forgel daemon is unavailable", asked.stderr)

    def test_installer_receives_the_engine_published_inputs(self) -> None:
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        calls = self.calls()
        # The engine's own published interface is ``--resolve`` and a plain run;
        # any other argument would be an option of the run's own.
        self.assertEqual([call["args"] for call in calls], ["--resolve", ""])
        for call in calls:
            source = call["source"]
            self.assertTrue(source, "the run passed no configured source")
            self.assertEqual(Path(source).name, SERVED_TOP)
            self.assertNotIn("/archive/", source)
        self.assertEqual(calls[0]["ref"], "latest")
        self.assertEqual(calls[1]["ref"], _declared_minimum())
        self.assertEqual(Path(calls[1]["installer"]).name, "install.sh")

    def test_the_offered_version_is_the_installed_and_reported_one(self) -> None:
        self.env["FORGEL_STUB_ENGINE_AVAILABLE"] = "0.4.0"
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assertEqual(self.engine_version(), "0.4.0")
        self.assertIn("Engine: forgel 0.4.0 installed", result.stdout)
        self.assertEqual(self.calls()[-1]["ref"], "0.4.0")

    def test_the_engine_comes_from_the_release_the_source_publishes(self) -> None:
        """The run reads the release source, never the default-branch archive."""
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assertIn(RELEASE_PATH, self.requests)
        self.assertEqual(
            [path for path in self.requests if path.startswith("/archive/")],
            [ARCHIVE_PATH],
        )
        self.assertEqual(
            Path(self.calls()[0]["installer"]).parent.name, SERVED_TOP
        )


class ServedSourceWithoutReleaseTest(AcquisitionCase):
    """A source that names no release supplies no engine."""

    def test_a_source_that_names_no_release_fails_the_run(self) -> None:
        self.publish_tree(release=NO_RELEASE)
        result = self.install()
        self.assert_engine_failure(result)
        self.assertIn("names no published release", result.stderr)
        self.assertNotIn(ARCHIVE_PATH, self.requests)
        self.assertEqual(self.calls(), [])

    def test_a_release_the_source_does_not_serve_fails_the_run(self) -> None:
        self.publish_tree(release=MISSING_RELEASE)
        result = self.install()
        self.assert_engine_failure(result)
        self.assertIn("names no published release", result.stderr)
        self.assertIn(RELEASE_PATH, self.requests)
        self.assertNotIn(ARCHIVE_PATH, self.requests)
        self.assertEqual(self.calls(), [])


class ServedSourceWithoutInstallerTest(AcquisitionCase):
    """A published tree without the engine installer supplies none."""

    def test_a_tree_without_an_installer_fails_the_run(self) -> None:
        self.publish_tree(installer=False)
        result = self.install()
        self.assert_engine_failure(result)

    def test_a_fault_in_locating_the_installer_fails_the_run(self) -> None:
        # Executable-looking files sit where a sloppy lookup could stop.
        self.publish_tree(
            installer=False,
            decoys=(
                ("setup.sh", "#!/bin/sh\nexit 0\n"),
                ("bin/tool.sh", "#!/bin/sh\nexit 0\n"),
            ),
        )
        result = self.install()
        self.assert_engine_failure(result)


class UnreachableSourceTest(AcquisitionCase):
    """A source that cannot be read installs nothing."""

    def test_a_source_that_cannot_be_reached_fails_the_run(self) -> None:
        self.env["FORGEL_ENGINE_SOURCE"] = "http://127.0.0.1:%d" % _closed_port()
        result = self.install()
        self.assert_engine_failure(result)

    def test_a_fault_in_fetching_the_source_fails_the_run(self) -> None:
        self.publish(b"", status=500)
        result = self.install()
        self.assert_engine_failure(result)

    def test_a_fault_in_unpacking_the_source_fails_the_run(self) -> None:
        self.publish(b"this is not a gzip tar\n")
        result = self.install()
        self.assert_engine_failure(result)


class ExistingEngineTest(AcquisitionCase):
    """The decision and the report follow the installer's answers."""

    def test_an_equal_engine_is_kept(self) -> None:
        self.env["FORGEL_STUB_ENGINE_AVAILABLE"] = "0.3.0"
        self.preinstall("0.3.0")
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assertEqual(self.engine_version(), "0.3.0")
        self.assertIn("Engine: forgel 0.3.0 kept", result.stdout)
        self.assertEqual(self.install_calls(), [])

    def test_a_newer_engine_is_kept(self) -> None:
        self.env["FORGEL_STUB_ENGINE_AVAILABLE"] = "0.2.0"
        self.preinstall("0.9.9")
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assertEqual(self.engine_version(), "0.9.9")
        self.assertIn("Engine: forgel 0.9.9 kept", result.stdout)
        self.assertEqual(self.install_calls(), [])

    def test_an_older_engine_is_replaced_by_the_offered_one(self) -> None:
        self.env["FORGEL_STUB_ENGINE_AVAILABLE"] = "0.2.0"
        self.preinstall("0.1.0")
        self.publish_tree()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.output(result))
        self.assertEqual(self.engine_version(), "0.2.0")
        self.assertIn("Engine: forgel 0.2.0 replaced 0.1.0", result.stdout)
        self.assertEqual(len(self.install_calls()), 1)


class InstallerAnswerTest(AcquisitionCase):
    """The run's decision and report follow the installer's own answers."""

    def test_an_installer_that_cannot_report_a_version_fails_the_run(self) -> None:
        self.env["FORGEL_STUB_ENGINE_AVAILABLE_EXIT"] = "1"
        self.publish_tree()
        result = self.install()
        self.assert_engine_failure(result)
        self.assertEqual(self.install_calls(), [])

    def test_an_installer_that_cannot_install_fails_the_run(self) -> None:
        self.env["FORGEL_STUB_ENGINE_INSTALL_EXIT"] = "1"
        self.publish_tree()
        result = self.install()
        self.assertNotEqual(result.returncode, 0, self.output(result))
        self.assertIn(
            "installing Forgel engine %s" % _declared_minimum(), result.stderr
        )
        self.assertIn(
            "required minimum engine version: %s" % _declared_minimum(),
            result.stderr,
        )
        self.assertIn("what you can do:", result.stderr)
        self.assert_engine_absent()


if __name__ == "__main__":
    unittest.main()
