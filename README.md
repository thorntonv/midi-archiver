# MIDI Archiver v2

MIDI Archiver is a passive, always-on recorder for a USB MIDI piano and Raspberry
Pi. It captures raw events durably first, derives listenable sessions afterward,
and copies immutable encrypted artifacts to Backblaze B2 without putting network
availability in the recording path.

Version 2 replaces the original Spring Boot application. The legacy implementation
is preserved in [Git history at `be07832`](https://github.com/thorntonv/midi-archiver/tree/be078329f2bba231913aa8e93719d099b762a4b8).

## Current capabilities

- Checksummed, append-only raw event journal with interrupted-tail recovery.
- Monotonic performance timing plus UTC calendar timestamps.
- USB MIDI discovery, disappearance cleanup, reconnect, and proactive idle reopen.
- Correct velocity-zero note-on, held-key, damper, sostenuto, and controller state.
- Incremental session derivation with persistent cross-segment state.
- Atomic Standard MIDI file exports with collision-resistant stable identifiers.
- Password-protected LAN web library for browsing, favorites, notes, MIDI
  download, freshness-aware health, and bounded FluidSynth piano previews.
- Copy-only encrypted B2 workflow with daily SQLite snapshots.
- systemd restart, watchdog, timers, privilege separation, low-space reserve, and
  weekly integrity verification.

## Development

The core tests require only Python 3.11 or newer:

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
```

Create a demonstration library and run the web interface:

```powershell
python tools/create_demo.py
$env:PYTHONPATH = 'src'
python -m midi_archiver.web --config config.dev.toml
```

Open `http://127.0.0.1:8765`.

## Raspberry Pi installation

Use 64-bit Raspberry Pi OS Lite. See the [Pi pilot guide](docs/PI-PILOT.md)
for USB boot, SSH, and first-recording checks. From the repository checkout on
the Pi, review `config.example.toml` and run:

```sh
sudo sh deploy/install.sh
```

The recorder begins even when B2 has not yet been configured. The backup timer
reports `not_configured` and retries without affecting capture.

Read:

- [Architecture and journal recovery](docs/ARCHITECTURE.md)
- [Backblaze B2 setup and restore drill](docs/BACKBLAZE.md)
- [Operations, web access, and troubleshooting](docs/OPERATIONS.md)

## Deliberate safety choices

- The web interface has no delete operation.
- The B2 job uses copy-only semantics and immutable destinations.
- Audio previews are local derivatives, not archival source data.
- Preview duration, cache size, HTTP concurrency, and request time are bounded.
- Raw journals are never expired automatically.
- Network, web, indexing, preview, and backup work cannot block the MIDI callback.
