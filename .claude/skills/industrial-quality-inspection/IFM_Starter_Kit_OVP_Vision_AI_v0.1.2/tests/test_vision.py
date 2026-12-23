import unittest,sys
from kit import ROOT
sys.path.insert(0,str(ROOT/'06_EXAMPLES'))
from count_parts import inspect,trigger
class Vision(unittest.TestCase):
    def test_counts(self):
        raw=(ROOT/'06_EXAMPLES/sample.pgm').read_bytes()
        self.assertEqual([inspect(raw,x)['count'] for x in (140,190,250)],[6,5,0])
        self.assertEqual(trigger(raw,'SIM',True)['count'],6)
        self.assertIsNone(trigger(raw,'BAD',True)['count'])
    def test_truncated(self):
        with self.assertRaises(ValueError):inspect(b'P5\n2 2\n255\n0')
