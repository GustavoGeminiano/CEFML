"""Linux Mint / Freedesktop desktop integration helpers for CEFML."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ml_inventory.adapters.web.paths import resolve_web_resource_dir

DESKTOP_ENTRY_ID = "controle-estoque-ml"
DESKTOP_SHORTCUT_FILENAME = "CEFML.desktop"
LINUX_APP_DIR_NAME = "CEFML"
LINUX_INSTALLED_BINARY_NAME = "ControleEstoqueML"
ICON_NAME = "controle-estoque-ml"


@dataclass(frozen=True)
class LinuxDesktopInstallResult:
    """Paths written while installing Linux Mint desktop integration."""

    exec_command: str
    binary_path: Path | None
    icon_path: Path | None
    desktop_entry_path: Path
    desktop_shortcut_path: Path | None
    app_dir: Path | None = None
    tables_dir: Path | None = None
    data_dir: Path | None = None
    cli_symlink_path: Path | None = None


def build_clean_desktop_env(
    base_env: Mapping[str, str] | None = None,
    *,
    is_frozen: bool | None = None,
) -> dict[str, str]:
    """Return a copy of the environment safe for spawning desktop apps from PyInstaller.

    On POSIX, PyInstaller points ``LD_LIBRARY_PATH`` at its temporary bundle directory,
    which often breaks ``xdg-open``, browsers, ``zenity``, and ``gio`` on Linux Mint.
    """
    source = os.environ if base_env is None else base_env
    env = {
        key: value
        for key, value in source.items()
        if key != "_MEIPASS2" and not key.startswith("_PYI_")
    }
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else is_frozen
    if os.name != "nt":
        if "LD_LIBRARY_PATH_ORIG" in env:
            orig = env.pop("LD_LIBRARY_PATH_ORIG")
            if orig:
                env["LD_LIBRARY_PATH"] = orig
            else:
                env.pop("LD_LIBRARY_PATH", None)
        elif frozen:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def _escape_exec_arg(value: str) -> str:
    """Quote an argument according to the Freedesktop Desktop Entry Exec specification."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
    )
    return f'"{escaped}"'


def _escape_desktop_value(value: str) -> str:
    """Keep single-line Desktop Entry values free of control newlines."""
    return value.replace("\r", " ").replace("\n", " ").strip()


def resolve_linux_desktop_dir(home_dir: Path | None = None) -> Path | None:
    """Resolve the user's Desktop directory (Portuguese 'Área de Trabalho' or 'Desktop')."""
    if home_dir is None:
        xdg_user_dir = shutil.which("xdg-user-dir")
        if xdg_user_dir:
            try:
                proc = subprocess.run(
                    [xdg_user_dir, "DESKTOP"],
                    env=build_clean_desktop_env(),
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if proc.returncode == 0:
                    raw = proc.stdout.strip()
                    if raw:
                        candidate = Path(raw).expanduser()
                        home_resolved = Path.home().resolve()
                        if (
                            candidate.is_dir()
                            and candidate.resolve() != home_resolved
                        ):
                            return candidate
            except (OSError, subprocess.SubprocessError):
                pass
        home = Path.home()
    else:
        home = Path(home_dir).expanduser()

    for name in ("Área de Trabalho", "Desktop"):
        candidate = home / name
        if candidate.is_dir():
            return candidate
    return None


def _atomic_copy_executable(source: Path, destination: Path) -> None:
    """Atomically copy ``source`` to ``destination`` with mode 0755."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        try:
            if source.resolve() == destination.resolve():
                os.chmod(destination, 0o755)
                return
        except OSError:
            pass

    fd, tmp_str = tempfile.mkstemp(prefix=".ceml_bin_", dir=str(destination.parent))
    tmp_path = Path(tmp_str)
    try:
        with source.open("rb") as src_fh, os.fdopen(fd, "wb") as dst_fh:
            shutil.copyfileobj(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, destination)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _build_desktop_entry_text(
    *,
    exec_command: str,
    icon_value: str,
    working_dir: Path | None = None,
) -> str:
    safe_icon = _escape_desktop_value(icon_value)
    lines = [
        "[Desktop Entry]",
        "Version=1.0",
        "Type=Application",
        "Name=CEFML — Controle de Estoque ML",
        "GenericName=Controle de Estoque e Finanças",
        "Comment=Controle de Estoque e Finanças do Mercado Livre (local e offline)",
        f"Exec={exec_command}",
    ]
    if working_dir is not None:
        lines.append(f"Path={_escape_desktop_value(str(working_dir))}")
    lines.extend(
        [
            f"Icon={safe_icon}",
            "Terminal=false",
            "Categories=Office;Finance;",
            "Keywords=estoque;mercado livre;financas;cefml;ceml;",
            "StartupNotify=false",
            "Actions=Piloto;",
            "",
            "[Desktop Action Piloto]",
            "Name=Abrir em Modo Piloto (Teste)",
            f"Exec={exec_command} --piloto",
            "",
        ]
    )
    return "\n".join(lines)


def _run_best_effort(cmd: list[str], *, timeout: float = 5.0) -> None:
    try:
        subprocess.run(
            cmd,
            env=build_clean_desktop_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def install_linux_desktop_integration(
    *,
    home_dir: Path | None = None,
    xdg_data_home: Path | None = None,
    binary_source: Path | None = None,
    create_desktop_shortcut: bool = True,
    refresh_caches: bool = True,
) -> LinuxDesktopInstallResult:
    """Install the CEFML binary (when frozen or provided), icon, menu entry, and optional Desktop shortcut."""
    if os.name == "nt" or sys.platform == "win32":
        raise RuntimeError(
            "A integração de menu/atalho Linux (--install-desktop) está disponível apenas no Linux."
        )

    home = (Path(home_dir) if home_dir is not None else Path.home()).expanduser()
    if xdg_data_home is not None:
        data_home = Path(xdg_data_home).expanduser()
    else:
        env_xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        data_home = Path(env_xdg).expanduser() if env_xdg else home / ".local" / "share"

    app_dir: Path | None = None
    tables_dir: Path | None = None
    data_dir: Path | None = None
    cli_symlink_path: Path | None = None
    installed_binary: Path | None = None
    if binary_source is not None or getattr(sys, "frozen", False):
        source = Path(binary_source if binary_source is not None else sys.executable).resolve()
        app_dir = home / LINUX_APP_DIR_NAME
        tables_dir = app_dir / "tabelas"
        data_dir = app_dir / "dados"
        app_dir.mkdir(parents=True, exist_ok=True)
        tables_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)
        installed_binary = app_dir / LINUX_INSTALLED_BINARY_NAME
        _atomic_copy_executable(source, installed_binary)
        exec_command = _escape_exec_arg(str(installed_binary))
        local_bin = home / ".local" / "bin"
        symlink_candidate = local_bin / LINUX_INSTALLED_BINARY_NAME
        try:
            if not symlink_candidate.exists() or symlink_candidate.is_symlink():
                local_bin.mkdir(parents=True, exist_ok=True)
                if symlink_candidate.is_symlink() or symlink_candidate.exists():
                    symlink_candidate.unlink(missing_ok=True)
                symlink_candidate.symlink_to(installed_binary)
                cli_symlink_path = symlink_candidate
        except OSError:
            cli_symlink_path = None
    else:
        sibling_cli = Path(sys.executable).parent / "controle-estoque-web"
        if sibling_cli.is_file():
            exec_command = _escape_exec_arg(str(sibling_cli))
        else:
            exec_command = f"{_escape_exec_arg(sys.executable)} -m ml_inventory.launcher"

    icon_source = resolve_web_resource_dir() / "static" / "ceml-icon.png"
    icon_dest: Path | None = None
    icon_value = ICON_NAME
    if icon_source.is_file():
        icon_dest = data_home / "icons" / "hicolor" / "512x512" / "apps" / f"{ICON_NAME}.png"
        icon_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon_source, icon_dest)
        os.chmod(icon_dest, 0o644)
        icon_value = str(icon_dest)

    desktop_text = _build_desktop_entry_text(
        exec_command=exec_command,
        icon_value=icon_value,
        working_dir=app_dir,
    )

    applications_dir = data_home / "applications"
    applications_dir.mkdir(parents=True, exist_ok=True)
    desktop_entry_path = applications_dir / f"{DESKTOP_ENTRY_ID}.desktop"
    desktop_entry_path.write_text(desktop_text, encoding="utf-8", newline="\n")
    os.chmod(desktop_entry_path, 0o644)

    desktop_shortcut_path: Path | None = None
    if create_desktop_shortcut:
        desktop_dir = resolve_linux_desktop_dir(home_dir=home_dir)
        if desktop_dir is not None:
            desktop_shortcut_path = desktop_dir / DESKTOP_SHORTCUT_FILENAME
            desktop_shortcut_path.write_text(desktop_text, encoding="utf-8", newline="\n")
            os.chmod(desktop_shortcut_path, 0o755)
            if refresh_caches:
                gio = shutil.which("gio")
                if gio:
                    _run_best_effort([gio, "set", str(desktop_shortcut_path), "metadata::trusted", "true"])

    if refresh_caches:
        update_db = shutil.which("update-desktop-database")
        if update_db:
            _run_best_effort([update_db, str(applications_dir)])
        gtk_cache = shutil.which("gtk-update-icon-cache")
        hicolor_dir = data_home / "icons" / "hicolor"
        if gtk_cache and hicolor_dir.is_dir():
            _run_best_effort([gtk_cache, "-f", "-t", str(hicolor_dir)])

    return LinuxDesktopInstallResult(
        exec_command=exec_command,
        binary_path=installed_binary,
        icon_path=icon_dest,
        desktop_entry_path=desktop_entry_path,
        desktop_shortcut_path=desktop_shortcut_path,
        app_dir=app_dir,
        tables_dir=tables_dir,
        data_dir=data_dir,
        cli_symlink_path=cli_symlink_path,
    )


def uninstall_linux_desktop_integration(
    *,
    home_dir: Path | None = None,
    xdg_data_home: Path | None = None,
    remove_binary: bool = False,
    refresh_caches: bool = True,
) -> list[Path]:
    """Remove Linux desktop shortcuts, icon, and convenience symlink without deleting `dados/` or `tabelas/`."""
    if os.name == "nt" or sys.platform == "win32":
        raise RuntimeError(
            "A remoção de atalhos Linux (--uninstall-desktop) está disponível apenas no Linux."
        )

    home = (Path(home_dir) if home_dir is not None else Path.home()).expanduser()
    if xdg_data_home is not None:
        data_home = Path(xdg_data_home).expanduser()
    else:
        env_xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        data_home = Path(env_xdg).expanduser() if env_xdg else home / ".local" / "share"

    applications_dir = data_home / "applications"
    targets: list[Path] = [
        applications_dir / f"{DESKTOP_ENTRY_ID}.desktop",
        data_home / "icons" / "hicolor" / "512x512" / "apps" / f"{ICON_NAME}.png",
    ]
    desktop_dir = resolve_linux_desktop_dir(home_dir=home_dir)
    if desktop_dir is not None:
        targets.append(desktop_dir / DESKTOP_SHORTCUT_FILENAME)
    cli_symlink = home / ".local" / "bin" / LINUX_INSTALLED_BINARY_NAME
    if cli_symlink.is_symlink():
        targets.append(cli_symlink)
    if remove_binary:
        targets.append(home / LINUX_APP_DIR_NAME / LINUX_INSTALLED_BINARY_NAME)

    removed: list[Path] = []
    for path in targets:
        try:
            if path.is_file() or path.is_symlink():
                path.unlink()
                removed.append(path)
        except OSError:
            pass

    if refresh_caches:
        update_db = shutil.which("update-desktop-database")
        if update_db and applications_dir.is_dir():
            _run_best_effort([update_db, str(applications_dir)])
        gtk_cache = shutil.which("gtk-update-icon-cache")
        hicolor_dir = data_home / "icons" / "hicolor"
        if gtk_cache and hicolor_dir.is_dir():
            _run_best_effort([gtk_cache, "-f", "-t", str(hicolor_dir)])

    return removed
