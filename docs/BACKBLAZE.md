# Backblaze B2 setup and recovery

The recorder never calls Backblaze. A separate systemd timer uses rclone to copy
sealed journals, checksums, MIDI exports, quarantined crash evidence, and daily
catalog snapshots. Emergency reserve and live `.open` files are never uploaded.

## Bucket

Create a globally unique **private** B2 bucket. Enable Object Lock and choose a
governance-mode default retention period such as 90 days. Do not make the bucket
public for web playback; the local web library serves decrypted local files.

Create a bucket-scoped application key for the Pi with only the capabilities
rclone needs to list, read, and write files. Exclude file deletion, retention
changes, legal-hold changes, and governance bypass. Keep the master key and a
separate recovery key off the Pi.

## rclone

Run `sudo -u midi-archiver -H rclone config` on the Pi and create:

1. A B2 remote using the restricted application key.
2. A `crypt` remote wrapping a path inside that bucket, with standard filename
   encryption and directory-name encryption.
3. An encrypted rclone configuration file.

Set `backup.remote` in `/etc/midi-archiver/config.toml` to the crypt remote, for
example `b2crypt:midi-archiver`.

For unattended operation after reboot, put the rclone configuration password in
`/etc/midi-archiver/rclone-config-pass` and make it root-only:

```sh
sudo install -o root -g root -m 0600 /dev/null /etc/midi-archiver/rclone-config-pass
sudoedit /etc/midi-archiver/rclone-config-pass
sudo systemctl start midi-archiver-backup.service
sudo systemctl status midi-archiver-backup.service
```

The backup service reads this file through a private systemd credential. The
password is not placed in the unit environment or command line.

Until that setting is filled in, the timer records a `not_configured` status and
exits successfully; recording and the local web library continue normally.

The backup command uses `rclone copy --immutable`; it never uses `sync`, `move`,
`delete`, `purge`, `cleanup`, or `--b2-hard-delete`.

## Recovery packet

Keep these somewhere other than the Pi and B2 bucket:

- Backblaze account recovery information and MFA recovery codes.
- The B2 recovery application key.
- The encrypted rclone configuration and its configuration password.
- The rclone crypt password and custom salt.
- A copy of this repository and the restore procedure below.

Without the crypt password and salt, encrypted objects cannot be restored.

## Restore drill

On a clean computer with rclone configured, restore the irreplaceable journals
and the catalog snapshots. MIDI and WAV files are deliberately rebuilt locally:

```sh
rclone copy b2crypt:midi-archiver/journal ./restore/journal
rclone copy b2crypt:midi-archiver/snapshots ./restore/snapshots
rclone copy b2crypt:midi-archiver/quarantine ./restore/quarantine
```

Copy the newest snapshot into `./restore/catalog/catalog.sqlite3` if annotations,
favorites, and titles should be retained. Point a temporary configuration at
`./restore`, then replay every raw journal so paths and unfinished state are
rebuilt for the new location:

```sh
mkdir -p ./restore/catalog
cp "$(ls -1 ./restore/snapshots/catalog-*.sqlite3 | tail -1)" \
  ./restore/catalog/catalog.sqlite3
midi-archiver-index --config ./restore-config.toml --rebuild
midi-archiver-verify --config ./restore-config.toml
```

If no snapshot is available, omit the `cp`; indexing reconstructs the catalog
and MIDI exports from the raw journals, but user-entered annotations will be
absent. Open several restored `.mid` files. Perform this drill at installation,
after credential changes, and at least annually.
