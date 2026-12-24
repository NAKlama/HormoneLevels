from datetime import datetime
import unittest
from unittest.mock import patch

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np

from graphing.plot import plot_drugs


class PlotDrugsTest(unittest.TestCase):
  def setUp(self):
    plt.close('all')
    self.show_patch = patch.object(plt, 'show')
    self.show = self.show_patch.start()
    self.x_values = np.array([0, 1, 2])
    self.values = np.array([10, 20, 30])
    self.minimum = np.array([8, 17, 28])
    self.maximum = np.array([12, 23, 32])

  def tearDown(self):
    self.show_patch.stop()
    plt.close('all')
    plt.rcdefaults()

  def make_data(self, color=None):
    series = (self.values, self.minimum, self.maximum)
    if color is not None:
      series += (color,)
    return self.x_values, {'Drug': series}

  def test_plots_drug_values_and_confidence_interval_with_defaults(self):
    plot_drugs(self.make_data(), confidence_val=95)

    axes = plt.gca()
    drug_line = next(line for line in axes.lines if line.get_label() == 'Drug')
    np.testing.assert_array_equal(drug_line.get_xdata(), self.x_values)
    np.testing.assert_array_equal(drug_line.get_ydata(), self.values)
    self.assertEqual(axes.get_xlabel(), 'Time (days)')
    self.assertEqual(axes.get_ylabel(), 'Drug in body (mg)')
    self.assertEqual(axes.collections[0].get_label(), 'Drug 95% confidence interval')
    self.show.assert_called_once_with()

  def test_applies_axis_options_marker_and_drug_style_overrides(self):
    plot_drugs(self.make_data(color='blue'),
               x_window=(0, 2), y_window=(0, 40), now=1,
               x_ticks=1, x_label='Elapsed time', y_label='Level', title='Levels',
               plot_markers=True,
               drug_styles={'Drug': {'color': 'purple', 'linestyle': '--'}})

    axes = plt.gca()
    drug_line = next(line for line in axes.lines if line.get_label() == 'Drug')
    self.assertEqual(drug_line.get_color(), 'purple')
    self.assertEqual(drug_line.get_linestyle(), '--')
    self.assertEqual(drug_line.get_marker(), '.')
    self.assertEqual(axes.get_xlim(), (0, 2))
    self.assertEqual(axes.get_ylim(), (0, 40))
    np.testing.assert_array_equal(axes.get_xticks(), [0, 1, 2])
    self.assertEqual(axes.get_xlabel(), 'Elapsed time')
    self.assertEqual(axes.get_ylabel(), 'Level')
    self.assertEqual(axes.get_title(), 'Levels')
    now_line = next(line for line in axes.lines if list(line.get_xdata()) == [1, 1])
    self.assertEqual(now_line.get_color(), 'red')

  def test_plots_average_and_moving_average_with_deviation(self):
    moving_average = {
      'Drug': (np.array([11, 12, 13]), np.array([14, 15, 16]), np.array([17, 18, 19])),
    }
    moving_deviation = {
      'Drug': (np.array([1, 1, 1]), np.array([2, 2, 2]), np.array([3, 3, 3])),
    }

    plot_drugs(self.make_data(), avg_levels={'Drug': (20, 2, 'green')}, no_avg_label=False,
               moving_average=moving_average, moving_deviation=moving_deviation,
               avg_length=(1, 7, 30))

    axes = plt.gca()
    average_line = next(line for line in axes.lines if line.get_label() == 'Drug average value')
    np.testing.assert_array_equal(average_line.get_ydata(), [20, 20, 20])
    moving_line = next(line for line in axes.lines if line.get_label() == 'Drug 7d average')
    np.testing.assert_array_equal(moving_line.get_ydata(), moving_average['Drug'][1])
    self.assertEqual(len(axes.patches), 2)

  def test_plots_laboratory_points_and_bands(self):
    plot_drugs(self.make_data(color='blue'),
               lab_data={'Drug': ([0.5, 1.5], [12, 25])},
               bands=[{'color': 'green', 'min': 5, 'max': 10, 'alpha': 0.25},
                      {'color': 'orange', 'min': 15, 'max': 20, 'alpha': None}])

    axes = plt.gca()
    self.assertEqual(len(axes.patches), 2)
    self.assertEqual(axes.patches[0].get_alpha(), 0.25)
    self.assertIsNone(axes.patches[1].get_alpha())
    lab_points = next(collection for collection in axes.collections
                      if collection.get_label() == 'Drug lab values')
    np.testing.assert_array_equal(lab_points.get_offsets(), [[0.5, 12], [1.5, 25]])
    np.testing.assert_array_equal(lab_points.get_facecolors()[0][:3], [1.0, 0.0, 0.0])

  def test_uses_date_axis_for_datetime_window(self):
    dates = [datetime(2024, 1, day) for day in (1, 2, 3)]

    plot_drugs((dates, {'Drug': (self.values, self.minimum, self.maximum)}),
               x_window=(dates[0], dates[-1]), plot_dates=True)

    self.assertIsInstance(plt.gca().xaxis.get_major_locator(), mdates.AutoDateLocator)

  def test_does_not_draw_confidence_interval_when_values_match_minimum(self):
    data = (self.x_values, {'Drug': (self.values, self.values.copy(), self.maximum)})

    plot_drugs(data, confidence_val=95)

    self.assertEqual(len(plt.gca().collections), 0)

  def test_saves_and_closes_figure_when_output_path_is_provided(self):
    with patch.object(plt, 'savefig') as savefig, patch.object(plt, 'close', wraps=plt.close) as close:
      plot_drugs(self.make_data(), output_path='levels.png')

    savefig.assert_called_once_with('levels.png', bbox_inches='tight')
    close.assert_called_once_with()
    self.show.assert_not_called()


if __name__ == '__main__':
  unittest.main()