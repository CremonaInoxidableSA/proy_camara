import sqlite3,unittest
from industry import decode, pgn, alarm, append_sample

class IndustrialTests(unittest.TestCase):
    def test_decode(self):
        self.assertEqual(decode('FF9C',0,2,'big',True,.1),-10)
        self.assertIsNone(decode('FFFF',0,2,'big',False,.1,invalid=[65535]))
        with self.assertRaises(ValueError):decode('00',0,2,'big',True,1)
    def test_j1939(self):
        self.assertEqual(pgn(0x18F00400),61444)
        self.assertEqual(pgn(0x18EA0100),0xea00)
    def test_alarm(self):
        self.assertEqual([alarm(x,'HIGH',75,80) for x in [None,0,75,78,82]],['BAD','OK','OK','HIGH','HIGH'])
    def test_store(self):
        db=sqlite3.connect(':memory:')
        for n in range(5):append_sample(db,'SIM','test',n,'SIM',3)
        self.assertEqual(db.execute('select count(*),min(value) from samples').fetchone(),(3,2))
        db.close()
