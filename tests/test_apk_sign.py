"""Tests for pure-Python APK alignment and APK Signature Scheme v2 signing."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

from apk_sign import (
  APK_SIG_BLOCK_MAGIC,
  DEFAULT_SO_ALIGNMENT,
  DEFAULT_STORED_ALIGNMENT,
  align_and_sign_apk,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
KEYSTORE = REPO_ROOT / "tools" / "sf2mod.keystore"
READER_APK = REPO_ROOT / "tools" / "deviceid-reader.apk"


def _find_sdk_tool(name: str) -> Path | None:
  found = shutil.which(name)
  if found:
    return Path(found)
  for sdk in (
    os.environ.get("ANDROID_HOME"),
    os.environ.get("ANDROID_SDK_ROOT"),
    str(Path.home() / "Library/Android/sdk"),
    str(Path.home() / "Android/Sdk"),
  ):
    if not sdk:
      continue
    bt = Path(sdk) / "build-tools"
    if bt.is_dir():
      for version in sorted((d for d in bt.iterdir() if d.is_dir()), reverse=True):
        candidate = version / name
        if candidate.exists():
          return candidate
  return None


def _entry_data_offset(apk_path: Path, entry_name: str) -> int:
  with zipfile.ZipFile(apk_path, "r") as zf:
    info = zf.getinfo(entry_name)
    header_offset = info.header_offset
  with apk_path.open("rb") as f:
    f.seek(header_offset)
    lfh = f.read(30)
    name_len, extra_len = struct.unpack_from("<HH", lfh, 26)
  return header_offset + 30 + name_len + extra_len


def test_resign_reader_apk_strips_v1_and_writes_v2_block(tmp_path: Path) -> None:
  out = tmp_path / "reader-resigned.apk"
  align_and_sign_apk(READER_APK, out, KEYSTORE, password="sf2mod")

  with zipfile.ZipFile(out, "r") as zf:
    names = set(zf.namelist())
    assert "AndroidManifest.xml" in names
    assert "classes.dex" in names
    assert "resources.arsc" in names
    assert not any(
      n.startswith("META-INF/") and n.endswith((".SF", ".RSA", ".DSA", ".EC", "MANIFEST.MF")) for n in names
    )

  assert _entry_data_offset(out, "resources.arsc") % DEFAULT_STORED_ALIGNMENT == 0
  assert APK_SIG_BLOCK_MAGIC in out.read_bytes()


def test_aligns_stored_so_to_16kb_and_preserves_non_sig_meta_inf(tmp_path: Path) -> None:
  src = tmp_path / "sample.apk"
  out = tmp_path / "sample-signed.apk"

  with zipfile.ZipFile(src, "w") as zf:
    zf.writestr("AndroidManifest.xml", b"compressed-manifest", compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr("resources.arsc", b"arsc-bytes", compress_type=zipfile.ZIP_STORED)
    zf.writestr("lib/arm64-v8a/libdemo.so", b"\x7fELF" + b"\x00" * 128, compress_type=zipfile.ZIP_STORED)
    zf.writestr("META-INF/MANIFEST.MF", b"old-manifest", compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr("META-INF/NEKKI.SF", b"old-sf", compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr("META-INF/NEKKI.RSA", b"old-rsa", compress_type=zipfile.ZIP_DEFLATED)
    zf.writestr("META-INF/services/keep.me", b"service-entry", compress_type=zipfile.ZIP_DEFLATED)

  align_and_sign_apk(src, out, KEYSTORE, password="sf2mod")

  with zipfile.ZipFile(out, "r") as zf:
    names = set(zf.namelist())
    assert "META-INF/services/keep.me" in names
    assert "META-INF/MANIFEST.MF" not in names
    assert "META-INF/NEKKI.SF" not in names
    assert "META-INF/NEKKI.RSA" not in names
    assert zf.read("lib/arm64-v8a/libdemo.so") == b"\x7fELF" + b"\x00" * 128

  assert _entry_data_offset(out, "resources.arsc") % DEFAULT_STORED_ALIGNMENT == 0
  assert _entry_data_offset(out, "lib/arm64-v8a/libdemo.so") % DEFAULT_SO_ALIGNMENT == 0
  assert _entry_data_offset(out, "lib/arm64-v8a/libdemo.so") % 4096 == 0


def test_apksigner_and_zipalign_verify_output(tmp_path: Path) -> None:
  apksigner = _find_sdk_tool("apksigner")
  zipalign = _find_sdk_tool("zipalign")
  if apksigner is None or zipalign is None:
    pytest.skip("Android SDK build-tools not installed locally")

  out = tmp_path / "reader-verified.apk"
  align_and_sign_apk(READER_APK, out, KEYSTORE, password="sf2mod")

  za = subprocess.run([str(zipalign), "-c", "-p", "4", str(out)], check=False, capture_output=True, text=True)
  assert za.returncode == 0, za.stderr

  verify = subprocess.run(
    [str(apksigner), "verify", "--min-sdk-version", "24", "--verbose", "--print-certs", str(out)],
    check=False,
    capture_output=True,
    text=True,
  )
  assert verify.returncode == 0, verify.stderr
  assert "Verified using v2 scheme (APK Signature Scheme v2): true" in verify.stdout
  assert "07042af830f937778ac0b2a662764d4f95dfe7f016d015035ee1379635981ee8" in verify.stdout

  # Flip a byte inside the APK payload and confirm apksigner rejects it.
  tampered = bytearray(out.read_bytes())
  tampered[60] ^= 0xFF
  out.write_bytes(bytes(tampered))
  bad = subprocess.run(
    [str(apksigner), "verify", "--min-sdk-version", "24", str(out)],
    check=False,
    capture_output=True,
    text=True,
  )
  assert bad.returncode != 0
