from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess


TEXT_SUFFIXES = {
    ".bat", ".cjs", ".cmd", ".conf", ".css", ".html", ".ini", ".java", ".js", ".json", ".md", ".mjs",
    ".ps1", ".py", ".service", ".sh", ".svg", ".txt", ".yaml", ".yml",
}
PATTERNS = (
    ("private IPv4-Adresse", re.compile(r"(?<!\d)(?:10\.\d{1,3}(?:\.\d{1,3}){2}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?!\d)")),
    ("absoluter Windows-Benutzerpfad", re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s]+")),
    ("UNC-Netzwerkpfad", re.compile(r"\\\\(?![.?]\\)[^\\\s]+\\[^\s]+")),
    ("privater Schlüssel", re.compile(r"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----")),
    ("mögliches Klartext-Passwort", re.compile(r"(?i)[\"']?(?:password|passwort|mqttPassword)[\"']?\s*[:=]\s*[\"'][^\"']{4,}[\"']")),
)


def tracked_files(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        root / line
        for line in result.stdout.splitlines()
        if line
        and (
            (root / line).suffix.lower() in TEXT_SUFFIXES
            or (root / line).name in {"Caddyfile", "Dockerfile"}
        )
    ]


def load_blocklist(root: Path) -> list[str]:
    path = root / ".release-blocklist.local"
    try:
        return [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    except OSError:
        return []


def scan(root: Path) -> list[tuple[Path, int, str, str]]:
    findings = []
    blocklist = load_blocklist(root)
    checker = Path(__file__).resolve()
    for path in tracked_files(root):
        if path.resolve() == checker:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(lines, 1):
            for label, pattern in PATTERNS:
                if pattern.search(line):
                    if label == "mögliches Klartext-Passwort" and any(
                        marker in line
                        for marker in ("********", "__WIFI__", "$(", "mqtt-secret")
                    ):
                        continue
                    findings.append((path, number, label, line.strip()))
            lowered = line.casefold()
            for term in blocklist:
                if term.casefold() in lowered:
                    findings.append((path, number, f"lokaler Sperrbegriff „{term}“", line.strip()))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Projekt vor einer öffentlichen Veröffentlichung prüfen")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.root.resolve()
    findings = scan(root)
    if not findings:
        print("Keine offensichtlichen privaten Werte in versionierten oder neuen Textdateien gefunden.")
        return 0
    print("Öffentliche Veröffentlichung blockiert:\n")
    for path, line, label, excerpt in findings:
        relative = path.relative_to(root)
        print(f"- {relative}:{line}: {label}\n  {excerpt[:180]}")
    print(
        "\nZusätzliche persönliche Namen/Hostnamen zeilenweise in "
        ".release-blocklist.local eintragen (Datei wird nicht versioniert)."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
