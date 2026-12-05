from __future__ import annotations

import os
import unittest
from unittest import mock

from forgel_code.engine import Engine


class NoDaemonTest(unittest.TestCase):
    def test_the_opt_out_skips_the_engine_call(self) -> None:
        engine = Engine("forgel")
        with mock.patch.dict(
            os.environ, {"FORGEL_CODE_NO_DAEMON": "1"}, clear=False
        ), mock.patch.object(engine, "_run") as run:
            self.assertIsNone(engine.ensure_daemon())
        run.assert_not_called()

    def test_without_the_opt_out_the_engine_is_asked(self) -> None:
        engine = Engine("forgel")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            engine, "_run", return_value={"ok": True}
        ) as run:
            self.assertEqual(
                engine.ensure_daemon(), {"ok": True}
            )
        run.assert_called_once_with(["daemon", "--ensure"])


if __name__ == "__main__":
    unittest.main()
