import tempfile
import unittest

from hypothesis import settings
from hypothesis.configuration import set_hypothesis_home_dir


REGRESSION_EXAMPLE_SETTINGS = settings(derandomize=True, deadline=None, max_examples=50, database=None)


def install_temporary_hypothesis_storage():
    # Hypothesis caches constants and Unicode data even with the example database disabled.
    storage = tempfile.TemporaryDirectory(prefix="openrsi-hypothesis-")
    unittest.addModuleCleanup(storage.cleanup)
    set_hypothesis_home_dir(storage.name)
    unittest.addModuleCleanup(set_hypothesis_home_dir, None)
