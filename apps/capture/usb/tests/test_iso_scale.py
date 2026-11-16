import unittest
from camera_shared.iso import iso_to_analogue_gain, analogue_gain_to_iso


class IsoScale(unittest.TestCase):
    def test_continuous_scale_and_round_trip(self):
        for iso,gain in [(100,1),(200,2),(150,1.5),(73.25,.7325),(1234.5,12.345)]:
            self.assertAlmostEqual(iso_to_analogue_gain(iso),gain)
            self.assertAlmostEqual(analogue_gain_to_iso(gain),iso)
            self.assertAlmostEqual(analogue_gain_to_iso(iso_to_analogue_gain(iso)),iso)

    def test_invalid_values_and_overflow(self):
        for function in (iso_to_analogue_gain,analogue_gain_to_iso):
            for bad in (0,-1,float('inf'),float('-inf'),float('nan'),None,True,'auto'):
                with self.subTest(function=function.__name__,value=bad),self.assertRaises(ValueError):function(bad)
        with self.assertRaises(ValueError):analogue_gain_to_iso(1e308)
        with self.assertRaises(ValueError):iso_to_analogue_gain(5e-324)
