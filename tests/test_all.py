from pathlib import Path
import sys
import unittest


if __name__ == '__main__':
  project_dir = Path(__file__).resolve().parent.parent
  sys.path.insert(0, str(project_dir))
  suite = unittest.defaultTestLoader.discover(
    start_dir=str(project_dir / 'tests'),
    pattern='test*.py',
  )
  result = unittest.TextTestRunner(verbosity=2).run(suite)
  raise SystemExit(not result.wasSuccessful())