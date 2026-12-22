# HormoneLevels - Calculate Hormone levels for Hormone Replacement Therapy
# Copyright (C) 2021-2026  Nina Alexandra Klama
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import drugs.drug as drug
from datetime import timedelta

class Glucocorticoid(drug.Drug):
	def __init__(self):
		super().__init__("Glucocorticoid", timedelta(hours=0))
		self.add_drugs = [
			("Hydrocortisone", 1.0),
			("Prednisolone", 1.8),
			("Methylprednisolone", 2.25),
			("Betamethasone", 6),
		]

class Hydrocortisone(drug.Drug):
	def __init__(self):
		super().__init__("Hydrocortisone", timedelta(hours=8))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])

class HydrocortisoneRef(drug.Drug):
	def __init__(self):
		super().__init__("Hydrocortisone (Reference)", timedelta(hours=8))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])

class Prednisolone(drug.Drug):
	def __init__(self):
		super().__init__("Prednisolone", timedelta(hours=18))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])

class Prednisone(drug.Drug):
	def __init__(self):
		super().__init__("Prednisone", timedelta(hours=3, minutes=30))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])
		self.metabolites = [("Prednisolone", 1.0)]

class Methylprednisolone(drug.Drug):
	def __init__(self):
		super().__init__("Methylprednisolone", timedelta(hours=18))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])

class Betamethasone(drug.Drug):
	def __init__(self):
		super().__init__("Betamethasone", timedelta(hours=36))
		self.flood_in_timedelta = timedelta(minutes=5)
		self.set_flood_in([2.5,5,7.5,10,12.5,14,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1])