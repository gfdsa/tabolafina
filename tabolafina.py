"""A small, read-only Enable Banking CLI for personal snapshots."""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


API_BASE = "https://api.enablebanking.com"
DEFAULT_CALLBACK_URL = "https://localhost:8765/callback"


class TabolafinaError(Exception):
    """A concise, user-facing error."""


def default_config_path() -> Path:
    config_root = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return config_root / "tabolafina" / "config.json"


def base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def read_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise TabolafinaError(
            f"No configuration at {path}. Run `tabolafina configure` first."
        )
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise TabolafinaError(f"Configuration at {path} is not valid JSON.") from error


def write_config(path: Path, config: dict[str, Any]) -> None:
    parent_was_present = path.parent.exists()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not parent_was_present:
        os.chmod(path.parent, 0o700)
    temporary_path = path.with_suffix(".tmp")
    temporary_path.write_text(json.dumps(config, indent=2) + "\n")
    os.chmod(temporary_path, 0o600)
    os.replace(temporary_path, path)


def make_jwt(config: dict[str, Any]) -> str:
    key_path = Path(config["key_path"]).expanduser()
    if not key_path.is_file():
        raise TabolafinaError(f"Private key file not found: {key_path}")
    private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    now = int(datetime.now(UTC).timestamp())
    header = {"typ": "JWT", "alg": "RS256", "kid": config["app_id"]}
    payload = {
        "iss": "enablebanking.com",
        "aud": "api.enablebanking.com",
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = ".".join(
        base64url(json.dumps(item, separators=(",", ":")).encode("utf-8"))
        for item in (header, payload)
    ).encode("ascii")
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input.decode('ascii')}.{base64url(signature)}"


def api_request(
    config: dict[str, Any], method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(
        f"{API_BASE}{path}",
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {make_jwt(config)}",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urlopen(request, timeout=45) as response:
            return json.loads(response.read())
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise TabolafinaError(f"Enable Banking returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise TabolafinaError(f"Could not reach Enable Banking: {error.reason}") from error


def get_session_id(session: dict[str, Any]) -> str:
    for field in ("session_id", "uid", "id"):
        value = session.get(field)
        if isinstance(value, str) and value:
            return value
    raise TabolafinaError("Enable Banking did not return a session ID.")


def get_account_id(account: Any) -> str:
    if isinstance(account, str):
        return account
    if isinstance(account, dict):
        for field in ("uid", "account_id", "id"):
            value = account.get(field)
            if isinstance(value, str) and value:
                return value
    raise TabolafinaError(f"Could not identify an account in: {account!r}")


def print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def command_configure(args: argparse.Namespace) -> None:
    key_path = args.key_path.expanduser().resolve()
    if not key_path.is_file():
        raise TabolafinaError(f"Private key file not found: {key_path}")
    write_config(
        args.config,
        {
            "app_id": args.app_id,
            "key_path": str(key_path),
            "callback_url": args.callback_url,
            "sessions": {},
        },
    )
    print(f"Configured Tabolafina at {args.config}.")


def command_banks(args: argparse.Namespace) -> None:
    config = read_config(args.config)
    print_json(api_request(config, "GET", f"/aspsps?{urlencode({'country': args.country})}"))


def command_authorize(args: argparse.Namespace) -> None:
    config = read_config(args.config)
    state = secrets.token_urlsafe(24)
    valid_until = datetime.now(UTC) + timedelta(days=args.days)
    response = api_request(
        config,
        "POST",
        "/auth",
        {
            "access": {"valid_until": valid_until.isoformat().replace("+00:00", "Z")},
            "aspsp": {"name": args.bank, "country": args.country},
            "state": state,
            "redirect_url": config["callback_url"],
            "psu_type": "personal",
        },
    )
    config["pending_authorization"] = {
        "alias": args.alias,
        "state": state,
        "created_at": datetime.now(UTC).isoformat(),
    }
    write_config(args.config, config)
    url = response.get("url")
    if not isinstance(url, str):
        raise TabolafinaError(f"Enable Banking did not return an authorization URL: {response}")
    print("Open this URL in your browser and complete bank consent:\n")
    print(url)
    print(
        "\nThe browser will return to your localhost callback. Copy that full URL from the "
        "address bar (even if the page cannot load), then run:\n\n"
        f"  tabolafina complete --alias {args.alias} --redirect-url 'PASTE_URL_HERE'"
    )


def command_complete(args: argparse.Namespace) -> None:
    config = read_config(args.config)
    query = parse_qs(urlparse(args.redirect_url).query)
    if query.get("error"):
        description = query.get("error_description", [""])[0]
        raise TabolafinaError(f"Bank authorization failed: {query['error'][0]} {description}".strip())
    code = query.get("code", [None])[0]
    state = query.get("state", [None])[0]
    pending = config.get("pending_authorization", {})
    if not code:
        raise TabolafinaError("The redirect URL has no authorization code.")
    if pending.get("state") != state:
        raise TabolafinaError("The redirect state does not match the authorization you started.")
    if pending.get("alias") != args.alias:
        raise TabolafinaError("This redirect belongs to a different account alias.")
    session = api_request(config, "POST", "/sessions", {"code": code})
    config.setdefault("sessions", {})[args.alias] = {
        "session_id": get_session_id(session),
        "authorised_at": datetime.now(UTC).isoformat(),
        "bank": args.alias,
    }
    config.pop("pending_authorization", None)
    write_config(args.config, config)
    print(f"Saved Enable Banking session for {args.alias}.")


def account_transactions(
    config: dict[str, Any], account_id: str, date_from: str, max_pages: int = 20
) -> list[Any]:
    transactions: list[Any] = []
    continuation_key: str | None = None
    for _ in range(max_pages):
        query: dict[str, str] = {"date_from": date_from}
        if continuation_key:
            query["continuation_key"] = continuation_key
        response = api_request(
            config,
            "GET",
            f"/accounts/{account_id}/transactions?{urlencode(query)}",
        )
        items = response.get("transactions", [])
        if isinstance(items, list):
            transactions.extend(items)
        continuation_key = response.get("continuation_key")
        if not continuation_key:
            break
    return transactions


def command_snapshot(args: argparse.Namespace) -> None:
    config = read_config(args.config)
    saved_sessions = config.get("sessions", {})
    aliases = list(saved_sessions) if args.all else [args.alias]
    if not aliases:
        raise TabolafinaError("No saved sessions. Run `tabolafina authorize` and `complete` first.")
    since = (datetime.now(UTC) - timedelta(days=args.days)).date().isoformat()
    accounts = []
    for alias in aliases:
        session_data = saved_sessions.get(alias)
        if not session_data:
            raise TabolafinaError(
                f"No session saved for {alias}. Run `tabolafina authorize` and `complete` first."
            )
        session = api_request(config, "GET", f"/sessions/{session_data['session_id']}")
        for account in session.get("accounts", []):
            account_id = get_account_id(account)
            details = api_request(config, "GET", f"/accounts/{account_id}/details")
            balances = api_request(config, "GET", f"/accounts/{account_id}/balances")
            account_snapshot: dict[str, Any] = {
                "source_alias": alias,
                "id": account_id,
                "authorised_account": account,
                "details": details,
                "balances": balances.get("balances", balances),
            }
            if args.transactions:
                account_snapshot["transactions"] = account_transactions(config, account_id, since)
            accounts.append(account_snapshot)
    print_json(
        {
            "as_of": datetime.now(UTC).isoformat(),
            "source": "enable-banking",
            "session_aliases": aliases,
            "transaction_date_from": since if args.transactions else None,
            "accounts": accounts,
        }
    )


def parser() -> argparse.ArgumentParser:
    argument_parser = argparse.ArgumentParser(
        prog="tabolafina", description="Personal, read-only Enable Banking snapshots"
    )
    argument_parser.add_argument("--config", type=Path, default=default_config_path())
    subcommands = argument_parser.add_subparsers(dest="command", required=True)

    configure = subcommands.add_parser("configure", help="save application configuration")
    configure.add_argument("--app-id", required=True)
    configure.add_argument("--key-path", type=Path, required=True)
    configure.add_argument("--callback-url", default=DEFAULT_CALLBACK_URL)
    configure.set_defaults(handler=command_configure)

    banks = subcommands.add_parser("banks", help="list banks available in a country")
    banks.add_argument("--country", required=True, help="two-letter ISO country code")
    banks.set_defaults(handler=command_banks)

    authorize = subcommands.add_parser("authorize", help="start account consent")
    authorize.add_argument("--bank", required=True, help="exact ASPSP name from `banks`")
    authorize.add_argument("--country", required=True, help="two-letter ISO country code")
    authorize.add_argument("--alias", required=True, help="local name, e.g. bbva")
    authorize.add_argument("--days", type=int, default=90, help="requested consent duration")
    authorize.set_defaults(handler=command_authorize)

    complete = subcommands.add_parser("complete", help="exchange a consent redirect URL for a session")
    complete.add_argument("--alias", required=True)
    complete.add_argument("--redirect-url", required=True)
    complete.set_defaults(handler=command_complete)

    snapshot = subcommands.add_parser("snapshot", help="print a balance and transaction JSON snapshot")
    snapshot_source = snapshot.add_mutually_exclusive_group(required=True)
    snapshot_source.add_argument("--alias")
    snapshot_source.add_argument("--all", action="store_true", help="include every saved session")
    snapshot.add_argument("--days", type=int, default=30)
    snapshot.add_argument("--transactions", action=argparse.BooleanOptionalAction, default=True)
    snapshot.set_defaults(handler=command_snapshot)
    return argument_parser


def main() -> None:
    args = parser().parse_args()
    try:
        args.handler(args)
    except (TabolafinaError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
