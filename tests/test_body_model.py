from datetime import date, datetime, timedelta
import unittest
from contextlib import redirect_stdout
from io import StringIO

import numpy as np

from drugs.drug import Drug
from modelling.body_model import BodyModel, calculate_running_statistics
from modelling.lab_data import LabData


class BodyModelTest(unittest.TestCase):
  def setUp(self):
    self.starting_date = date(2024, 1, 1)
    self.step = timedelta(days=1)
    self.model = BodyModel(self.starting_date, self.step)
    self.drug = Drug('Hydrocortisone', timedelta(days=1))

  def test_initializes_model_and_rounds_timedelta_up_to_hours(self):
    self.assertEqual(self.model.starting_date, self.starting_date)
    self.assertEqual(self.model.step, self.step)
    self.assertEqual(self.model.step_days, (5, 30, 90))
    self.assertEqual(BodyModel.delta_to_hours(timedelta(minutes=61)), 2)
    self.assertEqual(BodyModel.delta_to_hours(timedelta(minutes=60)), 1)

  def test_adds_drugs_and_sorts_events_chronologically(self):
    self.model.add_drugs('hc', self.drug)
    self.model.add_event(date(2024, 2, 1), timedelta(days=3))
    self.model.add_event(date(2024, 1, 15), timedelta(days=2))

    self.assertIs(self.model.drugs['hc'], self.drug)
    self.assertEqual(self.model.drugs_by_name['Hydrocortisone'], 'hc')
    self.assertEqual(self.model.doses_count['hc'], 0)
    self.assertEqual(self.model.doses_amount['hc'], 0)
    self.assertEqual([event[0] for event in self.model.events], [date(2024, 1, 15), date(2024, 2, 1)])

  def test_add_dose_expands_flood_in_and_tracks_original_amount(self):
    self.model.add_drugs('hc', self.drug)
    self.drug.set_flood_in([1, 3])
    self.drug.flood_in_timedelta = timedelta(hours=1)

    self.model.add_dose('hc', 8, datetime(2024, 1, 1, 8))

    doses = self.model.doses_list['hc']
    self.assertEqual([dose.time for dose in doses], [datetime(2024, 1, 1, 8), datetime(2024, 1, 1, 9)])
    self.assertEqual([dose.amount for dose in doses], [2, 6])
    self.assertEqual(self.model.doses_count['hc'], 1)
    self.assertEqual(self.model.doses_amount['hc'], 8)

  def test_rejects_dose_before_model_start(self):
    self.model.add_drugs('hc', self.drug)

    with self.assertRaisesRegex(Exception, 'Doses cannot be before starting date'):
      self.model.add_dose('hc', 5, datetime(2023, 12, 31, 23, 59))

  def test_calculates_drug_timeline_with_half_life_decay(self):
    self.model.add_drugs('hc', self.drug)
    self.model.add_dose('hc', 8, datetime(2024, 1, 1))

    self.model.calculate_timeline(date(2024, 1, 4))

    self.assertEqual(self.model.duration, 3)
    np.testing.assert_allclose(self.model.drugs_timeline['hc'], [8, 4, 2])
    self.assertEqual(self.model.doses_list['hc'], [])

  def test_returns_blood_level_with_event_factor_interpolated(self):
    self.model.drugs_timeline['hc'] = [10, 20, 30, 40]
    self.model.blood_level_factors['hc'] = [(1.0, 0.1), (3.0, 0.3)]
    self.model.add_event(date(2024, 1, 2), timedelta(days=2))

    level = self.model.get_blood_level_at_timepoint('hc', datetime(2024, 1, 3))

    self.assertEqual(level[0], 30)
    self.assertAlmostEqual(level[1], 2.0)
    self.assertAlmostEqual(level[2], 0.2)

  def test_estimates_blood_factor_from_lab_data(self):
    self.model.drugs_timeline['hc'] = [10, 20]
    lab = LabData(datetime(2024, 1, 2), {'hc': 100}, confidence=0.8)
    self.model.add_lab_data([lab])

    with redirect_stdout(StringIO()):
      self.model.estimate_blood_levels()

    self.assertEqual(self.model.lab_levels['hc'], [(datetime(2024, 1, 2), 100)])
    self.assertEqual(self.model.lab_events['hc'], [[(datetime(2024, 1, 2), 100, 0.8)]])
    self.assertEqual(self.model.blood_level_factors['hc'], [(5.0, 0.0)])

  def test_get_plot_data_applies_drug_factor_and_returns_time_axis(self):
    self.drug.factor = 2.0
    self.model.add_drugs('hc', self.drug)
    self.model.drugs_timeline['hc'] = [1, 2, 3]
    self.model.duration = 3

    times, plot_data = self.model.get_plot_data()

    np.testing.assert_array_equal(times, [0, 1, 2])
    np.testing.assert_array_equal(plot_data['Hydrocortisone (x2.0)'][0], [2, 4, 6])
    np.testing.assert_array_equal(plot_data['Hydrocortisone (x2.0)'][1], [2, 4, 6])
    np.testing.assert_array_equal(plot_data['Hydrocortisone (x2.0)'][2], [2, 4, 6])

  def test_get_plot_lab_levels_returns_days_or_dates(self):
    self.model.add_drugs('hc', self.drug)
    lab_time = datetime(2024, 1, 3, 12)
    self.model.lab_levels['hc'] = [(lab_time, 42.5)]

    days = self.model.get_plot_lab_levels()
    dates = self.model.get_plot_lab_levels(use_date=True)

    self.assertEqual(days['Hydrocortisone'], ([2.5], [42.5]))
    self.assertEqual(dates['Hydrocortisone'], ([lab_time], [42.5]))

  def test_get_statistical_data_returns_none_without_blood_factors(self):
    self.assertIsNone(self.model.get_statistical_data('hc'))

  def test_get_statistical_data_uses_recent_levels_after_warmup(self):
    self.model.blood_level_factors['hc'] = [(2.0, 0.0)]
    self.model.real_duration = 169
    self.model.drugs_timeline['hc'] = [3.0] * 169
    self.model.factor_timeline['hc'] = [(2.0, 0.0)] * 169

    self.assertEqual(self.model.get_statistical_data('hc'), (6.0, 0.0))


class RunningStatisticsTest(unittest.TestCase):
  def test_calculates_running_average_and_deviation(self):
    average, std_dev = calculate_running_statistics(([1, 2], [1.0, 3.0], 0))

    self.assertEqual(average, [1.0, 3.0])
    self.assertEqual(std_dev, [0.0, 0.0])


if __name__ == '__main__':
  unittest.main()