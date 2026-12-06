"""Schwärzen von Secrets und Zugangsdaten für das Vorfall-Paket."""

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

import yaml
from pydantic import SecretStr

from bindaems.shared.config import Secrets

REDACTED: Final = "«geschwärzt»"

_ENV_PREFIX: Final = "BINDAEMS_"
_ENV_EXCLUDED: Final = frozenset({"BINDAEMS_VERSION"})
_MIN_LENGTH: Final = 6
_SECRET_KEY_PARTS: Final = ("password", "token", "secret", "api_key", "key")
_URL_USERINFO: Final = re.compile(r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]*@")


class Redactor:
    """Ersetzt bekannte Secret-Werte in Text und Bytes durch ``REDACTED``."""

    def __init__(self, values: Iterable[str]) -> None:
        # Kurze Werte würden harmlosen Text treffen; längere zuerst, damit
        # ein Wert, der in einem anderen enthalten ist, nicht zerstückelt wird.
        unique = {v for v in values if len(v) >= _MIN_LENGTH}
        self._values = sorted(unique, key=lambda v: (-len(v), v))

    def text(self, value: str) -> str:
        """Gibt ``value`` ohne Secret-Werte zurück."""
        for secret in self._values:
            value = value.replace(secret, REDACTED)
        return value

    def bytes(self, data: bytes) -> bytes:
        """Wie ``text`` für UTF-8-Daten; ungültige Bytes bleiben erhalten."""
        for secret in self._values:
            data = data.replace(secret.encode(), REDACTED.encode())
        return data


def redactor_from_env(secrets: Secrets | None, environ: Mapping[str, str]) -> Redactor:
    """Sammelt Secret-Werte aus ``secrets`` und den ``BINDAEMS_*``-Variablen."""
    values: list[str] = []
    if secrets is not None:
        for name in type(secrets).model_fields:
            field = getattr(secrets, name)
            if isinstance(field, SecretStr):
                values.append(field.get_secret_value())
    for name, value in environ.items():
        if name.startswith(_ENV_PREFIX) and name not in _ENV_EXCLUDED:
            values.append(value)
    return Redactor(values)


def _is_secret_key(name: object) -> bool:
    lowered = str(name).lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _clean(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: REDACTED if _is_secret_key(k) else _clean(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_clean(item) for item in node]
    if isinstance(node, str):
        return _URL_USERINFO.sub(r"\g<scheme>", node)
    return node


def redact_config(text: str) -> str:
    """Schwärzt Zugangsdaten in einer YAML-Konfiguration, Reihenfolge bleibt."""
    cleaned = _clean(yaml.safe_load(text))
    return yaml.safe_dump(cleaned, sort_keys=False, allow_unicode=True)
