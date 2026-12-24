from pathlib import Path
import sys
import unittest


def load_tests(loader, standard_tests, pattern):
  if pattern is not None:
    return standard_tests

  project_dir = Path(__file__).resolve().parent.parent
  tests_dir = project_dir / 'tests'
  for directory in (project_dir, tests_dir):
    if str(directory) not in sys.path:
      sys.path.insert(0, str(directory))

  suite = unittest.TestSuite()
  test_pattern = pattern or 'test*.py'
  for test_file in sorted(tests_dir.glob(test_pattern)):
    if test_file.resolve() == Path(__file__).resolve():
      continue
    suite.addTests(loader.loadTestsFromName(test_file.stem))
  return suite


if __name__ == '__main__':
  suite = load_tests(unittest.defaultTestLoader, unittest.TestSuite(), None)
  result = unittest.TextTestRunner(verbosity=2).run(suite)
  raise SystemExit(not result.wasSuccessful())