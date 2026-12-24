from datetime import datetime, timezone
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import tempfile
from threading import Event
import unittest
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

import yaml

from parser.yaml_parser import YAMLparser
from webGUI.dose_editor import (DoseStore, _available_drug_names, _configured_plot_titles,
                                _generate_plots, _prune_backups, create_app, main)


class DoseEditorTest(unittest.TestCase):
  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.directory = Path(self.temp_dir.name)
    self.config_path = self.directory / 'config.yaml'
    self.output_path = self.directory / 'doses.yaml'
    self.config_path.write_text('''drugs:
  hc:
    name: Hydrocortisone
    factor: 1
  pred:
    name: Prednisolone
    factor: 1.8
doses:
  hc:
    - date: 2026-12-21
      time: 8:00
      dose: 10
      repeat: {unit: day, value: 1, count: 2}
    ''', encoding='utf-8')
    self.cache_directory_index = 0
    self.app = self.make_app(self.config_path, self.output_path)

  def tearDown(self):
    self.temp_dir.cleanup()

  def make_app(self, *args):
    cache_directory = self.directory / f'webGUI-cache-{self.cache_directory_index}'
    self.cache_directory_index += 1
    return create_app(*args, plot_cache_directory=cache_directory)

  def set_app(self, app):
    self.app = app

  def wait_for_plot_generation(self):
    for thread in self.app.config['plot_background_threads']:
      thread.join(timeout=60)
      self.assertFalse(thread.is_alive())

  def request(self, path='/', method='GET', form=None, remote_addr='127.0.0.1'):
    parsed = urlsplit(path)
    body = urlencode(form or {}, doseq=True).encode('utf-8')
    environ = {}
    setup_testing_defaults(environ)
    environ.update({
      'REQUEST_METHOD': method,
      'PATH_INFO': parsed.path,
      'QUERY_STRING': parsed.query,
      'CONTENT_LENGTH': str(len(body)),
      'CONTENT_TYPE': 'application/x-www-form-urlencoded',
      'REMOTE_ADDR': remote_addr,
      'wsgi.input': BytesIO(body),
      'wsgi.errors': StringIO(),
    })
    result = {}

    def start_response(status, headers, exc_info=None):
      result['status'] = int(status.split()[0])
      result['headers'] = headers

    response_body = self.app(environ, start_response)
    try:
      result['body'] = b''.join(response_body).decode('utf-8')
    finally:
      close = getattr(response_body, 'close', None)
      if close is not None:
        close()
    return result

  def test_lists_configured_drugs_and_existing_doses(self):
    response = self.request('/doses')

    self.assertEqual(response['status'], 200)
    self.assertIn('Hydrocortisone', response['body'])
    self.assertIn('Prednisolone', response['body'])
    self.assertIn('2026-12-21', response['body'])
    self.assertIn('08:00', response['body'])

  def test_lists_doses_newest_first_across_drugs(self):
    self.config_path.write_text('''drugs:
  hc: Hydrocortisone
  pred: Prednisolone
doses:
  hc:
    - {date: 2026-12-20, time: 10:00, dose: 1}
    - {date: 2026-12-23, time: 07:00, dose: 3}
  pred:
    - {date: 2026-12-22, time: 12:00, dose: 2}
    - {date: 2026-12-23, time: 08:00, dose: 4}
    ''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    response = self.request('/doses')
    rows = response['body'].split('<tbody>', 1)[1].split('</tbody>', 1)[0]
    dose_positions = [rows.index(f'<td>{dose}</td>') for dose in (4, 3, 2, 1)]

    self.assertEqual(response['status'], 200)
    self.assertEqual(dose_positions, sorted(dose_positions))
    newest_row = rows[dose_positions[0]:dose_positions[1]]
    self.assertIn('edit_drug=pred&amp;edit_index=1', newest_row)

  def test_add_and_edit_writes_dose_yaml(self):
    added = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5.5',
    })
    self.assertEqual(added['status'], 303)

    edited = self.request('/save', 'POST', {
      'mode': 'edit',
      'original_drug': 'hc',
      'original_index': '0',
      'drug': 'pred',
      'date': '2026-12-24',
      'time': '09:30',
      'dose': '12.5',
    })
    self.assertEqual(edited['status'], 303)

    with self.output_path.open(encoding='utf-8') as output:
      saved = yaml.safe_load(output)
    self.assertNotIn('doses', saved)
    self.assertEqual(saved['hc'], [{
      'date': '2026-12-23', 'time': '07:15', 'dose': 5.5,
    }])
    self.assertEqual(saved['pred'], [{
      'date': '2026-12-24', 'time': '09:30', 'dose': 12.5,
      'repeat': {'unit': 'day', 'value': 1, 'count': 2},
    }])

  def test_comment_uncomment_and_delete_commented_doses(self):
    rejected = self.request('/doses/delete', 'POST', {
      'config': 'config.yaml', 'drug': 'hc', 'index': '0',
    })
    self.assertEqual(rejected['status'], 400)
    self.assertIn('Only commented doses can be deleted', rejected['body'])

    commented = self.request('/doses/comment', 'POST', {
      'config': 'config.yaml', 'drug': 'hc', 'index': '0', 'commented': 'true',
    })
    self.assertEqual(commented['status'], 303)
    saved = yaml.safe_load(self.output_path.read_text(encoding='utf-8'))
    self.assertTrue(saved['hc'][0]['commented'])

    page = self.request('/doses')
    self.assertIn('<tr class="commented-dose">', page['body'])
    self.assertIn('.commented-dose { color: #7a858f; }', page['body'])
    self.assertIn('>Reactivate</button>', page['body'])
    self.assertIn('onsubmit="return confirm(\'Delete this commented dose?\');"', page['body'])

    uncommented = self.request('/doses/comment', 'POST', {
      'config': 'config.yaml', 'drug': 'hc', 'index': '0', 'commented': 'false',
    })
    self.assertEqual(uncommented['status'], 303)
    saved = yaml.safe_load(self.output_path.read_text(encoding='utf-8'))
    self.assertNotIn('commented', saved['hc'][0])

    self.request('/doses/comment', 'POST', {
      'config': 'config.yaml', 'drug': 'hc', 'index': '0', 'commented': 'true',
    })
    deleted = self.request('/doses/delete', 'POST', {
      'config': 'config.yaml', 'drug': 'hc', 'index': '0',
    })
    self.assertEqual(deleted['status'], 303)
    saved = yaml.safe_load(self.output_path.read_text(encoding='utf-8'))
    self.assertEqual(saved['hc'], [])

  def test_commented_doses_are_skipped_by_graph_parser(self):
    parser = YAMLparser.__new__(YAMLparser)
    parser.drugs = {'hc': object()}
    parser.doses = {}

    parser.parse_doses({'doses': {'hc': [
      {'date': '2026-12-20', 'time': '08:00', 'dose': 5, 'commented': True},
      {'date': '2026-12-21', 'time': '08:00', 'dose': 10},
    ]}})

    self.assertEqual(len(parser.doses['hc']), 1)
    self.assertEqual(parser.doses['hc'][0]['dose'], 10.0)

  def test_repeat_pattern_can_be_added_updated_and_removed(self):
    added = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5',
      'repeat_present': '1',
      'repeat_enabled': 'on',
      'repeat_unit': 'hour',
      'repeat_value': '6',
      'repeat_count': '4',
    })
    self.assertEqual(added['status'], 303)

    with self.output_path.open(encoding='utf-8') as output:
      saved = yaml.safe_load(output)
    self.assertEqual(saved['hc'][-1]['repeat'], {
      'unit': 'hour', 'value': 6, 'count': 4,
    })

    page = self.request('/doses?edit_drug=hc&edit_index=1')
    self.assertIn('name="repeat_enabled" value="on" checked', page['body'])
    self.assertIn('<option value="hour" selected>Hour</option>', page['body'])
    self.assertIn('name="repeat_value" min="1" step="1" value="6"', page['body'])
    self.assertIn('name="repeat_count" min="1" step="1" value="4"', page['body'])

    updated = self.request('/save', 'POST', {
      'mode': 'edit',
      'original_drug': 'hc',
      'original_index': '1',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5',
      'repeat_present': '1',
      'repeat_enabled': 'on',
      'repeat_unit': 'minute',
      'repeat_value': '30',
      'repeat_count': '8',
    })
    self.assertEqual(updated['status'], 303)

    removed = self.request('/save', 'POST', {
      'mode': 'edit',
      'original_drug': 'hc',
      'original_index': '1',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5',
      'repeat_present': '1',
    })
    self.assertEqual(removed['status'], 303)

    with self.output_path.open(encoding='utf-8') as output:
      saved = yaml.safe_load(output)
    self.assertNotIn('repeat', saved['hc'][-1])

  def test_repeat_form_layout_and_day_options(self):
    response = self.request('/doses?edit_drug=hc&edit_index=0')
    body = response['body']

    self.assertIn('class="drug-field"', body)
    self.assertLess(body.index('class="drug-field"'), body.index('name="date"'))
    self.assertIn('<option value="day" selected>Day</option>', body)
    self.assertIn('<option value="hour">Hour</option>', body)
    self.assertIn('<option value="minute">Minute</option>', body)
    self.assertIn('class="button" href="/doses?config=config.yaml">Cancel Edit</a>', body)
    self.assertLess(body.index('name="dose"'), body.index('Cancel Edit'))
    self.assertIn('class="form-actions"', body)

  def test_invalid_repeat_pattern_is_rejected_without_writing(self):
    response = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5',
      'repeat_present': '1',
      'repeat_enabled': 'on',
      'repeat_unit': 'week',
      'repeat_value': '0',
      'repeat_count': 'not-a-number',
    })

    self.assertEqual(response['status'], 400)
    self.assertIn('Repeat unit must be day, hour, or minute', response['body'])
    self.assertFalse(self.output_path.exists())

  def test_invalid_dose_is_rejected_without_writing(self):
    response = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'not-configured',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': 'NaN',
    })

    self.assertEqual(response['status'], 400)
    self.assertIn('Choose a drug from the configured list', response['body'])
    self.assertFalse(self.output_path.exists())

  def test_configured_output_file_can_be_created_and_reopened(self):
    self.config_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
  pred: {name: Prednisolone, factor: 1.8}
doses:
  file: doses.yaml
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    saved = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5',
    })
    self.assertEqual(saved['status'], 303)

    self.set_app(self.make_app(self.config_path, self.output_path))
    reopened = self.request('/doses')
    self.assertEqual(reopened['status'], 200)
    self.assertIn('2026-12-23', reopened['body'])

  def test_configured_file_is_selected_as_default_output(self):
    configured_file = self.directory / 'records' / 'dose-history.yaml'
    configured_file.parent.mkdir()
    configured_file.write_text('''hc:
  - date: 2026-12-20
    time: "08:00"
    dose: 5
''', encoding='utf-8')
    self.config_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
doses:
  file: records/dose-history.yaml
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path))

    page = self.request('/doses')
    saved = self.request('/save', 'POST', {
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '5.5',
    })

    self.assertEqual(page['status'], 200)
    self.assertIn('2026-12-20', page['body'])
    self.assertIn(str(configured_file.resolve()), page['body'])
    self.assertEqual(saved['status'], 303)
    self.assertTrue(configured_file.exists())
    self.assertFalse(self.output_path.exists())
    with configured_file.open(encoding='utf-8') as output:
      saved_doses = yaml.safe_load(output)
    self.assertEqual(len(saved_doses['hc']), 2)

  def test_inline_config_can_be_selected_and_updated_in_place(self):
    inline_config = self.directory / 'inline.yaml'
    inline_config.write_text('''drugs:
  dex: {name: Dexamphetamine, factor: 1}
model:
  start_date: 2026-12-01
doses:
  dex:
    - date: 2026-12-20
      time: "08:00"
      dose: 5
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path))

    page = self.request('/doses?config=inline.yaml')
    saved = self.request('/save', 'POST', {
      'config': 'inline.yaml',
      'mode': 'add',
      'drug': 'dex',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '2.5',
    })

    self.assertEqual(page['status'], 200)
    self.assertIn('Dexamphetamine', page['body'])
    self.assertNotIn('class="config-selector"', page['body'])
    configuration_page = self.request('/configuration?config=inline.yaml')
    self.assertIn('<option value="inline.yaml" selected>', configuration_page['body'])
    self.assertEqual(saved['status'], 303)
    with inline_config.open(encoding='utf-8') as config_file:
      saved_config = yaml.safe_load(config_file)
    self.assertEqual(saved_config['model']['start_date'].isoformat(), '2026-12-01')
    self.assertEqual(len(saved_config['doses']['dex']), 2)
    self.assertFalse(self.output_path.exists())
    backups = list(self.directory.glob('.inline.yaml.backup-*'))
    self.assertEqual(len(backups), 1)
    with backups[0].open(encoding='utf-8') as backup_file:
      self.assertEqual(yaml.safe_load(backup_file)['doses']['dex'][0]['dose'], 5)

  def test_selected_config_uses_its_configured_dose_file(self):
    external_config = self.directory / 'external.yaml'
    external_doses = self.directory / 'external-doses.yaml'
    external_config.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
doses:
  file: external-doses.yaml
''', encoding='utf-8')
    external_doses.write_text('''hc:
  - date: 2026-12-20
    time: "08:00"
    dose: 5
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path))

    page = self.request('/doses?config=external.yaml')
    saved = self.request('/save', 'POST', {
      'config': 'external.yaml',
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '2.5',
    })

    self.assertEqual(page['status'], 200)
    self.assertIn('2026-12-20', page['body'])
    self.assertIn(str(external_doses.resolve()), page['body'])
    self.assertNotIn('<option value="external-doses.yaml"', page['body'])
    self.assertEqual(saved['status'], 303)
    with external_doses.open(encoding='utf-8') as doses_file:
      saved_doses = yaml.safe_load(doses_file)
    self.assertEqual(len(saved_doses['hc']), 2)
    self.assertFalse(self.output_path.exists())
    backups = list(self.directory.glob('.external-doses.yaml.backup-*'))
    self.assertEqual(len(backups), 1)
    with backups[0].open(encoding='utf-8') as backup_file:
      self.assertEqual(len(yaml.safe_load(backup_file)['hc']), 1)

  def test_dashboard_has_page_menu_and_displays_generated_charts(self):
    config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    config['graph'] = {
      'deactivate_full_plot': True,
      'plots': [
        {'title': 'First graph', 'past_days': 1},
        {'title': 'Second graph', 'past_days': 7},
      ],
    }
    self.config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))
    config_id = hashlib.sha256(b'config.yaml').hexdigest()[:16]
    chart_directory = self.app.config['plot_cache_directory'] / config_id
    chart_directory.mkdir()
    charts = (chart_directory / 'plot-1.svg', chart_directory / 'plot-2.svg')
    charts[0].write_bytes(b'first fake image')
    charts[1].write_bytes(b'second fake image')
    with patch('webGUI.dose_editor._generate_plots', return_value=charts) as generate_plots:
      page = self.request('/')
      self.wait_for_plot_generation()
      selected_page = self.request('/?config=config.yaml&chart=2')
      configuration_page = self.request('/configuration?config=config.yaml&chart=2')
      doses_page = self.request('/doses?config=config.yaml&chart=2')

    self.assertEqual(page['status'], 200)
    self.assertIn('<details class="menu" open>', page['body'])
    self.assertNotIn('class="config-selector"', page['body'])
    self.assertIn('href="/configuration?config=config.yaml&amp;chart=1"', page['body'])
    self.assertIn('href="/doses?config=config.yaml&amp;chart=1"', page['body'])
    self.assertLess(page['body'].index('>Dose editor</a>'),
                    page['body'].index('>Configuration</a>'))
    self.assertIn('<div class="chart-thumbnails" aria-label="Chart thumbnails">', page['body'])
    self.assertIn('href="/?config=config.yaml&amp;chart=1&amp;select=1&amp;graph=First+graph" aria-current="true"', page['body'])
    self.assertIn('href="/?config=config.yaml&amp;chart=2&amp;select=1&amp;graph=Second+graph"', page['body'])
    self.assertIn(f'class="selected-chart" src="/plots/{config_id}/plot-1.svg?v=', page['body'])
    self.assertIn('alt="First graph"', page['body'])
    self.assertNotIn('<figcaption>', page['body'])
    self.assertNotIn('Chart 1</figcaption>', page['body'])
    self.assertEqual(page['body'].count('class="selected-chart"'), 1)
    self.assertEqual(selected_page['status'], 200)
    self.assertIn('href="/?config=config.yaml&amp;chart=2&amp;select=1&amp;graph=Second+graph" aria-current="true"', selected_page['body'])
    self.assertIn(f'class="selected-chart" src="/plots/{config_id}/plot-2.svg?v=', selected_page['body'])
    self.assertNotIn('class="selected-chart" src="/plots/' + config_id + '/plot-1.svg', selected_page['body'])
    self.assertIn('href="/configuration?config=config.yaml&amp;chart=2"', selected_page['body'])
    self.assertIn('href="/doses?config=config.yaml&amp;chart=2"', selected_page['body'])
    self.assertIn('href="/?config=config.yaml&amp;chart=2&amp;select=1"', configuration_page['body'])
    self.assertIn('class="config-selector"', configuration_page['body'])
    self.assertNotIn('class="config-selector"', doses_page['body'])
    self.assertIn('href="/?config=config.yaml&amp;chart=2&amp;select=1"', doses_page['body'])
    self.assertIn('name="chart" value="2"', doses_page['body'])
    self.assertEqual([(call_args.args[0], call_args.args[2])
                      for call_args in generate_plots.call_args_list], [
      (self.config_path.resolve(), 'First graph'),
      (self.config_path.resolve(), 'Second graph'),
    ])
    self.assertTrue(all(Path(call_args.args[1]).parent == chart_directory
                        and Path(call_args.args[1]).name.startswith('.generating-')
                        for call_args in generate_plots.call_args_list))
    image = self.request(f'/plots/{config_id}/plot-1.svg')
    self.assertEqual(image['status'], 200)
    self.assertTrue(dict(image['headers'])['Content-Type'].startswith('image/svg+xml'))
    self.assertEqual(image['body'], 'first fake image')

  def test_dashboard_regenerates_charts_after_cache_expires(self):
    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'fake image')

    now = [0]
    with patch('webGUI.dose_editor._generate_plots', return_value=(chart,)) as generate_plots, \
        patch('webGUI.dose_editor.monotonic', side_effect=lambda: now[0]):
      self.request('/')
      self.wait_for_plot_generation()
      now[0] = 119
      self.request('/')
      now[0] = 120
      self.request('/')
      self.wait_for_plot_generation()

    self.assertEqual(generate_plots.call_count, 2)

  def test_stale_chart_is_served_while_persistent_cache_is_regenerated(self):
    config_id = hashlib.sha256(b'config.yaml').hexdigest()[:16]
    chart_directory = self.app.config['plot_cache_directory'] / config_id
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'stale image')
    self.config_path.write_text(self.config_path.read_text(encoding='utf-8') + '\n# changed\n',
                                encoding='utf-8')
    generation_started = Event()
    finish_generation = Event()

    def generate(config_path, output_directory, title):
      generation_started.set()
      if not finish_generation.wait(timeout=1):
        raise TimeoutError('The test did not release chart generation')
      output_directory.mkdir(parents=True, exist_ok=True)
      fresh_chart = output_directory / 'plot-1.svg'
      fresh_chart.write_bytes(b'fresh image')
      return (fresh_chart,)

    try:
      with patch('webGUI.dose_editor._generate_plots', side_effect=generate):
        page = self.request('/')
        self.assertTrue(generation_started.wait(timeout=5))
        image = self.request(f'/plots/{config_id}/plot-1.svg')
        self.assertEqual(page['status'], 200)
        self.assertIn('data-refreshing="true"', page['body'])
        self.assertEqual(image['status'], 200)
        self.assertEqual(image['body'], 'stale image')
        self.assertEqual(chart.read_bytes(), b'stale image')
        finish_generation.set()
        self.wait_for_plot_generation()

      refreshed = self.request(f'/plots/{config_id}/plot-1.svg')
      self.assertEqual(refreshed['body'], 'fresh image')
    finally:
      finish_generation.set()

  def test_missing_selected_chart_uses_an_available_stale_chart(self):
    config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    config['graph'] = {
      'deactivate_full_plot': True,
      'plots': [
        {'title': 'Existing graph', 'past_days': 1},
        {'title': 'New graph', 'past_days': 7},
      ],
    }
    self.config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))
    config_id = hashlib.sha256(b'config.yaml').hexdigest()[:16]
    chart_directory = self.app.config['plot_cache_directory'] / config_id
    chart_directory.mkdir()
    stale_chart = chart_directory / 'plot-1.svg'
    stale_chart.write_bytes(b'stale graph')
    generation_started = Event()
    finish_generation = Event()

    def generate(config_path, output_directory, title):
      generation_started.set()
      if not finish_generation.wait(timeout=1):
        raise TimeoutError('The test did not release chart generation')
      output_directory.mkdir(parents=True, exist_ok=True)
      chart_number = 2 if title == 'New graph' else 1
      fresh_chart = output_directory / f'plot-{chart_number}.svg'
      fresh_chart.write_bytes(f'fresh {title}'.encode('utf-8'))
      return (fresh_chart,)

    try:
      with patch('webGUI.dose_editor._generate_plots', side_effect=generate):
        page = self.request('/?chart=2')
        self.assertTrue(generation_started.wait(timeout=5))
        self.assertEqual(page['status'], 200)
        self.assertIn(f'class="selected-chart" src="/plots/{config_id}/plot-1.svg?v=',
                      page['body'])
        self.assertIn('alt="Stale chart from Existing graph while New graph is being generated"',
                      page['body'])
        self.assertEqual(page['body'].count(f'src="/plots/{config_id}/plot-1.svg?v='), 3)
        finish_generation.set()
        self.wait_for_plot_generation()

      refreshed = self.request('/?chart=2')
      self.assertIn(f'class="selected-chart" src="/plots/{config_id}/plot-2.svg?v=',
                    refreshed['body'])
    finally:
      finish_generation.set()

  def test_plot_cache_defaults_to_webgui_cache_directory(self):
    app = create_app(self.config_path, self.output_path)

    self.assertEqual(app.config['plot_cache_directory'],
                     Path(__file__).resolve().parents[1] / 'webGUI' / 'cache')

  def test_saving_dose_triggers_cached_chart_regeneration(self):
    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'fake image')

    with patch('webGUI.dose_editor._generate_plots', return_value=(chart,)) as generate_plots:
      self.request('/')
      self.wait_for_plot_generation()
      saved = self.request('/save', 'POST', {
        'mode': 'add',
        'drug': 'hc',
        'date': '2026-12-23',
        'time': '07:15',
        'dose': '5',
      })
      self.assertEqual(saved['status'], 303)
      self.wait_for_plot_generation()
      self.assertEqual(generate_plots.call_count, 2)

      dashboard = self.request('/')

    self.assertEqual(dashboard['status'], 200)
    self.assertEqual(generate_plots.call_count, 2)

  def test_saving_dose_regenerates_persistent_charts_after_restart(self):
    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'stale image')

    def generate(config_path, output_directory, title):
      fresh_chart = output_directory / 'plot-1.svg'
      fresh_chart.write_bytes(b'fresh image')
      return (fresh_chart,)

    with patch('webGUI.dose_editor._generate_plots', side_effect=generate) as generate_plots:
      saved = self.request('/save', 'POST', {
        'mode': 'add',
        'drug': 'hc',
        'date': '2026-12-23',
        'time': '07:15',
        'dose': '5',
      })
      self.assertEqual(saved['status'], 303)
      self.wait_for_plot_generation()

    self.assertEqual(generate_plots.call_count, 1)
    self.assertEqual(chart.read_bytes(), b'fresh image')

  def test_dashboard_can_force_chart_regeneration_and_shows_countdown(self):
    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'fake image')

    with patch('webGUI.dose_editor._generate_plots', return_value=(chart,)) as generate_plots:
      page = self.request('/')
      self.wait_for_plot_generation()
      regenerated = self.request('/?config=config.yaml&chart=1&regenerate=1')
      self.wait_for_plot_generation()

    self.assertEqual(page['status'], 200)
    self.assertIn('name="regenerate" value="1"', page['body'])
    self.assertIn('id="plot-cache-countdown"', page['body'])
    self.assertIn('data-seconds="120">02:00</span>', page['body'])
    self.assertIn('const reloadWhenExpired = true;', page['body'])
    self.assertIn('class="refresh-button" type="submit" name="regenerate" value="1"', page['body'])
    self.assertIn('aria-label="Regenerate pictures" title="Regenerate pictures">', page['body'])
    self.assertIn('.plot-controls { align-items: center; display: flex;', page['body'])
    self.assertIn('justify-content: flex-end; margin-top: .5rem;', page['body'])
    self.assertIn('.plot-controls p { font-size: .75rem;', page['body'])
    self.assertIn('class="selected-chart-container" style="width: 100%"><img class="selected-chart"',
                  page['body'])
    self.assertIn('alt="Full View"><div class="plot-controls">', page['body'])
    self.assertLess(page['body'].index('Cached pictures expire in'),
                    page['body'].index('class="refresh-button"'))
    self.assertNotIn('position: absolute;', page['body'][page['body'].index('.plot-controls {'):page['body'].index('.plot-controls p {')])
    self.assertEqual(regenerated['status'], 200)
    self.assertEqual(generate_plots.call_count, 2)

  def test_regeneration_generates_selected_title_before_other_graphs(self):
    config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    config['graph'] = {
      'deactivate_full_plot': True,
      'plots': [
        {'title': 'Morning', 'past_days': 1},
        {'title': 'Evening', 'past_days': 7},
      ],
    }
    self.config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))
    config_id = hashlib.sha256(b'config.yaml').hexdigest()[:16]
    chart_directory = self.app.config['plot_cache_directory'] / config_id
    call_titles = []

    def generate(config_path, output_directory, title):
      call_titles.append(title)
      chart_path = output_directory / f'plot-{("Morning", "Evening").index(title) + 1}.svg'
      chart_path.parent.mkdir(parents=True, exist_ok=True)
      chart_path.write_text(title, encoding='utf-8')
      return (chart_path,)

    with patch('webGUI.dose_editor._generate_plots', side_effect=generate):
      page = self.request('/?config=config.yaml&chart=2&graph=Evening&regenerate=1')
      self.assertIn('data-pending="true"', page['body'])
      self.assertIn("image.addEventListener('error', retryImage)", page['body'])
      self.wait_for_plot_generation()

    self.assertEqual(page['status'], 200)
    self.assertIn(f'class="selected-chart" src="/plots/{config_id}/plot-2.svg?v=', page['body'])
    self.assertEqual(call_titles, ['Evening', 'Morning'])

  def test_options_change_and_persist_cache_settings(self):
    page = self.request('/options', remote_addr='203.0.113.8')

    self.assertEqual(page['status'], 200)
    self.assertIn('href="/options?config=config.yaml" aria-current="page"', page['body'])
    self.assertIn('role="tablist" aria-label="Options sections"', page['body'])
    self.assertIn('aria-selected="true" aria-controls="options-panel-0"', page['body'])
    self.assertIn('>Caching</button>', page['body'])
    self.assertIn('>Backups</button>', page['body'])
    self.assertIn('>Web Server</button>', page['body'])
    self.assertIn('name="cache_minutes" min="1" max="1440"', page['body'])
    self.assertIn('<select name="chart_size">', page['body'])
    self.assertIn('<option value="100" selected>100%</option>', page['body'])
    self.assertIn('<option value="125">125%</option>', page['body'])
    self.assertIn('<option value="150">150%</option>', page['body'])
    self.assertIn('<option value="200">200%</option>', page['body'])
    self.assertIn('name="auto_regenerate" value="on" checked', page['body'])
    self.assertIn('name="backup_copies" min="1"', page['body'])
    self.assertIn('name="daily_backup_days" min="0"', page['body'])
    self.assertIn('name="weekly_backup_weeks" min="0"', page['body'])
    self.assertIn('name="monthly_backup_months" min="0"', page['body'])
    self.assertIn('name="server_host"', page['body'])
    self.assertIn('name="server_port" min="1" max="65535"', page['body'])
    self.assertIn('name="allowed_networks" rows="4"', page['body'])
    backups_tab = self.request('/options?tab=Backups')
    self.assertIn('id="options-tab-1" role="tab" aria-selected="true"', backups_tab['body'])
    self.assertIn('id="options-panel-1" role="tabpanel" aria-labelledby="options-tab-1"',
                  backups_tab['body'])

    saved = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'options_tab': 'Caching',
      'cache_minutes': '5',
      'auto_regenerate': 'on',
      'chart_size': '150',
      'backup_copies': '3',
      'daily_backup_days': '7',
      'weekly_backup_weeks': '4',
      'monthly_backup_months': '12',
      'server_host': '0.0.0.0',
      'server_port': '9999',
      'allowed_networks': '10.1.5.0/24\n127.0.0.1\n2001:db8::1',
    })

    self.assertEqual(saved['status'], 303)
    settings_path = self.app.config['options_path']
    self.assertEqual(settings_path.name, 'webGUI.yaml')
    self.assertEqual(yaml.safe_load(settings_path.read_text(encoding='utf-8')),
                     {'Caching': {'cache_minutes': 5, 'auto_regenerate': True, 'chart_size': 150},
                      'Backups': {'backup_copies': 3, 'daily_backup_days': 7,
                                  'weekly_backup_weeks': 4, 'monthly_backup_months': 12},
                      'Web Server': {'host': '0.0.0.0', 'port': 9999,
                                     'allowed_networks': ['10.1.5.0/24', '127.0.0.1',
                                                          '2001:db8::1']}})
    self.set_app(self.make_app(self.config_path))
    persisted = self.request('/options')
    self.assertIn('value="5" required', persisted['body'])
    self.assertIn('<option value="150" selected>150%</option>', persisted['body'])
    self.assertIn('name="auto_regenerate" value="on" checked', persisted['body'])
    self.assertIn('name="server_host" value="0.0.0.0"', persisted['body'])
    self.assertIn('name="server_port" min="1" max="65535" step="1" value="9999"',
                  persisted['body'])
    self.assertIn('name="allowed_networks" rows="4" spellcheck="false">10.1.5.0/24\n127.0.0.1\n2001:db8::1</textarea>',
                  persisted['body'])
    self.assertEqual(self.app.config['server_host'], '0.0.0.0')
    self.assertEqual(self.app.config['server_port'], 9999)
    self.assertEqual(self.app.config['server_allowed_networks'],
                     ['10.1.5.0/24', '127.0.0.1', '2001:db8::1'])

    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'fake image')
    with patch('webGUI.dose_editor._generate_plots', return_value=(chart,)), \
        patch('webGUI.dose_editor.monotonic', side_effect=(0, 0, 0)):
      dashboard = self.request('/')
    self.assertIn('data-seconds="300">05:00</span>', dashboard['body'])
    self.assertIn('class="selected-chart-container" style="width: 150%"><img class="selected-chart"',
                  dashboard['body'])
    self.assertIn('alt="Full View"><div class="plot-controls">', dashboard['body'])

  def test_webgui_settings_file_uses_named_sections(self):
    settings_path = Path(__file__).resolve().parents[1] / 'configurations' / 'webGUI.yaml'
    settings = yaml.safe_load(settings_path.read_text(encoding='utf-8'))

    self.assertEqual(set(settings), {'Caching', 'Backups', 'Web Server'})
    self.assertEqual(settings['Caching']['chart_size'], 200)
    self.assertEqual(settings['Backups']['backup_copies'], 5)
    self.assertEqual({key: settings['Web Server'][key] for key in ('host', 'port')},
                     {'host': '127.0.0.1', 'port': 8888})
    self.assertIsInstance(settings['Web Server']['allowed_networks'], list)

  def test_existing_json_options_are_loaded_and_saved_as_yaml(self):
    legacy_settings_path = self.directory / '.hormone_levels_webgui.json'
    legacy_settings_path.write_text(
      '{"cache_minutes": 5, "auto_regenerate": false, "chart_size": 125}\n',
      encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    page = self.request('/options')

    self.assertEqual(page['status'], 200)
    self.assertIn('value="5" required', page['body'])
    self.assertIn('<option value="125" selected>125%</option>', page['body'])

    saved = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'cache_minutes': '5',
      'chart_size': '125',
      'backup_copies': '10',
      'daily_backup_days': '7',
      'weekly_backup_weeks': '4',
      'monthly_backup_months': '12',
    })

    self.assertEqual(saved['status'], 303)
    settings_path = self.directory / 'webGUI.yaml'
    self.assertEqual(yaml.safe_load(settings_path.read_text(encoding='utf-8')),
                     {'Caching': {'cache_minutes': 5, 'auto_regenerate': False, 'chart_size': 125},
                      'Backups': {'backup_copies': 10, 'daily_backup_days': 7,
                                  'weekly_backup_weeks': 4, 'monthly_backup_months': 12},
                      'Web Server': {'host': '127.0.0.1', 'port': 8888,
                                     'allowed_networks': []}})

  def test_nested_options_load_and_configure_web_server(self):
    settings_path = self.directory / 'webGUI.yaml'
    settings_path.write_text('''Caching:
  cache_minutes: 8
  auto_regenerate: false
  chart_size: 125
Backups:
  backup_copies: 2
  daily_backup_days: 5
  weekly_backup_weeks: 3
  monthly_backup_months: 9
Web Server:
  host: 192.0.2.10
  port: 8765
  allowed_networks:
    - 10.1.5.0/24
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    page = self.request('/options?tab=Web%20Server', remote_addr='10.1.5.42')

    self.assertEqual(page['status'], 200)
    self.assertIn('value="8" required', page['body'])
    self.assertIn('name="server_host" value="192.0.2.10"', page['body'])
    self.assertIn('name="server_port" min="1" max="65535" step="1" value="8765"',
                  page['body'])
    self.assertIn('name="allowed_networks" rows="4" spellcheck="false">10.1.5.0/24</textarea>',
                  page['body'])
    self.assertEqual(self.app.config['server_host'], '192.0.2.10')
    self.assertEqual(self.app.config['server_port'], 8765)
    self.assertEqual(self.app.config['server_allowed_networks'], ['10.1.5.0/24'])

  def test_invalid_web_server_settings_are_rejected(self):
    form = {
      'config': 'config.yaml',
      'options_tab': 'Web Server',
      'cache_minutes': '5',
      'chart_size': '100',
      'backup_copies': '10',
      'daily_backup_days': '7',
      'weekly_backup_weeks': '4',
      'monthly_backup_months': '12',
      'server_host': '   ',
      'server_port': '65536',
    }
    page = self.request('/options', 'POST', form)

    self.assertEqual(page['status'], 400)
    self.assertIn('Web server host must be a non-empty hostname or IP address', page['body'])
    self.assertIn('id="options-tab-2" role="tab" aria-selected="true"', page['body'])
    self.assertFalse((self.directory / 'webGUI.yaml').exists())

    form.update({'server_host': '127.0.0.1', 'server_port': '65536'})
    page = self.request('/options', 'POST', form)

    self.assertEqual(page['status'], 400)
    self.assertIn('Web server port must be between 1 and 65535', page['body'])
    self.assertFalse((self.directory / 'webGUI.yaml').exists())

    form.update({'server_host': '127.0.0.1', 'server_port': '8888',
                 'allowed_networks': '10.1.5.0/33'})
    page = self.request('/options', 'POST', form)

    self.assertEqual(page['status'], 400)
    self.assertIn('Invalid allowed IP address or network: 10.1.5.0/33', page['body'])
    self.assertFalse((self.directory / 'webGUI.yaml').exists())

  def test_web_server_allowed_networks_filter_request_peers(self):
    settings_path = self.directory / 'webGUI.yaml'
    settings_path.write_text('''Caching: {cache_minutes: 5, auto_regenerate: true, chart_size: 100}
Backups: {backup_copies: 10, daily_backup_days: 7, weekly_backup_weeks: 4, monthly_backup_months: 12}
Web Server:
  host: 0.0.0.0
  port: 8888
  allowed_networks: [10.1.5.0/24, 2001:db8::1]
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    inside_network = self.request('/options', remote_addr='10.1.5.42')
    outside_network = self.request('/options', remote_addr='10.1.6.42')
    allowed_ipv6 = self.request('/options', remote_addr='2001:db8::1')
    denied_ipv6 = self.request('/options', remote_addr='2001:db8::2')
    mapped_ipv4 = self.request('/options', remote_addr='::ffff:10.1.5.42')

    self.assertEqual(inside_network['status'], 200)
    self.assertEqual(outside_network['status'], 403)
    self.assertEqual(allowed_ipv6['status'], 200)
    self.assertEqual(denied_ipv6['status'], 403)
    self.assertEqual(mapped_ipv4['status'], 200)

  def test_invalid_persisted_allowed_network_fails_closed(self):
    (self.directory / 'webGUI.yaml').write_text(
      'Web Server:\n  allowed_networks: [not-an-ip]\n', encoding='utf-8')

    with self.assertRaisesRegex(ValueError, 'Invalid Web Server allowed_networks'):
      self.make_app(self.config_path, self.output_path)

    (self.directory / 'webGUI.yaml').write_text('Web Server: null\n', encoding='utf-8')
    with self.assertRaisesRegex(ValueError, 'Web Server settings must be a mapping'):
      self.make_app(self.config_path, self.output_path)

  def test_main_uses_saved_web_server_settings_and_cli_overrides(self):
    (self.directory / 'webGUI.yaml').write_text('''Caching: {cache_minutes: 5, auto_regenerate: true, chart_size: 100}
Backups: {backup_copies: 10, daily_backup_days: 7, weekly_backup_weeks: 4, monthly_backup_months: 12}
Web Server: {host: 192.0.2.10, port: 8765}
''', encoding='utf-8')

    with patch('sys.argv', ['dose_editor.py', str(self.config_path)]), \
        patch('webGUI.dose_editor.run') as run_server:
      main()
      saved_app = run_server.call_args.kwargs['app']
      self.assertEqual(run_server.call_args.kwargs['host'], '192.0.2.10')
      self.assertEqual(run_server.call_args.kwargs['port'], 8765)

    with patch('sys.argv', ['dose_editor.py', str(self.config_path), '--host', '127.0.0.1',
                            '--port', '9999']), \
        patch('webGUI.dose_editor.run') as run_server:
      main()
      override_app = run_server.call_args.kwargs['app']
      self.assertEqual(run_server.call_args.kwargs['host'], '127.0.0.1')
      self.assertEqual(run_server.call_args.kwargs['port'], 9999)

  def test_existing_options_without_backup_retention_use_defaults(self):
    settings_path = self.app.config['options_path']
    settings_path.write_text(
      '{"cache_minutes": 5, "auto_regenerate": false, "chart_size": 125}\n',
      encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    page = self.request('/options')

    self.assertEqual(page['status'], 200)
    self.assertIn('name="backup_copies" min="1" max="9999" step="1" value="10"', page['body'])
    self.assertIn('name="daily_backup_days" min="0" max="9999" step="1" value="7"', page['body'])
    self.assertIn('name="weekly_backup_weeks" min="0" max="9999" step="1" value="4"', page['body'])
    self.assertIn('name="monthly_backup_months" min="0" max="9999" step="1" value="12"', page['body'])

  def test_backup_retention_keeps_recent_and_first_daily_weekly_monthly_copies(self):
    target_path = self.directory / 'retained.yaml'
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    backup_times = (
      datetime(2026, 12, 24, 12, tzinfo=timezone.utc),
      datetime(2026, 12, 24, 10, tzinfo=timezone.utc),
      datetime(2026, 12, 23, 10, tzinfo=timezone.utc),
      datetime(2026, 12, 20, 10, tzinfo=timezone.utc),
      datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
      datetime(2026, 11, 15, 10, tzinfo=timezone.utc),
      datetime(2026, 10, 15, 10, tzinfo=timezone.utc),
    )
    backups = []
    for backup_time in backup_times:
      stamp = backup_time.strftime('%Y%m%dT%H%M%S.%f%z')
      backup_path = target_path.with_name(f'.{target_path.name}.backup-{stamp}')
      backup_path.write_text('old copy', encoding='utf-8')
      backups.append(backup_path)

    _prune_backups(target_path, {
      'backup_copies': 1,
      'daily_backup_days': 2,
      'weekly_backup_weeks': 2,
      'monthly_backup_months': 2,
    }, now)

    self.assertEqual({path for path in backups if path.exists()},
                     {backups[0], backups[1], backups[2], backups[3], backups[4], backups[5]})

  def test_calendar_backup_does_not_count_toward_recent_backup_copies(self):
    target_path = self.directory / 'retained.yaml'
    now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    backup_times = (
      datetime(2026, 12, 24, 10, tzinfo=timezone.utc),
      datetime(2026, 12, 23, 10, tzinfo=timezone.utc),
    )
    backups = []
    for backup_time in backup_times:
      stamp = backup_time.strftime('%Y%m%dT%H%M%S.%f%z')
      backup_path = target_path.with_name(f'.{target_path.name}.backup-{stamp}')
      backup_path.write_text('old copy', encoding='utf-8')
      backups.append(backup_path)

    _prune_backups(target_path, {
      'backup_copies': 1,
      'daily_backup_days': 1,
      'weekly_backup_weeks': 0,
      'monthly_backup_months': 0,
    }, now)

    self.assertEqual({path for path in backups if path.exists()}, set(backups))

  def test_backups_page_shows_file_versions_and_colored_diff(self):
    current_text = self.config_path.read_text(encoding='utf-8')
    old_text = current_text.replace('factor: 1', 'factor: 1.5', 1)
    older_text = current_text.replace('factor: 1', 'factor: 2', 1)
    first_backup = self.config_path.with_name(
      f'.{self.config_path.name}.backup-20261223T080000.000000+0000')
    second_backup = self.config_path.with_name(
      f'.{self.config_path.name}.backup-20261224T080000.000000+0000')
    first_backup.write_text(older_text, encoding='utf-8')
    second_backup.write_text(old_text, encoding='utf-8')
    file_id = hashlib.sha256(str(self.config_path.resolve()).encode('utf-8')).hexdigest()

    page = self.request(
      f'/backups?{urlencode({"file": file_id, "version": second_backup.name, "compare": first_backup.name})}')

    self.assertEqual(page['status'], 200)
    self.assertIn('Backups', page['body'])
    self.assertIn('name="version"', page['body'])
    self.assertIn('name="compare"', page['body'])
    self.assertIn('name="file" value="' + file_id + '"', page['body'])
    self.assertIn(old_text, page['body'])
    self.assertIn('class="diff-add"', page['body'])
    self.assertIn('class="diff-remove"', page['body'])
    self.assertIn('config.yaml', page['body'])
    self.assertIn('doses.yaml', page['body'])

  def test_backup_restore_saves_current_version_before_replacing(self):
    current_text = self.config_path.read_text(encoding='utf-8')
    backup_text = current_text.replace('factor: 1', 'factor: 1.5', 1)
    backup_path = self.config_path.with_name(
      f'.{self.config_path.name}.backup-20261223T080000.000000+0000')
    backup_path.write_text(backup_text, encoding='utf-8')
    file_id = hashlib.sha256(str(self.config_path.resolve()).encode('utf-8')).hexdigest()

    restored = self.request('/backups/restore', 'POST', {
      'config': 'config.yaml',
      'file': file_id,
      'backup': backup_path.name,
    })

    self.assertEqual(restored['status'], 303)
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), backup_text)
    fresh_backups = list(self.directory.glob('.config.yaml.backup-*'))
    self.assertEqual(len(fresh_backups), 2)
    fresh_backup = next(path for path in fresh_backups if path != backup_path)
    self.assertEqual(fresh_backup.read_text(encoding='utf-8'), current_text)
    location = urlsplit(dict(restored['headers'])['Location'])
    self.assertEqual(location.path, '/backups')
    self.assertIn('restored=1', location.query)
    restored_page = self.request(f'{location.path}?{location.query}')
    self.assertIn('Backup restored. The previous current version was backed up.',
                  restored_page['body'])

  def test_backup_restore_rejects_unknown_file_or_backup(self):
    original = self.config_path.read_text(encoding='utf-8')
    file_id = hashlib.sha256(str(self.config_path.resolve()).encode('utf-8')).hexdigest()

    unknown_file = self.request('/backups/restore', 'POST', {
      'config': 'config.yaml',
      'file': 'not-a-managed-file',
      'backup': '../outside.yaml',
    })
    traversal_backup = self.request('/backups/restore', 'POST', {
      'config': 'config.yaml',
      'file': file_id,
      'backup': '../outside.yaml',
    })

    self.assertEqual(unknown_file['status'], 400)
    self.assertEqual(traversal_backup['status'], 400)
    self.assertIn('Choose a file and backup from the list', traversal_backup['body'])
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), original)
    self.assertFalse(list(self.directory.glob('.config.yaml.backup-*')))

  def test_backup_restore_supports_separate_dose_storage(self):
    current_doses = ('hc:\n  - {date: 2026-12-21, time: "08:00", dose: 5}\n')
    old_doses = ('hc:\n  - {date: 2026-12-21, time: "08:00", dose: 4}\n')
    self.output_path.write_text(current_doses, encoding='utf-8')
    backup_path = self.output_path.with_name(
      f'.{self.output_path.name}.backup-20261223T080000.000000+0000')
    backup_path.write_text(old_doses, encoding='utf-8')
    file_id = hashlib.sha256(str(self.output_path.resolve()).encode('utf-8')).hexdigest()

    restored = self.request('/backups/restore', 'POST', {
      'config': 'config.yaml',
      'file': file_id,
      'backup': backup_path.name,
    })

    self.assertEqual(restored['status'], 303)
    self.assertEqual(self.output_path.read_text(encoding='utf-8'), old_doses)
    fresh_backup = next(path for path in self.directory.glob('.doses.yaml.backup-*')
                        if path != backup_path)
    self.assertEqual(fresh_backup.read_text(encoding='utf-8'), current_doses)

  def test_dose_save_applies_configured_backup_count(self):
    self.output_path.write_text('hc:\n  - {date: 2026-12-20, time: "08:00", dose: 5}\n',
                                encoding='utf-8')
    for index in range(3):
      backup_path = self.output_path.with_name(
        f'.{self.output_path.name}.backup-2026122{index + 1}T080000.000000+0000')
      backup_path.write_text(f'old version {index}', encoding='utf-8')
    options = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'cache_minutes': '2',
      'chart_size': '100',
      'backup_copies': '1',
      'daily_backup_days': '0',
      'weekly_backup_weeks': '0',
      'monthly_backup_months': '0',
    })

    saved = self.request('/save', 'POST', {
      'config': 'config.yaml',
      'mode': 'add',
      'drug': 'hc',
      'date': '2026-12-23',
      'time': '07:15',
      'dose': '2.5',
    })

    self.assertEqual(options['status'], 303)
    self.assertEqual(saved['status'], 303)
    self.assertEqual(len(list(self.directory.glob('.doses.yaml.backup-*'))), 1)

  def test_invalid_backup_retention_settings_are_rejected(self):
    for field, value, message in (
      ('backup_copies', '0', 'Recent backup copies must be between 1 and 9999'),
      ('daily_backup_days', '-1', 'Daily backup days must be a whole number between 0 and 9999'),
      ('weekly_backup_weeks', '10000', 'Weekly backup weeks must be between 0 and 9999'),
      ('monthly_backup_months', 'many', 'Monthly backup months must be a whole number between 0 and 9999'),
    ):
      with self.subTest(field=field):
        form = {
          'config': 'config.yaml',
          'cache_minutes': '2',
          'chart_size': '100',
          'backup_copies': '2',
          'daily_backup_days': '7',
          'weekly_backup_weeks': '4',
          'monthly_backup_months': '12',
        }
        form[field] = value
        response = self.request('/options', 'POST', form)

        self.assertEqual(response['status'], 400)
        self.assertIn(message, response['body'])
        self.assertFalse(self.app.config['options_path'].exists())

  def test_invalid_cache_lifetime_is_rejected(self):
    response = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'cache_minutes': '0',
    })

    self.assertEqual(response['status'], 400)
    self.assertIn('Cache lifetime must be a positive whole number of minutes', response['body'])
    self.assertFalse(self.app.config['options_path'].exists())

  def test_invalid_chart_size_is_rejected(self):
    response = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'cache_minutes': '2',
      'chart_size': '60',
    })

    self.assertEqual(response['status'], 400)
    self.assertIn('Chart width must be one of: 50%, 75%, 100%, 125%, 150%, or 200%', response['body'])
    self.assertFalse(self.app.config['options_path'].exists())

  def test_manual_expiry_waits_for_chart_selection_to_regenerate(self):
    saved_options = self.request('/options', 'POST', {
      'config': 'config.yaml',
      'cache_minutes': '1',
    })
    self.assertEqual(saved_options['status'], 303)
    chart_directory = self.app.config['plot_cache_directory'] / hashlib.sha256(
      b'config.yaml').hexdigest()[:16]
    chart_directory.mkdir()
    chart = chart_directory / 'plot-1.svg'
    chart.write_bytes(b'fake image')

    now = [0]
    with patch('webGUI.dose_editor._generate_plots', return_value=(chart,)) as generate_plots, \
        patch('webGUI.dose_editor.monotonic', side_effect=lambda: now[0]):
      self.request('/')
      self.wait_for_plot_generation()
      now[0] = 60
      expired = self.request('/?chart=1')
      selected = self.request('/?chart=1&select=1')
      self.wait_for_plot_generation()
      refreshed = self.request('/?chart=1&select=1')

    self.assertIn('data-seconds="0">00:00</span>', expired['body'])
    self.assertIn('const reloadWhenExpired = false;', expired['body'])
    self.assertEqual(generate_plots.call_count, 2)
    self.assertEqual(selected['status'], 200)
    self.assertIn('data-seconds="60">01:00</span>', refreshed['body'])

  def test_configuration_page_shows_selected_yaml(self):
    inline_config = self.directory / 'inline.yaml'
    inline_config.write_text('''drugs:
  dex: Dexamphetamine
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path))

    page = self.request('/configuration?config=inline.yaml')

    self.assertEqual(page['status'], 200)
    self.assertIn('Contents of <strong>inline.yaml</strong>', page['body'])
    self.assertIn('Dexamphetamine', page['body'])
    self.assertIn('name="drug_factor" min="0" step="any" value="1"', page['body'])
    self.assertIn('<option value="inline.yaml" selected>', page['body'])
    for name in _available_drug_names():
      self.assertIn(f'<option value="{name}"', page['body'])

  def test_configuration_page_can_create_valid_yaml_configuration(self):
    page = self.request('/configuration')
    self.assertIn('name="filename"', page['body'])
    self.assertIn('action="/configuration/create"', page['body'])

    created = self.request('/configuration/create', 'POST', {
      'config': 'config.yaml',
      'filename': 'new-config.yaml',
    })

    self.assertEqual(created['status'], 303)
    created_location = urlsplit(dict(created['headers'])['Location'])
    self.assertEqual(created_location.path, '/configuration')
    self.assertEqual(created_location.query, 'config=new-config.yaml&created=1')
    new_path = self.directory / 'new-config.yaml'
    self.assertTrue(new_path.is_file())
    with new_path.open(encoding='utf-8') as config_file:
      data = yaml.safe_load(config_file)
    self.assertTrue(data['drugs'])
    self.assertIn('start_date', data['model'])
    self.assertEqual(data['graph']['plots'][0]['title'], 'Full View')
    parser = YAMLparser(new_path)
    self.assertTrue(parser.drugs)
    self.assertEqual(parser.graph['plots'][0]['title'], 'Full View')
    self.assertEqual(sum(len(doses) for doses in parser.doses.values()), 1)
    created_page = self.request('/configuration?config=new-config.yaml&created=1')
    self.assertIn('<option value="new-config.yaml" selected>', created_page['body'])
    self.assertIn('Configuration file created.', created_page['body'])
    self.assertEqual(self.request('/doses?config=new-config.yaml')['status'], 200)

  def test_configuration_create_rejects_traversal_and_existing_files(self):
    outside_path = self.directory.parent / 'outside-config.yaml'
    invalid = self.request('/configuration/create', 'POST', {
      'config': 'config.yaml',
      'filename': '../outside-config.yaml',
    })
    self.assertEqual(invalid['status'], 400)
    self.assertFalse(outside_path.exists())

    self.config_path.write_text('original config', encoding='utf-8')
    existing = self.request('/configuration/create', 'POST', {
      'config': 'config.yaml',
      'filename': 'config.yaml',
    })
    self.assertEqual(existing['status'], 400)
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), 'original config')

  def test_configuration_can_be_archived_and_default_moves_to_active_file(self):
    other_path = self.directory / 'other.yaml'
    other_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    archived = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})

    self.assertEqual(archived['status'], 303)
    archived_location = urlsplit(dict(archived['headers'])['Location'])
    self.assertEqual(archived_location.path, '/configuration')
    self.assertEqual(archived_location.query,
                     'config=other.yaml&archived=1&files_tab=archive')
    archive_path = self.directory / 'archive' / 'config.yaml'
    self.assertTrue(archive_path.is_file())
    self.assertFalse(self.config_path.exists())
    archived_page = self.request('/configuration?config=other.yaml&archived=1')
    self.assertIn('Configuration archived.', archived_page['body'])
    self.assertNotIn('<option value="config.yaml"', archived_page['body'])
    self.assertIn('<option value="other.yaml" selected>', archived_page['body'])
    self.assertEqual(self.request('/doses')['status'], 200)

  def test_configuration_archive_and_restore_moves_configured_dose_file(self):
    other_path = self.directory / 'other.yaml'
    other_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.config_path.write_text(f'''drugs:
  hc:
    name: Hydrocortisone
    factor: 1
model:
  start_date: 2026-12-01
doses:
  file: "{self.output_path}"
''', encoding='utf-8')
    dose_contents = 'hc:\n  - {date: 2026-12-21, time: "08:00", dose: 5}\n'
    self.output_path.write_text(dose_contents, encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    archived = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})

    self.assertEqual(archived['status'], 303)
    archive_directory = self.directory / 'archive'
    archived_config = archive_directory / 'config.yaml'
    archived_doses = archive_directory / 'doses.yaml'
    self.assertTrue(archived_config.is_file())
    self.assertTrue(archived_doses.is_file())
    self.assertFalse(self.config_path.exists())
    self.assertFalse(self.output_path.exists())

    restored = self.request('/configuration/restore', 'POST', {
      'config': 'other.yaml',
      'filename': 'config.yaml',
    })

    self.assertEqual(restored['status'], 303)
    self.assertTrue(self.config_path.is_file())
    self.assertEqual(self.output_path.read_text(encoding='utf-8'), dose_contents)
    self.assertFalse(archived_config.exists())
    self.assertFalse(archived_doses.exists())
    self.assertEqual(len(YAMLparser(self.config_path).doses['hc']), 1)

  def test_configuration_archive_and_restore_moves_implicit_dose_file(self):
    other_path = self.directory / 'other.yaml'
    other_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.config_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    implicit_doses = self.directory / 'config.doses.yaml'
    implicit_doses.write_text('hc:\n  - {date: 2026-12-21, time: "08:00", dose: 5}\n',
                              encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    archived = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})

    self.assertEqual(archived['status'], 303)
    archived_doses = self.directory / 'archive' / implicit_doses.name
    self.assertTrue(archived_doses.is_file())
    self.assertFalse(implicit_doses.exists())

    restored = self.request('/configuration/restore', 'POST', {
      'config': 'other.yaml',
      'filename': 'config.yaml',
    })

    self.assertEqual(restored['status'], 303)
    self.assertEqual(implicit_doses.read_text(encoding='utf-8'),
                     'hc:\n  - {date: 2026-12-21, time: "08:00", dose: 5}\n')
    self.assertFalse(archived_doses.exists())

  def test_configuration_archive_and_restore_preserve_doses_on_file_collisions(self):
    other_path = self.directory / 'other.yaml'
    other_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.config_path.write_text(f'''drugs:
  hc:
    name: Hydrocortisone
    factor: 1
model:
  start_date: 2026-12-01
doses:
  file: "{self.output_path}"
''', encoding='utf-8')
    dose_contents = 'hc:\n  - {date: 2026-12-21, time: "08:00", dose: 5}\n'
    self.output_path.write_text(dose_contents, encoding='utf-8')
    archive_directory = self.directory / 'archive'
    archive_directory.mkdir()
    archived_doses = archive_directory / self.output_path.name
    archived_doses.write_text('existing archived doses', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    archive_collision = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})

    self.assertEqual(archive_collision['status'], 400)
    self.assertTrue(self.config_path.is_file())
    self.assertEqual(self.output_path.read_text(encoding='utf-8'), dose_contents)
    self.assertEqual(archived_doses.read_text(encoding='utf-8'), 'existing archived doses')

    archived_doses.unlink()
    archived = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})
    self.assertEqual(archived['status'], 303)
    self.output_path.write_text('current doses', encoding='utf-8')

    restore_collision = self.request('/configuration/restore', 'POST', {
      'config': 'other.yaml',
      'filename': 'config.yaml',
    })

    self.assertEqual(restore_collision['status'], 400)
    self.assertFalse(self.config_path.exists())
    self.assertTrue((archive_directory / 'config.yaml').is_file())
    self.assertEqual(archived_doses.read_text(encoding='utf-8'), dose_contents)
    self.assertEqual(self.output_path.read_text(encoding='utf-8'), 'current doses')

  def test_configuration_archive_rejects_last_active_file(self):
    archived = self.request('/configuration/archive', 'POST', {'config': 'config.yaml'})

    self.assertEqual(archived['status'], 400)
    self.assertTrue(self.config_path.is_file())
    self.assertFalse((self.directory / 'archive' / 'config.yaml').exists())
    self.assertIn('At least one active configuration must remain', archived['body'])

  def test_configuration_file_tabs_list_and_restore_archived_yaml(self):
    archive_directory = self.directory / 'archive'
    archive_directory.mkdir()
    archived_path = archive_directory / 'retired.yaml'
    archived_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
model:
  start_date: 2026-12-01
''', encoding='utf-8')
    self.set_app(self.make_app(self.config_path, self.output_path))

    page = self.request('/configuration?files_tab=archive')

    self.assertEqual(page['status'], 200)
    self.assertIn('>Configuration</button>', page['body'])
    self.assertIn('>Archive</button>', page['body'])
    self.assertIn('id="configuration-files-tab-1" role="tab" aria-selected="true"',
                  page['body'])
    self.assertIn('id="configuration-files-panel-0" role="tabpanel" aria-labelledby="configuration-files-tab-0" hidden',
                  page['body'])
    self.assertIn('retired.yaml', page['body'])
    self.assertIn('action="/configuration/restore"', page['body'])

    restored = self.request('/configuration/restore', 'POST', {
      'config': 'config.yaml',
      'filename': 'retired.yaml',
    })

    self.assertEqual(restored['status'], 303)
    location = urlsplit(dict(restored['headers'])['Location'])
    self.assertEqual(location.path, '/configuration')
    self.assertEqual(location.query, 'config=retired.yaml&restored=1&files_tab=archive')
    self.assertTrue((self.directory / 'retired.yaml').is_file())
    self.assertFalse(archived_path.exists())
    restored_page = self.request(dict(restored['headers'])['Location'])
    self.assertIn('Configuration restored.', restored_page['body'])
    self.assertIn('<option value="retired.yaml" selected>', restored_page['body'])
    self.assertNotIn('name="filename" value="retired.yaml"', restored_page['body'])

  def test_configuration_restore_rejects_traversal_and_active_name_collision(self):
    archive_directory = self.directory / 'archive'
    archive_directory.mkdir()
    archived_path = archive_directory / 'retired.yaml'
    archived_path.write_text('''drugs:
  hc: {name: Hydrocortisone, factor: 1}
''', encoding='utf-8')
    (archive_directory / 'config.yaml').write_text('''drugs:
  hc: {name: Prednisolone, factor: 1}
''', encoding='utf-8')

    traversal = self.request('/configuration/restore', 'POST', {
      'config': 'config.yaml',
      'filename': '../outside.yaml',
    })
    self.assertEqual(traversal['status'], 400)
    self.assertTrue(archived_path.is_file())
    self.assertFalse((self.directory.parent / 'outside.yaml').exists())

    active_collision = self.request('/configuration/restore', 'POST', {
      'config': 'config.yaml',
      'filename': 'config.yaml',
    })
    self.assertEqual(active_collision['status'], 400)
    self.assertTrue(self.config_path.is_file())
    self.assertIn('already exists', active_collision['body'])

  def test_configuration_sections_can_be_edited_and_backed_up(self):
    original_config = self.config_path.read_text(encoding='utf-8')
    page = self.request('/configuration')

    self.assertEqual(page['status'], 200)
    self.assertIn('name="section_yaml"', page['body'])
    self.assertIn('name="drug_key"', page['body'])
    self.assertIn('<select name="drug_name" required>', page['body'])
    self.assertIn('name="drug_factor"', page['body'])
    self.assertIn('name="drug_color"', page['body'])
    self.assertIn('name="drug_linestyle"', page['body'])
    self.assertIn('id="add-drug"', page['body'])
    self.assertIn('class="remove-drug"', page['body'])
    self.assertIn("event.target.closest('.drug-entry').remove()", page['body'])
    self.assertIn('Configuration sections', page['body'])
    self.assertIn('<div class="configuration-tabs" role="tablist" aria-label="Configuration sections" id="configuration-section-tabs">', page['body'])
    self.assertIn('id="configuration-tab-0" role="tab" aria-selected="true" aria-controls="configuration-panel-0" tabindex="0">Drugs</button>', page['body'])
    self.assertIn('id="configuration-panel-1" role="tabpanel" aria-labelledby="configuration-tab-1" hidden>', page['body'])
    for label in ('Drugs', 'Model', 'Graph', 'Labs', 'Doses', 'Print estimates'):
      self.assertIn(f'<h2>{label}</h2>', page['body'])

    selected_section = self.request('/configuration?section=doses')
    self.assertIn('id="configuration-tab-4" role="tab" aria-selected="true" aria-controls="configuration-panel-4" tabindex="0">Doses</button>', selected_section['body'])
    self.assertIn('id="configuration-panel-4" role="tabpanel" aria-labelledby="configuration-tab-4">', selected_section['body'])
    self.assertIn('id="configuration-panel-0" role="tabpanel" aria-labelledby="configuration-tab-0" hidden>', selected_section['body'])

    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'drugs',
      'drug_key': ['hc', 'e2'],
      'drug_name': ['Prednisolone', 'Estradiol'],
      'drug_factor': ['2.4', '0.5'],
      'drug_color': ['#1a2b3c', ''],
      'drug_linestyle': ['dashed', ''],
    })

    self.assertEqual(saved['status'], 303)
    location = dict(saved['headers'])['Location']
    redirect_url = urlsplit(location)
    self.assertEqual(redirect_url.path, '/configuration')
    self.assertEqual(redirect_url.query, 'config=config.yaml&saved=1&section=drugs')
    with self.config_path.open(encoding='utf-8') as config_file:
      updated = yaml.safe_load(config_file)
    self.assertEqual(updated['drugs'], {
      'hc': {'name': 'Prednisolone', 'factor': 2.4, 'color': '#1a2b3c', 'linestyle': 'dashed'},
      'e2': {'name': 'Estradiol', 'factor': 0.5},
    })
    parser = YAMLparser.__new__(YAMLparser)
    parser.parse_drugs({'drugs': updated['drugs']})
    self.assertEqual(parser.drugs['hc']['color'], '#1a2b3c')
    self.assertEqual(parser.drugs['hc']['linestyle'], 'dashed')
    self.assertEqual(len(updated['doses']['hc']), 1)
    backups = list(self.directory.glob('.config.yaml.backup-*'))
    self.assertEqual(len(backups), 1)
    self.assertRegex(backups[0].name, r'\.config\.yaml\.backup-\d{8}T\d{6}\.\d{6}[+-]\d{4}')
    self.assertEqual(backups[0].read_text(encoding='utf-8'), original_config)
    saved_page = self.request(location)
    self.assertIn('id="configuration-tab-0" role="tab" aria-selected="true"', saved_page['body'])
    self.assertIn('Configuration section saved.', saved_page['body'])

  def test_inline_doses_are_hidden_and_can_be_moved_to_a_sibling_file(self):
    page = self.request('/configuration?section=doses')
    dose_panel = page['body'].split('id="configuration-panel-4"', 1)[1].split(
      'id="configuration-panel-5"', 1)[0]

    self.assertEqual(page['status'], 200)
    self.assertNotIn('2026-12-21', dose_panel)
    self.assertIn('name="dose_file_name"', dose_panel)
    self.assertIn('Move doses to separate file', dose_panel)

    original_config = self.config_path.read_text(encoding='utf-8')
    moved = self.request('/configuration/doses/separate', 'POST', {
      'config': 'config.yaml',
      'dose_file_name': 'history.yaml',
    })

    self.assertEqual(moved['status'], 303)
    updated = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    dose_file_reference = Path(updated['doses']['file'])
    project_root = Path(__file__).resolve().parents[1]
    self.assertFalse(dose_file_reference.is_absolute())
    self.assertEqual((project_root / dose_file_reference).resolve(),
                     (self.directory / 'history.yaml').resolve())
    self.assertEqual(DoseStore(self.config_path).doses['hc'], [{
      'date': '2026-12-21', 'time': '08:00', 'dose': 10.0,
      'repeat': {'unit': 'day', 'value': 1, 'count': 2},
    }])
    backups = list(self.directory.glob('.config.yaml.backup-*'))
    self.assertEqual(len(backups), 1)
    self.assertEqual(backups[0].read_text(encoding='utf-8'), original_config)

  def test_hormones_ev_graphs_generate_from_project_relative_dose_file(self):
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / 'configurations' / 'hormones_ev.yaml'
    output_directory = self.directory / 'plots'
    output_directory.mkdir()

    plot_files = _generate_plots(config_path, output_directory)

    self.assertTrue(plot_files)
    self.assertTrue(all(plot_file.suffix == '.svg' for plot_file in plot_files))
    self.assertTrue(all(plot_file.is_file() and plot_file.stat().st_size > 0
                        for plot_file in plot_files))

    titles = _configured_plot_titles(config_path)
    selected_title = 'Full View' if 'Full View' in titles else titles[0]
    selected_directory = self.directory / 'selected-plots'
    selected_files = _generate_plots(config_path, selected_directory, selected_title)

    self.assertEqual(len(selected_files), 1)
    self.assertEqual(selected_files[0].name, f'plot-{titles.index(selected_title) + 1}.svg')
    self.assertTrue(selected_files[0].is_file() and selected_files[0].stat().st_size > 0)

  def test_configured_drug_style_is_used_in_generated_svg(self):
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / 'configurations' / 'cortisol.yaml'
    config = yaml.safe_load(config_path.read_text(encoding='utf-8'))
    config['drugs']['hydrocortisone']['color'] = '#ff00ff'
    config['drugs']['hydrocortisone']['linestyle'] = 'dashed'
    styled_config = self.directory / 'styled-cortisol.yaml'
    styled_config.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    output_directory = self.directory / 'styled-plots'

    plot_files = _generate_plots(styled_config, output_directory, 'Full View')

    self.assertEqual(len(plot_files), 1)
    svg = plot_files[0].read_text(encoding='utf-8')
    self.assertIn('stroke: #ff00ff', svg)
    self.assertIn('stroke-dasharray', svg)

  def test_external_doses_can_be_reintegrated_into_configuration(self):
    external_path = self.directory / 'history.yaml'
    external_path.write_text('''hc:
  - {date: 2026-12-20, time: 8:00, dose: 5}
''', encoding='utf-8')
    config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    config['doses'] = {
      'file': 'history.yaml',
      'hc': [{'date': '2026-12-21', 'time': '8:00', 'dose': 10}],
    }
    self.config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    page = self.request('/configuration?section=doses')
    dose_panel = page['body'].split('id="configuration-panel-4"', 1)[1].split(
      'id="configuration-panel-5"', 1)[0]

    self.assertIn('Reintegrate doses into configuration', dose_panel)
    self.assertNotIn('2026-12-20', dose_panel)

    integrated = self.request('/configuration/doses/integrate', 'POST', {
      'config': 'config.yaml',
    })

    self.assertEqual(integrated['status'], 303)
    updated = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    self.assertEqual(DoseStore(self.config_path).doses['hc'], [
      {'date': '2026-12-20', 'time': '08:00', 'dose': 5.0},
      {'date': '2026-12-21', 'time': '08:00', 'dose': 10.0},
    ])
    self.assertTrue(external_path.exists())
    self.assertEqual(len(list(self.directory.glob('.config.yaml.backup-*'))), 1)

  def test_implicit_sibling_dose_file_can_be_reintegrated(self):
    config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    config.pop('doses')
    self.config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding='utf-8')
    external_path = self.directory / 'config.doses.yaml'
    external_path.write_text('''hc:
  - {date: 2026-12-20, time: 8:00, dose: 5}
''', encoding='utf-8')

    page = self.request('/configuration?section=doses')
    dose_panel = page['body'].split('id="configuration-panel-4"', 1)[1].split(
      'id="configuration-panel-5"', 1)[0]
    self.assertIn('Reintegrate doses into configuration', dose_panel)

    integrated = self.request('/configuration/doses/integrate', 'POST', {
      'config': 'config.yaml',
    })

    self.assertEqual(integrated['status'], 303)
    self.assertEqual(DoseStore(self.config_path).doses['hc'], [
      {'date': '2026-12-20', 'time': '08:00', 'dose': 5.0},
    ])
    self.assertTrue(external_path.exists())

  def test_separating_doses_rejects_paths_and_existing_files(self):
    nested_directory = self.directory / 'nested'
    nested_directory.mkdir()
    nested_config_path = nested_directory / 'config.yaml'
    nested_config_path.write_text(self.config_path.read_text(encoding='utf-8'), encoding='utf-8')
    self.set_app(self.make_app(nested_config_path))
    original_config = nested_config_path.read_text(encoding='utf-8')
    for filename in ('../outside.yaml', 'existing.yaml'):
      if filename == 'existing.yaml':
        (nested_directory / filename).write_text('not replaced', encoding='utf-8')
      rejected = self.request('/configuration/doses/separate', 'POST', {
        'config': 'config.yaml',
        'dose_file_name': filename,
      })
      self.assertEqual(rejected['status'], 400)
      self.assertEqual(nested_config_path.read_text(encoding='utf-8'), original_config)
      self.assertEqual(list(nested_directory.glob('.config.yaml.backup-*')), [])
    self.assertFalse((self.directory / 'outside.yaml').exists())

  def test_model_section_has_structured_fields(self):
    page = self.request('/configuration?section=model')

    self.assertEqual(page['status'], 200)
    self.assertIn('name="model_start_date"', page['body'])
    self.assertIn('name="model_timedelta_value"', page['body'])
    self.assertIn('name="model_timedelta_unit"', page['body'])
    self.assertIn('name="model_days_into_future"', page['body'])
    self.assertIn('name="model_corrected_std_dev"', page['body'])
    self.assertIn('name="model_event_date"', page['body'])
    self.assertIn('name="model_event_transition_value"', page['body'])
    self.assertIn('id="add-model-event"', page['body'])
    self.assertIn('id="configuration-tab-1" role="tab" aria-selected="true"', page['body'])

  def test_graph_section_has_structured_fields_and_editable_lists(self):
    page = self.request('/configuration?section=graph')

    self.assertEqual(page['status'], 200)
    for field in (
        'graph_y_min', 'graph_y_max', 'graph_units_value', 'graph_units_unit',
        'graph_two_std_dev_in_band', 'graph_confidence', 'graph_x_label',
        'graph_y_label', 'graph_x_offset', 'graph_deactivate_full_plot',
        'graph_prediction_error', 'graph_use_x_date', 'graph_plot_mode',
        'graph_plot_past_days', 'graph_plot_future_days', 'graph_plot_start_day',
        'graph_plot_end_day', 'graph_plot_title', 'graph_plot_x_ticks',
        'graph_plot_y_min', 'graph_plot_y_max', 'graph_band_color',
        'graph_band_min', 'graph_band_max', 'graph_band_alpha',
    ):
      self.assertIn(f'name="{field}"', page['body'])
    self.assertIn('id="add-graph-plot"', page['body'])
    self.assertIn('id="add-graph-band"', page['body'])
    self.assertIn('id="configuration-tab-2" role="tab" aria-selected="true"', page['body'])

  def test_graph_section_saves_data_accepted_by_parse_graph(self):
    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'graph',
      'graph_y_min': '-0.5',
      'graph_y_max': '100.25',
      'graph_units_value': '30',
      'graph_units_unit': 'minutes',
      'graph_two_std_dev_in_band': 'true',
      'graph_deactivate_full_plot': 'true',
      'graph_use_x_date': 'true',
      'graph_x_label': 'Time since start',
      'graph_y_label': 'Level',
      'graph_x_offset': '-2',
      'graph_plot_mode': ['relative', 'absolute'],
      'graph_plot_past_days': ['7', ''],
      'graph_plot_future_days': ['3', ''],
      'graph_plot_start_day': ['', '-30'],
      'graph_plot_end_day': ['', '60'],
      'graph_plot_title': ['Recent', 'Long term'],
      'graph_plot_x_ticks': ['1', '7'],
      'graph_plot_y_min': ['', '-1.5'],
      'graph_plot_y_max': ['', '10.5'],
      'graph_band_color': ['#ff0000', '#00ff00'],
      'graph_band_min': ['0', '10'],
      'graph_band_max': ['10', '20'],
      'graph_band_alpha': ['0.1', ''],
    })

    self.assertEqual(saved['status'], 303)
    updated = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
    parser = YAMLparser.__new__(YAMLparser)
    parser.parse_graph({'graph': updated['graph']})
    self.assertEqual(parser.graph['y_window'], (-0.5, 100.25))
    self.assertEqual(parser.graph['units'].total_seconds(), 1800)
    self.assertTrue(parser.graph['two_std_dev_in_band'])
    self.assertFalse(parser.graph['confidence'])
    self.assertTrue(parser.graph['deactivate_full_plot'])
    self.assertFalse(parser.graph['prediction_error'])
    self.assertTrue(parser.graph['use_x_date'])
    self.assertEqual(parser.graph['x_offset'], -2)
    self.assertEqual(parser.graph['x_label'], 'Time since start')
    self.assertEqual(parser.graph['y_label'], 'Level')
    self.assertEqual(parser.graph['plots'][0]['begin_day'], 7)
    self.assertEqual(parser.graph['plots'][0]['end_day'], 3)
    self.assertFalse(parser.graph['plots'][0]['time_absolute'])
    self.assertEqual(parser.graph['plots'][1]['begin_day'], -30)
    self.assertEqual(parser.graph['plots'][1]['end_day'], 60)
    self.assertTrue(parser.graph['plots'][1]['time_absolute'])
    self.assertEqual(parser.graph['plots'][1]['y_window'], (-1.5, 10.5))
    self.assertEqual(parser.graph['bands'][0]['alpha'], 0.1)
    self.assertIsNone(parser.graph['bands'][1]['alpha'])
    self.assertEqual(len(list(self.directory.glob('.config.yaml.backup-*'))), 1)

  def test_invalid_graph_section_is_not_saved_or_backed_up(self):
    original_config = self.config_path.read_text(encoding='utf-8')
    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'graph',
      'graph_y_min': '10',
      'graph_y_max': '1',
      'graph_units_value': '1',
      'graph_units_unit': 'hours',
      'graph_x_label': 'Time',
      'graph_y_label': 'Level',
      'graph_x_offset': '0',
    })

    self.assertEqual(saved['status'], 400)
    self.assertIn('Graph minimum value must be less than its maximum value', saved['body'])
    self.assertIn('id="configuration-tab-2" role="tab" aria-selected="true"', saved['body'])
    self.assertIn('name="graph_y_min" step="any" value="10"', saved['body'])
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), original_config)
    self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

  def test_model_section_saves_data_accepted_by_parse_model(self):
    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'model',
      'model_start_date': '2026-12-01',
      'model_timedelta_value': '5',
      'model_timedelta_unit': 'minutes',
      'model_days_into_future': '7',
      'model_corrected_std_dev': 'true',
      'model_event_date': ['2026-12-10'],
      'model_event_transition_value': ['2'],
      'model_event_transition_unit': ['weeks'],
    })

    self.assertEqual(saved['status'], 303)
    with self.config_path.open(encoding='utf-8') as config_file:
      updated = yaml.safe_load(config_file)
    parser = YAMLparser.__new__(YAMLparser)
    parser.parse_model({'model': updated['model']})
    self.assertEqual(parser.model['start_date'].isoformat(), '2026-12-01')
    self.assertEqual(parser.model['timedelta'].total_seconds(), 300)
    self.assertEqual(parser.model['days_into_future'], 7)
    self.assertTrue(parser.model['corrected_std_dev'])
    self.assertEqual(parser.model['events'][0]['event_date'].isoformat(), '2026-12-10')
    self.assertEqual(parser.model['events'][0]['transition'].days, 14)
    self.assertEqual(len(list(self.directory.glob('.config.yaml.backup-*'))), 1)

  def test_invalid_model_section_is_not_saved_or_backed_up(self):
    original_config = self.config_path.read_text(encoding='utf-8')
    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'model',
      'model_start_date': 'not-a-date',
      'model_timedelta_value': '0',
      'model_timedelta_unit': 'hours',
      'model_days_into_future': '-1',
      'model_corrected_std_dev': 'true',
    })

    self.assertEqual(saved['status'], 400)
    self.assertIn('Model start date must use YYYY-MM-DD format', saved['body'])
    self.assertIn('id="configuration-tab-1" role="tab" aria-selected="true"', saved['body'])
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), original_config)
    self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

    too_large = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'model',
      'model_start_date': '2026-12-01',
      'model_timedelta_value': '999999999999',
      'model_timedelta_unit': 'weeks',
      'model_days_into_future': '7',
    })

    self.assertEqual(too_large['status'], 400)
    self.assertIn('Model time-step duration is too large', too_large['body'])
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), original_config)
    self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

  def test_invalid_configuration_section_is_not_saved_or_backed_up(self):
    original_config = self.config_path.read_text(encoding='utf-8')
    saved = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'drugs',
      'drug_key': ['hc'],
      'drug_name': ['Not a drug'],
      'drug_factor': ['0'],
    })

    self.assertEqual(saved['status'], 400)
    self.assertIn('Choose a drug name from the available list', saved['body'])
    self.assertIn('id="configuration-tab-0" role="tab" aria-selected="true"', saved['body'])
    self.assertIn('id="configuration-panel-0" role="tabpanel" aria-labelledby="configuration-tab-0">', saved['body'])
    self.assertEqual(self.config_path.read_text(encoding='utf-8'), original_config)
    self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

  def test_invalid_drug_factors_are_rejected(self):
    for factor in ('0', '-1', 'NaN', 'not-a-number'):
      with self.subTest(factor=factor):
        response = self.request('/configuration/save', 'POST', {
          'config': 'config.yaml',
          'section': 'drugs',
          'drug_key': ['hc'],
          'drug_name': ['Hydrocortisone'],
          'drug_factor': [factor],
        })

        self.assertEqual(response['status'], 400)
        self.assertIn('must be a positive number', response['body'])
        self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

  def test_invalid_drug_plot_styles_are_rejected(self):
    for field, value, message in (
      ('drug_color', 'not-a-color', 'valid Matplotlib color'),
      ('drug_linestyle', 'wavy', 'supported line style'),
    ):
      with self.subTest(field=field):
        response = self.request('/configuration/save', 'POST', {
          'config': 'config.yaml',
          'section': 'drugs',
          'drug_key': ['hc'],
          'drug_name': ['Hydrocortisone'],
          'drug_factor': ['1'],
          field: [value],
        })

        self.assertEqual(response['status'], 400)
        self.assertIn(message, response['body'])
        self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])

  def test_duplicate_drug_keys_are_rejected(self):
    response = self.request('/configuration/save', 'POST', {
      'config': 'config.yaml',
      'section': 'drugs',
      'drug_key': ['hc', 'hc'],
      'drug_name': ['Hydrocortisone', 'Prednisolone'],
      'drug_factor': ['1', '1.8'],
    })

    self.assertEqual(response['status'], 400)
    self.assertIn('must be unique', response['body'])
    self.assertEqual(list(self.directory.glob('.config.yaml.backup-*')), [])


if __name__ == '__main__':
  unittest.main()