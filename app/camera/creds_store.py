"""Pro-Kamera Credential-Dateien (16.11., Mikes Wunsch).

Jede Kamera kann ihre Zugangsdaten in einer eigenen .env-Datei haben:
  CREDS_DIR/<cam_id>.env mit USER=/PW=-Zeilen, chmod 600.

Die Dateien liegen im Workdir (Bind-Mount) und überleben Container-
Recreates — dieselbe Lektion wie /root/.glynav.env (15.11.: ein Recreate
löschte die Datei, die .61 blieb schwarz, der PTZ-Cache dazu falsch).

Lesepriorität (implementiert in rtsp.py / app.py):
  1. cam.cred_file       — pro-Kamera-Datei (USER/PW)
  2. cam.token_cred_file — Legacy: gemeinsame .glynav.env (USER_61/PW)

Sicherheit: chmod 600, nur root lesbar, nie im Repo, nie im Log (der
Logger schreibt nur den Dateinamen und den User, nie das Passwort).
"""

import logging
import os
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger("creds_store")


def file_for(directory: Path, cam_id: str) -> Path:
    """Dateipfad für eine Kamera-ID (ID auf sichere Zeichen begrenzt)."""
    safe = "".join(c for c in cam_id if c.isalnum() or c in "_.-")
    return directory / f"{safe}.env"


def save(directory: Path, cam_id: str, user: str, passwd: str) -> str:
    """Credentials atomar schreiben (tmp + replace), chmod 600."""
    directory.mkdir(parents=True, exist_ok=True)
    path = file_for(directory, cam_id)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"USER={user}\nPW={passwd}\n", encoding="utf-8")
    tmp.replace(path)
    os.chmod(path, 0o600)
    # Kein Passwort im Log — nur Dateiname + User.
    logger.info("Credentials gespeichert: %s (USER=%s, PW=***)",
                path.name, user)
    return str(path)


def load(path: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """USER/PW aus einer pro-Kamera-Datei lesen (None wenn unlesbar)."""
    if not path:
        return None, None
    from camera.token_refresh import load_credential
    u = load_credential(path, "USER", "")
    w = load_credential(path, "PW", "")
    return (u or None, w or None)


def delete(directory: Path, cam_id: str) -> bool:
    """Credential-Datei löschen (z. B. bei Kamera-Entfernung)."""
    path = file_for(directory, cam_id)
    if path.exists():
        path.unlink()
        logger.info("Credential-Datei gelöscht: %s", path.name)
        return True
    return False
