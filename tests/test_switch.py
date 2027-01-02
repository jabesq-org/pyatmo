"""Define tests for switch module."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from pyatmo import DeviceType, modules
from pyatmo.home import Home
from pyatmo.modules.device_types import DEVICE_CATEGORY_MAP, DeviceCategory
from pyatmo.modules.module import DimmableMixin, ShutterMixin, SwitchMixin
from tests.common import MockResponse, load_fixture


async def test_async_switch_NLP(async_home):
    """Test NLP Legrand plug."""
    module_id = "12:34:56:80:00:12:ac:f2"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NLP
    assert module.firmware_revision == 62
    assert module.on
    assert module.power == 0


@pytest.mark.parametrize(
    ("module_id", "device_type", "battery_state", "battery_level"),
    [
        ("12:34:56:80:00:c3:69:3c", DeviceType.NLT, "full", 3300),
        ("12:34:56:80:00:c3:69:3e", DeviceType.NLD, "medium", 2500),
    ],
)
async def test_legrand_remote_battery(
    async_home, module_id, device_type, battery_state, battery_level
):
    """NLT and NLD remotes keep the battery data /homestatus reports."""
    module = async_home.modules[module_id]
    assert module.device_type == device_type
    assert module.battery_state == battery_state
    assert module.battery_level == battery_level
    assert "battery" in module.features


async def test_legrand_nlt_device_category(async_home):
    """The NLT wireless remote is categorized as a remote."""
    module = async_home.modules["12:34:56:80:00:c3:69:3c"]
    assert module.device_type == DeviceType.NLT
    assert module.device_category == DeviceCategory.remote


async def test_offload_meters(async_home):
    """offload_meters (smart-shedder ids) are parsed on offload modules."""
    module = async_home.modules["12:34:56:80:00:12:ac:f2"]
    assert module.offload_meters == ["98:76:54:32:10:ab"]


async def test_offload_meters_absent(async_home):
    """offload_meters is None when the field is absent from the response."""
    module = async_home.modules["12:34:56:00:01:01:01:b7"]
    assert module.offload_meters is None


async def test_offload_meters_empty(async_home):
    """offload_meters is an empty list when the API reports no shedders."""
    module = async_home.modules["12:34:56:80:60:40"]
    assert module.offload_meters == []


async def test_async_switch_NLF(async_home):
    """Test NLF Legrand dimmer."""
    module_id = "00:11:22:33:00:11:45:fe"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NLF
    assert module.firmware_revision == 57
    assert module.on is False
    assert module.brightness == 63
    assert module.power == 0


async def test_async_switch_NLIS(async_home):
    """Test NLIS Legrand module."""
    module_id = "12:34:56:00:01:01:01:b6"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_category is None
    assert module.reachable is True
    module_id = "12:34:56:00:01:01:01:b6#1"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_category == DeviceCategory.switch
    # The API reports `reachable` only on the parent entry, so the gangs
    # inherit it. See home-assistant/core#178403.
    assert module.reachable is True
    module_id = "12:34:56:00:01:01:01:b6#2"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_category == DeviceCategory.switch
    assert module.reachable is True


async def test_async_switch_NLIS_single_gang_is_exposed(async_home):
    """A single-gang NLIS has no # suffix but is still a switch."""
    module_id = "12:34:56:00:01:01:01:ff"
    room_id = next(iter(async_home.rooms))
    module = async_home.get_module(
        {
            "id": module_id,
            "type": "NLIS",
            "name": "Single-gang switch",
            "room_id": room_id,
            "bridge": "12:34:56:80:00:12:ac:f2",
        }
    )

    assert module.is_sub_module is False
    assert module.room_id == room_id
    assert module.device_category == DeviceCategory.switch

    with patch.object(
        async_home, "async_set_state", AsyncMock(return_value=True)
    ) as set_state:
        assert await module.async_on() is True
    set_state.assert_awaited_once_with(
        {
            "modules": [
                {"id": module_id, "on": True, "bridge": "12:34:56:80:00:12:ac:f2"}
            ]
        }
    )


@pytest.mark.parametrize("via_status", [False, True], ids=["topology", "status"])
async def test_async_switch_NLIS_category_follows_room_assignment(
    async_auth, via_status
):
    """Expose an existing single-gang NLIS once it reports a room."""
    raw_module = {"id": "single-gang", "type": "NLIS"}
    home = Home(async_auth, {"id": "home", "modules": [raw_module]})
    module = home.modules["single-gang"]
    assert module.device_category is None

    with_room = {**raw_module, "room_id": "room"}
    if via_status:
        await home.update({"home": {"modules": [with_room]}})
    else:
        home.update_topology({"modules": [with_room]})

    assert home.modules["single-gang"] is module
    assert module.room_id == "room"
    assert module.device_category == DeviceCategory.switch

    await home.update({"home": {"modules": [raw_module]}})
    assert module.device_category == DeviceCategory.switch

    home.update_topology({"modules": [{**raw_module, "room_id": None}]})
    assert module.device_category is None


async def test_async_switch_NLIS_follows_parent_unreachable(async_account):
    """NLIS gangs report unreachable once the parent module does."""
    home_id = "91763b24c43d3e344f424e8b"
    await async_account.async_update_status(home_id)
    home = async_account.homes[home_id]

    parent_id = "12:34:56:00:01:01:01:b6"
    assert home.modules[f"{parent_id}#1"].reachable is True

    homestatus = json.loads(load_fixture("homestatus_91763b24c43d3e344f424e8b.json"))
    for raw_module in homestatus["body"]["home"]["modules"]:
        if raw_module["id"] == parent_id:
            raw_module["reachable"] = False

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(return_value=MockResponse(homestatus, 200)),
    ):
        await async_account.async_update_status(home_id)

    assert home.modules[parent_id].reachable is False
    assert home.modules[f"{parent_id}#1"].reachable is False
    assert home.modules[f"{parent_id}#2"].reachable is False


async def test_async_switch_NLIS_reachable_again_after_bridge_error(
    async_account_multi,
):
    """NLIS gangs recover once their bridge stops being reported in errors[].

    The Legrand gateway of the multi home lists the `#`-suffixed gangs in
    `modules_bridged`, and the gangs themselves never report `reachable`. An
    error on the bridge must therefore not pin them unreachable for good.
    See home-assistant/core#178403.
    """
    home_id = "aaaaaaaaaaabbbbbbbbbbccc"
    bridge_id = "aa:aa:aa:aa:aa:aa"
    parent_id = "98:76:54:32:10:00:00:24"
    gang_ids = [f"{parent_id}#1", f"{parent_id}#2"]
    home = async_account_multi.homes[home_id]
    # The gangs are bridged children of the gateway, not only of their parent.
    assert set(gang_ids) <= set(home.modules[bridge_id].modules)

    # The gangs report their own state, but never `reachable`.
    gang_status = [
        {"id": gang_id, "type": "NLIS", "on": True, "power": 0} for gang_id in gang_ids
    ]
    healthy = {
        "status": "ok",
        "body": {
            "home": {
                "id": home_id,
                "modules": [
                    {"id": bridge_id, "type": "NLG", "reachable": True},
                    {"id": parent_id, "type": "NLIS", "reachable": True},
                    *gang_status,
                ],
            },
        },
    }
    outage = {
        "status": "ok",
        "body": {
            "home": {"id": home_id, "modules": gang_status},
            "errors": [{"code": 3, "id": bridge_id}],
        },
    }

    async def poll(payload):
        with patch(
            "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
            AsyncMock(return_value=MockResponse(payload, 200)),
        ):
            await async_account_multi.async_update_status(home_id)

    await poll(healthy)
    assert [home.modules[gang_id].reachable for gang_id in gang_ids] == [True, True]

    await poll(outage)
    assert home.modules[bridge_id].reachable is False
    assert home.modules[parent_id].reachable is False
    assert [home.modules[gang_id].reachable for gang_id in gang_ids] == [False, False]

    await poll(healthy)
    assert home.modules[bridge_id].reachable is True
    assert home.modules[parent_id].reachable is True
    assert [home.modules[gang_id].reachable for gang_id in gang_ids] == [True, True]


@pytest.mark.parametrize(
    ("category", "mixin"),
    [
        (DeviceCategory.switch, SwitchMixin),
        (DeviceCategory.dimmer, DimmableMixin),
        (DeviceCategory.shutter, ShutterMixin),
    ],
)
def test_device_category_matches_module_class(category, mixin):
    """A device type in a category has the attributes that category needs.

    Home Assistant creates a switch, light or cover entity from the category
    and reads `on`, `brightness` or `current_position` from the module, so a
    remote control listed as a switch (NLDD) failed with AttributeError
    (home-assistant/core#180076).
    """
    mismatched = [
        device_type
        for device_type, device_category in DEVICE_CATEGORY_MAP.items()
        if device_category == category
        and not issubclass(getattr(modules, device_type.value), mixin)
    ]
    assert mismatched == []
