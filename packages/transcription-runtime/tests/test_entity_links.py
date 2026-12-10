"""What may become a backlink, and — mostly — what may not.

A wrong wikilink is the expensive kind of mistake here: it is invisible from
the note you are reading and only shows up in someone else's backlinks later,
so these tests lean hard on the refusals.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from transcription_queue import entity_links, note_targets

OBSIDIAN = note_targets.NoteTarget(
    id="t", label="t", kind="obsidian", location=Path("/vault"), dialect="obsidian",
)
PLAIN = note_targets.NoteTarget(
    id="p", label="p", kind="folder", location=Path("/vault"), dialect="plain",
)


def index(*names: str) -> entity_links.EntityIndex:
    return entity_links.EntityIndex.build(people=names)


class LinkifyTests(unittest.TestCase):
    def test_a_confirmed_person_mentioned_in_prose_gets_a_backlink(self):
        self.assertEqual(
            entity_links.linkify("李四 跟进定价", index("李四"), OBSIDIAN),
            "[[李四]] 跟进定价",
        )

    def test_the_longer_name_wins_so_a_sentence_is_not_misattributed(self):
        self.assertEqual(
            entity_links.linkify("张三丰说了", index("张三", "张三丰"), OBSIDIAN),
            "[[张三丰]]说了",
        )

    def test_an_ascii_name_inside_a_longer_word_is_not_a_mention(self):
        self.assertEqual(
            entity_links.linkify("Anniversary planning", index("Ann"), OBSIDIAN),
            "Anniversary planning",
        )

    def test_an_ascii_name_standing_alone_is_a_mention(self):
        self.assertEqual(
            entity_links.linkify("Ann will plan it", index("Ann"), OBSIDIAN),
            "[[Ann]] will plan it",
        )

    def test_only_the_first_mention_is_linked(self):
        self.assertEqual(
            entity_links.linkify("李四 问了李四", index("李四"), OBSIDIAN),
            "[[李四]] 问了李四",
        )

    def test_text_already_inside_a_wikilink_is_left_alone(self):
        self.assertEqual(
            entity_links.linkify("[[李四]] 又说", index("李四"), OBSIDIAN),
            "[[李四]] 又说",
        )

    def test_relinking_rendered_output_changes_nothing(self):
        once = entity_links.linkify("李四 和 王五 讨论", index("李四", "王五"), OBSIDIAN)
        self.assertEqual(entity_links.linkify(once, index("李四", "王五"), OBSIDIAN), once)

    def test_an_embed_is_protected_like_a_link(self):
        self.assertEqual(
            entity_links.linkify("![[李四.png]] 附图", index("李四"), OBSIDIAN),
            "![[李四.png]] 附图",
        )

    def test_a_dialect_without_wikilinks_is_left_untouched(self):
        self.assertEqual(
            entity_links.linkify("李四 跟进", index("李四"), PLAIN),
            "李四 跟进",
        )

    def test_an_empty_index_is_a_no_op(self):
        text = "李四 跟进"
        self.assertEqual(entity_links.linkify(text, index(), OBSIDIAN), text)

    def test_a_single_character_name_is_too_collision_prone_to_link(self):
        self.assertEqual(
            entity_links.linkify("说明一下", index("明"), OBSIDIAN),
            "说明一下",
        )

    def test_a_name_carrying_link_syntax_is_refused(self):
        for hostile in ("李[[四", "李|四", "李#四", "李]]四"):
            with self.subTest(hostile=hostile):
                self.assertEqual(
                    entity_links.linkify(f"{hostile} 跟进", index(hostile), OBSIDIAN),
                    f"{hostile} 跟进",
                )

    def test_several_people_are_each_linked_once(self):
        self.assertEqual(
            entity_links.linkify("李四 和 王五 讨论", index("李四", "王五"), OBSIDIAN),
            "[[李四]] 和 [[王五]] 讨论",
        )


class TopicDirectoryTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)

    def test_notes_in_the_configured_folder_become_link_targets(self):
        (self.root / "Projects").mkdir()
        (self.root / "Projects" / "定价改版.md").write_text("x", encoding="utf-8")
        (self.root / "Projects" / "notes.txt").write_text("x", encoding="utf-8")

        self.assertEqual(
            entity_links.topic_names(self.root, "Projects"), ("定价改版",),
        )

    def test_linking_is_off_until_a_folder_is_named(self):
        self.assertEqual(entity_links.topic_names(self.root, ""), ())

    def test_an_absolute_or_escaping_folder_is_refused_rather_than_repaired(self):
        for hostile in ("/etc", "../secrets", "Projects/../.."):
            with self.subTest(hostile=hostile):
                self.assertEqual(entity_links.topic_names(self.root, hostile), ())

    def test_a_folder_that_does_not_exist_yet_is_not_an_error(self):
        self.assertEqual(entity_links.topic_names(self.root, "Projects"), ())

    def test_a_topic_note_is_linked_from_prose(self):
        (self.root / "Projects").mkdir()
        (self.root / "Projects" / "定价改版.md").write_text("x", encoding="utf-8")
        built = entity_links.EntityIndex.build(
            topics=entity_links.topic_names(self.root, "Projects"),
        )

        self.assertEqual(
            entity_links.linkify("定价改版 下周评审", built, OBSIDIAN),
            "[[定价改版]] 下周评审",
        )

    def test_existing_links_in_this_note_are_reusable_only_when_the_target_exists(self):
        project = self.root / "Projects"
        project.mkdir()
        (project / "定价改版.md").write_text("# 定价改版\n", encoding="utf-8")
        text = "已有：[[Projects/定价改版|项目]]；不存在：[[Projects/凭空创建]]"

        targets = entity_links.existing_link_targets(self.root, text)

        self.assertEqual(
            targets,
            (entity_links.EntityReference("定价改版", "Projects/定价改版"),),
        )
        built = entity_links.EntityIndex.build(topics=targets)
        self.assertEqual(
            entity_links.linkify("定价改版 下周评审", built, OBSIDIAN),
            "[[Projects/定价改版]] 下周评审",
        )

    def test_existing_link_scan_refuses_traversal_and_does_not_guess_nested_basenames(self):
        nested = self.root / "Projects"
        nested.mkdir()
        (nested / "重名.md").write_text("# nested\n", encoding="utf-8")
        self.assertEqual(
            entity_links.existing_link_targets(
                self.root, "[[../逃逸]] [[重名]] [[Projects/重名]]",
            ),
            (entity_links.EntityReference("重名", "Projects/重名"),),
        )

    def test_existing_link_scan_excludes_embeds_and_preserves_dotted_note_names(self):
        (self.root / "Q3.md").write_text("# Q3\n", encoding="utf-8")
        (self.root / "Q3.2026.md").write_text("# Q3.2026\n", encoding="utf-8")

        self.assertEqual(
            entity_links.existing_link_targets(
                self.root,
                "![[Q3.pdf]] [[Q3.2026]]",
            ),
            (entity_links.EntityReference("Q3.2026", "Q3.2026"),),
        )


if __name__ == "__main__":
    unittest.main()
