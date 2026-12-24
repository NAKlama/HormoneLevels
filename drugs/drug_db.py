from .estradiol import Estradiol, EstradiolGel
from .estradiol_valerate import EstradiolValerate
from .estradiol_cypionate import EstradiolCypionate
from .testosterone import Testosterone
from .testosterone_cypionate import TestosteroneCypionate
from .metylphenidate import Methylphenidate
from .lisdex import Lisdexamphetamine, Dexamphetamine
from .cyproterone_acetate import CyproteroneAcetate
from .glucocorticoids import *
from .drug import Drug
from typing import Optional, List, Dict

BASE_DRUG_DB = {
  "estradiol": Estradiol,
  "e2": Estradiol,
  "estradiol gel": EstradiolGel,
  "estrogel": EstradiolGel,
  "gynokadin": EstradiolGel,
  "estradiolvalerate": EstradiolValerate,
  "estradiol valerate": EstradiolValerate,
  "ev": EstradiolValerate,
  "estradiolcypionate": EstradiolCypionate,
  "estradiol cypionate": EstradiolCypionate,
  "ecyp": EstradiolCypionate,
  "ecy": EstradiolCypionate,
  "ec": EstradiolCypionate,
  "methylphenidate": Methylphenidate,
  "ritalin": Methylphenidate,
  "mph": Methylphenidate,
  "lisdexamphetamine": Lisdexamphetamine,
  "elvanse": Lisdexamphetamine,
  "lisdex": Lisdexamphetamine,
  "ldx": Lisdexamphetamine,
  "amphetamine": Dexamphetamine,
  "dexamphetamine": Dexamphetamine,
  "cpa": CyproteroneAcetate,
  "cypro": CyproteroneAcetate,
  "cyproterone": CyproteroneAcetate,
  "cyproterone acetate": CyproteroneAcetate,
  "t": Testosterone,
  "testo": Testosterone,
  "testosterone": Testosterone,
  "tcyp": TestosteroneCypionate,
  "testosterone cypionate": TestosteroneCypionate,
  "hydrocortisone": Hydrocortisone,
  "hydrokortison": Hydrocortisone,
  "hydrocortisone_ref": HydrocortisoneRef,
  "hydrocortisone_reference": HydrocortisoneRef,
  "hydrocortisone-ref": HydrocortisoneRef,
  "hydrocortisone-reference": HydrocortisoneRef,
  "hydrocortisone ref": HydrocortisoneRef,
  "hydrocortisone reference": HydrocortisoneRef,
  "hydrocortisone (reference)": HydrocortisoneRef,
  "hydrocortisone (ref)": HydrocortisoneRef,
  "prednisolone": Prednisolone,
  "prednisolon": Prednisolone,
  "prednisone": Prednisone,
  "prednison": Prednisone,
  "methylprednisolone": Methylprednisolone,
  "methylprednisolon": Methylprednisolone,
  "betamethasone": Betamethasone,
  "dexamethasone": Betamethasone,
  "glucocorticoid": Glucocorticoid,
  "glucocorticoids": Glucocorticoid,
}

def drug_db(drug_string: str, additional_drugs: Optional[Dict[str, type]] = None) -> Optional[type | Drug]:
  if drug_string.lower() in BASE_DRUG_DB:
    return BASE_DRUG_DB[drug_string.lower()]

  if additional_drugs is not None and drug_string.lower() in additional_drugs:
    return additional_drugs[drug_string.lower()]

  return None

def available_drugs(additional_drugs: Optional[Dict[str, type]] = None) -> List[str]:
  drugs: set[str] = set(BASE_DRUG_DB.keys())
  for drug in additional_drugs.keys():
    drugs.add(drug)
  return list(drugs)