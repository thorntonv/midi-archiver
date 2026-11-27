# Raspberry Pi 5 pilot

The first deployment runs directly on the Raspberry Pi 5. A USB flash drive can
hold Raspberry Pi OS and the working archive for the pilot. Keep the 64 GB
microSD available if bootloader recovery is needed. Choose long-term storage
after checking the recorder with real MIDI input.

## Boot and connect

1. In Raspberry Pi Imager, choose Raspberry Pi 5, Raspberry Pi OS Lite (64-bit),
   and the intended USB flash drive. Writing the image erases that drive.
2. Set the hostname to `midi-archiver`, create a login user, and enable SSH with
   the public key from your computer. Set the time zone and configure Wi-Fi if
   you are using it. Ethernet works for initial setup.
3. Plug the imaged drive into a USB 3 port on the Pi. Leave the microSD out and
   connect the 27 W supply. USB boot requires USB mass storage in the boot order.
4. From your computer, connect with `ssh YOUR_PI_USER@midi-archiver.local`.
   If the hostname does not resolve, use the address shown by your router.
   Keep SSH on your local network.

See Raspberry Pi's [headless setup guide](https://www.raspberrypi.com/documentation/computers/getting-started.html#headless-remote-setup)
and [USB boot documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#usb-mass-storage-boot).

## Install and check the first recording

From the SSH session, run:

```sh
sudo apt update
sudo apt install git
git clone https://github.com/thorntonv/midi-archiver.git
cd midi-archiver
sudo sh deploy/install.sh
systemctl status midi-archiver-recorder
sudo journalctl -u midi-archiver-recorder -n 100 --no-pager
```

Connect the piano by USB MIDI and play a short passage that uses the sustain
pedal. Wait for the journal to seal and the indexer to run. With the default
settings, a journal segment can stay open for up to 15 minutes and the indexer
runs about once a minute. The default musical inactivity window is two minutes.

Open the library at `http://midi-archiver.local:8080` on the home network and
verify that the passage can be downloaded as a MIDI file and played as a
FluidSynth preview. See [Operations](OPERATIONS.md) for the web login, private
HTTPS access, and health checks.

Before relying on the installation for unattended capture, check a USB
disconnect and reconnect, verify that recording resumes after a Pi reboot,
and confirm that the recorder still works during a network outage. Then set up
[Backblaze B2](BACKBLAZE.md), confirm a successful backup, and restore a sample
on a separate machine.
