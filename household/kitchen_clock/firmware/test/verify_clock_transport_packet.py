"""Independently decode the image command emitted by ipixel_clock_state.cpp."""

import argparse
from pathlib import Path
import struct
import zlib

from PIL import ImageChops

from verify_plain_clock_png import validate_png


def decode(packet: bytes):
    assert 15 < len(packet) <= 12 * 1024 + 15
    assert struct.unpack_from("<H", packet, 0)[0] == len(packet)
    assert packet[2:5] == bytes((2, 0, 0)), "Wrong image command/window flags"
    assert struct.unpack_from("<I", packet, 5)[0] == len(packet) - 15
    assert struct.unpack_from("<I", packet, 9)[0] == zlib.crc32(packet[15:]) & 0xFFFFFFFF
    assert packet[13:15] == bytes((0, 0)), "Image should use live slot zero"
    return validate_png(packet[15:])


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("packet", type=Path)
args = parser.parse_args()
packet = args.packet.read_bytes()
current_image = decode(packet)
packets = {suffix: Path(str(args.packet) + "." + suffix).read_bytes()
           for suffix in ("seconds", "minute", "day", "midnight-before", "midnight-after")}
images = {suffix: decode(data) for suffix, data in packets.items()}
assert packet == packets["seconds"], "Seconds-only change altered PNG/packet/CRC"
assert ImageChops.difference(current_image, images["seconds"]).getbbox() is None
minute_difference = ImageChops.difference(current_image, images["minute"])
assert minute_difference.crop((0, 0, 60, 16)).getbbox() is not None, "Minute change did not alter time"
assert minute_difference.crop((64, 0, 96, 16)).getbbox() is None, "Minute change altered calendar"
day_difference = ImageChops.difference(current_image, images["day"])
assert day_difference.crop((0, 0, 60, 16)).getbbox() is None, "Date change altered HH:MM"
assert day_difference.crop((64, 0, 96, 8)).getbbox() is not None, "Date change did not alter weekday"
assert day_difference.crop((64, 8, 96, 16)).getbbox() is not None, "Date change did not alter day number"
midnight_difference = ImageChops.difference(images["midnight-before"], images["midnight-after"])
assert midnight_difference.crop((0, 0, 60, 16)).getbbox() is not None, "Midnight did not change time"
assert midnight_difference.crop((64, 0, 96, 16)).getbbox() is not None, "Midnight did not change date"
for suffix in ("minute", "day"):
    assert packet[15:] != packets[suffix][15:] and packet[9:13] != packets[suffix][9:13]
print(f"PASS actual {len(packet)}-byte image command: LE lengths, payload CRC32, live slot zero, valid RGB8 PNG; {(len(packet) + 19) // 20} fragments")
print("PASS seconds-only equality; minute changes only time; day changes only calendar; midnight changes both")
