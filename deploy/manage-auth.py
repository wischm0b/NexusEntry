from __future__ import annotations

import argparse
from dataclasses import replace
import getpass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from web_auth import AuthConfig, hash_password, load_auth_config, save_auth_config


def main() -> int:
    parser = argparse.ArgumentParser(description="NexusEntry-Webanmeldung verwalten")
    parser.add_argument(
        "--file",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "auth.json",
        help="Pfad zur lokalen Auth-Konfiguration",
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("status", help="Aktuellen Zustand ohne Geheimnisse anzeigen")

    configure = subparsers.add_parser("configure", help="Konto setzen und Schutz aktivieren")
    configure.add_argument("--username", default="admin")
    configure.add_argument("--console", action="store_true", help="Diagnosekonsole freigeben")
    configure.add_argument("--idle-minutes", type=int, default=30)
    configure.add_argument("--absolute-hours", type=int, default=8)

    subparsers.add_parser("disable", help="Login und Konsole für die Entwicklung deaktivieren")
    args = parser.parse_args()
    current = load_auth_config(args.file)

    if args.action == "status":
        print(f"Login: {'aktiv' if current.enabled else 'deaktiviert'}")
        print(f"Benutzer: {current.username}")
        print(f"Passwort: {'gesetzt' if current.password_hash else 'nicht gesetzt'}")
        print(f"Diagnosekonsole: {'aktiv' if current.enabled and current.console_enabled else 'deaktiviert'}")
        print(f"Timeout: {current.idle_timeout_minutes} Minuten / {current.absolute_timeout_hours} Stunden absolut")
        return 0

    if args.action == "disable":
        save_auth_config(
            args.file,
            replace(current, enabled=False, console_enabled=False),
        )
        print("Webanmeldung und Diagnosekonsole sind deaktiviert.")
        print("NexusEntry-Dienst neu starten, damit die Änderung wirksam wird.")
        return 0

    password = getpass.getpass("Neues Passwort (mindestens 15 Zeichen): ")
    repeated = getpass.getpass("Passwort wiederholen: ")
    if password != repeated:
        print("Die Passwörter stimmen nicht überein.", file=sys.stderr)
        return 2
    try:
        password_hash = hash_password(password)
        config = AuthConfig(
            enabled=True,
            username=args.username,
            password_hash=password_hash,
            console_enabled=bool(args.console),
            idle_timeout_minutes=max(5, min(240, args.idle_minutes)),
            absolute_timeout_hours=max(1, min(24, args.absolute_hours)),
        )
        save_auth_config(args.file, config)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print("Webanmeldung wurde aktiviert.")
    print(f"Diagnosekonsole: {'aktiv' if config.console_enabled else 'deaktiviert'}")
    print("Jetzt ausführen: sudo systemctl restart fingerprint-doorbell caddy")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
