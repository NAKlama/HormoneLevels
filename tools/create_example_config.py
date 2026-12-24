from datetime import date, timedelta
from pathlib import Path
from typing import Optional
import argparse

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE = PROJECT_ROOT / 'configurations' / 'hormones_ev.yaml'
DEFAULT_OUTPUT = PROJECT_ROOT / 'configuration-example' / 'hormones_ev.yaml'
EXAMPLE_SPAN_DAYS = 14
DOSE_INTERVAL_DAYS = 2
DOSE_AMOUNT = 2.5


def create_example_config(template_path: Path = DEFAULT_TEMPLATE,
                          output_path: Path = DEFAULT_OUTPUT,
                          today: Optional[date] = None) -> Path:
  template_path = Path(template_path)
  output_path = Path(output_path)
  current_date = today or date.today()
  first_dose_date = current_date - timedelta(days=EXAMPLE_SPAN_DAYS)

  with template_path.open(encoding='utf-8') as template_file:
    config = yaml.safe_load(template_file)
  if not isinstance(config, dict) or not isinstance(config.get('model'), dict):
    raise ValueError('The template must contain a model mapping')
  if not isinstance(config.get('drugs'), dict) or 'ev' not in config['drugs']:
    raise ValueError('The template must define the Estradiol valerate drug as ev')

  config['model']['start_date'] = first_dose_date
  config['model']['events'] = []
  config['labs'] = []
  config['print-estimates'] = []
  config['graph']['prediction_error'] = False
  config['graph']['plots'] = [{
    'past_days': EXAMPLE_SPAN_DAYS,
    'future_days': 30,
    'title': 'Example',
    'x_ticks': 7,
  }]
  config['doses'] = {
    'ev': [
      {
        'date': first_dose_date + timedelta(days=offset),
        'hour': 9,
        'dose': DOSE_AMOUNT,
      }
      for offset in range(0, EXAMPLE_SPAN_DAYS + 1, DOSE_INTERVAL_DAYS)
    ],
  }

  output_path.parent.mkdir(parents=True, exist_ok=True)
  output_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
  return output_path


def main() -> None:
  parser = argparse.ArgumentParser(description='Create a date-relative Estradiol valerate example configuration')
  parser.add_argument('--template', type=Path, default=DEFAULT_TEMPLATE,
                      help='template configuration YAML file')
  parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT,
                      help='generated configuration YAML file')
  args = parser.parse_args()
  print(create_example_config(args.template, args.output))


if __name__ == '__main__':
  main()