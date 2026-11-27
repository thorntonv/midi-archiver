from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .config import DeviceConfig


LOGGER = logging.getLogger(__name__)
MidiCallback = Callable[[str, bytes, int, int], None]
LifecycleCallback = Callable[[str, str, int, int], None]


class Connection(Protocol):
    def close(self) -> None: ...


class MidiBackend(Protocol):
    def list_ports(self) -> list[str]: ...

    def open_port(
        self, index: int, callback: Callable[[bytes], None]
    ) -> Connection: ...


class _RtMidiConnection:
    def __init__(self, midi_in: object):
        self.midi_in = midi_in

    def close(self) -> None:
        try:
            self.midi_in.cancel_callback()
        finally:
            self.midi_in.close_port()


class RtMidiBackend:
    def __init__(self) -> None:
        try:
            import rtmidi
        except ImportError as error:
            raise RuntimeError(
                "python-rtmidi is required to capture physical MIDI input"
            ) from error
        self.rtmidi = rtmidi

    def list_ports(self) -> list[str]:
        probe = self.rtmidi.MidiIn()
        try:
            return list(probe.get_ports())
        finally:
            del probe

    def open_port(
        self, index: int, callback: Callable[[bytes], None]
    ) -> Connection:
        midi_in = self.rtmidi.MidiIn()
        midi_in.ignore_types(sysex=False, timing=False, active_sense=False)

        def receive(message_and_delta: tuple[list[int], float], _data: object) -> None:
            message, _delta = message_and_delta
            callback(bytes(message))

        midi_in.set_callback(receive)
        midi_in.open_port(index)
        return _RtMidiConnection(midi_in)


@dataclass(slots=True)
class ActiveDevice:
    key: str
    device_id: str
    port_name: str
    port_index: int
    connection: Connection
    opened_monotonic_ns: int
    last_event_monotonic_ns: int


def stable_device_id(port_name: str, occurrence: int) -> str:
    normalized = " ".join(port_name.split())
    digest = hashlib.sha256(f"{normalized}\0{occurrence}".encode()).hexdigest()
    return f"midi-{digest[:20]}"


class DeviceSupervisor:
    def __init__(
        self,
        backend: MidiBackend,
        config: DeviceConfig,
        callback: MidiCallback,
        lifecycle_callback: LifecycleCallback | None = None,
    ):
        self.backend = backend
        self.config = config
        self.callback = callback
        self.lifecycle_callback = lifecycle_callback
        self.active: dict[str, ActiveDevice] = {}
        self.open_failures: dict[str, tuple[int, int]] = {}
        self.include = tuple(re.compile(value) for value in config.include)
        self.exclude = tuple(re.compile(value) for value in config.exclude)

    def _wanted(self, name: str) -> bool:
        if any(pattern.search(name) for pattern in self.exclude):
            return False
        return not self.include or any(pattern.search(name) for pattern in self.include)

    def _enumerate(self) -> list[tuple[str, str, str, int]]:
        occurrences: dict[str, int] = {}
        result: list[tuple[str, str, str, int]] = []
        for index, name in enumerate(self.backend.list_ports()):
            if not self._wanted(name):
                continue
            occurrence = occurrences.get(name, 0)
            occurrences[name] = occurrence + 1
            device_id = stable_device_id(name, occurrence)
            key = f"{name}\0{occurrence}"
            result.append((key, device_id, name, index))
        return result

    def scan(self) -> None:
        now = time.monotonic_ns()
        available = {key: (device_id, name, index) for key, device_id, name, index in self._enumerate()}
        for key in set(self.open_failures) - set(available):
            self.open_failures.pop(key, None)
        for key in set(self.active) - set(available):
            LOGGER.warning("MIDI input disappeared: %s", self.active[key].port_name)
            self._close(key)

        for key, (device_id, name, index) in available.items():
            active = self.active.get(key)
            if active is None:
                next_retry_ns, attempts = self.open_failures.get(key, (0, 0))
                if now < next_retry_ns:
                    continue
                if self._open(key, device_id, name, index):
                    self.open_failures.pop(key, None)
                else:
                    attempts += 1
                    delay_seconds = min(300, 2 ** min(attempts, 8))
                    self.open_failures[key] = (
                        now + delay_seconds * 1_000_000_000,
                        attempts,
                    )
                continue
            active.port_index = index
            reopen_age = now - active.opened_monotonic_ns
            idle_age = now - active.last_event_monotonic_ns
            if (
                self.config.periodic_reopen_seconds > 0
                and reopen_age
                >= self.config.periodic_reopen_seconds * 1_000_000_000
                and idle_age
                >= self.config.reopen_only_after_idle_seconds * 1_000_000_000
            ):
                LOGGER.info("Proactively reopening idle MIDI input: %s", name)
                self._close(key)
                if not self._open(key, device_id, name, index):
                    self.open_failures[key] = (now + 2_000_000_000, 1)

    def _open(self, key: str, device_id: str, name: str, index: int) -> bool:
        opened = time.monotonic_ns()

        def receive(data: bytes) -> None:
            active = self.active.get(key)
            monotonic_ns = time.monotonic_ns()
            if active is not None:
                active.last_event_monotonic_ns = monotonic_ns
            self.callback(device_id, data, monotonic_ns, time.time_ns())

        try:
            connection = self.backend.open_port(index, receive)
        except Exception:
            LOGGER.exception("Unable to open MIDI input: %s", name)
            return False
        self.active[key] = ActiveDevice(
            key=key,
            device_id=device_id,
            port_name=name,
            port_index=index,
            connection=connection,
            opened_monotonic_ns=opened,
            last_event_monotonic_ns=opened,
        )
        if self.lifecycle_callback is not None:
            self.lifecycle_callback(device_id, "device_connected", opened, time.time_ns())
        LOGGER.info("Capturing MIDI input: %s (%s)", name, device_id)
        return True

    def _close(self, key: str) -> None:
        device = self.active.pop(key, None)
        if device is None:
            return
        try:
            device.connection.close()
        except Exception:
            LOGGER.exception("Error while closing MIDI input: %s", device.port_name)
        finally:
            if self.lifecycle_callback is not None:
                self.lifecycle_callback(
                    device.device_id,
                    "device_disconnected",
                    time.monotonic_ns(),
                    time.time_ns(),
                )

    def close(self) -> None:
        for key in list(self.active):
            self._close(key)

    def snapshot(self) -> list[dict[str, object]]:
        return [
            {
                "device_id": device.device_id,
                "name": device.port_name,
                "port_index": device.port_index,
                "opened_monotonic_ns": device.opened_monotonic_ns,
                "last_event_monotonic_ns": device.last_event_monotonic_ns,
            }
            for device in self.active.values()
        ]
