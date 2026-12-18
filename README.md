# SPi — Sendspin Pi

A ready-made, minimal, diskless SD card image that turns a Raspberry Pi into a
[Sendspin](https://www.sendspin-audio.com) speaker for Music Assistant. Flash
it once, put a small config file on it, plug in your DAC. Because it runs from
RAM, you can pull the power at any time without corrupting the card.

The player is [sendspin-cli](https://github.com/Sendspin/sendspin-cpp-cli), the
official C++ Sendspin player.

Inspired by [SASS](https://github.com/Tycho-MEC/SASS) by Tycho-MEC. SPi is a
fresh implementation, no code is copied from it.

> **Status: early.** The `aarch64` image is known to work on a Raspberry Pi 3
> with a HiFiBerry DAC2 HD. Other boards are untested. Expect to hit problems,
> and please report them.

## Install

1. Download the `aarch64` image from the
   [Releases](https://github.com/robertbeal/spi/releases) page. It runs on the
   Pi 3, 4, 5 and Zero 2 W. There is no 32-bit image, so the Pi 1, Zero, Zero W
   and the original Pi 2 are not supported.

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
pairing=open                # open (default) or paired
```

- **SSH** is off unless you give at least one `ssh_key`. Then you can log in as
  `root` with that key. There is no password login.
- **Pairing:** Sendspin connections are encrypted, and a server can be required
  to pair with a speaker before it may play on it. With `pairing=open` (the
  default) any Music Assistant on your network can play on the speaker, so there
  is nothing to set up. With `pairing=paired` a server has to pair first, which
  needs SSH (set an `ssh_key`). Log in and run `sendspin-cli status` to see the
  six-digit code, then enter it in the server when it asks. Once it is paired it
  stays paired, also after updates. `sendspin-cli pair-token` shows a token to
  paste into a server instead.
- **USB DACs** work with no setup. The player uses the default ALSA output, and
  converts the sample format when the DAC needs it.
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
  start. The player is one read-only file, `spi/sendspin.squashfs`.
- The only Python on the Pi is the updater, which needs nothing but the standard
  library. Music Assistant finds the speaker through Avahi (mDNS).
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

The new version then has to prove itself: the network and the player must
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

From 0.4.0 the player is sendspin-cli instead of the Python Sendspin client. The first
boot into it carries the player's identity and pairings over (`spi-migrate`), so Music
Assistant sees the same speaker with the same name, groups and volume. The old files
stay on the `SPI-DATA` partition, so going back to 0.3.x also works.

What an update does not replace is the Pi's GPU firmware (`start.elf` and friends)
and `config.txt`, which stay as flashed. And if a new version fails so early that
nothing can roll it back (it never gets as far as starting), put the card in a
computer and write the old version into `slot.txt` on `SPI-BOOT`, for example
`os_prefix=slots/0.2.0/`, if that folder is still there.

## Versions

SPi follows [semantic versioning](https://semver.org). The image bundles
sendspin-cli and Alpine Linux, so an update to either ships as a new SPi release. The
release notes list the versions inside, and so does the
`spi-release` file on the `SPI-BOOT` drive (`/etc/spi-release` on the Pi):

```ini
spi=0.4.0
sendspin_cli=1.0.1
alpine=3.25.0
kernel=6.18.66-0-rpi
arch=aarch64
```

`spi-packages.txt` next to it lists every package version.

## Building

Users never need this. The image is built inside an Alpine container of the
target architecture, so the player is built for the Pi's CPU:

```sh
podman run --rm --platform linux/arm64 -v "$PWD:/src:z" -w /src alpine:3.25 ./build.sh
```

The output is `dist/spi-<version>-<arch>.img.xz`. Use `docker` instead of
`podman` if you like (drop the `:z`, which is only for SELinux hosts). Building
on another CPU than the Pi's (an x86 PC, say) needs `qemu-user-static`. The
container tag has to match `ALPINE_VERSION` in `build.sh`, which the build
checks.

```
build.sh              builds the image, and pins the Alpine and sendspin-cli versions
overlay/              files that go into the Pi's boot configuration
  etc/apk/world         packages installed at boot
  etc/init.d/           spi-setup (applies spi.conf) and spi (runs the player)
  etc/runlevels/        which services start
  usr/local/bin/spi-run starts sendspin-cli
  usr/local/bin/spi-migrate  moves a 0.3.x player's identity to sendspin-cli
spi.conf.example      the config file users copy
overlay/usr/local/bin/spi-update   the updater, tested by tests/test_update.py
overlay/etc/spi/      the public key that updates must be signed with
renovate.json         keeps those versions up to date
release-please-*.json settings for the release automation
.github/workflows/    CI: builds and tests the image, publishes releases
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

- [Renovate](https://docs.renovatebot.com) opens a pull request when sendspin-cli
  or Alpine has a new release. CI builds and boots the image before
  you merge it. A patch update commits as `fix(deps):`, a minor one as `feat(deps):`.
- [release-please](https://github.com/googleapis/release-please) keeps a Release
  pull request open with the next version and changelog.
- Use a Conventional Commit title for pull requests, a check enforces it.
- The release job signs each update manifest with the private key in the repository
  secret `SPI_SIGNING_KEY`. Its public half is `overlay/etc/spi/allowed_signers`,
  which every image carries. Losing the secret means players cannot take updates
  until they are reflashed with a new key.
