from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

import yaml

from parser.yaml_parser import YAMLparser
from tools.create_example_config import create_example_config


class ExampleConfigTest(unittest.TestCase):
  def test_example_config_has_two_weeks_of_parseable_recent_doses(self):
    today = date(2026, 12, 24)
    with tempfile.TemporaryDirectory() as temp_dir:
      output_path = Path(temp_dir) / 'configuration-example' / 'hormones_ev.yaml'

      result_path = create_example_config(output_path=output_path, today=today)

      self.assertEqual(result_path, output_path)
      with output_path.open(encoding='utf-8') as output_file:
        config = yaml.safe_load(output_file)
      doses = config['doses']['ev']
      self.assertEqual(len(doses), 8)
      self.assertEqual(config['model']['start_date'], today - timedelta(days=14))
      self.assertEqual(doses[0]['date'], config['model']['start_date'])
      self.assertEqual(doses[-1]['date'], today)
      self.assertTrue(all(dose['dose'] == 2.5 for dose in doses))
      self.assertEqual(config['labs'], [])
      self.assertEqual(config['model']['events'], [])

      parsed = YAMLparser(output_path)

      self.assertEqual(len(parsed.doses['ev']), 8)
      self.assertEqual(parsed.doses['ev'][0]['date'].date(), today - timedelta(days=14))


if __name__ == '__main__':
  unittest.main()