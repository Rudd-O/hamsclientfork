"""Asyncio client for the MeteoSwiss services.

Unlike :class:`hamsclientfork.meteoSwissClient`, this client does not block:
it uses :mod:`aiohttp` and accepts the caller's ``aiohttp.ClientSession``, as
Home Assistant requires of the libraries of its integrations.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, cast
from xml.etree import ElementTree

import aiohttp

from .client import (
    CURRENT_CONDITION_URL,
    CURRENT_PRECIPITATION_URL,
    NOMINATIM_USER_AGENT,
    REQUEST_TIMEOUT,
    STATION_URL,
    ClientResult,
    ClientResult_from_meteoswiss_data,
    CurrentCondition,
    CurrentCondition_from_meteoswiss_data,
    Forecast,
    Forecast_from_meteoswiss_data,
    HourlyCondition,
    HourlyConditions_from_plz_detail,
    MeteoSwissFormatError,
    Station,
    StationType,
    closest_station,
    filter_stations,
    forecast_from_xml,
    forecast_url,
    merge_current_conditions,
    nominatim_url,
    parse_csv,
    parse_stations,
    plz_detail_url,
)

_LOGGER = logging.getLogger(__name__)

CSV_ENCODING = "iso-8859-1"


@contextmanager
def _expect_format(what: str) -> Iterator[None]:
    """Turn the errors of unexpected data into MeteoSwissFormatError."""
    try:
        yield
    except MeteoSwissFormatError:
        raise
    except (
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        AttributeError,
        ElementTree.ParseError,
    ) as exc:
        raise MeteoSwissFormatError(
            f"Unexpected format of the {what}: {exc!r}"
        ) from exc


def parse_forecast(data: dict[str, Any]) -> Forecast | None:
    """Return the forecast of get_forecast(), or None for unknown postal codes."""
    with _expect_format("forecast"):
        if not data.get("plz"):
            return None
        return Forecast_from_meteoswiss_data(data)


def parse_hourly_conditions(data: dict[str, Any]) -> list[HourlyCondition]:
    """Return the three-hour weather symbols of get_plz_detail()."""
    with _expect_format("detailed forecast"):
        return HourlyConditions_from_plz_detail(data)


def parse_conditions(
    weather_rows: list[dict[str, str]],
    rain_rows: list[dict[str, str]],
    stations: Iterable[str],
) -> tuple[list[CurrentCondition], dict[str, CurrentCondition]]:
    """Return the measurements of the stations from get_measurement_rows().

    The list holds every row of the stations, the dict the first row of each
    station that reported data, as in ClientResult.
    """
    with _expect_format("measurements"):
        rows, by_station = merge_current_conditions(weather_rows, rain_rows, stations)
        return (
            [CurrentCondition_from_meteoswiss_data(row) for row in rows],
            {
                station: CurrentCondition_from_meteoswiss_data(row)
                for station, row in by_station.items()
            },
        )


class AsyncMeteoSwissClient:
    """Fetch forecasts, measurements and station data without blocking.

    Pass the ``session`` of the application.  Without one, the client
    creates its own session; call :meth:`close` (or use the client as an
    async context manager) to release it.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        *,
        request_timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)
        self._stations: dict[str, Station] | None = None

    async def __aenter__(self) -> AsyncMeteoSwissClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the session if this client created it."""
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _get_text(self, url: str, encoding: str | None = None) -> str:
        async with self.session.get(url, timeout=self._timeout) as response:
            response.raise_for_status()
            return await response.text(encoding=encoding)

    async def _get_json_or_xml(self, url: str, what: str) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        _LOGGER.debug("Fetching %s from %s", what, url)
        async with self.session.get(
            url, headers=headers, timeout=self._timeout
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            with _expect_format(what):
                if "json" in content_type:
                    return cast(dict[str, Any], await response.json(content_type=None))
                # Some requests get XML whatever they ask for.
                _LOGGER.debug("API answered with %s, reading XML", content_type)
                return forecast_from_xml(await response.text())

    async def get_forecast(self, postcode: int | str) -> dict[str, Any]:
        """Return the raw forecast for a postal code."""
        return await self._get_json_or_xml(forecast_url(postcode), "forecast")

    async def get_plz_detail(self, postcode: int | str) -> dict[str, Any]:
        """Return the raw detailed forecast for a postal code.

        Turn it into three-hour weather symbols with parse_hourly_conditions().
        """
        return await self._get_json_or_xml(
            plz_detail_url(postcode), "detailed forecast"
        )

    async def get_current_conditions(
        self, stations: Iterable[str]
    ) -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
        """Return the latest measurements of the given stations.

        See :func:`hamsclientfork.client.merge_current_conditions`.
        """
        weather, rain = await self.get_measurement_rows()
        with _expect_format("measurements"):
            return merge_current_conditions(weather, rain, stations)

    async def get_measurement_rows(
        self,
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Return the rows of all stations: weather and precipitation network.

        The same for every station, so callers can share them; turn them
        into measurements with :func:`parse_conditions`.
        """
        weather, rain = await asyncio.gather(
            self._get_text(CURRENT_CONDITION_URL, CSV_ENCODING),
            self._get_text(CURRENT_PRECIPITATION_URL, CSV_ENCODING),
        )
        return parse_csv(weather), parse_csv(rain)

    async def get_data(
        self, postcode: int | str, *stations: str, name: str = ""
    ) -> ClientResult:
        """Return forecast and measurements, like meteoSwissClient.get_typed_data."""
        forecast, (condition, by_station) = await asyncio.gather(
            self.get_forecast(postcode),
            self.get_current_conditions(stations),
        )
        with _expect_format("forecast or measurements"):
            return ClientResult_from_meteoswiss_data(
                {
                    "name": name,
                    "forecast": forecast,
                    "condition": condition,
                    "condition_by_station": by_station,
                }
            )

    async def get_all_stations(
        self, station_type: StationType | None = None
    ) -> dict[str, Station]:
        """Return the automatic stations, optionally only those of one type."""
        if self._stations is None:
            text = await self._get_text(STATION_URL, CSV_ENCODING)
            with _expect_format("station list"):
                self._stations = parse_stations(parse_csv(text))
        return filter_stations(self._stations, station_type)

    async def get_closest_station(
        self, lat: float, lon: float, station_type: StationType | None = None
    ) -> str | None:
        """Return the code of the station closest to a position."""
        return closest_station(await self.get_all_stations(station_type), lat, lon)

    async def get_station_name(self, code: str) -> str | None:
        """Return the name of a station, or None if it does not exist."""
        station = (await self.get_all_stations()).get(code)
        return station["name"] if station else None

    async def get_geo_data(
        self, lat: float, lon: float, user_agent: str | None = None
    ) -> dict[str, Any]:
        """Reverse geocode a position with OpenStreetMap Nominatim."""
        headers = {"User-Agent": user_agent or NOMINATIM_USER_AGENT}
        async with self.session.get(
            nominatim_url(lat, lon), headers=headers, timeout=self._timeout
        ) as response:
            response.raise_for_status()
            with _expect_format("address"):
                return cast(dict[str, Any], await response.json(content_type=None))
