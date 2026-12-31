"""Define tests for shutter module."""

import json
import logging
from unittest.mock import AsyncMock, patch

import anyio

from pyatmo import DeviceType
from pyatmo.modules.device_types import DEVICE_CATEGORY_MAP, DeviceCategory
from tests.common import MockResponse, load_fixture


async def test_async_shutter_NBR(async_home):
    """Test NLP Bubendorf iDiamant roller shutter."""
    module_id = "0009999992"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NBR
    assert module.firmware_revision == 16
    assert module.current_position == 0
    assert module.can_set_target_position is True
    assert module.can_report_position is True
    assert module.can_move_to_preferred_position is True


async def test_async_shutter_Z3V(async_home):
    """Test NLG Legrand roller shutter 3rd party."""
    module_id = "12:34:56:80:00:c3:69:3d"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.Z3V
    assert module.firmware_revision == 16
    assert module.current_position == 0
    assert module.can_set_target_position is True
    assert module.can_report_position is True
    assert module.can_move_to_preferred_position is True


async def test_async_shutter_NBO(async_home):
    """Test NBO Bubendorf iDiamant roller shutter."""
    module_id = "0009999993"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NBO
    assert module.firmware_revision == 22
    assert module.current_position == 0
    assert module.can_set_target_position is True
    assert module.can_report_position is True
    assert module.can_move_to_preferred_position is True


async def test_async_shutters(async_home):
    """Test basic shutter functionality."""
    room_id = "3688132631"
    assert room_id in async_home.rooms

    module_id = "0009999992"
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NBR

    async with await anyio.open_file(
        "fixtures/status_ok.json",
        encoding="utf-8",
    ) as json_file:
        response = json.loads(await json_file.read())

    def gen_json_data(position):
        return {
            "json": {
                "home": {
                    "id": "91763b24c43d3e344f424e8b",
                    "modules": [
                        {
                            "bridge": "12:34:56:30:d5:d4",
                            "id": module_id,
                            "target_position": position,
                        },
                    ],
                },
            },
        }

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(return_value=MockResponse(response, 200)),
    ) as mock_resp:
        assert await module.async_open()
        mock_resp.assert_awaited_with(
            params=gen_json_data(100),
            endpoint="api/setstate",
        )

        assert await module.async_close()
        mock_resp.assert_awaited_with(
            params=gen_json_data(0),
            endpoint="api/setstate",
        )

        assert await module.async_stop()
        mock_resp.assert_awaited_with(
            params=gen_json_data(-1),
            endpoint="api/setstate",
        )

        assert await module.async_move_to_preferred_position()
        mock_resp.assert_awaited_with(
            params=gen_json_data(-2),
            endpoint="api/setstate",
        )

        assert await module.async_set_target_position(47)
        mock_resp.assert_awaited_with(
            params=gen_json_data(47),
            endpoint="api/setstate",
        )

        assert await module.async_set_target_position(-10)
        mock_resp.assert_awaited_with(
            params=gen_json_data(-1),
            endpoint="api/setstate",
        )

        assert await module.async_set_target_position(101)
        mock_resp.assert_awaited_with(
            params=gen_json_data(100),
            endpoint="api/setstate",
        )


async def test_async_shutter_returns_false_on_setstate_body_errors(async_home, caplog):
    """Test shutter command with setstate body errors."""
    module_id = "0009999992"
    module = async_home.modules[module_id]

    response = {
        "status": "ok",
        "body": {
            "home": {"id": "91763b24c43d3e344f424e8b"},
            "errors": [{"code": 9, "id": module_id}],
        },
    }

    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(return_value=MockResponse(response, 200)),
    ) as mock_resp:
        with caplog.at_level(logging.WARNING, logger="pyatmo.home"):
            assert not await module.async_open()
        mock_resp.assert_awaited_with(
            params={
                "json": {
                    "home": {
                        "id": "91763b24c43d3e344f424e8b",
                        "modules": [
                            {
                                "bridge": "12:34:56:30:d5:d4",
                                "id": module_id,
                                "target_position": 100,
                            },
                        ],
                    },
                },
            },
            endpoint="api/setstate",
        )
        assert len(caplog.records) == 1
        record = caplog.records[0]
        assert record.msg == (
            "Set state response for home %s contains errors: status=%r errors=%r"
        )
        assert record.args == (
            "91763b24c43d3e344f424e8b",
            "ok",
            response["body"]["errors"],
        )


async def test_async_shutter_NLIV_is_not_dropped(async_account, caplog):
    """A Legrand NLIV shutter switch in the topology becomes a shutter module.

    The type used to be missing, so pyatmo logged "NLIV device is unknown" and
    dropped the module.
    """
    home_id = "91763b24c43d3e344f424e8b"
    module_id = "12:34:56:00:01:01:01:c1"
    homesdata = json.loads(load_fixture("homesdata.json"))
    home = next(h for h in homesdata["body"]["homes"] if h["id"] == home_id)
    home["modules"].append(
        {
            "id": module_id,
            "type": "NLIV",
            "name": "NLIV",
            "setup_date": 1673019934,
            "room_id": "1002003001",
            "bridge": "12:34:56:80:60:40",
            "appliance_type": "rolling_shutter",
        },
    )

    with (
        caplog.at_level(logging.WARNING),
        patch(
            "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
            AsyncMock(return_value=MockResponse(homesdata, 200)),
        ),
    ):
        await async_account.async_update_topology()

    assert "NLIV device is unknown" not in caplog.text
    module = async_account.homes[home_id].modules[module_id]
    assert module.device_type == DeviceType.NLIV
    assert module.device_category == DeviceCategory.shutter


def test_nbs_shutter_device_category():
    """Test that Bubendorff swing shutters are categorized as shutters."""
    assert DEVICE_CATEGORY_MAP.get(DeviceType.NBS) == DeviceCategory.shutter
