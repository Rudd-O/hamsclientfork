"""Tests for the asyncio client."""

from __future__ import annotations

import asyncio
import datetime
import json
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
import responses

from hamsclientfork import (
    AsyncMeteoSwissClient,
    MeteoSwissFormatError,
    StationType,
    meteoSwissClient,
)
from hamsclientfork.aio import (
    parse_conditions,
    parse_forecast,
    parse_hourly_conditions,
)
from hamsclientfork.client import (
    CURRENT_CONDITION_URL,
    CURRENT_PRECIPITATION_URL,
    NOMINATIM_USER_AGENT,
    STATION_URL,
    forecast_from_xml,
    forecast_url,
)

from .conftest import FIXTURES, FORECAST_RE, LOCATIONS, NOMINATIM_RE, fixture_bytes
from .test_client import EXPECTED_STATIONS


@dataclass
class FakeResponse:
    """The subset of aiohttp.ClientResponse that the client uses."""

    url: str
    body: bytes
    content_type: str
    status: int = 200

    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Type": self.content_type}

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                None,  # type: ignore[arg-type]
                (),
                status=self.status,
            )

    async def text(self, encoding: str | None = None) -> str:
        return self.body.decode(encoding or "utf-8")

    async def json(self, content_type: str | None = "application/json") -> Any:
        if content_type is not None and content_type not in self.content_type:
            raise aiohttp.ContentTypeError(None, ())  # type: ignore[arg-type]
        return json.loads(self.body)

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None


@dataclass
class FakeSession:
    """Answers requests with recorded data and records every request."""

    routes: list[tuple[re.Pattern[str], Any]] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    closed: bool = False

    def add(self, pattern: str | re.Pattern[str], answer: Any) -> None:
        if isinstance(pattern, str):
            pattern = re.compile(re.escape(pattern) + "$")
        self.routes.append((pattern, answer))

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        for pattern, answer in self.routes:
            if pattern.match(url):
                return answer(url) if callable(answer) else answer
        raise AssertionError(f"unexpected request {url}")

    async def close(self) -> None:
        self.closed = True


def _forecast(url: str) -> FakeResponse:
    match = FORECAST_RE.match(url)
    assert match is not None
    path = FIXTURES / f"forecast_{match.group(1)}.json"
    if not path.exists():
        path = FIXTURES / "forecast_1000.json"
    return FakeResponse(url, path.read_bytes(), "application/json")


def _nominatim(url: str) -> FakeResponse:
    name = "nominatim_2540.json" if "lat=47.19" in url else "nominatim_4500.json"
    return FakeResponse(url, fixture_bytes(name), "application/json")


@pytest.fixture
def session() -> FakeSession:
    fake = FakeSession()
    fake.add(FORECAST_RE, _forecast)
    fake.add(NOMINATIM_RE, _nominatim)
    for url, name in (
        (CURRENT_CONDITION_URL, "VQHA80.csv"),
        (CURRENT_PRECIPITATION_URL, "VQHA98.csv"),
        (STATION_URL, "stations_fr.csv"),
    ):
        fake.add(url, FakeResponse(url, fixture_bytes(name), "binary/octet-stream"))
    return fake


def client_for(session: FakeSession, **kwargs: Any) -> AsyncMeteoSwissClient:
    return AsyncMeteoSwissClient(session, **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("location", sorted(LOCATIONS))
async def test_same_result_as_sync_client(
    meteoswiss_api: responses.RequestsMock, session: FakeSession, location: str
) -> None:
    plz, lat, lon = LOCATIONS[location]
    client = client_for(session)
    weather = await client.get_closest_station(lat, lon, StationType.WEATHER)
    rain = await client.get_closest_station(lat, lon, StationType.PRECIPITATION)
    assert (weather, rain) == EXPECTED_STATIONS[location]
    assert weather is not None and rain is not None

    result = await client.get_data(plz, weather, rain, name=location)
    expected = meteoSwissClient(location, plz, weather, rain).get_typed_data()
    assert result == expected


async def test_station_helpers(session: FakeSession) -> None:
    client = client_for(session)
    assert await client.get_station_name("GRE") == "Grenchen"
    assert await client.get_station_name("XXX") is None
    assert "WHF" in await client.get_all_stations()
    assert await client.get_closest_station(47.2088, 7.5323) == "WHF"
    # The station list is downloaded once and then cached.
    assert [url for url, _ in session.calls] == [STATION_URL]


async def test_unknown_postcode(session: FakeSession) -> None:
    result = await client_for(session).get_data(1000, "GRE")
    assert result["forecast"] is None
    assert "GRE" in result["condition_by_station"]


async def test_forecast_answered_with_xml() -> None:
    """The API answers some requests with XML whatever they ask for."""
    session = FakeSession()
    session.add(
        FORECAST_RE,
        lambda url: FakeResponse(
            url,
            fixture_bytes("forecast_4500_simultaneous.xml"),
            "application/xhtml+xml",
        ),
    )
    forecast = await client_for(session).get_forecast(4500)
    assert forecast == json.loads(fixture_bytes("forecast_4500_simultaneous.json"))
    # One request: the XML is read, not downloaded again.
    assert len(session.calls) == 1
    assert session.calls[0][1]["headers"]["Accept"] == "application/json"


async def test_data_from_xml_equals_data_from_json(session: FakeSession) -> None:
    """The typed result is the same whichever format the API chose."""
    for postcode in (4500, 6500):
        json_session, xml_session = session, FakeSession(list(session.routes))
        name = f"forecast_{postcode}_simultaneous"
        json_session.routes.insert(
            0,
            (
                FORECAST_RE,
                lambda url, n=name: FakeResponse(
                    url, fixture_bytes(f"{n}.json"), "application/json"
                ),
            ),
        )
        xml_session.routes.insert(
            0,
            (
                FORECAST_RE,
                lambda url, n=name: FakeResponse(
                    url, fixture_bytes(f"{n}.xml"), "application/xhtml+xml"
                ),
            ),
        )
        from_json = await client_for(json_session).get_data(postcode, "GRE")
        from_xml = await client_for(xml_session).get_data(postcode, "GRE")
        assert from_xml == from_json
        assert from_json["forecast"] is not None


@pytest.mark.parametrize(
    "body", [b"<Forecast><plz>450000</plz>", b"<html>maintenance</html>", b""]
)
async def test_broken_xml_is_a_format_error(body: bytes) -> None:
    session = FakeSession()
    session.add(FORECAST_RE, lambda url: FakeResponse(url, body, "text/html"))
    with pytest.raises(MeteoSwissFormatError, match="forecast"):
        await client_for(session).get_forecast(4500)


async def test_requests_have_timeouts(session: FakeSession) -> None:
    client = client_for(session, request_timeout=7)
    await client.get_data(4500, "GRE")
    await client.get_all_stations()
    await client.get_geo_data(47.2, 7.5)
    assert len(session.calls) == 5
    for _, kwargs in session.calls:
        assert kwargs["timeout"].total == 7


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [(None, NOMINATIM_USER_AGENT), ("My integration", "My integration")],
)
async def test_geo_data(
    session: FakeSession, user_agent: str | None, expected: str
) -> None:
    geo = await client_for(session).get_geo_data(47.1921, 7.3958, user_agent)
    assert geo["address"]["postcode"] == "2540"
    assert session.calls[0][1]["headers"]["User-Agent"] == expected


async def test_http_error() -> None:
    session = FakeSession()
    session.add(STATION_URL, FakeResponse(STATION_URL, b"", "text/plain", 503))
    client = client_for(session)
    with pytest.raises(aiohttp.ClientResponseError):
        await client.get_all_stations()
    # Nothing was cached, so a later call retries the download.
    session.routes[0] = (
        re.compile(re.escape(STATION_URL)),
        FakeResponse(STATION_URL, fixture_bytes("stations_fr.csv"), "text/csv"),
    )
    assert "GRE" in await client.get_all_stations()


async def test_injected_session_is_not_closed(session: FakeSession) -> None:
    async with client_for(session) as client:
        await client.get_all_stations()
    assert not session.closed


async def test_own_session_is_closed() -> None:
    async with AsyncMeteoSwissClient() as client:
        own = client.session
        assert isinstance(own, aiohttp.ClientSession)
    assert own.closed


@pytest.mark.live
@pytest.mark.parametrize("location", sorted(LOCATIONS))
async def test_live(location: str) -> None:
    plz, lat, lon = LOCATIONS[location]
    async with AsyncMeteoSwissClient() as client:
        weather = await client.get_closest_station(lat, lon, StationType.WEATHER)
        rain = await client.get_closest_station(lat, lon, StationType.PRECIPITATION)
        assert weather and rain
        data = await client.get_data(plz, weather, rain)
    assert data["forecast"] is not None
    assert data["forecast"]["regionForecast"]
    assert data["condition_by_station"].get(weather)


def _replace(session: FakeSession, url: str, body: bytes, content_type: str) -> None:
    session.routes.insert(
        0,
        (
            re.compile(re.escape(url) + "$"),
            FakeResponse(url, body, content_type),
        ),
    )


async def test_changed_measurement_format(session: FakeSession) -> None:
    """A renamed column is reported as a format change, not as a KeyError."""
    _replace(
        session,
        CURRENT_CONDITION_URL,
        b"Station;Datum;tre200s0\nGRE;202612030920;1.0\n",
        "text/csv",
    )
    with pytest.raises(MeteoSwissFormatError, match="measurements"):
        await client_for(session).get_data(4500, "GRE")


async def test_changed_station_list_format(session: FakeSession) -> None:
    _replace(session, STATION_URL, b"Name;Code\nGrenchen;GRE\n", "text/csv")
    with pytest.raises(MeteoSwissFormatError, match="station list"):
        await client_for(session).get_all_stations()


async def test_changed_forecast_format(session: FakeSession) -> None:
    session.routes.insert(
        0,
        (
            FORECAST_RE,
            FakeResponse(
                "", b'{"plz": 450000, "currentWeather": {}}', "application/json"
            ),
        ),
    )
    with pytest.raises(MeteoSwissFormatError, match="forecast"):
        await client_for(session).get_data(4500, "GRE")


async def test_forecast_not_json(session: FakeSession) -> None:
    session.routes.insert(
        0, (FORECAST_RE, FakeResponse("", b"<html>", "application/json"))
    )
    with pytest.raises(MeteoSwissFormatError, match="forecast"):
        await client_for(session).get_forecast(4500)


async def test_format_error_is_a_value_error() -> None:
    """Callers catching ValueError, as before, still catch it."""
    assert issubclass(MeteoSwissFormatError, ValueError)


@pytest.mark.parametrize("location", sorted(LOCATIONS))
async def test_parts_give_the_same_result_as_get_data(
    session: FakeSession, location: str
) -> None:
    """Forecast and measurement rows can be fetched and parsed separately."""
    plz = LOCATIONS[location][0]
    station, rain_station = EXPECTED_STATIONS[location]
    client = client_for(session)
    expected = await client.get_data(plz, station, rain_station, name="x")
    weather_rows, rain_rows = await client.get_measurement_rows()
    condition, by_station = parse_conditions(
        weather_rows, rain_rows, [station, rain_station]
    )
    assert parse_forecast(await client.get_forecast(plz)) == expected["forecast"]
    assert condition == expected["condition"]
    assert by_station == expected["condition_by_station"]


async def test_parse_forecast_of_unknown_postcode(session: FakeSession) -> None:
    assert parse_forecast(await client_for(session).get_forecast(1000)) is None


def test_parse_errors_are_format_errors() -> None:
    with pytest.raises(MeteoSwissFormatError, match="forecast"):
        parse_forecast({"plz": 450000})
    with pytest.raises(MeteoSwissFormatError, match="measurements"):
        parse_conditions([{"Station": "GRE"}], [], ["GRE"])


@pytest.mark.live
@pytest.mark.parametrize("location", sorted(LOCATIONS))
async def test_live_xml_equals_json(location: str) -> None:
    """The real API's XML answer, read by the client, equals its JSON answer.

    The API answers XML to clients that prefer XML; both are requested at
    the same time, each with a URL of its own so no cache mixes them up.
    """
    plz = LOCATIONS[location][0]
    url = forecast_url(plz)
    browser = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    async with aiohttp.ClientSession() as session:

        async def fetch(accept: str, tag: str) -> aiohttp.ClientResponse:
            response = await session.get(
                f"{url}&_={tag}{id(session)}", headers={"Accept": accept}
            )
            await response.read()
            return response

        as_json, as_xml = await asyncio.gather(
            fetch("application/json", "j"), fetch(browser, "x")
        )
    assert "json" in as_json.headers["Content-Type"]
    assert "xml" in as_xml.headers["Content-Type"]
    assert forecast_from_xml(await as_xml.text()) == await as_json.json()


def test_plz_detail_xml_equals_json() -> None:
    """The detailed forecast comes as XML too; it holds the same data."""
    xml = fixture_bytes("plzdetail_4500.xml").decode()
    assert forecast_from_xml(xml) == json.loads(fixture_bytes("plzdetail_4500.json"))


def test_hourly_conditions() -> None:
    """Three-hour symbols start at midnight, local time, like the hourly values."""
    data = json.loads(fixture_bytes("plzdetail_4500.json"))
    conditions = parse_hourly_conditions(data)
    graph = data["graph"]
    assert len(conditions) == len(graph["weatherIcon3h"])
    assert len(conditions) * 3 == len(graph["temperatureMean1h"])
    start = datetime.datetime(2026, 12, 3, 23, tzinfo=datetime.timezone.utc)
    assert [c["time"] for c in conditions[:3]] == [
        start,
        start + datetime.timedelta(hours=3),
        start + datetime.timedelta(hours=6),
    ]
    # Night symbols (1xx) at night, day symbols by day: aligned with start.
    first_day = [c["icon"] for c in conditions[:8]]
    assert all(icon > 100 for icon in first_day[:3] + first_day[6:])
    assert all(icon < 100 for icon in first_day[3:6])
    assert conditions[0]["precipitationProbability"] == float(
        graph["precipitationProbability3h"][0]
    )
    assert conditions[0]["iconV2"] == graph["weatherIcon3hV2"][0]


def test_hourly_conditions_in_unknown_format() -> None:
    with pytest.raises(MeteoSwissFormatError, match="detailed forecast"):
        parse_hourly_conditions({"graph": {"start": 0}})


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("plzdetail_4500.json", "application/json"),
        ("plzdetail_4500.xml", "application/xhtml+xml"),
    ],
)
async def test_get_plz_detail(body: str, content_type: str) -> None:
    session = FakeSession()
    session.add(
        re.compile(
            r"https://app-prod-ws\.meteoswiss-app\.ch/v2/plzDetail\?plz=450000$"
        ),
        lambda url: FakeResponse(url, fixture_bytes(body), content_type),
    )
    data = await client_for(session).get_plz_detail(4500)
    assert data == json.loads(fixture_bytes("plzdetail_4500.json"))
    assert len(session.calls) == 1
    assert session.calls[0][1]["headers"]["Accept"] == "application/json"


@pytest.mark.live
@pytest.mark.parametrize("location", sorted(LOCATIONS))
async def test_live_hourly_conditions(location: str) -> None:
    async with AsyncMeteoSwissClient() as client:
        data = await client.get_plz_detail(LOCATIONS[location][0])
    conditions = parse_hourly_conditions(data)
    assert len(conditions) * 3 == len(data["graph"]["temperatureMean1h"])
    # Every day has night symbols at night and day symbols by day.
    for day in range(len(conditions) // 8):
        icons = [c["icon"] for c in conditions[day * 8 : day * 8 + 8]]
        assert icons[0] > 100 and icons[4] < 100, icons
