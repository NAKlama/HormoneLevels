import argparse
from copy import deepcopy
from datetime import date, datetime, time, timedelta
import difflib
from html import escape
import hashlib
from importlib import import_module
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from threading import Lock, Thread
from time import monotonic
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from bottle import Bottle, abort, redirect, request, response, run, static_file
import yaml


TIME_PATTERN = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
PLOT_CACHE_SECONDS = 120
PLOT_CACHE_MINUTES_MAX = 1440
CHART_SIZE_OPTIONS = (50, 75, 100, 125, 150, 200)
BACKUP_RETENTION_MAX = 9999
BACKUP_RETENTION_DEFAULTS = {
  'backup_copies': 10,
  'daily_backup_days': 7,
  'weekly_backup_weeks': 4,
  'monthly_backup_months': 12,
}
BACKUP_RETENTION_FIELDS = (
  ('backup_copies', 'Recent backup copies', 1),
  ('daily_backup_days', 'Daily backup days', 0),
  ('weekly_backup_weeks', 'Weekly backup weeks', 0),
  ('monthly_backup_months', 'Monthly backup months', 0),
)
DRUG_LINE_STYLE_OPTIONS = (
  ('solid', 'Solid'),
  ('dashed', 'Dashed'),
  ('dashdot', 'Dash-dot'),
  ('dotted', 'Dotted'),
)
DRUG_LINE_STYLE_ALIASES = {
  '-': 'solid', '--': 'dashed', '-.': 'dashdot', ':': 'dotted',
  'solid': 'solid', 'dashed': 'dashed', 'dashdot': 'dashdot', 'dotted': 'dotted',
}
MODEL_TIME_UNITS = (
  ('weeks', 'Weeks'),
  ('days', 'Days'),
  ('hours', 'Hours'),
  ('minutes', 'Minutes'),
  ('seconds', 'Seconds'),
  ('milliseconds', 'Milliseconds'),
  ('microseconds', 'Microseconds'),
)
MODEL_TIME_UNIT_ALIASES = {
  'week': 'weeks', 'weeks': 'weeks', 'wk': 'weeks', 'w': 'weeks',
  'day': 'days', 'days': 'days', 'd': 'days',
  'hour': 'hours', 'hours': 'hours', 'h': 'hours',
  'minute': 'minutes', 'minutes': 'minutes', 'min': 'minutes', 'm': 'minutes',
  'second': 'seconds', 'seconds': 'seconds', 'sec': 'seconds', 's': 'seconds',
  'millisecond': 'milliseconds', 'milliseconds': 'milliseconds', 'ms': 'milliseconds',
  'microsecond': 'microseconds', 'microseconds': 'microseconds', 'us': 'microseconds', 'µs': 'microseconds',
}
MODEL_TIME_UNIT_MICROSECONDS = {
  'weeks': 604800000000,
  'days': 86400000000,
  'hours': 3600000000,
  'minutes': 60000000,
  'seconds': 1000000,
  'milliseconds': 1000,
  'microseconds': 1,
}
PROJECT_ROOT = Path(__file__).resolve().parents[1]
PLOT_RENDER_LOCK = Lock()


def _normalise_allowed_networks(values: Any) -> List[str]:
  if isinstance(values, str):
    entries = values.splitlines()
  elif isinstance(values, list):
    entries = values
  else:
    raise ValueError('Allowed IP addresses/networks must be a list')
  networks = []
  seen = set()
  for value in entries:
    if not isinstance(value, str):
      raise ValueError('Each allowed IP address/network must be text')
    entry = value.strip()
    if not entry:
      continue
    try:
      if '/' in entry:
        normalized = ipaddress.ip_network(entry, strict=False).with_prefixlen
      else:
        normalized = str(ipaddress.ip_address(entry))
    except ValueError as error:
      raise ValueError(f'Invalid allowed IP address or network: {entry}') from error
    if normalized not in seen:
      networks.append(normalized)
      seen.add(normalized)
  return networks


def _read_yaml(path: Path) -> Dict[str, Any]:
  try:
    with path.open('r', encoding='utf-8') as yaml_file:
      data = yaml.safe_load(yaml_file)
  except yaml.YAMLError as error:
    raise ValueError(f"Could not parse YAML file {path}: {error}") from error
  if data is None:
    return {}
  if not isinstance(data, dict):
    raise ValueError(f"Expected a YAML mapping in {path}")
  return data


def _unwrap_doses(data: Dict[str, Any]) -> Dict[str, Any]:
  if 'doses' in data:
    data = data['doses']
    if not isinstance(data, dict):
      raise ValueError("The 'doses' section must be a mapping")
  return data


def _configured_dose_file(config_path: Path, config: Dict[str, Any]) -> Optional[Path]:
  configured = config.get('doses', config.get('dose', {}))
  if not isinstance(configured, dict):
    return None
  source_file = configured.get('file')
  if source_file is None:
    return None
  if not isinstance(source_file, str):
    raise ValueError("The 'doses.file' value must be a path")
  path = Path(source_file).expanduser()
  if not path.is_absolute():
    project_relative_path = (PROJECT_ROOT / path).resolve()
    config_relative_path = (config_path.parent / path).resolve()
    config_is_in_project = PROJECT_ROOT in config_path.resolve().parents
    path = (project_relative_path if project_relative_path.exists()
            or (not config_relative_path.exists() and config_is_in_project)
            else config_relative_path)
  return path.resolve()


def _dose_section_key(config: Dict[str, Any]) -> str:
  return 'doses' if 'doses' in config or 'dose' not in config else 'dose'


def _dose_storage_path(config_path: Path, config: Dict[str, Any]) -> Optional[Path]:
  configured_file = _configured_dose_file(config_path, config)
  if configured_file is not None:
    return configured_file
  if _dose_section_key(config) not in config:
    default_file = config_path.with_name(f'{config_path.stem}.doses.yaml')
    if default_file.is_file():
      return default_file.resolve()
  return None


def _dose_restore_path(config_path: Path, config: Dict[str, Any]) -> Optional[Path]:
  configured_file = _configured_dose_file(config_path, config)
  if configured_file is not None:
    return configured_file
  if 'doses' not in config and 'dose' not in config:
    return config_path.with_name(f'{config_path.stem}.doses.yaml')
  return None


def _sibling_dose_path(config_path: Path, file_name: str) -> Path:
  file_name = file_name.strip()
  if (not file_name or file_name in ('.', '..') or '/' in file_name or '\\' in file_name
      or Path(file_name).is_absolute() or Path(file_name).name != file_name):
    raise ValueError('Enter a filename located beside the configuration file')
  if Path(file_name).suffix.lower() not in ('.yaml', '.yml'):
    raise ValueError('The dose filename must end in .yaml or .yml')
  path = config_path.parent / file_name
  if path.resolve().parent != config_path.parent.resolve() or path.resolve() == config_path:
    raise ValueError('The dose file must be located beside the configuration file')
  if path.exists():
    raise ValueError(f'The dose file {file_name} already exists')
  return path


def _parse_date(value: Any) -> date:
  if isinstance(value, datetime):
    return value.date()
  if isinstance(value, date):
    return value
  if isinstance(value, str):
    try:
      return date.fromisoformat(value.strip())
    except ValueError as error:
      raise ValueError("Date must use the YYYY-MM-DD format") from error
  raise ValueError("Date must use the YYYY-MM-DD format")


def _parse_time(value: Any, hour: Any = None) -> time:
  if value is None:
    value = hour
    if value is None:
      value = 9
    if isinstance(value, bool):
      raise ValueError("Time must be a valid 24-hour time")
    try:
      return time(int(value), 0)
    except (TypeError, ValueError) as error:
      raise ValueError("Time must be a valid 24-hour time") from error

  if isinstance(value, datetime):
    return value.time().replace(tzinfo=None)
  if isinstance(value, time):
    return value.replace(tzinfo=None)
  if isinstance(value, int) and not isinstance(value, bool):
    if 24 <= value < 24 * 60:
      return time(value // 60, value % 60)
    try:
      return time(value, 0)
    except ValueError as error:
      raise ValueError("Time must be a valid 24-hour time") from error
  if isinstance(value, str):
    match = TIME_PATTERN.fullmatch(value.strip())
    if match is not None:
      try:
        return time(int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
      except ValueError as error:
        raise ValueError("Time must be a valid 24-hour time") from error
  raise ValueError("Time must use the HH:MM format")


def _time_string(value: time) -> str:
  if value.second or value.microsecond:
    return value.strftime('%H:%M:%S')
  return value.strftime('%H:%M')


def _positive_integer(value: Any, label: str) -> int:
  if isinstance(value, bool):
    raise ValueError(f"Repeat {label} must be a positive whole number")
  if isinstance(value, int):
    number = value
  elif isinstance(value, str) and re.fullmatch(r"[1-9]\d*", value.strip()):
    number = int(value.strip())
  else:
    raise ValueError(f"Repeat {label} must be a positive whole number")
  if number <= 0:
    raise ValueError(f"Repeat {label} must be a positive whole number")
  return number


def _normalise_repeat(record: Any) -> Dict[str, Any]:
  if not isinstance(record, dict):
    raise ValueError("Repeat pattern must be a mapping")
  unit = record.get('unit')
  if unit not in ('day', 'hour', 'minute'):
    raise ValueError("Repeat unit must be day, hour, or minute")
  return {
    'unit': unit,
    'value': _positive_integer(record.get('value'), 'interval'),
    'count': _positive_integer(record.get('count'), 'count'),
  }


def _normalise_dose(record: Any) -> Dict[str, Any]:
  if not isinstance(record, dict):
    raise ValueError("Each dose entry must be a mapping")
  if 'date' not in record:
    raise ValueError("Each dose entry must include a date")
  if 'dose' in record:
    dose_value = record['dose']
  else:
    dose_value = record.get('amount')
  if isinstance(dose_value, bool):
    raise ValueError("Dose amount must be a non-negative number")
  try:
    amount = float(dose_value)
  except (TypeError, ValueError) as error:
    raise ValueError("Dose amount must be a non-negative number") from error
  if not math.isfinite(amount) or amount < 0:
    raise ValueError("Dose amount must be a non-negative number")

  normalized = {
    'date': _parse_date(record['date']).isoformat(),
    'time': _time_string(_parse_time(record.get('time'), record.get('hour'))),
    'dose': amount,
  }
  if 'repeat' in record:
    normalized['repeat'] = _normalise_repeat(record['repeat'])
  if 'commented' in record:
    if not isinstance(record['commented'], bool):
      raise ValueError("The commented field must be true or false")
    if record['commented']:
      normalized['commented'] = True
  return normalized


def _sort_doses(doses: Dict[str, list]) -> None:
  for drug_doses in doses.values():
    drug_doses.sort(key=lambda item: (item['date'], item['time']))


def _backup_timestamp(path: Path, original_path: Path) -> Optional[datetime]:
  prefix = f'.{original_path.name}.backup-'
  if not path.name.startswith(prefix):
    return None
  match = re.fullmatch(r'(\d{8}T\d{6}\.\d{6}[+-]\d{4})(?:-\d+)?', path.name[len(prefix):])
  if match is None:
    return None
  try:
    return datetime.strptime(match.group(1), '%Y%m%dT%H%M%S.%f%z').astimezone()
  except ValueError:
    return None


def _list_backups(path: Path) -> list:
  backups = []
  if not path.parent.is_dir():
    return backups
  for candidate in path.parent.iterdir():
    if candidate.is_symlink() or not candidate.is_file():
      continue
    timestamp = _backup_timestamp(candidate, path)
    if timestamp is not None:
      backups.append((candidate, timestamp))
  backups.sort(key=lambda item: (item[1], item[0].name), reverse=True)
  return backups


def _backup_file_label(path: Path) -> str:
  try:
    return path.relative_to(PROJECT_ROOT).as_posix()
  except ValueError:
    return str(path)


def _replace_with_backup(path: Path, temporary_path: Path,
                         backup_settings: Optional[Dict[str, int]] = None) -> Optional[Path]:
  backup_path = None
  if path.exists():
    if not path.is_file():
      raise OSError(f'Cannot replace non-file path {path}')
    timestamp = datetime.now().astimezone().strftime('%Y%m%dT%H%M%S.%f%z')
    backup_path = path.with_name(f'.{path.name}.backup-{timestamp}')
    suffix = 1
    while backup_path.exists():
      backup_path = path.with_name(f'.{path.name}.backup-{timestamp}-{suffix}')
      suffix += 1
    shutil.copy2(path, backup_path)
    os.chmod(temporary_path, path.stat().st_mode)
  os.replace(temporary_path, path)
  if backup_path is not None:
    _prune_backups(path, backup_settings)
  return backup_path


def _restore_backup(path: Path, backup_path: Path,
                    backup_settings: Optional[Dict[str, int]] = None) -> Path:
  path = Path(path).expanduser().resolve()
  backup_path = Path(backup_path)
  if (backup_path.is_symlink() or backup_path.parent.resolve() != path.parent
      or _backup_timestamp(backup_path, path) is None or not backup_path.is_file()):
    raise ValueError('Choose a file and backup from the list')
  if not path.is_file():
    raise ValueError('The current file is unavailable, so it cannot be backed up before restoring')

  temporary_path = None
  try:
    with tempfile.NamedTemporaryFile('wb', dir=path.parent,
                                     prefix=f'.{path.name}.', delete=False) as output:
      temporary_path = Path(output.name)
      with backup_path.open('rb') as backup_file:
        shutil.copyfileobj(backup_file, output)
    created_backup = _replace_with_backup(path, temporary_path, backup_settings)
    if created_backup is None:
      raise OSError(f'Could not back up the current file {path}')
    return created_backup
  finally:
    if temporary_path is not None and temporary_path.exists():
      temporary_path.unlink()


def _prune_backups(path: Path, settings: Optional[Dict[str, int]] = None,
                   now: Optional[datetime] = None) -> None:
  retention = dict(BACKUP_RETENTION_DEFAULTS)
  if settings is not None:
    retention.update(settings)
  now = now or datetime.now().astimezone()
  if now.tzinfo is None:
    now = now.astimezone()
  current_date = now.astimezone().date()
  backups = []
  for candidate in path.parent.iterdir():
    if not candidate.is_file():
      continue
    timestamp = _backup_timestamp(candidate, path)
    if timestamp is not None:
      backups.append((candidate, timestamp))
  backups.sort(key=lambda item: (item[1], item[0].name), reverse=True)
  calendar_backups = set()

  retained_days = set()
  for backup_path, timestamp in reversed(backups):
    backup_date = timestamp.date()
    age_days = (current_date - backup_date).days
    if (0 <= age_days < retention['daily_backup_days']
        and backup_date not in retained_days):
      calendar_backups.add(backup_path)
      retained_days.add(backup_date)

  current_week = current_date - timedelta(days=current_date.weekday())
  retained_weeks = set()
  for backup_path, timestamp in reversed(backups):
    backup_date = timestamp.date()
    backup_week = backup_date - timedelta(days=backup_date.weekday())
    age_weeks = (current_week - backup_week).days // 7
    if 0 <= age_weeks < retention['weekly_backup_weeks'] and backup_week not in retained_weeks:
      calendar_backups.add(backup_path)
      retained_weeks.add(backup_week)

  current_month = current_date.year * 12 + current_date.month
  retained_months = set()
  for backup_path, timestamp in reversed(backups):
    backup_date = timestamp.date()
    backup_month = backup_date.year * 12 + backup_date.month
    age_months = current_month - backup_month
    if 0 <= age_months < retention['monthly_backup_months'] and backup_month not in retained_months:
      calendar_backups.add(backup_path)
      retained_months.add(backup_month)

  recent_backups = [backup_path for backup_path, _ in backups
                    if backup_path not in calendar_backups]
  keep = calendar_backups | set(recent_backups[:max(1, retention['backup_copies'])])
  for backup_path, _ in backups:
    if backup_path not in keep:
      backup_path.unlink()


def _write_yaml_with_backup(path: Path, data: Any,
                            backup_settings: Optional[Dict[str, int]] = None) -> Optional[Path]:
  path.parent.mkdir(parents=True, exist_ok=True)
  temporary_path = None
  try:
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                     prefix=f'.{path.name}.', delete=False) as output:
      temporary_path = Path(output.name)
      yaml.safe_dump(data, output, sort_keys=False, allow_unicode=True)
    return _replace_with_backup(path, temporary_path, backup_settings)
  finally:
    if temporary_path is not None and temporary_path.exists():
      temporary_path.unlink()


def _write_new_yaml(path: Path, data: Any) -> None:
  try:
    output = path.open('x', encoding='utf-8')
  except FileExistsError as error:
    raise ValueError(f'The file {path.name} already exists') from error
  try:
    with output:
      yaml.safe_dump(data, output, sort_keys=False, allow_unicode=True)
  except BaseException:
    path.unlink(missing_ok=True)
    raise


class DoseStore:
  def __init__(self, config_path: Path, output_path: Optional[Path] = None,
               backup_settings: Optional[Dict[str, int]] = None):
    self.config_path = Path(config_path).expanduser().resolve()
    self.backup_settings = dict(BACKUP_RETENTION_DEFAULTS)
    if backup_settings is not None:
      self.backup_settings.update(backup_settings)
    config = _read_yaml(self.config_path)
    configured_file = _configured_dose_file(self.config_path, config)
    self.dose_section = 'doses' if 'doses' in config or 'dose' not in config else 'dose'
    self.write_inline = output_path is None and configured_file is None and self.dose_section in config
    if output_path is None:
      output_path = self.config_path if self.write_inline else (
        configured_file or self.config_path.with_name(f'{self.config_path.stem}.doses.yaml')
      )
    self.output_path = Path(output_path).expanduser().resolve()
    if self.output_path == self.config_path and not self.write_inline:
      raise ValueError("The dose output file must be different from the configuration file")

    drug_data = config.get('drugs')
    if not isinstance(drug_data, dict) or not drug_data:
      raise ValueError("The configuration must contain a non-empty 'drugs' mapping")
    self.drugs = {}
    for key, definition in drug_data.items():
      if not isinstance(key, str):
        raise ValueError("Drug keys must be strings")
      if isinstance(definition, dict):
        name = definition.get('name', key)
      else:
        name = definition
      self.drugs[key] = str(name)

    source_doses = self._config_doses(config)
    if self.write_inline:
      self.doses = self._normalise_doses(source_doses)
    elif self.output_path.exists():
      output_data = _unwrap_doses(_read_yaml(self.output_path))
      self.doses = self._normalise_doses(output_data)
    else:
      self.doses = self._normalise_doses(source_doses)
    for drug in self.drugs:
      self.doses.setdefault(drug, [])
    _sort_doses(self.doses)

  def _config_doses(self, config: Dict[str, Any]) -> Dict[str, Any]:
    configured = config.get('doses', config.get('dose', {}))
    if configured is None:
      return {}
    if not isinstance(configured, dict):
      raise ValueError("The 'doses' section must be a mapping")

    doses = {}
    path = _configured_dose_file(self.config_path, config)
    if path is not None:
      if path != self.output_path or path.exists():
        doses.update(_unwrap_doses(_read_yaml(path)))

    for drug, records in configured.items():
      if drug == 'file':
        continue
      if drug not in doses:
        doses[drug] = []
      if not isinstance(records, list):
        raise ValueError(f"Doses for {drug} must be a list")
      doses[drug].extend(records)
    return doses

  @staticmethod
  def _normalise_doses(dose_data: Dict[str, Any]) -> Dict[str, list]:
    doses = {}
    for drug, records in dose_data.items():
      if not isinstance(drug, str):
        raise ValueError("Drug keys in the doses section must be strings")
      if not isinstance(records, list):
        raise ValueError(f"Doses for {drug} must be a list")
      doses[drug] = [_normalise_dose(record) for record in records]
    return doses

  def get_dose(self, drug: str, index: int) -> Dict[str, Any]:
    if drug not in self.drugs or index < 0 or index >= len(self.doses.get(drug, [])):
      raise ValueError("That dose entry no longer exists")
    return self.doses[drug][index]

  def save_dose(self, mode: str, drug: str, date_value: str, time_value: str,
                amount_value: str, original_drug: Optional[str] = None,
                original_index: Optional[int] = None,
                repeat: Optional[Dict[str, Any]] = None,
                repeat_form_present: bool = False) -> None:
    if drug not in self.drugs:
      raise ValueError("Choose a drug from the configured list")
    entry = _normalise_dose({
      'date': date_value,
      'time': time_value,
      'dose': amount_value,
    })
    if repeat is not None:
      entry['repeat'] = _normalise_repeat(repeat)

    updated = deepcopy(self.doses)
    if mode == 'edit':
      if original_drug not in self.drugs or original_index is None:
        raise ValueError("The dose entry to edit is invalid")
      existing = self.get_dose(original_drug, original_index)
      if repeat is None and not repeat_form_present and 'repeat' in existing:
        entry['repeat'] = deepcopy(existing['repeat'])
      if existing.get('commented'):
        entry['commented'] = True
      updated[original_drug].pop(original_index)
    elif mode != 'add':
      raise ValueError("Unknown dose operation")

    updated.setdefault(drug, []).append(entry)
    _sort_doses(updated)
    self._write_doses(updated)
    self.doses = updated

  def set_commented(self, drug: str, index: int, commented: bool) -> None:
    if not isinstance(commented, bool):
      raise ValueError("The commented state must be true or false")
    self.get_dose(drug, index)
    updated = deepcopy(self.doses)
    if commented:
      updated[drug][index]['commented'] = True
    else:
      updated[drug][index].pop('commented', None)
    self._write_doses(updated)
    self.doses = updated

  def delete_commented(self, drug: str, index: int) -> None:
    entry = self.get_dose(drug, index)
    if not entry.get('commented'):
      raise ValueError("Only commented doses can be deleted")
    updated = deepcopy(self.doses)
    updated[drug].pop(index)
    self._write_doses(updated)
    self.doses = updated

  def _write_doses(self, doses: Dict[str, list]) -> None:
    serialized = {
      drug: [
        {
          'date': entry['date'],
          'time': entry['time'],
          'dose': entry['dose'],
          **({'repeat': entry['repeat']} if 'repeat' in entry else {}),
          **({'commented': True} if entry.get('commented') else {}),
        }
        for entry in records
      ]
      for drug, records in doses.items()
    }
    if self.write_inline:
      config = _read_yaml(self.config_path)
      config[self.dose_section] = serialized
      serialized = config
    _write_yaml_with_backup(self.output_path, serialized, self.backup_settings)


def _render_layout(page: str, title: str, content: str, config_files: Dict[str, Path],
                   selected_config: str, selected_chart: Optional[str] = None) -> str:
  page_paths = {
    'home': '/',
    'configuration': '/configuration',
    'doses': '/doses',
    'options': '/options',
    'backups': '/backups',
  }
  if selected_chart is None:
    selected_chart = request.query.get('chart')
  nav_items = []
  for key, label in (('home', 'Overview'), ('doses', 'Dose editor'),
                     ('configuration', 'Configuration'), ('options', 'Options'),
                     ('backups', 'Backups')):
    query_values = {'config': selected_config}
    if selected_chart is not None:
      query_values['chart'] = selected_chart
    if key == 'home':
      query_values['select'] = '1'
    query = urlencode(query_values)
    href = f'{page_paths[key]}?{query}'
    active = ' aria-current="page"' if page == key else ''
    nav_items.append(f'<a href="{escape(href, quote=True)}"{active}>{label}</a>')
  return f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <style>
    body {{ font: 16px system-ui, sans-serif; margin: 0; color: #20242a; background: #fff; }}
    .app {{ display: grid; grid-template-columns: 220px minmax(0, 1fr); min-height: 100vh; }}
    aside {{ background: #f2f5f8; padding: 1.25rem; border-right: 1px solid #d5dbe1; }}
    main {{ min-width: 0; max-width: 1100px; padding: 1.5rem 2rem; }}
    h1, h2 {{ color: #17324d; }}
    .menu summary {{ color: #17324d; cursor: pointer; font-weight: 700; }}
    nav {{ display: grid; gap: .4rem; margin-top: .75rem; }}
    nav a {{ border-radius: 4px; color: #174e78; padding: .5rem; text-decoration: none; }}
    nav a[aria-current="page"] {{ background: #dce8f1; font-weight: 700; }}
    .config-selector {{ display: grid; gap: .5rem; margin-top: 1.5rem; }}
    .config-selector label, label {{ display: grid; gap: .35rem; }}
    input, select, button, .button {{ border: 1px solid #8794a2; border-radius: 4px; box-sizing: border-box; font: inherit; padding: .5rem; }}
    button, .button {{ background: #174e78; color: white; cursor: pointer; text-decoration: none; }}
    form.editor {{ background: #f2f5f8; border-radius: 8px; padding: 1rem; display: grid; gap: 1rem; grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: end; }}
    .drug-field, .chart-size-field, .repeat-option, .repeat-fields, .form-actions {{ grid-column: 1 / -1; }}
    .repeat-fields {{ display: grid; gap: 1rem; grid-template-columns: repeat(3, minmax(0, 1fr)); }}
    [hidden] {{ display: none !important; }}
    .checkbox-label {{ display: flex; align-items: center; gap: .5rem; }}
    .checkbox-label input {{ width: auto; }}
    .form-actions {{ display: flex; gap: .5rem; }}
    table {{ border-collapse: collapse; width: 100%; margin-top: 1rem; }}
    th, td {{ border-bottom: 1px solid #d5dbe1; padding: .65rem; text-align: left; }}
    .dose-table th, .dose-table td {{ padding: .3rem .45rem; }}
    .dose-table .dose-actions button, .dose-table .dose-actions .button {{ padding: .25rem .4rem; }}
    th {{ background: #f2f5f8; }}
    .error {{ color: #9b1c1c; }} .success {{ color: #176b36; }} .empty {{ text-align: center; color: #687684; }}
    .commented-dose {{ color: #7a858f; }}
    .dose-actions {{ display: flex; flex-wrap: wrap; gap: .35rem; }}
    .dose-action {{ display: inline; }}
    .output {{ overflow-wrap: anywhere; }}
    .configuration-section {{ background: #f2f5f8; border-radius: 8px; margin: 1rem 0; padding: 1rem; }}
    .configuration-tabs {{ border-bottom: 1px solid #8794a2; display: flex; gap: .35rem; margin-top: 1rem; overflow-x: auto; }}
    .configuration-tabs button {{ border-radius: 4px 4px 0 0; white-space: nowrap; }}
    .configuration-tabs button[aria-selected="true"] {{ background: #dce8f1; color: #17324d; font-weight: 700; }}
    .options-form {{ display: grid; gap: 1rem; }}
    .options-fields {{ display: grid; gap: 1rem; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .options-panel {{ background: #f2f5f8; border-radius: 8px; padding: 1rem; }}
    .options-panel h2 {{ margin-top: 0; }}
    .options-description {{ margin-bottom: 0; }}
    .section-editor {{ display: grid; gap: .75rem; }}
    .section-editor textarea {{ box-sizing: border-box; font: 14px ui-monospace, monospace; min-height: 10rem; padding: .75rem; resize: vertical; width: 100%; }}
    .drug-entries {{ display: grid; gap: .75rem; }}
    .drug-entry {{ align-items: end; background: white; border: 1px solid #d5dbe1; border-radius: 6px; display: grid; gap: .75rem; grid-template-columns: repeat(3, minmax(0, 1fr)) auto; padding: .75rem; }}
    .model-fields {{ display: grid; gap: .75rem; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .model-events {{ border: 1px solid #d5dbe1; display: grid; gap: .75rem; padding: .75rem; }}
    .model-event-entries {{ display: grid; gap: .75rem; }}
    .model-event {{ align-items: end; background: white; border: 1px solid #d5dbe1; border-radius: 6px; display: grid; gap: .75rem; grid-template-columns: repeat(3, minmax(0, 1fr)) auto; padding: .75rem; }}
    .graph-fields {{ display: grid; gap: .75rem; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .graph-lists {{ display: grid; gap: .75rem; }}
    .graph-entries {{ display: grid; gap: .75rem; }}
    .graph-entry {{ align-items: end; background: white; border: 1px solid #d5dbe1; display: grid; gap: .75rem; grid-template-columns: repeat(3, minmax(0, 1fr)) auto; padding: .75rem; }}
    .graph-entry .graph-range-fields {{ display: grid; gap: .75rem; grid-column: 1 / -1; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .chart-gallery {{ display: grid; gap: 1rem; grid-template-columns: 140px minmax(0, 1fr); align-items: start; }}
    .chart-thumbnails {{ display: grid; gap: .5rem; }}
    .chart-thumbnail {{ border: 2px solid transparent; border-radius: 4px; display: block; padding: 2px; }}
    .chart-thumbnail[aria-current="true"] {{ border-color: #174e78; }}
    .chart-thumbnail:focus-visible {{ outline: 2px solid #174e78; outline-offset: 2px; }}
    .chart-thumbnail img {{ display: block; height: 90px; object-fit: contain; width: 100%; }}
    .selected-chart {{ display: block; height: auto; max-width: none; width: 100%; }}
    .selected-chart-container {{ display: block; }}
    .plot-controls {{ align-items: center; display: flex; gap: .5rem; justify-content: flex-end; margin-top: .5rem; }}
    .plot-controls p {{ font-size: .75rem; margin: 0; }}
    .refresh-button {{ align-items: center; display: inline-flex; justify-content: center; padding: .4rem; }}
    .refresh-button svg {{ display: block; fill: currentColor; height: 1.15rem; width: 1.15rem; }}
    .backup-browser {{ display: grid; gap: 1rem; grid-template-columns: minmax(180px, 1fr) minmax(0, 3fr); }}
    .backup-file-list {{ display: grid; gap: .35rem; list-style: none; margin: 0; padding: 0; }}
    .backup-file-list a {{ border-radius: 4px; display: block; overflow-wrap: anywhere; padding: .5rem; }}
    .backup-file-list a[aria-current="true"] {{ background: #dce8f1; font-weight: 700; }}
    .backup-versions {{ display: grid; gap: .75rem; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .backup-content, .backup-diff {{ background: #f7f8fa; border: 1px solid #d5dbe1; border-radius: 4px; max-height: 32rem; overflow: auto; padding: .75rem; white-space: pre-wrap; overflow-wrap: anywhere; }}
    .backup-diff {{ font: 13px ui-monospace, monospace; white-space: pre; }}
    .diff-add {{ background: #e6ffec; color: #14532d; display: block; }}
    .diff-remove {{ background: #ffebe9; color: #8a1c13; display: block; }}
    .diff-header {{ color: #526170; display: block; font-weight: 700; }}
    @media (max-width: 700px) {{
      .app {{ grid-template-columns: 1fr; }}
      aside {{ border-bottom: 1px solid #d5dbe1; border-right: 0; }}
      main {{ padding: 1rem; }}
      form.editor, .repeat-fields {{ grid-template-columns: 1fr; }}
      .options-fields {{ grid-template-columns: 1fr; }}
      .drug-entry {{ grid-template-columns: 1fr; }}
      .model-fields, .model-event, .graph-fields, .graph-entry, .graph-entry .graph-range-fields {{ grid-template-columns: 1fr; }}
      .chart-gallery {{ grid-template-columns: 1fr; }}
      .chart-thumbnails {{ grid-template-columns: repeat(auto-fill, minmax(100px, 1fr)); }}
      .backup-browser, .backup-versions {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="app">
    <aside>
      <details class="menu" open><summary>Pages</summary><nav>{''.join(nav_items)}</nav></details>
    </aside>
    <main>{content}</main>
  </div>
</body>
</html>'''


def _render_page(store: DoseStore, edit: Optional[Tuple[str, int]] = None,
                 error: Optional[str] = None, form_values: Optional[Dict[str, str]] = None,
                 saved: bool = False, config_files: Optional[Dict[str, Path]] = None,
                 selected_config: Optional[str] = None,
                 default_config: Optional[str] = None,
                 selected_chart: Optional[str] = None) -> str:
  form_values = form_values or {}
  config_files = config_files or {store.config_path.name: store.config_path}
  selected_config = selected_config or store.config_path.name
  default_config = default_config or store.config_path.name
  edit_drug, edit_index = edit if edit is not None else (None, None)
  editing = edit is not None
  entry = store.get_dose(edit_drug, edit_index) if editing else {}
  default_time = datetime.now().strftime('%H:%M')
  selected_drug = form_values.get('drug', edit_drug or next(iter(store.drugs)))
  date_value = form_values.get('date', entry.get('date', date.today().isoformat()))
  time_value = form_values.get('time', entry.get('time', default_time))
  amount_value = form_values.get('dose', str(entry.get('dose', '')))
  repeat_record = entry.get('repeat', {})
  repeat_checked = form_values.get('repeat_enabled', 'on' if repeat_record else '') == 'on'
  repeat_unit = form_values.get('repeat_unit', repeat_record.get('unit', 'day'))
  repeat_value = form_values.get('repeat_value', str(repeat_record.get('value', 1)))
  repeat_count = form_values.get('repeat_count', str(repeat_record.get('count', 1)))
  repeat_checked_attr = ' checked' if repeat_checked else ''
  repeat_hidden_attr = '' if repeat_checked else ' hidden'
  repeat_disabled_attr = '' if repeat_checked else ' disabled'
  option_html = []
  for key, name in store.drugs.items():
    selected = ' selected' if key == selected_drug else ''
    option_html.append(
      f'<option value="{escape(key, quote=True)}"{selected}>{escape(name)} '
      f'({escape(key)})</option>'
    )

  form_chart = (f'<input type="hidden" name="chart" value="{escape(selected_chart, quote=True)}">'
                if selected_chart is not None else '')
  rows = []
  dose_entries = [
    (drug, index, record)
    for drug, records in store.doses.items()
    for index, record in enumerate(records)
  ]
  for drug, index, record in sorted(
      dose_entries, key=lambda item: (item[2]['date'], item[2]['time']), reverse=True):
    edit_link = ''
    if drug in store.drugs:
      query_values = {'edit_drug': drug, 'edit_index': index}
      if selected_config != default_config:
        query_values['config'] = selected_config
      if selected_chart is not None:
        query_values['chart'] = selected_chart
      query = urlencode(query_values)
      edit_link = f'<a class="button" href="/doses?{escape(query, quote=True)}">Edit</a>'
    repeat = record.get('repeat')
    repeat_text = ''
    if repeat:
      unit = repeat['unit']
      unit_label = unit if repeat['value'] == 1 else f'{unit}s'
      repeat_text = f'Every {repeat["value"]} {unit_label}, {repeat["count"]} times'
    commented = record.get('commented', False)
    form_config = f'<input type="hidden" name="config" value="{escape(selected_config, quote=True)}">'
    form_drug = f'<input type="hidden" name="drug" value="{escape(drug, quote=True)}">'
    form_index = f'<input type="hidden" name="index" value="{index}">'
    comment_value = 'false' if commented else 'true'
    comment_label = 'Reactivate' if commented else 'Deactivate'
    comment_form = (
      f'<form class="dose-action" action="/doses/comment" method="post">'
      f'{form_config}{form_chart}{form_drug}{form_index}'
      f'<input type="hidden" name="commented" value="{comment_value}">'
      f'<button type="submit">{comment_label}</button></form>'
    )
    delete_form = ''
    if commented:
      delete_form = (
        '<form class="dose-action" action="/doses/delete" method="post" '
        'onsubmit="return confirm(\'Delete this commented dose?\');">'
        f'{form_config}{form_chart}{form_drug}{form_index}'
        '<button type="submit">Delete</button></form>'
      )
    row_class = ' class="commented-dose"' if commented else ''
    rows.append(
      f'<tr{row_class}>'
      f'<td>{escape(store.drugs.get(drug, drug))}</td>'
      f'<td>{escape(record["date"])}</td>'
      f'<td>{escape(record["time"])}</td>'
      f'<td>{escape(format(record["dose"], "g"))}</td>'
      f'<td>{escape(repeat_text)}</td>'
      f'<td><div class="dose-actions">{edit_link}{comment_form}{delete_form}</div></td>'
      '</tr>'
    )
  if not rows:
    rows.append('<tr><td colspan="6" class="empty">No doses recorded.</td></tr>')

  hidden_edit = ''
  if editing:
    hidden_edit = (
      '<input type="hidden" name="mode" value="edit">'
      f'<input type="hidden" name="original_drug" value="{escape(edit_drug, quote=True)}">'
      f'<input type="hidden" name="original_index" value="{edit_index}">'
    )
  else:
    hidden_edit = '<input type="hidden" name="mode" value="add">'

  message = ''
  if error:
    message = f'<p class="error" role="alert">{escape(error)}</p>'
  elif saved:
    message = '<p class="success" role="status">Dose saved.</p>'
  button_label = 'Save changes' if editing else 'Add dose'
  cancel_values = {'config': selected_config}
  if selected_chart is not None:
    cancel_values['chart'] = selected_chart
  cancel_query = f'?{urlencode(cancel_values)}'
  cancel_link = f'<a class="button" href="/doses{cancel_query}">Cancel Edit</a>' if editing else ''
  output_path = escape(str(store.output_path))
  content = f'''<h1>Dose editor</h1>
  {message}
  <h2>{'Edit dose' if editing else 'Add dose'}</h2>
  <form class="editor" action="/save" method="post">
    <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
    {form_chart}
    {hidden_edit}
    <input type="hidden" name="repeat_present" value="1">
    <label class="drug-field">Drug<select name="drug" required>{''.join(option_html)}</select></label>
    <label>Date<input type="date" name="date" value="{escape(date_value, quote=True)}" required></label>
    <label>Time<input type="time" name="time" step="1" value="{escape(time_value, quote=True)}" required></label>
    <label>Dose amount<input type="number" name="dose" min="0" step="any" value="{escape(amount_value, quote=True)}" required></label>
    <div class="repeat-option"><label class="checkbox-label"><input type="checkbox" name="repeat_enabled" value="on"{repeat_checked_attr} aria-controls="repeat-fields"> Repeat this dose</label></div>
    <div class="repeat-fields" id="repeat-fields"{repeat_hidden_attr}>
      <label>Repeat every<select name="repeat_unit"{repeat_disabled_attr}>
        <option value="day"{' selected' if repeat_unit == 'day' else ''}>Day</option>
        <option value="hour"{' selected' if repeat_unit == 'hour' else ''}>Hour</option>
        <option value="minute"{' selected' if repeat_unit == 'minute' else ''}>Minute</option>
      </select></label>
      <label>Interval<input type="number" name="repeat_value" min="1" step="1" value="{escape(repeat_value, quote=True)}" required{repeat_disabled_attr}></label>
      <label>Repeat count<input type="number" name="repeat_count" min="1" step="1" value="{escape(repeat_count, quote=True)}" required{repeat_disabled_attr}></label>
    </div>
    <div class="form-actions"><button type="submit">{button_label}</button>{' ' + cancel_link if cancel_link else ''}</div>
  </form>
  <h2>Recorded doses</h2>
  <table class="dose-table">
    <thead><tr><th>Drug</th><th>Date</th><th>Time</th><th>Dose</th><th>Repeat</th><th>Action</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <p class="output">Dose YAML output: <code>{output_path}</code></p>
  <script>
    const repeatCheckbox = document.querySelector('[name="repeat_enabled"]');
    const repeatFields = document.getElementById('repeat-fields');
    function updateRepeatFields() {{
      repeatFields.hidden = !repeatCheckbox.checked;
      repeatFields.querySelectorAll('input, select').forEach((field) => {{
        field.disabled = !repeatCheckbox.checked;
      }});
    }}
    repeatCheckbox.addEventListener('change', updateRepeatFields);
    updateRepeatFields();
  </script>
'''
  return _render_layout('doses', 'Dose editor', content, config_files, selected_config,
                        selected_chart)


CONFIGURATION_SECTION_GROUPS = (
  (('drugs', 'drug'), 'Drugs', {}),
  (('model',), 'Model', {}),
  (('graph', 'graphs'), 'Graph', {}),
  (('labs', 'lab'), 'Labs', []),
  (('doses', 'dose'), 'Doses', {}),
  (('print_estimates', 'print-estimates'), 'Print estimates', []),
)
SECTION_ALIASES = {
  alias: aliases[0]
  for aliases, _, _ in CONFIGURATION_SECTION_GROUPS
  for alias in aliases
}


def _configuration_sections(config_data: Dict[str, Any]) -> list:
  sections = []
  represented = set()
  for aliases, label, default in CONFIGURATION_SECTION_GROUPS:
    section = next((name for name in aliases if name in config_data), aliases[0])
    represented.add(section)
    sections.append((section, label, config_data.get(section, default)))
  for section, value in config_data.items():
    if section not in represented:
      sections.append((section, str(section).replace('_', ' ').replace('-', ' ').title(), value))
  return sections


def _model_time_parts(value: Any, default_value: int, default_unit: str) -> Tuple[str, str]:
  if isinstance(value, dict):
    raw_value = value.get('value')
    unit = MODEL_TIME_UNIT_ALIASES.get(str(value.get('unit', '')).lower())
    try:
      parsed_value = int(raw_value)
    except (TypeError, ValueError):
      parsed_value = None
    if not isinstance(raw_value, bool) and unit is not None and parsed_value is not None:
      return str(parsed_value), unit

  if isinstance(value, list):
    total_microseconds = 0
    for part in value:
      if not isinstance(part, dict):
        break
      unit = MODEL_TIME_UNIT_ALIASES.get(str(part.get('unit', '')).lower())
      raw_value = part.get('value')
      try:
        parsed_value = int(raw_value)
      except (TypeError, ValueError):
        break
      if isinstance(raw_value, bool) or unit is None:
        break
      total_microseconds += parsed_value * MODEL_TIME_UNIT_MICROSECONDS[unit]
    else:
      for unit, _ in MODEL_TIME_UNITS:
        unit_microseconds = MODEL_TIME_UNIT_MICROSECONDS[unit]
        if total_microseconds % unit_microseconds == 0:
          return str(total_microseconds // unit_microseconds), unit

  return str(default_value), default_unit


def _model_date_text(value: Any) -> str:
  if isinstance(value, datetime):
    return value.date().isoformat()
  if isinstance(value, date):
    return value.isoformat()
  if isinstance(value, str):
    try:
      return _parse_date(value).isoformat()
    except ValueError:
      return value.strip()
  return ''


def _model_event_rows(model_data: Any) -> list:
  if not isinstance(model_data, dict):
    return []
  events = model_data.get('events', model_data.get('event', []))
  if isinstance(events, dict):
    events = [events]
  if not isinstance(events, list):
    return []

  rows = []
  for event in events:
    if not isinstance(event, dict):
      continue
    event_date = next((event[key] for key in ('start', 'date', 'start_date', 'start-date')
                       if key in event), '')
    transition = event.get('transition', event.get('duration', {'unit': 'days', 'value': 30}))
    transition_value, transition_unit = _model_time_parts(transition, 30, 'days')
    rows.append({
      'date': _model_date_text(event_date),
      'transition_value': transition_value,
      'transition_unit': transition_unit,
    })
  return rows


def _model_form_values(model_data: Any = None, form: Any = None) -> Dict[str, Any]:
  if form is not None:
    start_date = form.get('model_start_date', '').strip()
    step_value = form.get('model_timedelta_value', '').strip()
    step_unit = form.get('model_timedelta_unit', '')
    days_into_future = form.get('model_days_into_future', '').strip()
    event_dates = form.getall('model_event_date')
    event_values = form.getall('model_event_transition_value')
    event_units = form.getall('model_event_transition_unit')
    row_count = max(len(event_dates), len(event_values), len(event_units))
    events = [
      {
        'date': event_dates[index] if index < len(event_dates) else '',
        'transition_value': event_values[index] if index < len(event_values) else '30',
        'transition_unit': event_units[index] if index < len(event_units) else 'days',
      }
      for index in range(row_count)
    ]
    return {
      'start_date': start_date,
      'timedelta_value': step_value,
      'timedelta_unit': step_unit,
      'days_into_future': days_into_future,
      'corrected_std_dev': form.get('model_corrected_std_dev') == 'true',
      'events': events,
    }

  model_data = model_data if isinstance(model_data, dict) else {}
  start_date = model_data.get('start_date', model_data.get('start-date', date.today()))
  step_value, step_unit = _model_time_parts(model_data.get('timedelta'), 1, 'hours')
  days_into_future = model_data.get('days_into_future', 90)
  corrected_std_dev = model_data.get('corrected_std_dev', model_data.get('corrected-std-dev', False))
  return {
    'start_date': _model_date_text(start_date) or date.today().isoformat(),
    'timedelta_value': step_value,
    'timedelta_unit': step_unit,
    'days_into_future': str(days_into_future),
    'corrected_std_dev': corrected_std_dev is True or str(corrected_std_dev).lower() in ('true', 'yes', '1'),
    'events': _model_event_rows(model_data),
  }


def _parse_model_form(form: Any) -> Dict[str, Any]:
  values = _model_form_values(form=form)
  try:
    start_date = date.fromisoformat(values['start_date'])
  except ValueError as error:
    raise ValueError('Model start date must use YYYY-MM-DD format') from error

  if values['timedelta_unit'] not in MODEL_TIME_UNIT_MICROSECONDS:
    raise ValueError('Choose a supported model time-step unit')
  try:
    timedelta_value = int(values['timedelta_value'])
  except ValueError as error:
    raise ValueError('Model time-step value must be a positive whole number') from error
  if timedelta_value <= 0:
    raise ValueError('Model time-step value must be a positive whole number')
  try:
    timedelta(microseconds=timedelta_value * MODEL_TIME_UNIT_MICROSECONDS[values['timedelta_unit']])
  except OverflowError as error:
    raise ValueError('Model time-step duration is too large') from error

  try:
    days_into_future = int(values['days_into_future'])
  except ValueError as error:
    raise ValueError('Days into future must be a non-negative whole number') from error
  if days_into_future < 0:
    raise ValueError('Days into future must be a non-negative whole number')

  events = []
  for index, event in enumerate(values['events'], start=1):
    try:
      event_date = date.fromisoformat(event['date'])
    except ValueError as error:
      raise ValueError(f'Event {index} start date must use YYYY-MM-DD format') from error
    if event['transition_unit'] not in MODEL_TIME_UNIT_MICROSECONDS:
      raise ValueError(f'Choose a supported transition unit for event {index}')
    try:
      transition_value = int(event['transition_value'])
    except ValueError as error:
      raise ValueError(f'Event {index} transition must be a non-negative whole number') from error
    if transition_value < 0:
      raise ValueError(f'Event {index} transition must be a non-negative whole number')
    try:
      timedelta(microseconds=transition_value * MODEL_TIME_UNIT_MICROSECONDS[event['transition_unit']])
    except OverflowError as error:
      raise ValueError(f'Event {index} transition duration is too large') from error
    events.append({
      'start': event_date,
      'transition': {'unit': event['transition_unit'], 'value': transition_value},
    })

  return {
    'start_date': start_date,
    'timedelta': {'unit': values['timedelta_unit'], 'value': timedelta_value},
    'days_into_future': days_into_future,
    'corrected_std_dev': values['corrected_std_dev'],
    'events': events,
  }


def _model_time_unit_options(selected_unit: str) -> str:
  return ''.join(
    f'<option value="{unit}"{" selected" if selected_unit == unit else ""}>{label}</option>'
    for unit, label in MODEL_TIME_UNITS
  )


def _render_model_event_row(row: Dict[str, str]) -> str:
  transition_unit = row.get('transition_unit', 'days')
  return f'''<div class="model-event">
      <label>Start date<input type="date" name="model_event_date" value="{escape(row.get('date', ''), quote=True)}" required></label>
      <label>Transition length<input type="number" name="model_event_transition_value" min="0" step="1" value="{escape(row.get('transition_value', '30'), quote=True)}" required></label>
      <label>Transition unit<select name="model_event_transition_unit" required>{_model_time_unit_options(transition_unit)}</select></label>
      <button type="button" class="remove-model-event">Delete event</button>
    </div>'''


def _render_model_editor(selected_config: str, section: str, value: Any,
                         values_override: Optional[Dict[str, Any]] = None) -> str:
  values = _model_form_values(value) if values_override is None else values_override
  event_rows = ''.join(_render_model_event_row(row) for row in values['events'])
  template_row = _render_model_event_row({
    'date': '', 'transition_value': '30', 'transition_unit': 'days',
  })
  corrected_checked = ' checked' if values['corrected_std_dev'] else ''
  return f'''<form class="section-editor model-editor" action="/configuration/save" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="section" value="{escape(section, quote=True)}">
        <div class="model-fields">
          <label>Start date<input type="date" name="model_start_date" value="{escape(values['start_date'], quote=True)}" required></label>
          <label>Days into future<input type="number" name="model_days_into_future" min="0" step="1" value="{escape(values['days_into_future'], quote=True)}" required></label>
          <label>Time-step value<input type="number" name="model_timedelta_value" min="1" step="1" value="{escape(values['timedelta_value'], quote=True)}" required></label>
          <label>Time-step unit<select name="model_timedelta_unit" required>{_model_time_unit_options(values['timedelta_unit'])}</select></label>
          <label class="checkbox-label">Corrected standard deviation<input type="checkbox" name="model_corrected_std_dev" value="true"{corrected_checked}></label>
        </div>
        <fieldset class="model-events">
          <legend>Model events</legend>
          <div class="model-event-entries" id="model-event-entries">{event_rows}</div>
          <button type="button" id="add-model-event">Add event</button>
        </fieldset>
        <template id="model-event-template">{template_row}</template>
        <button type="submit">Save Model</button>
      </form>
      <script>
        const modelEventEntries = document.getElementById('model-event-entries');
        const modelEventTemplate = document.getElementById('model-event-template');
        document.getElementById('add-model-event').addEventListener('click', () => {{
          const row = modelEventTemplate.content.firstElementChild.cloneNode(true);
          modelEventEntries.append(row);
          row.querySelector('input[name="model_event_date"]').focus();
        }});
        modelEventEntries.addEventListener('click', (event) => {{
          if (event.target.closest('.remove-model-event')) event.target.closest('.model-event').remove();
        }});
      </script>'''


def _graph_value(data: Dict[str, Any], names: Tuple[str, ...], default: Any) -> Any:
  return next((data[name] for name in names if name in data), default)


def _graph_number_text(value: Any, default: str = '') -> str:
  if isinstance(value, bool) or value is None:
    return default
  if isinstance(value, (int, float)):
    try:
      if math.isfinite(value):
        return str(value)
    except OverflowError:
      pass
  return default


def _graph_pair_text(value: Any, default: Tuple[str, str] = ('', '')) -> Tuple[str, str]:
  if isinstance(value, (tuple, list)) and len(value) == 2:
    return (_graph_number_text(value[0]), _graph_number_text(value[1]))
  return default


def _graph_plot_rows(value: Any) -> list:
  plots = [value] if isinstance(value, dict) else value
  if not isinstance(plots, list):
    return []
  rows = []
  for plot in plots:
    if not isinstance(plot, dict):
      continue
    time_absolute = plot.get('time_absolute')
    start_day = _graph_value(plot, ('start_day', 'start-day', 'start'), None)
    past_days = _graph_value(plot, ('past_days', 'past-days', 'past'), None)
    if past_days is None and time_absolute is not True and start_day is None:
      past_days = plot.get('begin_day')
    absolute = start_day is not None or time_absolute is True
    if absolute:
      begin = start_day if start_day is not None else plot.get('begin_day', 0)
      end = _graph_value(plot, ('end_day', 'end-day', 'end'), None)
      if end is None:
        end = plot.get('end_day', int(begin) + 90 if str(begin).lstrip('-').isdigit() else 90)
      past_value, future_value = '', ''
      start_value, end_value = _graph_number_text(begin, '0'), _graph_number_text(end, '90')
    else:
      past_value = _graph_number_text(past_days, '1')
      future = _graph_value(plot, ('future_days', 'future-days', 'future'), None)
      if future is None:
        future = plot.get('end_day', 14)
      future_value = _graph_number_text(future, '14')
      start_value, end_value = '', ''
    y_min, y_max = _graph_pair_text(_graph_value(plot, ('y_window', 'y-window'), None))
    rows.append({
      'mode': 'absolute' if absolute else 'relative',
      'past_days': past_value,
      'future_days': future_value,
      'start_day': start_value,
      'end_day': end_value,
      'title': str(plot.get('title', '') or ''),
      'x_ticks': _graph_number_text(_graph_value(plot, ('x_ticks', 'x-ticks'), 7), '7'),
      'y_min': y_min,
      'y_max': y_max,
    })
  return rows


def _graph_band_rows(value: Any) -> list:
  bands = [value] if isinstance(value, dict) else value
  if not isinstance(bands, list):
    return []
  rows = []
  for band in bands:
    if not isinstance(band, dict):
      continue
    rows.append({
      'color': str(_graph_value(band, ('color', 'colour'), '') or ''),
      'min': _graph_number_text(band.get('min')),
      'max': _graph_number_text(band.get('max')),
      'alpha': _graph_number_text(band.get('alpha')),
    })
  return rows


def _graph_form_values(graph_data: Any = None, form: Any = None) -> Dict[str, Any]:
  if form is not None:
    def field(name: str, default: str = '') -> str:
      return str(form.get(f'graph_{name}', default)).strip()

    def field_rows(name: str) -> list:
      return form.getall(f'graph_{name}')

    plot_fields = {
      key: field_rows(f'plot_{key}')
      for key in ('mode', 'past_days', 'future_days', 'start_day', 'end_day',
                  'title', 'x_ticks', 'y_min', 'y_max')
    }
    plot_count = max((len(values) for values in plot_fields.values()), default=0)
    plots = []
    for index in range(plot_count):
      plots.append({
        key: values[index] if index < len(values) else default
        for key, values, default in (
          ('mode', plot_fields['mode'], 'relative'),
          ('past_days', plot_fields['past_days'], '1'),
          ('future_days', plot_fields['future_days'], '14'),
          ('start_day', plot_fields['start_day'], '0'),
          ('end_day', plot_fields['end_day'], '90'),
          ('title', plot_fields['title'], ''),
          ('x_ticks', plot_fields['x_ticks'], '7'),
          ('y_min', plot_fields['y_min'], ''),
          ('y_max', plot_fields['y_max'], ''),
        )
      })

    band_fields = {
      key: field_rows(f'band_{key}') for key in ('color', 'min', 'max', 'alpha')
    }
    band_count = max((len(values) for values in band_fields.values()), default=0)
    bands = [
      {
        key: values[index] if index < len(values) else default
        for key, values, default in (
          ('color', band_fields['color'], ''),
          ('min', band_fields['min'], ''),
          ('max', band_fields['max'], ''),
          ('alpha', band_fields['alpha'], ''),
        )
      }
      for index in range(band_count)
    ]
    return {
      'y_min': field('y_min'),
      'y_max': field('y_max'),
      'two_std_dev_in_band': form.get('graph_two_std_dev_in_band') == 'true',
      'units_value': field('units_value'),
      'units_unit': field('units_unit'),
      'confidence': form.get('graph_confidence') == 'true',
      'x_label': field('x_label'),
      'y_label': field('y_label'),
      'x_offset': field('x_offset'),
      'deactivate_full_plot': form.get('graph_deactivate_full_plot') == 'true',
      'prediction_error': form.get('graph_prediction_error') == 'true',
      'use_x_date': form.get('graph_use_x_date') == 'true',
      'plots': plots,
      'bands': bands,
    }

  graph_data = graph_data if isinstance(graph_data, dict) else {}
  y_min, y_max = _graph_pair_text(
    _graph_value(graph_data, ('y_window', 'y-window'), None), ('0', '400'))
  units_value, units_unit = _model_time_parts(graph_data.get('units'), 1, 'hours')

  def boolean(names: Tuple[str, ...], default: bool) -> bool:
    value = _graph_value(graph_data, names, default)
    if isinstance(value, bool):
      return value
    return str(value).strip().lower() in ('true', 'yes', '1', 'on')

  return {
    'y_min': y_min,
    'y_max': y_max,
    'two_std_dev_in_band': boolean(('two_std_dev_in_band', 'two-std-dev-in-band'), True),
    'units_value': units_value,
    'units_unit': units_unit,
    'confidence': boolean(('confidence',), True),
    'x_label': str(_graph_value(graph_data, ('x_label', 'x-label'), 'Time (days)')),
    'y_label': str(_graph_value(graph_data, ('y_label', 'y-label'), 'Estimated blood levels (ng/l)')),
    'x_offset': _graph_number_text(_graph_value(graph_data, ('x_offset', 'x-offset'), 0), '0'),
    'deactivate_full_plot': boolean(('deactivate_full_plot', 'deactivate-full-plot'), False),
    'prediction_error': boolean(('prediction_error', 'prediction-error'), False),
    'use_x_date': boolean(('use_x_date', 'use-x-date'), False),
    'plots': _graph_plot_rows(graph_data.get('plots')),
    'bands': _graph_band_rows(graph_data.get('bands')),
  }


def _graph_integer(value: str, label: str, minimum: Optional[int] = None) -> int:
  try:
    parsed = int(value)
  except (TypeError, ValueError) as error:
    raise ValueError(f'{label} must be a whole number') from error
  if minimum is not None and parsed < minimum:
    raise ValueError(f'{label} must be at least {minimum}')
  return parsed


def _graph_number(value: str, label: str) -> float:
  try:
    parsed = float(value)
  except (TypeError, ValueError) as error:
    raise ValueError(f'{label} must be a number') from error
  if not math.isfinite(parsed):
    raise ValueError(f'{label} must be a finite number')
  return int(parsed) if parsed.is_integer() else parsed


def _parse_graph_form(form: Any) -> Dict[str, Any]:
  values = _graph_form_values(form=form)
  y_min = _graph_number(values['y_min'], 'Graph minimum value')
  y_max = _graph_number(values['y_max'], 'Graph maximum value')
  if y_min >= y_max:
    raise ValueError('Graph minimum value must be less than its maximum value')

  units_unit = values['units_unit']
  if units_unit not in MODEL_TIME_UNIT_MICROSECONDS:
    raise ValueError('Choose a supported graph time unit')
  units_value = _graph_integer(values['units_value'], 'Graph units value', 1)
  try:
    timedelta(microseconds=units_value * MODEL_TIME_UNIT_MICROSECONDS[units_unit])
  except OverflowError as error:
    raise ValueError('Graph units duration is too large') from error

  try:
    x_offset = int(values['x_offset'])
  except ValueError as error:
    raise ValueError('Graph x offset must be a whole number') from error

  plots = []
  for index, row in enumerate(values['plots'], start=1):
    mode = row['mode']
    if mode not in ('relative', 'absolute'):
      raise ValueError(f'Choose a supported range type for plot {index}')
    if mode == 'relative':
      begin_day = _graph_integer(row['past_days'], f'Plot {index} past days', 0)
      end_day = _graph_integer(row['future_days'], f'Plot {index} future days', 0)
      plot = {'past_days': begin_day, 'future_days': end_day}
    else:
      begin_day = _graph_integer(row['start_day'], f'Plot {index} start day')
      end_day = _graph_integer(row['end_day'], f'Plot {index} end day')
      if begin_day >= end_day:
        raise ValueError(f'Plot {index} start must be less than its end')
      plot = {'start_day': begin_day, 'end_day': end_day}
    plot['x_ticks'] = _graph_integer(row['x_ticks'], f'Plot {index} x ticks', 1)
    if row['title'].strip():
      plot['title'] = row['title'].strip()
    if row['y_min'] or row['y_max']:
      if not row['y_min'] or not row['y_max']:
        raise ValueError(f'Plot {index} minimum and maximum values must both be provided')
      plot_y_min = _graph_number(row['y_min'], f'Plot {index} minimum value')
      plot_y_max = _graph_number(row['y_max'], f'Plot {index} maximum value')
      if plot_y_min >= plot_y_max:
        raise ValueError(f'Plot {index} minimum value must be less than its maximum value')
      plot['y_window'] = [plot_y_min, plot_y_max]
    plots.append(plot)

  bands = []
  for index, row in enumerate(values['bands'], start=1):
    color = row['color'].strip()
    if not color:
      raise ValueError(f'Band {index} color is required')
    band_min = _graph_number(row['min'], f'Band {index} minimum value')
    band_max = _graph_number(row['max'], f'Band {index} maximum value')
    if band_min >= band_max:
      raise ValueError(f'Band {index} minimum value must be less than its maximum value')
    band = {'color': color, 'min': band_min, 'max': band_max}
    if row['alpha']:
      alpha = _graph_number(row['alpha'], f'Band {index} alpha')
      if not 0 <= alpha <= 1:
        raise ValueError(f'Band {index} alpha must be between 0 and 1')
      band['alpha'] = alpha
    bands.append(band)

  return {
    'y_window': [y_min, y_max],
    'two_std_dev_in_band': values['two_std_dev_in_band'],
    'units': {'unit': units_unit, 'value': units_value},
    'plots': plots,
    'confidence': values['confidence'],
    'x_label': values['x_label'],
    'y_label': values['y_label'],
    'x_offset': x_offset,
    'deactivate_full_plot': values['deactivate_full_plot'],
    'prediction_error': values['prediction_error'],
    'use_x_date': values['use_x_date'],
    'bands': bands,
  }


def _render_graph_plot_row(row: Dict[str, str]) -> str:
  mode = row.get('mode', 'relative')
  relative_selected = ' selected' if mode == 'relative' else ''
  absolute_selected = ' selected' if mode == 'absolute' else ''
  relative_hidden = '' if mode == 'relative' else ' hidden'
  absolute_hidden = '' if mode == 'absolute' else ' hidden'
  return f'''<div class="graph-entry graph-plot">
      <label>Range type<select name="graph_plot_mode" class="graph-plot-mode">
        <option value="relative"{relative_selected}>Relative days</option>
        <option value="absolute"{absolute_selected}>Absolute days</option>
      </select></label>
      <label>Plot title<input name="graph_plot_title" value="{escape(row.get('title', ''), quote=True)}"></label>
      <label>X-axis ticks<input type="number" name="graph_plot_x_ticks" min="1" step="1" value="{escape(row.get('x_ticks', '7'), quote=True)}" required></label>
      <div class="graph-range-fields graph-plot-relative"{relative_hidden}>
        <label>Past days<input type="number" name="graph_plot_past_days" step="1" value="{escape(row.get('past_days', '1'), quote=True)}" required></label>
        <label>Future days<input type="number" name="graph_plot_future_days" step="1" value="{escape(row.get('future_days', '14'), quote=True)}" required></label>
      </div>
      <div class="graph-range-fields graph-plot-absolute"{absolute_hidden}>
        <label>Start day<input type="number" name="graph_plot_start_day" step="1" value="{escape(row.get('start_day', '0'), quote=True)}" required></label>
        <label>End day<input type="number" name="graph_plot_end_day" step="1" value="{escape(row.get('end_day', '90'), quote=True)}" required></label>
      </div>
      <div class="graph-range-fields">
        <label>Minimum Y value (optional)<input type="number" name="graph_plot_y_min" step="any" value="{escape(row.get('y_min', ''), quote=True)}"></label>
        <label>Maximum Y value (optional)<input type="number" name="graph_plot_y_max" step="any" value="{escape(row.get('y_max', ''), quote=True)}"></label>
      </div>
      <button type="button" class="remove-graph-plot">Delete plot</button>
    </div>'''


def _render_graph_band_row(row: Dict[str, str]) -> str:
  return f'''<div class="graph-entry graph-band">
      <label>Color<input name="graph_band_color" value="{escape(row.get('color', ''), quote=True)}" required></label>
      <label>Minimum value<input type="number" name="graph_band_min" step="any" value="{escape(row.get('min', ''), quote=True)}" required></label>
      <label>Maximum value<input type="number" name="graph_band_max" step="any" value="{escape(row.get('max', ''), quote=True)}" required></label>
      <label>Alpha (optional)<input type="number" name="graph_band_alpha" min="0" max="1" step="any" value="{escape(row.get('alpha', ''), quote=True)}"></label>
      <button type="button" class="remove-graph-band">Delete band</button>
    </div>'''


def _graph_time_unit_options(selected_unit: str) -> str:
  return ''.join(
    f'<option value="{unit}"{" selected" if selected_unit == unit else ""}>{label}</option>'
    for unit, label in MODEL_TIME_UNITS
  )


def _render_graph_editor(selected_config: str, section: str, value: Any,
                         values_override: Optional[Dict[str, Any]] = None) -> str:
  values = _graph_form_values(value) if values_override is None else values_override
  plot_rows = ''.join(_render_graph_plot_row(row) for row in values['plots'])
  band_rows = ''.join(_render_graph_band_row(row) for row in values['bands'])
  plot_template = _render_graph_plot_row({
    'mode': 'relative', 'past_days': '1', 'future_days': '14', 'start_day': '0',
    'end_day': '90', 'title': '', 'x_ticks': '7', 'y_min': '', 'y_max': '',
  })
  band_template = _render_graph_band_row({'color': '', 'min': '', 'max': '', 'alpha': ''})
  boolean_fields = (
    ('two_std_dev_in_band', 'Two standard deviations in band'),
    ('confidence', 'Confidence'),
    ('deactivate_full_plot', 'Deactivate full plot'),
    ('prediction_error', 'Prediction error'),
    ('use_x_date', 'Use dates on X axis'),
  )
  boolean_inputs = ''.join(
    f'<label class="checkbox-label">{label}<input type="checkbox" '
    f'name="graph_{name}" value="true"{" checked" if values[name] else ""}></label>'
    for name, label in boolean_fields
  )
  return f'''<form class="section-editor graph-editor" action="/configuration/save" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="section" value="{escape(section, quote=True)}">
        <div class="graph-fields">
          <label>Minimum y-value<input type="number" name="graph_y_min" step="any" value="{escape(values['y_min'], quote=True)}" required></label>
          <label>Maximum y-value<input type="number" name="graph_y_max" step="any" value="{escape(values['y_max'], quote=True)}" required></label>
          <label>Graph units value<input type="number" name="graph_units_value" min="1" step="1" value="{escape(values['units_value'], quote=True)}" required></label>
          <label>Graph units unit<select name="graph_units_unit" required>{_graph_time_unit_options(values['units_unit'])}</select></label>
          <label>X-axis label<input name="graph_x_label" value="{escape(values['x_label'], quote=True)}" required></label>
          <label>Y-axis label<input name="graph_y_label" value="{escape(values['y_label'], quote=True)}" required></label>
          <label>X offset<input type="number" name="graph_x_offset" step="1" value="{escape(values['x_offset'], quote=True)}" required></label>
          {boolean_inputs}
        </div>
        <fieldset class="graph-lists">
          <legend>Plots</legend>
          <div class="graph-entries" id="graph-plot-entries">{plot_rows}</div>
          <button type="button" id="add-graph-plot">Add plot</button>
        </fieldset>
        <template id="graph-plot-template">{plot_template}</template>
        <fieldset class="graph-lists">
          <legend>Bands</legend>
          <div class="graph-entries" id="graph-band-entries">{band_rows}</div>
          <button type="button" id="add-graph-band">Add band</button>
        </fieldset>
        <template id="graph-band-template">{band_template}</template>
        <button type="submit">Save Graph</button>
      </form>
      <script>
        const graphPlotEntries = document.getElementById('graph-plot-entries');
        const graphPlotTemplate = document.getElementById('graph-plot-template');
        function configureGraphPlot(row) {{
          const absolute = row.querySelector('.graph-plot-mode').value === 'absolute';
          row.querySelectorAll('.graph-plot-relative input').forEach((input) => {{
            input.required = !absolute;
          }});
          row.querySelectorAll('.graph-plot-absolute input').forEach((input) => {{
            input.required = absolute;
          }});
          row.querySelector('.graph-plot-relative').hidden = absolute;
          row.querySelector('.graph-plot-absolute').hidden = !absolute;
        }}
        graphPlotEntries.querySelectorAll('.graph-plot').forEach(configureGraphPlot);
        document.getElementById('add-graph-plot').addEventListener('click', () => {{
          const row = graphPlotTemplate.content.firstElementChild.cloneNode(true);
          graphPlotEntries.append(row);
          configureGraphPlot(row);
          row.querySelector('.graph-plot-mode').focus();
        }});
        graphPlotEntries.addEventListener('change', (event) => {{
          if (event.target.matches('.graph-plot-mode')) configureGraphPlot(event.target.closest('.graph-plot'));
        }});
        graphPlotEntries.addEventListener('click', (event) => {{
          if (event.target.closest('.remove-graph-plot')) event.target.closest('.graph-plot').remove();
        }});
        const graphBandEntries = document.getElementById('graph-band-entries');
        const graphBandTemplate = document.getElementById('graph-band-template');
        document.getElementById('add-graph-band').addEventListener('click', () => {{
          const row = graphBandTemplate.content.firstElementChild.cloneNode(true);
          graphBandEntries.append(row);
          row.querySelector('input[name="graph_band_color"]').focus();
        }});
        graphBandEntries.addEventListener('click', (event) => {{
          if (event.target.closest('.remove-graph-band')) event.target.closest('.graph-band').remove();
        }});
      </script>'''


def _available_drug_names() -> list:
  project_root = Path(__file__).resolve().parents[1]
  if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))
  database = import_module('drugs.drug_db')
  try:
    return database.available_drugs()
  except AttributeError:
    drug_classes = [
      getattr(database, name)
      for name in database.available_drugs.__code__.co_names
      if isinstance(getattr(database, name, None), type)
    ]
    return [drug_class().name for drug_class in drug_classes]


def _is_matplotlib_color(value: Any) -> bool:
  if not isinstance(value, str):
    return False
  from matplotlib.colors import is_color_like
  return is_color_like(value)


def _drug_rows(drug_data: Any) -> list:
  if not isinstance(drug_data, dict):
    return []
  rows = []
  for key, definition in drug_data.items():
    if isinstance(definition, dict):
      name = definition.get('name', key)
      factor = definition.get('factor', 1)
      color = definition.get('color', '') or ''
      line_style = definition.get('linestyle', definition.get('line_style', definition.get('line-style', '')))
    else:
      name = definition
      factor = 1
      color = ''
      line_style = ''
    line_style = DRUG_LINE_STYLE_ALIASES.get(str(line_style), str(line_style))
    rows.append({'key': str(key), 'name': str(name), 'factor': str(factor),
                 'color': str(color), 'linestyle': line_style})
  return rows


def _drug_form_rows(form: Any) -> list:
  keys = form.getall('drug_key')
  names = form.getall('drug_name')
  factors = form.getall('drug_factor')
  colors = form.getall('drug_color')
  line_styles = form.getall('drug_linestyle')
  row_count = max(len(keys), len(names), len(factors), len(colors), len(line_styles))
  return [
    {
      'key': keys[index] if index < len(keys) else '',
      'name': names[index] if index < len(names) else '',
      'factor': factors[index] if index < len(factors) else '',
      'color': colors[index] if index < len(colors) else '',
      'linestyle': line_styles[index] if index < len(line_styles) else '',
    }
    for index in range(row_count)
  ]


def _parse_drug_form(form: Any) -> Dict[str, Dict[str, Any]]:
  rows = _drug_form_rows(form)
  if not rows:
    raise ValueError('The drugs section must contain at least one drug')

  available_names = set(_available_drug_names())
  drugs = {}
  for row in rows:
    key = row['key'].strip()
    name = row['name'].strip()
    factor_text = row['factor'].strip()
    if not key:
      raise ValueError('Each drug must have a user-defined key')
    if key in drugs:
      raise ValueError(f'Drug key {key} must be unique')
    if name not in available_names:
      raise ValueError('Choose a drug name from the available list')
    try:
      factor = float(factor_text)
    except ValueError as error:
      raise ValueError(f'The factor for {key} must be a positive number') from error
    if not math.isfinite(factor) or factor <= 0:
      raise ValueError(f'The factor for {key} must be a positive number')
    if factor.is_integer():
      factor = int(factor)
    drug = {'name': name, 'factor': factor}
    color = row['color'].strip()
    if color:
      if not _is_matplotlib_color(color):
        raise ValueError(f'The color for {key} must be a valid Matplotlib color')
      drug['color'] = color
    line_style = row['linestyle'].strip()
    if line_style:
      if line_style not in {value for value, _ in DRUG_LINE_STYLE_OPTIONS}:
        raise ValueError('Choose a supported line style')
      drug['linestyle'] = line_style
    drugs[key] = drug
  return drugs


def _render_drug_row(row: Dict[str, str], available_names: list) -> str:
  key = row.get('key', '')
  name = row.get('name', '')
  factor = row.get('factor', '1')
  color = row.get('color', '')
  line_style = DRUG_LINE_STYLE_ALIASES.get(row.get('linestyle', ''), row.get('linestyle', ''))
  options = ['<option value="" disabled>Select a drug</option>']
  for available_name in available_names:
    selected = ' selected' if name == available_name else ''
    options.append(
      f'<option value="{escape(available_name, quote=True)}"{selected}>'
      f'{escape(available_name)}</option>'
    )
  if name and name not in available_names:
    options.append(
      f'<option value="{escape(name, quote=True)}" selected disabled>'
      f'Unavailable: {escape(name)}</option>'
    )
  elif not name:
    options[0] = '<option value="" selected disabled>Select a drug</option>'
  line_style_options = ['<option value="">Default</option>']
  for style_value, style_label in DRUG_LINE_STYLE_OPTIONS:
    selected = ' selected' if line_style == style_value else ''
    line_style_options.append(f'<option value="{style_value}"{selected}>{style_label}</option>')
  return f'''<div class="drug-entry">
      <label>Key<input name="drug_key" value="{escape(key, quote=True)}" required></label>
      <label>Name<select name="drug_name" required>{''.join(options)}</select></label>
      <label>Factor<input type="number" name="drug_factor" min="0" step="any" value="{escape(factor, quote=True)}" required></label>
      <label>Color<input name="drug_color" value="{escape(color, quote=True)}" placeholder="#1f77b4"></label>
      <label>Line style<select name="drug_linestyle">{''.join(line_style_options)}</select></label>
      <button type="button" class="remove-drug">Delete</button>
    </div>'''


def _render_drug_editor(selected_config: str, section: str, value: Any,
                        rows_override: Optional[list] = None) -> str:
  available_names = _available_drug_names()
  rows = _drug_rows(value) if rows_override is None else rows_override
  rendered_rows = ''.join(_render_drug_row(row, available_names) for row in rows)
  template_row = _render_drug_row({'key': '', 'name': '', 'factor': '1', 'color': '', 'linestyle': ''}, available_names)
  return f'''<form class="section-editor drug-editor" action="/configuration/save" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="section" value="{escape(section, quote=True)}">
        <p>Each row becomes a keyed drug entry in the configuration.</p>
        <div class="drug-entries" id="drug-entries">{rendered_rows}</div>
        <button type="button" id="add-drug">Add drug</button>
        <template id="drug-row-template">{template_row}</template>
        <button type="submit">Save Drugs</button>
      </form>
      <script>
        const drugEntries = document.getElementById('drug-entries');
        const drugTemplate = document.getElementById('drug-row-template');
        document.getElementById('add-drug').addEventListener('click', () => {{
          const row = drugTemplate.content.firstElementChild.cloneNode(true);
          drugEntries.append(row);
          row.querySelector('input[name="drug_key"]').focus();
        }});
        drugEntries.addEventListener('click', (event) => {{
          if (event.target.closest('.remove-drug')) event.target.closest('.drug-entry').remove();
        }});
      </script>'''


def _parse_configuration_section(section: str, section_yaml: str) -> Any:
  try:
    value = yaml.safe_load(section_yaml)
  except yaml.YAMLError as error:
    raise ValueError(f"Could not parse YAML for the {section} section: {error}") from error

  canonical = SECTION_ALIASES.get(section)
  if value is None:
    if canonical in ('drugs', 'model', 'doses'):
      raise ValueError(f"The {section} section cannot be empty")
    return None

  expected_types = {
    'drugs': dict,
    'model': dict,
    'graph': dict,
    'labs': (dict, list),
    'doses': dict,
    'print_estimates': list,
  }
  expected = expected_types.get(canonical)
  if expected is not None and not isinstance(value, expected):
    expected_name = 'mapping' if expected is dict else 'list'
    if isinstance(expected, tuple):
      expected_name = 'mapping or list'
    raise ValueError(f"The {section} section must be a YAML {expected_name}")
  if canonical == 'drugs':
    if not value:
      raise ValueError("The drugs section must contain at least one drug")
    for key, definition in value.items():
      if not isinstance(key, str) or not isinstance(definition, dict):
        raise ValueError("Each drug must have a string key and a mapping definition")
      name = definition.get('name')
      factor = definition.get('factor')
      if not isinstance(name, str) or name not in _available_drug_names():
        raise ValueError('Choose a drug name from the available list')
      if (isinstance(factor, bool) or not isinstance(factor, (int, float))
          or not math.isfinite(factor) or factor <= 0):
        raise ValueError(f'The factor for {key} must be a positive number')
      color = definition.get('color')
      if color not in (None, '') and not _is_matplotlib_color(color):
        raise ValueError(f'The color for {key} must be a valid Matplotlib color')
      line_style = definition.get('linestyle', definition.get('line_style', definition.get('line-style')))
      if (line_style not in (None, '')
          and (not isinstance(line_style, str) or line_style not in DRUG_LINE_STYLE_ALIASES)):
        raise ValueError(f'Choose a supported line style for {key}')
  elif canonical == 'model':
    start_date = value.get('start_date', value.get('start-date'))
    if start_date is None:
      raise ValueError("The model section must include start_date")
    try:
      _parse_date(start_date)
    except ValueError as error:
      raise ValueError("The model start_date must use YYYY-MM-DD format") from error
  elif canonical == 'doses':
    for drug, records in value.items():
      if drug != 'file' and not isinstance(records, list):
        raise ValueError(f"Doses for {drug} must be a YAML list")
  return value


def _render_dose_storage_editor(selected_config: str, section: str, config_path: Path,
                                config_data: Dict[str, Any]) -> str:
  section_value = config_data.get(section) or {}
  if not isinstance(section_value, dict):
    return '<p class="error">The doses section must be a YAML mapping.</p>'
  configured_file = _dose_storage_path(config_path, config_data)
  if configured_file is not None:
    file_name = configured_file.name
    return f'''<p>Doses are stored in the separate file <strong>{escape(file_name)}</strong>.</p>
      <form class="section-editor" action="/configuration/doses/integrate" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <button type="submit">Reintegrate doses into configuration</button>
      </form>
      <p>The existing dose file is kept as a copy after reintegration.</p>'''
  default_name = f'{config_path.stem}.doses.yaml'
  return f'''<p>Doses are stored in this configuration file.</p>
      <form class="section-editor" action="/configuration/doses/separate" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <label>Dose file name (saved beside the configuration)
          <input type="text" name="dose_file_name" value="{escape(default_name, quote=True)}" required>
        </label>
        <button type="submit">Move doses to separate file</button>
      </form>'''


def _render_configuration_page(config_data: Dict[str, Any], config_files: Dict[str, Path],
                               selected_config: str, error: Optional[str] = None,
                               saved: bool = False,
                               section_override: Optional[Tuple[str, str]] = None,
                               selected_section: Optional[str] = None,
                               drug_rows_override: Optional[list] = None,
                               model_values_override: Optional[Dict[str, Any]] = None,
                               graph_values_override: Optional[Dict[str, Any]] = None) -> str:
  message = ''
  if error:
    message = f'<p class="error" role="alert">{escape(error)}</p>'
  elif saved:
    message = '<p class="success" role="status">Configuration section saved.</p>'
  elif request.query.get('created') == '1':
    message = '<p class="success" role="status">Configuration file created.</p>'
  elif request.query.get('archived') == '1':
    message = '<p class="success" role="status">Configuration archived.</p>'
  elif request.query.get('restored') == '1':
    message = '<p class="success" role="status">Configuration restored.</p>'

  config_options = ''.join(
    f'<option value="{escape(name, quote=True)}"{" selected" if name == selected_config else ""}>'
    f'{escape(name)}</option>'
    for name in sorted(config_files, key=str.lower)
  )
  selected_chart = request.query.get('chart')
  chart_input = (f'<input type="hidden" name="chart" value="{escape(selected_chart, quote=True)}">'
                 if selected_chart is not None else '')
  archive_disabled = ' disabled' if len(config_files) <= 1 else ''
  selected_files_tab = request.query.get('files_tab') or request.forms.get('files_tab')
  selected_files_tab = {
    'configuration': 'Configuration',
    'archive': 'Archive',
  }.get(str(selected_files_tab).lower(), 'Configuration')
  file_tabs = []
  for index, name in enumerate(('Configuration', 'Archive')):
    selected = name == selected_files_tab
    file_tabs.append(
      f'<button type="button" id="configuration-files-tab-{index}" role="tab" '
      f'aria-selected="{str(selected).lower()}" '
      f'aria-controls="configuration-files-panel-{index}" '
      f'tabindex="{"0" if selected else "-1"}">{name}</button>'
    )
  archive_directory = config_files[selected_config].parent / 'archive'
  archived_configurations = []
  if not archive_directory.is_symlink() and archive_directory.is_dir():
    for path in sorted(archive_directory.iterdir(), key=lambda item: item.name.lower()):
      if (path.is_symlink() or not path.is_file()
          or path.suffix.lower() not in ('.yaml', '.yml')):
        continue
      try:
        archived_data = _read_yaml(path)
      except (OSError, ValueError, yaml.YAMLError):
        continue
      if (isinstance(archived_data, dict) and isinstance(archived_data.get('drugs'), dict)
          and archived_data['drugs']):
        archived_configurations.append(path.name)
  archive_rows = ''.join(
    f'''<li><span>{escape(name)}</span>
      <form class="section-editor" action="/configuration/restore" method="post"
            onsubmit="return confirm('Restore this configuration?');">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="filename" value="{escape(name, quote=True)}">
        <input type="hidden" name="files_tab" value="Archive">
        <button type="submit">Restore</button>
      </form>
    </li>'''
    for name in archived_configurations
  )
  archive_contents = (f'<ul class="backup-file-list">{archive_rows}</ul>'
                      if archived_configurations else '<p>No archived configurations.</p>')
  file_controls = f'''<section class="configuration-section configuration-files">
    <h2>Configuration files</h2>
    <div class="configuration-tabs" role="tablist" aria-label="Configuration files" id="configuration-files-tabs">{"".join(file_tabs)}</div>
    <section id="configuration-files-panel-0" role="tabpanel" aria-labelledby="configuration-files-tab-0"{'' if selected_files_tab == 'Configuration' else ' hidden'}>
    <form class="config-selector" action="/configuration" method="get">
      {chart_input}
      <label>Configuration file<select name="config">{config_options}</select></label>
      <button type="submit">Load configuration</button>
    </form>
    <form class="section-editor" action="/configuration/create" method="post">
      <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
      <label>New configuration filename
        <input type="text" name="filename" placeholder="new-config.yaml" required>
      </label>
      <button type="submit">Create configuration</button>
    </form>
    <form class="section-editor" action="/configuration/archive" method="post"
          onsubmit="return confirm('Archive the selected configuration?');">
      <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
      <button type="submit"{archive_disabled}>Archive selected configuration</button>
      <p>Archived files are moved to the <code>archive</code> subdirectory. At least one active configuration must remain.</p>
    </form>
    </section>
    <section id="configuration-files-panel-1" role="tabpanel" aria-labelledby="configuration-files-tab-1"{'' if selected_files_tab == 'Archive' else ' hidden'}>
      <h3>Archive</h3>
      {archive_contents}
    </section>
  </section>'''

  sections = _configuration_sections(config_data)
  selected_index = next((index for index, (section, _, _) in enumerate(sections)
                         if str(section) == selected_section), 0)
  tabs = []
  panels = []
  for index, (section, label, value) in enumerate(sections):
    if SECTION_ALIASES.get(str(section)) == 'drugs':
      rows_override = drug_rows_override if str(section) == selected_section else None
      section_editor = _render_drug_editor(selected_config, str(section), value, rows_override)
    elif SECTION_ALIASES.get(str(section)) == 'model':
      values_override = model_values_override if str(section) == selected_section else None
      section_editor = _render_model_editor(selected_config, str(section), value, values_override)
    elif SECTION_ALIASES.get(str(section)) == 'graph':
      values_override = graph_values_override if str(section) == selected_section else None
      section_editor = _render_graph_editor(selected_config, str(section), value, values_override)
    elif SECTION_ALIASES.get(str(section)) == 'doses':
      section_editor = _render_dose_storage_editor(
        selected_config, str(section), config_files[selected_config], config_data)
    else:
      section_yaml = yaml.safe_dump(value, sort_keys=False, allow_unicode=True)
      if section_override is not None and section_override[0] == section:
        section_yaml = section_override[1]
      section_editor = f'''<form class="section-editor" action="/configuration/save" method="post">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="section" value="{escape(str(section), quote=True)}">
        <label>Edit YAML for {escape(str(section))}<textarea name="section_yaml" spellcheck="false">{escape(section_yaml)}</textarea></label>
        <button type="submit">Save {escape(label)}</button>
      </form>'''
    selected = index == selected_index
    selected_attr = 'true' if selected else 'false'
    hidden_attr = '' if selected else ' hidden'
    tab_index = '0' if selected else '-1'
    tabs.append(
      f'<button type="button" id="configuration-tab-{index}" role="tab" '
      f'aria-selected="{selected_attr}" aria-controls="configuration-panel-{index}" '
      f'tabindex="{tab_index}">{escape(label)}</button>'
    )
    panels.append(f'''<section id="configuration-panel-{index}" role="tabpanel" aria-labelledby="configuration-tab-{index}"{hidden_attr}>
      <section class="configuration-section">
      <h2>{escape(label)}</h2>
      {section_editor}
      </section>
    </section>''')
  content = (
    f'<h1>Configuration</h1><p>Contents of <strong>{escape(selected_config)}</strong>. '
    'Edit and save each section independently; existing files are backed up before replacement.</p>'
    f'{message}{file_controls}<h2>Configuration sections</h2>'
    f'<div class="configuration-tabs" role="tablist" aria-label="Configuration sections" id="configuration-section-tabs">{"".join(tabs)}</div>'
    f'{"".join(panels)}'
    '''<script>
      function connectTabs(tabListId) {
        const tabs = Array.from(document.querySelectorAll(`#${tabListId} [role="tab"]`));
        const panels = tabs.map((tab) => document.getElementById(tab.getAttribute('aria-controls')));
        function activateTab(index, moveFocus = false) {
          tabs.forEach((tab, tabIndex) => {
            const selected = tabIndex === index;
            tab.setAttribute('aria-selected', String(selected));
            tab.tabIndex = selected ? 0 : -1;
            panels[tabIndex].hidden = !selected;
          });
          if (moveFocus) tabs[index].focus();
        }
        tabs.forEach((tab, index) => {
          tab.addEventListener('click', () => activateTab(index));
          tab.addEventListener('keydown', (event) => {
            let nextIndex;
            if (event.key === 'ArrowRight') nextIndex = (index + 1) % tabs.length;
            else if (event.key === 'ArrowLeft') nextIndex = (index + tabs.length - 1) % tabs.length;
            else if (event.key === 'Home') nextIndex = 0;
            else if (event.key === 'End') nextIndex = tabs.length - 1;
            else return;
            event.preventDefault();
            activateTab(nextIndex, true);
          });
        });
      }
      connectTabs('configuration-files-tabs');
      connectTabs('configuration-section-tabs');
    </script>'''
  )
  return _render_layout('configuration', 'Configuration', content, config_files, selected_config)


def _configured_plot_titles(config_path: Path) -> Tuple[str, ...]:
  config_data = _read_yaml(config_path)
  graph = config_data.get('graph', config_data.get('graphs', {}))
  from hormone_levels import configured_graph_titles
  return tuple(configured_graph_titles(graph))


def _generate_plots(config_path: Path, output_directory: Path,
                    plot_title: Optional[str] = None) -> Tuple[Path, ...]:
  project_root = Path(__file__).resolve().parents[1]
  if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))
  import matplotlib
  from hormone_levels import HormoneLevels

  with PLOT_RENDER_LOCK:
    matplotlib.use('Agg', force=True)
    levels = HormoneLevels(config_path, output_directory, plot_title)
  return tuple(levels.plot_files)


def create_app(config_path: Path, output_path: Optional[Path] = None,
               plot_cache_directory: Optional[Path] = None) -> Bottle:
  default_config_path = Path(config_path).expanduser().resolve()
  default_config = default_config_path.name
  config_directory = default_config_path.parent
  config_files = {}
  for path in config_directory.iterdir():
    if not path.is_file() or path.suffix.lower() not in ('.yaml', '.yml'):
      continue
    resolved_path = path.resolve()
    if resolved_path.parent != config_directory:
      continue
    try:
      candidate = _read_yaml(resolved_path)
    except ValueError:
      continue
    if isinstance(candidate.get('drugs'), dict) and candidate['drugs']:
      config_files[path.name] = resolved_path
  config_files.setdefault(default_config, default_config_path)
  plot_root = (Path(plot_cache_directory).expanduser().resolve()
               if plot_cache_directory is not None else Path(__file__).resolve().parent / 'cache')
  plot_root.mkdir(parents=True, exist_ok=True)
  config_ids = {name: hashlib.sha256(name.encode('utf-8')).hexdigest()[:16] for name in config_files}
  plot_directories = {name: plot_root / config_ids[name] for name in config_files}
  app = Bottle()
  app.config['plot_cache_directory'] = plot_root
  settings_path = config_directory / 'webGUI.yaml'
  legacy_settings_path = config_directory / '.hormone_levels_webgui.json'
  app.config['options_path'] = settings_path
  default_settings = {
    'cache_minutes': PLOT_CACHE_SECONDS // 60,
    'auto_regenerate': True,
    'chart_size': 100,
    **BACKUP_RETENTION_DEFAULTS,
    'server_host': '127.0.0.1',
    'server_port': 8888,
    'server_allowed_networks': [],
  }

  def load_plot_settings() -> Dict[str, Any]:
    try:
      if settings_path.exists():
        settings = yaml.safe_load(settings_path.read_text(encoding='utf-8'))
      else:
        settings = json.loads(legacy_settings_path.read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError):
      return dict(default_settings)
    if not isinstance(settings, dict):
      return dict(default_settings)
    caching = settings.get('Caching')
    if not isinstance(caching, dict):
      caching = settings
    backup_group = settings.get('Backups')
    if not isinstance(backup_group, dict):
      backup_group = settings
    if 'Web Server' in settings and not isinstance(settings['Web Server'], dict):
      raise ValueError('Web Server settings must be a mapping')
    web_server = settings.get('Web Server')
    if not isinstance(web_server, dict):
      web_server = settings
    cache_minutes = caching.get('cache_minutes')
    auto_regenerate = caching.get('auto_regenerate')
    chart_size = caching.get('chart_size', default_settings['chart_size'])
    backup_settings = {
      name: backup_group.get(name, default_settings[name])
      for name, _, _ in BACKUP_RETENTION_FIELDS
    }
    server_host = web_server.get('host', default_settings['server_host'])
    server_port = web_server.get('port', default_settings['server_port'])
    try:
      server_allowed_networks = _normalise_allowed_networks(
        web_server.get('allowed_networks', default_settings['server_allowed_networks']))
    except ValueError as error:
      raise ValueError(f'Invalid Web Server allowed_networks: {error}') from error
    if (isinstance(cache_minutes, bool) or not isinstance(cache_minutes, int)
        or not 1 <= cache_minutes <= PLOT_CACHE_MINUTES_MAX
        or not isinstance(auto_regenerate, bool)
        or isinstance(chart_size, bool) or not isinstance(chart_size, int)
        or chart_size not in CHART_SIZE_OPTIONS
        or not isinstance(server_host, str) or not server_host.strip()
        or any(character.isspace() for character in server_host)
        or isinstance(server_port, bool) or not isinstance(server_port, int)
        or not 1 <= server_port <= 65535
        or any(isinstance(backup_settings[name], bool)
             or not isinstance(backup_settings[name], int)
             or not minimum <= backup_settings[name] <= BACKUP_RETENTION_MAX
             for name, _, minimum in BACKUP_RETENTION_FIELDS)):
      return dict(default_settings)
    return {
      'cache_minutes': cache_minutes,
      'auto_regenerate': auto_regenerate,
      'chart_size': chart_size,
      **backup_settings,
      'server_host': server_host,
      'server_port': server_port,
      'server_allowed_networks': server_allowed_networks,
    }

  plot_settings = load_plot_settings()
  app.config['server_host'] = plot_settings['server_host']
  app.config['server_port'] = plot_settings['server_port']
  app.config['server_allowed_networks'] = list(plot_settings['server_allowed_networks'])
  default_store = DoseStore(default_config_path, output_path, plot_settings)
  settings_lock = Lock()

  def get_plot_settings() -> Dict[str, Any]:
    with settings_lock:
      return dict(plot_settings)

  @app.hook('before_request')
  def restrict_request_origin() -> None:
    allowed_networks = get_plot_settings()['server_allowed_networks']
    if not allowed_networks:
      return
    try:
      client_address = ipaddress.ip_address(request.environ.get('REMOTE_ADDR', ''))
    except ValueError:
      abort(403, 'Access denied by the Web Server IP/network restrictions')
    if isinstance(client_address, ipaddress.IPv6Address) and client_address.ipv4_mapped:
      client_address = client_address.ipv4_mapped
    for allowed_network in allowed_networks:
      network = ipaddress.ip_network(allowed_network, strict=False)
      if client_address.version == network.version and client_address in network:
        return
    abort(403, 'Access denied by the Web Server IP/network restrictions')

  def save_plot_settings(settings: Dict[str, Any]) -> None:
    temporary_path = None
    try:
      with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=config_directory,
                                       prefix='.hormone-levels-options-', suffix='.tmp',
                                       delete=False) as settings_file:
        temporary_path = Path(settings_file.name)
        persisted_settings = {
          'Caching': {
            'cache_minutes': settings['cache_minutes'],
            'auto_regenerate': settings['auto_regenerate'],
            'chart_size': settings['chart_size'],
          },
          'Backups': {
            name: settings[name]
            for name, _, _ in BACKUP_RETENTION_FIELDS
          },
          'Web Server': {
            'host': settings['server_host'],
            'port': settings['server_port'],
            'allowed_networks': settings['server_allowed_networks'],
          },
        }
        yaml.safe_dump(persisted_settings, settings_file, sort_keys=False, allow_unicode=True)
      temporary_path.replace(settings_path)
    except OSError:
      if temporary_path is not None:
        temporary_path.unlink(missing_ok=True)
      raise
    with settings_lock:
      plot_settings.clear()
      plot_settings.update(settings)
    app.config['server_host'] = settings['server_host']
    app.config['server_port'] = settings['server_port']
    app.config['server_allowed_networks'] = list(settings['server_allowed_networks'])

  plot_cache = {}
  plot_cache_lock = Lock()
  plot_generation_active = set()
  plot_generation_locks = {name: Lock() for name in config_files}
  app.config['plot_background_threads'] = []

  def generate_plot(config_name: str, config_signature: Tuple[int, int],
                    title: str) -> bool:
    config_path = config_files[config_name]
    output_directory = plot_directories[config_name]
    output_directory.mkdir(parents=True, exist_ok=True)
    try:
      current_stat = config_path.stat()
    except OSError:
      return False
    if (current_stat.st_mtime_ns, current_stat.st_size) != config_signature:
      return False
    with tempfile.TemporaryDirectory(prefix='.generating-', dir=output_directory) as staging_name:
      staging_directory = Path(staging_name)
      generated_files = _generate_plots(config_path, staging_directory, title)
      try:
        current_stat = config_path.stat()
      except OSError:
        return False
      if (current_stat.st_mtime_ns, current_stat.st_size) != config_signature:
        return False
      generated = False
      for generated_file in generated_files:
        generated_file = Path(generated_file)
        destination = output_directory / generated_file.name
        if generated_file.resolve() == destination.resolve():
          generated = generated or destination.is_file()
          continue
        if not generated_file.is_file():
          continue
        try:
          generated_file.resolve().relative_to(staging_directory.resolve())
        except ValueError:
          continue
        os.replace(generated_file, destination)
        generated = True
      return generated

  def start_background_generation(config_name: str, config_signature: Tuple[int, int],
                                  titles_to_generate: Tuple[str, ...],
                                  plot_files: Tuple[Path, ...]) -> None:
    with plot_cache_lock:
      if config_name in plot_generation_active:
        return
      cached = plot_cache.get(config_name)
      if cached is None or cached[1] != config_signature:
        plot_cache[config_name] = (monotonic(), config_signature, plot_files)
      plot_generation_active.add(config_name)

    def generate_remaining() -> None:
      generation_succeeded = False
      try:
        with plot_generation_locks[config_name]:
          generation_succeeded = True
          for title in titles_to_generate:
            if not generate_plot(config_name, config_signature, title):
              generation_succeeded = False
              break
      except Exception:
        generation_succeeded = False
      finally:
        with plot_cache_lock:
          plot_generation_active.discard(config_name)
          try:
            current_stat = config_files[config_name].stat()
            current_signature = (current_stat.st_mtime_ns, current_stat.st_size)
          except (KeyError, OSError):
            current_signature = None
          if (generation_succeeded and current_signature == config_signature
              and all(path.is_file() for path in plot_files)):
            plot_cache[config_name] = (monotonic(), config_signature, plot_files)
          elif (plot_cache.get(config_name) is not None
                and plot_cache[config_name][1] == config_signature):
            plot_cache.pop(config_name, None)

    background = Thread(target=generate_remaining, daemon=True)
    app.config['plot_background_threads'].append(background)
    background.start()

  def get_cached_plots(config_name: str, selected_title: Optional[str] = None,
                       force: bool = False,
                       refresh_expired: bool = False) -> Tuple[Path, ...]:
    config_path = config_files[config_name]
    config_stat = config_path.stat()
    config_signature = (config_stat.st_mtime_ns, config_stat.st_size)
    settings = get_plot_settings()
    cache_seconds = settings['cache_minutes'] * 60
    titles = _configured_plot_titles(config_path)
    if not titles:
      return ()
    if selected_title not in titles:
      selected_title = titles[0]
    plot_files = tuple(plot_directories[config_name] / f'plot-{index}.svg'
                       for index in range(1, len(titles) + 1))
    selected_file = plot_files[titles.index(selected_title)]
    generation_lock = plot_generation_locks[config_name]
    if force:
      with plot_cache_lock:
        plot_cache.pop(config_name, None)

    def cached_plots_if_current() -> Optional[Tuple[Path, ...]]:
      with plot_cache_lock:
        cached = plot_cache.get(config_name)
        if cached is None:
          return None
        cached_at, cached_signature, _ = cached
        if cached_signature != config_signature:
          return None
        expired = monotonic() - cached_at >= cache_seconds
        if expired and (settings['auto_regenerate'] or refresh_expired):
          return None
        files_ready = all(path.is_file() for path in plot_files)
        if selected_file.is_file() and (files_ready or config_name in plot_generation_active):
          return plot_files
        return None

    if not force:
      cached = cached_plots_if_current()
      if cached is not None:
        return cached

    with plot_cache_lock:
      if config_name in plot_generation_active:
        return plot_files

    generation_order = (selected_title,) + tuple(
      title for title in titles if title != selected_title)
    if any(path.is_file() for path in plot_files):
      start_background_generation(config_name, config_signature, generation_order, plot_files)
      return plot_files

    with generation_lock:
      if not force:
        cached = cached_plots_if_current()
        if cached is not None:
          return cached
      with plot_cache_lock:
        if config_name in plot_generation_active:
          return plot_files
      if any(path.is_file() for path in plot_files):
        start_background_generation(
          config_name, config_signature, generation_order, plot_files)
        return plot_files
      if generate_plot(config_name, config_signature, selected_title):
        with plot_cache_lock:
          plot_cache[config_name] = (monotonic(), config_signature, plot_files)
        remaining_titles = tuple(title for title in titles if title != selected_title)
      else:
        remaining_titles = ()
      if remaining_titles:
        start_background_generation(config_name, config_signature, remaining_titles, plot_files)
      return plot_files

  def invalidate_cached_plots(config_name: str) -> bool:
    with plot_cache_lock:
      had_cached_plots = plot_cache.pop(config_name, None) is not None
      persistent_plots = plot_directories[config_name].glob('plot-*.svg')
      return had_cached_plots or any(path.is_file() for path in persistent_plots)

  def cached_plots_seconds_remaining(config_name: str) -> int:
    cache_seconds = get_plot_settings()['cache_minutes'] * 60
    with plot_cache_lock:
      cached = plot_cache.get(config_name)
      if cached is None:
        return 0
      cached_at, _, _ = cached
      return max(0, math.ceil(cache_seconds - (monotonic() - cached_at)))

  def chart_title_for_selection(config_name: str, selected_chart: Optional[str]) -> Optional[str]:
    titles = _configured_plot_titles(config_files[config_name])
    if not titles:
      return None
    try:
      selected_index = int(selected_chart or '1') - 1
    except ValueError:
      selected_index = 0
    selected_index = max(0, min(selected_index, len(titles) - 1))
    return titles[selected_index]

  def get_store(config_name: Optional[str]) -> DoseStore:
    if not config_name:
      config_name = default_config
    path = config_files.get(config_name)
    if path is None:
      raise ValueError("Choose a configuration file from the configured list")
    return DoseStore(path, output_path, get_plot_settings())

  def get_backup_targets() -> Dict[str, Path]:
    paths = {path.resolve() for path in config_files.values()}
    for path in tuple(config_files.values()):
      if output_path is not None:
        paths.add(Path(output_path).expanduser().resolve())
        continue
      config_data = {}
      try:
        config_data = _read_yaml(path)
        dose_file = _configured_dose_file(path, config_data)
      except (OSError, ValueError):
        dose_file = None
      if dose_file is not None:
        paths.add(dose_file)
      elif not any(key in config_data for key in ('doses', 'dose')):
        paths.add(path.with_name(f'{path.stem}.doses.yaml').resolve())
    ordered_paths = sorted(paths, key=lambda path: _backup_file_label(path).lower())
    return {
      hashlib.sha256(str(path).encode('utf-8')).hexdigest(): path
      for path in ordered_paths
    }

  def render_backups_page(selected_config: str, selected_file: Optional[str] = None,
                          version: Optional[str] = None, compare: Optional[str] = None,
                          error: Optional[str] = None, restored: bool = False) -> str:
    targets = get_backup_targets()
    if not targets:
      content = '<h1>Backups</h1><p>No configuration or dose files are available.</p>'
      return _render_layout('backups', 'Backups', content, config_files, selected_config)
    if selected_file not in targets:
      if selected_file is not None and error is None:
        error = 'Choose a file from the displayed list'
      selected_file = next(iter(targets))
    path = targets[selected_file]
    backups = _list_backups(path)
    backup_by_name = {backup.name: (backup, timestamp) for backup, timestamp in backups}

    version_options = [('current', 'Current file')]
    version_options.extend(
      (backup.name, f'Backup from {timestamp.strftime("%Y-%m-%d %H:%M:%S %Z")}')
      for backup, timestamp in backups
    )
    if version not in {value for value, _ in version_options}:
      version = backups[0][0].name if backups else 'current'
    default_compare = ('current' if version != 'current' else
                       (backups[0][0].name if backups else 'current'))
    if compare not in {value for value, _ in version_options}:
      compare = default_compare

    def read_version(version_name: str) -> Optional[str]:
      selected_path = path if version_name == 'current' else backup_by_name[version_name][0]
      if not selected_path.is_file():
        return None
      return selected_path.read_text(encoding='utf-8')

    try:
      version_text = read_version(version)
      compare_text = read_version(compare)
    except (OSError, UnicodeError) as read_error:
      version_text = None
      compare_text = None
      error = f'Could not read the selected file version: {read_error}'

    if error:
      message = f'<p class="error" role="alert">{escape(error)}</p>'
    elif restored:
      message = '<p class="success" role="status">Backup restored. The previous current version was backed up.</p>'
    else:
      message = ''

    file_links = []
    for file_id, target in targets.items():
      target_backups = _list_backups(target)
      selected = ' aria-current="true"' if file_id == selected_file else ''
      query = urlencode({'config': selected_config, 'file': file_id})
      file_links.append(
        f'<li><a href="/backups?{escape(query, quote=True)}"{selected}>'
        f'{escape(_backup_file_label(target))} ({len(target_backups)} backups)</a></li>'
      )

    version_options_html = ''.join(
      f'<option value="{escape(value, quote=True)}"{" selected" if value == version else ""}>'
      f'{escape(label)}</option>'
      for value, label in version_options
    )
    compare_options_html = ''.join(
      f'<option value="{escape(value, quote=True)}"{" selected" if value == compare else ""}>'
      f'{escape(label)}</option>'
      for value, label in version_options
    )
    compare_label = dict(version_options)[compare]
    version_label = dict(version_options)[version]
    if version_text is None:
      displayed_text = '<p class="empty">The selected version is not available.</p>'
    else:
      displayed_text = f'<pre class="backup-content">{escape(version_text)}</pre>'
    if version_text is None or compare_text is None:
      diff_html = '<p class="empty">A diff is unavailable because a selected version is missing.</p>'
    else:
      diff_lines = list(difflib.unified_diff(
        compare_text.splitlines(), version_text.splitlines(),
        fromfile=compare_label, tofile=version_label, lineterm=''))
      if diff_lines:
        colored_lines = []
        for line in diff_lines:
          if line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
            css_class = 'diff-header'
          elif line.startswith('+'):
            css_class = 'diff-add'
          elif line.startswith('-'):
            css_class = 'diff-remove'
          else:
            css_class = ''
          class_attribute = f' class="{css_class}"' if css_class else ''
          colored_lines.append(f'<span{class_attribute}>{escape(line)}</span>')
        colored_diff = '\n'.join(colored_lines)
        diff_html = f'<pre class="backup-diff">{colored_diff}</pre>'
      else:
        diff_html = '<p class="empty">The selected versions are identical.</p>'

    restore_form = ''
    if version != 'current' and path.is_file():
      restore_form = f'''<form action="/backups/restore" method="post"
          onsubmit="return confirm('Restore this backup and back up the current file first?');">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="file" value="{escape(selected_file, quote=True)}">
        <input type="hidden" name="backup" value="{escape(version, quote=True)}">
        <button type="submit">Restore selected backup</button>
      </form>'''
    content = f'''<h1>Backups</h1>
  <p>Browse saved versions and compare any backup with the current file or another backup.</p>
  {message}
  <div class="backup-browser">
    <section><h2>Files</h2><ul class="backup-file-list">{"".join(file_links)}</ul></section>
    <section>
      <h2>{escape(_backup_file_label(path))}</h2>
      <form class="backup-versions" action="/backups" method="get">
        <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
        <input type="hidden" name="file" value="{escape(selected_file, quote=True)}">
        <label>View version<select name="version">{version_options_html}</select></label>
        <label>Compare with<select name="compare">{compare_options_html}</select></label>
        <button type="submit">Show versions</button>
      </form>
      <h3>Selected version: {escape(version_label)}</h3>
      {displayed_text}
      <h3>Diff against: {escape(compare_label)}</h3>
      {diff_html}
      {restore_form}
    </section>
  </div>'''
    return _render_layout('backups', 'Backups', content, config_files, selected_config)

  def choose_config(page: str):
    selected_config = request.query.get('config') or default_config
    try:
      store = get_store(selected_config)
    except ValueError as error:
      response.status = 400
      if page == 'doses':
        return _render_page(default_store, error=str(error), config_files=config_files,
                            selected_config=default_config, default_config=default_config)
      if page == 'configuration':
        return _render_configuration_page(_read_yaml(config_files[default_config]), config_files,
                                          default_config, error=str(error))
      page_title = {'home': 'Overview', 'options': 'Options'}.get(page, 'Configuration')
      content = f'<h1>{page_title}</h1><p class="error">{escape(str(error))}</p>'
      return _render_layout(page, page_title, content, config_files, default_config)
    return selected_config, store

  def render_options_page(selected_config: str, settings: Dict[str, Any],
                          error: Optional[str] = None, saved: bool = False,
                          cache_minutes: Optional[str] = None,
                          auto_regenerate: Optional[bool] = None,
                          chart_size: Optional[str] = None,
                          backup_values: Optional[Dict[str, str]] = None,
                          server_host: Optional[str] = None,
                          server_port: Optional[str] = None,
                          allowed_networks: Optional[str] = None,
                          selected_tab: Optional[str] = None) -> str:
    if cache_minutes is None:
      cache_minutes = str(settings['cache_minutes'])
    if auto_regenerate is None:
      auto_regenerate = settings['auto_regenerate']
    if chart_size is None:
      chart_size = str(settings['chart_size'])
    if backup_values is None:
      backup_values = {name: str(settings[name]) for name, _, _ in BACKUP_RETENTION_FIELDS}
    if server_host is None:
      server_host = settings['server_host']
    if server_port is None:
      server_port = str(settings['server_port'])
    if allowed_networks is None:
      allowed_networks = '\n'.join(settings['server_allowed_networks'])
    tab_names = ('Caching', 'Backups', 'Web Server')
    if selected_tab not in tab_names:
      selected_tab = tab_names[0]
    message = ''
    if error:
      message = f'<p class="error" role="alert">{escape(error)}</p>'
    elif saved:
      message = '<p class="success" role="status">Options saved.</p>'
    checked = ' checked' if auto_regenerate else ''
    chart_size_options = ''.join(
      f'<option value="{size}"{" selected" if str(size) == chart_size else ""}>{size}%</option>'
      for size in CHART_SIZE_OPTIONS
    )
    tabs = []
    for index, name in enumerate(tab_names):
      selected = name == selected_tab
      selected_attr = 'true' if selected else 'false'
      tabs.append(
        f'<button type="button" id="options-tab-{index}" role="tab" '
        f'aria-selected="{selected_attr}" aria-controls="options-panel-{index}" '
        f'tabindex="{"0" if selected else "-1"}">{escape(name)}</button>'
      )
    backup_fields = ''.join(
      f'<label>{label}<input type="number" name="{name}" min="{minimum}" '
      f'max="{BACKUP_RETENTION_MAX}" step="1" value="{escape(backup_values[name], quote=True)}" required></label>'
      for name, label, minimum in BACKUP_RETENTION_FIELDS
    )
    content = f'''<h1>Options</h1>
  {message}
  <form class="options-form" action="/options" method="post">
    <input type="hidden" name="config" value="{escape(selected_config, quote=True)}">
    <input type="hidden" name="options_tab" value="{escape(selected_tab, quote=True)}">
    <div class="configuration-tabs" role="tablist" aria-label="Options sections">{''.join(tabs)}</div>
    <section id="options-panel-0" role="tabpanel" aria-labelledby="options-tab-0"{'' if selected_tab == 'Caching' else ' hidden'}>
      <div class="options-panel">
        <h2>Caching</h2>
        <div class="options-fields">
          <label>Cached picture lifetime (minutes)
            <input type="number" name="cache_minutes" min="1" max="{PLOT_CACHE_MINUTES_MAX}"
                   step="1" value="{escape(cache_minutes, quote=True)}" required>
          </label>
          <label>Selected chart width<select name="chart_size">{chart_size_options}</select></label>
          <label class="checkbox-label">
            <input type="checkbox" name="auto_regenerate" value="on"{checked}>
            Automatically regenerate and reload pictures when they expire
          </label>
        </div>
        <p class="options-description">With automatic regeneration off, expired pictures stay available until you select a chart or regenerate them manually.</p>
      </div>
    </section>
    <section id="options-panel-1" role="tabpanel" aria-labelledby="options-tab-1"{'' if selected_tab == 'Backups' else ' hidden'}>
      <div class="options-panel">
        <h2>Backups</h2>
        <div class="options-fields">{backup_fields}</div>
        <p class="options-description">Keep at least one recent backup; set a daily, weekly, or monthly period to 0 to disable that archive tier.</p>
      </div>
    </section>
    <section id="options-panel-2" role="tabpanel" aria-labelledby="options-tab-2"{'' if selected_tab == 'Web Server' else ' hidden'}>
      <div class="options-panel">
        <h2>Web Server</h2>
        <div class="options-fields">
          <label>Bind address<input name="server_host" value="{escape(server_host, quote=True)}" required></label>
          <label>Port<input type="number" name="server_port" min="1" max="65535" step="1" value="{escape(server_port, quote=True)}" required></label>
          <label>Allowed IP addresses/networks (one per line)
            <textarea name="allowed_networks" rows="4" spellcheck="false">{escape(allowed_networks)}</textarea>
          </label>
        </div>
        <p class="options-description">Each line may be an IPv4/IPv6 address or CIDR network, such as <code>10.1.5.0/24</code>. Leave the list blank to accept connections from any address. Restrictions use the peer IP address seen by the app; requests through a reverse proxy appear to come from that proxy. Allowlist changes take effect immediately; bind address and port changes apply the next time the app starts. Command-line <code>--host</code> and <code>--port</code> values override the saved values. Binding beyond localhost exposes the editor to other machines on the network.</p>
      </div>
    </section>
    <div class="form-actions"><button type="submit">Save options</button></div>
  </form>
  <script>
    const optionTabs = Array.from(document.querySelectorAll('#options-tab-0, #options-tab-1, #options-tab-2'));
    const optionPanels = optionTabs.map((tab) => document.getElementById(tab.getAttribute('aria-controls')));
    const selectedOptionTab = document.querySelector('input[name="options_tab"]');
    function activateOptionTab(index, moveFocus = false) {{
      optionTabs.forEach((tab, tabIndex) => {{
        const selected = tabIndex === index;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
        optionPanels[tabIndex].hidden = !selected;
      }});
      selectedOptionTab.value = optionTabs[index].textContent;
      if (moveFocus) optionTabs[index].focus();
    }}
    optionTabs.forEach((tab, index) => {{
      tab.addEventListener('click', () => activateOptionTab(index));
      tab.addEventListener('keydown', (event) => {{
        let nextIndex;
        if (event.key === 'ArrowRight') nextIndex = (index + 1) % optionTabs.length;
        else if (event.key === 'ArrowLeft') nextIndex = (index + optionTabs.length - 1) % optionTabs.length;
        else if (event.key === 'Home') nextIndex = 0;
        else if (event.key === 'End') nextIndex = optionTabs.length - 1;
        else return;
        event.preventDefault();
        activateOptionTab(nextIndex, true);
      }});
    }});
    document.querySelector('.options-form').addEventListener('invalid', (event) => {{
      const panelIndex = optionPanels.indexOf(event.target.closest('[role="tabpanel"]'));
      if (panelIndex >= 0) activateOptionTab(panelIndex);
    }}, true);
  </script>'''
    return _render_layout('options', 'Options', content, config_files, selected_config)

  @app.get('/options')
  def options():
    chosen = choose_config('options')
    if not isinstance(chosen, tuple):
      return chosen
    selected_config, _ = chosen
    return render_options_page(selected_config, get_plot_settings(),
                               saved=request.query.get('saved') == '1',
                               selected_tab=request.query.get('tab'))

  @app.post('/options')
  def save_options():
    selected_config = request.forms.get('config') or default_config
    if selected_config not in config_files:
      response.status = 400
      return render_options_page(default_config, get_plot_settings(),
                                 error='Choose a configuration file from the configured list')
    cache_minutes = request.forms.get('cache_minutes', '').strip()
    auto_regenerate = request.forms.get('auto_regenerate') == 'on'
    current_settings = get_plot_settings()
    chart_size = request.forms.get('chart_size', str(current_settings['chart_size'])).strip()
    server_host = request.forms.get('server_host', current_settings['server_host']).strip()
    server_port = request.forms.get('server_port', str(current_settings['server_port'])).strip()
    allowed_networks_text = request.forms.get('allowed_networks', '')
    selected_tab = request.forms.get('options_tab')
    backup_values = {
      name: request.forms.get(name, str(current_settings[name])).strip()
      for name, _, _ in BACKUP_RETENTION_FIELDS
    }
    try:
      if not re.fullmatch(r'[1-9]\d*', cache_minutes):
        raise ValueError('Cache lifetime must be a positive whole number of minutes')
      minutes_value = int(cache_minutes)
      if minutes_value > PLOT_CACHE_MINUTES_MAX:
        raise ValueError(f'Cache lifetime must not exceed {PLOT_CACHE_MINUTES_MAX} minutes')
      if chart_size not in {str(size) for size in CHART_SIZE_OPTIONS}:
        raise ValueError('Chart width must be one of: 50%, 75%, 100%, 125%, 150%, or 200%')
      if not server_host or any(character.isspace() for character in server_host):
        raise ValueError('Web server host must be a non-empty hostname or IP address')
      if not re.fullmatch(r'\d+', server_port):
        raise ValueError('Web server port must be a whole number between 1 and 65535')
      port_value = int(server_port)
      if not 1 <= port_value <= 65535:
        raise ValueError('Web server port must be between 1 and 65535')
      allowed_networks = _normalise_allowed_networks(allowed_networks_text)
      backup_settings = {}
      for name, label, minimum in BACKUP_RETENTION_FIELDS:
        value = backup_values[name]
        if not re.fullmatch(r'\d+', value):
          raise ValueError(f'{label} must be a whole number between {minimum} and {BACKUP_RETENTION_MAX}')
        number = int(value)
        if not minimum <= number <= BACKUP_RETENTION_MAX:
          raise ValueError(f'{label} must be between {minimum} and {BACKUP_RETENTION_MAX}')
        backup_settings[name] = number
      settings = {
        'cache_minutes': minutes_value,
        'auto_regenerate': auto_regenerate,
        'chart_size': int(chart_size),
        **backup_settings,
        'server_host': server_host,
        'server_port': port_value,
        'server_allowed_networks': allowed_networks,
      }
      save_plot_settings(settings)
    except ValueError as error:
      response.status = 400
      return render_options_page(selected_config, get_plot_settings(), error=str(error),
                                 cache_minutes=cache_minutes,
                                 auto_regenerate=auto_regenerate,
                                 chart_size=chart_size,
                                 backup_values=backup_values,
                                 server_host=server_host,
                                 server_port=server_port,
                                 allowed_networks=allowed_networks_text,
                                 selected_tab=selected_tab)
    except OSError as error:
      response.status = 500
      return render_options_page(selected_config, get_plot_settings(),
                                 error=f'Could not save options: {error}',
                                 cache_minutes=cache_minutes,
                                 auto_regenerate=auto_regenerate,
                                 chart_size=chart_size,
                                 backup_values=backup_values,
                                 server_host=server_host,
                                 server_port=server_port,
                                 allowed_networks=allowed_networks_text,
                                 selected_tab=selected_tab)
    redirect_tab = (selected_tab if selected_tab in ('Caching', 'Backups', 'Web Server')
                    else 'Caching')
    redirect_query = urlencode({"config": selected_config, "saved": "1", "tab": redirect_tab})
    return redirect(f'/options?{redirect_query}', code=303)

  @app.get('/backups')
  def backups():
    selected_config = request.query.get('config') or default_config
    if selected_config not in config_files:
      response.status = 400
      return render_backups_page(default_config,
                                 error='Choose a configuration file from the configured list')
    try:
      return render_backups_page(
        selected_config,
        request.query.get('file'),
        request.query.get('version'),
        request.query.get('compare'),
        restored=request.query.get('restored') == '1',
      )
    except OSError as error:
      response.status = 500
      return render_backups_page(selected_config, error=f'Could not read backups: {error}')

  @app.post('/backups/restore')
  def restore_backup():
    selected_config = request.forms.get('config') or default_config
    if selected_config not in config_files:
      selected_config = default_config
      response.status = 400
      return render_backups_page(selected_config,
                                 error='Choose a configuration file from the configured list')
    file_id = request.forms.get('file', '')
    backup_name = request.forms.get('backup', '')
    targets = get_backup_targets()
    path = targets.get(file_id)
    if path is None:
      response.status = 400
      return render_backups_page(selected_config, file_id,
                                 error='Choose a file and backup from the list')
    backup_path = next((candidate for candidate, _ in _list_backups(path)
                        if candidate.name == backup_name), None)
    if backup_path is None:
      response.status = 400
      return render_backups_page(selected_config, file_id,
                                 error='Choose a file and backup from the list')
    try:
      created_backup = _restore_backup(path, backup_path, get_plot_settings())
    except ValueError as error:
      response.status = 400
      return render_backups_page(selected_config, file_id, backup_name, error=str(error))
    except OSError as error:
      response.status = 500
      return render_backups_page(selected_config, file_id, backup_name,
                                 error=f'Could not restore backup: {error}')

    for config_name in config_files:
      try:
        store = get_store(config_name)
      except (OSError, ValueError):
        if config_files[config_name].resolve() == path:
          invalidate_cached_plots(config_name)
        continue
      if store.config_path == path or store.output_path == path:
        invalidate_cached_plots(config_name)
    redirect_query = urlencode({
      'config': selected_config,
      'file': file_id,
      'version': 'current',
      'compare': created_backup.name,
      'restored': '1',
    })
    return redirect(f'/backups?{redirect_query}', code=303)

  @app.get('/')
  def index():
    chosen = choose_config('home')
    if not isinstance(chosen, tuple):
      return chosen
    selected_config, _ = chosen
    content = f'<h1>Hormone levels</h1><p>Charts generated from <strong>{escape(selected_config)}</strong>.</p>'
    selected_chart = None
    selected_title = None
    try:
      settings = get_plot_settings()
      titles = _configured_plot_titles(config_files[selected_config])
      graph_query = request.query.get('graph')
      if graph_query in titles:
        selected_index = titles.index(graph_query)
      else:
        try:
          selected_index = int(request.query.get('chart', '1')) - 1
        except ValueError:
          selected_index = 0
      selected_index = max(0, min(selected_index, len(titles) - 1)) if titles else 0
      selected_title = titles[selected_index] if titles else None
      plot_files = get_cached_plots(
        selected_config,
        selected_title,
        force=request.query.get('regenerate') == '1',
        refresh_expired=request.query.get('select') == '1',
      )
      if plot_files:
        config_id = config_ids[selected_config]
        selected_chart = selected_index + 1
        with plot_cache_lock:
          refreshing = selected_config in plot_generation_active
        remaining_total_seconds = cached_plots_seconds_remaining(selected_config)
        remaining_minutes, remaining_seconds = divmod(remaining_total_seconds, 60)
        countdown = f'{remaining_minutes:02d}:{remaining_seconds:02d}'
        stale_fallback_index = next(
          (index for index, plot_file in enumerate(plot_files) if plot_file.is_file()), None)
        selected_has_image = (plot_files[selected_index].is_file()
                              or stale_fallback_index is not None)
        selected_pending = '' if selected_has_image else ' data-pending="true"'
        selected_alt = selected_title or 'Graph'
        if (not plot_files[selected_index].is_file() and stale_fallback_index is not None):
          selected_alt = (f'Stale chart from {titles[stale_fallback_index]} while '
                          f'{selected_title} is being generated')
        thumbnail_tags = []
        image_urls = []
        for index, plot_file in enumerate(plot_files, start=1):
          image_source = plot_file
          if not image_source.is_file() and stale_fallback_index is not None:
            image_source = plot_files[stale_fallback_index]
          modified = image_source.stat().st_mtime_ns if image_source.is_file() else 0
          image_url = f'/plots/{config_id}/{image_source.name}?v={modified}'
          image_urls.append(image_url)
          title = titles[index - 1]
          chart_query = urlencode({'config': selected_config, 'chart': index,
                                   'select': '1', 'graph': title})
          current = ' aria-current="true"' if index - 1 == selected_index else ''
          pending = '' if image_source.is_file() else ' data-pending="true"'
          thumbnail_tags.append(
            f'<a class="chart-thumbnail" href="/?{escape(chart_query, quote=True)}"{current}>'
            f'<img src="{escape(image_url, quote=True)}" alt="Select graph: {escape(title, quote=True)}" '
            f'title="{escape(title, quote=True)}"{pending}></a>'
          )
        content += (
          f'<div class="chart-gallery" data-refreshing="{str(refreshing).lower()}">'
          f'<div class="chart-thumbnails" aria-label="Chart thumbnails">{"".join(thumbnail_tags)}</div>'
          '<figure><div class="selected-chart-container" '
          f'style="width: {settings["chart_size"]}%">'
          f'<img class="selected-chart" src="{escape(image_urls[selected_index], quote=True)}" '
          f'alt="{escape(selected_alt, quote=True)}"'
          f'{selected_pending}>'
          '<div class="plot-controls">'
          f'<p>Cached pictures expire in <span id="plot-cache-countdown" '
          f'data-seconds="{remaining_total_seconds}">{countdown}</span></p>'
          '<form action="/" method="get">'
          f'<input type="hidden" name="config" value="{escape(selected_config, quote=True)}">'
          f'<input type="hidden" name="chart" value="{selected_chart}">'
          f'<input type="hidden" name="graph" value="{escape(selected_title or "", quote=True)}">'
          '<button class="refresh-button" type="submit" name="regenerate" value="1" '
          'aria-label="Regenerate pictures" title="Regenerate pictures">'
          '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24">'
          '<path d="M17.65 6.35A7.95 7.95 0 0 0 12 4a8 8 0 1 0 7.93 9h-2.02A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>'
          '</svg></button></form>'
          '</div></div></figure>'
          '<script>const reloadWhenExpired = '
          f'{str(settings["auto_regenerate"]).lower()};'
          '''
            const chartGallery = document.querySelector('.chart-gallery');
            const chartsRefreshing = chartGallery?.dataset.refreshing === 'true';
            if (chartsRefreshing) window.setTimeout(() => window.location.reload(), 2000);
            document.querySelectorAll('.chart-thumbnail img[data-pending="true"], .selected-chart[data-pending="true"]').forEach((image) => {
              let retries = 0;
              const retryImage = () => {
                if (!image.hasAttribute('data-pending') || retries >= 180) return;
                retries += 1;
                window.setTimeout(() => {
                  if (!image.hasAttribute('data-pending')) return;
                  const retryUrl = new URL(image.src);
                  retryUrl.searchParams.set('v', Date.now());
                  image.src = retryUrl.toString();
                }, 1000);
              };
              image.addEventListener('error', retryImage);
              image.addEventListener('load', () => image.removeAttribute('data-pending'));
              if (image.complete && image.naturalWidth === 0) retryImage();
            });
            const cacheCountdown = document.getElementById('plot-cache-countdown');
            if (cacheCountdown) {
              let seconds = Number(cacheCountdown.dataset.seconds);
              const formatCountdown = (value) => {
                const minutes = Math.floor(value / 60);
                const remaining = value % 60;
                return String(minutes).padStart(2, '0') + ':' + String(remaining).padStart(2, '0');
              };
              const countdownTimer = window.setInterval(() => {
                seconds = Math.max(0, seconds - 1);
                cacheCountdown.textContent = formatCountdown(seconds);
                if (seconds === 0) {
                  window.clearInterval(countdownTimer);
                  if (reloadWhenExpired && !chartsRefreshing) window.location.reload();
                }
              }, 1000);
            }
          </script>'''
          '</div>'
        )
      else:
        content += '<p>No charts are enabled in this configuration.</p>'
    except Exception as error:
      content += f'<p class="error" role="alert">Could not generate charts: {escape(str(error))}</p>'
    chart_selection = str(selected_chart) if selected_chart is not None else None
    return _render_layout('home', 'Hormone levels', content, config_files, selected_config,
                          chart_selection)

  @app.get('/plots/<config_id>/<filename>')
  def serve_plot(config_id: str, filename: str):
    allowed_ids = set(config_ids.values())
    if config_id not in allowed_ids:
      response.status = 404
      return 'Chart not found'
    return static_file(filename, root=str(plot_root / config_id))

  @app.get('/configuration')
  def configuration():
    chosen = choose_config('configuration')
    if not isinstance(chosen, tuple):
      return chosen
    selected_config, _ = chosen
    try:
      config_data = _read_yaml(config_files[selected_config])
      return _render_configuration_page(config_data, config_files, selected_config,
                                         saved=request.query.get('saved') == '1',
                                         selected_section=request.query.get('section'))
    except (OSError, ValueError, yaml.YAMLError) as error:
      response.status = 500
      content = f'<h1>Configuration</h1><p class="error" role="alert">{escape(str(error))}</p>'
      return _render_layout('configuration', 'Configuration', content, config_files, selected_config)

  def render_configuration_file_error(selected_config: str, error: Exception) -> str:
    config_path = config_files.get(selected_config, config_files[default_config])
    try:
      config_data = _read_yaml(config_path)
    except (OSError, ValueError):
      config_data = {}
    return _render_configuration_page(config_data, config_files, config_path.name,
                                      error=str(error))

  @app.post('/configuration/create')
  def create_configuration():
    filename = request.forms.get('filename', '').strip()
    selected_config = request.forms.get('config') or default_config
    try:
      if (not filename or Path(filename).name != filename or '/' in filename
          or '\\' in filename or filename.startswith('.')
          or Path(filename).suffix.lower() not in ('.yaml', '.yml')):
        raise ValueError('Enter a YAML filename in the configurations directory')
      available_names = _available_drug_names()
      if not available_names:
        raise ValueError('No available drugs are defined')
      drug_name = available_names[0]
      drug_key = re.sub(r'[^a-z0-9]+', '_', drug_name.lower()).strip('_') or 'drug'
      new_config = {
        'drugs': {drug_key: {'name': drug_name, 'factor': 1}},
        'model': {
          'start_date': date.today().isoformat(),
          'timedelta': {'unit': 'hours', 'value': 1},
          'days_into_future': 90,
          'corrected_std_dev': False,
          'events': [],
        },
        'doses': {
          drug_key: [{'date': date.today().isoformat(), 'time': '00:00', 'dose': 0}],
        },
        'graph': {'plots': [{'title': 'Full View', 'past_days': 30, 'future_days': 14}]},
      }
      target_path = config_directory / filename
      _write_new_yaml(target_path, new_config)
      config_files[filename] = target_path.resolve()
      config_ids[filename] = hashlib.sha256(filename.encode('utf-8')).hexdigest()[:16]
      plot_directories[filename] = plot_root / config_ids[filename]
      plot_generation_locks.setdefault(filename, Lock())
    except (OSError, ValueError) as error:
      response.status = 400 if isinstance(error, ValueError) else 500
      return render_configuration_file_error(selected_config, error)
    return redirect(f'/configuration?{urlencode({"config": filename, "created": "1"})}', code=303)

  @app.post('/configuration/archive')
  def archive_configuration():
    nonlocal default_config, default_store
    selected_config = request.forms.get('config') or default_config
    config_path = config_files.get(selected_config)
    dose_path = None
    dose_archive_path = None
    try:
      if config_path is None:
        raise ValueError('Choose a configuration file from the configured list')
      if len(config_files) <= 1:
        raise ValueError('At least one active configuration must remain')
      config_data = _read_yaml(config_path)
      dose_path = _dose_storage_path(config_path, config_data)
      archive_directory = config_directory / 'archive'
      if archive_directory.is_symlink():
        raise ValueError('The archive path must be a directory, not a symbolic link')
      archive_directory.mkdir(exist_ok=True)
      archived_path = archive_directory / config_path.name
      if archived_path.exists() or archived_path.is_symlink():
        raise ValueError(f'An archived file named {config_path.name} already exists')
      if dose_path is not None and dose_path.exists():
        if not dose_path.is_file():
          raise ValueError('The configured dose file must be a regular file')
        dose_archive_path = archive_directory / dose_path.name
        if dose_archive_path.is_symlink():
          raise ValueError(f'An archived dose file named {dose_path.name} already exists')
        if dose_archive_path == archived_path:
          raise ValueError('The dose file cannot have the same name as its configuration')
        if dose_archive_path != dose_path and dose_archive_path.exists():
          raise ValueError(f'An archived dose file named {dose_path.name} already exists')
        if dose_archive_path == dose_path:
          dose_archive_path = None

      moved_dose = False
      try:
        if dose_archive_path is not None:
          dose_path.replace(dose_archive_path)
          moved_dose = True
        config_path.replace(archived_path)
      except BaseException:
        if moved_dose:
          dose_archive_path.replace(dose_path)
        raise
    except OSError as error:
      response.status = 500
      return render_configuration_file_error(selected_config, error)
    except ValueError as error:
      response.status = 400
      return render_configuration_file_error(selected_config, error)

    config_files.pop(selected_config)
    config_ids.pop(selected_config, None)
    plot_directories.pop(selected_config, None)
    plot_generation_locks.pop(selected_config, None)
    with plot_cache_lock:
      plot_cache.pop(selected_config, None)
    if selected_config == default_config:
      default_config = sorted(config_files, key=str.lower)[0]
      default_store = DoseStore(config_files[default_config], output_path, get_plot_settings())
    return redirect(f'/configuration?{urlencode({"config": default_config, "archived": "1", "files_tab": "archive"})}',
                    code=303)

  @app.post('/configuration/restore')
  def restore_configuration():
    filename = request.forms.get('filename', '').strip()
    selected_config = request.forms.get('config') or default_config
    try:
      if (not filename or filename in ('.', '..') or Path(filename).name != filename
          or '/' in filename or '\\' in filename or filename.startswith('.')
          or Path(filename).suffix.lower() not in ('.yaml', '.yml')):
        raise ValueError('Choose an archived YAML configuration')
      archive_directory = config_directory / 'archive'
      if archive_directory.is_symlink() or not archive_directory.is_dir():
        raise ValueError('The archive directory is not available')
      archived_path = archive_directory / filename
      target_path = config_directory / filename
      if archived_path.is_symlink() or not archived_path.is_file():
        raise ValueError('Choose a configuration file from the archive')
      if target_path.exists() or target_path.is_symlink():
        raise ValueError(f'An active configuration named {filename} already exists')
      archived_data = _read_yaml(archived_path)
      if (not isinstance(archived_data, dict) or not isinstance(archived_data.get('drugs'), dict)
          or not archived_data['drugs']):
        raise ValueError('The archived file is not a valid configuration')
      dose_target_path = _dose_restore_path(target_path, archived_data)
      dose_archive_path = (archive_directory / dose_target_path.name
                           if dose_target_path is not None else None)
      restore_dose = False
      if dose_archive_path is not None and (dose_archive_path.exists() or dose_archive_path.is_symlink()):
        if dose_archive_path.is_symlink() or not dose_archive_path.is_file():
          raise ValueError('The archived dose file is not a regular file')
        if dose_archive_path != dose_target_path:
          if dose_target_path.exists() or dose_target_path.is_symlink():
            raise ValueError(f'A dose file named {dose_target_path.name} already exists at its original path')
          restore_dose = True

      moved_dose = False
      try:
        if restore_dose:
          dose_archive_path.replace(dose_target_path)
          moved_dose = True
        archived_path.replace(target_path)
      except BaseException:
        if moved_dose:
          dose_target_path.replace(dose_archive_path)
        raise
    except OSError as error:
      response.status = 500
      return render_configuration_file_error(selected_config, error)
    except ValueError as error:
      response.status = 400
      return render_configuration_file_error(selected_config, error)

    config_files[filename] = target_path.resolve()
    config_ids[filename] = hashlib.sha256(filename.encode('utf-8')).hexdigest()[:16]
    plot_directories[filename] = plot_root / config_ids[filename]
    plot_generation_locks[filename] = Lock()
    with plot_cache_lock:
      plot_cache.pop(filename, None)
    return redirect(f'/configuration?{urlencode({"config": filename, "restored": "1", "files_tab": "archive"})}',
                    code=303)

  def render_dose_storage_error(config_path: Path, selected_config: str,
                                error: Exception) -> str:
    try:
      config_data = _read_yaml(config_path)
    except (OSError, ValueError):
      config_data = {}
    return _render_configuration_page(config_data, config_files, selected_config,
                                      error=str(error), selected_section=_dose_section_key(config_data))

  @app.post('/configuration/doses/separate')
  def separate_doses():
    selected_config = request.forms.get('config') or default_config
    config_path = config_files.get(selected_config)
    if config_path is None:
      response.status = 400
      return _render_configuration_page({}, config_files, default_config,
                                        error='Choose a configuration file from the configured list',
                                        selected_section='doses')
    target_path = None
    try:
      config_data = _read_yaml(config_path)
      section = _dose_section_key(config_data)
      dose_section = config_data.get(section) or {}
      if not isinstance(dose_section, dict):
        raise ValueError('The doses section must be a YAML mapping')
      if _dose_storage_path(config_path, config_data) is not None:
        raise ValueError('Doses already use a separate file')
      inline_doses = {drug: deepcopy(records) for drug, records in dose_section.items()
                      if drug != 'file'}
      _parse_configuration_section('doses', yaml.safe_dump(inline_doses, sort_keys=False))
      target_path = _sibling_dose_path(config_path, request.forms.get('dose_file_name', ''))
      _write_new_yaml(target_path, inline_doses)
      file_reference = Path(os.path.relpath(target_path.resolve(), PROJECT_ROOT)).as_posix()
      config_data[section] = {'file': file_reference}
      try:
        _write_yaml_with_backup(config_path, config_data, get_plot_settings())
      except BaseException:
        target_path.unlink(missing_ok=True)
        raise
    except (ValueError, OSError) as error:
      response.status = 400 if isinstance(error, ValueError) else 500
      return render_dose_storage_error(config_path, selected_config, error)

    redirect_query = urlencode({'config': selected_config, 'saved': '1', 'section': section})
    return redirect(f'/configuration?{redirect_query}', code=303)

  @app.post('/configuration/doses/integrate')
  def integrate_doses():
    selected_config = request.forms.get('config') or default_config
    config_path = config_files.get(selected_config)
    if config_path is None:
      response.status = 400
      return _render_configuration_page({}, config_files, default_config,
                                        error='Choose a configuration file from the configured list',
                                        selected_section='doses')
    try:
      config_data = _read_yaml(config_path)
      section = _dose_section_key(config_data)
      dose_section = config_data.get(section) or {}
      if not isinstance(dose_section, dict):
        raise ValueError('The doses section must be a YAML mapping')
      source_path = _dose_storage_path(config_path, config_data)
      if source_path is None:
        raise ValueError('Doses are already stored in the configuration file')
      integrated_doses = deepcopy(_unwrap_doses(_read_yaml(source_path)))
      _parse_configuration_section('doses', yaml.safe_dump(integrated_doses, sort_keys=False))
      for drug, records in dose_section.items():
        if drug == 'file':
          continue
        if not isinstance(records, list):
          raise ValueError(f'Doses for {drug} must be a YAML list')
        integrated_doses.setdefault(drug, [])
        if not isinstance(integrated_doses[drug], list):
          raise ValueError(f'Doses for {drug} must be a YAML list')
        integrated_doses[drug].extend(deepcopy(records))
      _parse_configuration_section('doses', yaml.safe_dump(integrated_doses, sort_keys=False))
      config_data[section] = integrated_doses
      _write_yaml_with_backup(config_path, config_data, get_plot_settings())
    except (ValueError, OSError) as error:
      response.status = 400 if isinstance(error, ValueError) else 500
      return render_dose_storage_error(config_path, selected_config, error)

    redirect_query = urlencode({'config': selected_config, 'saved': '1', 'section': section})
    return redirect(f'/configuration?{redirect_query}', code=303)

  @app.post('/configuration/save')
  def save_configuration_section():
    selected_config = request.forms.get('config') or default_config
    config_path = config_files.get(selected_config)
    if config_path is None:
      response.status = 400
      return _render_configuration_page({}, config_files, default_config,
                                        error='Choose a configuration file from the configured list')

    section = request.forms.get('section', '')
    section_yaml = request.forms.get('section_yaml', '')
    try:
      config_data = _read_yaml(config_path)
      allowed_sections = {str(key) for key in config_data}
      allowed_sections.update(aliases[0] for aliases, _, _ in CONFIGURATION_SECTION_GROUPS)
      if section not in allowed_sections:
        raise ValueError('Choose a configuration section from the displayed list')
      if SECTION_ALIASES.get(section) == 'drugs':
        updated_section = _parse_drug_form(request.forms)
      elif SECTION_ALIASES.get(section) == 'model':
        updated_section = _parse_model_form(request.forms)
      elif SECTION_ALIASES.get(section) == 'graph':
        updated_section = _parse_graph_form(request.forms)
      elif SECTION_ALIASES.get(section) == 'doses':
        raise ValueError('Use the dose storage controls to move doses between files')
      else:
        updated_section = _parse_configuration_section(section, section_yaml)
      if updated_section is None:
        config_data.pop(section, None)
      else:
        config_data[section] = updated_section
      _write_yaml_with_backup(config_path, config_data, get_plot_settings())
    except (ValueError, OSError) as error:
      response.status = 400 if isinstance(error, ValueError) else 500
      try:
        config_data = _read_yaml(config_path)
      except (OSError, ValueError):
        config_data = {}
      return _render_configuration_page(config_data, config_files, selected_config,
                                        error=str(error), section_override=(section, section_yaml),
                                        selected_section=section,
                                        drug_rows_override=_drug_form_rows(request.forms)
                                        if SECTION_ALIASES.get(section) == 'drugs' else None,
                                        model_values_override=_model_form_values(form=request.forms)
                                        if SECTION_ALIASES.get(section) == 'model' else None,
                                        graph_values_override=_graph_form_values(form=request.forms)
                                        if SECTION_ALIASES.get(section) == 'graph' else None)

    redirect_query = urlencode({'config': selected_config, 'saved': '1', 'section': section})
    return redirect(f'/configuration?{redirect_query}', code=303)

  @app.get('/doses')
  def doses():
    chosen = choose_config('doses')
    if not isinstance(chosen, tuple):
      return chosen
    selected_config, store = chosen
    edit_drug = request.query.get('edit_drug')
    edit_index = request.query.get('edit_index')
    edit = None
    if edit_drug is not None or edit_index is not None:
      try:
        if edit_drug is None or edit_index is None:
          raise ValueError("That dose entry no longer exists")
        index_value = int(edit_index)
        store.get_dose(edit_drug, index_value)
        edit = (edit_drug, index_value)
      except (ValueError, TypeError):
        response.status = 404
        return _render_page(store, error="That dose entry no longer exists", config_files=config_files,
                            selected_config=selected_config, default_config=default_config)
    return _render_page(store, edit=edit, saved=request.query.get('saved') == '1',
                        config_files=config_files, selected_config=selected_config,
                        default_config=default_config,
                        selected_chart=request.query.get('chart'))

  @app.post('/save')
  def save():
    selected_config = request.forms.get('config') or default_config
    try:
      store = get_store(selected_config)
    except ValueError as error:
      response.status = 400
      return _render_page(default_store, error=str(error), config_files=config_files,
                          selected_config=default_config, default_config=default_config,
                          selected_chart=request.forms.get('chart'))
    mode = request.forms.get('mode', 'add')
    original_drug = request.forms.get('original_drug')
    original_index_value = request.forms.get('original_index')
    try:
      original_index = int(original_index_value) if original_index_value is not None else None
      repeat_form_present = request.forms.get('repeat_present') == '1'
      repeat = None
      if request.forms.get('repeat_enabled') is not None:
        repeat = _normalise_repeat({
          'unit': request.forms.get('repeat_unit', ''),
          'value': request.forms.get('repeat_value', ''),
          'count': request.forms.get('repeat_count', ''),
        })
      store.save_dose(
        mode,
        request.forms.get('drug', ''),
        request.forms.get('date', ''),
        request.forms.get('time', ''),
        request.forms.get('dose', ''),
        original_drug,
        original_index,
        repeat,
        repeat_form_present,
      )
    except ValueError as error:
      response.status = 400
      edit = None
      if mode == 'edit' and original_drug is not None and original_index is not None:
        try:
          store.get_dose(original_drug, original_index)
          edit = (original_drug, original_index)
        except ValueError:
          pass
      values = {
        'drug': request.forms.get('drug', ''),
        'date': request.forms.get('date', ''),
        'time': request.forms.get('time', ''),
        'dose': request.forms.get('dose', ''),
        'repeat_enabled': request.forms.get('repeat_enabled', ''),
        'repeat_unit': request.forms.get('repeat_unit', ''),
        'repeat_value': request.forms.get('repeat_value', ''),
        'repeat_count': request.forms.get('repeat_count', ''),
      }
      return _render_page(store, edit=edit, error=str(error), form_values=values,
                          config_files=config_files, selected_config=selected_config,
                          default_config=default_config,
                          selected_chart=request.forms.get('chart'))
    if invalidate_cached_plots(selected_config):
      try:
        get_cached_plots(selected_config,
                         chart_title_for_selection(selected_config, request.forms.get('chart')))
      except Exception:
        pass
    redirect_query = {'saved': '1'}
    if selected_config != default_config:
      redirect_query['config'] = selected_config
    if request.forms.get('chart') is not None:
      redirect_query['chart'] = request.forms.get('chart')
    return redirect(f'/doses?{urlencode(redirect_query)}', code=303)

  def update_dose_state(delete: bool = False):
    selected_config = request.forms.get('config') or default_config
    store = default_store
    try:
      store = get_store(selected_config)
      drug = request.forms.get('drug', '')
      index = int(request.forms.get('index', ''))
      if delete:
        store.delete_commented(drug, index)
      else:
        commented_value = request.forms.get('commented', '')
        if commented_value not in ('true', 'false'):
          raise ValueError('Choose whether the dose should be commented out')
        store.set_commented(drug, index, commented_value == 'true')
    except (ValueError, TypeError) as error:
      response.status = 400
      safe_config = selected_config if selected_config in config_files else default_config
      return _render_page(store, error=str(error), config_files=config_files,
                          selected_config=safe_config, default_config=default_config,
                          selected_chart=request.forms.get('chart'))

    if invalidate_cached_plots(selected_config):
      try:
        get_cached_plots(selected_config,
                         chart_title_for_selection(selected_config, request.forms.get('chart')))
      except Exception:
        pass
    redirect_query = {'saved': '1'}
    if selected_config != default_config:
      redirect_query['config'] = selected_config
    if request.forms.get('chart') is not None:
      redirect_query['chart'] = request.forms.get('chart')
    return redirect(f'/doses?{urlencode(redirect_query)}', code=303)

  @app.post('/doses/comment')
  def comment_dose():
    return update_dose_state()

  @app.post('/doses/delete')
  def delete_commented_dose():
    return update_dose_state(delete=True)

  return app


def main() -> None:
  parser = argparse.ArgumentParser(description="Edit dose records from a HormoneLevels YAML configuration")
  parser.add_argument('config', type=Path, help='configuration YAML file containing drugs and doses')
  parser.add_argument('--output', type=Path, help='dose YAML output file (defaults beside the config)')
  parser.add_argument('--host', help='interface to bind (overrides the Web Server option)')
  parser.add_argument('--port', type=int, help='port to listen on (overrides the Web Server option)')
  args = parser.parse_args()
  config_path = args.config.expanduser()
  app = create_app(config_path, args.output)
  host = args.host if args.host is not None else app.config['server_host']
  port = args.port if args.port is not None else app.config['server_port']
  run(app=app, host=host, port=port, debug=False, reloader=False)


if __name__ == '__main__':
  main()