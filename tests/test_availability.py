"""Audit the same public routes users can invoke, independently of local tools."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import migrate
import original_matrix


class Coverage(unittest.TestCase):
    def test_scoped_delivery(self):
        actions=set(migrate.READ)|set(migrate.WRITE)|set(migrate.layout.READ_CORE+migrate.layout.WRITE_CORE)
        table=original_matrix.availability(actions)
        self.assertEqual(len(table["groups"]),245)
        self.assertEqual(table["counts"]["blocked"],4)
        self.assertEqual(table["counts"]["excluded"],1)
        self.assertFalse(table["writes"])
        session=next(r for r in table["groups"] if r["group"]=="transcript-stream")
        self.assertEqual(session["state"],"standalone")
        for bad in ([session,session], [dict(session,action="unlisted")],
                    [dict(session,state="optional")], [dict(session,state="blocked")]):
            with self.assertRaises(ValueError):
                original_matrix.validate_portable_routes(bad,actions)

    @unittest.skipUnless(migrate.layout.STANDALONE,"standalone command set")
    def test_closed_only(self):
        actions=set(migrate.READ)|set(migrate.WRITE)
        self.assertTrue({"transcript-archive-stage","cursor-restore-stage","transcript-convert"} <= actions)
        self.assertFalse({"cutover","google-stage","desktop-review"} & actions)
        self.assertEqual(sum(migrate.request("availability")["counts"].values()),245)
