# Architecture

MIDI Archiver v2 treats raw MIDI events as the irreplaceable source of truth.
Everything else—including session boundaries, Standard MIDI files, audio previews,
and the web catalog—is derived and may be rebuilt.

## Failure isolation

1. A MIDI callback timestamps each message with monotonic and wall clocks and puts
   it on a bounded in-memory queue. It never performs cloud or web work.
2. The journal writer appends checksummed frames and synchronizes them every 100
   milliseconds by default. Queue exhaustion is fatal and visible rather than a
   silent event drop.
3. Journal segments rotate every 15 minutes or 16 MiB. Sealing synchronizes the
   file, atomically renames it, synchronizes the directory, and creates a SHA-256
   sidecar.
4. Recovery validates every frame in an interrupted `.open` segment and truncates
   only an incomplete or corrupt tail. An unreadable header is preserved under a
   `.corrupt-*` name and cannot block new capture. Sealed segments are never modified.
5. The indexer reads only sealed segments. It persists its in-progress musical
   state so a session may safely span multiple segments.
6. The web interface reads the catalog and derived exports. It has no path into
   the capture callback or journal queue.
7. The backup timer copies immutable files. Network or B2 failure changes only
   backup health; systemd retries later.

## Session semantics

- MIDI `NOTE_ON` with velocity zero is a note release.
- Pressed keys are tracked independently per channel and note.
- Damper (CC64) and sostenuto (CC66) states prevent a session boundary.
- All Sound Off, All Notes Off, and Reset All Controllers are honored.
- A session is suggested after two minutes with no event while no key or tracked
  pedal is active.
- A six-hour event gap forces a recovered/incomplete boundary. This avoids merging
  unrelated performances after an undetected USB failure while never affecting
  the raw archive.
- MIDI clock, transport, and Active Sense bytes remain in the raw journal but do
  not extend a musical session or consume derived-session memory.
- A stale session left acoustically active by a crash is exported as incomplete
  after the six-hour safety boundary instead of remaining hidden forever.
- Device connect and disconnect markers are journaled. A disconnect immediately
  closes any active performance as incomplete, so a later reconnect cannot merge
  two improvisations.
- Session IDs derive from recorder instance, device, and event range, so repeated
  indexing does not destroy titles, notes, or favorites.

## Time

Monotonic nanoseconds preserve performance timing and are used for MIDI export.
Wall-clock nanoseconds provide calendar placement. A boot identifier and recorder
instance identifier prevent monotonic values from different boots being compared.

## Storage tree

```text
/var/lib/midi-archiver/
  journal/YYYY/MM/DD/*.mjr
  journal/YYYY/MM/DD/*.mjr.sha256
  catalog/catalog.sqlite3
  exports/midi/YYYY/MM/DD/*.mid
  exports/audio/*.wav
  snapshots/catalog-*.sqlite3
  status/*.json
```

Audio previews are reconstructible and intentionally excluded from B2 backup.
