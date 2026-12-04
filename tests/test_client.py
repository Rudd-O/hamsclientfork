"""Tests for the synchronous MeteoSwiss client."""

from __future__ import annotations

import datetime
import json
import re

import pytest
import requests
import responses

from hamsclientfork import StationType, meteoSwissClient
from hamsclientfork.client import (
    STATION_URL,
    ClientResult,
    Forecast_from_meteoswiss_data,
    forecast_from_xml,
)

from .conftest import LOCATIONS, fixture_bytes

EXPECTED_STATIONS = {
    # location: (closest weather station, closest precipitation station)
    "solothurn": ("GRE", "WHF"),
    "grenchen": ("GRE", "NEB"),
    "zuerich": ("SMA", "WAG"),
    "ulrichen": ("ULR", "FIT"),
    "lugano": ("LUG", "CTO"),
}


@pytest.mark.parametrize("location", sorted(LOCATIONS))
def test_closest_stations(
    meteoswiss_api: responses.RequestsMock, location: str
) -> None:
    plz, lat, lon = LOCATIONS[location]
    client = meteoSwissClient(location, plz)
    weather = client.get_closest_station(lat, lon, StationType.WEATHER)
    precipitation = client.get_closest_station(lat, lon, StationType.PRECIPITATION)
    assert (weather, precipitation) == EXPECTED_STATIONS[location]


def test_station_names(meteoswiss_api: responses.RequestsMock) -> None:
    client = meteoSwissClient("names", 4500)
    assert client.get_station_name("GRE") == "Grenchen"
    assert client.get_station_name("SMA") == "Zürich / Fluntern"
    assert client.get_station_name("ULR") == "Ulrichen"
    assert client.get_station_name("XXX") is None


def test_station_types(meteoswiss_api: responses.RequestsMock) -> None:
    client = meteoSwissClient("types", 4500)
    weather = client.get_all_stations(StationType.WEATHER)
    precipitation = client.get_all_stations(StationType.PRECIPITATION)
    assert "GRE" in weather and "GRE" not in precipitation
    assert "WHF" in precipitation and "WHF" not in weather
    assert all(s["type"] == StationType.WEATHER for s in weather.values())


@pytest.mark.parametrize("location", sorted(LOCATIONS))
def test_typed_data(meteoswiss_api: responses.RequestsMock, location: str) -> None:
    plz, _, _ = LOCATIONS[location]
    weather, precipitation = EXPECTED_STATIONS[location]
    client = meteoSwissClient(location, plz, weather, precipitation)
    data: ClientResult = client.get_typed_data()

    assert data["name"] == location
    forecast = data["forecast"]
    assert forecast is not None
    assert int(forecast["plz"]) == plz * 100
    assert isinstance(forecast["currentWeather"]["icon"], int)
    assert len(forecast["regionForecast"]) >= 5
    day = forecast["regionForecast"][0]
    assert day["temperatureMin"] <= day["temperatureMax"]
    hourly = forecast["regionHourlyForecast"]
    assert len(hourly) > 24
    assert all(isinstance(h["time"], datetime.datetime) for h in hourly)
    assert hourly[1]["time"] - hourly[0]["time"] == datetime.timedelta(hours=1)

    assert set(data["condition_by_station"]) == {weather, precipitation}
    station = data["condition_by_station"][weather]
    assert station["station"] == weather
    assert isinstance(station["tre200s0"], float)
    rain = data["condition_by_station"][precipitation]["rre150z0"]
    assert rain is None or isinstance(rain, float)  # "-" means not measured


def test_unknown_postcode_has_no_forecast(
    meteoswiss_api: responses.RequestsMock,
) -> None:
    data = meteoSwissClient("nowhere", 1000, "GRE").get_typed_data()
    assert data["forecast"] is None
    assert "GRE" in data["condition_by_station"]


def test_missing_values_are_none(meteoswiss_api: responses.RequestsMock) -> None:
    # Ulrichen reports no QFF pressure ("-") in the recorded data set.
    data = meteoSwissClient("ulrichen", 3988, "ULR").get_typed_data()
    assert data["condition_by_station"]["ULR"]["pp0qffs0"] is None
    assert data["condition_by_station"]["ULR"]["pp0qnhs0"] is not None


def test_geodata(meteoswiss_api: responses.RequestsMock) -> None:
    client = meteoSwissClient()
    geo = client.getGeoData(47.2088, 7.5323, "test agent")
    assert geo["address"]["postcode"] == "4500"
    assert client.getPostCode(47.1921, 7.3958) == "2540"


@pytest.mark.live
@pytest.mark.parametrize("location", sorted(LOCATIONS))
def test_live(location: str) -> None:
    plz, lat, lon = LOCATIONS[location]
    client = meteoSwissClient(location, plz)
    weather = client.get_closest_station(lat, lon, StationType.WEATHER)
    precipitation = client.get_closest_station(lat, lon, StationType.PRECIPITATION)
    assert weather and precipitation
    data = meteoSwissClient(location, plz, weather, precipitation).get_typed_data()
    assert data["forecast"] is not None
    assert data["forecast"]["regionForecast"]
    assert data["condition_by_station"].get(weather)


def test_forecast_requests_json(meteoswiss_api: responses.RequestsMock) -> None:
    meteoSwissClient("accept", 4500).get_forecast()
    calls = [c for c in meteoswiss_api.calls if "/v2/forecast" in str(c.request.url)]
    assert len(calls) == 1
    assert calls[0].request.headers["Accept"] == "application/json"


@pytest.mark.parametrize("postcode", [4500, 6500])
def test_forecast_from_xml_equals_json(postcode: int) -> None:
    """XML and JSON answers recorded at the same time hold the same forecast.

    6500 (Bellinzona) had two weather warnings at the time.
    """
    xml = fixture_bytes(f"forecast_{postcode}_simultaneous.xml").decode()
    expected = json.loads(fixture_bytes(f"forecast_{postcode}_simultaneous.json"))
    assert forecast_from_xml(xml) == expected


def test_forecast_answered_with_xml() -> None:
    """The API answers some requests with XML whatever they ask for."""
    with responses.RequestsMock() as rsps:
        rsps.add(
            responses.GET,
            re.compile(r"https://app-prod-ws\.meteoswiss-app\.ch/v2/forecast.*"),
            body=fixture_bytes("forecast_4500_simultaneous.xml"),
            content_type="application/xhtml+xml",
        )
        client = meteoSwissClient("xml", 4500)
        client.get_forecast()
        assert len(rsps.calls) == 1
    assert client._forecast == json.loads(
        fixture_bytes("forecast_4500_simultaneous.json")
    )


def test_every_request_has_a_timeout(meteoswiss_api: responses.RequestsMock) -> None:
    client = meteoSwissClient("timeouts", 4500, "GRE", "WHF")
    client.get_typed_data()
    client.get_closest_station(47.2088, 7.5323, StationType.WEATHER)
    client.getGeoData(47.2088, 7.5323, "test agent")
    urls = {str(c.request.url).split("?")[0] for c in meteoswiss_api.calls}
    assert len(urls) == 5  # forecast, 2 x measurements, stations, nominatim
    for call in meteoswiss_api.calls:
        assert call.request.req_kwargs["timeout"], call.request.url


def test_station_type_defaults_to_all(meteoswiss_api: responses.RequestsMock) -> None:
    client = meteoSwissClient("all", 4500)
    everything = client.get_all_stations()
    assert "GRE" in everything and "WHF" in everything
    assert len(everything) == len(client.get_all_stations(None))
    # Without a type the closest station of any kind is returned.
    assert client.get_closest_station(47.2088, 7.5323) == "WHF"


def test_station_list_http_error_is_raised() -> None:
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, STATION_URL, status=503, body="Service Unavailable")
        client = meteoSwissClient("down", 4500)
        with pytest.raises(requests.HTTPError):
            client.get_all_stations(StationType.WEATHER)
    # Nothing was cached, so a later call retries the download.
    assert client._allStations is None


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (None, "hamsclientfork (+https://github.com/Rudd-O/hamsclientfork)"),
        ("My integration", "My integration"),
    ],
)
def test_nominatim_user_agent(
    meteoswiss_api: responses.RequestsMock, user_agent: str | None, expected: str
) -> None:
    meteoSwissClient().getGeoData(47.2088, 7.5323, user_agent)
    assert meteoswiss_api.calls[-1].request.headers["User-Agent"] == expected


def test_warnings_and_precipitation_range() -> None:
    """Bellinzona had two warnings when the answer was recorded."""
    data = json.loads(fixture_bytes("forecast_6500_simultaneous.json"))
    forecast = Forecast_from_meteoswiss_data(data)
    assert forecast["warningsOverview"] == [
        {"warnType": 8, "warnLevel": 2},
        {"warnType": 10, "warnLevel": 2},
    ]
    for day, raw in zip(forecast["regionForecast"], data["regionForecast"]):
        assert day["precipitationMin"] == raw["precipitationMin"]
        assert day["precipitationMax"] == raw["precipitationMax"]
        assert day["precipitationMin"] <= day["precipitation"]
        assert day["precipitation"] <= day["precipitationMax"]


def test_answers_without_warnings_or_range() -> None:
    """Older or partial answers still parse."""
    data = json.loads(fixture_bytes("forecast_4500_simultaneous.json"))
    del data["warningsOverview"]
    for day in data["regionForecast"]:
        del day["precipitationMin"], day["precipitationMax"]
    forecast = Forecast_from_meteoswiss_data(data)
    assert forecast["warningsOverview"] == []
    day = forecast["regionForecast"][0]
    assert day["precipitationMin"] == day["precipitationMax"] == day["precipitation"]
