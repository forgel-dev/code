"""Bounded evidence: the delivered client installs as a stable copy, starts a
session against a compatible engine, and refuses every other engine with an
actionable message.

Every scenario runs the real ``install.sh`` into a temporary HOME and then runs
the installed launcher from a directory unrelated to the source tree. The
engine is a deterministic child process that answers the version report in the
one form the recorded engine contract permits (``docs/engine-contract.md``):
that is the only side of the contract this repository can guarantee.

Work-package evidence:

* installed copy — ``InstalledCopyTest``
* the version an installed copy reports is its source's — ``VersionIdentityTest``
* a released client source with no checkout — ``ReleasedSourceTest``
* compatible engine — ``CompatibleEngineTest``
* an engine that meets the floor but cannot serve a request — ``CapabilityNoticeTest``
* missing, too-old and unconfirmable engines — ``RefusalTest``
* one declared minimum — ``OneDeclaredMinimumTest``
* the combined installation's four outcomes and the client-only restriction —
  ``tests/test_install_engine.py``, which already runs them against the same
  installer and is not duplicated here.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from forgel_code import interactive
from forgel_code.compat import numeric_version
from forgel_code.engine import Engine
from forgel_code.session import Session

from tests.test_install import (
    IGNORED,
    INSTALL_SH,
    ROOT,
    _declared_minimum,
    _installed_site,
    _installed_version,
    _marker_count,
    _run,
    _source_version,
)
from tests.fake_daemon import start_daemon  # noqa: E402
from tests.test_install_engine import EngineCase

# Settings that would route an installation's network calls away from the
# loopback server a scenario starts.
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


def _report(version: str) -> str:
    """The version report in the only form the recorded engine contract permits."""
    return (
        json.dumps(
            {
                "ok": True,
                "kind": "version",
                "text": version,
                "error": "",
                "version": version,
            }
        )
        + "\n"
    )


def _write_engine(binary: Path, answer: str) -> Path:
    """An engine that answers ``version`` with ``answer`` and serves other commands.

    It records every argv it receives, so a scenario sees whether the requested
    session work reached the engine or the confirmation stopped it.
    """
    script = binary.with_name("engine.py")
    script.write_text(
        "import json\n"
        "import os\n"
        "import sys\n"
        "\n"
        "ANSWER = %r\n"
        "record = os.environ.get('FORGEL_AUDIT_LOG')\n"
        "if record:\n"
        "    with open(record, 'a', encoding='utf-8') as handle:\n"
        "        handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:2] == ['version']:\n"
        "    sys.stdout.write(ANSWER)\n"
        "    sys.stdout.flush()\n"
        "    raise SystemExit(0)\n"
        "print(json.dumps({'ok': True, 'engine': {'name': 'audit-engine'},"
        " 'command': sys.argv[1] if sys.argv[1:] else ''}))\n" % answer,
        encoding="utf-8",
    )
    binary.write_text(
        "#!/bin/sh\nexec %s %s \"$@\"\n"
        % (shlex.quote(sys.executable), shlex.quote(str(script))),
        encoding="utf-8",
    )
    binary.chmod(0o755)
    return binary


def _fingerprint(directory: Path) -> dict:
    """Every entry under ``directory`` with its mode and content digest."""
    found = {}
    for path in sorted(directory.rglob("*")):
        relative = str(path.relative_to(directory))
        if path.is_dir():
            found[relative] = "directory"
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        found[relative] = "%o:%s" % (path.stat().st_mode, digest)
    return found


def _declared() -> tuple:
    """The declared minimum as an ordered version."""
    ordered = numeric_version(_declared_minimum())
    if ordered is None:
        raise AssertionError("the declared minimum is not a version")
    return ordered


def _above_minimum() -> str:
    """A version strictly above the declared minimum."""
    return ".".join(str(part) for part in _declared() + (1,))


def _below_minimum() -> str:
    """A version strictly below the declared minimum."""
    parts = list(_declared())
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] > 0:
            parts[index] -= 1
            return ".".join(str(part) for part in parts[: index + 1])
    raise AssertionError("the declared minimum has no lower version")


class InstalledCase(EngineCase):
    """The real installer, then the installed launcher started elsewhere."""

    def setUp(self) -> None:
        super().setUp()
        self.elsewhere = self.base / "unrelated"
        self.elsewhere.mkdir()
        self.env["FORGEL_AUDIT_LOG"] = str(self.home / "audit-engine.log")
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env["FORGEL_HOME"] = str(self.daemon.home)

    def installed(self):
        """Run the real installer and require a supported end state."""
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))
        return result

    def installed_once(self):
        """One installation shared by the scenarios that only read it."""
        result = self.plain_install()
        self.env.setdefault("FORGEL_AUDIT_LOG", str(self.home / "audit-engine.log"))
        self.clear_engine_calls()
        return result

    def private_source(self) -> Path:
        """A writable copy of the checkout this scenario installs from."""
        directory = Path(tempfile.mkdtemp(prefix="forgel-code-audit-"))
        self.addCleanup(shutil.rmtree, directory, True)
        source = directory / "source"
        shutil.copytree(ROOT, source, ignore=IGNORED)
        self.env["FORGEL_CODE_SOURCE"] = str(source)
        return source

    def altered_source(self, minimum: str) -> None:
        """A source whose single declaration carries ``minimum``."""
        declaration = self.private_source() / "forgel_code" / "__init__.py"
        text = declaration.read_text(encoding="utf-8")
        changed, count = re.subn(
            r'^MIN_ENGINE_VERSION = "[^"]*"$',
            'MIN_ENGINE_VERSION = "%s"' % minimum,
            text,
            flags=re.MULTILINE,
        )
        self.assertEqual(count, 1, "the source declares no single minimum")
        declaration.write_text(changed, encoding="utf-8")

    def terminal_environment(self) -> dict:
        """What a new terminal gives the installed command: no engine, no setup."""
        env = dict(self.env)
        env.pop("FORGEL_ENGINE", None)
        entries = [
            entry
            for entry in (env.get("PATH") or "").split(os.pathsep)
            if entry and Path(entry) != self.bin_dir
        ]
        env["PATH"] = os.pathsep.join(entries)
        return env

    def with_engine(self, binary: Path) -> dict:
        env = self.terminal_environment()
        env["FORGEL_ENGINE"] = str(binary)
        return env

    def run_installed(self, *args, env=None):
        """Run the installed command by its path from an unrelated directory."""
        return _run(
            [self.launcher, *args],
            self.elsewhere,
            self.terminal_environment() if env is None else env,
        )

    def engine_answering(self, answer: str) -> Path:
        """Place an engine whose version answer is ``answer`` for this scenario."""
        directory = self.home / "engine-under-audit"
        directory.mkdir(exist_ok=True)
        return _write_engine(directory / "forgel", answer)

    def engine_log(self) -> Path:
        return Path(self.env["FORGEL_AUDIT_LOG"])

    def engine_calls(self):
        """Every argv the scenario engine received."""
        path = self.engine_log()
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def clear_engine_calls(self) -> None:
        path = self.engine_log()
        if path.exists():
            path.unlink()

    def engine_version_of(self, binary: Path) -> str:
        result = _run([binary, "version", "--json"], self.base, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["version"]

    def client_site(self) -> Path:
        """The site-packages directory the installed client runs from."""
        return _installed_site(self.shared_env)


class InstalledCopyTest(InstalledCase):
    """Stable copy: started by name from anywhere, version reported, no source."""

    def test_the_installed_client_states_its_version_from_an_unrelated_directory(
        self,
    ) -> None:
        self.plain_install()
        completed = self.run_installed("--version")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        version = _installed_version(self.client_site())
        self.assertEqual(version, _source_version())
        self.assertEqual(
            completed.stdout.splitlines(),
            [
                "forgel-code %s" % version,
                "minimum supported engine version: %s" % _declared_minimum(),
            ],
        )
        self.assertFalse(
            str(self.elsewhere).startswith(str(self.source)),
            "the scenario ran inside the source tree",
        )
        for path in (self.prefix, self.launcher):
            self.assertFalse(
                str(path).startswith(str(self.source) + os.sep),
                "%s is inside the source tree" % path,
            )

    def test_the_installed_client_starts_by_name_from_an_unrelated_directory(
        self,
    ) -> None:
        self.plain_install()
        expected = self.run_installed("--version")
        self.assertEqual(expected.returncode, 0, expected.stderr)

        env = self.terminal_environment()
        env["PATH"] = os.pathsep.join([str(self.bin_dir), env["PATH"]])
        by_name = _run(["forgel-code", "--version"], self.elsewhere, env)

        self.assertEqual(by_name.returncode, 0, by_name.stderr)
        self.assertEqual(by_name.stdout, expected.stdout)

    def test_the_installed_copy_ignores_later_edits_to_its_source(self) -> None:
        source = self.private_source()
        self.installed()
        before = self.run_installed("--version")
        self.assertEqual(before.returncode, 0, before.stderr)

        (source / "forgel_code" / "cli.py").write_text(
            "raise SystemExit('the source changed')\n", encoding="utf-8"
        )
        (source / "forgel_code" / "__init__.py").write_text(
            '__version__ = "9.9.9"\nMIN_ENGINE_VERSION = "9.9.9"\n',
            encoding="utf-8",
        )

        after = self.run_installed("--version")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(after.stdout, before.stdout)

    def test_installing_again_offline_leaves_one_working_copy(self) -> None:
        source = self.private_source()
        self.installed()
        version = self.run_installed("--version")
        self.assertEqual(version.returncode, 0, version.stderr)

        # No network: every index and every proxy points nowhere.
        offline = dict(self.env)
        offline["PIP_NO_INDEX"] = "1"
        for name in (
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        ):
            offline[name] = "http://127.0.0.1:9"

        second = _run(["sh", str(INSTALL_SH)], self.base, offline)
        self.assertEqual(second.returncode, 0, self.report(second))

        self.assertEqual(
            len(list(self.client_site().glob("forgel_code-*.dist-info"))),
            1,
            "the second installation left a second client",
        )
        self.assertEqual(
            [entry.name for entry in self.bin_dir.iterdir()],
            ["forgel-code"],
            "the second installation left a second launcher",
        )
        self.assertEqual(_marker_count(self.profile), 1)
        self.assertTrue(os.access(str(self.launcher), os.X_OK), "no launcher")

        again = self.run_installed("--version")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout, version.stdout)

        # The installed client no longer needs the source it came from.
        shutil.rmtree(source)
        without_source = self.run_installed("--version")
        self.assertEqual(without_source.returncode, 0, without_source.stderr)
        self.assertEqual(without_source.stdout, version.stdout)


def _declare(source: Path, version: str) -> Path:
    """Set the one declared version of a source tree to ``version``."""
    declaration = source / "forgel_code" / "__init__.py"
    text = declaration.read_text(encoding="utf-8")
    changed, count = re.subn(
        r'^__version__ = "[^"]*"$',
        '__version__ = "%s"' % version,
        text,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise AssertionError("the source declares no single version")
    declaration.write_text(changed, encoding="utf-8")
    return source


def _tarball(tree: Path, root: str) -> bytes:
    """A source archive of ``tree`` under the single top-level ``root``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(tree.rglob("*")):
            arcname = "%s/%s" % (root, path.relative_to(tree).as_posix())
            info = archive.gettarinfo(str(path), arcname=arcname)
            if path.is_dir():
                archive.addfile(info)
                continue
            with path.open("rb") as handle:
                archive.addfile(info, handle)
    return buffer.getvalue()


class _Release:
    """A repository that names one release and serves that release's archive."""

    def __init__(self, tag: str, payload: bytes) -> None:
        self.tag = tag
        self.payload = payload
        self.requests = []
        release = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the HTTP method name
                release.requests.append(self.path)
                if self.path == "/releases/latest":
                    self.send_response(302)
                    self.send_header(
                        "Location", "/releases/tag/%s" % release.tag
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/releases/tag/%s" % release.tag:
                    body = b"<html><body>the release</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/archive/refs/tags/%s.tar.gz" % release.tag:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/gzip")
                    self.send_header(
                        "Content-Length", str(len(release.payload))
                    )
                    self.end_headers()
                    self.wfile.write(release.payload)
                    return
                self.send_error(404)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()

    @property
    def repository(self) -> str:
        host, port = self.server.server_address
        return "http://%s:%d" % (host, port)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class VersionIdentityTest(InstalledCase):
    """The installed copy reports exactly the version of the source it came from."""

    def source_declaring(self, version: str) -> Path:
        """A private source that declares ``version``."""
        source = _declare(self.private_source(), version)
        self.env["FORGEL_CODE_SOURCE"] = str(source)
        return source

    def reported(self) -> str:
        completed = self.run_installed("--version")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def assert_reported(self, expected: str, output: str) -> None:
        self.assertEqual(
            output.splitlines(),
            [
                "forgel-code %s" % expected,
                "minimum supported engine version: %s" % _declared_minimum(),
            ],
        )

    def test_an_intermediate_version_is_reported_exactly(self) -> None:
        version = "1.2.3"
        self.source_declaring(version)
        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assert_reported(version, self.reported())
        self.assertEqual(_installed_version(self.client_site()), version)

    def test_changing_only_the_declaration_changes_the_installed_version(
        self,
    ) -> None:
        source = self.source_declaring(_source_version())
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))
        before = self.reported()

        version = "1.2.3"
        _declare(source, version)
        second = self.install()

        self.assertEqual(second.returncode, 0, self.report(second))
        self.assert_reported(version, self.reported())
        self.assertNotEqual(self.reported(), before)

    def test_installing_over_an_earlier_copy_reports_the_new_version(self) -> None:
        source = self.source_declaring(_source_version())
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        earlier = self.reported().split()[1]

        version = "1.2.3"
        _declare(source, version)
        second = self.install()

        self.assertEqual(second.returncode, 0, self.report(second))
        after = self.reported()
        self.assert_reported(version, after)
        self.assertNotIn(earlier, after)
        self.assertEqual(
            sorted(p.name for p in self.client_site().glob("forgel_code-*.dist-info")),
            ["forgel_code-%s.dist-info" % version],
            "the earlier copy is still installed beside the new one",
        )

    def test_installing_twice_from_the_same_source_leaves_one_copy(self) -> None:
        version = "1.2.3"
        self.source_declaring(version)
        temporary = self.base / "tmp"
        temporary.mkdir()
        self.env["TMPDIR"] = str(temporary)

        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        before = self.reported()

        second = self.install()
        self.assertEqual(second.returncode, 0, self.report(second))

        self.assert_reported(version, self.reported())
        self.assertEqual(self.reported(), before)
        self.assertEqual(
            sorted(p.name for p in self.client_site().glob("forgel_code-*.dist-info")),
            ["forgel_code-%s.dist-info" % version],
        )
        self.assertEqual(
            [entry.name for entry in self.bin_dir.iterdir()], ["forgel-code"]
        )
        self.assertEqual(_marker_count(self.profile), 1)
        self.assertEqual(
            sorted(entry.name for entry in temporary.iterdir()),
            [],
            "the resulting installation left temporary traces",
        )


class ReleasedSourceTest(InstalledCase):
    """With no checkout, the installation takes the release the repository names."""

    def setUp(self) -> None:
        super().setUp()
        self.version = "3.0.0"
        self.tag = "v%s" % self.version
        base = Path(tempfile.mkdtemp(prefix="forgel-code-released-"))
        self.addCleanup(shutil.rmtree, base, True)
        tree = base / ("code-%s" % self.tag)
        shutil.copytree(ROOT, tree, ignore=IGNORED)
        _declare(tree, self.version)
        self.release = _Release(self.tag, _tarball(tree, tree.name))
        self.addCleanup(self.release.close)

        # The installer is used the way a piped run uses it: a copy of the file
        # with no checkout beside it, started from a directory that is not one.
        downloaded = self.base / "downloaded"
        downloaded.mkdir()
        self.script = downloaded / "install.sh"
        shutil.copy2(INSTALL_SH, self.script)
        self.env.pop("FORGEL_CODE_SOURCE", None)
        self.env["FORGEL_CODE_REPOSITORY"] = self.release.repository
        for name in PROXY_NAMES:
            self.env.pop(name, None)

    def test_the_released_source_is_installed_and_reported(self) -> None:
        result = _run(["sh", str(self.script)], self.base, self.env)

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertIn(
            "/archive/refs/tags/%s.tar.gz" % self.tag, self.release.requests
        )
        self.assertIn(
            "Installing Forgel Code from %s/archive/refs/tags/%s.tar.gz"
            % (self.release.repository, self.tag),
            result.stdout,
        )
        self.assertEqual(_installed_version(self.client_site()), self.version)
        report = self.run_installed("--version")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertEqual(
            report.stdout.splitlines()[0], "forgel-code %s" % self.version
        )


class CapabilityNoticeTest(InstalledCase):
    """An engine at the floor that declares a session capability unavailable."""

    def engine_refusing_plain_language(self) -> Path:
        """An engine that meets the floor and refuses free-form requests."""
        directory = self.home / "engine-limits"
        directory.mkdir()
        script = directory / "engine.py"
        script.write_text(
            "import json\n"
            "import os\n"
            "import sys\n"
            "\n"
            "record = os.environ.get('FORGEL_AUDIT_LOG')\n"
            "if record:\n"
            "    with open(record, 'a', encoding='utf-8') as handle:\n"
            "        handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if sys.argv[1:2] == ['version']:\n"
            "    print(json.dumps({'ok': True, 'version': %r}))\n"
            "else:\n"
            "    print(json.dumps({'ok': False, 'error': {"
            "'code': 'capability_unavailable', "
            "'message': 'plain-language requests are unavailable: no model is "
            "configured; run `forgel model set` to configure one'}}))\n"
            % _declared_minimum(),
            encoding="utf-8",
        )
        binary = directory / "forgel"
        binary.write_text(
            "#!/bin/sh\nexec %s %s \"$@\"\n"
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def session(self, engine: Path, lines) -> str:
        """Hold one session against ``engine`` and return what it showed."""
        def handler(request):
            if request.name == "say":
                request.error(
                    "capability_unavailable",
                    "plain-language requests are unavailable: no model is "
                    "configured; run `forgel model set` to configure one",
                )
                return True
            return False

        daemon = start_daemon(
            self, self.base / "capability-engine-home", handler=handler
        )
        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.terminal_environment())
        os.environ["FORGEL_HOME"] = str(daemon.home)
        self.clear_engine_calls()
        out = io.StringIO()
        try:
            code = interactive.run(
                engine=Engine(str(engine)),
                store=Session(self.home / "config" / "session.json"),
                out=out,
                inp=io.StringIO("".join(line + "\n" for line in lines)),
            )
        finally:
            os.environ.clear()
            os.environ.update(previous)
        self.capability_daemon = daemon
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def test_the_session_opens_and_names_the_unavailable_capability(self) -> None:
        engine = self.engine_refusing_plain_language()

        text = self.session(
            engine, ["what does the entry point do", "and what about the tests"]
        )

        self.assertIn(interactive.PROMPT, text)
        self.assertIn("session ended", text)
        self.assertIn("plain-language requests are unavailable", text)
        self.assertIn("forgel model set", text)
        # The pairing itself was accepted: nothing claims the engine is missing
        # or too old, and the session did not end on the unanswered request.
        self.assertNotIn("requires engine version", text)
        self.assertNotIn("could not be started", text)
        said = [
            request
            for request in self.capability_daemon.requests
            if request["operation"] == "say"
        ]
        self.assertEqual(len(said), 2, "the later message did not reach the engine")
        self.assertEqual(
            said[0]["params"]["text"], "what does the entry point do"
        )
        self.assertTrue(said[1]["params"]["text"].startswith("and what about the tests"))


class OutsideSourcesTest(InstalledCase):
    """The installed copy behaves the same once its sources are gone."""

    def outcomes(self) -> tuple:
        """The version report and both pairing outcomes of the installed copy."""
        report = self.run_installed("--version")
        started = self.run_installed(
            "session",
            env=self.with_engine(
                self.engine_answering(_report(_declared_minimum()))
            ),
        )
        declined = self.run_installed(
            "session",
            env=self.with_engine(
                self.engine_answering(_report(_below_minimum()))
            ),
        )
        return (
            report.returncode,
            report.stdout,
            started.returncode,
            started.stdout,
            started.stderr,
            declined.returncode,
            declined.stderr,
        )

    def test_the_installed_copy_is_the_same_without_its_sources(self) -> None:
        source = self.private_source()
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))
        beside = self.outcomes()

        shutil.rmtree(source)
        without = self.outcomes()

        self.assertEqual(without, beside)
        # Both outcomes really happened: a supported engine started and a
        # too-old one was declined with the floor and the action named.
        self.assertEqual(without[2], 0, without[4])
        self.assertNotEqual(without[5], 0)
        self.assertIn(_declared_minimum(), without[6])
        self.assertIn("install.sh", without[6])


class CompatibleEngineTest(InstalledCase):
    """A supported engine lets the session start, and is left as it was."""

    def start_session_against(self, engine_version: str):
        self.installed()
        engine = self.engine_answering(_report(engine_version))
        self.daemon.requests.clear()
        completed = self.run_installed("session", env=self.with_engine(engine))
        return engine, completed

    def assert_started(self, engine: Path, completed) -> None:
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            self.engine_calls(),
            [["version", "--json"]],
            "the confirmation did not precede the session work",
        )
        self.assertEqual(
            [request["operation"] for request in self.daemon.requests],
            ["session"],
            "the session work did not reach the daemon",
        )
        self.assertIn("command: session", completed.stdout)
        self.assertNotIn("install.sh", completed.stderr)
        self.assertNotIn("requires", completed.stderr)

    def test_an_engine_at_the_declared_minimum_starts_the_session(self) -> None:
        self.assert_started(*self.start_session_against(_declared_minimum()))

    def test_an_engine_above_the_declared_minimum_starts_the_session(self) -> None:
        self.assert_started(*self.start_session_against(_above_minimum()))

    def test_starting_the_session_leaves_the_engine_unchanged(self) -> None:
        self.installed()
        engine = self.engine_answering(_report(_declared_minimum()))
        before = _fingerprint(engine.parent)
        reported = self.engine_version_of(engine)

        completed = self.run_installed("session", env=self.with_engine(engine))

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(_fingerprint(engine.parent), before)
        self.assertEqual(self.engine_version_of(engine), reported)


class RefusalTest(InstalledCase):
    """No engine, a too-old engine and an unconfirmable engine are all refused."""

    def assert_refused(self, completed, *fragments: str) -> None:
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(_declared_minimum(), completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        for fragment in fragments:
            self.assertIn(fragment, completed.stderr)
        self.assertEqual(
            self.engine_calls(),
            [["version", "--json"]],
            "the requested session work reached the engine",
        )

    def test_no_reachable_engine_names_the_minimum_and_the_install(self) -> None:
        self.installed_once()
        env = self.terminal_environment()
        env["PATH"] = str(self.elsewhere)

        completed = self.run_installed("session", env=env)

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(_declared_minimum(), completed.stderr)
        self.assertIn("could not be started", completed.stderr)
        self.assertIn("install.sh", completed.stderr)

    def test_an_engine_below_the_minimum_names_both_versions(self) -> None:
        self.installed_once()
        below = _below_minimum()
        engine = self.engine_answering(_report(below))

        completed = self.run_installed("session", env=self.with_engine(engine))

        self.assert_refused(completed, below, "requires engine version")

    def test_an_engine_that_cannot_be_started_is_refused(self) -> None:
        self.installed_once()
        engine = self.engine_answering(_report(_declared_minimum()))
        # Present, but it cannot be started at all.
        engine.chmod(0o644)

        completed = self.run_installed("session", env=self.with_engine(engine))

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(_declared_minimum(), completed.stderr)
        self.assertIn("could not be started", completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        self.assertEqual(self.engine_calls(), [])

    def test_absent_refused_or_unusable_reports_are_refused(self) -> None:
        self.installed_once()
        answers = {
            "absent": json.dumps(
                {"ok": True, "kind": "version", "text": "", "error": "", "version": ""}
            )
            + "\n",
            "refused": json.dumps(
                {
                    "ok": False,
                    "kind": "version",
                    "error": {
                        "code": "version_unavailable",
                        "message": "the engine is not ready",
                    },
                }
            )
            + "\n",
            "unusable": json.dumps({"ok": True, "version": "banana"}) + "\n",
        }

        for label, answer in answers.items():
            with self.subTest(report=label):
                self.clear_engine_calls()
                engine = self.engine_answering(answer)
                completed = self.run_installed("session", env=self.with_engine(engine))

                self.assert_refused(completed)
                self.assertTrue(
                    "could not confirm" in completed.stderr
                    or "could not read" in completed.stderr,
                    "the refusal did not say the engine is unconfirmed: %r"
                    % completed.stderr,
                )


class OneDeclaredMinimumTest(InstalledCase):
    """One declaration governs both the installation and the startup check."""

    def test_the_installation_enforces_the_altered_declaration(self) -> None:
        altered = _above_minimum()
        self.altered_source(altered)
        # The offered engine satisfies the repository's own floor but not the
        # altered declaration the source installs.
        self.offer(_declared_minimum())

        result = self.install()

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.engine_version(), "")
        self.assertIn("required minimum engine version: %s" % altered, result.stderr)
        self.assertIn(
            "available engine version: %s" % _declared_minimum(), result.stderr
        )
        self.assertIn("what you can do:", result.stderr)

    def test_the_startup_confirmation_enforces_the_same_declaration(self) -> None:
        altered = _above_minimum()
        self.altered_source(altered)
        self.offer(altered)
        self.installed()

        report = self.run_installed("--version")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("minimum supported engine version: %s" % altered, report.stdout)

        engine = self.engine_answering(_report(_declared_minimum()))
        completed = self.run_installed("session", env=self.with_engine(engine))

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("requires engine version %s or newer" % altered, completed.stderr)
        self.assertIn("reports %s" % _declared_minimum(), completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        self.assertEqual(self.engine_calls(), [["version", "--json"]])


if __name__ == "__main__":
    unittest.main()
