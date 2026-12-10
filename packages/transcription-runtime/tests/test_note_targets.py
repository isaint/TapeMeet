"""Tests for pluggable note destinations.

Two things are being protected here. First, that a user can point AIMeetings at
a plain folder or one document they picked by hand and get correct, portable
Markdown. Second — and more important — that an existing install carrying only
``vault_root`` keeps producing byte-for-byte the note it produced before this
abstraction existed.
"""

import hashlib
import json
import os
import pathlib
import sqlite3
import tempfile
import unittest

from transcription_queue import note_targets, people_store
from transcription_queue.note_targets import NoteTarget, NoteTargetError
from transcription_queue.core import (
    PermanentError,
    QueueDB,
    ai_draft_markdown,
    ensure_meeting_note,
    fallback_note_relative,
    markdown,
    note_target_for,
    normalized_config,
    resolve_note,
)
from transcription_queue.templates import BUILTIN_TEMPLATES


def folder_target(root, **kwargs):
    payload = {"id": "notes", "kind": "folder", "location": str(root)}
    payload.update(kwargs)
    return note_targets.parse_target(payload)


class ParseTargetTests(unittest.TestCase):
    def test_defaults_are_a_plain_new_file_folder(self):
        target = folder_target("/tmp/x")
        self.assertEqual(target.kind, "folder")
        self.assertEqual(target.write_mode, "new_file")
        self.assertEqual(target.dialect, "plain")
        self.assertEqual(target.naming_template, note_targets.DEFAULT_NAMING)
        self.assertEqual(target.label, "notes")
        self.assertFalse(target.is_file_target)

    def test_obsidian_kind_defaults_to_obsidian_dialect(self):
        target = note_targets.parse_target(
            {"id": "v", "kind": "obsidian", "location": "/tmp/v"})
        self.assertEqual(target.dialect, "obsidian")

    def test_relative_location_resolves_against_base(self):
        target = note_targets.parse_target(
            {"id": "n", "location": "notes"}, base=pathlib.Path("/tmp/cfg"))
        self.assertTrue(target.location.is_absolute())
        self.assertEqual(target.location.name, "notes")

    def test_invalid_id_is_rejected(self):
        for bad in ("", "Has Upper", "../escape", "x" * 65):
            with self.assertRaises(NoteTargetError):
                note_targets.parse_target({"id": bad, "location": "/tmp/x"})

    def test_missing_location_is_rejected(self):
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target({"id": "n"})

    def test_merge_modes_require_a_file_target(self):
        for mode in sorted(note_targets.FILE_ONLY_MODES):
            with self.assertRaises(NoteTargetError):
                note_targets.parse_target(
                    {"id": "n", "kind": "folder", "location": "/tmp/x",
                     "write_mode": mode, "heading": "## H"})

    def test_file_target_cannot_create_new_files(self):
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "kind": "existing_file",
                 "location": "/tmp/x/journal.md", "write_mode": "new_file"})

    def test_file_target_must_be_markdown(self):
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "kind": "existing_file", "location": "/tmp/x/j.txt"})

    def test_file_target_defaults_to_append_and_roots_at_parent(self):
        target = note_targets.parse_target(
            {"id": "n", "kind": "existing_file", "location": "/tmp/x/j.md"})
        self.assertEqual(target.write_mode, "append")
        # abspath: on Windows a driveless "/tmp/x" is anchored to the current drive.
        self.assertEqual(target.root, pathlib.Path(os.path.abspath("/tmp/x")))
        self.assertTrue(target.is_file_target)

    def test_section_modes_require_a_heading(self):
        for mode in ("insert_under_heading", "replace_section"):
            with self.assertRaises(NoteTargetError):
                note_targets.parse_target(
                    {"id": "n", "kind": "existing_file",
                     "location": "/tmp/x/j.md", "write_mode": mode})

    def test_attachments_dir_must_be_a_single_name(self):
        for bad in ("a/b", "..", "..\\b"):
            with self.assertRaises(NoteTargetError):
                note_targets.parse_target(
                    {"id": "n", "location": "/tmp/x", "attachments_dir": bad})

    def test_unknown_axis_values_are_rejected(self):
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "location": "/tmp/x", "kind": "notion"})
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "location": "/tmp/x", "dialect": "orgmode"})
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "location": "/tmp/x", "write_mode": "yolo"})

    def test_backup_keep_must_be_a_non_negative_integer(self):
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "location": "/tmp/x", "backup_keep": -1})
        with self.assertRaises(NoteTargetError):
            note_targets.parse_target(
                {"id": "n", "location": "/tmp/x", "backup_keep": "many"})


class RegistryTests(unittest.TestCase):
    def test_legacy_vault_root_migrates_to_one_obsidian_target(self):
        registry = note_targets.target_registry({"vault_root": "/tmp/vault"})
        self.assertEqual(list(registry), ["default"])
        target = registry["default"]
        self.assertEqual(target.kind, "obsidian")
        self.assertEqual(target.dialect, "obsidian")
        self.assertEqual(target.write_mode, "new_file")
        self.assertEqual(target.location, pathlib.Path(os.path.abspath("/tmp/vault")))

    def test_no_configuration_is_an_error_not_a_guess(self):
        with self.assertRaises(NoteTargetError):
            note_targets.target_registry({})

    def test_duplicate_ids_are_rejected(self):
        config = {"note_targets": [
            {"id": "a", "location": "/tmp/one"},
            {"id": "a", "location": "/tmp/two"},
        ]}
        with self.assertRaises(NoteTargetError):
            note_targets.target_registry(config)

    def test_default_target_id_prefers_the_configured_value(self):
        config = {"note_targets": [
            {"id": "a", "location": "/tmp/one"},
            {"id": "b", "location": "/tmp/two"},
        ], "default_note_target": "b"}
        registry = note_targets.target_registry(config)
        self.assertEqual(note_targets.default_target_id(config, registry), "b")

    def test_unknown_default_is_an_error(self):
        config = {"note_targets": [{"id": "a", "location": "/tmp/one"}],
                  "default_note_target": "nope"}
        registry = note_targets.target_registry(config)
        with self.assertRaises(NoteTargetError):
            note_targets.default_target_id(config, registry)

    def test_resolve_target_rejects_an_unknown_request(self):
        config = {"note_targets": [{"id": "a", "location": "/tmp/one"}]}
        with self.assertRaises(NoteTargetError):
            note_targets.resolve_target(config, "b")

    def test_describe_exposes_targets_and_axes(self):
        described = note_targets.describe({"vault_root": "/tmp/vault"})
        self.assertEqual(described["default"], "default")
        self.assertEqual([t["id"] for t in described["targets"]], ["default"])
        self.assertEqual(described["kinds"], list(note_targets.KINDS))
        self.assertEqual(described["writeModes"], list(note_targets.WRITE_MODES))
        self.assertEqual(described["dialects"], list(note_targets.DIALECTS))


class WithLocationTests(unittest.TestCase):
    def test_picking_a_document_derives_a_file_target(self):
        target = folder_target("/tmp/notes")
        picked = note_targets.with_location(
            target, pathlib.Path("/tmp/notes/inbox/today.md"))
        self.assertEqual(picked.kind, "existing_file")
        self.assertEqual(picked.write_mode, "append")
        self.assertEqual(picked.root, pathlib.Path("/tmp/notes/inbox"))

    def test_an_explicit_merge_mode_survives_the_pick(self):
        target = note_targets.parse_target(
            {"id": "j", "kind": "existing_file", "location": "/tmp/n/j.md",
             "write_mode": "prepend"})
        picked = note_targets.with_location(target, pathlib.Path("/tmp/n/k.md"))
        self.assertEqual(picked.write_mode, "prepend")

    def test_non_markdown_pick_is_rejected(self):
        with self.assertRaises(NoteTargetError):
            note_targets.with_location(
                folder_target("/tmp/notes"), pathlib.Path("/tmp/notes/a.pdf"))


class NamingTests(unittest.TestCase):
    def test_template_fills_date_and_title(self):
        target = folder_target("/tmp/x")
        name = note_targets.render_name(
            target, {"date": "2026-07-22", "title": "Standup"})
        self.assertEqual(name, "2026-07-22 Standup.md")

    def test_a_path_traversal_title_becomes_a_file_name(self):
        target = folder_target("/tmp/x")
        name = note_targets.render_name(
            target, {"date": "2026-07-22", "title": "../../etc/passwd"})
        self.assertNotIn("/", name)
        self.assertNotIn("..", name)
        self.assertTrue(name.endswith(".md"))

    def test_custom_template_is_honoured(self):
        target = folder_target("/tmp/x", naming_template="Meeting-{title}")
        self.assertEqual(
            note_targets.render_name(target, {"title": "Q3"}), "Meeting-Q3.md")

    def test_empty_fields_fall_back_rather_than_producing_dot_md(self):
        target = folder_target("/tmp/x")
        name = note_targets.render_name(target, {})
        self.assertEqual(name, "会议录音.md")

    def test_safe_stem_strips_link_syntax(self):
        self.assertNotIn("[", note_targets.safe_stem("a[[b]]c"))


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.marker = note_targets.anchor("abc123")

    def file_target(self, mode, heading=""):
        payload = {"id": "j", "kind": "existing_file",
                   "location": "/tmp/n/j.md", "write_mode": mode}
        if heading:
            payload["heading"] = heading
        return note_targets.parse_target(payload)

    def test_append_adds_to_the_end(self):
        merged = note_targets.compose(
            "# Journal\n\nold\n", "new body", self.file_target("append"),
            self.marker)
        self.assertTrue(merged.startswith("# Journal\n\nold\n\n"))
        self.assertTrue(merged.rstrip("\n").endswith("new body"))

    def test_prepend_adds_to_the_front(self):
        merged = note_targets.compose(
            "# Journal\n\nold\n", "new body", self.file_target("prepend"),
            self.marker)
        self.assertTrue(merged.startswith(self.marker))
        self.assertTrue(merged.rstrip("\n").endswith("old"))

    def test_marker_makes_a_second_write_a_no_op(self):
        existing = f"old\n\n{self.marker}\n\nbody\n"
        self.assertIsNone(note_targets.compose(
            existing, "body", self.file_target("append"), self.marker))

    def test_empty_document_does_not_gain_leading_blank_lines(self):
        merged = note_targets.compose(
            "", "body", self.file_target("append"), "")
        self.assertEqual(merged, "body\n")

    def test_insert_under_heading_lands_inside_the_section(self):
        existing = "# Doc\n\n## Meetings\n\nprior\n\n## Other\n\ntail\n"
        merged = note_targets.compose(
            existing, "new body", self.file_target(
                "insert_under_heading", "## Meetings"), self.marker)
        meetings = merged.split("## Meetings", 1)[1].split("## Other", 1)[0]
        self.assertIn("prior", meetings)
        self.assertIn("new body", meetings)
        self.assertIn("tail", merged)
        self.assertLess(merged.index("new body"), merged.index("## Other"))

    def test_replace_section_drops_the_previous_body(self):
        existing = "# Doc\n\n## Meetings\n\nprior\n\n## Other\n\ntail\n"
        merged = note_targets.compose(
            existing, "new body", self.file_target(
                "replace_section", "## Meetings"), self.marker)
        self.assertNotIn("prior", merged)
        self.assertIn("new body", merged)
        self.assertIn("tail", merged)

    def test_missing_heading_is_created_rather_than_failing(self):
        merged = note_targets.compose(
            "# Doc\n\nbody\n", "new body",
            self.file_target("insert_under_heading", "## Meetings"),
            self.marker)
        self.assertIn("## Meetings", merged)
        self.assertIn("new body", merged)
        self.assertIn("body", merged)


class WriteNoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()
        self.doc = self.root / "journal.md"
        self.doc.write_text("# Journal\n\nold\n", encoding="utf-8")
        self.target = note_targets.parse_target(
            {"id": "j", "kind": "existing_file", "location": str(self.doc)})

    def test_write_appends_and_reports_a_digest(self):
        result = note_targets.write_note(
            self.doc, "meeting body", self.target,
            marker=note_targets.anchor("h1"))
        self.assertTrue(result["written"])
        self.assertFalse(result["conflict"])
        text = self.doc.read_text(encoding="utf-8")
        self.assertIn("meeting body", text)
        self.assertIn("old", text)
        self.assertEqual(result["digest"], note_targets.note_digest(self.doc))

    def test_second_write_of_the_same_recording_is_a_no_op(self):
        marker = note_targets.anchor("h1")
        note_targets.write_note(self.doc, "body", self.target, marker=marker)
        before = self.doc.read_text(encoding="utf-8")
        result = note_targets.write_note(
            self.doc, "body", self.target, marker=marker)
        self.assertFalse(result["written"])
        self.assertTrue(result["already"])
        self.assertEqual(self.doc.read_text(encoding="utf-8"), before)

    def test_previous_revision_is_backed_up(self):
        note_targets.write_note(self.doc, "body", self.target,
                                marker=note_targets.anchor("h1"))
        backups = list((self.root / ".aimeetings-backups").glob("*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertIn("old", backups[0].read_text(encoding="utf-8"))

    def test_backups_are_pruned_to_backup_keep(self):
        target = note_targets.parse_target(
            {"id": "j", "kind": "existing_file", "location": str(self.doc),
             "backup_keep": 2})
        for index in range(5):
            note_targets.write_note(self.doc, f"body {index}", target,
                                    marker=note_targets.anchor(f"h{index}"))
        backups = list((self.root / ".aimeetings-backups").glob("*.bak"))
        self.assertLessEqual(len(backups), 2)

    def test_backup_keep_zero_writes_no_backups(self):
        target = note_targets.parse_target(
            {"id": "j", "kind": "existing_file", "location": str(self.doc),
             "backup_keep": 0})
        note_targets.write_note(self.doc, "body", target,
                                marker=note_targets.anchor("h1"))
        self.assertFalse((self.root / ".aimeetings-backups").exists())

    def test_an_outside_edit_diverts_to_a_conflict_file(self):
        stale = note_targets.note_digest(self.doc)
        self.doc.write_text("# Journal\n\nhand edited\n", encoding="utf-8")
        result = note_targets.write_note(
            self.doc, "body", self.target, marker=note_targets.anchor("h1"),
            expected_digest=stale)
        self.assertTrue(result["conflict"])
        self.assertTrue(result["path"].endswith("journal.conflict.md"))
        self.assertIn("hand edited", self.doc.read_text(encoding="utf-8"))
        self.assertNotIn("body", self.doc.read_text(encoding="utf-8"))

    def test_a_matching_digest_writes_in_place(self):
        result = note_targets.write_note(
            self.doc, "body", self.target, marker=note_targets.anchor("h1"),
            expected_digest=note_targets.note_digest(self.doc))
        self.assertFalse(result["conflict"])
        self.assertIn("body", self.doc.read_text(encoding="utf-8"))

    def test_a_destination_outside_the_root_is_refused(self):
        with self.assertRaises(NoteTargetError):
            note_targets.write_note(
                self.root / ".." / "escape.md", "body", self.target)

    def test_no_partial_file_is_left_behind(self):
        note_targets.write_note(self.doc, "body", self.target)
        self.assertEqual(list(self.root.glob(".*.partial")), [])


class DialectTests(unittest.TestCase):
    def target(self, dialect):
        return folder_target("/tmp/x", dialect=dialect)

    def test_embed_transcludes_only_in_obsidian(self):
        self.assertEqual(
            note_targets.embed(self.target("obsidian"), "_a/x.md"), "![[_a/x.md]]")
        self.assertEqual(
            note_targets.embed(self.target("plain"), "_a/x.md"), "[x.md](_a/x.md)")
        self.assertEqual(
            note_targets.embed(self.target("logseq"), "_a/x.md"), "[x.md](_a/x.md)")

    def test_person_links_only_where_backlinks_exist(self):
        self.assertEqual(
            note_targets.person(self.target("obsidian"), "张三", linkable=True),
            "[[张三]]")
        self.assertEqual(
            note_targets.person(self.target("logseq"), "张三", linkable=True),
            "[[张三]]")
        self.assertEqual(
            note_targets.person(self.target("plain"), "张三", linkable=True), "张三")

    def test_an_unresolved_speaker_never_becomes_a_link(self):
        for dialect in note_targets.DIALECTS:
            self.assertEqual(
                note_targets.person(self.target(dialect), "Speaker A",
                                    linkable=False),
                "Speaker A")

    def test_task_uses_each_dialect_s_own_syntax(self):
        self.assertEqual(
            note_targets.task(self.target("obsidian"), "写方案", "张三", "2026-07-30"),
            "- [ ] 写方案 👤 张三 📅 2026-07-30")
        logseq = note_targets.task(
            self.target("logseq"), "写方案", "张三", "2026-07-30")
        self.assertTrue(logseq.startswith("- TODO 写方案"))
        self.assertIn("DEADLINE: <2026-07-30>", logseq)
        plain = note_targets.task(
            self.target("plain"), "写方案", "张三", "2026-07-30")
        self.assertTrue(plain.startswith("- [ ] 写方案"))
        self.assertNotIn("👤", plain)
        self.assertNotIn("📅", plain)

    def test_logseq_omits_a_placeholder_deadline(self):
        line = note_targets.task(self.target("logseq"), "写方案", "张三", "TBD")
        self.assertNotIn("DEADLINE", line)


class ConfigNormalisationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()

    def normalize(self, config):
        config.setdefault("state_dir", str(self.base / "state"))
        config.setdefault("intake", {"local": str(self.base / "intake" / "local"),
                                     "mobile": str(self.base / "intake" / "mobile")})
        path = self.base / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return normalized_config(path)

    def test_legacy_config_gains_a_migrated_target(self):
        config = self.normalize({"vault_root": str(self.base / "vault")})
        self.assertEqual(config["default_note_target"], "default")
        self.assertEqual([t["id"] for t in config["note_targets"]], ["default"])
        self.assertEqual(config["note_targets"][0]["dialect"], "obsidian")
        self.assertEqual(config["vault_root"], str(self.base / "vault"))

    def test_a_plain_folder_default_does_not_hijack_a_configured_vault(self):
        # A folder default must not repoint `vault_root`: the people store reads
        # person notes from the vault, and silently moving it would strand every
        # existing profile.
        config = self.normalize({
            "vault_root": str(self.base / "vault"),
            "note_targets": [{"id": "default", "kind": "folder",
                              "location": str(self.base / "notes")}]})
        self.assertEqual(config["default_note_target"], "default")
        self.assertEqual(config["note_targets"][0]["dialect"], "plain")
        self.assertEqual(config["vault_root"], str(self.base / "vault"))

    def test_intake_may_not_sit_inside_a_note_target(self):
        with self.assertRaises(ValueError):
            self.normalize({
                "note_targets": [{"id": "default", "kind": "folder",
                                  "location": str(self.base / "notes")}],
                "intake": {"local": str(self.base / "notes" / "in"),
                           "mobile": str(self.base / "intake" / "mobile")},
            })

    def test_connector_free_config_normalizes_without_a_vault(self):
        config = self.normalize({"note_targets": []})
        self.assertEqual(config["note_targets"], [])
        self.assertNotIn("vault_root", config)
        self.assertNotIn("default_note_target", config)

    def test_missing_connector_config_normalizes_to_an_empty_list(self):
        config = self.normalize({})
        self.assertEqual(config["note_targets"], [])
        self.assertNotIn("vault_root", config)


class NoteTargetForTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.notes = self.base / "notes"
        self.notes.mkdir()
        self.config = {"note_targets": [
            {"id": "default", "kind": "folder", "location": str(self.notes)},
            {"id": "vault", "kind": "obsidian", "location": str(self.base / "vault")},
        ]}

    def test_metadata_selects_a_configured_target(self):
        target = note_target_for(self.config, {"noteTargetId": "vault"})
        self.assertEqual(target.id, "vault")
        self.assertEqual(target.dialect, "obsidian")

    def test_absent_metadata_uses_the_default(self):
        self.assertEqual(note_target_for(self.config, {}).id, "default")

    def test_a_hand_picked_document_becomes_a_file_target(self):
        picked = self.notes / "today.md"
        picked.write_text("# Today\n", encoding="utf-8")
        target = note_target_for(self.config, {"notePath": str(picked)})
        self.assertTrue(target.is_file_target)
        self.assertEqual(target.location, picked)

    def test_a_relative_pick_resolves_inside_the_target(self):
        target = note_target_for(self.config, {"notePath": "inbox/today.md"})
        self.assertEqual(target.location, self.notes / "inbox" / "today.md")

    def test_an_unknown_target_is_a_permanent_error(self):
        with self.assertRaises(PermanentError):
            note_target_for(self.config, {"noteTargetId": "nope"})

    def test_a_non_markdown_pick_is_a_permanent_error(self):
        with self.assertRaises(PermanentError):
            note_target_for(self.config, {"notePath": "notes.pdf"})


class ResolveNoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()

    def test_a_picked_document_is_used_verbatim(self):
        picked = self.root / "today.md"
        picked.write_text("# Today\n", encoding="utf-8")
        target = note_targets.parse_target(
            {"id": "n", "kind": "existing_file", "location": str(picked)})
        meta = {"noteRelativePath": "somewhere/else.md"}
        self.assertEqual(resolve_note(target, meta, {}), picked)
        self.assertEqual(meta["noteRelativePath"], "today.md")

    def test_a_folder_target_derives_a_name_from_its_template(self):
        target = folder_target(self.root, naming_template="{title}")
        meta = {"title": "Standup"}
        note = resolve_note(target, meta, {"fallback_note_dir": "Inbox"})
        self.assertEqual(note, self.root / "Inbox" / "Standup.md")
        self.assertEqual(meta["noteRelativePath"], "Inbox/Standup.md")

    def test_a_bare_path_still_works(self):
        meta = {"startedAt": "2026-07-22T14:26:26Z", "title": "Standup"}
        note = resolve_note(self.root, meta, {})
        self.assertTrue(meta["noteRelativePath"].startswith("10 Inbox/"))
        self.assertTrue(note.name.endswith("Standup.md"))


class LegacyOutputRegressionTests(unittest.TestCase):
    """A ``vault_root``-only install must keep emitting the exact same bytes.

    These assertions are deliberately literal. If the abstraction ever changes
    the note an existing user gets, one of them fails rather than the change
    landing silently in someone's vault.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = pathlib.Path(self.tmp.name).resolve()

    def test_meeting_note_scaffold_is_unchanged(self):
        note = self.vault / "10 Inbox" / "2026-07-22 Standup.md"
        note.parent.mkdir(parents=True)
        ensure_meeting_note(note, {"startedAt": "2026-07-22T14:26:26Z"},
                            self.vault)
        self.assertEqual(note.read_text(encoding="utf-8"), (
            "---\n"
            'title: "2026-07-22 Standup"\n'
            'recorded_at: "2026-07-22T14:26:26Z"\n'
            "type: meeting\n"
            "source: AIMeetings\n"
            "---\n"
            "\n"
            "# 2026-07-22 Standup\n"
            "\n"
            "## 转录\n"
            "![[_attachments/2026-07-22 Standup.transcript.md]]\n"
            # No `## AI 纪要` here on purpose. The scaffold used to open one
            # and transclude the *unreviewed* sidecar, while the approval path
            # appended a second heading with the same content inlined -- so an
            # independently-recorded meeting ended up with two identically
            # named sections. The summary now has one writer: the
            # materializer's marker-delimited `summary` region.
        ))

    def test_calendar_metadata_is_published_without_attendee_emails(self):
        note = self.vault / "10 Inbox" / "Product Standup.md"
        note.parent.mkdir(parents=True)
        metadata = {
            "title": "Product Standup",
            "startedAt": "2026-07-22T14:26:26Z",
            "participants": ["Alice", "Bob"],
            "calendarEvent": {
                "eventIdentifier": "event-123",
                "title": "Product Standup",
                "startAt": "2026-07-22T14:30:00Z",
                "endAt": "2026-07-22T15:00:00Z",
                "participants": [{"name": "Alice", "email": "alice@example.com"}],
            },
        }
        ensure_meeting_note(note, metadata, self.vault)
        content = note.read_text(encoding="utf-8")
        self.assertIn('participants: ["Alice", "Bob"]', content)
        self.assertIn('calendar_event_id: "event-123"', content)
        self.assertIn('scheduled_start: "2026-07-22T14:30:00Z"', content)
        self.assertIn("![[_attachments/Product Standup.transcript.md]]", content)
        self.assertNotIn("alice@example.com", content)

        transcript = markdown(
            {"source_hash": "abc"},
            "local",
            metadata,
            [],
            {},
            "Transcript body",
        )
        self.assertIn('calendar_event: {"eventIdentifier": "event-123"', transcript)
        self.assertIn('participants: ["Alice", "Bob"]', transcript)
        self.assertNotIn("alice@example.com", transcript)

    def test_calendar_title_does_not_change_attachment_filenames(self):
        note = self.vault / "10 Inbox" / "2026-07-22 Product Standup.md"
        note.parent.mkdir(parents=True)
        ensure_meeting_note(note, {
            "title": "Product Standup",
            "startedAt": "2026-07-22T14:26:26Z",
        }, self.vault)
        content = note.read_text(encoding="utf-8")
        self.assertIn("# Product Standup", content)
        self.assertIn(
            "![[_attachments/2026-07-22 Product Standup.transcript.md]]",
            content,
        )

    def test_a_migrated_target_produces_the_same_scaffold(self):
        target = note_targets.resolve_target({"vault_root": str(self.vault)})
        migrated = self.vault / "migrated" / "note.md"
        migrated.parent.mkdir(parents=True)
        ensure_meeting_note(migrated, {"startedAt": "x"}, target)
        legacy = self.vault / "legacy" / "note.md"
        legacy.parent.mkdir(parents=True)
        ensure_meeting_note(legacy, {"startedAt": "x"}, self.vault)
        self.assertEqual(migrated.read_text(encoding="utf-8"),
                         legacy.read_text(encoding="utf-8"))
        self.assertIn("![[_attachments/note.transcript.md]]",
                      migrated.read_text(encoding="utf-8"))

    def test_an_existing_note_still_gets_its_transcript_embed(self):
        # A note can exist before the recording is published: the user started
        # the recording from it, or the meeting journal materialized its
        # sections first. The embed is written only by this scaffold, so
        # returning early published the transcript into `_attachments` and then
        # linked it from nowhere -- the user's transcript, invisible in the
        # note it belongs to.
        note = self.vault / "10 Inbox" / "Standup.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Standup\n\n我自己写的会前提纲。\n", encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        content = note.read_text(encoding="utf-8")
        self.assertIn("![[_attachments/Standup.transcript.md]]", content)
        self.assertIn("我自己写的会前提纲。", content)
        self.assertIn("# Standup", content)

    def test_the_transcript_embed_is_added_once(self):
        note = self.vault / "10 Inbox" / "Standup.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Standup\n", encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        once = note.read_text(encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        self.assertEqual(note.read_text(encoding="utf-8"), once)
        self.assertEqual(once.count("![[_attachments/Standup.transcript.md]]"), 1)

    def test_a_note_that_cannot_be_decoded_is_left_alone(self):
        # It may be a user document written by another tool in another
        # encoding. Adding a link is never worth destroying it.
        note = self.vault / "10 Inbox" / "Standup.md"
        note.parent.mkdir(parents=True)
        note.write_bytes(b"\xff\xfe not utf-8 \x00")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        self.assertEqual(note.read_bytes(), b"\xff\xfe not utf-8 \x00")

    def test_a_renamed_note_does_not_get_a_second_dangling_embed(self):
        # The embed is keyed on the note's stem, but the attachment it points
        # at is not renamed with the note. Keying strictly on the exact string
        # would append a *second* 转录 section pointing at a file that does not
        # exist — a broken link the user has to clean up by hand.
        note = self.vault / "10 Inbox" / "Renamed.md"
        note.parent.mkdir(parents=True)
        note.write_text(
            "# Renamed\n\n## 转录\n![[_attachments/Standup.transcript.md]]\n",
            encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        text = note.read_text(encoding="utf-8")
        self.assertEqual(text.count("## 转录"), 1)
        self.assertNotIn("Renamed.transcript.md", text)

    def test_a_note_linking_another_meetings_transcript_still_gets_its_own(self):
        # Cross-referencing another meeting's recording is a normal thing to do
        # in a note. It must not be mistaken for this note being served — that
        # would leave the user with no link to their own recording at all,
        # which is worse than the duplicate the loose match exists to prevent.
        note = self.vault / "10 Inbox" / "Standup.md"
        note.parent.mkdir(parents=True)
        note.write_text(
            "# Standup\n\n上次的录音见 [[_attachments/Kickoff.transcript.md]]。\n",
            encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        text = note.read_text(encoding="utf-8")
        self.assertIn("Standup.transcript.md", text)
        self.assertIn("Kickoff.transcript.md", text)

    def test_a_transcript_section_shown_in_a_code_block_is_not_the_real_one(self):
        # A note documenting this tool's own note format quotes the heading and
        # the embed. Reading that as "already served" would cost the user the
        # link to their actual recording.
        note = self.vault / "10 Inbox" / "Standup.md"
        note.parent.mkdir(parents=True)
        note.write_text(
            "# Standup\n\n## 我的笔记结构\n\n```markdown\n## 转录\n"
            "![[_attachments/Example.transcript.md]]\n```\n",
            encoding="utf-8")
        ensure_meeting_note(note, {"startedAt": "x"}, self.vault)
        self.assertIn("Standup.transcript.md", note.read_text(encoding="utf-8"))

    def test_fallback_note_relative_is_unchanged_without_a_target(self):
        rel = fallback_note_relative(
            {"startedAt": "2026-07-22T14:26:26Z", "title": "WeChat Call"}, {})
        self.assertTrue(rel.startswith("10 Inbox/2026-07-22 "))
        self.assertTrue(rel.endswith(" WeChat Call.md"))

    def test_ai_draft_tasks_keep_the_obsidian_markers(self):
        job = {"source_hash": "a", "transcript_hash": "b",
               "provider": "litellm", "model": "m"}
        content = json.dumps({"action_items": [
            {"task": "写方案", "owner": "Speaker A", "due": "2026-07-30"}]})
        markdown = ai_draft_markdown(job, content, BUILTIN_TEMPLATES["weekly"])
        self.assertIn("- [ ] 写方案 👤 Speaker A 📅 2026-07-30", markdown)
        self.assertNotIn("[[Speaker A]]", markdown)


class SummaryJobTargetTests(unittest.TestCase):
    """A queued draft must keep publishing where it was queued for.

    The target id is pinned into the row so that changing
    ``default_note_target`` after a recording cannot silently file an already
    queued meeting somewhere else.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()

    def open_db(self, name="db.sqlite3"):
        db = QueueDB(self.base / name)
        self.addCleanup(db.close)
        return db

    def queue_job(self, db):
        db.enqueue("a" * 64, "local", self.base / "m.json", {"metadata": {}})
        return db.conn.execute("SELECT id FROM jobs").fetchone()["id"]

    def test_the_target_id_is_stored_on_the_row(self):
        db = self.open_db()
        job_id = self.queue_job(db)
        self.assertTrue(db.enqueue_summary(
            job_id, "a" * 64, "10 Inbox/x.md", "b" * 64, "litellm", "m",
            "general", "journal"))
        row = db.summary_job(
            db.conn.execute("SELECT id FROM summary_jobs").fetchone()["id"])
        self.assertEqual(row["note_target"], "journal")

    def test_an_omitted_target_stays_empty_and_means_the_default(self):
        db = self.open_db()
        job_id = self.queue_job(db)
        db.enqueue_summary(job_id, "a" * 64, "10 Inbox/x.md", "b" * 64,
                           "litellm", "m")
        row = db.conn.execute("SELECT note_target FROM summary_jobs").fetchone()
        self.assertEqual(row["note_target"], "")

    def test_a_legacy_database_gains_the_column_without_losing_rows(self):
        legacy = self.base / "legacy.sqlite3"
        conn = sqlite3.connect(legacy)
        conn.execute("""CREATE TABLE summary_jobs (
            id INTEGER PRIMARY KEY, transcription_job_id INTEGER NOT NULL UNIQUE,
            source_hash TEXT NOT NULL, note_relative_path TEXT NOT NULL,
            transcript_hash TEXT NOT NULL, provider TEXT NOT NULL,
            model TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            available_at REAL NOT NULL DEFAULT 0, lease_owner TEXT,
            lease_until REAL, error TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        conn.execute(
            "INSERT INTO summary_jobs(transcription_job_id,source_hash,"
            "note_relative_path,transcript_hash,provider,model,created_at,"
            "updated_at) VALUES(1,'a','10 Inbox/old.md','b','litellm','m','t','t')")
        conn.commit()
        conn.close()
        db = self.open_db("legacy.sqlite3")
        columns = {r["name"]
                   for r in db.conn.execute("PRAGMA table_info(summary_jobs)")}
        self.assertIn("note_target", columns)
        row = db.conn.execute(
            "SELECT note_relative_path,note_target FROM summary_jobs").fetchone()
        self.assertEqual(row["note_relative_path"], "10 Inbox/old.md")
        # Pre-target drafts always went to the vault, i.e. the default target.
        self.assertEqual(row["note_target"], "")


class PeopleTargetTests(unittest.TestCase):
    """Person profiles must follow the default note target, and must keep
    emitting byte-identical Obsidian output for a legacy vault-only config."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()

    def test_legacy_vault_config_still_resolves_to_the_vault(self):
        config = {"vault_root": str(self.root)}
        self.assertEqual(people_store.people_target(config).root, self.root)
        self.assertEqual(people_store.vault_root(config), self.root)
        self.assertEqual(people_store.people_target(config).dialect, "obsidian")

    def test_folder_target_gives_people_a_root_instead_of_an_error(self):
        notes = self.root / "notes"
        notes.mkdir()
        config = {
            "note_targets": [{"id": "notes", "kind": "folder",
                              "location": str(notes)}],
            "default_note_target": "notes",
        }
        # The pre-target code raised "vault_root is not configured" here.
        self.assertEqual(people_store.people_target(config).root, notes)
        self.assertEqual(people_store.vault_root(config), notes)

    def test_config_without_any_destination_is_still_an_error(self):
        with self.assertRaises(PermanentError):
            people_store.people_target({})

    def test_obsidian_footprint_is_byte_identical(self):
        rows = [{"meeting": "2024-05-01 Sync", "note_path": "10 Inbox/a.md",
                 "spoken_seconds": 125.0, "viewpoints": 2}]
        expected = ("## 会议足迹\n\n"
                    "- [[2024-05-01 Sync]] · 发言 ≈2 分钟 · 观点 2 条")
        self.assertEqual(people_store.render_footprint(rows), expected)
        self.assertEqual(
            people_store.render_footprint(rows, note_targets.parse_target(
                {"id": "v", "kind": "obsidian", "location": str(self.root)})),
            expected)

    def test_plain_dialect_uses_real_markdown_links(self):
        target = folder_target(self.root)
        rows = [{"meeting": "2024-05-01 Sync", "note_path": "10 Inbox/a.md",
                 "utterances": 3}]
        text = people_store.render_footprint(rows, target)
        self.assertIn("- [2024-05-01 Sync](10 Inbox/a.md)", text)
        self.assertNotIn("[[", text)

    def test_plain_dialect_without_a_path_falls_back_to_the_title(self):
        target = folder_target(self.root)
        rows = [{"meeting": "2024-05-01 Sync", "utterances": 1}]
        text = people_store.render_footprint(rows, target)
        self.assertIn("- 2024-05-01 Sync ·", text)
        self.assertNotIn("[[", text)

    def test_last_meeting_frontmatter_follows_the_dialect(self):
        obsidian = people_store.apply_person_note_update(
            "---\nname: A\n---\n", voiceprint_ref=None, confirmed_count=None,
            last_meeting="Sync", footprint=None)
        self.assertIn('last_meeting: "[[Sync]]"', obsidian)
        plain = people_store.apply_person_note_update(
            "---\nname: A\n---\n", voiceprint_ref=None, confirmed_count=None,
            last_meeting="Sync", footprint=None,
            target=folder_target(self.root))
        self.assertIn('last_meeting: "Sync"', plain)

    def test_footprint_scan_follows_the_target_attachments_dir(self):
        target = folder_target(self.root, attachments_dir="files")
        note_dir = self.root / "10 Inbox"
        (note_dir / "files").mkdir(parents=True)
        (note_dir / "files" / "Sync.transcript.md").write_text(
            "---\nrecorded_at: 2024-05-01\n---\n\n**[[Aki]]:** hello\n",
            encoding="utf-8")
        rows = people_store.build_footprint(self.root, "Aki", target=target)
        self.assertEqual([row["meeting"] for row in rows], ["Sync"])
        # The default (_attachments) glob must not see it.
        self.assertEqual(people_store.build_footprint(self.root, "Aki"), [])


class BackupIntegrityTests(unittest.TestCase):
    """A ``.bak`` must never be trusted merely because it exists.

    ``backup()`` names each copy after the digest of the note it was taken
    from, so the file name is a certificate. A copy left truncated by an
    earlier crash keeps that name while its bytes hash to something else
    entirely, and the old existence test adopted it forever. Worse, the
    crashed write refreshed its mtime, so mtime-ordered pruning kept the
    damaged copy and evicted a healthy one.

    Everything here runs inside a temporary directory. No real vault, note or
    backup is ever touched.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()
        self.doc = self.root / "journal.md"
        self.doc.write_text("# Journal\n\nrevision one\n", encoding="utf-8")
        self.directory = self.root / ".aimeetings-backups"
        self.target = self._target(2)

    def _target(self, keep):
        return note_targets.parse_target(
            {"id": "j", "kind": "existing_file", "location": str(self.doc),
             "backup_keep": keep})

    def _backup_path(self, path):
        """Where ``backup()`` will place the copy of the current contents."""
        digest = note_targets.note_digest(path)[:12]
        return self.directory / f"{path.stem}.{digest}{path.suffix}.bak"

    def _token(self, item):
        """The truncated digest this file's own name certifies."""
        return item.name[len("journal."):-len(".md.bak")]

    def _certifies_its_contents(self, item):
        token = self._token(item)
        actual = hashlib.sha256(item.read_bytes()).hexdigest()
        return bool(token) and actual.startswith(token)

    def _revise(self, text):
        self.doc.write_text(text, encoding="utf-8")
        return note_targets.backup(self.doc, self.target)

    def test_a_truncated_backup_from_an_earlier_crash_is_repaired(self):
        copy = self._backup_path(self.doc)
        self.directory.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(b"truncated-by-a-crash")

        returned = note_targets.backup(self.doc, self.target)

        self.assertEqual(returned, copy)
        self.assertEqual(
            copy.read_bytes(), self.doc.read_bytes(),
            "a backup left truncated by an earlier crash was kept")
        self.assertTrue(
            self._certifies_its_contents(copy),
            "backup content does not hash to the digest in its own name")

    def test_a_healthy_backup_is_not_rewritten(self):
        first = note_targets.backup(self.doc, self.target)
        # Age it so a rewrite is visible whatever the filesystem's timestamp
        # granularity is.
        stat = first.stat()
        os.utime(first, (stat.st_atime - 120, stat.st_mtime - 120))
        untouched = first.stat().st_mtime_ns

        again = note_targets.backup(self.doc, self.target)

        self.assertEqual(again, first)
        self.assertEqual(
            first.stat().st_mtime_ns, untouched,
            "a healthy backup was rewritten needlessly")
        self.assertEqual(first.read_bytes(), self.doc.read_bytes())

    def test_pruning_evicts_a_corrupt_backup_before_a_healthy_one(self):
        # The backup_keep=2 reproduction from #46: three revisions, the oldest
        # backup left truncated by a crash that also refreshed its mtime.
        first = self._revise("# Journal\n\nrevision one\n")
        second = self._revise("# Journal\n\nrevision two\n")
        third = self._revise("# Journal\n\nrevision three\n")
        self.assertEqual(len({first, second, third}), 3)
        first.write_bytes(b"truncated-by-a-crash")

        note_targets.backup(self.doc, self.target)

        survivors = sorted(self.directory.glob("*.bak"))
        self.assertNotIn(
            first, survivors,
            "pruning kept the corrupt backup because its mtime was freshest")
        self.assertIn(
            second, survivors,
            "a healthy backup was deleted to make room for a corrupt one")
        self.assertIn(third, survivors)
        self.assertEqual(len(survivors), 2)
        for item in survivors:
            self.assertTrue(
                self._certifies_its_contents(item),
                f"{item.name} does not hash to the digest in its own name")

    def test_a_failed_write_leaves_the_previous_backup_intact(self):
        first = note_targets.backup(self.doc, self.target)
        preserved = first.read_bytes()
        self.doc.write_text("# Journal\n\nrevision two\n", encoding="utf-8")
        pending = self._backup_path(self.doc)

        real = note_targets._atomic_write_bytes

        def boom(data, destination):
            raise OSError("atomic write verification failed: size mismatch")

        note_targets._atomic_write_bytes = boom
        try:
            with self.assertRaises(OSError):
                note_targets.backup(self.doc, self.target)
        finally:
            note_targets._atomic_write_bytes = real

        self.assertTrue(first.is_file(), "the previous backup was destroyed")
        self.assertEqual(first.read_bytes(), preserved)
        self.assertFalse(
            pending.exists(),
            "a partial file was left at the final backup path")
        self.assertEqual(
            list(self.directory.glob("*.partial")), [],
            "a partial file survived the failed write")

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not authoritative on Windows")
    def test_a_private_note_is_not_backed_up_world_readable(self):
        os.chmod(self.doc, 0o600)

        copy = note_targets.backup(self.doc, self.target)

        self.assertEqual(
            copy.stat().st_mode & 0o777, 0o600,
            "the backup widened the permissions of a private note")

    def test_backup_keep_zero_and_a_missing_source_still_return_none(self):
        self.assertIsNone(note_targets.backup(self.doc, self._target(0)))
        self.assertFalse(self.directory.exists())
        self.assertIsNone(
            note_targets.backup(self.root / "absent.md", self.target))


if __name__ == "__main__":
    unittest.main()
