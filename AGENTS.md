# Agent instructions

This file is written for an agent getting the repo working against a user's device. The tooling is complete except for one value that is specific to each install of the game; what follows covers how that value is obtained, what to establish with the user before starting, and what not to break along the way. [WRITEUP.md](WRITEUP.md) is the reverse-engineering record and holds the details cited below.

## Task

The scripts need one input the repo cannot ship: `USER_XML_HASH_DEVICE_VALUE`, which is `and_` followed by the `Settings.Secure.ANDROID_ID` of the user's Shadow Fight 2 install.

Android computes that as `HmacSHA256(<per-user secret>, <length-prefixed signing certificates>)` truncated to its first 64 bits, rendered as 16 lowercase hex digits ([Where the device value comes from](WRITEUP.md#where-the-device-value-comes-from)). Two consequences drive the whole procedure:

- A Play Store install's value cannot be read or computed from outside the app. The HMAC key is a system secret, so there is nothing to reverse. This is the OS sandbox rather than obfuscation.
- The package name is not an input. Every app signed with the same certificate on the same device and user reads the *same* value.

So the flow re-signs the game onto a certificate we hold, and then reads the value from a co-signed app:

```sh
uv run pull_users_xml.py          # save first: the next step wipes the phone-side save
uv run resign_install.py          # re-sign the game's own APKs with tools/sf2mod.keystore, reinstall
uv run capture_device_value.py --write-env
```

`resign_install.py` only runs `zipalign` and `apksigner` over the APKs already on the device, so nothing is decompiled or patched and nothing depends on the game version. `capture_device_value.py` installs `tools/deviceid-reader.apk` (8 KB, same keystore), reads its `ANDROID_ID`, and uninstalls it.

On Android 7 and older, `ANDROID_ID` is device-wide: `capture_device_value.py` reads it directly and no re-signing is needed.

## Unknowns to resolve first

Ask for all of these in one message:

- Host OS, and whether `adb devices` lists the device.
- Whether Android SDK build-tools are installed (`zipalign`, `apksigner`), or `ANDROID_HOME` is set. `resign_install.py` finds them itself but cannot install them.
- The device's Android version, since API < 26 skips the re-signing entirely.
- Whether the install holds save progress worth keeping, and whether the account matters to them.

Root is not needed and changes nothing here. The user can run commands but should not be assumed to know signing or `adb`; do the work rather than handing over a checklist, and give a one-line explanation of each step before running it.

## Constraints

Pull the save before uninstalling anything. Installing a re-signed copy requires uninstalling the Play Store copy, and uninstalling deletes `/sdcard/Android/data/com.nekki.shadowfight/` along with the save. Run `uv run pull_users_xml.py` first and confirm the files are in `.local/saves/`.

Use the committed `tools/sf2mod.keystore`. The device value is derived from the signing certificate, so generating a new key silently produces a different value.

Uninstalling the game, installing the re-signed APKs, and pushing files to the device each need an explicit go-ahead. Note also that a re-signed client violates the game's terms of service and loses Play Store and in-app purchases, which matters for any account the user cares about.

Re-signing changes the device value, so the hash on the save the Play Store copy wrote is no longer valid. Push the pulled save back with `push_users_xml.py` before the first launch of the re-signed game if the user wants their progress.

Verify the value before editing any save. After the re-signed game has written a save:

```sh
uv run pull_users_xml.py && uv run capture_device_value.py
```

The recomputed hash must equal the pulled `users.xml.hash`. A mismatch means the value is wrong; stop there. [Verifying it end to end](WRITEUP.md#verifying-it-end-to-end) shows the check against a real install.

The device value belongs in `.env`, which is gitignored. It must not reach `.env.example`, the README, this file, or a commit message.

## Completion

Confirm the verification above passes, then hand off to the README for editing and pushing saves. Reinstalling the stock Play Store build is always an option, but the device value follows the signing certificate: going back to the Play Store copy invalidates it, and the re-signing has to be redone. Remind the user to switch USB debugging back off once they are done editing saves.
