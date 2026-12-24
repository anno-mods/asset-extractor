"""
Package initialization for the buildings sub-module.

This file ensures that all modules within the 'buildings' directory are
correctly discovered and registered during the package initialization phase.
"""

from .buildings import *  # noqa: I001 - must load base class before subclasses
from .aqueduct import *
from .hippodrome_building import *
from .mini_institution_building import *
from .ornamental_building import *
from .public_service_building import *
from .residence_building import *
from .trade_building import *
from .villa_urban import *
