from datetime import date, datetime, time, timedelta
from pathlib import Path
import tempfile
import unittest

from parser.yaml_parser import YAMLparser


class YAMLParserHelperTest(unittest.TestCase):
  def test_parse_int_accepts_alias_and_default(self):
    self.assertEqual(YAMLparser._parse_int({'days': 14}, ['duration', 'days']), 14)
    self.assertEqual(YAMLparser._parse_int({'days': '14'}, 'days', 7), 7)
    self.assertIsNone(YAMLparser._parse_int({}, 'days'))

  def test_parse_float_accepts_integer_and_float_values(self):
    self.assertEqual(YAMLparser._parse_float({'factor': 2}, 'factor'), 2.0)
    self.assertEqual(YAMLparser._parse_float({'factor': 1.25}, 'factor'), 1.25)

  def test_parse_string_uses_first_present_alias(self):
    self.assertEqual(YAMLparser._parse_str({'label': 'value'}, ['title', 'label']), 'value')
    self.assertEqual(YAMLparser._parse_str({}, 'title', 'default'), 'default')

  def test_parse_bool_and_default(self):
    self.assertTrue(YAMLparser._parse_bool({'enabled': True}, 'enabled', False))
    self.assertFalse(YAMLparser._parse_bool({}, 'enabled', False))

  def test_parse_time_accepts_minutes_and_time_strings(self):
    self.assertEqual(YAMLparser._parse_time({'time': 90}, 'time'), time(1, 30))
    self.assertEqual(YAMLparser._parse_time({'time': '8:05'}, 'time'), time(8, 5))
    self.assertEqual(YAMLparser._parse_time({'time': '08:05:09'}, 'time'), time(8, 5, 9))

  def test_parse_time_returns_default_for_invalid_string(self):
    fallback = time(7, 45)
    self.assertEqual(YAMLparser._parse_time({'time': 'not-a-time'}, 'time', fallback), fallback)

  def test_parse_date_accepts_iso_string_and_date_object(self):
    self.assertEqual(YAMLparser._parse_date({'date': '2024-02-03'}, 'date'), datetime(2024, 2, 3))
    self.assertEqual(YAMLparser._parse_date({'date': date(2024, 2, 3)}, 'date'), date(2024, 2, 3))

  def test_parse_datetime_combines_date_with_time(self):
    self.assertEqual(YAMLparser._parse_datetime({'date': date(2024, 2, 3)}, 'date', time(9, 15)),
                     datetime(2024, 2, 3, 9, 15))

  def test_parse_timedelta_accepts_units_and_sums_lists(self):
    self.assertEqual(YAMLparser._parse_timedelta({'interval': {'unit': 'days', 'value': '2'}}, 'interval'),
                     timedelta(days=2))
    self.assertEqual(YAMLparser._parse_timedelta(
      {'interval': [{'unit': 'hours', 'value': 2}, {'unit': 'minutes', 'value': 30}]}, 'interval'),
      timedelta(hours=2, minutes=30))

  def test_parse_timedelta_returns_default_when_field_is_absent(self):
    self.assertEqual(YAMLparser._parse_timedelta({}, 'interval'), timedelta(hours=1))
    self.assertIsNone(YAMLparser._parse_timedelta({}, 'interval', None))

  def test_parse_tuple_returns_pair_and_uses_default(self):
    self.assertEqual(YAMLparser._parse_tuple({'range': [1, 2]}, 'range'), (1, 2))
    self.assertEqual(YAMLparser._parse_tuple({'range': [1]}, 'range', default=(3, 4)), (3, 4))


class YAMLParserFileTest(unittest.TestCase):
  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.directory = Path(self.temp_dir.name)

  def tearDown(self):
    self.temp_dir.cleanup()

  def parse_yaml(self, content):
    config_path = self.directory / 'config.yaml'
    config_path.write_text(content, encoding='utf-8')
    return YAMLparser(config_path)

  def test_parses_full_configuration_and_repeated_doses(self):
    parser = self.parse_yaml('''drugs:
  hc: Hydrocortisone
  pred:
    name: Prednisolone
    factor: 1.5
    color: " blue "
    linestyle: "--"
model:
  start_date: 2024-01-01
  timedelta: {unit: hours, value: 6}
  days_into_future: 30
  corrected_std_dev: true
  events:
    - date: 2024-01-10
      transition: {unit: days, value: 2}
graph:
  y-window: [0, 500]
  plots:
    - past_days: 7
      future_days: 14
      title: Recent
    - start_day: 0
      end_day: 30
  bands:
    - {color: green, min: 1, max: 4, alpha: 0.5}
labs:
  - date: 2024-01-02
    time: "08:30"
    confidence: 0.8
    values: {hc: 12, pred: 3.5}
doses:
  hc:
    - date: 2024-01-01
      time: "09:15"
      amount: 5
      repeat: {unit: days, value: 1, count: 3}
    - {date: 2024-01-04, dose: 8, commented: true}
print-estimates:
  - {date: 2024-01-05, hour: 13}
''')

    self.assertEqual(parser.drugs['hc'], {
      'name': 'Hydrocortisone', 'factor': 1.0, 'color': None, 'linestyle': None,
    })
    self.assertEqual(parser.drugs['pred']['factor'], 1.5)
    self.assertEqual(parser.drugs['pred']['color'], 'blue')
    self.assertEqual(parser.drugs['pred']['linestyle'], '--')
    self.assertEqual(parser.model['start_date'], date(2024, 1, 1))
    self.assertEqual(parser.model['timedelta'], timedelta(hours=6))
    self.assertEqual(parser.model['events'][0]['transition'], timedelta(days=2))
    self.assertEqual(parser.graph['y_window'], (0, 500))
    self.assertEqual(parser.graph['plots'][0]['begin_day'], 7)
    self.assertFalse(parser.graph['plots'][0]['time_absolute'])
    self.assertTrue(parser.graph['plots'][1]['time_absolute'])
    self.assertEqual(parser.graph['bands'][0]['alpha'], 0.5)
    self.assertEqual(parser.labs[0]['date'], datetime(2024, 1, 2, 8, 30))
    self.assertEqual(parser.labs[0]['values'], {'hc': 12.0, 'pred': 3.5})
    self.assertEqual(parser.labs[0]['confidence'], 0.8)
    self.assertEqual([dose['date'] for dose in parser.doses['hc']], [
      datetime(2024, 1, 1, 9, 15), datetime(2024, 1, 2, 9, 15), datetime(2024, 1, 3, 9, 15),
    ])
    self.assertEqual([dose['dose'] for dose in parser.doses['hc']], [5.0, 5.0, 5.0])
    self.assertEqual(parser.print_estimates, [datetime(2024, 1, 5, 13)])

  def test_uses_defaults_and_accepts_legacy_category_names(self):
    parser = self.parse_yaml('''drug:
  hc: Hydrocortisone
model:
  start_date: 2024-01-01
  timedelta: {unit: days, value: 1}
graphs:
  plots: {past: 5}
lab:
  date: 2024-01-02
  values: {hc: 10}
dose:
  hc:
    - {date: 2024-01-01, dose: 2}
print_estimates:
  - {date: 2024-01-03}
''')

    self.assertEqual(parser.model['days_into_future'], 90)
    self.assertFalse(parser.model['corrected_std_dev'])
    self.assertEqual(parser.graph['y_window'], (0, 400))
    self.assertEqual(parser.graph['plots'][0]['end_day'], 14)
    self.assertEqual(parser.labs[0]['confidence'], 1.0)
    self.assertEqual(parser.doses['hc'][0]['date'], datetime(2024, 1, 1, 9))
    self.assertEqual(parser.print_estimates[0], datetime(2024, 1, 3, 12))

  def test_raises_for_missing_mandatory_categories(self):
    with self.assertRaisesRegex(Exception, 'drugs is a mandatory category'):
      self.parse_yaml('model: {}')

    with self.assertRaisesRegex(Exception, 'model is a mandatory category'):
      self.parse_yaml('drugs: {hc: Hydrocortisone}')

    with self.assertRaisesRegex(Exception, 'Doses is a mandatory field'):
      self.parse_yaml('''drugs: {hc: Hydrocortisone}
model:
  start_date: 2024-01-01
  timedelta: {unit: days, value: 1}
''')

  def test_rejects_invalid_drug_color_and_line_style(self):
    with self.assertRaisesRegex(ValueError, 'Invalid color'):
      self.parse_yaml('''drugs:
  hc: {name: Hydrocortisone, color: not-a-color}
model:
  start_date: 2024-01-01
  timedelta: {unit: days, value: 1}
doses: {hc: [{date: 2024-01-01, dose: 1}]}
''')

    with self.assertRaisesRegex(ValueError, 'Invalid line style'):
      self.parse_yaml('''drugs:
  hc: {name: Hydrocortisone, line-style: invalid}
model:
  start_date: 2024-01-01
  timedelta: {unit: days, value: 1}
doses: {hc: [{date: 2024-01-01, dose: 1}]}
''')


if __name__ == '__main__':
  unittest.main()