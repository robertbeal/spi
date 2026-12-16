# SPi — Sendspin Pi

A ready-made, minimal, diskless SD card image that turns a Raspberry Pi into a
[Sendspin](https://www.sendspin-audio.com) speaker for Music Assistant. Flash
it once, put a small config file on it, plug in your DAC. Because it runs from
RAM, you can pull the power at any time without corrupting the card.

Inspired by [SASS](https://github.com/Tycho-MEC/SASS) by Tycho-MEC. SPi is a
fresh implementation, no code is copied from it.

> **Status: early.** The `aarch64` image is known to work on a Raspberry Pi 3
> with a HiFiBerry DAC2 HD. Other boards and the `armv7` image are untested.
> Expect to hit problems, and please report them.

## Install

1. Download the image for your Pi from the
   [Releases](https://github.com/robertbeal/spi/releases) page:

   | Image     | Boards                                  |
   |-----------|-----------------------------------------|
   | `aarch64` | Pi 3, 4, 5, Zero 2 W (recommended)      |
   | `armv7`   | Pi 2, Pi 3 (32-bit)                     |

2. Flash it to an SD card.
   - **Raspberry Pi Imager** ("Use custom") or **balenaEtcher**: pick the
     `.img.xz` file as it is.
   - **dd** (Linux, macOS):
     `xzcat spi-*.img.xz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync`
     (check the device with `lsblk` first, on macOS use `/dev/rdiskN`).
3. Take the card out and put it back in your computer. A drive called
   `SPI-BOOT` appears. Copy `spi.conf.example` on it to `spi.conf` and edit it.
4. Put the card in the Pi, plug in your USB DAC, power on. The player appears in
   Music Assistant as `SPi xxxx`.

To change a setting later, put the card back in a computer and edit `spi.conf`.

## Configure

`spi.conf` is a plain text file, one `key=value` per line:

```ini
name=Living Room            # name shown in Music Assistant
wifi_ssid=MyNetwork         # leave out to use Ethernet
wifi_password=MyPassword
wifi_country=GB
ssh_key=ssh-ed25519 AAAA... you@laptop
```

- **SSH** is off unless you give at least one `ssh_key`. Then you can log in as
  `root` with that key. There is no password login.
- **USB DACs** work with no setup.
- **I2S DAC HATs:** put a file called `usercfg.txt` on the `SPI-BOOT` drive with
  the overlay line for your HAT, for example `dtoverlay=hifiberry-dacplus`
  (DAC+ / DAC2 Pro) or `dtoverlay=hifiberry-dacplushd` (DAC2 HD).

Boot from an SD card: the kernel command line names the card as `mmcblk0`.
Pi 1 and Zero (v1) are not supported. ESP32 boards do not need SPi, use
ESPHome's [sendspin component](https://esphome.io/components/sendspin).

## How it works

- Built on Alpine Linux in **diskless** mode: the system runs from RAM and the
  SD card is only read, except while an update is installed, so pulling the power
  cannot corrupt it.
- Everything is installed from the card at boot, so it needs no internet to
  start. Sendspin and its Python libraries are one read-only file,
  `spi/sendspin.squashfs`.
- The boot partition holds whole systems side by side (`slots/<version>/`), so an
  update never overwrites the one that is running.
- `spi.conf` is read on every boot, so there is nothing to save.
- A small `SPI-DATA` partition keeps the player's pairing identity, settings and
  SSH host key between reboots.

## Updates

A running player updates itself. Every 12 hours it looks for a newer SPi release on
GitHub, downloads it into a spare slot on the SD card, and checks that every file
matches the checksums in a manifest signed by the SPi release key. It waits for the
music to stop, then switches over and restarts.

The new version then has to prove itself: the network and the Sendspin player must
come up and stay up for 30 seconds. If they do not, or if it keeps failing to start,
the player goes back to the old version and never tries that one again. Otherwise
the old version is deleted to make room for the next update.

```ini
auto_update=on          # on (default), notify (only log it), off
auto_update_level=major # major (default, every release), minor, patch
```

`spi-update status` shows what is running, `spi-update check` looks for a release,
and `spi-update install` installs one right away. Over SSH, `cat /var/lib/spi/update.log`
shows what happened.

What an update does not replace is the Pi's GPU firmware (`start.elf` and friends)
and `config.txt`, which stay as flashed. And if a new version fails so early that
nothing can roll it back (it never gets as far as starting), put the card in a
computer and write the old version into `slot.txt` on `SPI-BOOT`, for example
`os_prefix=slots/0.2.0/`, if that folder is still there.

## Versions

SPi follows [semantic versioning](https://semver.org). The image bundles
Sendspin and Alpine Linux, so an update to either ships as a new SPi release. The
release notes list the versions inside, and so does the
`spi-release` file on the `SPI-BOOT` drive (`/etc/spi-release` on the Pi):

```ini
spi=0.2.0
sendspin=9.1.0
alpine=3.25.0
kernel=6.18.66-0-rpi
arch=aarch64
```

`spi-packages.txt` next to it lists every package version.

## Building

Users never need this. The image is built inside an Alpine container of the
target architecture, so the Python libraries are built for the Pi's CPU:

```sh
podman run --rm --platform linux/arm64  -v "$PWD:/src:z" -w /src alpine:3.25 ./build.sh
podman run --rm --platform linux/arm/v7 -v "$PWD:/src:z" -w /src alpine:3.25 ./build.sh
```

The output is `dist/spi-<version>-<arch>.img.xz`. Use `docker` instead of
`podman` if you like (drop the `:z`, which is only for SELinux hosts). Building
for another CPU than your own needs `qemu-user-static`. The container tag has to
match `ALPINE_VERSION` in `build.sh`, which the build checks.

```
build.sh              builds the image, and pins the Alpine and Sendspin versions
overlay/              files that go into the Pi's boot configuration
  etc/apk/world         packages installed at boot
  etc/init.d/           spi-setup (applies spi.conf) and spi (runs Sendspin)
  etc/runlevels/        which services start
  usr/local/bin/spi-run starts the Sendspin daemon
spi.conf.example      the config file users copy
overlay/usr/local/bin/spi-update   the updater, tested by tests/test_update.py
overlay/etc/spi/      the public key that updates must be signed with
renovate.json         keeps those two versions up to date
release-please-*.json settings for the release automation
.github/workflows/    CI: builds and tests both images, publishes releases
```

## Releasing

The next version is worked out from the commit messages, which follow
[Conventional Commits](https://www.conventionalcommits.org):

| Commit                       | Next version |
|------------------------------|--------------|
| `fix:`                       | patch        |
| `feat:`                      | minor        |
| `feat!:` or `BREAKING CHANGE`| major        |
| `docs:`, `ci:`, `test:`, ... | no release   |

Until 1.0, a breaking change bumps the minor version.

- [Renovate](https://docs.renovatebot.com) opens a pull request when Sendspin or
  Alpine has a new release. CI builds and boots the image before you merge it. A
  patch update commits as `fix(deps):`, a minor one as `feat(deps):`.
- [release-please](https://github.com/googleapis/release-please) keeps a Release
  pull request open with the next version and changelog.
- Use a Conventional Commit title for pull requests, a check enforces it.
- The release job signs each update manifest with the private key in the repository
  secret `SPI_SIGNING_KEY`. Its public half is `overlay/etc/spi/allowed_signers`,
  which every image carries. Losing the secret means players cannot take updates
  until they are reflashed with a new key.
