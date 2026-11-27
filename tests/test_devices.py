from __future__ import annotations

import unittest

from midi_archiver.config import DeviceConfig
from midi_archiver.devices import DeviceSupervisor


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeBackend:
    def __init__(self) -> None:
        self.ports: list[str] = []
        self.connections: list[FakeConnection] = []
        self.callbacks = []

    def list_ports(self) -> list[str]:
        return list(self.ports)

    def open_port(self, index, callback):
        connection = FakeConnection()
        self.connections.append(connection)
        self.callbacks.append(callback)
        return connection


class DeviceSupervisorTests(unittest.TestCase):
    def test_disappeared_device_is_closed_and_reconnected(self) -> None:
        backend = FakeBackend()
        backend.ports = ["Digital Piano"]
        received = []
        lifecycle = []
        supervisor = DeviceSupervisor(
            backend,
            DeviceConfig(periodic_reopen_seconds=0),
            lambda *args: received.append(args),
            lambda *args: lifecycle.append(args),
        )
        supervisor.scan()
        self.assertEqual(1, len(supervisor.active))
        first = backend.connections[0]
        backend.callbacks[0](b"\x90\x3c\x64")
        self.assertEqual(1, len(received))

        backend.ports = []
        supervisor.scan()
        self.assertTrue(first.closed)
        self.assertEqual(0, len(supervisor.active))

        backend.ports = ["Digital Piano"]
        supervisor.scan()
        self.assertEqual(1, len(supervisor.active))
        self.assertEqual(2, len(backend.connections))
        self.assertEqual(
            ["device_connected", "device_disconnected", "device_connected"],
            [item[1] for item in lifecycle],
        )


if __name__ == "__main__":
    unittest.main()
