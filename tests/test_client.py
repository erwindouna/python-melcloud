"""Client tests."""
import pytest
from unittest.mock import AsyncMock, Mock, patch
from aiohttp import ClientResponseError, ClientSession
from pymelcloud.client import Client


@pytest.mark.asyncio
async def test_fetch_energy_report_ignores_403():
    session = Mock(spec=ClientSession)
    cm = AsyncMock()
    session.post.return_value = cm

    resp = Mock()
    cm.__aenter__.return_value = resp

    request_info = Mock()
    request_info.real_url = "https://example.test/EnergyCost/Report"

    resp.raise_for_status.side_effect = ClientResponseError(
        request_info=request_info,
        history=(),
        status=403,
        message="Forbidden",
    )

    client = Client(token="dummy", session=session)

    class DummyDevice:
        device_id = 123

    device = DummyDevice()
    result = await client.fetch_energy_report(device)
    assert result is None


@pytest.mark.asyncio
async def test_fetch_device_units_ignores_403():
    session = Mock(spec=ClientSession)
    cm = AsyncMock()
    session.post.return_value = cm

    resp = Mock()
    cm.__aenter__.return_value = resp

    request_info = Mock()
    request_info.real_url = "https://example.test/Device/ListDeviceUnits"

    resp.raise_for_status.side_effect = ClientResponseError(
        request_info=request_info,
        history=(),
        status=403,
        message="Forbidden",
    )

    client = Client(token="dummy", session=session)

    class DummyDevice:
        device_id = 123

    device = DummyDevice()
    result = await client.fetch_device_units(device)
    assert result is None


def _energy_report_client(status: int) -> Client:
    """Return a client whose energy report request fails with the given status."""
    session = Mock(spec=ClientSession)
    cm = AsyncMock()
    session.post.return_value = cm

    resp = Mock()
    cm.__aenter__.return_value = resp

    request_info = Mock()
    request_info.real_url = "https://example.test/EnergyCost/Report"

    resp.raise_for_status.side_effect = ClientResponseError(
        request_info=request_info,
        history=(),
        status=status,
        message="Error",
    )
    return Client(token="dummy", session=session)


class _DummyDevice:
    device_id = 123


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 503])
async def test_fetch_energy_report_ignores_server_errors(status: int) -> None:
    """MELCloud answers 500 for devices without a report, such as ERV units."""
    client = _energy_report_client(status)
    assert await client.fetch_energy_report(_DummyDevice()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429])
async def test_fetch_energy_report_raises_client_errors(status: int) -> None:
    """Auth and rate limit errors still reach the caller."""
    client = _energy_report_client(status)
    with pytest.raises(ClientResponseError):
        await client.fetch_energy_report(_DummyDevice())
