"""Exercise real DBUtils retry behavior with a simulated MySQL connection."""
import unittest
from unittest.mock import Mock, patch

import pymysql
from dbutils.pooled_db import PooledDB

from app import db


class PaymentReplayTests(unittest.TestCase):
    def setUp(self):
        self.ledger = []
        self.disconnect_at = None
        # Replace the driver only. A replay on a new connection still changes
        # the same ledger, just as it would with the self-committing procedure.
        driver = patch.object(pymysql, "connect", self.new_connection)
        driver.start()
        self.addCleanup(driver.stop)
        pool = PooledDB(pymysql, ping=0, reset=False, maxconnections=1)
        self.addCleanup(pool.close)
        checkout = patch.object(db, "connect", pool.connection)
        checkout.start()
        self.addCleanup(checkout.stop)

    def new_connection(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        connection.open = True

        def disconnect(stage):
            if not connection.open:
                raise pymysql.InterfaceError(0, "Connection closed")
            if self.disconnect_at == stage:
                self.disconnect_at = None
                connection.open = False
                raise pymysql.OperationalError(2013, "Lost connection")

        def callproc(name, args):
            disconnect("before_call")
            if sum(self.ledger) + args[1] > 1120:
                raise pymysql.OperationalError(1644, "Payment is larger than the balance due")
            self.ledger.append(args[1])
            cursor.fetchone.return_value = dict(enumerate([*args[:3], len(self.ledger)]))
            disconnect("commit")

        cursor.callproc.side_effect = callproc
        cursor.execute.side_effect = lambda sql: disconnect("receipt" if "@" in sql else "query")
        return connection

    def test_lost_commit_response_does_not_replay_and_pool_recovers(self):
        self.disconnect_at = "commit"
        with self.assertRaisesRegex(db.PaymentUnconfirmed, "Check payment history"):
            db.record_payment(1, 100, "Credit Card")
        self.assertEqual(self.ledger, [100])
        self.assertEqual(db.record_payment(1, 50, "Credit Card"), 2)
        self.assertEqual(self.ledger, [100, 50])

    def test_lost_receipt_does_not_report_success(self):
        self.disconnect_at = "receipt"
        with self.assertRaisesRegex(db.PaymentUnconfirmed, "Check payment history"):
            db.record_payment(1, 100, "Credit Card")
        self.assertEqual(self.ledger, [100])

    def test_intentional_equal_payments_and_overpayment_rejection(self):
        self.assertEqual(db.record_payment(1, 500, "Credit Card"), 1)
        self.assertEqual(db.record_payment(1, 500, "Credit Card"), 2)
        with self.assertRaisesRegex(pymysql.OperationalError, "larger than the balance"):
            db.record_payment(1, 121, "Credit Card")
        self.assertEqual(self.ledger, [500, 500])
