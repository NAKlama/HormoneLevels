from datetime import datetime
from typing import Dict, Optional


class LabData:
  time: datetime
  labs: Dict[str, float]  # Tuple of value and unit for each drug
  confidence: float

  def __init__(self, time: datetime, data: Optional[Dict[str, float]] = None, confidence=1.0):
    self.time = time
    if data is None:
      self.labs = {}
    else:
      self.labs = data
    self.confidence = confidence

  def add_value(self, drug, val):
    self.labs[drug] = val

