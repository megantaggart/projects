"""Pure manual, source-compatible qBittorrent password configuration.

This edits a stopped owner's existing INI bytes, not the official API password
setter. Callers own fencing, private NAS backup, protected memory and publication.
No credential, salt, hash or configuration bytes are printed or written here.
"""
import base64
import hashlib
import re
import secrets
from urllib.parse import unquote_to_bytes


KEY = b"WebUI\\Password_PBKDF2"
LAYOUTS = {b"Preferences": KEY, b"WebUI": b"Password_PBKDF2"}
SECTION = re.compile(rb"[ \t]*\[([^\[\]\r\n]+)\][ \t]*")
PASSWORD = re.compile(rb'(?P<prefix>[ \t]*(?:WebUI\\)?Password_PBKDF2[ \t]*=[ \t]*)(?P<quote>"?)'
                      rb'@ByteArray\((?P<payload>(?P<salt>[A-Za-z0-9+/=]+):(?P<key>[A-Za-z0-9+/=]+))\)'
                      rb'(?P=quote)[ \t]*')


def _canonical_base64(value, size):
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, base64.binascii.Error):
        raise ValueError("Incompatible stored password format") from None
    if len(decoded) != size or base64.b64encode(decoded) != value:
        raise ValueError("Incompatible stored password format")


def rotate_password_ini(data, new_password):
    """Return new bytes, changing only one canonical password payload.

    Unfamiliar INI escaping/serialization is refused rather than interpreted.
    The existing quote convention and every byte outside the payload survive.
    """
    if (not isinstance(data, bytes) or not data or b"\x00" in data
            or data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))
            or b"\r" in data.replace(b"\r\n", b"")):
        raise ValueError("Unambiguous UTF-8 INI bytes required")
    try:
        data.decode("utf-8")
    except UnicodeError:
        raise ValueError("Unambiguous UTF-8 INI bytes required") from None
    if not isinstance(new_password, str) or not new_password or any(char in new_password for char in "\r\n\x00"):
        raise ValueError("Unsupported password text")
    try:
        password = new_password.encode("utf-8")
    except UnicodeError:
        raise ValueError("Unsupported password text") from None
    lines = data.splitlines(keepends=True)
    sections = set(); current = None; found = []
    for index, line in enumerate(lines):
        content = line[:-2] if line.endswith(b"\r\n") else line[:-1] if line.endswith(b"\n") else line
        stripped = content.lstrip(b" \t")
        if not stripped or stripped.startswith((b";", b"#")):
            continue
        if stripped.startswith(b"["):
            match = SECTION.fullmatch(content)
            if not match:
                raise ValueError("Malformed INI section")
            name = match[1]
            identity = name.lower()
            if b"%" in name or identity in sections:
                raise ValueError("Duplicate or ambiguous INI section")
            group = identity.replace(b"\\", b"/").split(b"/")[0]
            if group in {b"preferences", b"webui"} and name not in LAYOUTS:
                raise ValueError("Ambiguous password configuration section")
            sections.add(identity); current = name
            continue
        key = content.split(b"=", 1)[0].strip(b" \t")
        if current in LAYOUTS and b"%" in key:
            raise ValueError("Escaped password configuration keys are ambiguous")
        # Qt INI keys can percent-escape ASCII or use %Uhhhh. Detect a hidden
        # second WebUI password path even outside the canonical section.
        decoded = re.sub(rb"%U([0-9a-fA-F]{4})", lambda match:
                         bytes([int(match[1], 16)]) if int(match[1], 16) < 128 else b"\x80", key)
        normalized = unquote_to_bytes(decoded).strip(b'"').replace(b"/", b"\\").lower()
        if normalized.endswith(KEY.lower()) or normalized == b"password_pbkdf2":
            if current not in LAYOUTS or key != LAYOUTS[current]:
                raise ValueError("Ambiguous WebUI password key")
            match = PASSWORD.fullmatch(content)
            if not match:
                raise ValueError("Incompatible stored password format")
            _canonical_base64(match["salt"], 16); _canonical_base64(match["key"], 64)
            found.append((index, match.span("payload")))
    if len(found) != 1:
        raise ValueError("Exactly one canonical WebUI password key required")
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha512", password, salt, 100000, dklen=64)
    replacement = base64.b64encode(salt) + b":" + base64.b64encode(derived)
    index, (start, end) = found[0]
    lines[index] = lines[index][:start] + replacement + lines[index][end:]
    return b"".join(lines)
