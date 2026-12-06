"""Tests für das Schwärzen von Secrets und Konfiguration im Vorfall-Paket."""

import yaml
from pydantic import SecretStr

from bindaems.app.incident.redact import REDACTED, Redactor, redact_config, redactor_from_env
from bindaems.shared.config import Secrets


def test_replaces_every_secret_value_longest_first() -> None:
    r = Redactor(["abcdef", "abcdefgh12"])
    assert r.text("x abcdefgh12 y abcdef") == f"x {REDACTED} y {REDACTED}"


def test_short_values_are_ignored() -> None:
    assert redactor_from_env(None, {"BINDAEMS_X": "1"}).text("1 2") == "1 2"


def test_version_is_not_a_secret() -> None:
    r = redactor_from_env(
        None,
        {"BINDAEMS_VERSION": "sha-5c35edb", "BINDAEMS_PING_URL": "https://hc-ping.com/uuid-123"},
    )
    assert r.text("sha-5c35edb https://hc-ping.com/uuid-123") == f"sha-5c35edb {REDACTED}"


def test_non_prefixed_environment_is_ignored() -> None:
    r = redactor_from_env(None, {"PATH": "/usr/local/bin"})
    assert r.text("/usr/local/bin") == "/usr/local/bin"


def test_secrets_object_values_are_collected() -> None:
    secrets = Secrets(internal_token=SecretStr("t" * 32), ha_token=SecretStr("ha-geheim"))
    r = redactor_from_env(secrets, {})
    assert "ha-geheim" not in r.text("ha-geheim")
    assert ("t" * 32) not in r.text("t" * 32)
    assert r.text("kein secret") == "kein secret"


def test_redact_config_keys_and_url_userinfo() -> None:
    out = yaml.safe_load(
        redact_config("influx:\n  url: http://u:p@influx:8086\n  username: ems\nha:\n  token: x\n")
    )
    assert out["influx"]["url"] == "http://influx:8086"
    assert out["influx"]["username"] == "ems"
    assert out["ha"]["token"] == REDACTED


def test_redact_config_keeps_order_and_handles_lists() -> None:
    text = redact_config("zeta: 1\nalpha:\n  - api_key: k\n  - name: n\nmqtt_password: p\n")
    assert text.index("zeta") < text.index("alpha")
    out = yaml.safe_load(text)
    assert out["alpha"][0]["api_key"] == REDACTED
    assert out["alpha"][1]["name"] == "n"
    assert out["mqtt_password"] == REDACTED


def test_bytes_redacts_utf8() -> None:
    assert Redactor(["geheim1"]).bytes("ä geheim1".encode()) == f"ä {REDACTED}".encode()


def test_url_userinfo_with_at_sign_in_password_is_fully_removed() -> None:
    out = yaml.safe_load(redact_config("url: http://u:p@ss@host:8086/x\n"))
    assert out["url"] == "http://host:8086/x"
