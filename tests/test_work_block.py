"""The two-line block directly below the input window.

Under the framed input window sits a block of exactly two lines: the first names
the current project and the release with the stage it reached and how many of
its tasks are finished out of the total, the second names the current task with
the concrete stage it is at. The block follows what the engine reports, updates
in place without touching the dialogue, the typed text or the caret, states
plainly when no project is selected or nothing is under way, and keeps its two
rows at every window size.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, markup, screen  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.test_work_section import SectionCase, state  # noqa: E402

PROMPT = "forgel> "

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}

PROJECT = "project: acme"
BLOCK = [
    "project: acme · release: 0.16.0 · stage: coding · tasks: 1 of 3 finished",
    "task: t-2 write the docs · stage: coding",
]

# The escape that opens a row, so the colour of a drawn row can be read back.
OPENS = re.compile(r"\A\x1b\[([0-9;]+)m")


def colour_of(row: str) -> str:
    found = OPENS.match(row)
    return found.group(1) if found else ""


def composition(style: str = markup.RAW, block=None) -> screen.Composition:
    comp = screen.Composition(dict(LABELS), style)
    comp.set_work(["state: ready for the next message"], [PROJECT])
    comp.set_section(["in progress: t-2 write the docs"])
    comp.set_block(list(BLOCK if block is None else block))
    comp.add_owner("an earlier question")
    comp.add_answer()
    comp.append_text("an answer that was already written out")
    comp.finish(screen.DONE)
    return comp


def rows_of(display: Display) -> list:
    return ["".join(row).rstrip() for row in display.rows]


def window_bottom(rows: list) -> int:
    return max(
        index
        for index, row in enumerate(rows)
        if row.startswith(screen.INPUT_BOTTOM_LEFT) and row.endswith(
            screen.INPUT_BOTTOM_RIGHT
        )
    )


class BlockShapeTest(unittest.TestCase):
    """What the two lines say, and what they never say."""

    def test_the_two_lines_name_the_project_release_and_task_with_the_counts(
        self,
    ) -> None:
        rows = interactive.work_block(
            "acme",
            "en",
            release="0.16.0",
            stage="coding",
            entries=[
                {"id": "t-1", "state": "done", "title": "earlier work"},
                {"id": "t-2", "state": "running", "stage": "coding",
                 "title": "write the docs"},
                {"id": "t-3", "state": "ready", "title": "the next work"},
            ],
            task={"id": "t-2", "state": "running", "stage": "coding",
                  "title": "write the docs"},
        )
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("project: acme", rows[0])
        self.assertIn("release: 0.16.0", rows[0])
        self.assertIn("stage: coding", rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])
        self.assertIn("task: t-2 write the docs", rows[1])
        self.assertIn("stage: coding", rows[1])

    def test_the_same_stage_reads_the_same_way_on_both_lines(self) -> None:
        rows = interactive.work_block(
            "acme",
            "en",
            release="0.16.0",
            stage="quality_verification",
            entries=[{"id": "t-1", "state": "running", "stage": "review",
                      "title": "the work"}],
            task={"id": "t-1", "state": "running", "stage": "review",
                  "title": "the work"},
        )
        self.assertIn("stage: quality verification", rows[0])
        self.assertIn("stage: review", rows[1])

    def test_nothing_under_way_is_stated_plainly_and_nothing_stale_stays(
        self,
    ) -> None:
        rows = interactive.work_block("acme", "en")
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual(rows[0], "project: acme · no release under way")
        self.assertEqual(rows[1], "no task under way")
        self.assertNotIn("stage", "\n".join(rows))
        self.assertNotIn("tasks:", "\n".join(rows))

    def test_a_stage_and_a_count_the_engine_did_not_report_are_never_stated(
        self,
    ) -> None:
        rows = interactive.work_block(
            "acme",
            "en",
            release="0.16.0",
            entries=[],
            task={"id": "t-1", "title": "the running work"},
        )
        self.assertIn("release: 0.16.0", rows[0])
        self.assertNotIn("stage", rows[0])
        self.assertNotIn("tasks:", rows[0])
        self.assertIn("task: t-1 the running work", rows[1])
        self.assertNotIn("stage", rows[1])

    def test_no_project_is_stated_and_no_other_projects_work_is_named(self) -> None:
        rows = interactive.work_block(
            "",
            "en",
            release="0.16.0",
            stage="coding",
            entries=[{"id": "t-1", "state": "done"}],
            task={"id": "t-1", "state": "running", "title": "another task"},
        )
        self.assertEqual(len(rows), 2, rows)
        # Both rows keep their own label, so the block reads the same way with
        # no project set as with one, and each row states plainly that no
        # project is set.
        self.assertTrue(rows[0].startswith("project: "), rows[0])
        self.assertTrue(rows[1].startswith("no task"), rows[1])
        for row in rows:
            self.assertIn("no project is set", row)
            self.assertNotIn("acme", row)
            self.assertNotIn("0.16.0", row)
            self.assertNotIn("coding", row)
            self.assertNotIn("t-1", row)

    def test_a_project_that_could_not_be_determined_is_stated_as_such(self) -> None:
        rows = interactive.work_block("", "en", unknown=True)
        self.assertEqual(len(rows), 2, rows)
        self.assertTrue(rows[0].startswith("project: "), rows[0])
        self.assertTrue(rows[1].startswith("no task"), rows[1])
        for row in rows:
            self.assertIn("the active project could not be determined", row)

    def test_the_counts_are_the_named_releases_own_counts(self) -> None:
        rows = interactive.work_block(
            "acme",
            "en",
            release="0.16.0",
            stage="coding",
            entries=[
                {"id": "t-1", "state": "done"},
                {"id": "t-2", "state": "done"},
                {"id": "t-3", "state": "done"},
            ],
            task={"id": "t-4", "state": "running", "stage": "coding"},
            finished=1,
            total=4,
        )
        self.assertIn("tasks: 1 of 4 finished", rows[0])
        self.assertNotIn("tasks: 3 of 3 finished", rows[0])

    def test_a_failed_blocked_or_paused_task_is_never_the_current_task(self) -> None:
        for state in ("failed", "blocked", "paused", "done", "ready"):
            task = {"id": "t-1", "state": state, "title": "the work"}
            self.assertIsNone(
                interactive.current_task_entry([task], key="t-1"),
                state,
            )
        running = {"id": "t-2", "state": "running", "stage": "coding"}
        failed = {"id": "t-1", "state": "failed"}
        self.assertEqual(
            interactive.current_task_entry([failed, running], key="t-1"),
            running,
        )
        review = {"id": "t-5", "state": "review", "stage": "review"}
        self.assertEqual(interactive.current_task_entry([review]), review)
        # A task the feed names but the engine states nothing about is not
        # named as the work in progress.
        self.assertIsNone(
            interactive.current_task_entry(
                [{"id": "t-3", "title": "unstated"}], key="t-3"
            )
        )

    def test_a_coarse_state_is_never_shown_as_the_task_stage(self) -> None:
        for state in ("failed", "blocked", "paused", "running"):
            self.assertEqual(
                interactive.task_stage({"id": "t-1", "state": state}), ""
            )
        rows = interactive.work_block(
            "acme",
            "en",
            release="0.16.0",
            stage="review",
            entries=[{"id": "t-1", "state": "running", "title": "the work"}],
            task={"id": "t-1", "state": "running", "title": "the work"},
        )
        self.assertIn("task: t-1 the work", rows[1])
        self.assertNotIn("stage", rows[1])

    def test_a_release_reads_the_same_way_from_status_and_snapshot(self) -> None:
        identifier = "20261227170451_make-forgel-code-and-the-engine-report-w"
        title = "Make Forgel Code report work"
        record = {"id": identifier, "title": title, "state": "running"}
        self.assertEqual(
            interactive.release_name({"release": record}), title
        )
        self.assertEqual(
            interactive.feed_release_name(
                {
                    "release": identifier,
                    "releases": [
                        {"id": identifier, "title": title, "status": "running"}
                    ],
                }
            ),
            title,
        )

    def test_the_block_speaks_the_owners_language(self) -> None:
        for lang in ("en", "ru", "fr", "es"):
            rows = interactive.work_block(
                "acme",
                lang,
                release="0.16.0",
                stage="coding",
                entries=[{"id": "t-1", "state": "done"}],
                task={"id": "t-2", "state": "running", "stage": "coding"},
            )
            self.assertEqual(len(rows), 2, (lang, rows))
            self.assertIn("acme", rows[0])
            self.assertIn("0.16.0", rows[0])
            self.assertTrue(
                all(not row.startswith("project:") for row in rows)
                or lang == "en",
                (lang, rows),
            )
        russian = interactive.work_block("acme", "ru")
        self.assertNotIn("no release under way", russian[0])
        self.assertIn("проект", russian[0])

    def test_the_stages_read_as_ordinary_words(self) -> None:
        self.assertEqual(interactive.stage_wording("execution", "en"), "carrying out the work")
        self.assertEqual(interactive.stage_wording("verification", "en"), "quality verification")
        self.assertEqual(interactive.stage_wording("audit", "en"), "auditing the release")
        self.assertEqual(interactive.stage_wording("requirements", "en"), "writing the requirements")
        # A stage the client does not know still reads as words, never as a code.
        self.assertEqual(
            interactive.stage_wording("a_new_stage", "en"), "a new stage"
        )
        # The engine's own wording passes through unchanged.
        self.assertEqual(
            interactive.stage_wording("implementing the change", "en"),
            "implementing the change",
        )
        rows = interactive.work_block(
            "acme",
            "ru",
            release="0.16.0",
            stage="execution",
            entries=[{"id": "t-1", "state": "running", "task_stage": "review"}],
            task={"id": "t-1", "state": "running", "task_stage": "review"},
        )
        self.assertIn("выполнение работы", rows[0])
        self.assertIn("рецензирование", rows[1])
        self.assertNotIn("execution", "\n".join(rows))
        self.assertNotIn("review", "\n".join(rows))

    def test_a_snapshot_and_progress_report_carry_the_stage_in_its_own_field(
        self,
    ) -> None:
        snapshot = {
            "event": "snapshot",
            "project": "acme",
            "stage": "running",
            "release_stage": "execution",
            "release": "0.16.0",
            "tasks": [
                {
                    "id": "t-1",
                    "status": "running",
                    "task_stage": "verification",
                    "title": "the work",
                }
            ],
        }
        self.assertEqual(interactive.feed_stage(snapshot), (True, "execution"))
        release_progress = {
            "event": "progress",
            "project": "acme",
            "work": "release",
            "stage": "running",
            "release_stage": "audit",
        }
        self.assertEqual(interactive.feed_stage(release_progress), (True, "audit"))
        # A report of a task never moves the release stage.
        task_progress = {
            "event": "progress",
            "project": "acme",
            "work": "task",
            "id": "t-1",
            "stage": "review",
            "task_stage": "review",
        }
        self.assertEqual(interactive.feed_stage(task_progress), (False, None))
        entry = interactive.feed_progress_task(task_progress)
        self.assertEqual(entry.get("status"), "review")
        self.assertEqual(entry.get("task_stage"), "review")
        self.assertEqual(interactive.task_stage(entry), "review")
        self.assertEqual(interactive.task_stage(snapshot["tasks"][0]), "verification")
        # A report that states no concrete stage leaves the release stage alone.
        self.assertEqual(
            interactive.feed_stage(
                {"event": "progress", "work": "release", "stage": "running"}
            ),
            (False, None),
        )


class BlockScreenTest(unittest.TestCase):
    """Where the block stands, and how it reads on every surface."""

    def test_the_block_holds_exactly_two_rows_directly_under_the_window(
        self,
    ) -> None:
        comp = composition()
        lines, _cursor = comp.frame(80, 20, "typed", PROMPT, 5)
        rows = [screen.STYLE.sub("", row) for row in lines]
        bottom = window_bottom(rows)
        self.assertEqual(rows[bottom + 1: bottom + 3], BLOCK)
        self.assertEqual(len(rows), bottom + 1 + screen.BLOCK_ROWS)

    def test_the_block_carries_a_colour_of_its_own(self) -> None:
        comp = composition(markup.COLOUR)
        lines, _cursor = comp.frame(80, 20, "typed", PROMPT, 5)
        bottom = window_bottom([screen.STYLE.sub("", row) for row in lines])
        block = lines[bottom + 1: bottom + 3]
        window = lines[bottom]
        self.assertEqual(colour_of(window), screen.REGION_CODES[screen.INPUT_REGION])
        for row in block:
            self.assertEqual(colour_of(row), screen.REGION_CODES[screen.BLOCK_REGION])
        colours = set(screen.REGION_CODES.values())
        self.assertNotIn(screen.REGION_CODES[screen.BLOCK_REGION], {
            screen.REGION_CODES[region]
            for region in (screen.PROJECT_REGION, screen.TASKS_REGION,
                           screen.WORK_REGION, screen.INPUT_REGION)
        })
        self.assertEqual(len(colours), 5)

    def test_without_colour_the_labels_keep_the_block_apart(self) -> None:
        comp = composition(markup.MARKUP)
        lines, _cursor = comp.frame(80, 20, "typed", PROMPT, 5)
        text = "\n".join(lines)
        self.assertNotIn("\x1b", text)
        rows = lines[window_bottom([screen.STYLE.sub("", row) for row in lines]) + 1:]
        self.assertEqual(len(rows), screen.BLOCK_ROWS)
        self.assertTrue(rows[0].startswith("project: "), rows[0])
        self.assertIn("release: ", rows[0])
        self.assertIn("stage: ", rows[0])
        self.assertTrue(rows[1].startswith("task: "), rows[1])
        self.assertIn(" · ", rows[0])

    def test_a_row_too_long_for_the_window_is_shortened_not_wrapped(self) -> None:
        comp = composition()
        lines, _cursor = comp.frame(34, 20, "", PROMPT, 0)
        rows = lines[window_bottom([screen.STYLE.sub("", row) for row in lines]) + 1:]
        self.assertEqual(len(rows), screen.BLOCK_ROWS)
        for row in rows:
            self.assertLessEqual(screen.visible_width(row), 34, row)
            self.assertTrue(row.endswith("…"), row)

    def test_the_block_keeps_its_two_rows_at_every_window_size(self) -> None:
        for width, height in ((80, 24), (60, 20), (40, 12), (30, 10), (24, 8),
                              (20, 6), (80, 6)):
            comp = composition()
            lines, cursor = comp.frame(width, height, "typed", PROMPT, 5)
            rows = [screen.STYLE.sub("", row) for row in lines]
            self.assertLessEqual(len(rows), height, (width, height, rows))
            for row in rows:
                self.assertLessEqual(screen.visible_width(row), width, row)
            bottoms = [
                index
                for index, row in enumerate(rows)
                if row.startswith(screen.INPUT_BOTTOM_LEFT)
                and row.endswith(screen.INPUT_BOTTOM_RIGHT)
            ]
            self.assertEqual(len(bottoms), 1, (width, height, rows))
            block = rows[bottoms[0] + 1:]
            self.assertEqual(len(block), screen.BLOCK_ROWS, (width, height, rows))
            for row in block:
                self.assertNotIn(screen.INPUT_SIDE, row)
                self.assertNotIn(screen.INPUT_TOP_LEFT, row)
            # The caret still rests inside the framed input window.
            self.assertGreater(cursor[0], bottoms[0] - 3, (width, height, rows))
            self.assertLess(cursor[0], bottoms[0], (width, height, rows))


class BlockUpdateTest(unittest.TestCase):
    """The block changes in place, and nothing else on the screen moves."""

    def painter(self, comp, columns=60, height=20):
        display = Display(columns, height)
        written: list = []
        painter = screen.ScreenPainter(
            lambda text: (written.append(text), display.write(text))[1],
            columns,
        )
        painter.paint(comp, columns, height, "half a message", PROMPT, 14)
        return display, painter, written

    def test_a_reported_change_replaces_the_two_rows_in_place(self) -> None:
        comp = composition()
        display, painter, written = self.painter(comp)
        before = rows_of(display)
        bottom = window_bottom(before)
        written.clear()

        comp.set_block(
            [
                "project: acme · release: 0.16.0 · stage: review · tasks: 2 of 3 finished",
                "task: t-3 review the release · stage: review",
            ]
        )
        painter.paint(comp, 60, 20, "half a message", PROMPT, 14)

        paint = "".join(written)
        after = rows_of(display)
        self.assertIn("t-3 review the release", "\n".join(after))
        self.assertEqual(len(after), len(before))
        self.assertEqual(after[:bottom + 1], before[:bottom + 1])
        self.assertNotIn("an earlier question", paint)
        self.assertNotIn("an answer that was already written", paint)
        self.assertNotIn("in progress: t-2 write the docs", paint)
        self.assertNotIn("half a message", paint)
        # The caret rests inside the input window it was typing in.
        self.assertGreater(display.row, window_bottom(after) - 2)
        self.assertLess(display.row, window_bottom(after))

    def test_a_report_that_says_the_same_writes_nothing(self) -> None:
        comp = composition()
        display, painter, written = self.painter(comp)
        before = rows_of(display)
        written.clear()

        comp.set_block(list(BLOCK))
        painter.paint(comp, 60, 20, "half a message", PROMPT, 14)

        self.assertEqual("".join(written), "")
        self.assertEqual(rows_of(display), before)

    def test_the_dialogue_and_the_typed_text_stay_after_a_block_update(
        self,
    ) -> None:
        comp = composition()
        display, painter, written = self.painter(comp)
        before = rows_of(display)
        written.clear()
        comp.set_block(["project: acme · no release under way", "no task under way"])
        painter.paint(comp, 60, 20, "half a message", PROMPT, 14)

        after = rows_of(display)
        dialogue = [
            row for row in before if row and screen.INPUT_SIDE not in row
        ]
        kept = [row for row in after if row and screen.INPUT_SIDE not in row]
        self.assertEqual(
            [row for row in kept if "release" not in row and "task" not in row],
            [row for row in dialogue if "release" not in row and "task" not in row],
        )
        self.assertIn("half a message", "\n".join(after))


class LiveBlockTest(SectionCase):
    """The session's block follows what the engine reports, with no action."""

    def block_rows(self) -> list:
        rows = [row.rstrip() for row in self.screen.text().split("\n")]
        bottom = window_bottom(rows)
        return rows[bottom + 1: bottom + 1 + screen.BLOCK_ROWS]

    def window_rows(self) -> list:
        rows = [row.rstrip() for row in self.screen.text().split("\n")]
        top = max(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        return rows[top: window_bottom(rows) + 1]

    def reported(self, tasks, stage=None, release=None):
        payload = state(tasks, release)
        if stage:
            payload["release"]["stage"] = stage
        return payload

    def test_the_block_names_the_project_release_stage_counts_and_task(
        self,
    ) -> None:
        self.open(
            self.reported(
                [
                    {"id": "t-1", "state": "done", "title": "earlier work"},
                    {"id": "t-2", "state": "running", "stage": "coding",
                     "title": "write the docs"},
                    {"id": "t-3", "state": "ready", "title": "the next work"},
                ],
                stage="coding",
            )
        )
        rows = self.block_rows()
        self.assertEqual(len(rows), screen.BLOCK_ROWS, rows)
        self.assertIn("project: acme", rows[0])
        self.assertIn("release: 0.4.0", rows[0])
        self.assertIn("stage: coding", rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])
        self.assertIn("task: t-2 write the docs", rows[1])
        self.assertIn("stage: coding", rows[1])

    def test_the_block_follows_the_work_with_no_action_of_the_owner(self) -> None:
        self.open(
            self.reported(
                [
                    {"id": "t-1", "state": "running", "stage": "coding",
                     "title": "write the docs"},
                    {"id": "t-2", "state": "ready", "title": "the next work"},
                ],
                stage="coding",
            )
        )
        rows_before = self.block_rows()
        self.assertIn("task: t-1 write the docs", rows_before[1])
        self.assertIn("tasks: 0 of 2 finished", rows_before[0])
        window_before = self.window_rows()

        # The engine reports the work moving: the task is now in review and
        # finished, the release stage moved on and the next task is running.
        self.set_state(
            self.reported(
                [
                    {"id": "t-1", "state": "done", "title": "write the docs"},
                    {"id": "t-2", "state": "running", "stage": "review",
                     "title": "the next work"},
                ],
                stage="review",
            )
        )
        self.read()

        rows_after = self.block_rows()
        self.assertEqual(len(rows_after), screen.BLOCK_ROWS)
        self.assertIn("stage: review", rows_after[0])
        self.assertIn("tasks: 1 of 2 finished", rows_after[0])
        self.assertIn("task: t-2 the next work", rows_after[1])
        self.assertIn("stage: review", rows_after[1])
        # The input window stays whole and where it was, the block sits in the
        # same two rows under it, and the work is stated once.
        self.assertEqual(self.window_rows(), window_before)
        shown = self.screen.text()
        self.assertEqual(shown.count("project: acme"), 2, shown)
        self.assertIn(PROMPT, shown)

    def test_a_repeated_report_leaves_the_screen_as_it_is(self) -> None:
        self.open(
            self.reported(
                [{"id": "t-1", "state": "running", "stage": "coding",
                  "title": "write the docs"}],
                stage="coding",
            )
        )
        before = self.screen.text()
        for _ in range(3):
            self.read()
            self.session.paint()
        self.assertEqual(self.screen.text(), before)
        self.assertIn("task: t-1 write the docs", self.block_rows()[1])

    def test_nothing_under_way_is_stated_and_nothing_stale_stays(self) -> None:
        self.open(
            self.reported(
                [{"id": "t-1", "state": "running", "stage": "coding",
                  "title": "write the docs"}],
                stage="coding",
            )
        )
        self.assertIn("stage: coding", self.block_rows()[0])

        self.set_state(
            {"ok": True, "tasks": [], "release": {"version": "0.4.0",
                                                  "state": "released"}}
        )
        self.read()

        rows = self.block_rows()
        self.assertEqual(len(rows), screen.BLOCK_ROWS, rows)
        self.assertIn("no release under way", rows[0])
        self.assertIn("no task under way", rows[1])
        self.assertNotIn("stage", "\n".join(rows))
        self.assertNotIn("coding", "\n".join(rows))
        self.assertNotIn("t-1", "\n".join(rows))

    def test_with_no_project_the_block_states_it_and_names_no_other_project(
        self,
    ) -> None:
        self.open(
            {
                "acme": self.reported(
                    [{"id": "t-1", "state": "running", "stage": "coding",
                      "title": "acme's work"}],
                    stage="coding",
                )
            },
            project=None,
        )
        rows = self.block_rows()
        self.assertEqual(len(rows), screen.BLOCK_ROWS, rows)
        self.assertTrue(rows[0].startswith("project: "), rows[0])
        self.assertTrue(rows[1].startswith("no task"), rows[1])
        for row in rows:
            self.assertIn("no project is set", row)
            self.assertNotIn("acme", row)
            self.assertNotIn("coding", row)
            self.assertNotIn("t-1", row)

    def test_switching_project_shows_the_new_projects_block(self) -> None:
        self.open(
            {
                "acme": self.reported(
                    [{"id": "a-1", "state": "running", "stage": "coding",
                      "title": "acme's task"},
                     {"id": "a-2", "state": "done", "title": "acme's finished"}],
                    stage="coding",
                    release={"version": "0.4.0", "state": "open"},
                ),
                "other": self.reported(
                    [{"id": "o-1", "state": "done", "title": "other's finished"},
                     {"id": "o-2", "state": "running", "stage": "review",
                      "title": "other's task"}],
                    stage="review",
                    release={"version": "0.5.0", "state": "open"},
                ),
            }
        )
        self.assertIn("release: 0.4.0", self.block_rows()[0])
        self.assertIn("task: a-1 acme's task", self.block_rows()[1])

        self.session.switch_project("other")
        self.read()

        rows = self.block_rows()
        self.assertEqual(len(rows), screen.BLOCK_ROWS, rows)
        self.assertIn("release: 0.5.0", rows[0])
        self.assertIn("stage: review", rows[0])
        self.assertIn("tasks: 1 of 2 finished", rows[0])
        self.assertIn("task: o-2 other's task", rows[1])
        shown = self.screen.text()
        self.assertNotIn("a-1", shown)
        self.assertNotIn("acme's task", shown)

    def test_the_counts_are_counted_over_the_current_releases_tasks(self) -> None:
        self.open(
            self.reported(
                [
                    {"id": "old-1", "state": "done", "release": "0.3.0",
                     "title": "old work"},
                    {"id": "old-2", "state": "done", "release": "0.3.0",
                     "title": "more old work"},
                    {"id": "t-1", "state": "done", "release": "0.4.0",
                     "title": "earlier work"},
                    {"id": "t-2", "state": "running", "stage": "coding",
                     "release": "0.4.0", "title": "write the docs"},
                    {"id": "t-3", "state": "ready", "release": "0.4.0",
                     "title": "the next work"},
                ],
                stage="coding",
            )
        )
        rows = self.block_rows()
        self.assertIn("tasks: 1 of 3 finished", rows[0])
        self.assertNotIn("3 of 5", rows[0])

    def test_the_reported_release_counts_are_used(self) -> None:
        self.open(
            self.reported(
                [
                    {"id": "old", "state": "done", "release": "0.3.0"},
                    {"id": "t-1", "state": "done", "release": "0.4.0"},
                    {"id": "t-2", "state": "running", "stage": "coding",
                     "release": "0.4.0", "title": "write the docs"},
                ],
                stage="coding",
                release={"version": "0.4.0", "state": "open",
                         "finished": 4, "total": 9},
            )
        )
        rows = self.block_rows()
        self.assertIn("tasks: 4 of 9 finished", rows[0])

    def test_idle_tasks_are_not_named_and_a_coarse_state_is_not_a_stage(
        self,
    ) -> None:
        self.open(
            self.reported(
                [
                    {"id": "t-1", "state": "failed", "title": "failed work"},
                    {"id": "t-2", "state": "blocked", "title": "blocked work"},
                    {"id": "t-3", "state": "paused", "title": "paused work"},
                ],
                stage="review",
            )
        )
        rows = self.block_rows()
        self.assertIn("no task under way", rows[1])
        for word in ("failed", "blocked", "paused", "t-1", "t-2", "t-3"):
            self.assertNotIn(word, "\n".join(rows))

        self.set_state(
            self.reported(
                [
                    {"id": "t-1", "state": "failed", "title": "failed work"},
                    {"id": "t-4", "state": "running", "title": "the running work"},
                ],
                stage="review",
            )
        )
        self.read()
        rows = self.block_rows()
        self.assertIn("task: t-4 the running work", rows[1])
        self.assertNotIn("stage", rows[1])
        self.assertNotIn("failed", rows[1])

    def test_the_release_name_and_counts_stay_stable_across_reports(self) -> None:
        identifier = "20261227170451_make-forgel-code-and-the-engine-report-w"
        title = "Report work"
        self.open(
            self.reported(
                [
                    {"id": "t-1", "state": "done", "release": identifier},
                    {"id": "t-2", "state": "running", "stage": "coding",
                     "release": identifier, "title": "write the docs"},
                    {"id": "t-3", "state": "ready", "release": identifier},
                ],
                stage="coding",
                release={"id": identifier, "title": title, "state": "open"},
            )
        )
        rows = self.block_rows()
        self.assertIn("release: " + title, rows[0])
        self.assertNotIn(identifier, rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])

        snapshot = {
            "project": "acme",
            "release": identifier,
            "releases": [
                {"id": identifier, "title": title, "status": "open",
                 "finished": 1, "total": 3}
            ],
            "tasks_finished": 1,
            "tasks_total": 3,
            "tasks": [
                {"id": "t-1", "status": "done", "release": identifier},
                {"id": "t-2", "status": "running", "task_stage": "coding",
                 "release": identifier, "title": "write the docs"},
                {"id": "t-3", "status": "ready", "release": identifier},
            ],
            "stage": "open",
            "release_stage": "coding",
        }
        self.session.apply_feed_snapshot(snapshot)
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        self.assertIn("release: " + title, rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])
        self.assertIn("stage: coding", rows[0])
        self.assertIn("stage: coding", rows[1])
        self.assertNotIn("stage: open", "\n".join(rows))

        self.session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "work": "release",
                "release": identifier,
                "id": identifier,
                "stage": "open",
                "release_stage": "review",
                "final": False,
            }
        )
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        self.assertIn("release: " + title, rows[0])
        self.assertNotIn(identifier, rows[0])
        self.assertIn("stage: review", rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])

    def test_while_a_request_runs_the_block_follows_the_reported_stages(
        self,
    ) -> None:
        self.size = (100, 20)
        identifier = "20261227170451_make-forgel-code-and-the-engine-report-w"
        title = "Report work"
        self.open(
            self.reported(
                [
                    {"id": "t-1", "state": "done", "release": identifier},
                    {"id": "t-2", "state": "running", "stage": "coding",
                     "release": identifier, "title": "write the docs"},
                    {"id": "t-3", "state": "ready", "release": identifier},
                ],
                stage="coding",
                release={"id": identifier, "title": title, "state": "open"},
            )
        )
        # A request of the owner's is in flight, so nothing beside the input
        # is read: the block follows the work the engine's own feed reports.
        self.session.active = True
        self.session.apply_feed_snapshot(
            {
                "event": "snapshot",
                "project": "acme",
                "name": "acme",
                "release": identifier,
                "releases": [
                    {"id": identifier, "title": title, "status": "running",
                     "finished": 1, "total": 3}
                ],
                "task": "t-2",
                "tasks": [
                    {"id": "t-1", "status": "done", "release": identifier},
                    {"id": "t-2", "status": "running", "task_stage": "coding",
                     "release": identifier, "title": "write the docs"},
                    {"id": "t-3", "status": "ready", "release": identifier},
                ],
                "stage": "running",
                "release_stage": "execution",
                "work": "task",
            }
        )
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        self.assertEqual(len(rows), screen.BLOCK_ROWS, rows)
        self.assertIn("release: " + title, rows[0])
        self.assertIn("stage: carrying out the work", rows[0])
        self.assertIn("tasks: 1 of 3 finished", rows[0])
        self.assertNotIn("running", "\n".join(rows))
        self.assertIn("task: t-2 write the docs", rows[1])
        self.assertIn("stage: coding", rows[1])

        # The task moves to verification while the request is still running.
        self.session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "work": "task",
                "release": identifier,
                "task": "t-2",
                "id": "t-2",
                "title": "write the docs",
                "stage": "running",
                "task_stage": "verification",
                "final": False,
            }
        )
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        # The task title the report names is the task's, never the project's.
        self.assertIn("project: acme", rows[0])
        self.assertNotIn("project: write the docs", rows[0])
        self.assertIn("task: t-2 write the docs", rows[1])
        self.assertIn("stage: quality verification", rows[1])
        self.assertNotIn("coding", rows[1])

        # The release moves on to its audit and one more of its tasks is
        # reported finished while the task is still running.
        self.session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "work": "release",
                "release": identifier,
                "id": identifier,
                "stage": "running",
                "release_stage": "audit",
                "tasks_finished": 2,
                "tasks_total": 3,
                "final": False,
            }
        )
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        self.assertIn("stage: auditing the release", rows[0])
        self.assertNotIn("carrying out the work", rows[0])
        self.assertIn("tasks: 2 of 3 finished", rows[0])
        self.assertNotIn("tasks: 1 of 3 finished", rows[0])
        self.assertIn("stage: quality verification", rows[1])

        # The task finishes: the lower line says nothing is under way and no
        # stage or name the task left stays on it.
        self.session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "work": "task",
                "release": identifier,
                "task": "t-2",
                "id": "t-2",
                "title": "write the docs",
                "stage": "done",
                "task_stage": "done",
                "final": True,
            }
        )
        self.session.sync_work()
        self.session.paint()
        rows = self.block_rows()
        self.assertIn("no task under way", rows[1])
        self.assertNotIn("t-2", rows[1])
        self.assertNotIn("quality verification", rows[1])


if __name__ == "__main__":
    unittest.main()
