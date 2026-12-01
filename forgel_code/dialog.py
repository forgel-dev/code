"""The saved dialog of one project workspace.

The dialog is kept by the client, so a restart shows the conversation that came
before and the next message continues it. Entries are appended as they happen,
so a session that ends unexpectedly still leaves the part it showed. What is
written is what was shown: an entry is masked before it is stored, exactly as
it was masked before it reached the screen. Nothing is compacted or summarised.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .session import session_home


def workspace_key(workspace: str) -> str:
    """A stable file name for the dialog of one project workspace."""
    digest = hashlib.sha256(str(Path(workspace).resolve()).encode("utf-8"))
    return digest.hexdigest()[:16]


class Dialog:
    """The dialog of one project workspace, saved as one entry per line."""

    def __init__(
        self,
        workspace: Optional[str] = None,
        path: Optional[Path] = None,
    ) -> None:
        self.workspace = str(workspace if workspace is not None else os.getcwd())
        if path is not None:
            self.path = Path(path)
        else:
            self.path = (
                session_home() / "dialogs" / (workspace_key(self.workspace) + ".jsonl")
            )

    def load(self) -> List[Dict[str, Any]]:
        """The saved entries, in the order they were shown."""
        entries: List[Dict[str, Any]] = []
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return entries
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                # A half-written last line never hides the dialog before it.
                continue
            if isinstance(entry, dict) and entry.get("kind"):
                entries.append(entry)
        return entries

    def append(self, entry: Dict[str, Any]) -> None:
        """Save one entry; a dialog that cannot be written never stops work."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                handle.flush()
        except OSError:
            return
