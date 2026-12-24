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
      first_dose_date = today - timedelta(days=14)

      self.assertEqual(set(config), {'drugs', 'model', 'graph', 'labs', 'print-estimates', 'doses'})
      self.assertEqual(config['drugs'], {
        'ev': {'name': 'EstradiolValerate', 'factor': 25.0},
        'Estradiol': 'Estradiol',
      })
      self.assertEqual(config['model']['timedelta'], {'unit': 'hours', 'value': 1})
      self.assertEqual(config['model']['days_into_future'], 210)
      self.assertTrue(config['model']['corrected_std_dev'])
      self.assertEqual(len(config['model']['events']), 1)
      self.assertEqual(config['model']['events'][0]['duration'], {'unit': 'days', 'value': 49})
      self.assertEqual(config['graph']['y_window'], [0, 500])
      self.assertTrue(config['graph']['two_std_dev_in_band'])
      self.assertTrue(config['graph']['prediction_error'])
      self.assertEqual(config['graph']['units'], {'unit': 'days', 'value': 1})
      self.assertFalse(config['graph']['deactivate_full_plot'])
      self.assertTrue(config['graph']['use_x_date'])
      self.assertEqual([plot['title'] for plot in config['graph']['plots']],
                       ['Half year', 'Last three lab values'])
      self.assertEqual(len(config['labs']), 7)
      self.assertEqual(config['labs'][0]['date'], first_dose_date)
      self.assertEqual(config['labs'][-1]['date'], today)
      self.assertEqual([lab['confidence'] for lab in config['labs'] if 'confidence' in lab],
                       [0.25, 0.25, 0.25, 0.1])
      self.assertEqual(len(config['print-estimates']), 6)

      doses = config['doses']['ev']
      self.assertEqual(len(doses), 8)
      self.assertEqual(config['model']['start_date'], first_dose_date)
      self.assertEqual(doses[0]['date'], first_dose_date)
      self.assertEqual(doses[-1]['date'], today)
      self.assertTrue(all(dose['dose'] == 2.5 for dose in doses))

      parsed = YAMLparser(output_path)

      self.assertEqual(len(parsed.doses['ev']), 8)
      self.assertEqual(parsed.doses['ev'][0]['date'].date(), first_dose_date)
      self.assertEqual(len(parsed.model['events']), 1)
      self.assertEqual(len(parsed.graph['plots']), 2)
      self.assertEqual(len(parsed.labs), 7)
      self.assertEqual(len(parsed.print_estimates), 6)


if __name__ == '__main__':
  unittest.main()