"""Define tests for fan module."""

from unittest.mock import AsyncMock, patch

from pyatmo import DeviceType
from pyatmo.modules.module import MeasureInterval
from tests.common import MockResponse


async def test_async_fan_NLLF(async_home):
    """Test NLLF Legrand centralized ventilation controller."""
    module_id = "12:34:56:00:01:01:01:b1"
    assert module_id in async_home.modules
    module = async_home.modules[module_id]
    assert module.device_type == DeviceType.NLLF
    assert module.power == 11
    assert module.firmware_revision == 60
    assert module.fan_speed == 1


async def test_async_fan_NLLF_energy_history(async_home):
    """NLLF retrieves its energy history like the other metered modules."""
    module = async_home.modules["12:34:56:00:01:01:01:b1"]
    assert module.historical_data is None
    assert module.sum_energy_elec == 0

    start_time = 1644048000
    measures = {
        "body": [
            {
                "beg_time": start_time + 1800,
                "step_time": 3600,
                "value": [[10], [12]],
            },
        ],
        "status": "ok",
    }
    with patch(
        "pyatmo.auth.AbstractAsyncAuth.async_post_api_request",
        AsyncMock(return_value=MockResponse(measures, 200)),
    ):
        await module.async_update_measures(
            start_time=start_time,
            end_time=start_time + 7200,
        )

    assert [entry["Wh"] for entry in module.historical_data] == [10, 12]
    assert module.sum_energy_elec == 22
    assert module.interval == MeasureInterval.HOUR
