"""The floating-point normalization branch also runs under NumPy 2."""
import importlib.util
from pathlib import Path
import sys
import unittest

import numpy as np


class FloatNormalizationTests(unittest.TestCase):
    def test_float_inputs_outside_unit_range(self):
        source = Path(__file__).resolve().parents[1] / 'apps/analysis/image'
        for name in ('sres', 'superres'):
            with self.subTest(module=name):
                spec = importlib.util.spec_from_file_location(name, source / (name+'.py'))
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                self.addCleanup(sys.modules.pop, name)
                spec.loader.exec_module(module)
                np.testing.assert_allclose(module._to_float01(np.array([[2., 3.], [4., 6.]])),
                                           [[0., .25], [.5, 1.]])
                np.testing.assert_array_equal(module._to_float01(np.full((2, 2), 2.)),
                                              np.zeros((2, 2)))
