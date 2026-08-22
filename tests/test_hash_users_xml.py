"""Tests for hash_users_xml.py primitives and the documented SF2 hash."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hash_users_xml import (
  build_salt,
  compute_users_hash,
  md5_hex,
  normalized_xml_text,
)


# Documented salt for the end-to-end test. The default is the placeholder
# salt from the writeup (uses placeholder device value `a1b2c3d4e5f6a7b`), so
# the public repo ships without leaking the install-specific value. To run
# the end-to-end test against your actual install, set
# USER_XML_HASH_DOCUMENTED_SALT in `.env` (cp .env.example .env) to your own
# install's salt.
PLACEHOLDER_SALT = "a1b2c3d4e5f6a7bcom.nekki.shadowfightwqO+Qchj|r*QXg7o_KNmLYvpGHdSwqxwlQI2vy618KaD^Pwt-h3H8*uJ"
DOCUMENTED_SALT = os.environ.get("USER_XML_HASH_DOCUMENTED_SALT", PLACEHOLDER_SALT)


def test_md5_hex_empty() -> None:
  assert md5_hex(b"") == "D41D8CD98F00B204E9800998ECF8427E"


def test_md5_hex_uppercase() -> None:
  digest = md5_hex(b"abc")
  assert digest == "900150983CD24FB0D6963F7D28E17F72"
  assert digest == digest.upper()


def test_normalized_xml_text_strips_bom(tmp_path: Path) -> None:
  f = tmp_path / "x.xml"
  f.write_bytes(b"\xef\xbb\xbf<Root/>")
  assert normalized_xml_text(f) == "<Root/>"


def test_normalized_xml_text_trims_lines(tmp_path: Path) -> None:
  f = tmp_path / "x.xml"
  f.write_bytes(b"<Root>\n  <Tag/>\n</Root>")
  assert normalized_xml_text(f) == "<Root><Tag/></Root>"


def test_build_salt_strips_and_prefix() -> None:
  salt = build_salt(
    full_salt=None, device_value="and_abc123", app_id="x", salt_suffix="y"
  )
  assert salt == "abc123xy"


def test_build_salt_full_salt_overrides_components() -> None:
  salt = build_salt(
    full_salt="override", device_value="and_abc", app_id="x", salt_suffix="y"
  )
  assert salt == "override"


def test_build_salt_returns_none_when_all_sources_missing() -> None:
  salt = build_salt(
    full_salt=None, device_value=None, app_id="x", salt_suffix="y"
  )
  assert salt is None


def test_compute_hash_salt_none_is_first_stage(tmp_path: Path) -> None:
  f = tmp_path / "x.xml"
  f.write_text("<Root/>")
  digest = compute_users_hash(f, None, raw_file=False)
  assert digest == md5_hex(b"<Root/>")


def test_cli_errors_when_no_salt_and_no_allow_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
  from hash_users_xml import main as hash_main

  # Disable load_dotenv so the local .env cannot re-populate env vars after
  # we clear them below.
  monkeypatch.setattr("hash_users_xml.load_dotenv", lambda: None)

  f = tmp_path / "x.xml"
  f.write_text("<Root/>")
  monkeypatch.setattr(sys, "argv", ["hash_users_xml.py", str(f)])
  monkeypatch.delenv("USER_XML_HASH_DEVICE_VALUE", raising=False)
  monkeypatch.delenv("USER_XML_HASH_SALT", raising=False)
  monkeypatch.delenv("USER_XML_HASH_ANDROID_ID", raising=False)
  with pytest.raises(SystemExit) as exc_info:
    hash_main()
  assert "No salt configured" in str(exc_info.value)
  assert not (tmp_path / "x.xml.hash").exists()


def test_cli_allow_first_stage_writes_first_stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
  from hash_users_xml import main as hash_main

  monkeypatch.setattr("hash_users_xml.load_dotenv", lambda: None)

  f = tmp_path / "x.xml"
  f.write_text("<Root/>")
  out = tmp_path / "x.xml.hash"
  monkeypatch.setattr(sys, "argv", ["hash_users_xml.py", str(f), "--allow-first-stage"])
  monkeypatch.delenv("USER_XML_HASH_DEVICE_VALUE", raising=False)
  monkeypatch.delenv("USER_XML_HASH_SALT", raising=False)
  monkeypatch.delenv("USER_XML_HASH_ANDROID_ID", raising=False)
  hash_main()
  assert out.read_text().strip() == md5_hex(b"<Root/>")


def test_cli_no_write_with_no_salt_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
  from hash_users_xml import main as hash_main

  monkeypatch.setattr("hash_users_xml.load_dotenv", lambda: None)

  f = tmp_path / "x.xml"
  f.write_text("<Root/>")
  monkeypatch.setattr(sys, "argv", ["hash_users_xml.py", str(f), "--no-write", "--print"])
  monkeypatch.delenv("USER_XML_HASH_DEVICE_VALUE", raising=False)
  monkeypatch.delenv("USER_XML_HASH_SALT", raising=False)
  monkeypatch.delenv("USER_XML_HASH_ANDROID_ID", raising=False)
  hash_main()
  assert capsys.readouterr().out.strip() == md5_hex(b"<Root/>")


def test_compute_hash_two_stage_with_salt(tmp_path: Path) -> None:
  f = tmp_path / "x.xml"
  f.write_text("<Root/>")
  salt = PLACEHOLDER_SALT
  digest = compute_users_hash(f, salt, raw_file=False)
  expected_first = md5_hex(b"<Root/>")
  expected_second = md5_hex((expected_first + salt).encode("utf-8"))
  assert digest == expected_second


@pytest.mark.skipif(
  not (Path(__file__).parent.parent / ".local" / "saves" / "users.xml").exists(),
  reason="local save fixtures not present (public repo)",
)
@pytest.mark.skipif(
  DOCUMENTED_SALT == PLACEHOLDER_SALT,
  reason="USER_XML_HASH_DOCUMENTED_SALT not set (using placeholder); see .env.example",
)
def test_compute_hash_matches_documented_users_xml() -> None:
  save = Path(__file__).parent.parent / ".local" / "saves" / "users.xml"
  # Assert the literal documented golden hash from WRITEUP.md
  # rather than reading the companion .hash file, so a corrupted or stale
  # gitignored fixture cannot silently mask a regression.
  expected = "CBAC11BB1BEB1A3F763AC8FD843E58FA"
  actual = compute_users_hash(save, DOCUMENTED_SALT, raw_file=False)
  assert actual == expected
