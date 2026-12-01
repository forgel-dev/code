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
* compatible engine — ``CompatibleEngineTest``
* missing, too-old and unconfirmable engines — ``RefusalTest``
* one declared minimum — ``OneDeclaredMinimumTest``
* the combined installation's four outcomes and the client-only restriction —
  ``tests/test_install_engine.py``, which already runs them against the same
  installer and is not duplicated here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from forgel_code.compat import numeric_version

from tests.test_install import (
    IGNORED,
    INSTALL_SH,
    ROOT,
    _declared_minimum,
    _installed_version,
    _marker_count,
    _run,
    _source_version,
)
from tests.test_install_engine import EngineCase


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


class InstalledCopyTest(InstalledCase):
    """Stable copy: started by name from anywhere, version reported, no source."""

    def test_the_installed_client_states_its_version_from_an_unrelated_directory(
        self,
    ) -> None:
        self.plain_install()
        completed = self.run_installed("--version")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        version = _installed_version(self.prefix)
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
            len(list(self.prefix.glob("forgel_code-*.dist-info"))),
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


class CompatibleEngineTest(InstalledCase):
    """A supported engine lets the session start, and is left as it was."""

    def start_session_against(self, engine_version: str):
        self.installed()
        engine = self.engine_answering(_report(engine_version))
        completed = self.run_installed("session", env=self.with_engine(engine))
        return engine, completed

    def assert_started(self, engine: Path, completed) -> None:
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            self.engine_calls(),
            [["version", "--json"], ["session", "--json"]],
            "the confirmation did not precede the session work",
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
