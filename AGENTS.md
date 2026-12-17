# Agent instructions

This file is for agents setting up the repo against a user's device. [WRITEUP.md](WRITEUP.md) holds the reverse-engineering record.

## Task

The scripts need one input the repo cannot ship: `USER_XML_HASH_DEVICE_VALUE`, which is `and_` followed by the `Settings.Secure.ANDROID_ID` of the user's Shadow Fight 2 install.

Android computes that as `HmacSHA256(<per-user secret>, <length-prefixed signing certificates>)` truncated to its first 64 bits, rendered as 16 lowercase hex digits ([Where the device value comes from](WRITEUP.md#where-the-device-value-comes-from)). Two consequences drive the whole procedure:

- A Play Store install's value cannot be read or computed from outside the app. The HMAC key is a system secret, so there is nothing to reverse. This is the OS sandbox rather than obfuscation.
- The package name is not an input. Every app signed with the same certificate on the same device and user reads the _same_ value.

`uv run sf2mod setup` pulls the save, re-signs the game using the project's certificate, and reads the value from a co-signed app. To run these steps independently, use the scripts below.

```sh
uv run pull_users_xml.py          # save first: the next step wipes the phone-side save
uv run resign_install.py          # re-sign the game's own APKs with tools/sf2mod.keystore, reinstall
uv run capture_device_value.py --write-env
```

`resign_install.py` aligns and signs the APKs already on the device using `apk_sign.py`. `capture_device_value.py` installs `tools/deviceid-reader.apk` (8 KB, same keystore), reads its `ANDROID_ID`, and uninstalls it. Setup requires `adb` and `uv`.

On Android 7 and older, `ANDROID_ID` is device-wide: `capture_device_value.py` reads it directly and no re-signing is needed.

## Unknowns to resolve first

Ask for all of these in one message:

- Host OS, and whether `adb devices` lists the device.
- The device's Android version, since API < 26 skips the re-signing entirely.
- Whether the install holds save progress worth keeping, and whether the account matters to them.

Root is not needed and changes nothing here. The user can run commands but should not be assumed to know signing or `adb`; do the work rather than handing over a checklist, and give a one-line explanation of each step before running it.

## Constraints

Pull the save before uninstalling anything. Installing a re-signed copy requires uninstalling the Play Store copy, and uninstalling deletes `/sdcard/Android/data/com.nekki.shadowfight/` along with the save. Run `uv run pull_users_xml.py` first and confirm the files are in `.local/saves/`.

Use the committed `tools/sf2mod.keystore`. The device value is derived from the signing certificate, so generating a new key silently produces a different value.

Uninstalling the game, installing the re-signed APKs, and pushing files to the device each need an explicit go-ahead. Note also that a re-signed client violates the game's terms of service and loses Play Store and in-app purchases, which matters for any account the user cares about.

Re-signing changes the device value, so the Play Store save needs a new hash. If the user wants to restore their progress, use the restore prompt in `sf2mod setup` or launch the re-signed game until it creates its own save directory, verify the new save, then push the original using `push_users_xml.py`.

Verify the value before editing any save. After the re-signed game has written a save:

```sh
uv run sf2mod verify
```

The recomputed hash must equal the pulled `users.xml.hash`. A mismatch means the value is wrong; stop there. [Verifying it end to end](WRITEUP.md#verifying-it-end-to-end) shows the check against a real install.

The device value belongs in `.env`, which is gitignored. It must not reach `.env.example`, the README, this file, or a commit message.

## Completion

Confirm the verification above passes, then hand off to the README for editing and pushing saves. Reinstalling the stock Play Store build is always an option, but the device value follows the signing certificate: going back to the Play Store copy invalidates it, and the re-signing has to be redone. Remind the user to switch USB debugging back off once they are done editing saves.
