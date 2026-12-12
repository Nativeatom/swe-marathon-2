"""Focused protected-mode tests using the verifier's exact helper bodies and private temporary trees."""

from __future__ import annotations

import ast
import errno
import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]


DIGEST_ROOT: list[Path] = []  # the tree a fixture's digests are taken from (setUp)


def digest_of(path: str, kind: str) -> str | None:
    """What app-manifest records as an entry's content: a file's sha256, a link's text's sha256."""
    if not DIGEST_ROOT or kind == "directory":
        return None
    target = DIGEST_ROOT[0] / path
    try:
        if kind == "link":
            return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
        return hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        return "0" * 64


def compact(record: dict) -> dict:
    """A fixture written as a list of entries by path, in app-manifest's inventory: one row per entry, parents first,
    naming each by its parent's row and its own name (a parent missing from the list gets a row number that cannot
    be one, as a damaged record would)."""
    if "entries" not in record or not isinstance(record["entries"], list):
        return record
    entries = sorted(record["entries"], key=lambda item: str(item.get("path")))
    rows, row_of = [], {}
    for item in entries:
        path = item.get("path")
        parent, _, name = str(path).rpartition("/")
        codes = {"file": "f", "directory": "d", "link": "l"}
        rows.append(
            [
                (row_of.get(parent, 10**9) if parent else -1),
                name,
                codes.get(item.get("type"), item.get("type")),
                item.get("mode"),
                item.get("size", 0),
                0.0,
                0.0,
                item["digest"]
                if "digest" in item
                else digest_of(str(path), str(item.get("type"))),
                0,
            ]
        )
        row_of.setdefault(str(path), len(rows) - 1)
    out = {key: value for key, value in record.items() if key != "entries"}
    out["inventory"] = {"format": "inventory-2", "rows": rows}
    return out


def helpers() -> SimpleNamespace:
    """Load only the count-and-mode helpers for this source-only check; skip the grader's entrypoint."""
    tree = ast.parse((TASK / "tests/verify.py").read_bytes())
    selected = {
        "EvaluationError",
        "arrived",
        "manifest_notes",
        "refused_receipt",
        "unique_record_fields",
        "invalid_record_constant",
        "restore_modes",
        "file_digest",
        "give_back_texts",
    }
    nodes = [
        n
        for n in tree.body
        if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in selected
    ]
    scope = {
        "os": os,
        "stat": stat,
        "json": json,
        "Path": Path,
        "MANIFEST_RECORD": ".manifest.json",
        "MANIFEST_MARK": ".manifest",
        "RECORD_LIMIT": 192 << 20,
        "INVENTORY_FORMAT": "inventory-2",
        "hashlib": hashlib,
        "DIGEST": __import__("re").compile(r"[0-9a-f]{64}"),
        "LINK_TEXT_MOST": 4095,
        "MARK_LIMIT": 1 << 20,
    }
    exec(compile(ast.Module(nodes, []), "exact-Goose-mode-helpers", "exec"), scope)  # noqa: S102 - trusted local verifier definitions selected above
    return SimpleNamespace(**scope)


class ModeReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create one receiver tree whose file already acquired different transport permissions."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        DIGEST_ROOT[:] = [self.root]
        self.func = helpers()
        self.helper = self.root / "helper"
        self.helper.write_bytes(b"x")
        self.helper.chmod(0o755)
        self.mark = self.root / ".manifest"
        self.mark.write_text("manifest 1 1\n")
        self.path = self.root / ".manifest.json"
        self.record = {
            "manifest": "manifest 1 1",
            "listing_complete": True,
            "prescan_complete": True,
            "entries": [{"path": "helper", "type": "file", "size": 1, "mode": 0o400}],
        }

    def store(self) -> None:
        """Write this fixture's current protected record into its temporary receiver tree."""
        self.path.write_text(json.dumps(compact(self.record)))

    def deploy(self) -> list[str]:
        """Run the actual pregrading count-and-restore call used by main; return its notes."""
        return self.func.manifest_notes(self.root, deploy=True)

    def test_success_and_refusal(self) -> None:
        """Restore a healthy helper, then allow an authentic refused mark without its optional record."""
        self.store()
        self.assertEqual(len(self.deploy()), 1)
        self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o400)
        self.path.unlink()
        self.helper.unlink()
        self.mark.write_text("refused\nits permissions could not be restored\n")
        self.assertEqual(
            self.deploy(), ["app-manifest: its permissions could not be restored"]
        )

    def test_a_name_in_hex_is_the_entry_of_that_name(self) -> None:
        """A name that is not plain printable ASCII is written as its bytes in hex, and names the same entry."""
        odd = self.root / 'h\u00e9"x'
        odd.write_bytes(b"x")
        odd.chmod(0o755)
        self.helper.unlink()
        name = os.fsencode(odd.name).hex()
        self.store()
        record = compact(self.record)
        record["inventory"]["rows"][0][1] = [name]
        record["inventory"]["rows"][0][7] = hashlib.sha256(odd.read_bytes()).hexdigest()
        self.path.write_text(json.dumps(record))
        self.assertEqual(len(self.deploy()), 1)
        self.assertEqual(stat.S_IMODE(odd.stat().st_mode), 0o400)

    def test_zero_entry_completed_delivery(self) -> None:
        """An empty accepted submission still needs the collector's complete, empty mode list."""
        self.helper.unlink()
        self.mark.write_text("manifest 0 0\n")
        with self.assertRaises(self.func.EvaluationError):
            self.deploy()
        self.record.update(manifest="manifest 0 0", entries=[])
        self.store()
        self.assertEqual(self.deploy(), [])

    def test_missing_malformed_partial(self) -> None:
        """Reject missing data, invalid JSON syntax/encoding, an incomplete list and false field types."""
        for raw in (
            None,
            b"{",
            b"\xff",
            b"[]",
            b'{"entries":1,"entries":[]}',
            json.dumps(compact(dict(self.record, entries=[]))).encode(),
            json.dumps(compact(dict(self.record, manifest="manifest 1 2"))).encode(),
            json.dumps(compact(dict(self.record, listing_complete=False))).encode(),
            json.dumps(compact(dict(self.record, prescan_complete=False))).encode(),
            json.dumps(
                compact(
                    dict(
                        self.record,
                        entries=[dict(self.record["entries"][0], mode=True)],
                    )
                )
            ).encode(),
            json.dumps(
                compact(
                    dict(self.record, entries=[dict(self.record["entries"][0], size=7)])
                )
            ).encode(),
            json.dumps(
                self.record
            ).encode(),  # the list of entries by path of earlier versions
            json.dumps(
                dict(
                    compact(self.record),
                    inventory={
                        "format": "inventory-1",
                        "rows": [[-1, ["2f"], "f", 0o400, 1, 0.0, 0.0, None, 0]],
                    },
                )
            ).encode(),  # a name in hex that holds a slash
            json.dumps(
                dict(
                    compact(self.record),
                    inventory={
                        "format": "inventory-1",
                        "rows": [[-1, ["zz"], "f", 0o400, 1, 0.0, 0.0, None, 0]],
                    },
                )
            ).encode(),  # a name in hex that is not hex
        ):
            with self.subTest(value=raw):
                if raw is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.path.write_bytes(raw)
                with self.assertRaises(self.func.EvaluationError):
                    self.deploy()
                self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o755)

    def test_restoration_eio(self) -> None:
        """An EIO from chmod becomes an evaluation error and retains the underlying cause."""
        self.store()
        with (
            patch.object(os, "chmod", side_effect=OSError(errno.EIO, "test I/O error")),
            self.assertRaises(self.func.EvaluationError) as raised,
        ):
            self.deploy()
        self.assertEqual(raised.exception.__cause__.errno, errno.EIO)

    def test_impossible_original_byte_counts(self) -> None:
        """Reject a mark outside the listed sizes even when the received tree has enough bytes."""
        (self.root / "transport").write_bytes(b"add")
        for payload, marked_bytes in ((b"x", 4), (b"four", 1)):
            with self.subTest(listed_size=len(payload), marked_bytes=marked_bytes):
                self.helper.chmod(0o755)
                self.helper.write_bytes(payload)
                self.record["entries"][0]["size"] = len(payload)
                header = f"manifest 1 {marked_bytes}"
                self.mark.write_text(header + "\n")
                self.record["manifest"] = header
                self.store()
                with self.assertRaisesRegex(self.func.EvaluationError, "Marked bytes"):
                    self.deploy()
                self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o755)

    def test_no_listed_regular_file_has_zero_original_bytes(self) -> None:
        """A directory's own st_size and an unlisted file cannot contribute original file bytes."""
        (self.root / "folder").mkdir(mode=0o755)
        self.record["entries"] = [
            {"path": "folder", "type": "directory", "mode": 0o755}
        ]
        for marked_bytes in (1, 0):
            with self.subTest(marked_bytes=marked_bytes):
                header = f"manifest 1 {marked_bytes}"
                self.mark.write_text(header + "\n")
                self.record["manifest"] = header
                self.store()
                if marked_bytes:
                    with self.assertRaisesRegex(
                        self.func.EvaluationError, "Marked bytes"
                    ):
                        self.deploy()
                else:
                    with self.assertRaisesRegex(
                        self.func.EvaluationError, "unrecorded path"
                    ):
                        self.deploy()

    def test_intact_and_split_original_hard_links(self) -> None:
        """Count an original four-byte inode once whether its receiver has one inode or two."""
        self.helper.write_bytes(b"four")
        alias = self.root / "alias"
        os.link(self.helper, alias)
        self.record["entries"][0]["size"] = 4
        self.record["entries"].append(dict(self.record["entries"][0], path="alias"))
        self.mark.write_text("manifest 2 4\n")
        self.record["manifest"] = "manifest 2 4"
        self.store()
        for split in (False, True):
            with self.subTest(split=split):
                if split:
                    alias.unlink()
                    alias.write_bytes(b"four")
                    alias.chmod(0o755)
                    self.helper.chmod(0o755)
                notes = self.deploy()
                self.assertEqual(self.helper.samefile(alias), not split)
                self.assertEqual(any("more arrived" in note for note in notes), split)
                for path in (self.helper, alias):
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)

    def test_directories_links_and_extra_transport_entry(self) -> None:
        """Restore a real directory and leave both a legitimate link and extra transport file alone."""
        folder = self.root / "dir"
        folder.mkdir(mode=0o755)
        (self.root / "alias").symlink_to("helper")
        (self.root / "added").write_text("extra")
        self.record["entries"].extend(
            [
                {"path": "dir", "type": "directory", "size": 999, "mode": 0o500},
                {"path": "alias", "type": "link", "mode": 0o777, "target": "helper"},
            ]
        )
        self.mark.write_text("manifest 3 1\n")
        self.record["manifest"] = "manifest 3 1"
        self.store()
        with self.assertRaisesRegex(self.func.EvaluationError, "unrecorded path"):
            self.deploy()
        (self.root / "added").unlink()
        self.deploy()
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o500)
        self.assertTrue((self.root / "alias").is_symlink())

    def test_duplicates_and_structural_mismatch(self) -> None:
        """Refuse ambiguous names and inconsistent paths/types before any required chmod."""
        (self.root / "b").mkdir()
        self.mark.write_text("manifest 2 1\n")
        self.record["manifest"] = "manifest 2 1"
        first = self.record["entries"][0]
        for second in (
            dict(first),
            {"path": "helper/child", "type": "file", "size": 0, "mode": 0o644},
            {"path": "b", "type": "file", "size": 0, "mode": 0o644},
            {"path": "../b", "type": "directory", "mode": 0o755},
        ):
            self.record["entries"] = [first, second]
            self.store()
            with (
                self.subTest(entry=second),
                self.assertRaises(self.func.EvaluationError),
            ):
                self.deploy()
            self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o755)


if __name__ == "__main__":
    unittest.main()
