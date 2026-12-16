import sqlite3
import tempfile
import unittest
from pathlib import Path

from plainc.durable_queue_preview import LeaseLost, Queue, canonical, payload


class DurableQueueTransitionTests(unittest.TestCase):
    def test_expired_generation_cannot_write_and_receipt_ack_is_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"private"
            document=canonical({"recipient":"Alfa","amount":1250,"total":1275})
            with Queue(root,initialize=True) as first, Queue(root) as next_worker:
                job=first.enqueue("invoice","billing-1",payload('{"recipient":"Alfa","amount_cents":1250}'),3,1000)
                stale=first.claim(100,1000)
                resumed=next_worker.claim(100,1100)
                self.assertEqual(resumed["id"],job["id"])
                self.assertGreater(resumed["generation"],stale["generation"])
                with self.assertRaises(LeaseLost):
                    first.finish(stale,document,None,0,1101)
                self.assertEqual(next_worker.invoices(),[])
                # Actual SQLite failure after the insert rolls back both the
                # proposed receipt and acknowledgment, not just the latter.
                next_worker.db.execute("""CREATE TRIGGER test_abort_finish BEFORE UPDATE ON jobs
                    WHEN NEW.state='done' BEGIN SELECT RAISE(ABORT,'test-ack'); END""")
                with self.assertRaisesRegex(sqlite3.IntegrityError,"test-ack"):
                    next_worker.finish(resumed,document,None,0,1102)
                self.assertEqual(first.invoices(),[])
                self.assertEqual(len(first.show("leased")),1)
                next_worker.db.execute("DROP TRIGGER test_abort_finish")
                ack=next_worker.finish(resumed,document,None,0,1103)
                self.assertEqual(ack["state"],"done")
                same=first.invoices()
                self.assertEqual(len(same),1)
                first.replay_invoice("billing-1",1104)
                fresh=first.claim(100,1104)
                changed=document.replace("1275","1300")
                self.assertEqual(first.finish(fresh,changed,None,0,1105)["state"],"dead")
                self.assertEqual(first.invoices(),same)


if __name__=="__main__":
    unittest.main()
