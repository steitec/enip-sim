"""CIP objects: attribute access and the standard services."""
from __future__ import annotations

import struct

from enip_sim import cip
from enip_sim import objects as obj


def make_identity():
    return obj.identity_object(vendor_id=0x004B, device_type=0x02, product_code=0x1234,
                               major=2, minor=7, status=0x0030, serial=0x12345678,
                               product_name="enip-sim drive")


def test_get_attribute_single_uint():
    identity = make_identity()
    status, data, _ = identity.service(cip.GET_ATTRIBUTE_SINGLE,
                                       cip.decode_path(cip.encode_path(0x01, 1, 1)), b"")
    assert status == cip.SUCCESS
    assert data == bytes.fromhex("4b00")   # vendor id 0x004B, little-endian UINT


def test_get_attribute_single_short_string():
    identity = make_identity()
    status, data, _ = identity.service(cip.GET_ATTRIBUTE_SINGLE,
                                       cip.decode_path(cip.encode_path(0x01, 1, 7)), b"")
    assert status == cip.SUCCESS
    assert data == bytes([len("enip-sim drive")]) + b"enip-sim drive"


def test_get_attribute_single_unknown_attribute():
    identity = make_identity()
    status, data, _ = identity.service(cip.GET_ATTRIBUTE_SINGLE,
                                       cip.decode_path(cip.encode_path(0x01, 1, 99)), b"")
    assert status == cip.ATTRIBUTE_NOT_SUPPORTED
    assert data == b""


def test_get_attributes_all_identity_order():
    identity = make_identity()
    status, data, _ = identity.service(cip.GET_ATTRIBUTES_ALL,
                                       cip.decode_path(cip.encode_path(0x01, 1)), b"")
    assert status == cip.SUCCESS
    expected = (bytes.fromhex("4b00")         # vendor id
                + bytes.fromhex("0200")       # device type
                + bytes.fromhex("3412")       # product code
                + bytes([2, 7])               # revision major, minor
                + bytes.fromhex("3000")       # status
                + bytes.fromhex("78563412")   # serial
                + bytes([len("enip-sim drive")]) + b"enip-sim drive")
    assert data == expected


def test_set_attribute_single_read_only_is_refused():
    identity = make_identity()
    status, _, _ = identity.service(cip.SET_ATTRIBUTE_SINGLE,
                                    cip.decode_path(cip.encode_path(0x01, 1, 1)),
                                    bytes.fromhex("ffff"))
    assert status == cip.ATTRIBUTE_NOT_SETTABLE


def test_service_not_supported():
    identity = make_identity()
    status, _, _ = identity.service(0x42,
                                    cip.decode_path(cip.encode_path(0x01, 1)), b"")
    assert status == cip.SERVICE_NOT_SUPPORTED


def test_assembly_get_and_set():
    assembly = obj.assembly_object(instance=100, size=4)
    status, _, _ = assembly.service(cip.SET_ATTRIBUTE_SINGLE,
                                    cip.decode_path(cip.encode_path(0x04, 100, 3)),
                                    b"\x01\x02\x03\x04")
    assert status == cip.SUCCESS
    status, data, _ = assembly.service(cip.GET_ATTRIBUTE_SINGLE,
                                       cip.decode_path(cip.encode_path(0x04, 100, 3)), b"")
    assert status == cip.SUCCESS
    assert data == b"\x01\x02\x03\x04"


def test_assembly_rejects_wrong_size_write():
    assembly = obj.assembly_object(instance=100, size=4)
    status, _, _ = assembly.service(cip.SET_ATTRIBUTE_SINGLE,
                                    cip.decode_path(cip.encode_path(0x04, 100, 3)),
                                    b"\x01\x02")
    assert status == cip.NOT_ENOUGH_DATA


def attribute_list(obj_, *ids, count=None, tail=b""):
    count = len(ids) if count is None else count
    request = struct.pack(f"<{len(ids) + 1}H", count, *ids) + tail
    return obj_.service(cip.GET_ATTRIBUTE_LIST,
                        cip.decode_path(cip.encode_path(obj_.class_id, obj_.instance)), request)


def test_get_attribute_list_answers_in_the_requested_order():
    status, data, _ = attribute_list(make_identity(), 7, 1)
    assert status == cip.SUCCESS
    assert data == (bytes.fromhex("0200")                         # two attributes
                    + bytes.fromhex("07000000") + b"\x0eenip-sim drive"
                    + bytes.fromhex("01000000") + bytes.fromhex("4b00"))


def test_get_attribute_list_reports_an_unknown_attribute_and_still_reads_the_rest():
    status, data, _ = attribute_list(make_identity(), 99, 1)
    assert status == 0x0A                                         # attribute list error
    assert data == bytes.fromhex("0200" "63001400" "01000000" "4b00")


def test_get_attribute_list_rejects_a_short_request():
    assert attribute_list(make_identity(), 1, count=2)[0] == cip.NOT_ENOUGH_DATA
    identity = make_identity()
    path = cip.decode_path(cip.encode_path(0x01, 1))
    assert identity.service(cip.GET_ATTRIBUTE_LIST, path, b"\x01")[0] == cip.NOT_ENOUGH_DATA


def test_get_attribute_list_ignores_trailing_data():
    """pycomm3 appends its route path to an unconnected request by default."""
    status, data, _ = attribute_list(make_identity(), 1, tail=b"\x01\x00\x20\x02")
    assert (status, data) == (cip.SUCCESS, bytes.fromhex("0100" "01000000" "4b00"))
