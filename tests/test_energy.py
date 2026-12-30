"""Define tests for energy module."""

import asyncio
import datetime as dt
import json
from unittest.mock import patch

import anyio
import pytest
import time_machine

from pyatmo import ApiError, ApiHomeReachabilityError, DeviceType
from pyatmo.modules.module import EnergyHistoryMixin, MeasureInterval
from tests.common import MockResponse


async def test_async_energy_NLPC(async_home):
    """Test Legrand / BTicino connected energy meter module."""
    module_id = "12:34:56:00:00:a1:4c:da"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NLPC
    assert module.power == 476


@time_machine.travel(dt.datetime(2022, 2, 12, 7, 59, 49))
async def test_historical_data_retrieval(async_account):
    """Test retrieval of historical measurements."""
    home_id = "91763b24c43d3e344f424e8b"
    await async_account.async_update_events(home_id=home_id)
    home = async_account.homes[home_id]

    module_id = "12:34:56:00:00:a1:4c:da"
    assert module_id in home.modules
    module = home.modules[module_id]
    assert module.device_type == DeviceType.NLPC

    await async_account.async_update_measures(home_id=home_id, module_id=module_id)
    # changed the reference here as start and stop data was not calculated in the spirit of the netatmo api where their time data is in the fact representing the "middle" of the range and not the begining
    assert module.historical_data[0] == {
        "Wh": 197,
        "duration": 60,
        "endTime": "2022-02-05T08:59:49Z",
        "endTimeUnix": 1644051589,
        "energyMode": ["basic"],
        "WhPerModes": [197],
        "startTime": "2022-02-05T07:59:50Z",
        "startTimeUnix": 1644047989,
    }
    assert module.historical_data[-1] == {
        "Wh": 259,
        "duration": 60,
        "endTime": "2022-02-12T07:59:49Z",
        "endTimeUnix": 1644652789,
        "energyMode": ["basic"],
        "WhPerModes": [259],
        "startTime": "2022-02-12T06:59:50Z",
        "startTimeUnix": 1644649189,
    }
    assert len(module.historical_data) == 168


@time_machine.travel(dt.datetime(2024, 7, 24, 22, 00, 10))
async def test_historical_data_retrieval_multi(async_account_multi):
    """Test retrieval of historical measurements."""
    home_id = "aaaaaaaaaaabbbbbbbbbbccc"

    home = async_account_multi.homes[home_id]

    module_id = "98:76:54:32:10:00:00:69"
    assert module_id in home.modules
    module = home.modules[module_id]
    assert module.device_type == DeviceType.NLPC

    strt = int(dt.datetime.fromisoformat("2024-07-24 00:00:00").timestamp())
    end_time = int(dt.datetime.fromisoformat("2024-07-24 22:27:00").timestamp())

    await async_account_multi.async_update_measures(
        home_id=home_id,
        module_id=module_id,
        interval=MeasureInterval.HALF_HOUR,
        start_time=strt,
        end_time=end_time,
    )
    assert isinstance(module, EnergyHistoryMixin)

    assert module.historical_data is not None

    assert module.historical_data[0] == {
        "Wh": 20,
        "duration": 30,
        "endTime": "2024-07-23T22:30:00Z",
        "endTimeUnix": 1721773800,
        "energyMode": ["basic"],
        "WhPerModes": [20],
        "startTime": "2024-07-23T22:00:01Z",
        "startTimeUnix": 1721772000,
    }
    assert module.historical_data[17] == {
        "Wh": 710,
        "WhPerModes": [498, 212],
        "duration": 30,
        "endTime": "2024-07-24T07:00:00Z",
        "endTimeUnix": 1721804400,
        "energyMode": ["basic", "peak"],
        "startTime": "2024-07-24T06:30:01Z",
        "startTimeUnix": 1721802600,
    }

    assert module.historical_data[-1] == {
        "Wh": 16,
        "WhPerModes": [16],
        "duration": 30,
        "endTime": "2024-07-24T17:30:00Z",
        "endTimeUnix": 1721842200,
        "energyMode": ["peak"],
        "startTime": "2024-07-24T17:00:01Z",
        "startTimeUnix": 1721840400,
    }

    assert len(module.historical_data) == 39
    assert module.sum_energy_elec == 17547
    assert module.sum_energy_elec_off_peak == 4290
    assert module.sum_energy_elec_peak == 10177


@patch("pyatmo.auth.AbstractAsyncAuth.async_post_api_request")
async def test_disconnected_main_bridge(mock_home_status, async_account_multi):
    """Test retrieval of historical measurements."""
    home_id = "aaaaaaaaaaabbbbbbbbbbccc"

    async with await anyio.open_file(
        "fixtures/home_multi_status_error_disconnected.json",
        encoding="utf-8",
    ) as json_file:
        content = await json_file.read()
        home_status_fixture = json.loads(content)
    mock_home_status_resp = MockResponse(home_status_fixture, 200)
    mock_home_status.return_value = mock_home_status_resp

    with pytest.raises(ApiHomeReachabilityError):
        await async_account_multi.async_update_status(home_id)


async def test_gateway_energy_history(async_home):
    """The gateway is asked for its own measures, as device and as module."""
    gateway = next(
        module
        for module in async_home.modules.values()
        if module.device_type == DeviceType.NLG
    )
    assert isinstance(gateway, EnergyHistoryMixin)
    body = [{"beg_time": 1800, "step_time": 3600, "value": [[None, 100], [None, 250]]}]

    with patch.object(
        async_home.auth,
        "async_post_api_request",
        return_value=MockResponse({"body": body}, 200),
    ) as request:
        await gateway.async_update_measures(start_time=0, end_time=7200)

    params = request.call_args.kwargs["params"]
    assert params["device_id"] == gateway.entity_id
    assert params["module_id"] == gateway.entity_id
    assert [item["Wh"] for item in gateway.historical_data] == [100, 250]
    assert gateway.sum_energy_elec == 350
    assert "_measures_lock" not in gateway.features


async def test_energy_read_without_bridge_names_the_module(async_home):
    """A module with no bridge, such as the main NLE, is asked as its own device."""
    module = next(
        module
        for module in async_home.modules.values()
        if module.device_type == DeviceType.NLE and module.bridge is None
    )
    body = [{"beg_time": 1800, "step_time": 3600, "value": [[100, None]]}]

    with patch.object(
        async_home.auth,
        "async_post_api_request",
        return_value=MockResponse({"body": body}, 200),
    ) as request:
        await module.async_update_measures(start_time=0, end_time=3600)

    params = request.call_args.kwargs["params"]
    assert params["device_id"] == module.entity_id
    assert params["module_id"] == module.entity_id


async def test_empty_answer_clears_history(async_home):
    """An answer without values leaves no readings of the range before it."""
    gateway = next(
        module
        for module in async_home.modules.values()
        if module.device_type == DeviceType.NLG
    )
    full = [{"beg_time": 1800, "step_time": 3600, "value": [[None, 100]]}]

    for body, expected in ((full, 1), ([], 0)):
        with patch.object(
            async_home.auth,
            "async_post_api_request",
            return_value=MockResponse({"body": body}, 200),
        ):
            await gateway.async_update_measures(start_time=0, end_time=3600)
        assert len(gateway.historical_data) == expected


async def test_overlapping_reads_keep_the_newer_one(async_home):
    """An older read that answers late does not replace a newer one."""
    gateway = next(
        module
        for module in async_home.modules.values()
        if module.device_type == DeviceType.NLG
    )
    release_older = asyncio.Event()

    async def answer(*_, params, **__):
        if params["date_begin"] == 0:
            await release_older.wait()
        value = 100 if params["date_begin"] == 0 else 250
        body = [{"beg_time": params["date_begin"] + 1800, "value": [[value]]}]
        return MockResponse({"body": body}, 200)

    with patch.object(async_home.auth, "async_post_api_request", side_effect=answer):
        older = asyncio.create_task(
            gateway.async_update_measures(start_time=0, end_time=3600)
        )
        newer = asyncio.create_task(
            gateway.async_update_measures(start_time=3600, end_time=7200)
        )
        for _ in range(10):
            await asyncio.sleep(0)
        release_older.set()
        await asyncio.gather(older, newer)

    assert (gateway.start_time, gateway.end_time) == (3600, 7200)
    assert [item["Wh"] for item in gateway.historical_data] == [250]
    assert gateway.sum_energy_elec == 250


async def test_failed_read_keeps_the_old_range(async_home):
    """A read that fails does not relabel the readings it left in place."""
    gateway = next(
        module
        for module in async_home.modules.values()
        if module.device_type == DeviceType.NLG
    )
    body = [{"beg_time": 1800, "step_time": 3600, "value": [[100]]}]
    with patch.object(
        async_home.auth,
        "async_post_api_request",
        return_value=MockResponse({"body": body}, 200),
    ):
        await gateway.async_update_measures(start_time=0, end_time=3600)

    for bad in ({}, {"body": [{"value": [[5]]}]}):
        with (
            patch.object(
                async_home.auth,
                "async_post_api_request",
                return_value=MockResponse(bad, 200),
            ),
            pytest.raises(ApiError),
        ):
            await gateway.async_update_measures(start_time=3600, end_time=7200)

        assert (gateway.start_time, gateway.end_time) == (0, 3600)
        assert [item["Wh"] for item in gateway.historical_data] == [100]
        assert gateway.sum_energy_elec == 100
