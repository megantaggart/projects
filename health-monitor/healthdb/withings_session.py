"""NAS-first Body+ setup completion. No cloud, profile replacement or deletion.

Protocol reference: https://github.com/totruok/openwithings/blob/main/docs/protocol.md
"""

import asyncio
import inspect
import struct
import time


async def mark(checkpoint, stage):
    result = checkpoint(stage)
    if inspect.isawaitable(result):
        await result


def frame(command, payload=b""):
    return b"\x01" + struct.pack(">HH", command, len(payload)) + payload


def tlv(kind, value=b""):
    return struct.pack(">HH", kind, len(value)) + value


def unpack_tlvs(frames):
    result = []
    for raw in frames:
        if len(raw) < 5 or raw[0] != 1 or len(raw) != 5 + int.from_bytes(raw[3:5], "big"):
            raise ValueError("Incomplete WPP frame")
        position = 5
        while position < len(raw):
            if position + 4 > len(raw):
                raise ValueError("Incomplete TLV header")
            kind, size = struct.unpack(">HH", raw[position:position + 4])
            position += 4
            value = raw[position:position + size]
            if len(value) != size:
                raise ValueError("Incomplete TLV value")
            result.append((kind, value))
            position += size
    return result


class WPPExchange:
    def __init__(self, client, characteristic, queue):
        self.client, self.characteristic, self.queue = client, characteristic, queue

    async def __call__(self, command, payload=b"", *, total=12, optional=False, response_command=None):
        while not self.queue.empty():
            self.queue.get_nowait()
        packet = frame(command, payload)
        for offset in range(0, len(packet), 20):
            await asyncio.wait_for(self.client.write_gatt_char(
                self.characteristic, packet[offset:offset + 20], response=True), 8)
        result = []
        deadline = asyncio.get_running_loop().time() + total
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                raw = await asyncio.wait_for(self.queue.get(), min(remaining, 1.5 if result else total))
            except TimeoutError:
                break
            reply = int.from_bytes(raw[1:3], "big") & 0x3fff
            if reply == 256:
                raise RuntimeError("Scale rejected WPP command")
            if reply != (command if response_command is None else response_command):
                continue
            result.append(raw)
            if any(kind == 256 for kind, _ in unpack_tlvs([raw])):
                break
        if not result and not optional:
            raise TimeoutError("No reply to WPP command")
        return result


def stored_status(frames):
    values = dict(unpack_tlvs(frames))
    raw = values.get(277)
    if raw is None or len(raw) != 7:
        raise ValueError("Stored measurement status missing or invalid")
    count, oldest, wifi = struct.unpack(">hib", raw)
    if count < 0 or wifi not in (0, 1):
        raise ValueError("Unrecognised stored measurement status")
    return {"count": count, "oldest_device_time": oldest, "wifi_configured": wifi}


async def capture_stored(exchange, record, checkpoint):
    await mark(checkpoint, "reading_stored_status")
    state = stored_status(await exchange(271, tlv(276, b"\x00\x00")))
    record["stored_status_before"] = state
    if state["count"]:
        await mark(checkpoint, "preserving_stored_measurements")
        frames = await exchange(271, tlv(276, b"\x01\x00"), total=45)
        record["stored_capture_frames"] = [raw.hex() for raw in frames]
        values = unpack_tlvs(frames)
        if not any(kind == 256 for kind, _ in values):
            raise ValueError("Stored measurement list did not finish")
        metadata = [value for kind, value in values if kind == 278]
        if not metadata:
            raise ValueError("Nonempty stored measurement list has no measurement metadata")
        record["buffered_measurements_expected"] = state["count"]
        record["buffered_measurements_received"] = len(set(metadata))
        if len(metadata) != len(set(metadata)) or len(set(metadata)) < state["count"]:
            await mark(checkpoint, "incomplete_buffered_capture_preserved")
            raise ValueError("Stored measurement list is incomplete or duplicated; sync acknowledgement withheld")
    # This call writes+fsyncs the complete raw capture on NAS. A failure stops
    # before clock changes or any successful-sync acknowledgement.
    record["capture_saved_before_clock_sync"] = True
    record["buffered_capture_complete"] = True
    await mark(checkpoint, "stored_measurements_preserved")
    record["buffered_capture_durable"] = True
    return state


async def finish_setup(exchange, record, checkpoint, provision_key=None):
    state = await capture_stored(exchange, record, checkpoint)
    if provision_key is not None:
        await provision_key()
    if state["wifi_configured"]:
        await mark(checkpoint, "selecting_bluetooth_only")
        await exchange(265, tlv(270, b"\x00"))
        after = stored_status(await exchange(271, tlv(276, b"\x00\x00")))
        record["stored_status_after_wifi_change"] = after
        if after["wifi_configured"] != 0:
            raise RuntimeError("Bluetooth-only mode was not confirmed")
    record["wifi_disabled_confirmed"] = True
    await mark(checkpoint, "setting_device_clock")
    now = int(time.time())
    await exchange(1281, tlv(1281, struct.pack(">IiIi", now, 0, 0, 0)))
    record["clock_sync"] = {"utc_epoch": now, "offset_seconds": 0}
    await mark(checkpoint, "capture_durable_before_acknowledgement")
    await exchange(277)
    await mark(checkpoint, "confirming_setup")
    await exchange(275)
    record["setup_acknowledged"] = True
    await mark(checkpoint, "closing_session")
    try:
        await exchange(272, total=3, optional=True)
    except Exception:
        # The scale may close immediately after accepting setup completion.
        record["peer_closed_after_setup"] = True
    record["status"] = "setup_complete"


async def capture_measurements(exchange, record, checkpoint):
    state = await capture_stored(exchange, record, checkpoint)
    if state["wifi_configured"] != 0:
        raise RuntimeError("Bluetooth-only mode must be confirmed before normal sync")
    await mark(checkpoint, "capture_durable_before_acknowledgement")
    await exchange(277)
    await mark(checkpoint, "closing_session")
    try:
        await exchange(272, total=3, optional=True)
    except Exception:
        record["peer_closed_after_capture"] = True
    record["status"] = "capture_complete"
