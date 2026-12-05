"""Regression checks for scope, ranking and snapshot publication."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from app.index import build_index, get_chunk, search, state


DATA = Path(__file__).resolve().parents[1] / "data"
STAFF_SCOPE = {"tenant": "demo", "branch": "sz", "role": "staff", "as_of": "2026-11-23"}


class IndexTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "index.sqlite3"

    def test_lexical_build_is_repeatable(self):
        self.assertFalse(state(self.db)["ready"])
        metadata = build_index(self.db, DATA)
        self.assertTrue(metadata["ready"])
        self.assertGreater(metadata["chunk_count"], metadata["document_count"])
        self.assertEqual(state(self.db), metadata)
        self.assertEqual(build_index(self.db, DATA), metadata)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            search(self.db, **STAFF_SCOPE, question="分期手续费", method="vector")

    def test_cutover_excludes_old_document_on_effective_date(self):
        build_index(self.db, DATA)
        before = {**STAFF_SCOPE, "as_of": "2026-05-31"}
        after = {**STAFF_SCOPE, "as_of": "2026-06-01"}
        for scope, expected, rejected in ((before, "2025", "2026"), (after, "2026", "2025")):
            result = search(self.db, **scope, question="分期手续费", method="lexical", limit=1)
            self.assertEqual(result[0]["id"], f"installment-{expected}:installment_fee")
            self.assertIsNone(get_chunk(self.db, **scope, chunk_id=f"installment-{rejected}:installment_fee"))

    def test_branch_tenant_and_role_filter_precede_ranking_and_citation(self):
        build_index(self.db, DATA)
        for changes, expected in (({}, "ticket-sz"), ({"branch": "gz"}, "ticket-gz"),
                                  ({"tenant": "partner"}, "partner-ticket")):
            scope = {**STAFF_SCOPE, **changes}
            result = search(self.db, **scope, question="工单多久受理", method="lexical", limit=1)
            self.assertEqual(result[0]["id"], f"{expected}:ticket_response")
            self.assertIsNotNone(get_chunk(self.db, **scope, chunk_id=result[0]["id"]))
        self.assertIsNone(get_chunk(self.db, **STAFF_SCOPE, chunk_id="ticket-gz:ticket_response"))
        self.assertIsNone(get_chunk(self.db, **STAFF_SCOPE, chunk_id="partner-ticket:ticket_response"))
        self.assertIsNone(get_chunk(self.db, **STAFF_SCOPE, chunk_id="risk-operations:risk_manual"))
        risk_scope = {**STAFF_SCOPE, "role": "risk"}
        self.assertIsNotNone(get_chunk(self.db, **risk_scope, chunk_id="risk-operations:risk_manual"))

    def test_vector_and_hybrid_rank_only_visible_candidates(self):
        query = "无共同词项"
        query_inputs = []

        def fixture_embedding(texts):
            if texts == [query]:
                query_inputs.extend(texts)
            return [[1.0, 0.0] if text == query or "电子工单演练办法" in text else [0.0, 1.0]
                    for text in texts]

        metadata = build_index(self.db, DATA, fixture_embedding)
        self.assertEqual(metadata["vector_dimensions"], 2)
        for method in ("vector", "hybrid"):
            hits = search(self.db, **STAFF_SCOPE, question=query, method=method, embed=fixture_embedding)
            self.assertTrue(hits)
            self.assertTrue(all(hit["doc_id"] == "ticket-sz" for hit in hits))
        self.assertEqual(query_inputs, [query, query])

    def test_invalid_rebuild_keeps_prior_snapshot(self):
        editable_data = self.root / "data"
        shutil.copytree(DATA, editable_data)
        original = build_index(self.db, editable_data)
        with self.assertRaisesRegex(ValueError, "all-zero"):
            build_index(self.db, editable_data, lambda batch: [[0.0, 0.0] for _ in batch])
        self.assertEqual(state(self.db), original)

        manifest = editable_data / "corpus.json"
        docs = json.loads(manifest.read_text(encoding="utf-8"))
        matching_old = next(doc for doc in docs if doc["id"] == "installment-2025")
        matching_old["valid_until"] = "2026-06-02"
        manifest.write_text(json.dumps(docs, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "overlapping versions"):
            build_index(self.db, editable_data)
        self.assertEqual(state(self.db), original)
        self.assertIsNotNone(get_chunk(self.db, **STAFF_SCOPE, chunk_id="installment-2026:installment_fee"))

    def test_database_error_rolls_back_replacement(self):
        editable_data = self.root / "data"
        shutil.copytree(DATA, editable_data)
        original = build_index(self.db, editable_data)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""CREATE TRIGGER reject_chunk BEFORE INSERT ON chunks
                            BEGIN SELECT RAISE(ABORT, 'injected insert failure'); END""")
        source = editable_data / "documents" / "installment-2026.md"
        source.write_text(source.read_text(encoding="utf-8") + "\n修订说明。\n", encoding="utf-8")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected insert failure"):
            build_index(self.db, editable_data)
        self.assertEqual(state(self.db), original)
        self.assertIsNotNone(get_chunk(self.db, **STAFF_SCOPE, chunk_id="installment-2026:installment_fee"))
