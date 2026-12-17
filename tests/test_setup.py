"""Exercise resumable setup with real local snapshots and hashing, stubbing device I/O only."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

import sf2mod as cli
from apk_sign import align_and_sign_apk, apk_signed_by_keystore
from hash_users_xml import DEFAULT_APP_ID, DEFAULT_SALT_SUFFIX, build_salt, compute_users_hash
from resign_install import KEYSTORE, KEYSTORE_PASS

VALUE = "and_0123456789abcdef"
SALT = build_salt(full_salt=None, device_value=VALUE, app_id=DEFAULT_APP_ID, salt_suffix=DEFAULT_SALT_SUFFIX)
JOURNAL = Path(".local/apk/setup.json")


def signed_pair(tmp: Path, content: bytes, name: str = "users.xml") -> dict[str, bytes]:
  xml = tmp / name
  xml.write_bytes(content)
  return {name: content, name + ".hash": compute_users_hash(xml, SALT, False).encode()}


@pytest.fixture
def phone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(cli, "load_dotenv", lambda: None)
  monkeypatch.setattr(cli.os, "environ", cli.os.environ.copy())
  for key in ("DEVICE_VALUE", "SALT", "APP_ID", "SALT_SUFFIX"):
    monkeypatch.delenv("USER_XML_HASH_" + key, raising=False)

  initial = signed_pair(tmp_path, b"<New />")
  original = {
    "users.xml": b"<Old />",
    "users.xml.hash": b"A" * 32,
    "users_backup.xml": b"<Older />",
    "users_backup.xml.hash": b"B" * 32,
  }
  device: dict[str, object] = {
    "files": original.copy(),
    "apk": b"stock",
    "events": [],
    "fail": None,
    "fail_exc": None,
    "initial": initial,
    "original": original,
    "capture_calls": 0,
  }

  def record_event(name: str) -> None:
    device["events"].append(name)  # type: ignore[union-attr]
    if device["fail"] == name:
      device["fail"] = None
      exc = device["fail_exc"] or SystemExit("disconnected")
      device["fail_exc"] = None
      raise exc  # type: ignore[misc]

  def fake_capture(**kwargs: object) -> tuple[str, int]:
    device["capture_calls"] = int(device["capture_calls"]) + 1  # type: ignore[arg-type]
    return VALUE, 35

  def fake_pull(package: str, directory: Path, *, required: bool = True) -> list[str]:
    directory.mkdir(exist_ok=True, parents=True)
    files: dict[str, bytes] = device["files"]  # type: ignore[assignment]
    for name, data in files.items():
      (directory / name).write_bytes(data)
    return list(files)

  def fake_prepare(work_dir: Path, prepare_only: bool, **kwargs: object) -> list[Path]:
    assert prepare_only
    record_event("prepare")
    for folder, data in [("stock", device["apk"]), ("signed", b"signed")]:
      dest = work_dir / folder / "base.apk"
      dest.parent.mkdir(parents=True, exist_ok=True)
      dest.write_bytes(data)  # type: ignore[arg-type]
    return [work_dir / "signed" / "base.apk"]

  def fake_install(paths: list[Path]) -> None:
    assert device["apk"] is None
    device["apk"] = paths[0].read_bytes()
    record_event("install")

  def fake_launch(package: str) -> None:
    record_event("launch")
    files: dict[str, bytes] = device["files"]  # type: ignore[assignment]
    if not files:
      files.update(initial)

  def fake_run(cmd: list[str], **kwargs: object) -> str:
    if cmd[1] == "uninstall":
      record_event("before")
      device["apk"] = None
      device["files"] = {}
      record_event("uninstall")
      return ""
    if cmd[1] == "push":
      device["pending"] = Path(cmd[2]).read_bytes()
      return ""
    if cmd[2] == "mv":
      name = Path(cmd[-1]).name
      files: dict[str, bytes] = device["files"]  # type: ignore[assignment]
      files[name] = device.pop("pending")  # type: ignore[assignment]
      record_event(name)
      return ""
    if cmd[2] == "pm":
      return "package:" + DEFAULT_APP_ID if device["apk"] else ""
    if cmd[2] == "sha256sum":
      return hashlib.sha256(device["apk"]).hexdigest() + "  /data/base.apk"  # type: ignore[arg-type]
    assert cmd[2:4] == ["am", "force-stop"]
    return ""

  monkeypatch.setattr(cli, "check_adb_available", lambda: None)
  monkeypatch.setattr(cli, "device_sdk", lambda: 35)
  monkeypatch.setattr(cli, "capture_device_value", fake_capture)
  monkeypatch.setattr(cli, "read_via_settings_provider", lambda **kw: "1234567890abcdef")
  monkeypatch.setattr(cli, "confirm_replacement", lambda *a, **kw: record_event("confirm_replacement"))
  monkeypatch.setattr(cli, "installed_apk_paths", lambda pkg: ["/data/base.apk"])
  monkeypatch.setattr(cli, "run", fake_run)
  monkeypatch.setattr(cli, "pull_save", fake_pull)
  monkeypatch.setattr(cli, "resign_installed_package", fake_prepare)
  monkeypatch.setattr(cli, "install_signed", fake_install)
  monkeypatch.setattr(cli, "wait_for_initial_save", fake_launch)
  monkeypatch.setattr(cli, "require_game_created_save_dir", lambda pkg: None)
  return device


@pytest.mark.parametrize("step", ["before", "uninstall", "install", "launch", *cli.SAVE_FILES])
def test_resume_after_interruption(
  phone: dict[str, object], tmp_path: Path, step: str, capsys: pytest.CaptureFixture[str]
) -> None:
  phone["fail"] = step
  with pytest.raises(SystemExit, match="disconnected"):
    cli.main(["setup", "--yes"])

  journal_text = JOURNAL.read_text(encoding="utf-8")
  state = json.loads(journal_text)
  assert state["restore"] is True
  assert VALUE not in journal_text
  assert "1234567890abcdef" not in journal_text

  assert cli.main(["setup", "--yes"]) == 0
  assert not JOURNAL.exists()
  assert phone["files"] == signed_pair(tmp_path, b"<Old />") | signed_pair(tmp_path, b"<Older />", "users_backup.xml")
  assert {p.name: p.read_bytes() for p in Path(state["backup"]).iterdir()} == phone["original"]

  # Rerunning setup on an already-verified install takes the .env fast path and skips reader APK capture.
  captures_before = phone["capture_calls"]
  assert cli.main(["setup", "--yes"]) == 0
  assert phone["capture_calls"] == captures_before

  events: list[str] = phone["events"]  # type: ignore[assignment]
  for event in ("prepare", "uninstall", "install", *cli.SAVE_FILES):
    assert events.count(event) == 1
  output = capsys.readouterr().out
  assert "Ready" in output and VALUE not in output


def test_adb_called_process_error_wraps_cleanly(phone: dict[str, object]) -> None:
  phone["fail"] = "uninstall"
  phone["fail_exc"] = subprocess.CalledProcessError(1, ["adb", "uninstall"])
  with pytest.raises(SystemExit, match="ADB command failed"):
    cli.main(["setup", "--yes"])
  assert JOURNAL.exists()
  assert cli.main(["setup", "--yes"]) == 0
  assert not JOURNAL.exists()


def test_wrong_device_changed_apk_and_reset(phone: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> None:
  phone["fail"] = "uninstall"
  with pytest.raises(SystemExit):
    cli.main(["setup", "--yes"])

  with monkeypatch.context() as mp:
    mp.setattr(cli, "read_via_settings_provider", lambda **kw: "ffffffffffffffff")
    with pytest.raises(SystemExit, match="setup.json"):
      cli.main(["setup", "--yes"])

  Path(".local/apk/signed/base.apk").write_bytes(b"other")
  with pytest.raises(SystemExit, match="--reset"):
    cli.main(["setup", "--yes"])
  assert phone["apk"] is None

  # --reset clears stale setup.json while preserving backups.
  backup_path = Path(json.loads(JOURNAL.read_text(encoding="utf-8"))["backup"])
  phone["apk"] = b"stock"
  phone["files"] = dict(phone["original"])  # type: ignore[arg-type]
  assert cli.main(["setup", "--yes", "--reset"]) == 0
  assert backup_path.exists()
  assert not JOURNAL.exists()


def test_unexpected_save_after_partial_restore(phone: dict[str, object]) -> None:
  phone["fail"] = "users.xml"
  with pytest.raises(SystemExit):
    cli.main(["setup", "--yes"])
  files: dict[str, bytes] = phone["files"]  # type: ignore[assignment]
  files["users_backup.xml"] = b"<Other />"
  with pytest.raises(SystemExit, match="changed outside"):
    cli.main(["setup", "--yes"])
  events: list[str] = phone["events"]  # type: ignore[assignment]
  assert events[-1] == "users.xml"


@pytest.mark.parametrize("fresh", [True, False])
def test_no_restore_still_requires_verification(
  phone: dict[str, object],
  fresh: bool,
  monkeypatch: pytest.MonkeyPatch,
  capsys: pytest.CaptureFixture[str],
) -> None:
  files: dict[str, bytes] = phone["files"]  # type: ignore[assignment]
  if fresh:
    files.clear()
  monkeypatch.setattr("builtins.input", lambda prompt: "n")
  initial: dict[str, bytes] = phone["initial"]  # type: ignore[assignment]
  initial["users.xml.hash"] = b"bad"
  with pytest.raises(SystemExit, match="did not verify"):
    cli.main(["setup"])
  assert "Ready" not in capsys.readouterr().out
  assert json.loads(JOURNAL.read_text(encoding="utf-8"))["restore"] is False

  phone["files"] = signed_pair(Path.cwd(), b"<Fresh />")
  assert cli.main(["setup", "--yes"]) == 0
  assert phone["files"]["users.xml"] == b"<Fresh />"
  events: list[str] = phone["events"]  # type: ignore[assignment]
  assert events.count("uninstall") == 1


def test_confirm_replacement_runs_before_restore_prompt(
  phone: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
  order: list[str] = []
  monkeypatch.setattr(cli, "confirm_replacement", lambda *a, **kw: order.append("confirm_replacement"))

  def fake_input(prompt: str) -> str:
    order.append("restore_prompt")
    return "y"

  monkeypatch.setattr("builtins.input", fake_input)
  assert cli.main(["setup"]) == 0
  assert order == ["confirm_replacement", "restore_prompt"]


def test_legacy_verified_skips_backup_and_mismatch_fails(
  phone: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  monkeypatch.setattr(cli, "device_sdk", lambda: 25)
  monkeypatch.setattr(cli, "capture_device_value", lambda **kw: (VALUE, 25))

  # Mismatched save on API < 26 fails instead of exiting 0.
  with pytest.raises(SystemExit, match="did not match"):
    cli.main(["setup"])

  # Verified save on API < 26 exits 0 without creating redundant backups.
  phone["files"] = signed_pair(tmp_path, b"<Valid />")
  assert cli.main(["setup"]) == 0
  assert not Path(".local/backups").exists()
  assert not JOURNAL.exists()


@pytest.mark.parametrize("changed", ["apk", "save", "backup"])
def test_original_changed_before_retry(phone: dict[str, object], changed: str) -> None:
  phone["fail"] = "before"
  with pytest.raises(SystemExit, match="disconnected"):
    cli.main(["setup", "--yes"])
  if changed == "apk":
    phone["apk"] = b"updated"
  elif changed == "save":
    files: dict[str, bytes] = phone["files"]  # type: ignore[assignment]
    files["users.xml"] = b"<Progress />"
  else:
    backup = Path(json.loads(JOURNAL.read_text(encoding="utf-8"))["backup"])
    (backup / "users_backup.xml").write_bytes(b"<Changed />")
  with pytest.raises(SystemExit, match="Refusing to uninstall|missing or changed"):
    cli.main(["setup", "--yes"])
  events: list[str] = phone["events"]  # type: ignore[assignment]
  assert "uninstall" not in events


def test_single_pair_mirrors_main(phone: dict[str, object], tmp_path: Path) -> None:
  files: dict[str, bytes] = phone["files"]  # type: ignore[assignment]
  del files["users_backup.xml"]
  del files["users_backup.xml.hash"]
  assert cli.main(["setup", "--yes"]) == 0
  assert phone["files"] == signed_pair(tmp_path, b"<Old />") | signed_pair(tmp_path, b"<Old />", "users_backup.xml")


def test_apk_signed_by_keystore_detects_v2_signer(tmp_path: Path) -> None:
  import zipfile

  unsigned = tmp_path / "unsigned.apk"
  signed = tmp_path / "signed.apk"
  with zipfile.ZipFile(unsigned, "w") as zf:
    zf.writestr("AndroidManifest.xml", b"dummy")
  assert apk_signed_by_keystore(unsigned, KEYSTORE, password=KEYSTORE_PASS) is False
  align_and_sign_apk(unsigned, signed, KEYSTORE, password=KEYSTORE_PASS)
  assert apk_signed_by_keystore(signed, KEYSTORE, password=KEYSTORE_PASS) is True
