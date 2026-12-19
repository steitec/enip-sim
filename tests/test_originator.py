"""The Class 1 originator: open_io from Python, the bench and the CLI (0.2.0)."""
from __future__ import annotations

import struct

import pytest

from enip_sim.bench import Bench
from enip_sim.cli import main
from enip_sim.client import ForwardOpenError
from enip_sim.originator import IOConnection


@pytest.fixture
def block():
    bench = Bench.single("io-block")
    bench.start(port=0)
    yield bench
    bench.stop()


@pytest.fixture
def drive():
    bench = Bench.from_dict({"profile": "drive", "model": {"accel_time": 0.5}})
    bench.start(port=0)
    yield bench
    bench.stop()


def test_open_io_against_io_block_loopback(block):
    with block.client() as client:
        with client.open_io(output_instance=101, input_instance=100, config_instance=102,
                            output_size=2, input_size=2, rpi_ms=20) as io:
            assert isinstance(io, IOConnection)
            io.set_outputs(b"\x55\xaa")
            io.run()
            assert io.wait_for_inputs(lambda data: data == b"\x55\xaa") == b"\x55\xaa"
            assert io.packets_received > 0 and io.last_input_time is not None


def test_open_io_drive_ramps(drive):
    with drive.open_io(rpi_ms=20) as io:
        io.set_outputs(struct.pack("<HH", 0x0001, 250))          # run forward, 25.0 Hz
        io.run()
        io.wait_for_inputs(lambda d: struct.unpack("<HH", d)[1] > 50, timeout=3.0)


def test_open_io_idle_does_not_start_the_drive(drive):
    with drive.open_io(rpi_ms=20) as io:
        io.set_outputs(struct.pack("<HH", 0x0001, 250))
        io.idle()
        io.wait_for_inputs(lambda d: d is not None)
        assert struct.unpack("<HH", drive.device.model.output) == (0, 0)


def test_open_io_rejected_raises_with_extended_status(block):
    with block.client() as client:
        with pytest.raises(ForwardOpenError) as caught:
            client.open_io(output_instance=101, input_instance=100, config_instance=102,
                           output_size=3, input_size=2)
    assert caught.value.extended == 0x0109
    assert "0x0109" in str(caught.value)


def test_open_io_input_only(block):
    with block.open_io(rpi_ms=20, input_only=True) as io:
        io.wait_for_inputs(lambda d: d is not None)
        assert not block.device.owned_output


def test_open_io_large_forward_open(block):
    with block.open_io(rpi_ms=20, large=True) as io:
        io.wait_for_inputs(lambda d: d is not None)


def test_close_sends_forward_close(block):
    io = block.open_io(rpi_ms=20)
    io.wait_for_inputs(lambda d: d is not None)
    io.close()
    assert block.device.owned_output is False
    assert all(not c.is_io for c in block._server.connections.connections.values())


def test_bench_open_io_defaults(block):
    with block.open_io() as io:
        assert io.rpi_ms == 50
        assert io.wait_for_inputs(lambda d: d is not None) == b"\x00\x00"


def test_bench_open_io_without_io_points():
    bench = Bench.single("generic-adapter")
    bench.start(port=0)
    try:
        with pytest.raises(ValueError):
            bench.open_io()
    finally:
        bench.stop()


def test_cli_io_prints_inputs(block, capsys):
    code = main(["io", "--port", str(block.port), "--profile", "io-block", "--out", "a55a",
                 "--rpi", "20", "--seconds", "1.5"])
    out = capsys.readouterr().out
    assert code == 0
    assert "a55a" in out


def test_cli_io_decodes_drive_status(drive, capsys):
    code = main(["io", "--port", str(drive.port), "--out", "0100fa00", "--rpi", "20",
                 "--seconds", "2"])
    out = capsys.readouterr().out
    assert code == 0
    assert "running" in out


def test_cli_io_rejection_exits_1(block, capsys):
    code = main(["io", "--port", str(block.port), "--profile", "io-block", "--rpi", "5",
                 "--seconds", "0.2"])
    assert code == 1
    assert "0x0111" in capsys.readouterr().err


def test_cli_serve_parser_has_io_port():
    from enip_sim.cli import build_parser
    args = build_parser().parse_args(["serve", "io-block", "--io-port", "0"])
    assert args.io_port == 0


def test_cli_io_into_a_closed_pipe_ends_cleanly(block):
    """`enip-sim io ... | head -1`: no traceback, and the connection is closed."""
    import subprocess
    import sys
    import time
    proc = subprocess.Popen(
        [sys.executable, "-m", "enip_sim", "io", "--port", str(block.port),
         "--profile", "io-block", "--out", "a55a", "--rpi", "100", "--seconds", "30"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.stdout.readline()                 # like head -1: one line, then gone
    proc.stdout.close()
    start = time.monotonic()
    stderr = proc.stderr.read().decode()
    proc.stderr.close()
    code = proc.wait(timeout=10)
    assert time.monotonic() - start < 5    # stops at once, not after --seconds
    assert "Traceback" not in stderr and "BrokenPipe" not in stderr, stderr
    assert code == 0
    # gone through Forward_Close; the RPI-based timeout (16 x 100 ms) has not run out yet
    assert block._server.connections.connections == {}


def test_receive_survives_connection_reset(block, monkeypatch):
    """Windows reports an ICMP port unreachable on the next recvfrom (WSAECONNRESET):
    the receive thread must keep going, not end for good."""
    import socket
    import types
    from enip_sim import originator

    class ResettingSocket(socket.socket):
        resets = 0

        def recvfrom(self, *args):
            if ResettingSocket.resets == 0:
                ResettingSocket.resets += 1
                raise ConnectionResetError(10054, "connection reset by peer")
            return super().recvfrom(*args)
    monkeypatch.setattr(originator, "socket", types.SimpleNamespace(
        socket=ResettingSocket, AF_INET=socket.AF_INET, SOCK_DGRAM=socket.SOCK_DGRAM,
        timeout=socket.timeout))
    with block.open_io(rpi_ms=20) as io:
        assert io.wait_for_inputs(lambda d: d is not None) is not None
    assert ResettingSocket.resets == 1


def lan_address() -> str:
    """This machine's address on a non-loopback interface (connect sends no packet)."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("no network interface besides loopback")
        return probe.getsockname()[0]


def test_originator_listens_only_on_the_address_of_its_tcp_session():
    """Not on every interface: T->O comes to the address the device sees as TCP peer."""
    from enip_sim import profile as prof
    from enip_sim.client import EnipClient
    from enip_sim.server import Server
    address = lan_address()
    server = Server(prof.build_device("io-block"), host=address, port=0, io_port=0)
    port = server.start()
    try:
        with EnipClient(address, port) as client:
            with client.open_io(output_instance=101, input_instance=100, config_instance=102,
                                output_size=2, input_size=2, rpi_ms=20) as io:
                assert io._sock.getsockname()[0] == address
                io.wait_for_inputs(lambda data: data is not None)
    finally:
        server.stop()


def test_loopback_originator_hears_a_device_in_a_container(block):
    """Through a published Docker port the device sees the bridge address as the peer of
    a connection to 127.0.0.1, so its T->O data arrives on that interface."""
    import socket
    from enip_sim.io import encode_io_packet
    address = lan_address()
    with block.open_io(rpi_ms=20) as io, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as device:
        block.inject("connection_timeout")                # only the packet below counts
        packet = encode_io_packet(io.to_cid, 1, 1, b"\x12\x34", run=None)
        device.sendto(packet, (address, io._sock.getsockname()[1]))
        io.wait_for_inputs(lambda data: data == b"\x12\x34")


def test_originator_sends_to_the_address_its_tcp_session_reached(block):
    """A host name can resolve to several addresses; O->T must go to the device the
    TCP session is with, not to whatever the name resolves to next."""
    with block.client() as client:
        client.host = "name.invalid"
        with client.open_io(output_instance=101, input_instance=100, config_instance=102,
                            output_size=2, input_size=2, rpi_ms=20) as io:
            io.set_outputs(b"\x55\xaa")
            io.run()
            assert io.wait_for_inputs(lambda data: data == b"\x55\xaa") == b"\x55\xaa"


def test_open_io_over_ipv6():
    import socket
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback here")
    from enip_sim import profile as prof
    from enip_sim.client import EnipClient
    from enip_sim.server import Server
    server = Server(prof.build_device("io-block"), host="::1", port=0, io_port=0)
    port = server.start()
    try:
        with EnipClient("::1", port) as client:
            with client.open_io(output_instance=101, input_instance=100, config_instance=102,
                                output_size=2, input_size=2, rpi_ms=20) as io:
                io.set_outputs(b"\x55\xaa")
                io.run()
                io.wait_for_inputs(lambda data: data == b"\x55\xaa")
    finally:
        server.stop()


def test_open_io_on_a_closed_client_says_not_connected():
    from enip_sim.client import EnipClient
    with pytest.raises(ConnectionError, match="not connected"):
        EnipClient("127.0.0.1", 1).open_io(output_instance=101, input_instance=100,
                                           config_instance=102, output_size=2, input_size=2)
