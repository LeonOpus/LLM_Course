import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from text2sql.evaluation import Bench, equivalent, extract_sql, run_query
from text2sql.fixtures import examples


class EvaluationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.corpus = examples()
        cls.bench = Bench([case for cases in cls.corpus.values() for case in cases], Path(cls.temp.name))

    def test_gold_and_schema_disjoint_split(self):
        split_schemas = [{case.schema for case in self.corpus[split]} for split in ("train", "dev", "test")]
        self.assertEqual(len(set.union(*split_schemas)), sum(map(len, split_schemas)))
        for case in self.bench.cases:
            with self.subTest(id=case.id):
                self.assertEqual(self.bench.grade(case, case.sql)["status"], "correct")

    def test_readonly_query(self):
        db = self.bench.fixtures["service"][0]
        with self.assertRaises(sqlite3.Error):
            run_query(db, "UPDATE support_requests SET priority='high'")
        with self.assertRaises(sqlite3.Error):
            run_query(db, "SELECT name FROM sqlite_schema")
        self.assertEqual(run_query(db, "SELECT COUNT(*) FROM support_requests"), (1, [(60,)]))

    def test_order_and_duplicate_rows(self):
        self.assertTrue(equivalent((1, [(3,), (1,)]), (1, [(1,), (3,)]), False))
        self.assertFalse(equivalent((1, [(3,), (1,)]), (1, [(1,), (3,)]), True))
        self.assertFalse(equivalent((1, [(1,)]), (1, [(1,), (1,)]), False))
        self.assertFalse(equivalent((2, []), (1, []), False))

    def test_cross_fixture_requires_both(self):
        case = self.corpus["test"][0]
        first, second = [rows[0][0] for _, rows in self.bench.gold[case.id]]
        self.assertNotEqual(first, second)
        result = self.bench.grade(case, f"SELECT {first}")
        self.assertEqual(result["status"], "wrong_result")
        self.assertEqual(result["fixture_matches"], [True, False])

    def test_format(self):
        self.assertEqual(extract_sql("```sql\nSELECT 1;\n```"), "SELECT 1;")
        with self.assertRaises(ValueError):
            extract_sql("结果是：SELECT 1")


if __name__ == "__main__":
    unittest.main()
