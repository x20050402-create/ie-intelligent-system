import unittest

from app.modules.sql_qa.guard import UnsafeSQL, plan_query


OPS = "v_active_style_operations"
SHEETS = "v_active_style_sheets"


class SQLGuardTest(unittest.TestCase):
    def test_rejects_unauthorized_statements_and_sources(self):
        for sql in (
            "DELETE FROM files", "UPDATE files SET is_deleted = TRUE", "INSERT INTO files DEFAULT VALUES",
            "DROP TABLE files", "SELECT * FROM users", "SELECT * FROM files", "SELECT * FROM style_sheets",
            f"SELECT * FROM {OPS}; SELECT * FROM {SHEETS}",
            f"SELECT * FROM other_schema.{OPS}", f"SELECT department_id FROM {OPS}",
            f"SELECT * INTO new_table FROM {OPS}", f"SELECT * FROM {OPS} FOR UPDATE",
            f"SELECT * FROM {OPS} UNION SELECT * FROM {OPS}",
            f"SELECT * FROM {OPS} WHERE op_no IN (SELECT op_no FROM {OPS})",
            f"WITH data AS (SELECT * FROM {OPS}) SELECT * FROM data",
            f"SELECT * FROM {OPS} JOIN files f ON f.id = file_id",
            f"SELECT unapproved_function(op_no) FROM {OPS}",
            f"SELECT * FROM {OPS} LIMIT NULL", f"SELECT * FROM {OPS} LIMIT 1+2",
            f"SELECT op_no FROM {OPS} ORDER BY 2",
        ):
            with self.subTest(sql=sql), self.assertRaises(UnsafeSQL):
                plan_query(sql)

    def test_caps_rows_keeps_lower_limit_and_accepts_aliases(self):
        default = plan_query(f"SELECT O.Op_Name FROM {OPS.upper()} O ORDER BY O.Row_Index;")
        self.assertIn("LIMIT 200", default.sql)
        self.assertIn(f'"public"."{OPS}"', default.sql)
        self.assertFalse(default.aggregated)
        self.assertEqual(default.metadata_columns[-2:], ("row_index", "op_no"))
        self.assertIn("LIMIT 200", plan_query(f"SELECT * FROM {OPS} LIMIT 400").sql)
        self.assertIn("LIMIT 12", plan_query(f"SELECT * FROM {OPS} LIMIT 12 OFFSET 2").sql)
        self.assertIn("LIMIT 0", plan_query(f"SELECT * FROM {OPS} LIMIT 0").sql)

    def test_grouped_and_global_aggregates_get_lineage(self):
        grouped = plan_query(
            f"SELECT o.part_name, COUNT(*) AS n FROM {OPS} o JOIN {SHEETS} s "
            "ON s.style_sheet_id = o.style_sheet_id GROUP BY o.part_name "
            "HAVING COUNT(*) > 1 ORDER BY n DESC LIMIT 1"
        )
        self.assertTrue(grouped.aggregated)
        self.assertEqual(grouped.metadata_columns, ())
        self.assertEqual(grouped.lineage_columns, 2)
        self.assertIn('ARRAY_AGG(DISTINCT "o"."file_id")', grouped.sql)
        self.assertIn("HAVING COUNT(*) > 1", grouped.sql)
        self.assertIn("LIMIT 1", grouped.sql)
        global_query = plan_query(f"SELECT COUNT(DISTINCT op_no) AS n FROM {OPS}")
        self.assertTrue(global_query.aggregated)
        self.assertEqual(global_query.lineage_columns, 1)
