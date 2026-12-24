import unittest

from modelling.group_sum import (
  GroupSum,
  group_sums,
  modulo_group,
  product,
  with_four_prev,
  with_six_prev,
  with_ten_prev,
  with_two_prev,
)


class PreviousValuesTest(unittest.TestCase):
  def test_previous_value_helpers_pad_the_start_of_the_sequence(self):
    for group_function, previous_count in (
        (with_two_prev, 2),
        (with_four_prev, 4),
        (with_six_prev, 6),
        (with_ten_prev, 10),
    ):
      with self.subTest(previous_count=previous_count):
        expected = [
          (1,) + (-1,) * previous_count,
          (2, 1) + (-1,) * (previous_count - 1),
        ]
        self.assertEqual(list(group_function([1, 2], -1)), expected)

  def test_group_sums_calculates_rolling_sums(self):
    self.assertEqual(group_sums(with_two_prev, [1, 2, 3, 4]), [1.0, 3.0, 6.0, 9.0])

  def test_modulo_group_preserves_values_in_index_groups(self):
    self.assertEqual(modulo_group(3, ['a', 'b', 'c', 'd', 'e', 'f', 'g']),
                     [['a', 'd', 'g'], ['b', 'e'], ['c', 'f']])

  def test_product_multiplies_all_values(self):
    self.assertEqual(product([2, 3, 5]), 30)


class GroupSumTest(unittest.TestCase):
  def test_factorize_handles_one_composites_and_primes(self):
    factorize = GroupSum._GroupSum__factorize

    self.assertEqual(factorize(1), (1, []))
    self.assertEqual(factorize(72), (72, [2, 2, 2, 3, 3]))
    self.assertEqual(factorize(13), (13, [13]))
    self.assertEqual(factorize(121), (121, [11, 11]))

  def test_counts_needed_factorizes_an_integer_count(self):
    group_sum = GroupSum()

    group_sum.counts_needed(12)

    self.assertEqual(group_sum.factors, [2, 2, 3])

  def test_counts_needed_keeps_only_factors_common_to_all_counts(self):
    group_sum = GroupSum()

    group_sum.counts_needed([12, 18])

    self.assertEqual(group_sum.factors, [2, 3])

  def test_counts_needed_has_no_factors_when_counts_are_coprime(self):
    group_sum = GroupSum()

    group_sum.counts_needed([8, 9])

    self.assertEqual(group_sum.factors, [])

  def test_unfactored_data_returns_partial_and_trailing_sums(self):
    group_sum = GroupSum()
    group_sum.set_data([1, 2, 3, 4])

    self.assertIsNone(group_sum.groups)
    self.assertEqual(group_sum.getsum(3, 1), 3.0)
    self.assertEqual(group_sum.getsum(2, 3), 7.0)
    self.assertEqual([group_sum.sum_getter(3)(index) for index in range(4)],
                     [1.0, 3.0, 6.0, 9.0])

  def test_recursive_groups_return_window_sums_at_every_position(self):
    values = list(range(1, 16))
    group_sum = GroupSum()
    group_sum.counts_needed(6)
    group_sum.set_data(values)

    expected = [sum(values[max(0, index - 5):index + 1]) for index in range(len(values))]
    actual = [group_sum.getsum(6, index) for index in range(len(values))]

    self.assertEqual(group_sum.factors, [2, 3])
    self.assertEqual(actual, expected)


if __name__ == '__main__':
  unittest.main()