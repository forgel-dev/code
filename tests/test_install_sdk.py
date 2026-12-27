"""The Forgel Code installation ships the daemon API SDK the client depends on.

Every scenario runs the real ``install.sh`` into a temporary HOME against a
private copy of the checkout, the deterministic stand-in for the engine's own
installer and a locally supplied SDK copy, so nothing outside the client
repository is required to be present. The scenarios prove the installation
promises: the SDK is placed into the dependency environment the installation
owns, from a released version, with no network access when a local copy is
supplied, and only when it satisfies the requirement the client declares; the
installed client resolves the SDK only from that environment; repeated runs and
updates leave one selected SDK; an unsatisfying, unobtainable or broken SDK
fails with the required version, the version found and the next step, reports
no installed state and leaves the previous installation working; and removing a
client installed alone removes its environment together with the SDK.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import io
import shutil
import tarfile
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.test_install import (
    INSTALL_SH,
    _declared_minimum,
    _declared_sdk_requirement,
    _declare_sdk_requirement,
    _installed_sdk_version,
    _local_sdk,
    _run,
    _source_version,
)
from tests.test_install_environment import EnvironmentCase, _declare

# The SDK version the test environment installs, which the local released copy
# carries unless a scenario supplies another version.
SDK_VERSION = importlib.metadata.version("sdk")


def _sdk_dist_infos(root: Path):
    return sorted(path.name for path in root.rglob("sdk-*.dist-info"))


SDK_BACKEND = '''"""Tiny in-tree PEP 517 backend for the local SDK test copy."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _version():
    values = []
    for line in (ROOT / "sdk" / "__init__.py").read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            values.append(line.split("=", 1)[1].strip().strip("\\"'"))
    if not values:
        raise RuntimeError("no version")
    return values[-1]


def _metadata(version):
    return (
        "Metadata-Version: 2.1\\n"
        "Name: sdk\\n"
        "Version: %s\\n"
        "Summary: Forgel daemon API SDK\\n" % version
    ).encode("utf-8")


def _wheel_metadata():
    return (
        "Wheel-Version: 1.0\\n"
        "Generator: forgel-code-tests\\n"
        "Root-Is-Purelib: true\\n"
        "Tag: py3-none-any\\n"
    ).encode("utf-8")


def get_requires_for_build_wheel(config_settings=None):
    return []


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    version = _version()
    directory = Path(metadata_directory) / ("sdk-%s.dist-info" % version)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "METADATA").write_bytes(_metadata(version))
    (directory / "WHEEL").write_bytes(_wheel_metadata())
    return directory.name


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    version = _version()
    name = "sdk-%s-py3-none-any.whl" % version
    dist_info = "sdk-%s.dist-info" % version
    records = []
    with zipfile.ZipFile(Path(wheel_directory) / name, "w", zipfile.ZIP_DEFLATED) as wheel:
        for entry in sorted((ROOT / "sdk").rglob("*")):
            if not entry.is_file() or "__pycache__" in entry.parts:
                continue
            data = entry.read_bytes()
            arcname = "sdk/" + entry.relative_to(ROOT / "sdk").as_posix()
            wheel.writestr(arcname, data)
            records.append(arcname)
        for arcname, data in (
            (dist_info + "/METADATA", _metadata(version)),
            (dist_info + "/WHEEL", _wheel_metadata()),
        ):
            wheel.writestr(arcname, data)
            records.append(arcname)
        wheel.writestr(
            dist_info + "/RECORD",
            "\\n".join("%s,," % name for name in records) + "\\n",
        )
    return name
'''


def _sdk_source_tree(destination: Path, version: str) -> Path:
    """A local SDK source copy that builds offline with no build requirements."""
    spec = importlib.util.find_spec("sdk")
    if spec is None or not spec.submodule_search_locations:
        raise AssertionError("the sdk package is not installed for the tests")
    source = Path(list(spec.submodule_search_locations)[0])
    installed = importlib.metadata.version("sdk")
    destination.mkdir(parents=True, exist_ok=True)
    package = destination / "sdk"
    for path in sorted(source.rglob("*")):
        if path.is_dir() or "__pycache__" in path.parts:
            continue
        target = package / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.suffix == ".py" else None
        if text is not None:
            if installed != version:
                text = text.replace(installed, version)
            if path.name == "__init__.py" and path.parent == source:
                text = text.rstrip("\n") + '\n__version__ = "%s"\n' % version
            target.write_text(text, encoding="utf-8")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    (destination / "pyproject.toml").write_text(
        "[build-system]\n"
        "requires = []\n"
        'build-backend = "_build_backend"\n'
        'backend-path = ["."]\n'
        "\n"
        "[project]\n"
        'name = "sdk"\n'
        'version = "%s"\n'
        'description = "Forgel daemon API SDK"\n'
        'requires-python = ">=3.11"\n' % version,
        encoding="utf-8",
    )
    (destination / "_build_backend.py").write_text(SDK_BACKEND, encoding="utf-8")
    return destination


def _release_tarball(root: Path, name: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            arcname = name + "/" + path.relative_to(root).as_posix()
            data = path.read_bytes()
            info = tarfile.TarInfo(arcname)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _serve_sdk(payload: bytes, tag: str = "v0.1.0"):
    requests = []
    release_path = "/releases/latest"
    tag_path = "/releases/tag/%s" % tag
    archive_path = "/archive/refs/tags/%s.tar.gz" % tag

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the HTTP method name
            requests.append(self.path)
            if self.path == release_path:
                self.send_response(302)
                self.send_header("Location", tag_path)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == tag_path:
                body = b"<html>release</html>"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == archive_path:
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_error(404)

        def log_message(self, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, requests, archive_path


def _write_broken_sdk(directory: Path, version: str) -> str:
    """A local SDK wheel that works only while staged, not once placed."""
    directory.mkdir(parents=True, exist_ok=True)
    wheel_path = directory / ("sdk-%s-py3-none-any.whl" % version)
    dist_info = "sdk-%s.dist-info" % version
    init = (
        "import pathlib\n"
        'if pathlib.Path(__file__).resolve().parent.parent.name != "sdk-site":\n'
        '    raise ImportError("the SDK cannot be loaded from this environment")\n'
        '__version__ = "%s"\n' % version
    )
    with zipfile.ZipFile(wheel_path, "w", zipfile.ZIP_DEFLATED) as wheel:
        wheel.writestr("sdk/__init__.py", init)
        wheel.writestr(
            dist_info + "/METADATA",
            "Metadata-Version: 2.1\n"
            "Name: sdk\n"
            "Version: %s\n"
            "Summary: Forgel daemon API SDK\n" % version,
        )
        wheel.writestr(
            dist_info + "/WHEEL",
            "Wheel-Version: 1.0\n"
            "Generator: forgel-code-tests\n"
            "Root-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
        )
        wheel.writestr(dist_info + "/RECORD", "")
    return str(wheel_path)


class SdkInstallationTest(EnvironmentCase):
    """The installation places a compatible released SDK beside the client."""

    def probe_sdk(self, environment: Path, env=None) -> str:
        """What the environment's own interpreter reports for the SDK version."""
        result = _run(
            [
                str(environment / "bin" / "python"),
                "-I",
                "-c",
                "import importlib.metadata, sdk; "
                "print(importlib.metadata.version('sdk')); print(sdk.__version__)",
            ],
            self.base,
            dict(self.env if env is None else env),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 2, result.stdout)
        return lines[0]

    def test_combined_install_places_sdk_in_the_shared_environment(self) -> None:
        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertTrue((self.shared_env / "bin" / "python").is_file())
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)
        site = self.client_site()
        self.assertTrue((site / "sdk" / "__init__.py").is_file())
        self.assertFalse(
            (self.prefix / "venv").exists(),
            "a second dependency environment was created beside the shared one",
        )
        self.assertIn(
            "SDK: sdk %s placed in %s" % (SDK_VERSION, self.shared_env),
            result.stdout,
        )
        self.assertEqual(self.probe_sdk(self.shared_env), SDK_VERSION)
        self.assertEqual(
            self.launcher_version(), "forgel-code %s" % _source_version()
        )

    def test_client_only_places_client_and_sdk_and_no_engine(self) -> None:
        result = self.install("--client-only")

        self.assertEqual(result.returncode, 0, self.report(result))
        environment = self.prefix / "venv"
        self.assertEqual(_installed_sdk_version(environment), SDK_VERSION)
        self.assertTrue((self.client_site(environment) / "sdk" / "__init__.py").is_file())
        self.assertFalse(
            self.engine_root.exists(),
            "a client-only installation created the engine's environment",
        )
        self.assertFalse(
            (environment / "bin" / "forgel").exists(),
            "a client-only installation placed an engine command",
        )
        self.assertNotIn(
            "forgel_stub_engine.py",
            [path.name for path in self.client_site(environment).iterdir()],
            "the SDK placement brought an engine component",
        )
        self.assertEqual(_sdk_dist_infos(environment), ["sdk-%s.dist-info" % SDK_VERSION])
        self.assertEqual(
            self.dist_infos(environment),
            ["forgel_code-%s.dist-info" % _source_version()],
        )
        self.assertIn(
            "SDK: sdk %s placed in %s" % (SDK_VERSION, environment),
            result.stdout,
        )

    def test_the_installed_client_resolves_sdk_only_from_the_owned_environment(
        self,
    ) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        broken = self.base / "poison-sdk"
        (broken / "sdk").mkdir(parents=True)
        (broken / "sdk" / "__init__.py").write_text(
            "raise SystemExit('the shared SDK location was used')\n",
            encoding="utf-8",
        )
        user_base = self.base / "user-base"
        user_site = user_base / "lib" / "python"
        (user_site / "sdk").mkdir(parents=True)
        (user_site / "sdk" / "__init__.py").write_text(
            "raise SystemExit('the user SDK location was used')\n",
            encoding="utf-8",
        )
        env = dict(self.env)
        env["PYTHONPATH"] = str(broken)
        env["PYTHONUSERBASE"] = str(user_base)
        env["PYTHONHOME"] = str(self.base / "no-python-home")
        env["PATH"] = "/usr/bin:/bin"

        completed = self.run_launcher("--version", env=env)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("forgel-code %s" % _source_version(), completed.stdout)
        self.assertNotIn("shared SDK location", completed.stderr)
        self.assertNotIn("user SDK location", completed.stderr)
        self.assertEqual(self.probe_sdk(self.shared_env), SDK_VERSION)

        # The environment is the only place the SDK comes from: without it the
        # installed client cannot reach any SDK the machine might carry.
        site = self.client_site()
        shutil.rmtree(site / "sdk")
        missing = self.run_launcher("--version", env=env)
        self.assertNotEqual(
            missing.returncode,
            0,
            "the installed client still ran without the SDK of its environment",
        )
        self.assertIn("sdk", (missing.stderr or "").lower())

    def test_local_sdk_copy_installs_with_no_network_access(self) -> None:
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = _local_sdk()
        dead_proxy = "http://127.0.0.1:9"
        for name in (
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        ):
            env[name] = dead_proxy
        for name in ("no_proxy", "NO_PROXY"):
            env.pop(name, None)

        result = _run(["sh", str(INSTALL_SH)], self.base, env)

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)
        self.assertIn(
            "SDK: sdk %s placed in %s" % (SDK_VERSION, self.shared_env),
            result.stdout,
        )
        completed = self.run_launcher("--version", env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.splitlines()[0],
            "forgel-code %s" % _source_version(),
        )

    def test_local_sdk_source_directory_installs_offline(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="forgel-code-local-sdk-"))
        self.addCleanup(shutil.rmtree, directory, True)
        source = _sdk_source_tree(directory / "sdk-source", SDK_VERSION)
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = str(source)
        dead_proxy = "http://127.0.0.1:9"
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            env[name] = dead_proxy
        for name in ("no_proxy", "NO_PROXY"):
            env.pop(name, None)

        result = _run(["sh", str(INSTALL_SH), "--client-only"], self.base, env)

        self.assertEqual(result.returncode, 0, self.report(result))
        environment = self.prefix / "venv"
        self.assertEqual(_installed_sdk_version(environment), SDK_VERSION)
        self.assertIn(
            "SDK: sdk %s placed in %s" % (SDK_VERSION, environment), result.stdout
        )
        completed = self.run_launcher("--version", env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_sdk_comes_from_the_released_source_not_a_default_branch(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="forgel-code-remote-sdk-"))
        self.addCleanup(shutil.rmtree, directory, True)
        tree = _sdk_source_tree(directory / "source", SDK_VERSION)
        payload = _release_tarball(tree, "released-sdk-tree-a1b2c3")
        server, requests, archive_path = _serve_sdk(payload, "v%s" % SDK_VERSION)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d" % server.server_address[1]
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = url
        for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy", "NO_PROXY"):
            env.pop(name, None)

        result = _run(["sh", str(INSTALL_SH), "--client-only"], self.base, env)

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertIn("/releases/latest", requests)
        self.assertIn(archive_path, requests)
        self.assertFalse(
            any("refs/heads" in path or path.endswith("main.tar.gz") for path in requests),
            "the SDK was fetched from a branch instead of a release: %s" % requests,
        )
        environment = self.prefix / "venv"
        self.assertEqual(_installed_sdk_version(environment), SDK_VERSION)
        self.assertEqual(
            self.run_launcher("--version").returncode,
            0,
            "the installed client does not run with the released SDK",
        )

    def test_unsatisfying_sdk_fails_and_keeps_the_previous_installation(self) -> None:
        source = self.private_source("1.2.3")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)

        _declare_sdk_requirement(source, "sdk>=9.9.9")
        failed = self.install()

        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertIn(
            "failed step: install the Forgel Code SDK into the installation's dependency environment",
            failed.stderr,
        )
        self.assertIn("required SDK version: sdk>=9.9.9", failed.stderr)
        self.assertIn("available SDK version: %s" % SDK_VERSION, failed.stderr)
        self.assertIn("what you can do:", failed.stderr)
        self.assert_no_version_reported(failed)
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the failed run changed the working installation",
        )
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)

    def test_unobtainable_sdk_fails_and_keeps_the_previous_installation(self) -> None:
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))

        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = str(self.base / "no-such-sdk")
        failed = _run(["sh", str(INSTALL_SH)], self.base, env)

        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertIn(
            "failed step: install the Forgel Code SDK into the installation's dependency environment",
            failed.stderr,
        )
        self.assertIn(
            "required SDK version: %s" % _declared_sdk_requirement(), failed.stderr
        )
        self.assertIn("available SDK version: none obtained", failed.stderr)
        self.assertIn("what you can do:", failed.stderr)
        self.assert_no_version_reported(failed)
        self.assertEqual(
            self.launcher_version(), "forgel-code %s" % _source_version()
        )
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)

    def test_failed_placement_restores_the_previous_client_and_sdk(self) -> None:
        source = self.private_source("1.2.3")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)

        _declare(source, "9.9.9")
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = _write_broken_sdk(
            self.base / "broken-sdk", "0.2.0"
        )
        failed = _run(["sh", str(INSTALL_SH)], self.base, env)

        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertIn("SDK", failed.stderr)
        self.assertIn("what you can do:", failed.stderr)
        self.assert_no_version_reported(failed)
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the failed SDK placement changed the working installation",
        )
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)
        self.assertEqual(_sdk_dist_infos(self.shared_env), ["sdk-%s.dist-info" % SDK_VERSION])

    def test_failed_placement_after_an_engine_replacement_restores_previous_sdk(
        self,
    ) -> None:
        source = self.private_source("1.2.3")
        self.offer("0.1.0")
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(self.launcher_version(), "forgel-code 1.2.3")
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)

        _declare(source, "9.9.9")
        self.offer("0.2.0")
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = _write_broken_sdk(
            self.base / "broken-sdk-replaced", "0.2.0"
        )
        failed = _run(["sh", str(INSTALL_SH)], self.base, env)

        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assert_no_version_reported(failed)
        self.assertEqual(
            self.launcher_version(),
            "forgel-code 1.2.3",
            "the previous client did not survive the engine replacement",
        )
        self.assertEqual(_installed_sdk_version(self.shared_env), SDK_VERSION)
        self.assertEqual(
            _sdk_dist_infos(self.shared_env), ["sdk-%s.dist-info" % SDK_VERSION]
        )
        self.assertEqual(self.probe_sdk(self.shared_env), SDK_VERSION)

    def test_repeat_keeps_one_sdk_and_update_replaces_it(self) -> None:
        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        self.assertEqual(_sdk_dist_infos(self.shared_env), ["sdk-%s.dist-info" % SDK_VERSION])

        second = self.install()
        self.assertEqual(second.returncode, 0, self.report(second))
        self.assertEqual(_sdk_dist_infos(self.shared_env), ["sdk-%s.dist-info" % SDK_VERSION])
        sdk_entries = sorted(
            path.name
            for path in self.client_site().iterdir()
            if path.name == "sdk" or path.name.startswith("sdk-")
        )
        self.assertEqual(sdk_entries, sorted(["sdk", "sdk-%s.dist-info" % SDK_VERSION]))
        self.assertEqual(self.launcher_version(), "forgel-code %s" % _source_version())

        source = self.private_source("2.0.0")
        _declare_sdk_requirement(source, "sdk>=0.2.0")
        env = dict(self.env)
        env["FORGEL_SDK_SOURCE"] = _local_sdk("0.2.0")
        updated = _run(["sh", str(INSTALL_SH)], self.base, env)

        self.assertEqual(updated.returncode, 0, self.report(updated))
        self.assertEqual(self.launcher_version(), "forgel-code 2.0.0")
        self.assertEqual(_installed_sdk_version(self.shared_env), "0.2.0")
        self.assertEqual(_sdk_dist_infos(self.shared_env), ["sdk-0.2.0.dist-info"])
        self.assertIn("SDK: sdk 0.2.0 placed in %s" % self.shared_env, updated.stdout)
        self.assertEqual(self.probe_sdk(self.shared_env), "0.2.0")

    def test_removing_a_client_installed_alone_removes_sdk_with_its_environment(
        self,
    ) -> None:
        result = self.install("--client-only")
        self.assertEqual(result.returncode, 0, self.report(result))
        environment = self.prefix / "venv"
        self.assertEqual(_installed_sdk_version(environment), SDK_VERSION)
        kept = self.prefix / "conversations" / "place.jsonl"
        kept.parent.mkdir(parents=True)
        kept.write_text('{"role": "owner", "text": "kept"}\n', encoding="utf-8")

        removed = self.install("--uninstall")

        self.assertEqual(removed.returncode, 0, self.report(removed))
        self.assertFalse(environment.exists(), "the client-owned environment stayed")
        self.assertFalse(self.launcher.exists(), "the launcher stayed")
        self.assertTrue(kept.is_file(), "the owner's project data was removed")

    def test_removing_a_combined_client_keeps_the_engine_working(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, self.report(result))

        removed = self.install("--uninstall")

        self.assertEqual(removed.returncode, 0, self.report(removed))
        self.assertFalse(self.launcher.exists(), "the launcher stayed")
        self.assertEqual(
            self.engine_version(),
            _declared_minimum(),
            "the engine stopped working after the client was removed",
        )


if __name__ == "__main__":
    unittest.main()
