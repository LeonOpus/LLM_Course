"""Exercise real HTTP routes against a disposable offline bank index."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import main
from app.index import build_index
from app.model_client import ModelClient, ModelUnavailable


class ApiTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        database = Path(temporary.name) / "bank.sqlite3"
        build_index(database, main.DATA_DIR)
        self.enterContext(patch.multiple(main, DB_PATH=database, MODEL=None))
        self.client = self.enterContext(TestClient(main.app))

    def session(self, account):
        response = self.client.post("/api/login", json={"account": account})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["account"]["id"], account)
        return {"Authorization": f"Bearer {response.json()['token']}"}

    def ask(self, headers, **fields):
        payload = {"question": "分期手续费是多少？", "as_of": "2026-11-23", "method": "lexical", **fields}
        return self.client.post("/api/ask", json=payload, headers=headers)

    def evidence(self, chunk_id, headers, as_of="2026-11-23"):
        return self.client.get(f"/api/evidence/{chunk_id}", params={"as_of": as_of}, headers=headers)

    def test_request_schema_and_authentication(self):
        unauthenticated = self.ask({})
        self.assertEqual(unauthenticated.status_code, 401)
        headers = self.session("sz_staff")
        for invalid in ({"question": "  "}, {"question": "甲" * 301}, {"method": "unknown"},
                        {"as_of": "2026-02-29"}, {"role": "risk"}, {"tenant": "partner"}):
            with self.subTest(invalid=list(invalid)):
                self.assertEqual(self.ask(headers, **invalid).status_code, 422)

    def test_sessions_reject_changed_account(self):
        headers = self.session("sz_staff")
        token = headers["Authorization"].replace("sz_staff.", "risk_officer.", 1)
        self.assertEqual(self.ask({"Authorization": token}).status_code, 401)
        self.assertEqual(self.client.get("/api/audit", headers={"Authorization": token}).status_code, 401)

    def test_query_and_citations_apply_effective_dates(self):
        headers = self.session("sz_staff")
        for query_date, allowed, unavailable, evidence_text in (
            ("2026-05-31", "installment-2025", "installment-2026", "7 演练点"),
            ("2026-06-01", "installment-2026", "installment-2025", "4 演练点"),
        ):
            with self.subTest(query_date=query_date):
                response = self.ask(headers, as_of=query_date)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["status"], "answered")
                self.assertIn(evidence_text, body["answer"])
                self.assertEqual([row["id"] for row in body["citations"]], [f"{allowed}:installment_fee"])
                citation = self.evidence(f"{allowed}:installment_fee", headers, query_date)
                self.assertEqual(citation.status_code, 200)
                self.assertEqual(citation.json(), body["citations"][0])
                self.assertEqual(self.evidence(f"{unavailable}:installment_fee", headers, query_date).status_code, 404)

    def test_tenant_branch_and_role_are_enforced(self):
        for account, expected, denied in (
            ("sz_staff", "ticket-sz", ["ticket-gz", "partner-ticket"]),
            ("gz_staff", "ticket-gz", ["ticket-sz", "partner-ticket"]),
            ("partner_staff", "partner-ticket", ["ticket-sz", "ticket-gz"]),
        ):
            with self.subTest(account=account):
                headers = self.session(account)
                response = self.ask(headers, question="工单多久受理？")
                self.assertEqual(response.status_code, 200, response.text)
                question = response.json()
                self.assertEqual(question["status"], "answered")
                self.assertEqual([row["id"] for row in question["citations"]], [f"{expected}:ticket_response"])
                for doc in denied:
                    self.assertEqual(self.evidence(f"{doc}:ticket_response", headers).status_code, 404)

        for account, expected_status in (("sz_staff", "refused"), ("risk_officer", "answered"),
                                         ("maintainer", "refused")):
            with self.subTest(account=account):
                headers = self.session(account)
                response = self.ask(headers, question="红灯复核需要谁确认？")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], expected_status)
                citation = self.evidence("risk-operations:risk_manual", headers)
                self.assertEqual(citation.status_code, 200 if expected_status == "answered" else 404)
                if expected_status == "refused":
                    self.assertFalse(response.json()["citations"])
                    self.assertNotIn("risk-operations", response.text)

    def test_audit_is_scoped_to_account_and_omits_question_text(self):
        owner = self.session("sz_staff")
        neighbor = self.session("gz_staff")
        response = self.ask(owner)
        self.assertEqual(response.status_code, 200, response.text)
        request_id = response.json()["request_id"]
        owner_log = self.client.get("/api/audit", headers=owner)
        neighbor_log = self.client.get("/api/audit", headers=neighbor)
        self.assertEqual(owner_log.status_code, 200)
        self.assertEqual(neighbor_log.status_code, 200)
        self.assertEqual([row["request_id"] for row in owner_log.json()["items"]], [request_id])
        self.assertNotIn("分期手续费", owner_log.text)
        self.assertEqual(neighbor_log.json()["items"], [])

    def test_ask_falls_back_to_lexical_without_model(self):
        headers = self.session("sz_staff")
        health = self.client.get("/api/health").json()
        self.assertEqual(health["methods"], ["lexical"])
        self.assertEqual(health["generator"], "extractive")
        for method in ("hybrid", "vector"):
            with self.subTest(method=method):
                response = self.ask(headers, method=method)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "answered")
                trace = response.json()["trace"]
                self.assertEqual(trace["requested_method"], method)
                self.assertEqual(trace["method"], "lexical")
                self.assertEqual(trace["fallback"], "embedding_unavailable")

    def test_generator_connection_failure_preserves_grounded_result(self):
        model = Mock(spec=ModelClient)
        model.generate.side_effect = ModelUnavailable("offline test")
        headers = self.session("sz_staff")
        with patch.object(main, "MODEL", model):
            response = self.ask(headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "answered")
        self.assertEqual(response.json()["trace"]["fallback"], "generator_unavailable")
        self.assertIn("4 演练点", response.json()["answer"])
        model.generate.assert_called_once()
