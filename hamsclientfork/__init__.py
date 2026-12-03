"""meteoswiss - Library to get data from meteo swiss"""

__version__ = "0.2.20"
__author__ = "websylv <div@webhu.org>"
__all__ = [
    "AsyncMeteoSwissClient",
    "MeteoSwissFormatError",
    "StationType",
    "meteoSwissClient",
]

from .aio import AsyncMeteoSwissClient
from .client import MeteoSwissFormatError, StationType, meteoSwissClient
