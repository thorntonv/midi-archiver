# Operations

## Local access

Give the Pi a DHCP reservation and hostname `midi-archiver`. With Avahi running,
the library should be available on the home network at:

```text
http://midi-archiver.local:8080
```

The installer creates a unique web password and prints it once. The username is
`midi`; the password remains in `/etc/midi-archiver/web-password` and can be
viewed locally by an administrator. Browser authentication blocks casual direct
access, but direct LAN HTTP does not encrypt the password or recordings. Use the
Tailscale HTTPS option below when the LAN itself is not fully trusted.

Do not forward port 8080 through the router.

## Preferred encrypted access

Install Tailscale on the Pi and personal devices, then proxy the local service:

```sh
sudo tailscale serve --bg 8080
```

This adds private HTTPS access without changing the recorder or exposing the B2
bucket. Recording and LAN access continue if Tailscale is unavailable.

## Health

The web header and `/api/health` report recorder, indexer, and backup status.
Useful service checks include:

```sh
systemctl status midi-archiver-recorder
systemctl list-timers 'midi-archiver-*'
journalctl -u midi-archiver-recorder --since today
```

The recorder releases a physically allocated 128 MiB emergency reserve when the filesystem
crosses the configured low-space threshold. It never automatically deletes raw
recordings. Low space is a critical operator condition.

Recorder status updates are non-durable and rate-limited to reduce flash wear.
Configure journald globally with a bounded `SystemMaxUse` appropriate to the boot
device. Application logs contain operational facts, not individual MIDI messages.

## Preview sound

The web interface renders WAV previews on demand with FluidSynth. Change the
configured SoundFont to select a different piano. Preview rendering runs at low
CPU and I/O priority and is reconstructible; failure never affects capture.
Individual previews and the total WAV cache are bounded. Old WAV previews may be
discarded automatically and recreated later; raw journals are never deleted.
