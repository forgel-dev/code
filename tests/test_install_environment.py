"""The client installation creates and owns its dedicated dependency environment.

Every scenario runs the real ``install.sh`` into a temporary HOME against a
private copy of the checkout and the deterministic stand-in for the engine's own
installer (``tests/stub_engine/install.sh``). That stand-in mirrors the engine
installation the engine publishes: it creates and owns a dependency environment
at ``venv`` under its install location, places the engine and its runtime
dependencies in it, and runs the engine command from that environment alone. A
client installed together with the engine joins that same environment; a client
installed alone creates and owns its own inside the client prefix.

The scenarios prove the behaviour the installation promises: the installed
command and every launcher start with the environment created for the
installation and never with a runtime or package collection supplied elsewhere;
the client is usable at once, including from a newly started terminal; repeating
an installation or installing a newer version leaves one coherent installation;
a failure preparing the environment or a dependency leaves the previous
installation working and selects nothing new; removing the client takes the
environment back while keeping the owner's data; and a combined installation
places both products in the one environment and moves a running background
service onto the newly installed copy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_install import (
    IGNORED,
    ROOT,
    _declared_minimum,
    _fresh_login_shell,
    _installed_site,
    _marker_count,
    _process_exists,
    _run,
    _shell_quote,
    _source_version,
)
from tests.test_install_engine import EngineCase

# A login shell with nothing set but what a new terminal of the owner's has.
FRESH_SHELL = "/bin/sh"


def _declare(source: Path, version: str) -> None:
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


class EnvironmentCase(EngineCase):
    """A temporary HOME holding one installation and its environments."""

    def setUp(self) -> None:
        super().setUp()
        self.offer(_declared_minimum())
        self.workers = set()
        self.addCleanup(self.end_workers)

    def end_workers(self) -> None:
        """End every background worker a scenario started."""
        state = Path(self.env["FORGEL_STUB_WORKER_STATE"])
        if not state.is_file():
            return
        lines = state.read_text(encoding="utf-8").splitlines()
        for pid in self.workers:
            if _process_exists(pid):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
        if lines:
            try:
                pid = int(lines[0])
            except ValueError:
                return
            if _process_exists(pid):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass

    def private_source(self, version: str = "") -> Path:
        """A writable copy of the checkout this scenario installs from."""
        directory = Path(tempfile.mkdtemp(prefix="forgel-code-environment-"))
        self.addCleanup(shutil.rmtree, directory, True)
        source = directory / "source"
        shutil.copytree(ROOT, source, ignore=IGNORED)
        if version:
            _declare(source, version)
        self.env["FORGEL_CODE_SOURCE"] = str(source)
        return source

    def client_site(self, environment: Path | None = None) -> Path:
        """The site-packages directory the installed client lives in."""
        return _installed_site(self.shared_env if environment is None else environment)

    def run_launcher(self, *args, env=None):
        return _run(
            [str(self.launcher), *args],
            self.base,
            dict(self.env if env is None else env),
        )

    def launcher_version(self) -> str:
        result = self.run_launcher("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()[0]

    def engine_report(self, env=None) -> dict:
        result = _run(
            [self.env["FORGEL_ENGINE"], "version", "--json"],
            self.base,
            dict(self.env if env is None else env),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def poisoned_environment(self, environment: Path) -> dict:
        """An environment whose shared package locations hold a broken client.

        The machine's shared locations are made unusable: ``PYTHONPATH`` names a
        directory holding a client that refuses to run, ``PYTHONUSERBASE`` names
        a user site holding another, ``PYTHONHOME`` names no runtime at all, and
        ``PATH`` does not reach an interpreter. A launcher that starts from the
        environment it was given keeps working; one that leans on the machine
        breaks.
        """
        broken = self.base / "poison"
        package = broken / "forgel_code"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text(
            "raise SystemExit('the shared package location was used')\n",
            encoding="utf-8",
        )
        site = self.client_site(environment)
        user_base = self.base / "user-base"
        user_site = user_base / "lib" / site.parent.name / "site-packages"
        user_package = user_site / "forgel_code"
        user_package.mkdir(parents=True, exist_ok=True)
        (user_package / "__init__.py").write_text(
            "raise SystemExit('the user package location was used')\n",
            encoding="utf-8",
        )
        env = dict(self.env)
        env["PYTHONPATH"] = str(broken)
        env["PYTHONUSERBASE"] = str(user_base)
        env["PYTHONHOME"] = str(self.base / "no-python-home")
        env["PATH"] = "/usr/bin:/bin"
        return env

    def fresh_terminal(self, command: str):
        """Run one command in a newly started login interactive shell."""
        return subprocess.run(
            [FRESH_SHELL, "-l", "-i", "-c", command],
            cwd=str(self.home),
            env={
                "HOME": str(self.home),
                "SHELL": FRESH_SHELL,
                "TERM": "dumb",
                "PATH": "/usr/bin:/bin",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def assert_no_version_reported(self, result) -> None:
        """A failed run reports no installed version and no success."""
        self.assertNotIn("Forgel Code is installed.", result.stdout)
        self.assertEqual(
            [line for line in result.stdout.splitlines() if line.startswith("forgel-code ")],
            [],
            "a failed run reported an installed version:\n%s" % result.stdout,
        )

    def assert_step_and_next_action(self, result, step: str) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("failed step: %s" % step, result.stderr)
        self.assertIn("what you can do:", result.stderr)
        self.assert_no_version_reported(result)

    def dist_infos(self, root: Path):
        return sorted(path.name for path in root.rglob("forgel_code-*.dist-info"))


class SharedEnvironmentTest(EnvironmentCase):
    """A combined installation runs both products from one owned environment."""

    def test_the_client_runs_from_the_dependency_environment_it_created(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        self.assertTrue(
            (self.shared_env / "bin" / "python").is_file(),
            "no dependency environment at %s" % self.shared_env,
        )
        self.assertIn(
            'exec "%s/bin/python" -I -m forgel_code "$@"' % self.shared_env,
            self.launcher.read_text(encoding="utf-8"),
            "the launcher does not start the environment's own interpreter",
        )
        self.assertEqual(
            self.dist_infos(self.shared_env),
            ["forgel_code-%s.dist-info" % _source_version()],
        )
        self.assertEqual(self.launcher_version(), "forgel-code %s" % _source_version())
        # The environment ignores the machine's shared package locations.
        configuration = (self.shared_env / "pyvenv.cfg").read_text(encoding="utf-8")
        self.assertIn("include-system-site-packages = false", configuration)

    def test_the_client_works_when_shared_package_locations_are_unavailable(
        self,
    ) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        completed = self.run_launcher(
            "--version", env=self.poisoned_environment(self.shared_env)
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.splitlines(),
            [
                "forgel-code %s" % _source_version(),
                "minimum supported engine version: %s" % _declared_minimum(),
            ],
        )
        self.assertNotIn("shared package location", completed.stderr)

    def test_a_new_terminal_runs_the_installed_client_with_no_environment_step(
        self,
    ) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        completed = self.fresh_terminal("forgel-code --version")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            "forgel-code %s" % _source_version(),
            completed.stdout,
            "a newly started terminal did not run the installed client:\n%s\n%s"
            % (completed.stdout, completed.stderr),
        )

    def test_the_engine_launcher_runs_from_the_same_environment(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        report = self.engine_report()

        self.assertEqual(
            Path(report["python"]).resolve(),
            (self.shared_env / "bin" / "python").resolve(),
            "the engine launcher does not run from the created environment",
        )
        self.assertEqual(Path(report["prefix"]).resolve(), self.shared_env.resolve())
        self.assertIn(
            "forgel_stub_dependency.py",
            [path.name for path in self.client_site().iterdir()],
            "the engine's runtime dependency does not live in the environment",
        )

    def test_the_engine_works_when_shared_package_locations_are_unavailable(
        self,
    ) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        report = self.engine_report(env=self.poisoned_environment(self.shared_env))

        self.assertEqual(report["version"], _declared_minimum())
        self.assertEqual(
            Path(report["prefix"]).resolve(), self.shared_env.resolve()
        )

    def test_the_engine_runs_only_from_the_created_environment(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))
        dependency = self.client_site() / "forgel_stub_dependency.py"
        self.assertTrue(dependency.is_file())
        dependency.unlink()

        completed = _run(
            [self.env["FORGEL_ENGINE"], "version", "--json"], self.base, self.env
        )

        self.assertNotEqual(
            completed.returncode,
            0,
            "the engine still ran without the dependency of its environment:\n%s"
            % completed.stdout,
        )
        self.assertIn("forgel_stub_dependency", completed.stderr)


class ClientOnlyEnvironmentTest(EnvironmentCase):
    """A client installed alone creates and owns its own environment."""

    def test_client_only_creates_its_own_environment(self) -> None:
        result = self.install("--client-only")
        self.assertEqual(result.returncode, 0, self.report(result))

        environment = self.prefix / "venv"
        self.assertTrue(
            (environment / "bin" / "python").is_file(),
            "no dependency environment at %s" % environment,
        )
        self.assertFalse(
            self.engine_root.exists(),
            "a client installed alone created the engine's environment",
        )
        self.assertIn(
            'exec "%s/bin/python" -I -m forgel_code "$@"' % environment,
            self.launcher.read_text(encoding="utf-8"),
        )
        self.assertEqual(
            self.dist_infos(environment),
            ["forgel_code-%s.dist-info" % _source_version()],
        )
        self.assertEqual(self.launcher_version(), "forgel-code %s" % _source_version())

    def test_the_client_alone_works_when_shared_package_locations_are_unavailable(
        self,
    ) -> None:
        result = self.install("--client-only")
        self.assertEqual(result.returncode, 0, self.report(result))

        completed = self.run_launcher(
            "--version",
            env=self.poisoned_environment(self.prefix / "venv"),
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.splitlines()[0],
            "forgel-code %s" % _source_version(),
        )

    def test_the_client_alone_is_usable_from_a_new_terminal(self) -> None:
        result = self.install("--client-only")
        self.assertEqual(result.returncode, 0, self.report(result))

        completed = self.fresh_terminal("forgel-code --version")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("forgel-code %s" % _source_version(), completed.stdout)


class RepeatAndReplaceTest(EnvironmentCase):
    """Repeating an installation or installing a newer version leaves one copy."""

    def test_repeating_the_installation_leaves_one_environment_and_one_block(
        self,
    ) -> None:
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        launcher_after_first = self.launcher.read_text(encoding="utf-8")

        second = self.install()

        self.assertEqual(second.returncode, 0, self.report(second))
        self.assertEqual(self.launcher_version(), "forgel-code %s" % _source_version())
        self.assertEqual(self.launcher.read_text(encoding="utf-8"), launcher_after_first)
        self.assertEqual(
            self.dist_infos(self.home),
            ["forgel_code-%s.dist-info" % _source_version()],
            "the repeat left a second client behind",
        )
        self.assertEqual(_marker_count(self.profile), 1)
        self.assertEqual([entry.name for entry in self.bin_dir.iterdir()], ["forgel-code"])

    def test_a_newer_client_version_replaces_the_installed_one(self) -> None:
        source = self.private_source("1.2.3")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")

        _declare(source, "9.9.9")
        second = self.install()

        self.assertEqual(second.returncode, 0, self.report(second))
        self.assertEqual(self.launcher_version(), "forgel-code 9.9.9")
        self.assertEqual(
            self.dist_infos(self.base),
            ["forgel_code-9.9.9.dist-info"],
            "an older client copy is still installed",
        )
        self.assertEqual(_marker_count(self.profile), 1)

    def test_a_newer_engine_replaces_the_environment_and_keeps_one_client(self) -> None:
        self.offer("0.1.0")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.engine_version(), "0.1.0")

        self.offer("0.2.0")
        second = self.install()

        self.assertEqual(second.returncode, 0, self.report(second))
        self.assertEqual(self.engine_version(), "0.2.0")
        self.assertEqual(self.launcher_version(), "forgel-code %s" % _source_version())
        self.assertEqual(
            self.dist_infos(self.shared_env),
            ["forgel_code-%s.dist-info" % _source_version()],
        )
        versions = sorted(
            path.name for path in (self.engine_root / "versions").iterdir()
        )
        self.assertEqual(
            len(versions), 1, "the older engine environment stayed behind: %s" % versions
        )
        report = self.engine_report()
        self.assertEqual(Path(report["prefix"]).resolve(), self.shared_env.resolve())

    def test_a_client_installed_alone_moves_into_the_shared_environment(self) -> None:
        alone = self.install("--client-only")
        self.assertEqual(alone.returncode, 0, self.report(alone))
        self.assertTrue((self.prefix / "venv").is_dir())

        combined = self.install()

        self.assertEqual(combined.returncode, 0, self.report(combined))
        self.assertFalse(
            (self.prefix / "venv").exists(),
            "the client-owned environment stayed behind after the engine was added",
        )
        self.assertEqual(
            self.dist_infos(self.base),
            ["forgel_code-%s.dist-info" % _source_version()],
            "two client copies compete after the combined installation",
        )
        self.assertEqual(
            self.launcher_version(), "forgel-code %s" % _source_version()
        )
        self.assertIn(
            'exec "%s/bin/python"' % self.shared_env,
            self.launcher.read_text(encoding="utf-8"),
        )


class FailureSafetyTest(EnvironmentCase):
    """A failure preparing the environment leaves the previous install working."""

    def failing_environment_python(self) -> Path:
        """An interpreter that cannot create a dependency environment."""
        directory = self.base / "broken-python"
        directory.mkdir(parents=True, exist_ok=True)
        wrapper = directory / "python"
        wrapper.write_text(
            "#!/bin/sh\n"
            'for argument in "$@"; do\n'
            '    if [ "$argument" = "venv" ]; then\n'
            "        echo 'python: no module named venv' >&2\n"
            "        exit 1\n"
            "    fi\n"
            "done\n"
            'exec %s "$@"\n' % _shell_quote(self.env["FORGEL_CODE_PYTHON"]),
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        return wrapper

    def test_a_failed_environment_leaves_the_previous_installation_working(
        self,
    ) -> None:
        source = self.private_source("1.2.3")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")

        _declare(source, "9.9.9")
        env = dict(self.env)
        env["FORGEL_CODE_PYTHON"] = str(self.failing_environment_python())
        failed = _run(["sh", str(ROOT / "install.sh"), "--client-only"], self.base, env)

        self.assert_step_and_next_action(
            failed, "create the installation's dependency environment"
        )
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the failed run changed the working installation",
        )
        self.assertFalse(
            (self.prefix / "venv").exists(),
            "a partial dependency environment was selected",
        )
        self.assertEqual(
            self.dist_infos(self.base), ["forgel_code-1.2.3.dist-info"]
        )

    def test_a_failed_first_environment_selects_nothing(self) -> None:
        env = dict(self.env)
        env["FORGEL_CODE_PYTHON"] = str(self.failing_environment_python())

        failed = _run(["sh", str(ROOT / "install.sh"), "--client-only"], self.base, env)

        self.assert_step_and_next_action(
            failed, "create the installation's dependency environment"
        )
        self.assertFalse(
            (self.prefix / "venv").exists(), "a partial environment was selected"
        )
        self.assertFalse(self.launcher.exists(), "a launcher was placed for a failed run")

    def test_a_dependency_that_cannot_be_prepared_leaves_the_previous_install(
        self,
    ) -> None:
        source = self.private_source("1.2.3")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")

        _declare(source, "9.9.9")
        (source / "_build_backend.py").write_text(
            "raise SystemExit('the package cannot be built')\n", encoding="utf-8"
        )
        failed = self.install()

        self.assert_step_and_next_action(
            failed, "install Forgel Code into the installation's dependency environment"
        )
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the failed run changed the working installation",
        )
        self.assertEqual(
            self.dist_infos(self.shared_env), ["forgel_code-1.2.3.dist-info"]
        )

    def test_a_failed_engine_preparation_leaves_the_previous_pair_working(self) -> None:
        source = self.private_source("1.2.3")
        self.offer("0.1.0")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")
        self.assertEqual(self.engine_version(), "0.1.0")

        _declare(source, "9.9.9")
        self.offer("0.2.0")
        self.env["FORGEL_STUB_ENGINE_INSTALL_EXIT"] = "1"
        failed = self.install()

        self.assert_no_version_reported(failed)
        self.assertIn("failed step: install the Forgel engine", failed.stderr)
        self.assertIn("installing Forgel engine 0.2.0", failed.stderr)
        self.assertIn("what you can do:", failed.stderr)
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the failed run replaced the working client",
        )
        self.assertEqual(
            self.engine_version(), "0.1.0", "the failed run changed the engine"
        )
        versions = sorted(
            path.name for path in (self.engine_root / "versions").iterdir()
        )
        self.assertEqual(len(versions), 1, "a failed environment stayed behind: %s" % versions)


class RemovalEnvironmentTest(EnvironmentCase):
    """Removing the client takes the environment back and keeps owner data."""

    def test_removing_a_client_installed_alone_removes_its_environment(self) -> None:
        result = self.install("--client-only")
        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertTrue((self.prefix / "venv").is_dir())
        conversations = self.prefix / "conversations"
        conversations.mkdir(parents=True)
        kept = conversations / "place.jsonl"
        kept.write_text('{"role": "owner", "text": "kept"}\n', encoding="utf-8")

        removed = self.install("--uninstall")

        self.assertEqual(removed.returncode, 0, self.report(removed))
        self.assertFalse(
            (self.prefix / "venv").exists(), "the dependency environment stayed"
        )
        self.assertFalse(self.launcher.exists(), "the launcher stayed")
        self.assertEqual(_marker_count(self.profile), 0)
        self.assertTrue(kept.is_file(), "the owner's project data was removed")
        self.assertEqual(
            kept.read_text(encoding="utf-8"), '{"role": "owner", "text": "kept"}\n'
        )
        fresh = _fresh_login_shell(FRESH_SHELL, self.home)
        self.assertNotIn(
            str(self.launcher),
            fresh.stdout,
            "a newly started terminal still resolves the removed client",
        )

    def test_removing_a_combined_client_keeps_the_engine_in_its_environment(
        self,
    ) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(self.dist_infos(self.shared_env), ["forgel_code-%s.dist-info" % _source_version()])
        notes = self.home / "project-notes.txt"
        notes.write_text("keep me\n", encoding="utf-8")

        site = self.client_site()
        removed = self.install("--uninstall")

        self.assertEqual(removed.returncode, 0, self.report(removed))
        self.assertEqual(
            self.dist_infos(self.shared_env),
            [],
            "the client stayed in the shared environment",
        )
        self.assertFalse(
            (site / "forgel_code").exists(),
            "the client package stayed in the shared environment",
        )
        self.assertFalse(self.launcher.exists(), "the launcher stayed")
        self.assertEqual(_marker_count(self.profile), 0)
        self.assertTrue(
            (self.shared_env / "bin" / "python").is_file(),
            "the engine's dependency environment was removed",
        )
        self.assertEqual(
            self.engine_version(), _declared_minimum(), "the engine stopped working"
        )
        self.assertTrue(notes.is_file(), "an unrelated file was removed")


class CombinedEnvironmentTest(EnvironmentCase):
    """A combined installation moves a running background service onto the copy."""

    def start_worker(self) -> dict:
        result = _run(
            [self.env["FORGEL_ENGINE"], "daemon", "--ensure", "--json"],
            self.base,
            self.env,
        )
        self.assertEqual(result.returncode, 0, self.report(result))
        state = Path(self.env["FORGEL_STUB_WORKER_STATE"])
        lines = state.read_text(encoding="utf-8").splitlines()
        pid = int(lines[0])
        self.workers.add(pid)
        return {"pid": pid, "engine": lines[1], "version": lines[2]}

    def test_a_running_worker_moves_onto_the_new_copy_in_the_created_environment(
        self,
    ) -> None:
        self.offer("0.1.0")
        self.preinstall("0.1.0")
        before = self.start_worker()

        self.offer("0.2.0")
        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertFalse(
            _process_exists(before["pid"]),
            "the previously running background service still runs",
        )
        state = Path(self.env["FORGEL_STUB_WORKER_STATE"])
        lines = state.read_text(encoding="utf-8").splitlines()
        after_pid = int(lines[0])
        self.workers.add(after_pid)
        self.assertTrue(_process_exists(after_pid))
        self.assertEqual(lines[1], self.env["FORGEL_ENGINE"])
        self.assertEqual(lines[2], "0.2.0")
        arguments = _run(
            ["ps", "-o", "args=", "-p", str(after_pid)], self.base, self.env
        ).stdout
        self.assertIn(
            str(self.shared_env.resolve()),
            arguments,
            "the running background service does not run from the created environment: %s"
            % arguments,
        )
        self.assertEqual(
            self.launcher_version(), "forgel-code %s" % _source_version()
        )

    def test_both_launchers_run_from_the_one_created_environment(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        client_env = self.poisoned_environment(self.shared_env)
        client = self.run_launcher("--version", env=client_env)
        self.assertEqual(client.returncode, 0, client.stderr)
        self.assertIn("forgel-code %s" % _source_version(), client.stdout)

        report = self.engine_report(env=client_env)
        self.assertEqual(
            Path(report["python"]).resolve(),
            (self.shared_env / "bin" / "python").resolve(),
        )
        self.assertEqual(Path(report["prefix"]).resolve(), self.shared_env.resolve())


if __name__ == "__main__":
    unittest.main()
