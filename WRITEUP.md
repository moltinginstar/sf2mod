# How the save hash was reverse-engineered

How Shadow Fight 2's `users.xml.hash` algorithm was recovered from the obfuscated binary, and where the per-install device value in it comes from. [AGENTS.md](AGENTS.md) is the operating guide that cites this record.

## Target

Shadow Fight 2 stores save data under:

```text
/sdcard/Android/data/com.nekki.shadowfight/files/userdata/
```

The relevant files are:

```text
users.xml
users.xml.hash
users_backup.xml
users_backup.xml.hash
```

The app rejects edited saves unless the XML and hash match. It may also restore from `users_backup.xml`, so a successful patch should update both the main and backup pairs.

## Early hypotheses

The first guesses were ordinary checksum variants:

- MD5 of raw `users.xml` bytes.
- MD5 of normalized XML.
- MD5 using Android secure `ANDROID_ID`.
- MD5 using Unity `SystemInfo.deviceUniqueIdentifier`, which is often `MD5(ANDROID_ID)` on Android.

Those did not reproduce the known `.hash` file.

The important clue was that the hash was not just a file checksum. It depended on a game-specific device/install value and a hidden constant suffix.

## Runtime instrumentation

The device was not rooted, so normal Frida attach failed with the typical jailed-Android limitation. The workaround was Frida Gadget:

1. Pull/decode the APK.
2. Add `libfrida-gadget.so` to the app.
3. Add a Gadget config.
4. Patch Java smali so the app calls:

   ```java
   System.loadLibrary("frida-gadget");
   ```

5. Rebuild, align, sign, and install the patched APK.

The first Gadget build used `on_load: wait`, which was useful for guaranteed early attachment but made the app appear stuck until Frida attached. Later, a non-blocking config was used:

```json
{
  "interaction": {
    "type": "listen",
    "address": "127.0.0.1",
    "port": 27042,
    "on_load": "resume"
  }
}
```

With ADB forwarding:

```sh
adb forward tcp:27042 tcp:27042
```

Frida could attach with:

```sh
nix shell nixpkgs#frida-tools -c frida -H 127.0.0.1:27042 -n Gadget -l hook.js -q
```

## Finding the hash function

On the older APK, IL2CPP metadata/dumps identified the relevant method:

```text
KFAGHDHIEEB.NKMOAHLBEJM(string input, string salt)
RVA: 0xBB3414
```

A Frida hook was attached to that native method. The hook decoded IL2CPP strings from native pointers and printed:

- input string
- salt string
- return value

That revealed the actual algorithm:

```text
first = MD5(UTF8(input)).hexdigest().upper()

if salt is not null:
    result = MD5(UTF8(first + salt)).hexdigest().upper()
else:
    result = first
```

For `users.xml`, the input was not the raw file bytes. The app loaded the XML as a .NET `XmlDocument` and hashed:

```text
XmlDocument.OuterXml
```

That matters because formatting whitespace is removed and empty tags serialize like:

```xml
<Tag />
```

not:

```xml
<Tag/>
```

## Salt discovery

The runtime hook captured this save salt:

```text
a1b2c3d4e5f6a7bcom.nekki.shadowfightwqO+Qchj|r*QXg7o_KNmLYvpGHdSwqxwlQI2vy618KaD^Pwt-h3H8*uJ
```

The app also separately hashed this string with no salt:

```text
and_a1b2c3d4e5f6a7b
```

So the game-facing device value was:

```text
and_a1b2c3d4e5f6a7b
```

For the save salt, the `and_` prefix is stripped:

```text
a1b2c3d4e5f6a7b
```

The salt format is:

```text
<device value without and_ prefix>
+ com.nekki.shadowfight
+ wqO+Qchj|r*QXg7o_KNmLYvpGHdSwqxwlQI2vy618KaD^Pwt-h3H8*uJ
```

The constant suffix is:

```text
wqO+Qchj|r*QXg7o_KNmLYvpGHdSwqxwlQI2vy618KaD^Pwt-h3H8*uJ
```

`ANDROID_ID` and `MD5(ANDROID_ID)` were tested and did not match this value, so it was written off as a private install identifier. That conclusion was wrong, and [Where the device value comes from](#where-the-device-value-comes-from) explains why: the `ANDROID_ID` being compared against was the one `adb shell` sees, which is not the one the game sees.

## Implementing the hash script

The standalone script `hash_users_xml.py` reproduces the game behavior:

1. Decode the XML file as `utf-8-sig`, which drops a leading UTF-8 BOM.
2. Trim every physical line with `strip()`.
3. Join the trimmed lines with no separator.
4. Compute MD5 of that UTF-8 text.
5. Build the salt from the device value, package name, and constant suffix.
6. Compute second-stage MD5.
7. Write `<xml filename>.hash`.

The core logic is:

```python
normalized = "".join(line.strip() for line in xml_path.read_text(encoding="utf-8-sig").splitlines())
first = md5_hex(normalized.encode("utf-8"))
digest = md5_hex((first + salt).encode("utf-8"))
```

## Why the old attempts failed

Several attempts still produced “game data might be corrupted” even after the hash algorithm was known. The causes were:

- Mixing a `users.xml` from one app run/install with a stale hash from another.
- Patching only `users.xml` and not `users_backup.xml`.
- Using an old save format against a newer app version.
- Using huge values that may trigger logical validation even if the checksum is correct.
- Installing an old APK that then hit the game’s update gate.

The biggest practical fix was to stop using old sample saves. Pull the current save from the currently installed app, patch that, then push both main and backup pairs.

## Moving to the latest version

The old APK became unplayable because it showed an update prompt. The solution was to repeat the instrumentation on the latest Play Store APK.

The latest install was split:

```text
base.apk
split_config.arm64_v8a.apk
```

The base APK contained Java/dex and assets. The arm64 split contained native libraries, including:

```text
lib/arm64-v8a/libil2cpp.so
lib/arm64-v8a/libunity.so
```

The latest launcher activity was:

```text
com.nekki.utils.activity.FCMNekkiUnityPlayerActivity
```

The base APK was decoded and patched by adding a static initializer to that class:

```smali
.method static constructor <clinit>()V
    .locals 1

    const-string v0, "frida-gadget"

    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V

    return-void
.end method
```

The arm64 split could not be rebuilt cleanly with apktool because its modern split manifest used attributes that apktool/aapt rejected. Instead, the original split APK was copied, old signatures were removed, and Gadget files were injected directly:

```text
lib/arm64-v8a/libfrida-gadget.so
lib/arm64-v8a/libfrida-gadget.config.so
```

Both base and split were then zipaligned, signed with the same local key, and installed together:

```sh
adb install-multiple --no-incremental base.apk split_config.arm64_v8a.apk
```

Because the Play Store signature differs from the local signing key, the Play Store copy had to be uninstalled before installing the patched copy.

## Latest version confirmation

On Shadow Fight 2 `2.42.1`, the current save was pulled:

```text
.local/saves/users.xml
.local/saves/users.xml.hash
```

The phone hash was:

```text
C4AC451852F1D60D09BB899374A11329
```

Running the local script with the same device value:

```sh
uv run hash_users_xml.py .local/saves/users.xml \
  --device-value and_a1b2c3d4e5f6a7b \
  --print \
  --no-write
```

produced exactly:

```text
C4AC451852F1D60D09BB899374A11329
```

That confirmed the device value and hash procedure still worked on the latest version.

## Successful Patch

The latest `users.xml` had:

```xml
<Warrior ... Money="0" Bonus="9" ...>
```

A controlled patch changed it to:

```xml
<Warrior ... Money="500000" Bonus="50000" ...>
```

The generated hash was:

```text
704C8BB894CA7E9406FB23621C7C67F2
```

The patched XML/hash were pushed to both:

```text
users.xml
users.xml.hash
users_backup.xml
users_backup.xml.hash
```

The app accepted the save.

## Where the device value comes from

Frida answered _what_ the value is but not _what produces it_, which left every user of this repo repeating the instrumentation. The shape of the captured value was the clue: `and_` followed by exactly 16 lowercase hex digits. That rules out Unity's `SystemInfo.deviceUniqueIdentifier`, which on Android is documented as the MD5 of `ANDROID_ID` and so would be 32 hex digits. It is the exact shape of `Settings.Secure.ANDROID_ID` itself, with an `and_` prefix the game adds.

AOSP's `SettingsProvider.generateSsaidLocked` shows how that value is produced:

```java
m = Mac.getInstance("HmacSHA256");
m.init(new SecretKeySpec(keyBytes, m.getAlgorithm()));   // per-user random key, 16 or 32 bytes
for (int i = 0; i < callingPkg.signatures.length; i++) { // signing certificates only
  byte[] sig = callingPkg.signatures[i].toByteArray();
  m.update(getLengthPrefix(sig), 0, 4);
  m.update(sig);
}
final String ssaid = HexEncoding.encodeToString(m.doFinal(), false).substring(0, 16);
```

Two facts follow, and between them they replace the whole Frida procedure:

1. **A Play Store install's value cannot be computed.** The HMAC key is a random secret in the system's ssaid table, readable only by the system. There is no algorithm to recover. This is the OS sandbox rather than obfuscation. It also explains the failed early test: since Android 8.0 the value is scoped per signing key, so `adb shell settings get secure android_id` returns the shell's value, and the value captured under Frida belonged to the repackaged, self-signed build rather than to the Play Store one.
2. **The package name is not an input.** Only the signing certificates are. Every app signed with the same certificate on the same device and user reads the _same_ `ANDROID_ID`.

Fact 2 is the lever. Re-signing the game's own APKs, which are unchanged apart from the signature blocks, moves the install onto a certificate we hold, and any other app signed with that certificate then reports the value the game sees. `resign_install.py` handles the alignment and v2 re-signing in Python via `apk_sign.py`; `capture_device_value.py` reads the value from `tools/deviceid-reader.apk`, an 8 KB app signed with the same keystore. That path needs no runtime instrumentation and does not depend on the game version.

The old procedure's fragility is worth spelling out by contrast: it needed the obfuscated method name and its RVA, both of which move with every game update.

## Verifying it end to end

Checked on a headless `arm64-v8a` emulator running API 36 with the Google Play system image, which is a genuinely non-rooted target (`adbd cannot run as root in production builds`, no `su`).

The mechanism first:

| Test                                          | Result                                    |
| --------------------------------------------- | ----------------------------------------- |
| Two different packages, same signing key      | identical `ANDROID_ID`                    |
| Different signing key                         | different value                           |
| `adb shell`'s own value                       | different again                           |
| Uninstall and reinstall, same key             | unchanged                                 |
| `adb install -r` over a different signature   | rejected; uninstall is mandatory          |
| Re-sign an installed package with another key | value moves to that key's value           |
| Co-signed reader app                          | reports exactly the re-signed app's value |

Then the game itself, on stock Play-signed builds pulled for both versions (certificate `e139212356aa…`, `CN=Kirill Korepanov, OU=Nekki`):

- On `2.42.1`, the Nekki-signed install wrote `4DF64D4005E028518490028233A4B5FD` for a fresh save, which our value did not reproduce, as expected for a negative control. After `resign_install.py`, the same save content hashed to `DD8ACBD77DC3C8011E751F14A920B9E7`, matching what the re-signed game wrote.
- `Money` and `Bonus` were edited and pushed; the game accepted the save and later re-saved it on its own, growing `users.xml` from 1.3 KB to 13,890 bytes while keeping the edited values, and the hash _it_ wrote (`0AF41B0C22BA8675DCD9EE137B5AE559`) matched the script's output for that file.
- On `2.46.0`, re-signed the same way, the value was unchanged (it follows the certificate, not the app), and the hash the game wrote for its own fresh save matched again: `CFB9F40E2998F16A944779759F6456F7`.
- `examples/users.xml` was pushed to that `2.46.0` install. The game loaded it and the HUD showed level `52 MAX`, `30 871 172 892` coins, and `9 999 975 704` gems, with the map open through to the Titan fight. Pulling the save afterwards, the hash the game had written (`B00A253847370061A9BBB91399B39FD7`) again matched the script.

Note that the coin counter renders `Money` divided by 10^7: `308711728920000000` in the file displays as `30 871 172 892`.

## Caveat

The device value follows the signing certificate, so it survives uninstalling and reinstalling the same re-signed APKs. Going back to the stock Play Store build or re-signing with a different keystore changes it, so the setup step has to be redone. A factory reset changes it too, since the per-user HMAC key is regenerated.

Two things that do not work, for the record. Reusing the phone's existing `users.xml.hash` with an edited save would need a second preimage on MD5, which the practical collision toolchain does not provide. And reading the value out of a stock Play-signed install on a non-rooted device is prevented by the OS, so instrumentation of some kind is the only route there, which is why the re-signing step exists.
