"""Zero-dependency local web UI for sf2mod (stdlib http.server + single HTML file)."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import threading
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from apk_catalog import load_catalog
from capture_device_value import ANDROID_ID_RE
from hash_users_xml import DEFAULT_APP_ID, DEFAULT_SALT_SUFFIX, build_salt, compute_users_hash
from pull_users_xml import DEFAULT_PACKAGE, pull_save
from push_users_xml import push_save, restore_backup
from save_editor import (
  DEFAULT_MAX_COINS,
  DEFAULT_MAX_GEMS,
  DEFAULT_MAX_ORBS,
  DEFAULT_MAX_SET,
  apply_max_save_file,
  inspect_save_file,
  patch_users_xml_file,
)

UI_HTML_PATH = Path(__file__).resolve().with_name("web_ui.html")
ICONS_DIR = Path(__file__).resolve().with_name("icons")
FONTS_DIR = Path(__file__).resolve().with_name("assets") / "fonts"
ALLOWED_FONTS = frozenset({"Geist-Variable.woff2", "GeistMono-Variable.woff2"})


def _is_valid_device_value(value: str | None) -> bool:
  return bool(value and value.startswith("and_") and ANDROID_ID_RE.fullmatch(value[4:]))


def _verify_hash_quiet(saves_dir: Path, *, full_salt: str | None, device_value: str | None) -> bool | None:
  xml_path = saves_dir / "users.xml"
  hash_path = saves_dir / "users.xml.hash"
  if not xml_path.is_file() or not hash_path.is_file():
    return None
  salt = build_salt(
    full_salt=full_salt or None,
    device_value=device_value or None,
    app_id=os.environ.get("USER_XML_HASH_APP_ID", DEFAULT_APP_ID),
    salt_suffix=os.environ.get("USER_XML_HASH_SALT_SUFFIX", DEFAULT_SALT_SUFFIX),
  )
  computed = compute_users_hash(xml_path, salt, raw_file=False)
  on_phone = hash_path.read_text(encoding="ascii", errors="ignore").strip().upper()
  return computed == on_phone


def _check_adb_connected() -> bool:
  try:
    proc = subprocess.run(
      ["adb", "get-state"],
      capture_output=True,
      text=True,
      timeout=2,
      check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip() == "device"
  except (OSError, subprocess.SubprocessError):
    return False


def _pull_base_apk_for_catalog(package: str, work_dir: Path) -> Path:
  proc = subprocess.run(
    ["adb", "shell", "pm", "path", package],
    capture_output=True,
    text=True,
    check=True,
  )
  remote_paths = [
    line.removeprefix("package:").strip() for line in proc.stdout.splitlines() if line.startswith("package:")
  ]
  if not remote_paths:
    raise FileNotFoundError(f"Package {package} is not installed on the connected device.")
  base_remote = next((p for p in remote_paths if p.endswith("/base.apk")), remote_paths[0])
  out_dir = work_dir.resolve() / "pulled"
  out_dir.mkdir(parents=True, exist_ok=True)
  local_apk = out_dir / "base.apk"
  subprocess.run(["adb", "pull", base_remote, str(local_apk)], capture_output=True, text=True, check=True)
  return local_apk


def _summarize_backup(xml_path: Path, catalog: dict[str, Any] | None) -> dict[str, Any] | None:
  try:
    info = inspect_save_file(xml_path, catalog=catalog)
  except (ET.ParseError, OSError, ValueError):
    return None
  weapon = info.get("loadout", {}).get("Weapon") or {}
  return {
    "level": info.get("level"),
    "current_zone": info.get("current_zone"),
    "coins": info.get("coins"),
    "gems": info.get("gems"),
    "owned_count": info.get("owned_count"),
    "weapon": weapon.get("name") or weapon.get("id") or "",
  }


def _list_backups(backup_dir: Path, catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
  root = backup_dir.resolve()
  if not root.is_dir():
    return []
  items: list[dict[str, Any]] = []
  for child in sorted(root.iterdir(), reverse=True):
    xml_path = child / "users.xml"
    if child.is_dir() and xml_path.is_file() and (child / "users.xml.hash").is_file():
      items.append(
        {
          "name": child.name,
          "path": str(child),
          "files": sorted(p.name for p in child.iterdir() if p.is_file()),
          "summary": _summarize_backup(xml_path, catalog),
        }
      )
  return items


def _parse_optional_nonneg_int(data: dict[str, Any], key: str) -> int | None:
  if key not in data or data[key] is None:
    return None
  val = data[key]
  if isinstance(val, bool) or not isinstance(val, int) or val < 0:
    raise ValueError(f"{key} must be a non-negative integer.")
  return val


def _parse_optional_bool(data: dict[str, Any], key: str) -> bool | None:
  if key not in data or data[key] is None:
    return None
  val = data[key]
  if not isinstance(val, bool):
    raise TypeError(f"{key} must be a boolean.")
  return val


def _format_error(err: BaseException) -> str:
  if isinstance(err, subprocess.CalledProcessError):
    detail = (err.stderr or err.stdout or "").strip()
    if detail:
      return f"ADB command failed: {detail}"
    return f"Command failed with exit code {err.returncode}."
  if isinstance(err, SystemExit):
    return str(err.code) if err.code not in (None, 0) else "Operation aborted."
  return str(err) or err.__class__.__name__


def _load_icons_bundle() -> tuple[str, str]:
  icons = {p.stem: p.read_text(encoding="utf-8").strip() for p in sorted(ICONS_DIR.glob("*.svg"))}
  icon_class_js = (ICONS_DIR / "icon_class.js").read_text(encoding="utf-8")
  return json.dumps(icons), icon_class_js


def _render_html(csrf_token: str) -> bytes:
  icons_json, icon_class_js = _load_icons_bundle()
  html = (
    UI_HTML_PATH.read_text(encoding="utf-8")
    .replace("__CSRF_TOKEN__", csrf_token)
    .replace("__ICONS__", icons_json)
    .replace("__ICON_CLASS__", icon_class_js)
  )
  return html.encode("utf-8")


class UIContext:
  """Mutable runtime state shared across HTTP handler threads."""

  def __init__(
    self,
    *,
    package: str,
    saves_dir: Path,
    work_dir: Path,
    backup_dir: Path,
    apk_path: Path | None,
    file_path: Path | None,
    csrf_token: str,
  ) -> None:
    self.package = package
    self.saves_dir = saves_dir.resolve()
    self.work_dir = work_dir.resolve()
    self.backup_dir = backup_dir.resolve()
    self.apk_path = apk_path.resolve() if apk_path is not None else None
    self.file_path = file_path.resolve() if file_path is not None else None
    self.csrf_token = csrf_token
    self.lock = threading.Lock()
    self._catalog: dict[str, Any] | None = None
    self._catalog_error: str | None = None

  @property
  def target_xml(self) -> Path:
    return self.file_path if self.file_path is not None else (self.saves_dir / "users.xml")

  @property
  def local_only(self) -> bool:
    return self.file_path is not None

  def get_catalog(self, *, refresh: bool = False, pull_if_missing: bool = False) -> dict[str, Any] | None:
    if self._catalog is not None and not refresh:
      return self._catalog
    self._catalog_error = None
    try:
      self._catalog = load_catalog(self.apk_path, work_dir=self.work_dir, force_refresh=refresh)
      return self._catalog
    except FileNotFoundError as err:
      if pull_if_missing and not self.local_only and self.apk_path is None:
        pulled_apk = _pull_base_apk_for_catalog(self.package, self.work_dir)
        self._catalog = load_catalog(pulled_apk, work_dir=self.work_dir, force_refresh=True)
        return self._catalog
      self._catalog = None
      self._catalog_error = str(err)
      return None
    except (ValueError, zipfile.BadZipFile, OSError) as err:
      self._catalog = None
      self._catalog_error = f"Failed to read APK catalog: {err}"
      return None

  def build_state(self) -> dict[str, Any]:
    catalog = self.get_catalog()
    xml_path = self.target_xml
    full_salt = os.environ.get("USER_XML_HASH_SALT", "").strip()
    device_value = os.environ.get("USER_XML_HASH_DEVICE_VALUE", "").strip()
    env_configured = bool(full_salt) or _is_valid_device_value(device_value)
    verified: bool | None = None
    if not self.local_only and env_configured and xml_path.parent.is_dir():
      try:
        verified = _verify_hash_quiet(
          xml_path.parent,
          full_salt=full_salt or None,
          device_value=device_value or None,
        )
      except (OSError, ValueError):
        verified = None

    save_summary: dict[str, Any] | None = None
    save_error: str | None = None
    if xml_path.is_file():
      try:
        save_summary = inspect_save_file(xml_path, catalog=catalog)
      except (ET.ParseError, OSError, ValueError) as err:
        save_error = f"Failed to parse {xml_path.name}: {err}"

    slim_catalog = None
    if catalog is not None:
      slim_catalog = {
        "items": catalog["items"],
        "sets": catalog["sets"],
        "enchantments": catalog["enchantments"],
        "aspect_scale": catalog["aspect_scale"],
        "level_thresholds": catalog["level_thresholds"],
      }

    return {
      "local_only": self.local_only,
      "save_path": str(xml_path),
      "save_exists": xml_path.is_file(),
      "save_error": save_error,
      "env_configured": env_configured,
      "hash_verified": verified,
      "adb_connected": None if self.local_only else _check_adb_connected(),
      "pending_setup": (self.work_dir / "setup.json").is_file(),
      "catalog_error": self._catalog_error,
      "save": save_summary,
      "catalog": slim_catalog,
      "backups": _list_backups(self.backup_dir, catalog=catalog),
    }


def dispatch_request(
  ctx: UIContext,
  method: str,
  path: str,
  headers: dict[str, str],
  body: bytes = b"",
) -> tuple[int, str, bytes]:
  """Handle one HTTP request and return ``(status_code, content_type, body_bytes)``."""

  def json_resp(payload: dict[str, Any], status: int = HTTPStatus.OK) -> tuple[int, str, bytes]:
    return int(status), "application/json; charset=utf-8", json.dumps(payload).encode("utf-8")

  route = urllib.parse.urlsplit(path).path

  if method == "GET":
    if route in ("/", "/index.html"):
      return int(HTTPStatus.OK), "text/html; charset=utf-8", _render_html(ctx.csrf_token)
    if route.startswith("/assets/fonts/"):
      fname = route.removeprefix("/assets/fonts/")
      if fname in ALLOWED_FONTS:
        fpath = FONTS_DIR / fname
        if fpath.is_file():
          return int(HTTPStatus.OK), "font/woff2", fpath.read_bytes()
      return json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
    if route == "/api/state":
      with ctx.lock:
        try:
          return json_resp(ctx.build_state())
        except (
          ValueError,
          FileNotFoundError,
          ET.ParseError,
          OSError,
          subprocess.CalledProcessError,
          SystemExit,
        ) as err:
          return json_resp({"error": _format_error(err)}, HTTPStatus.INTERNAL_SERVER_ERROR)
    return json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)

  if method != "POST":
    return json_resp({"error": "Method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)

  token = next((v for k, v in headers.items() if k.lower() == "x-sf2mod-token"), None)
  if token != ctx.csrf_token:
    return json_resp({"error": "Invalid or missing CSRF token."}, HTTPStatus.FORBIDDEN)

  try:
    data = json.loads(body.decode("utf-8")) if body else {}
  except (ValueError, UnicodeDecodeError):
    return json_resp({"error": "Invalid JSON body."}, HTTPStatus.BAD_REQUEST)
  if not isinstance(data, dict):
    return json_resp({"error": "JSON body must be an object."}, HTTPStatus.BAD_REQUEST)

  with ctx.lock:
    try:
      if route == "/api/pull":
        if not ctx.local_only:
          pull_save(ctx.package, ctx.saves_dir, required=True)
        return json_resp({"message": "Reloaded save.", "state": ctx.build_state()})

      if route == "/api/catalog/refresh":
        pull_apk = _parse_optional_bool(data, "pull_apk")
        cat = ctx.get_catalog(refresh=True, pull_if_missing=bool(pull_apk))
        if cat is None:
          raise ValueError(ctx._catalog_error or "APK catalog not found.")
        return json_resp(
          {
            "message": f"Catalog loaded ({len(cat['items'])} items).",
            "state": ctx.build_state(),
          }
        )

      if route == "/api/apply":
        xml_path = ctx.target_xml
        if not xml_path.is_file():
          raise ValueError(f"Save file not found: {xml_path}")
        catalog = ctx.get_catalog()
        enchs_raw = data.get("enchantments") or []
        if not isinstance(enchs_raw, list):
          raise ValueError("enchantments must be a list of [target, perk] pairs.")
        enchantments: list[tuple[str, str]] = []
        for pair in enchs_raw:
          if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Each enchantment entry must be a [target, perk] pair.")
          enchantments.append((str(pair[0]), str(pair[1])))

        push_flag = _parse_optional_bool(data, "push")
        upgrade_flag = _parse_optional_bool(data, "upgrade_equipped")
        changes = patch_users_xml_file(
          xml_path,
          coins=_parse_optional_nonneg_int(data, "coins"),
          raw_money=_parse_optional_nonneg_int(data, "raw_money"),
          gems=_parse_optional_nonneg_int(data, "gems"),
          level=_parse_optional_nonneg_int(data, "level"),
          green_orbs=_parse_optional_nonneg_int(data, "green_orbs"),
          red_orbs=_parse_optional_nonneg_int(data, "red_orbs"),
          purple_orbs=_parse_optional_nonneg_int(data, "purple_orbs"),
          unlimited_energy=_parse_optional_bool(data, "unlimited_energy"),
          eclipse_mode=_parse_optional_bool(data, "eclipse_mode"),
          add_items=data.get("add_items") or None,
          remove_items=data.get("remove_items") or None,
          add_sets=data.get("add_sets") or None,
          equip_items=data.get("equip_items") or None,
          unequip_slots=data.get("unequip_slots") or None,
          upgrade_equipped=bool(upgrade_flag),
          enchantments=enchantments or None,
          catalog=catalog,
        )
        if not changes:
          return json_resp({"message": "No changes to apply.", "changes": [], "state": ctx.build_state()})
        pushed = False
        if not ctx.local_only and (push_flag is not False):
          push_save(
            xml_path,
            package=ctx.package,
            backup_dir=ctx.backup_dir,
            mirror_main_to_backup=True,
          )
          pushed = True
        summary = f"{'Saved & pushed' if pushed else 'Saved locally'}: {', '.join(changes)}"
        return json_resp({"message": summary, "changes": changes, "state": ctx.build_state()})

      if route == "/api/push":
        if ctx.local_only:
          raise ValueError("Push to device is unavailable in --file mode.")
        xml_path = ctx.target_xml
        if not xml_path.is_file():
          raise ValueError(f"Save file not found: {xml_path}")
        push_save(
          xml_path,
          package=ctx.package,
          backup_dir=ctx.backup_dir,
          mirror_main_to_backup=True,
        )
        return json_resp({"message": "Pushed local save to device.", "state": ctx.build_state()})

      if route == "/api/max":
        xml_path = ctx.target_xml
        if not xml_path.is_file():
          raise ValueError(f"Save file not found: {xml_path}")
        catalog = ctx.get_catalog()
        if catalog is None:
          raise ValueError("APK catalog not found. Run `uv run sf2mod setup` or pass `--apk <path>`.")
        coins_val = _parse_optional_nonneg_int(data, "coins")
        gems_val = _parse_optional_nonneg_int(data, "gems")
        orbs_val = _parse_optional_nonneg_int(data, "orbs")
        push_flag = _parse_optional_bool(data, "push")
        changes = apply_max_save_file(
          xml_path,
          catalog,
          coins=DEFAULT_MAX_COINS if coins_val is None else coins_val,
          gems=DEFAULT_MAX_GEMS if gems_val is None else gems_val,
          orbs=DEFAULT_MAX_ORBS if orbs_val is None else orbs_val,
          equip_set=str(data.get("set") or DEFAULT_MAX_SET),
        )
        pushed = False
        if not ctx.local_only and (push_flag is not False):
          push_save(
            xml_path,
            package=ctx.package,
            backup_dir=ctx.backup_dir,
            mirror_main_to_backup=True,
          )
          pushed = True
        return json_resp(
          {
            "message": f"{'Synthesized & pushed' if pushed else 'Synthesized locally'} maxed save.",
            "changes": changes,
            "state": ctx.build_state(),
          }
        )

      if route == "/api/restore":
        backup_name = str(data.get("backup", "")).strip()
        candidate = (ctx.backup_dir / backup_name).resolve()
        if not backup_name or candidate.parent != ctx.backup_dir or not candidate.is_dir():
          raise ValueError("Invalid backup selection.")
        backup_xml = candidate / "users.xml"
        if not backup_xml.is_file():
          raise ValueError(f"Backup {backup_name} is missing users.xml.")
        if ctx.local_only:
          ctx.target_xml.parent.mkdir(parents=True, exist_ok=True)
          shutil.copy2(backup_xml, ctx.target_xml)
          return json_resp(
            {"message": f"Loaded backup {backup_name} into {ctx.target_xml.name}.", "state": ctx.build_state()}
          )
        restore_backup(ctx.package, candidate)
        pull_save(ctx.package, ctx.saves_dir, required=False)
        return json_resp({"message": f"Restored backup {backup_name} to device.", "state": ctx.build_state()})

      return json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
    except (
      ValueError,
      TypeError,
      FileNotFoundError,
      SystemExit,
      ET.ParseError,
      OSError,
      subprocess.CalledProcessError,
      zipfile.BadZipFile,
    ) as err:
      return json_resp({"error": _format_error(err)}, HTTPStatus.BAD_REQUEST)


def _make_handler(ctx: UIContext) -> type[BaseHTTPRequestHandler]:
  class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
      return

    def _handle(self, method: str) -> None:
      length = int(self.headers.get("Content-Length", "0") or "0")
      body = self.rfile.read(length) if length > 0 else b""
      status, content_type, raw = dispatch_request(ctx, method, self.path, dict(self.headers.items()), body)
      self.send_response(status)
      self.send_header("Content-Type", content_type)
      self.send_header("Content-Length", str(len(raw)))
      cache = (
        "public, max-age=31536000, immutable" if self.path.startswith("/assets/") and status == 200 else "no-store"
      )
      self.send_header("Cache-Control", cache)
      self.end_headers()
      self.wfile.write(raw)

    def do_GET(self) -> None:
      self._handle("GET")

    def do_POST(self) -> None:
      self._handle("POST")

  return Handler


def create_ui_server(
  *,
  host: str = "127.0.0.1",
  port: int = 0,
  package: str = DEFAULT_PACKAGE,
  saves_dir: Path = Path(".local/saves"),
  work_dir: Path = Path(".local/apk"),
  backup_dir: Path = Path(".local/backups"),
  apk_path: Path | None = None,
  file_path: Path | None = None,
) -> tuple[ThreadingHTTPServer, UIContext]:
  ctx = UIContext(
    package=package,
    saves_dir=saves_dir,
    work_dir=work_dir,
    backup_dir=backup_dir,
    apk_path=apk_path,
    file_path=file_path,
    csrf_token=secrets.token_hex(24),
  )
  server = ThreadingHTTPServer((host, port), _make_handler(ctx))
  return server, ctx


def serve_ui(
  *,
  host: str = "127.0.0.1",
  port: int = 0,
  package: str = DEFAULT_PACKAGE,
  saves_dir: Path = Path(".local/saves"),
  work_dir: Path = Path(".local/apk"),
  backup_dir: Path = Path(".local/backups"),
  apk_path: Path | None = None,
  file_path: Path | None = None,
  open_browser: bool = True,
) -> int:
  server, ctx = create_ui_server(
    host=host,
    port=port,
    package=package,
    saves_dir=saves_dir,
    work_dir=work_dir,
    backup_dir=backup_dir,
    apk_path=apk_path,
    file_path=file_path,
  )
  bound_host, bound_port = server.server_address[:2]
  url = f"http://{bound_host}:{bound_port}/"
  mode = f"local file {ctx.target_xml}" if ctx.local_only else f"device + {ctx.target_xml}"
  print(f"sf2mod UI running at {url} ({mode}). Press Ctrl+C to stop.", flush=True)
  if open_browser:
    webbrowser.open(url)
  try:
    server.serve_forever()
  except KeyboardInterrupt:
    print("\nStopped.")
  finally:
    server.server_close()
  return 0
