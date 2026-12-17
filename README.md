# Shadow Fight 2 mod (2026)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

This mod unlocks all levels and equipment, and grants you unlimited money, gems, and enchantments. Android only. Verified end to end on Shadow Fight 2 `2.46.0`; nothing in the setup is tied to a particular game version.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/web-ui-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="assets/web-ui-light.png">
  <img alt="sf2mod web UI" src="assets/web-ui-light.png">
</picture>

## Background

I used to play Shadow Fight 2 a lot when I was younger and recently wanted to revisit the Titan fight without grinding through the whole game. None of the mods I found online worked on the latest version, so I tasked Claude Code with cracking the game. I gave it an Android VM and let it cook; after a lot of trial and error, it reverse-engineered the integrity checks from the obfuscated code and made me this CLI tool.

The full technical story is in [WRITEUP.md](WRITEUP.md). Essentially, editing the progress file (`users.xml`) isn't enough; the game discards any changes if the new hash doesn't match the saved hash (`users.xml.hash`). Claude figured out that the hash is computed using `users.xml` encoded a certain way, a fixed salt embedded in the APK, and a device-dependent unique ID. That last ID is tied to the app's signing certificate, so setup re-signs the game with the key in this repo and then reads the ID back off the phone. That takes one command and no root.

## Requirements

- An Android device with Shadow Fight 2 installed, plus a USB cable
- `adb` on your `PATH`, from Android Platform Tools (`brew install android-platform-tools` on macOS)
- [uv](https://docs.astral.sh/uv/), which runs the scripts and fetches Python for them
- USB debugging turned on: Settings → About phone → tap **Build number** seven times, then Developer options → **USB debugging**

Plug the phone in and confirm that `adb devices` lists it as `device`. Turn USB debugging back off when you're done editing saves, because while it is on anything with USB access can read app data and install packages.

## Setup

Run `uv run sf2mod setup`. If `.env` already verifies against your current save, setup prints `Ready` without reinstalling anything.

Otherwise, setup pulls and re-signs the game's APKs, asks before uninstalling the Play Store copy, backs up your existing progress under `.local/backups/`, and asks whether to restore it after replacement. Launch the re-signed game once and dismiss startup prompts so it writes an initial save; setup verifies the hash before restoring progress or printing `Ready`.

If setup is interrupted (for example, USB disconnects right after uninstall), keep `.local/` intact, reconnect the same device, and rerun `uv run sf2mod setup`. Pass `--reset` to discard a stale `.local/apk/setup.json` journal without touching your backups. To check the save later, run `uv run sf2mod verify` or `uv run sf2mod status`.

Worth knowing:

- Use the committed `tools/sf2mod.keystore`. The value follows the signing certificate, so a different key gives a different value.
- On Android 7 and older, `ANDROID_ID` is device-wide, so setup reads it directly and no re-signing is needed.
- A re-signed client is against the game's terms of service, and it won't have Play Store or in-app purchases. Don't do this on an account you care about.

## Web UI

Launch the local web editor (served on `127.0.0.1` with zero extra dependencies):

```sh
uv run sf2mod ui
```

The UI reads your item, set, and enchantment catalog directly from your `base.apk` (pulled during setup), lets you stage edits to currencies, level, orbs, energy, Eclipse mode, gear, mythical sets, and legal level-scaled enchantments, run the maxed preset, and restore backups. Pass `--file path/to/users.xml` to edit a local XML without a phone attached.

## Editing the save file

Edit currencies, gear, sets, or enchantments directly from the CLI:

```sh
uv run sf2mod edit --coins 500000 --gems 50000 --orbs 50000 --unlimited-energy
uv run sf2mod edit --add-set monk --equip "Keen Katana" --enchant Weapon=Bleeding --enchant Weapon=Tempest
```

Or synthesize a maxed-out save (level 52, coins, gems, orbs, all gear, Monk set equipped and enchanted, Act VII / Titan unlocked) directly on top of your own save using your installed `base.apk`:

```sh
uv run sf2mod max
```

Browse items, sets, and enchantments extracted from your APK, or check your current save and verification state:

```sh
uv run sf2mod status
uv run sf2mod catalog --search katana
uv run sf2mod catalog --sets
uv run sf2mod catalog --enchantments --slot Weapon
```

For manual editing, pull the current save files into `.local/saves/`:

```sh
uv run sf2mod pull
```

Edit `.local/saves/users.xml` manually. `examples/users.xml` is a maxed-out starting point you can use as a reference. Then push the edited save back:

```sh
uv run sf2mod push
```

`sf2mod push` (and `edit`/`max`) computes `users.xml.hash`, snapshots the phone-side save under `.local/backups/`, force-stops the app, and pushes the XML/hash pair to the main save slot. It does the same for `users_backup.xml` when a local copy exists, and mirrors `users.xml` into the backup slot when it doesn't, so each XML keeps its own hash. Pass `--mirror-main-to-backup` to force that mirroring, or `--no-pre-push-snapshot` to skip the snapshot. Launch the app manually once the push finishes.

## Restoring a backup

Backups land in `.local/backups/<timestamp>/`. Restore one with:

```sh
uv run sf2mod restore .local/backups/YYYYMMDD-HHMMSSffffff
```

## Computing the hash only

`hash_users_xml.py` writes `users.xml.hash` beside a local file, or prints it without writing:

```sh
uv run hash_users_xml.py .local/saves/users.xml
uv run hash_users_xml.py .local/saves/users.xml --print --no-write
```

## Files

- `sf2mod.py`: CLI entry point for setup, status, catalog, editing, maxed synthesis, web UI, verification, and backups
- `apk_catalog.py`: self-recovering extractor for items, sets, enchantments, and progression tables from `base.apk`
- `save_editor.py`: in-place XML inspector, patcher, and template-free maxed save synthesizer
- `web_ui.py`, `web_ui.html`: local web editor served over Python's stdlib `http.server`
- `icons/`, `assets/`: generated SVG item class icons, bundled Geist fonts, and the README screenshots
- `apk_sign.py`: ZIP alignment and APK Signature Scheme v2 signing, implemented in Python
- `resign_install.py`: re-sign the game's own APKs with `tools/sf2mod.keystore` and reinstall them
- `capture_device_value.py`: read the device value off the phone and verify it against a pulled save
- `pull_users_xml.py`: pull current save files for editing
- `push_users_xml.py`: hash and push a local edited `users.xml`
- `hash_users_xml.py`: standalone hash generator
- `tools/`: the keystore, the prebuilt reader APK and its source (`tools/deviceid-reader/build.sh` rebuilds it), and `make_icons.py`
- `.env.example`: template for the per-install device value
- `AGENTS.md`: instructions for an agent walking you through the device-ID setup (`CLAUDE.md` symlinks to it)
- `WRITEUP.md`: full reverse-engineering writeup
- `LICENSE`: MIT license
- `examples/`: a reference save file as a starting point
- `tests/`: pytest suite covering save hashing, editing, APK signing, catalog extraction, setup recovery, and the web UI. Run with `uv sync --group dev && uv run pytest`.
