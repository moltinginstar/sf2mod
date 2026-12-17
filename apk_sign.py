"""Pure-Python APK ZIP aligner and APK Signature Scheme v2 signer.

Replaces the Android SDK ``zipalign`` and ``apksigner`` (and JDK) prerequisites
for re-signing APKs on Android 8.0+ (API 26+), where APK Signature Scheme v2 is
always supported and v1 JAR signing is not required.
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12

LFH_SIG = b"PK\x03\x04"
CDH_SIG = b"PK\x01\x02"
EOCD_SIG = b"PK\x05\x06"
ZIP_STORED = 0

APK_SIG_BLOCK_MAGIC = b"APK Sig Block 42"
APK_SIGNATURE_SCHEME_V2_BLOCK_ID = 0x7109871A
VERITY_PADDING_BLOCK_ID = 0x42726577

SIG_RSA_PKCS1_V1_5_WITH_SHA256 = 0x0103
SIG_ECDSA_WITH_SHA256 = 0x0201

CHUNK_SIZE = 1024 * 1024  # 1 MiB, defined by APK Signature Scheme v2 spec
DEFAULT_SO_ALIGNMENT = 16384  # 16 KiB: satisfies both 4 KiB (-p 4) and 16 KiB Android 15+ page alignment
DEFAULT_STORED_ALIGNMENT = 4
APK_SIG_BLOCK_ALIGNMENT = 4096

# JAR v1 signature entries directly inside META-INF/ to strip when re-signing.
_V1_SIG_RE = re.compile(r"^META-INF/(?:MANIFEST\.MF|SIG-[^/]+|[^/]+\.(?:SF|RSA|DSA|EC))$", re.IGNORECASE)


@dataclass
class _ZipEntry:
  create_version: int
  extract_version: int
  flag_bits: int
  compress_type: int
  mod_time: int
  mod_date: int
  crc32: int
  compress_size: int
  file_size: int
  internal_attr: int
  external_attr: int
  local_header_offset: int
  name_bytes: bytes
  cd_extra: bytes
  comment: bytes

  @property
  def name(self) -> str:
    return self.name_bytes.decode("utf-8", errors="surrogateescape")


def _lp32(data: bytes) -> bytes:
  return struct.pack("<I", len(data)) + data


def _find_eocd(f: BinaryIO, file_size: int) -> tuple[int, bytes]:
  """Locate the ZIP End of Central Directory record and return (offset, bytes)."""
  min_eocd = 22
  max_comment = 0xFFFF
  search_len = min(file_size, min_eocd + max_comment)
  f.seek(file_size - search_len)
  tail = f.read(search_len)

  pos = tail.rfind(EOCD_SIG)
  while pos != -1:
    comment_len = struct.unpack_from("<H", tail, pos + 20)[0]
    if pos + min_eocd + comment_len == len(tail):
      eocd_offset = file_size - search_len + pos
      return eocd_offset, tail[pos:]
    pos = tail.rfind(EOCD_SIG, 0, pos)

  raise ValueError("Not a valid ZIP/APK file: End of Central Directory not found.")


def _parse_central_directory(f: BinaryIO, file_size: int) -> list[_ZipEntry]:
  eocd_offset, eocd = _find_eocd(f, file_size)
  disk_num, cd_disk, _disk_entries, total_entries, cd_size, cd_offset, _ = struct.unpack_from("<HHHHIIH", eocd, 4)
  if disk_num != 0 or cd_disk != 0:
    raise ValueError("Multi-disk ZIP archives are not supported.")
  if total_entries == 0xFFFF or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
    raise ValueError("ZIP64 archives are not supported.")
  if cd_offset + cd_size > eocd_offset:
    raise ValueError("Corrupt ZIP: Central Directory extends past EOCD.")

  f.seek(cd_offset)
  cd_data = f.read(cd_size)
  entries: list[_ZipEntry] = []
  pos = 0
  for _ in range(total_entries):
    if pos + 46 > len(cd_data) or cd_data[pos : pos + 4] != CDH_SIG:
      raise ValueError("Corrupt ZIP: invalid Central Directory header.")
    (
      create_version,
      extract_version,
      flag_bits,
      compress_type,
      mod_time,
      mod_date,
      crc32,
      compress_size,
      file_size_entry,
      name_len,
      extra_len,
      comment_len,
      _disk_start,
      internal_attr,
      external_attr,
      local_header_offset,
    ) = struct.unpack_from("<HHHHHHIIIHHHHHII", cd_data, pos + 4)
    pos += 46
    name_bytes = cd_data[pos : pos + name_len]
    pos += name_len
    cd_extra = cd_data[pos : pos + extra_len]
    pos += extra_len
    comment = cd_data[pos : pos + comment_len]
    pos += comment_len

    entries.append(
      _ZipEntry(
        create_version=create_version,
        extract_version=extract_version,
        flag_bits=flag_bits,
        compress_type=compress_type,
        mod_time=mod_time,
        mod_date=mod_date,
        crc32=crc32,
        compress_size=compress_size,
        file_size=file_size_entry,
        internal_attr=internal_attr,
        external_attr=external_attr,
        local_header_offset=local_header_offset,
        name_bytes=name_bytes,
        cd_extra=cd_extra,
        comment=comment,
      )
    )
  return entries


def _strip_alignment_padding(extra: bytes) -> bytes:
  """Strip prior zipalign padding while preserving valid ZIP extra subrecords."""
  cleaned = bytearray()
  pos = 0
  n = len(extra)
  while pos + 4 <= n:
    header_id, data_size = struct.unpack_from("<HH", extra, pos)
    end = pos + 4 + data_size
    if end > n:
      break
    # Drop Android zipalign's 0xD935 alignment block and empty 0x0000 zero padding.
    if header_id not in (0x0000, 0xD935):
      cleaned.extend(extra[pos:end])
    pos = end
  return bytes(cleaned)


def _alignment_for_entry(entry: _ZipEntry) -> int:
  if entry.compress_type != ZIP_STORED:
    return 1
  if entry.name.endswith(".so"):
    return DEFAULT_SO_ALIGNMENT
  return DEFAULT_STORED_ALIGNMENT


def _copy_bytes(src: BinaryIO, dst: BinaryIO, count: int) -> None:
  remaining = count
  while remaining > 0:
    chunk = src.read(min(remaining, CHUNK_SIZE))
    if not chunk:
      raise ValueError("Unexpected EOF while copying ZIP entry data.")
    dst.write(chunk)
    remaining -= len(chunk)


def align_apk(src_path: Path, dst_path: Path) -> tuple[int, bytes, bytes]:
  """Repack ``src_path`` into ``dst_path`` with aligned STORED entries and no old signatures.

  Strips existing JAR v1 signature files (``META-INF/MANIFEST.MF``, ``*.SF``,
  ``*.RSA``/``*.DSA``/``*.EC``) and any prior APK Signing Block. Returns
  ``(cd_offset, central_directory_bytes, eocd_bytes)``.
  """
  file_size = src_path.stat().st_size
  with src_path.open("rb") as src:
    entries = _parse_central_directory(src, file_size)
    kept = [e for e in entries if not _V1_SIG_RE.match(e.name)]

    cd_records = bytearray()
    with dst_path.open("wb") as dst:
      for entry in kept:
        src.seek(entry.local_header_offset)
        lfh = src.read(30)
        if len(lfh) != 30 or lfh[:4] != LFH_SIG:
          raise ValueError(f"Corrupt ZIP: bad Local File Header for {entry.name!r}.")
        lfh_name_len, lfh_extra_len = struct.unpack_from("<HH", lfh, 26)
        src.seek(lfh_name_len, 1)
        lfh_extra = src.read(lfh_extra_len)

        clean_extra = _strip_alignment_padding(lfh_extra)
        new_offset = dst.tell()

        alignment = _alignment_for_entry(entry)
        if alignment > 1:
          data_offset = new_offset + 30 + len(entry.name_bytes) + len(clean_extra)
          pad = (alignment - (data_offset % alignment)) % alignment
          if len(clean_extra) + pad > 0xFFFF:
            raise ValueError(f"Extra field overflow aligning {entry.name!r}.")
          local_extra = clean_extra + (b"\x00" * pad)
        else:
          local_extra = clean_extra

        # Clear bit 3 (data descriptor): we always write CRC and sizes in the local header.
        flag_bits = entry.flag_bits & ~0x0008

        new_lfh = struct.pack(
          "<4sHHHHHIIIHH",
          LFH_SIG,
          entry.extract_version,
          flag_bits,
          entry.compress_type,
          entry.mod_time,
          entry.mod_date,
          entry.crc32,
          entry.compress_size,
          entry.file_size,
          len(entry.name_bytes),
          len(local_extra),
        )
        dst.write(new_lfh)
        dst.write(entry.name_bytes)
        dst.write(local_extra)
        _copy_bytes(src, dst, entry.compress_size)

        if new_offset > 0xFFFFFFFF:
          raise ValueError("APK exceeds 4 GiB ZIP32 limit.")

        cd_records.extend(
          struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            CDH_SIG,
            entry.create_version,
            entry.extract_version,
            flag_bits,
            entry.compress_type,
            entry.mod_time,
            entry.mod_date,
            entry.crc32,
            entry.compress_size,
            entry.file_size,
            len(entry.name_bytes),
            len(entry.cd_extra),
            len(entry.comment),
            0,
            entry.internal_attr,
            entry.external_attr,
            new_offset,
          )
        )
        cd_records.extend(entry.name_bytes)
        cd_records.extend(entry.cd_extra)
        cd_records.extend(entry.comment)

      cd_offset = dst.tell()
      if cd_offset > 0xFFFFFFFF or len(cd_records) > 0xFFFFFFFF or len(kept) > 0xFFFF:
        raise ValueError("APK exceeds ZIP32 limits.")

      cd_bytes = bytes(cd_records)
      eocd = struct.pack(
        "<4sHHHHIIH",
        EOCD_SIG,
        0,
        0,
        len(kept),
        len(kept),
        len(cd_bytes),
        cd_offset,
        0,
      )
      dst.write(cd_bytes)
      dst.write(eocd)

  return cd_offset, cd_bytes, eocd


def _chunked_sha256_file_section(f: BinaryIO, offset: int, length: int, digests: list[bytes]) -> None:
  f.seek(offset)
  remaining = length
  while remaining > 0:
    chunk = f.read(min(remaining, CHUNK_SIZE))
    if not chunk:
      raise ValueError("Unexpected EOF while hashing APK section.")
    h = hashlib.sha256()
    h.update(b"\xa5")
    h.update(struct.pack("<I", len(chunk)))
    h.update(chunk)
    digests.append(h.digest())
    remaining -= len(chunk)


def _chunked_sha256_bytes(data: bytes, digests: list[bytes]) -> None:
  view = memoryview(data)
  for start in range(0, len(view), CHUNK_SIZE):
    chunk = view[start : start + CHUNK_SIZE]
    h = hashlib.sha256()
    h.update(b"\xa5")
    h.update(struct.pack("<I", len(chunk)))
    h.update(chunk)
    digests.append(h.digest())


def _compute_v2_content_digest(apk_path: Path, cd_offset: int, cd_bytes: bytes, eocd_for_digest: bytes) -> bytes:
  """Compute the APK Signature Scheme v2 chunked SHA-256 content digest."""
  chunk_digests: list[bytes] = []
  with apk_path.open("rb") as f:
    _chunked_sha256_file_section(f, 0, cd_offset, chunk_digests)
  _chunked_sha256_bytes(cd_bytes, chunk_digests)
  _chunked_sha256_bytes(eocd_for_digest, chunk_digests)

  top = hashlib.sha256()
  top.update(b"\x5a")
  top.update(struct.pack("<I", len(chunk_digests)))
  for d in chunk_digests:
    top.update(d)
  return top.digest()


def _build_signing_block(v2_value: bytes) -> bytes:
  v2_pair = struct.pack("<QI", 4 + len(v2_value), APK_SIGNATURE_SCHEME_V2_BLOCK_ID) + v2_value
  pairs = v2_pair

  # Pad APK Signing Block total size (8 + len(pairs) + 8 + 16) to a 4096-byte multiple.
  total_unpadded = 8 + len(pairs) + 8 + len(APK_SIG_BLOCK_MAGIC)
  rem = total_unpadded % APK_SIG_BLOCK_ALIGNMENT
  if rem != 0:
    pad_needed = APK_SIG_BLOCK_ALIGNMENT - rem
    if pad_needed < 12:
      pad_needed += APK_SIG_BLOCK_ALIGNMENT
    pad_payload_len = pad_needed - 12  # 8-byte pair length + 4-byte block ID
    pad_pair = struct.pack("<QI", 4 + pad_payload_len, VERITY_PADDING_BLOCK_ID) + (b"\x00" * pad_payload_len)
    pairs += pad_pair

  size_of_block = len(pairs) + 8 + len(APK_SIG_BLOCK_MAGIC)
  return struct.pack("<Q", size_of_block) + pairs + struct.pack("<Q", size_of_block) + APK_SIG_BLOCK_MAGIC


def align_and_sign_apk(
  src_apk: Path,
  dst_apk: Path,
  keystore_path: Path,
  *,
  password: str,
) -> None:
  """Align ``src_apk`` and sign it with APK Signature Scheme v2 using a PKCS12 keystore."""
  private_key, cert, extra_certs = pkcs12.load_key_and_certificates(
    keystore_path.read_bytes(),
    password.encode("utf-8"),
  )
  if private_key is None or cert is None:
    raise ValueError(f"Keystore {keystore_path} does not contain a private key and certificate.")

  if isinstance(private_key, rsa.RSAPrivateKey):
    sig_alg_id = SIG_RSA_PKCS1_V1_5_WITH_SHA256
  elif isinstance(private_key, ec.EllipticCurvePrivateKey):
    sig_alg_id = SIG_ECDSA_WITH_SHA256
  else:
    raise TypeError(f"Unsupported signing key type: {type(private_key).__name__}")

  # Align into dst_apk first; EOCD's cd_offset already equals len(section 1), which is
  # exactly what APK Signature Scheme v2 requires for the EOCD digest.
  cd_offset, cd_bytes, eocd_for_digest = align_apk(src_apk, dst_apk)

  content_digest = _compute_v2_content_digest(dst_apk, cd_offset, cd_bytes, eocd_for_digest)

  cert_chain = [cert, *(extra_certs or [])]
  certs_der = b"".join(_lp32(c.public_bytes(serialization.Encoding.DER)) for c in cert_chain)
  digests_field = _lp32(struct.pack("<I", sig_alg_id) + _lp32(content_digest))
  signed_data = _lp32(digests_field) + _lp32(certs_der) + _lp32(b"")

  if isinstance(private_key, rsa.RSAPrivateKey):
    signature = private_key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
  else:
    signature = private_key.sign(signed_data, ec.ECDSA(hashes.SHA256()))

  signatures_field = _lp32(struct.pack("<I", sig_alg_id) + _lp32(signature))
  pub_key_der = cert.public_key().public_bytes(
    serialization.Encoding.DER,
    serialization.PublicFormat.SubjectPublicKeyInfo,
  )
  signer = _lp32(signed_data) + _lp32(signatures_field) + _lp32(pub_key_der)
  v2_value = _lp32(_lp32(signer))
  signing_block = _build_signing_block(v2_value)

  new_cd_offset = cd_offset + len(signing_block)
  if new_cd_offset > 0xFFFFFFFF:
    raise ValueError("Signed APK exceeds 4 GiB ZIP32 limit.")

  final_eocd = eocd_for_digest[:16] + struct.pack("<I", new_cd_offset) + eocd_for_digest[20:]

  # Insert the APK Signing Block right at cd_offset, followed by the Central Directory and updated EOCD.
  with dst_apk.open("r+b") as f:
    f.seek(cd_offset)
    f.write(signing_block)
    f.write(cd_bytes)
    f.write(final_eocd)
    f.truncate()


def _read_lp32(buf: bytes, pos: int) -> tuple[bytes, int]:
  if pos + 4 > len(buf):
    raise ValueError("Truncated length-prefixed field.")
  length = struct.unpack_from("<I", buf, pos)[0]
  end = pos + 4 + length
  if end > len(buf):
    raise ValueError("Truncated length-prefixed payload.")
  return buf[pos + 4 : end], end


def apk_v2_signer_certs(apk_path: Path) -> list[bytes]:
  """Return DER-encoded signing certificates from an APK's v2 Signing Block, or [] if absent."""
  file_size = apk_path.stat().st_size
  with apk_path.open("rb") as f:
    _, eocd = _find_eocd(f, file_size)
    cd_offset = struct.unpack_from("<I", eocd, 16)[0]
    if cd_offset < 32:
      return []
    f.seek(cd_offset - 24)
    footer_size, magic = struct.unpack("<Q16s", f.read(24))
    if magic != APK_SIG_BLOCK_MAGIC:
      return []
    total_size = footer_size + 8
    block_start = cd_offset - total_size
    if block_start < 0:
      return []
    f.seek(block_start)
    header_size = struct.unpack("<Q", f.read(8))[0]
    if header_size != footer_size:
      return []
    pairs_bytes = f.read(footer_size - 24)

  certs: list[bytes] = []
  pos = 0
  while pos + 12 <= len(pairs_bytes):
    pair_len, block_id = struct.unpack_from("<QI", pairs_bytes, pos)
    end = pos + 8 + pair_len
    if end > len(pairs_bytes) or pair_len < 4:
      break
    if block_id == APK_SIGNATURE_SCHEME_V2_BLOCK_ID:
      v2_val = pairs_bytes[pos + 12 : end]
      signers_seq, _ = _read_lp32(v2_val, 0)
      spos = 0
      while spos < len(signers_seq):
        signer, spos = _read_lp32(signers_seq, spos)
        signed_data, _ = _read_lp32(signer, 0)
        _, after_digests = _read_lp32(signed_data, 0)
        certs_seq, _ = _read_lp32(signed_data, after_digests)
        cpos = 0
        if cpos < len(certs_seq):
          leaf_cert, _ = _read_lp32(certs_seq, cpos)
          certs.append(leaf_cert)
    pos = end
  return certs


def apk_signed_by_keystore(apk_path: Path, keystore_path: Path, *, password: str) -> bool:
  """Return True if ``apk_path`` carries an APK v2 signature from ``keystore_path``'s certificate."""
  _, cert, _ = pkcs12.load_key_and_certificates(keystore_path.read_bytes(), password.encode("utf-8"))
  if cert is None:
    return False
  expected_der = cert.public_bytes(serialization.Encoding.DER)
  try:
    return expected_der in apk_v2_signer_certs(apk_path)
  except (ValueError, OSError):
    return False
