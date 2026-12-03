"""Define tests for the Netatmo Thermo Hub (NTG) heating line.

The fixtures (`homesdata_ntg.json`, `homestatus_ntg_home_id.json`) are synthetic:
they are modelled on the redacted samples in issue #698, with invented IDs. They
are not a capture of a real account.
"""

import json
from unittest.mock import AsyncMock, patch

import pyatmo
from pyatmo import DeviceType, modules
from pyatmo.const import ALL_SCOPES
from pyatmo.modules.device_types import DeviceCategory
from tests.common import MockResponse, load_fixture

HOME_ID = "ntg_home_id"
ROOM_ID = "ntg_room_id"
HUB = "ntg_hub_id"
THERMOSTAT = "ntg_thermostat_id"
LINK = "ntg_link_id"


def test_ntg_scopes_requested():
    """The NTG devices are only returned when the token carries these scopes."""
    assert "read_ntg" in ALL_SCOPES
    assert "write_ntg" in ALL_SCOPES


async def test_async_ntg_modules(async_auth):
    """Thermo Hub, Thermostat Original and Thermo Link parse as their own types."""
    homesdata = json.loads(load_fixture("homesdata_ntg.json"))
    homestatus = json.loads(load_fixture(f"homestatus_{HOME_ID}.json"))

    account = pyatmo.AsyncAccount(async_auth)

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(
            side_effect=[
                MockResponse(homesdata, 200),
                MockResponse(homestatus, 200),
            ],
        ),
    ):
        await account.async_update_topology()
        await account.async_update_status(HOME_ID)

    home = account.homes[HOME_ID]

    hub = home.modules[HUB]
    assert hub.device_type == DeviceType.NTG
    assert isinstance(hub, modules.NTG)
    assert hub.device_category is None
    assert hub.firmware_revision == 1020
    assert hub.wifi_strength == 56
    assert hub.modules == [THERMOSTAT, LINK]

    thermostat = home.modules[THERMOSTAT]
    assert thermostat.device_type == DeviceType.NTE
    assert isinstance(thermostat, modules.NTE)
    assert thermostat.device_category == DeviceCategory.climate
    assert thermostat.bridge == HUB
    assert thermostat.firmware_revision == 1002
    assert thermostat.battery_state == "full"
    assert thermostat.battery_level == 4800
    assert thermostat.boiler_status is True

    link = home.modules[LINK]
    assert link.device_type == DeviceType.NTDC
    assert isinstance(link, modules.NTDC)
    assert link.device_category is None
    assert link.bridge == HUB
    assert link.firmware_revision == 14
    assert link.boiler_status is True

    room = home.rooms[ROOM_ID]
    assert room.climate_type == DeviceType.NTE
    assert room.therm_measured_temperature == 22.4
    assert room.therm_setpoint_temperature == 23
    assert room.heating_power_request == 100


async def test_async_ntg_room_therm_set_uses_setstate(async_auth):
    """A room heated by an NTE is controlled through `setstate`.

    The legacy `setroomthermpoint` endpoint is reserved for NATherm1 and plain NRV
    rooms; the NTG line is documented as using `setstate` like the BNS.
    """
    homesdata = json.loads(load_fixture("homesdata_ntg.json"))
    homestatus = json.loads(load_fixture(f"homestatus_{HOME_ID}.json"))

    account = pyatmo.AsyncAccount(async_auth)

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(
            side_effect=[
                MockResponse(homesdata, 200),
                MockResponse(homestatus, 200),
            ],
        ),
    ):
        await account.async_update_topology()
        await account.async_update_status(HOME_ID)

    room = account.homes[HOME_ID].rooms[ROOM_ID]

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(return_value=MockResponse({"status": "ok"}, 200)),
    ) as mock_post:
        await room.async_therm_set("manual", temp=21.5)

    mock_post.assert_awaited_once_with(
        endpoint="api/setstate",
        params={
            "json": {
                "home": {
                    "id": HOME_ID,
                    "rooms": [
                        {
                            "id": ROOM_ID,
                            "therm_setpoint_mode": "manual",
                            "therm_setpoint_temperature": 21.5,
                        },
                    ],
                },
            },
        },
    )
