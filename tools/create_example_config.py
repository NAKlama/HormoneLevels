from datetime import date, timedelta
from pathlib import Path
from typing import Optional
import argparse

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / 'configuration-example' / 'hormones_ev.yaml'
EXAMPLE_SPAN_DAYS = 14
DOSE_INTERVAL_DAYS = 2
DOSE_AMOUNT = 2.5


def create_example_config(output_path: Path = DEFAULT_OUTPUT,
                          today: Optional[date] = None) -> Path:
  output_path = Path(output_path)
  current_date = today or date.today()
  first_dose_date = current_date - timedelta(days=EXAMPLE_SPAN_DAYS)

  config = {
    'drugs': {
      'ev': {
        'name': 'EstradiolValerate',
        'factor': 25.0,
      },
      'Estradiol': 'Estradiol',
    },
    'model': {
      'start_date': first_dose_date,
      'timedelta': {
        'unit': 'hours',
        'value': 1,
      },
      'days_into_future': 210,
      'corrected_std_dev': True,
      'events': [{
        'date': first_dose_date + timedelta(days=7),
        'duration': {
          'unit': 'days',
          'value': 49,
        },
      }],
    },
    'graph': {
      'y_window': [0, 500],
      'two_std_dev_in_band': True,
      'prediction_error': True,
      'units': {
        'unit': 'days',
        'value': 1,
      },
      'deactivate_full_plot': False,
      'use_x_date': True,
      'plots': [
        {
          'past_days': 183,
          'future_days': 60,
          'title': 'Half year',
          'x_ticks': 28,
        },
        {
          'start_day': 0,
          'end_day': EXAMPLE_SPAN_DAYS,
          'title': 'Last three lab values',
        },
      ],
    },
    'labs': [
      {
        'date': first_dose_date + timedelta(days=offset),
        'hour': hour,
        'values': {'Estradiol': value},
        **({'confidence': confidence} if confidence is not None else {}),
      }
      for offset, hour, value, confidence in [
        (0, 12, 201.0, None),
        (2, 12, 241.6, None),
        (4, 12, 289.0, None),
        (7, 10, 340.0, 0.25),
        (9, 15, 272.0, 0.25),
        (12, 12, 251.0, 0.25),
        (14, 11, 469.0, 0.1),
      ]
    ],
    'print-estimates': [
      {
        'date': first_dose_date + timedelta(days=offset),
        'hour': 12,
      }
      for offset in (0, 2, 4, 7, 9, 12)
    ],
    'doses': {
      'ev': [
        {
          'date': first_dose_date + timedelta(days=offset),
          'hour': 9,
          'dose': DOSE_AMOUNT,
        }
        for offset in range(0, EXAMPLE_SPAN_DAYS + 1, DOSE_INTERVAL_DAYS)
      ],
    },
  }

  output_path.parent.mkdir(parents=True, exist_ok=True)
  output_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
  return output_path


def main() -> None:
  parser = argparse.ArgumentParser(description='Create a date-relative Estradiol valerate example configuration')
  parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT,
                      help='generated configuration YAML file')
  args = parser.parse_args()
  print(create_example_config(args.output))


if __name__ == '__main__':
  main()