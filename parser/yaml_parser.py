from pathlib import Path
from typing import Dict, Union, List, TypedDict, Optional, Tuple, Any, TypeVar
from datetime import datetime, date, timedelta, time
from drugs.drug import Drug

import funcy
from yaml import load
try:
    from yaml import CLoader as Loader
except ImportError:
    from yaml import Loader

import re

date_parser_iso   = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
date_parser_eu    = re.compile(r"^(\d{2})[./](\d{2})[./](\d{4})$")
time_parser       = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})$")
time_parser_short = re.compile(r"^(\d{1,2}):(\d{2})$")


T = TypeVar('T', int, float, str, bool)


class YAMLdrug(TypedDict):
  name:   str
  factor: float
  color: Optional[str]
  linestyle: Optional[str]


class YAMLdose(TypedDict):
  date: datetime
  dose: float


class YAMLevent(TypedDict):
  event_date:         date
  transition:         timedelta


class YAMLmodel(TypedDict):
  start_date:         date
  timedelta:          timedelta
  days_into_future:   int
  corrected_std_dev:  bool
  events:             List[YAMLevent]


class YAMLlabs(TypedDict):
  date:       datetime
  values:     Dict[str, float]
  confidence: float


class YAMLplot(TypedDict):
  begin_day:      int
  end_day:        int
  time_absolute:  bool
  title:          Optional[str]
  x_ticks:        Optional[int]
  y_window:       Optional[Tuple[float, float]]

class YAMLplotBand(TypedDict):
  color: str
  min: float
  max: float
  alpha: Optional[float]


class YAMLgraph(TypedDict):
  y_window:             Tuple[float, float]
  two_std_dev_in_band:  bool
  units:                timedelta
  plots:                List[YAMLplot]
  confidence:           bool
  x_label:              str
  y_label:              str
  x_offset:             int
  deactivate_full_plot: bool
  prediction_error:     bool
  use_x_date:           bool
  bands:                List[YAMLplotBand]


class YAMLDrugDefinition(TypedDict):
  name:               str
  half_life:          timedelta
  flood_in:           Optional[List[float]]
  flood_in_timedelta: Optional[timedelta]
  metabolites:        List[Tuple[str, float]]
  factor:             float
  add_drugs:          Optional[List[Tuple[str, float]]]


class YAMLparser(object):
  drugs:                Dict[str, YAMLdrug]
  model:                YAMLmodel
  graph:                YAMLgraph
  labs:                 List[YAMLlabs]
  doses:                Dict[str, List[YAMLdose]]
  _drug_definitions:    List[YAMLDrugDefinition]
  drug_definitions:     Dict[str, Drug]
  print_estimates:      List[datetime]

  def __init__(self, file: Path):
    self.drugs                = {}
    self.labs                 = []
    self.doses                = {}
    self.print_estimates      = []
    self.drug_definitions     = {}
    self._drug_definitions    = []
    with file.open('r') as yaml_file:
      raw_yaml_data = load(yaml_file, Loader=Loader)
      self.parse_drugs(raw_yaml_data)
      self.parse_model(raw_yaml_data)
      self.parse_graph(raw_yaml_data)
      self.parse_labs(raw_yaml_data)
      self.parse_doses(raw_yaml_data)
      self.parse_print_estimates(raw_yaml_data)
      self.parse_drug_definitions(raw_yaml_data)
    for dd in self._drug_definitions:
      new_drug = Drug(dd['name'], dd['half_life'])
      fi_timedelta = dd['flood_in_timedelta']
      if fi_timedelta is not None and fi_timedelta > timedelta(seconds=1):
        new_drug.flood_in_timedelta = fi_timedelta
      fi_flood_in = dd['flood_in']
      if fi_flood_in is not None:
        new_drug.set_flood_in(fi_flood_in)
      for metabolite in dd['metabolites']:
        new_drug.add_metabolite(metabolite[0], metabolite[1])
      new_drug.factor = dd['factor']
      fi_add_drugs = dd['add_drugs']
      if fi_add_drugs is not None:
        for ad in fi_add_drugs:
          new_drug.add_drugs.append((ad[0], ad[1]))
      self.drug_definitions[dd['name']] = new_drug


  @staticmethod
  def __general_parser(data: Dict[str, Any],
                       field_in: Union[str, List[str]],
                       datatype: type,
                       default: Optional[T] = None,
                       print_warning: bool = True) -> Optional[T]:
    if not isinstance(field_in, list):
      field_in = [field_in]
    for field in field_in:
      if field in data:
        if isinstance(data[field], datatype):
          return data[field]
        if datatype == float and isinstance(data[field], int):
          return float(data[field])
        if default is not None and print_warning:
          print(f"WARNING: Cannot parse {field} field as {datatype.__name__}, defaulting to {default}, got: {data}")
    if default is not None:
      return datatype(default)
    return None

  @staticmethod
  def _parse_int(data: Dict[str, Any],
                 field_in: Union[str, List[str]],
                 default: Optional[int] = None) -> Optional[int]:
    return YAMLparser.__general_parser(data, field_in, int, default)

  @staticmethod
  def _parse_float(data: Dict[str, Any],
                   field_in: Union[str, List[str]],
                   default: Optional[float] = None,
                   warn: bool = True) -> Optional[float]:
    res = YAMLparser.__general_parser(data, field_in, float, None, False)
    if res is None:
      res = YAMLparser.__general_parser(data, field_in, int, None, False)
      if res is not None and isinstance(res, str):
        try:
          return float(res)
        except ValueError:
          print(f"Error: Could not parse {res} as a float while parsing {field_in}: {data}")
          return default
      else:
        if default is not None and warn:
          print(f"WARNING: Cannot parse {field_in} field as float, defaulting to {default}, got: {data}")
        return default
    else:
      return res

  @staticmethod
  def _parse_str(data: Dict[str, Any],
                 field_in: Union[str, List[str]],
                 default: Optional[str] = None) -> Optional[str]:
    return YAMLparser.__general_parser(data, field_in, str, default)

  @staticmethod
  def _parse_bool(data: Dict[str, Any],
                  field_in: Union[str, List[str]],
                  default: Optional[bool] = None) -> Optional[bool]:
    try:
      return bool(YAMLparser.__general_parser(data, field_in, bool, default))
    except ValueError:
      print(f"Error: Could not parse {field_in} as a bool: {data}")
      return default

  @staticmethod
  def _parse_time(data: Dict[str, Any],
                  field_in: Union[str, List[str]],
                  default: Optional[time] = None) -> Optional[time]:
    if not isinstance(field_in, list):
      field_in = [field_in]
    for field in field_in:
      if field in data:
        if isinstance(data[field], int):
          minute = data[field] % 60
          hour = data[field] // 60
          return time(hour=hour, minute=minute)
        if isinstance(data[field], str):
          match = time_parser.match(data[field])
          if match:
            return time(hour=int(match.group(1)), minute=int(match.group(2)), second=int(match.group(3)))
          else:
            match = time_parser_short.match(data[field])
            if match:
              return time(hour=int(match.group(1)), minute=int(match.group(2)))
            else:
              print(f"WARNING: time needs to be a valid time, got {data}")
    return default

  @staticmethod
  def __parse_date(data: Dict[str, Any],
                  field_in: Union[str, List[str]],
                  t: Optional[Union[int, time]] = None) -> Optional[Union[datetime, date]]:
    if not isinstance(field_in, list):
      field_in = [field_in]
    for field in field_in:
      if field in data and isinstance(data[field], datetime):
        return data[field]
      if field in data and isinstance(data[field], str):
        d = datetime.fromisoformat(data[field])
        if d.hour == 0 and d.minute == 0 and d.second == 0 and t is not None:
          if isinstance(t, int):
            return datetime(year=d.year, month=d.month, day=d.day, hour=t)
          else:
            return datetime.combine(d, t)
        else:
          return d
      if field in data and isinstance(data[field], date):
        d = data[field]
        if t is not None:
          if isinstance(t, int):
            return datetime(year=d.year, month=d.month, day=d.day, hour=t)
          else:
            return datetime.combine(date(year=d.year, month=d.month, day=d.day), t)
        else:
          return d
    print(f"WARNING: Cannot parse date in {data}, searching for {field_in}")
    return None

  @staticmethod
  def _parse_date(data: Dict[str, Any],
                  field_in: Union[str, List[str]]) -> Optional[date]:
    return YAMLparser.__parse_date(data, field_in)

  @staticmethod
  def _parse_datetime(data: Dict[str, Any],
                      field_in: Union[str, List[str]],
                      t: Optional[Union[int, time]] = None) -> Optional[datetime]:
    res = YAMLparser.__parse_date(data, field_in, t)
    if isinstance(res, datetime) or res is None:
      return res
    if isinstance(t, time):
      return datetime.combine(res, t)
    if isinstance(t, int):
      return datetime.combine(res, time(hour=t))
    return datetime.combine(res, time())

  @staticmethod
  def _parse_timedelta(data: Dict[str, Any],
                       field_in: Union[str, List[str]] = "timedelta",
                       default: Optional[timedelta] = timedelta(hours=1)) -> Optional[timedelta]:
    def parser(d: Dict[str, Union[str, int]]) -> Optional[timedelta]:
      if "unit" in d and "value" in d:
        unit = d["unit"]
        val = d["value"]
        if isinstance(val, str):
          try:
            val = int(val)
          except ValueError:
            print(f"Error: Could not parse {val} as an integer while parsing timedelta: {d}")
            return None
        if unit in ['weeks', 'week', 'wk', 'w']:
          return timedelta(weeks=val)
        if unit in ['days', 'day', 'd']:
          return timedelta(days=val)
        if unit in ['hours', 'hour', 'h']:
          return timedelta(hours=val)
        if unit in ['minutes', 'minute', 'min', 'm']:
          return timedelta(minutes=val)
        if unit in ['seconds', 'second', 'sec', 's']:
          return timedelta(seconds=val)
        if unit in ['milliseconds', 'millisecond', 'ms']:
          return timedelta(milliseconds=val)
        if unit in ['microseconds', 'microsecond', 'us', 'µs']:
          return timedelta(microseconds=val)
        return None
      if "seconds" in d or "minutes" in d or "hours" in d or "days" in d:
        res = timedelta(seconds=0)
        if "seconds" in d:
          sec = d["seconds"]
          if isinstance(sec, int) or isinstance(sec, float):
            res += timedelta(seconds=sec)
          elif isinstance(sec, str):
            res += timedelta(seconds=float(sec))
          else:
            raise Exception("ERROR: seconds must be a number")
        if "minutes" in d:
          minutes = d["minutes"]
          if isinstance(minutes, int) or isinstance(minutes, float):
            res += timedelta(minutes=minutes)
          elif isinstance(minutes, str):
            res += timedelta(minutes=float(minutes))
          else:
            raise Exception("ERROR: minutes must be a number")
        if "hours" in d:
          hours = d["hours"]
          if isinstance(hours, int) or isinstance(hours, float):
            res += timedelta(hours=hours)
          elif isinstance(hours, str):
            res += timedelta(hours=float(hours))
          else:
            raise Exception("ERROR: hours must be a number")
        if "days" in d:
          days = d["days"]
          if isinstance(days, int) or isinstance(days, float):
            res += timedelta(days=days)
          elif isinstance(days, str):
            res += timedelta(days=float(days))
          else:
            raise Exception("ERROR: days must be a number")
        return res
      return None

    if not isinstance(field_in, list):
      field_in = [field_in]
    for field in field_in:
      try:
        if field in data:
          timedelta_raw = data[field]
          if isinstance(timedelta_raw, list):
            out = timedelta(seconds=0)
            for td in timedelta_raw:
              value = parser(td)
              if value is not None:
                out += value
              else:
                print(f"WARNING: Couldn't parse partial timedelta: {td}")
            return out
          if isinstance(timedelta_raw, dict):
            value = parser(timedelta_raw)
            if value is not None:
              return value
            else:
              print(f"WARNING: Couldn't parse timedelte: {timedelta_raw}\n"
                    f"NOTICE: Using default timedelta of 1 hour")
              return timedelta(hours=1)
      except Exception as e:
        print(f"WARNING: Parsing Error: {e}")
    return default

  @staticmethod
  def _parse_tuple(data: Dict[str, Any],
                   field_in: Optional[Union[str, List[str]]] = None,
                   length: int = 2,
                   check_type: Optional[Union[type, List[type]]] = None,
                   cast: Optional[type] = None,
                   default: Optional[Tuple] = None) -> Optional[Tuple]:
    if field_in is None:
      field_in = ["y_window", "y-window"]
    if not isinstance(field_in, list):
      field_in = [field_in]
    if check_type is not None and not isinstance(check_type, list):
      check_type = [check_type]
    for field in field_in:
      if field in data:
        y_win = data[field]
        if check_type is not None:
          for item in y_win:
            checks = map(lambda x: isinstance(item, x), check_type)
            if not funcy.any(checks):
              print(f"WARNING: Item {item} is not matching the possible types {check_type}")
        if cast is not None:
          y_win = map(cast, y_win)
        if isinstance(y_win, list) and len(y_win) == length:
          return tuple(y_win)
        else:
          print(f"WARNING: Cannot parse y_window, expecting a list of exactly two integers, "
                f"got: {data[field]}")
    return default

  def parse_print_estimates(self, raw_data: Dict[str, Any]) -> None:
    pr_est = None
    if "print_estimates" in raw_data:
      pr_est = raw_data['print_estimates']
    elif "print-estimates" in raw_data:
      pr_est = raw_data['print-estimates']
    if pr_est is not None:
      assert isinstance(pr_est, list)
      for est in pr_est:
        hour = self._parse_int(est, 'hour', 12)
        if hour is None:
          hour = 0
        hour = self._parse_time(est, 'time', time(hour=hour))
        pr_est_date = self._parse_datetime(est, 'date', hour)
        if pr_est_date is not None:
          self.print_estimates.append(pr_est_date)
        else:
          print(f"WARNING: Cannot parse print estimate date in {est}, skipping")

  def parse_drugs(self, raw_data: Dict[str, Any]) -> None:
    if "drugs" in raw_data:
      drugs = raw_data['drugs']
    elif "drug" in raw_data:
      drugs = raw_data['drug']
    else:
      raise Exception("ERROR: drugs is a mandatory category")
    assert isinstance(drugs, dict)
    self.drugs = {}
    for k in drugs.keys():
      if isinstance(drugs[k], str):
        self.drugs[k] = YAMLdrug(name=drugs[k], factor=1.0, color=None, linestyle=None)
      if isinstance(drugs[k], dict):
        drug = drugs[k]
        name = self._parse_str(drug, 'name')
        if name is not None:
          factor = self._parse_float(drug, 'factor', 1.0)
          assert factor is not None
          color = drug.get('color')
          if color is not None:
            if not isinstance(color, str):
              raise ValueError(f"Color for drug {k} must be a Matplotlib color string")
            color = color.strip()
            if color:
              from matplotlib.colors import is_color_like
              if not is_color_like(color):
                raise ValueError(f"Invalid color for drug {k}: {color}")
            else:
              color = None
          line_style = next((drug[field] for field in ('linestyle', 'line_style', 'line-style')
                             if field in drug), None)
          if line_style is not None:
            if not isinstance(line_style, str):
              raise ValueError(f"Line style for drug {k} must be a string")
            line_style = line_style.strip()
            if line_style and line_style not in ('-', '--', '-.', ':', 'solid', 'dashed', 'dashdot', 'dotted'):
              raise ValueError(f"Invalid line style for drug {k}: {line_style}")
            if not line_style:
              line_style = None
          self.drugs[k] = YAMLdrug(name=name, factor=factor, color=color, linestyle=line_style)
        else:
          raise Exception(f"ERROR: drug without a name: {drug}")

  def parse_model(self, raw_data: Dict[str, Any]) -> None:
    def parse_event(ev: Dict[str, Any]) -> Optional[YAMLevent]:
      ev_date = self._parse_date(ev, ['start', 'date', 'start_date', 'start-date'])
      assert ev_date is not None
      ev_transition = self._parse_timedelta(ev, ['transition', 'duration'], timedelta(days=30))
      assert ev_transition is not None
      return YAMLevent(event_date=ev_date, transition=ev_transition)

    if "model" in raw_data:
      assert isinstance(raw_data["model"], dict)
      model: Dict[str, Union[str, int, date, bool, dict, list]] = raw_data["model"]
      if "start_date" in model:
        start_date = YAMLparser._parse_date(model, ['start_date', 'start-date'])
        assert start_date is not None
        time_d = self._parse_timedelta(model)
        if time_d is None:
          raise Exception("ERROR: Could not parse timedelta")
        days_into_future = self._parse_int(model, 'days_into_future', 90)
        assert days_into_future is not None
        corrected_std_dev = self._parse_bool(model, ['corrected_std_dev', 'corrected-std-dev'], False)
        assert corrected_std_dev is not None
        events = None
        if "event" in model:
          events = model['event']
        elif "events" in model:
          events = model['events']
        event_list = []
        if events is not None:
          if isinstance(events, list):
            for event in events:
              e = parse_event(event)
              if e is not None:
                event_list.append(e)
          elif isinstance(events, dict):
            e = parse_event(events)
            if e is not None:
              event_list.append(e)
          else:
            raise Exception("ERROR: Events needs to be a list or a dictionary")

        self.model = YAMLmodel(start_date=start_date,
                               timedelta=time_d,
                               days_into_future=days_into_future,
                               corrected_std_dev=corrected_std_dev,
                               events=event_list)
      else:
        raise Exception("ERROR: start_date is needed in model!")
    else:
      raise Exception("ERROR: model is a mandatory category")

  def parse_graph(self, raw_data: Dict[str, Any]) -> None:
    def parse_plot(plot_data: Dict[str, Union[int, str]]) -> Optional[YAMLplot]:
      def get_common_parameters(plot_d: Dict[str, Union[int, str]],
                                t_in: Optional[str],
                                x_t_in: int,
                                y_win_in: Optional[Tuple[float, float]] = None
                                ) -> Tuple[Optional[str], int, Optional[Tuple[float, float]]]:
        t   = self._parse_str(plot_d, 'title', t_in)
        x_t = self._parse_int(plot_d, ['x_ticks', 'x-ticks'], x_t_in)
        assert x_t is not None
        y_w = self._parse_tuple(plot_d, ['y-window', 'y_window'], 2, check_type=[float, int], default=y_win_in)
        if y_w is not None:
          y_win_0, y_win_1 = y_w
          return t, x_t, (y_win_0, y_win_1)
        return t, x_t, None

      past_days = self._parse_int(plot_data, ['past_days', 'past-days', 'past'])
      start_day = self._parse_int(plot_data, ['start_day', 'start-day', 'start'])
      if past_days is not None:
        future_days   = self._parse_int(plot_data, ['future_days', 'future-days', 'future'], 14)
        assert future_days is not None
        title, x_ticks, y_win = get_common_parameters(plot_data, None, 7)
        return YAMLplot(begin_day=past_days,
                        end_day=future_days,
                        time_absolute=False,
                        title=title,
                        x_ticks=x_ticks,
                        y_window=y_win)
      elif start_day is not None:
        end_day     = self._parse_int(plot_data, ['end_day', 'end-day', 'end'], start_day + 90)
        assert end_day is not None
        title, x_ticks, y_win = get_common_parameters(plot_data, None, 7)
        return YAMLplot(begin_day=start_day,
                        end_day=end_day,
                        time_absolute=True,
                        title=title,
                        x_ticks=x_ticks,
                        y_window=y_win)
      else:
        print(f"WARNING: past_days is a mandatory category, missing in entry, discarding\n\t{plot_data}")
        return None

    def parse_bands(band_data: Dict[str, Union[int, float, str]]) -> Optional[YAMLplotBand]:
      color   = self._parse_str(band_data, ['color', 'colour'])
      min_val = self._parse_float(band_data, 'min')
      max_val = self._parse_float(band_data, 'max')
      alpha   = self._parse_float(band_data, 'alpha')
      if color is None:
        print(f"WARNING: band data is missing color, discarding\n\t{band_data}")
        return None
      if min_val is None:
        print(f"WARNING: band data is missing min, discarding\n\t{band_data}")
        return None
      if max_val is None:
        print(f"WARNING: band data is missing max, discarding\n\t{band_data}")
        return None
      return YAMLplotBand(color=color, min=min_val, max=max_val, alpha=alpha)

    y_window: Tuple[int, int]   = (0, 400)
    two_std_dev_in_band:  bool  = True
    plots: List[YAMLplot]       = []
    bands: List[YAMLplotBand]  = []
    units                       = timedelta(hours=1)
    deactivate_full_plot        = False
    confidence                  = True
    x_label                     = "Time (days)"
    y_label                     = "Estimated blood levels (ng/l)"
    x_offset                    = 0
    prediction_error            = False
    use_x_date                  = False
    graph = None
    if "graph" in raw_data:
      graph = raw_data['graph']
    elif "graphs" in raw_data:
      graph = raw_data['graphs']
    if graph is not None:
      assert(isinstance(graph, dict))
      y_window_raw = self._parse_tuple(graph, ["y_window", "y-window"], 2,
                                       check_type=[float, int], default=y_window)
      assert y_window_raw is not None
      y_w_0, y_w_1 = y_window_raw
      y_window = (y_w_0, y_w_1)
      two_std_dev_in_band_raw = self._parse_bool(graph, ['two_std_dev_in_band', 'two-std-dev-in-band'], two_std_dev_in_band)
      assert two_std_dev_in_band_raw is not None
      two_std_dev_in_band = two_std_dev_in_band_raw
      units = self._parse_timedelta(graph, "units", units)
      assert units is not None
      prediction_error = self._parse_bool(graph, ['prediction_error', 'prediction-error'], prediction_error)
      assert prediction_error is not None
      deactivate_full_plot = self._parse_bool(graph,
                                              ['deactivate_full_plot', 'deactivate-full-plot'],
                                              deactivate_full_plot)
      assert deactivate_full_plot is not None
      confidence = self._parse_bool(graph, 'confidence', confidence)
      assert confidence is not None
      use_x_date = self._parse_bool(graph, ['use_x_date', 'use-x-date'], use_x_date)
      assert use_x_date is not None
      x_label = self._parse_str(graph, ['x-label', 'x_label'], x_label)
      assert x_label is not None
      y_label = self._parse_str(graph, ['y-label', 'y_label'], y_label)
      assert y_label is not None
      x_offset = self._parse_int(graph, ['x_offset', 'x-offset'], 0)
      assert x_offset is not None
      if "bands" in graph:
        bnds = graph["bands"]
        if isinstance(bnds, dict):
          b = parse_bands(bnds)
          if b is not None:
            bands.append(b)
        elif isinstance(bnds, list):
          for bnd in bnds:
            b = parse_bands(bnd)
            if b is not None:
              bands.append(b)
      if "plots" in graph:
        plts = graph['plots']
        if isinstance(plts, dict):
          p = parse_plot(plts)
          if p is not None:
            plots.append(p)
        elif isinstance(plts, list):
          for pl in plts:
            p = parse_plot(pl)
            if p is not None:
              plots.append(p)
        else:
          print(f"WARNING: Cannot parse plots, got: {plts}")
    self.graph = YAMLgraph(y_window=y_window,
                           two_std_dev_in_band=two_std_dev_in_band,
                           plots=plots,
                           deactivate_full_plot=deactivate_full_plot,
                           units=units,
                           confidence=confidence,
                           x_label=x_label,
                           y_label=y_label,
                           x_offset=x_offset,
                           prediction_error=prediction_error,
                           use_x_date=use_x_date,
                           bands=bands,
                           )

  def parse_labs(self, raw_data: Dict[str, Any]) -> None:
    def parse_lab(lab_data: Dict[str, Union[str, int, date, Dict[str, float]]]) -> Optional[YAMLlabs]:
      values   = {}
      if 'date' in lab_data:
        hour = self._parse_int(lab_data, 'hour', 12)
        assert hour is not None
        hour = self._parse_time(lab_data, 'time', time(hour=hour))
        lab_date = self._parse_datetime(lab_data, 'date', hour)
        if lab_date is None:
          raise ValueError(f"Failed to parse date from lab data: {lab_data}")
        confidence = self._parse_float(lab_data, 'confidence', 1.0, False)
        assert confidence is not None
        val = self._parse_float(lab_data, ['values', 'value'])
        if val is None:
          if 'values' in lab_data and isinstance(lab_data['values'], dict):
            val = lab_data['values']
          elif 'value' in lab_data and isinstance(lab_data['value'], dict):
            val = lab_data['values']
          if val is not None:
            assert isinstance(val, dict)
            for k, v in val.items():
              if isinstance(k, str) and (isinstance(v, float) or isinstance(v, int)):
                values[k] = float(v)
              # else:
              #   print(f"WARNING: Expected a dict of str->float for lab values, got: {lab_data}")
          else:
            print(f"WARNING: Expected a dict of str->float for lab values, got: {lab_data}")
        else:
          print(f"WARNING: Lab data without values: {lab_data}")
          return None
      else:
        print(f"WARNING: Missing date field from lab data, it is mandatory, skipping entry: {lab_data}")
        return None
      if len(values) == 0:
        return None
      return YAMLlabs(date=lab_date, values=values, confidence=confidence)
    
    labs = None
    if "labs" in raw_data:
      labs = raw_data['labs']
    elif "lab" in raw_data:
      labs = raw_data['lab']
    if labs is not None:
      if isinstance(labs, dict):
        lab = parse_lab(labs)
        if lab is not None:
          self.labs.append(lab)
      if isinstance(labs, list):
        for lab in labs:
          lb = parse_lab(lab)
          if lb is not None:
            self.labs.append(lb)

  def parse_doses(self, raw_data: Dict[str, Any]) -> None:
    def _parse_dose_dict(dose_dict):
      for drug, d_doses in dose_dict.items():
        if drug not in self.drugs:
          if drug != "file":
            print(f"WARNING: Could not find reference {drug} in the drugs section, skipping")
          continue
        if not isinstance(d_doses, list):
          print(f"WARNING: Doses must be in a list, skipping.\n"
                f"         got: {d_doses[0:max(80, len(d_doses))]}")
          continue
        if drug not in self.doses:
          self.doses[drug] = []
        for dose in d_doses:
          if isinstance(dose, dict) and dose.get('commented') is True:
            continue
          if 'date' in dose:
            hour = self._parse_int(dose, 'hour', 9)
            assert hour is not None
            hour = self._parse_time(dose, 'time', time(hour=hour))
            dose_date = self._parse_datetime(dose, 'date', hour)
            if dose_date is not None:
              dose_amount = self._parse_float(dose, ['dose', 'amount'])
              if dose_amount is not None:
                repeat = self._parse_timedelta(dose, "repeat", None)
                if repeat is not None:
                  count = self._parse_int(dose['repeat'], 'count', 1)
                  assert count is not None
                  for n in range(count):
                    self.doses[drug].append(YAMLdose(date=dose_date + (n * repeat), dose=dose_amount))
                else:
                  self.doses[drug].append(YAMLdose(date=dose_date, dose=dose_amount))
              else:
                print(f"WARNING: dose is a mandatory field for a dose, skipping\n"
                      f"         got {dose}")
            else:
              print(f"WARNING: date must be a valid date, got {dose['date']}")
          else:
            print(f"WARNING: date is a mandatory field for a dose, skipping\n"
                  f"         got: {dose}")
    drug_doses = None
    if 'doses' in raw_data:
      drug_doses = raw_data['doses']
    elif 'dose' in raw_data:
      drug_doses = raw_data['dose']
    if drug_doses is None:
      raise Exception("ERROR: Doses is a mandatory field")
    if not isinstance(drug_doses, dict):
      raise Exception("ERROR: Doses needs to be a dict of drugs with a list of doses as value")

    if "file" in drug_doses:
      if not isinstance(drug_doses["file"], str):
        raise Exception("ERROR: Doses file needs to be a string representing the path to a yaml file")
      doses_file = Path(drug_doses["file"])
      if not doses_file.exists():
        raise Exception("ERROR: Doses file does not exist")
      with doses_file.open('r') as doses_fd:
        raw_doses_yaml_data = load(doses_fd, Loader=Loader)
        if not isinstance(raw_doses_yaml_data, dict):
          raise Exception("ERROR: Doses needs to be a dict of drugs with a list of doses as value")
        else:
          _parse_dose_dict(raw_doses_yaml_data)

    _parse_dose_dict(drug_doses)

    cumulative_length = 0
    for doses in self.doses.values():
      cumulative_length += len(doses)
    if cumulative_length == 0:
      raise Exception("ERROR: we need doese to do a calculation")

  def parse_drug_definitions(self, raw_data: Dict[str, Any]):
    def __parse_metabolites(metabolites_raw: List[Dict[str, Any]] | Dict[str, Any]):
      metabolites_out = []
      metabolites_in = []
      if isinstance(metabolites_raw, dict):
        metabolites_in = [metabolites_raw]
      else:
        metabolites_in = metabolites_raw
      for met in metabolites_in:
        m_name = self._parse_str(met, ["name", "drug"], None)
        if m_name is None:
          raise Exception("ERROR: Metabolite drug needs a name defined in a field 'name' or 'drug'.")
        m_factor = self._parse_float(met, ["factor"], None)
        if m_factor is None:
          raise Exception("ERROR: Metabolite drug needs a factor defined in a field 'factor'.")
        metabolites_out.append({"name": m_name, "factor": m_factor})
      return metabolites_out

    drug_definitions = None
    if 'drug_definition' in raw_data:
      drug_definitions = raw_data['drug_definition']
    if 'drug_definitions' in raw_data:
      drug_definitions = raw_data['drug_definitions']
    if 'drug-definition' in raw_data:
      drug_definitions = raw_data['drug-definition']
    if 'drug-definitions' in raw_data:
      drug_definitions = raw_data['drug-definitions']
    if drug_definitions is None:
      return
    if not isinstance(drug_definitions, list):
      drug_definitions = [drug_definitions]
    for drug_def in drug_definitions:
      name = ""
      if "name" in drug_def:
        name = drug_def["name"]
      else:
        raise Exception("ERROR: drug definition needs a name")
      half_life = self._parse_timedelta(drug_def, "half_life", None)
      if half_life is None:
        if "add_drugs" in drug_def:
          half_life = timedelta()
        else:
          raise Exception("ERROR: drug definition needs a half life")
      flood_in = None
      if "flood_in" in drug_def:
        if isinstance(drug_def["flood_in"], list):
          for fi in drug_def["flood_in"]:
            if not isinstance(fi, int) or isinstance(fi, float):
              raise Exception("ERROR: flood_in must be either a string or a list of integers / floats")
          flood_in = drug_def["flood_in"]
        elif isinstance(drug_def["flood_in"], str):
          try:
            if "," in drug_def["flood_in"]:
              flood_in = [float(fi) for fi in drug_def["flood_in"].split(",")]
            else:
              flood_in = [float(fi) for fi in drug_def["flood_in"].split(" ")]
          except ValueError:
            raise Exception("ERROR: flood_in must be either a string or a list of integers")
        else:
          raise Exception("ERROR: flood_in must be either a string or a list of integers")
      flood_in_timedelta = self._parse_timedelta(drug_def, "flood_in_timedelta", None)
      metabolites = []
      if "metabolites" in drug_def:
        metabolites = __parse_metabolites(drug_def["metabolites"])
      factor = self._parse_float(drug_def, "factor", 1.0)
      assert factor is not None
      add_drugs = None
      if "add_drugs" in drug_def:
        add_drugs = __parse_metabolites(drug_def["add_drugs"])
      self._drug_definitions.append(YAMLDrugDefinition(
        name=name,
        half_life=half_life,
        flood_in=flood_in,
        flood_in_timedelta=flood_in_timedelta,
        metabolites=metabolites,
        factor=factor,
        add_drugs=add_drugs))