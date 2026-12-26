"""Tests for the debounced write of Device.set()."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from src.pymelcloud.ata_device import AtaDevice
from src.pymelcloud.atw_device import AtwDevice

from .util import build_device

TIMEOUT = 1


async def _build_device(write: AsyncMock, debounce: float = 0) -> AtaDevice:
    device_conf, client = build_device("ata_listdevice.json", "ata_get.json")
    client.set_device_state = write
    device = AtaDevice(device_conf, client, set_debounce=timedelta(seconds=debounce))
    await device.update()
    return device


async def _echo(state):
    return state


@pytest.mark.asyncio
async def test_set_raises_request_error():
    device = await _build_device(AsyncMock(side_effect=ConnectionError("down")))

    with pytest.raises(ConnectionError, match="down"):
        await asyncio.wait_for(device.set({"power": True}), TIMEOUT)


@pytest.mark.asyncio
async def test_set_raises_if_the_request_cannot_be_built():
    device = await _build_device(AsyncMock(side_effect=_echo))
    device._state = None

    with pytest.raises(AttributeError):
        await asyncio.wait_for(device.set({"power": True}), TIMEOUT)


@pytest.mark.asyncio
async def test_failed_set_does_not_block_or_leak_into_the_next():
    write = AsyncMock(side_effect=[ConnectionError("down"), {"EffectiveFlags": 0}])
    device = await _build_device(write)

    with pytest.raises(ConnectionError):
        await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)
    await asyncio.wait_for(device.set({"power": True}), TIMEOUT)

    assert write.await_count == 2
    assert write.await_args.args[0]["EffectiveFlags"] == 0x01


@pytest.mark.asyncio
async def test_merged_callers_share_one_request_and_its_error():
    write = AsyncMock(side_effect=ConnectionError("down"))
    device = await _build_device(write)

    results = await asyncio.wait_for(
        asyncio.gather(
            device.set({"power": True}),
            device.set({"fan_speed": "1"}),
            return_exceptions=True,
        ),
        TIMEOUT,
    )

    assert [type(result) for result in results] == [ConnectionError] * 2
    assert write.await_count == 1


@pytest.mark.asyncio
async def test_merged_callers_share_one_successful_request():
    write = AsyncMock(side_effect=_echo)
    device = await _build_device(write)

    await asyncio.wait_for(
        asyncio.gather(device.set({"power": True}), device.set({"fan_speed": "1"})),
        TIMEOUT,
    )

    assert write.await_count == 1
    assert write.await_args.args[0]["Power"] is True
    assert write.await_args.args[0]["SetFanSpeed"] == 1


@pytest.mark.asyncio
async def test_replaced_request_keeps_its_writes():
    started = asyncio.Event()
    states = []

    async def write(state):
        states.append(state)
        if len(states) == 1:
            started.set()
            await asyncio.Event().wait()
        return state

    device = await _build_device(AsyncMock(side_effect=write))
    device._state["Power"] = False
    first = asyncio.create_task(device.set({"power": True, "fan_speed": "2"}))
    await asyncio.wait_for(started.wait(), TIMEOUT)

    await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)
    await asyncio.wait_for(first, TIMEOUT)

    assert states[-1]["Power"] is True
    assert states[-1]["SetFanSpeed"] == 1, "the newer value wins"


@pytest.mark.asyncio
async def test_cancelled_caller_does_not_affect_the_others():
    write = AsyncMock(side_effect=_echo)
    device = await _build_device(write)

    cancelled = asyncio.create_task(device.set({"power": True}))
    other = asyncio.create_task(device.set({"fan_speed": "1"}))
    await asyncio.sleep(0)
    cancelled.cancel()

    await asyncio.wait_for(other, TIMEOUT)
    assert cancelled.cancelled()
    assert write.await_count == 1


@pytest.mark.asyncio
async def test_invalid_property_does_not_drop_a_pending_write():
    write = AsyncMock(side_effect=_echo)
    device = await _build_device(write)

    pending = asyncio.create_task(device.set({"power": True}))
    await asyncio.sleep(0)
    with pytest.raises(ValueError):
        await device.set({"bogus": 1})

    await asyncio.wait_for(pending, TIMEOUT)
    assert write.await_count == 1


@pytest.mark.asyncio
async def test_replaced_request_that_is_slow_to_cancel_leaves_nothing_behind():
    started = asyncio.Event()
    cancelled = asyncio.Event()
    unwind = asyncio.Event()
    states = []

    async def write(state):
        states.append(state)
        if len(states) == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                await unwind.wait()
        return state

    device = await _build_device(AsyncMock(side_effect=write))
    device._state["Power"] = False
    first = asyncio.create_task(device.set({"power": True}))
    await asyncio.wait_for(started.wait(), TIMEOUT)
    replaced = device._write_task

    await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)
    await asyncio.wait_for(first, TIMEOUT)
    assert states[1]["Power"] is True

    assert cancelled.is_set()
    unwind.set()
    await asyncio.wait({replaced}, timeout=TIMEOUT)
    device._state.update({"Power": False, "EffectiveFlags": 0})
    await asyncio.wait_for(device.set({"fan_speed": "2"}), TIMEOUT)
    assert states[2]["Power"] is False


@pytest.mark.parametrize("raises", [True, False])
@pytest.mark.asyncio
async def test_outcome_of_a_replaced_request_is_not_reported(raises):
    started = asyncio.Event()
    states = []

    async def write(state):
        states.append(state)
        if len(states) == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if raises:
                    raise TimeoutError from None
        return state

    device = await _build_device(AsyncMock(side_effect=write))
    first = asyncio.create_task(device.set({"power": True}))
    await asyncio.wait_for(started.wait(), TIMEOUT)

    await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)
    await asyncio.wait_for(first, TIMEOUT)

    assert len(states) == 2
    assert device._state is states[1]


@pytest.mark.asyncio
async def test_cancelled_write_task_releases_the_callers():
    device = await _build_device(AsyncMock(side_effect=_echo))
    caller = asyncio.create_task(device.set({"power": True}))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    device._write_task.cancel()

    await asyncio.wait({caller}, timeout=TIMEOUT)
    assert caller.cancelled()
    assert device._pending_writes == {}


@pytest.mark.asyncio
async def test_consecutive_sets_send_only_their_own_writes():
    write = AsyncMock(side_effect=[{"EffectiveFlags": 0}, {"EffectiveFlags": 0}])
    device = await _build_device(write)

    await asyncio.wait_for(device.set({"power": True}), TIMEOUT)
    await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)

    assert write.await_count == 2
    assert write.await_args.args[0] == {
        "EffectiveFlags": 0x08,
        "SetFanSpeed": 1,
        "HasPendingCommand": True,
    }


@pytest.mark.asyncio
async def test_calls_within_the_debounce_interval_are_merged():
    write = AsyncMock(side_effect=_echo)
    device = await _build_device(write, debounce=0.2)

    first = asyncio.create_task(device.set({"power": True}))
    await asyncio.sleep(0.02)
    write.assert_not_awaited()
    await asyncio.wait_for(device.set({"fan_speed": "1"}), TIMEOUT)
    await asyncio.wait_for(first, TIMEOUT)

    assert write.await_count == 1


@pytest.mark.asyncio
async def test_zone_setter_raises_request_error():
    device_conf, client = build_device(
        "atw_1zone_listdevice.json", "atw_1zone_get.json"
    )
    client.set_device_state = AsyncMock(side_effect=ConnectionError("down"))
    device = AtwDevice(device_conf, client, set_debounce=timedelta(0))
    await device.update()

    with pytest.raises(ConnectionError, match="down"):
        await asyncio.wait_for(device.zones[0].set_target_temperature(21), TIMEOUT)
