"""Cross-platform portable & OS-default data/tables directory resolution and frozen resource path."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from ml_inventory.domain.enums import ModoBase
from ml_inventory.domain.errors import ValidationError

APP_DIR_NAME = "ControleEstoqueML"
PILOT_DIR_NAME = "ControleEstoqueML-Piloto"
PORTABLE_DATA_DIR_NAME = "dados"
PORTABLE_PILOT_DATA_DIR_NAME = "dados-piloto"
TABLES_DIR_NAME = "tabelas"
PILOT_TABLES_DIR_NAME = "tabelas-piloto"
DEFAULT_DB_FILENAME = "inventory.db"


def normalize_modo_base(raw: str | ModoBase | None) -> ModoBase:
    """Normalize environment/CLI mode aliases to canonical `ModoBase`."""
    if raw is None:
        return ModoBase.REAL
    if isinstance(raw, ModoBase):
        return raw
    cleaned = str(raw).strip().upper()
    if not cleaned or cleaned == "REAL":
        return ModoBase.REAL
    if cleaned in {"PILOTO", "PILOTO_TESTE", "TESTE", "PILOT"}:
        return ModoBase.PILOTO_TESTE
    raise ValidationError(f"Modo de base inválido: {raw!r}. Use 'REAL' ou 'PILOTO_TESTE'.")


def _probe_dir_writable(directory: Path) -> bool:
    """Return True if a temporary file can be created and removed inside ``directory``."""
    probe: Path | None = None
    try:
        if not directory.is_dir():
            return False
        fd, probe_str = tempfile.mkstemp(prefix=".cefml_write_", dir=str(directory))
        probe = Path(probe_str)
        os.close(fd)
        return True
    except OSError:
        return False
    finally:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass


def resolve_portable_app_root() -> Path | None:
    """Return the writable folder containing the frozen executable, or ``None`` if unavailable.

    When running from source (`sys.frozen` is False) or from a read-only system directory,
    returns ``None`` so callers fall back to standard OS data directories and preserve test behavior.
    """
    if not getattr(sys, "frozen", False):
        return None
    exe_path = Path(sys.executable)
    if sys.platform != "win32" and os.name != "nt":
        try:
            exe_path = exe_path.resolve()
        except OSError:
            pass
    app_root = exe_path.parent
    if _probe_dir_writable(app_root):
        return app_root
    return None


def resolve_data_dir(
    explicit_dir: str | Path | None = None,
    *,
    modo: str | ModoBase | None = None,
) -> Path:
    """Resolve writable application data directory across portable mode, env overrides, Windows, and Linux.

    Priority:
    1. Explicit argument (`explicit_dir`)
    2. `CONTROLE_ESTOQUE_DATA_DIR` (or fallback `ML_INVENTORY_DATA_DIR`)
    3. Portable frozen app folder (`<exe_dir>/dados` or `<exe_dir>/dados-piloto`) when writable
    4. Windows: `%LOCALAPPDATA%\\ControleEstoqueML` (or `ControleEstoqueML-Piloto` in pilot mode)
    5. Linux/POSIX: `$XDG_DATA_HOME/ControleEstoqueML` or `~/.local/share/ControleEstoqueML`
    """
    if explicit_dir is not None and str(explicit_dir).strip():
        return Path(explicit_dir).expanduser()

    resolved_modo = normalize_modo_base(
        modo if modo is not None else os.environ.get("CONTROLE_ESTOQUE_MODO")
    )
    for env_key in ("CONTROLE_ESTOQUE_DATA_DIR", "ML_INVENTORY_DATA_DIR"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            env_dir = Path(env_val).expanduser()
            return env_dir / PILOT_DIR_NAME if resolved_modo == ModoBase.PILOTO_TESTE else env_dir

    portable_root = resolve_portable_app_root()
    if portable_root is not None:
        portable_name = (
            PORTABLE_PILOT_DATA_DIR_NAME
            if resolved_modo == ModoBase.PILOTO_TESTE
            else PORTABLE_DATA_DIR_NAME
        )
        return portable_root / portable_name

    dir_name = PILOT_DIR_NAME if resolved_modo == ModoBase.PILOTO_TESTE else APP_DIR_NAME

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / dir_name

    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    return base / dir_name


def resolve_tables_dir(
    explicit_dir: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
    modo: str | ModoBase | None = None,
) -> Path:
    """Resolve the visible `tabelas/` mirror directory for spreadsheets and AI readers.

    Priority:
    1. Explicit argument (`explicit_dir`)
    2. `CONTROLE_ESTOQUE_TABELAS_DIR`
    3. Sibling of portable `dados/` (`<app_root>/tabelas`) or `dados-piloto/` (`<app_root>/tabelas-piloto`)
       when `data_dir` is provided, else `<data_dir>/tabelas` (or `tabelas-piloto`)
    4. Portable frozen app folder (`<exe_dir>/tabelas` or `<exe_dir>/tabelas-piloto`)
    5. `<resolved_data_dir>/tabelas` (or `tabelas-piloto`)
    """
    if explicit_dir is not None and str(explicit_dir).strip():
        return Path(explicit_dir).expanduser()

    env_val = os.environ.get("CONTROLE_ESTOQUE_TABELAS_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()

    resolved_modo = normalize_modo_base(
        modo if modo is not None else os.environ.get("CONTROLE_ESTOQUE_MODO")
    )
    tables_name = (
        PILOT_TABLES_DIR_NAME
        if resolved_modo == ModoBase.PILOTO_TESTE
        else TABLES_DIR_NAME
    )

    if data_dir is not None and str(data_dir).strip():
        d_path = Path(data_dir).expanduser()
        if d_path.name == PORTABLE_DATA_DIR_NAME:
            return d_path.parent / TABLES_DIR_NAME
        if d_path.name == PORTABLE_PILOT_DATA_DIR_NAME:
            return d_path.parent / PILOT_TABLES_DIR_NAME
        return d_path / tables_name

    portable_root = resolve_portable_app_root()
    if portable_root is not None:
        return portable_root / tables_name

    return resolve_data_dir(modo=resolved_modo) / tables_name


def resolve_db_path(
    explicit_db: str | Path | None = None,
    *,
    explicit_data_dir: str | Path | None = None,
    modo: str | ModoBase | None = None,
) -> Path:
    """Resolve the active SQLite database path."""
    if explicit_db is not None and str(explicit_db).strip():
        return Path(explicit_db).expanduser()

    resolved_modo = normalize_modo_base(
        modo if modo is not None else os.environ.get("CONTROLE_ESTOQUE_MODO")
    )
    if resolved_modo == ModoBase.REAL:
        env_db = os.environ.get("CONTROLE_ESTOQUE_DB_PATH", "").strip()
        if env_db:
            return Path(env_db).expanduser()

    filename = "inventory-piloto.db" if resolved_modo == ModoBase.PILOTO_TESTE else DEFAULT_DB_FILENAME
    return resolve_data_dir(explicit_data_dir, modo=resolved_modo) / filename


def resolve_web_resource_dir() -> Path:
    """Resolve directory containing `templates/` and `static/`, supporting PyInstaller `_MEIPASS`."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(str(meipass)) / "ml_inventory" / "adapters" / "web"
        if bundled.exists():
            return bundled
    return Path(__file__).resolve().parent
