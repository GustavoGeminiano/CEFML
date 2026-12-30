"""Tests for Linux Mint desktop integration, launcher behavior, cloud backups, and OS-aware UI."""

from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ml_inventory.adapters.sqlite import migrate_database
from ml_inventory.adapters.web import desktop_linux
from ml_inventory.adapters.web.app import create_app
from ml_inventory.application import updater
from ml_inventory.application.backups import BackupService
from ml_inventory import launcher


def test_build_clean_desktop_env_restores_ld_library_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_linux.os, "name", "posix")
    base_with_orig = {
        "PATH": "/usr/bin",
        "LD_LIBRARY_PATH": "/tmp/_MEI123",
        "LD_LIBRARY_PATH_ORIG": "/usr/lib/custom",
        "_MEIPASS2": "/tmp/_MEI123",
        "_PYI_ARCHIVE_FILE": "/home/user/.local/bin/ControleEstoqueML",
        "_PYI_PARENT_PROCESS_LEVEL": "1",
    }
    cleaned = desktop_linux.build_clean_desktop_env(base_with_orig, is_frozen=True)
    assert cleaned["LD_LIBRARY_PATH"] == "/usr/lib/custom"
    assert "LD_LIBRARY_PATH_ORIG" not in cleaned
    assert "_MEIPASS2" not in cleaned
    assert "_PYI_ARCHIVE_FILE" not in cleaned
    assert "_PYI_PARENT_PROCESS_LEVEL" not in cleaned
    assert cleaned["PATH"] == "/usr/bin"

    # When frozen without LD_LIBRARY_PATH_ORIG, removes LD_LIBRARY_PATH
    base_no_orig = {
        "LD_LIBRARY_PATH": "/tmp/_MEI123",
        "_PYI_ARCHIVE_FILE": "x",
    }
    cleaned_no_orig = desktop_linux.build_clean_desktop_env(base_no_orig, is_frozen=True)
    assert "LD_LIBRARY_PATH" not in cleaned_no_orig
    assert "_PYI_ARCHIVE_FILE" not in cleaned_no_orig

    # Empty LD_LIBRARY_PATH_ORIG also clears LD_LIBRARY_PATH
    base_empty_orig = {
        "LD_LIBRARY_PATH": "/tmp/_MEI123",
        "LD_LIBRARY_PATH_ORIG": "",
    }
    cleaned_empty = desktop_linux.build_clean_desktop_env(base_empty_orig, is_frozen=True)
    assert "LD_LIBRARY_PATH" not in cleaned_empty


@pytest.mark.skipif(sys.platform == "win32", reason="Linux desktop integration test")
def test_install_and_uninstall_linux_desktop_integration(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    desktop_dir = fake_home / "Área de Trabalho"
    xdg_data = fake_home / ".local" / "share"
    data_dir = xdg_data / "ControleEstoqueML"
    desktop_dir.mkdir(parents=True)
    data_dir.mkdir(parents=True)
    db_file = data_dir / "inventory.db"
    db_file.write_bytes(b"sqlite-sentinel")

    fake_bin_src = tmp_path / "dist" / "ControleEstoqueML-linux-x86_64"
    fake_bin_src.parent.mkdir(parents=True)
    fake_bin_src.write_bytes(b"\x7fELFfake")

    res = desktop_linux.install_linux_desktop_integration(
        home_dir=fake_home,
        xdg_data_home=xdg_data,
        binary_source=fake_bin_src,
        create_desktop_shortcut=True,
        refresh_caches=False,
    )

    assert res.app_dir == fake_home / "CEFML"
    assert res.tables_dir == fake_home / "CEFML" / "tabelas"
    assert res.data_dir == fake_home / "CEFML" / "dados"
    assert res.tables_dir.is_dir()
    assert res.data_dir.is_dir()
    assert res.binary_path == fake_home / "CEFML" / "ControleEstoqueML"
    assert res.binary_path.read_bytes() == b"\x7fELFfake"
    assert (stat.S_IMODE(res.binary_path.stat().st_mode) & 0o755) == 0o755
    assert res.cli_symlink_path == fake_home / ".local" / "bin" / "ControleEstoqueML"
    assert res.cli_symlink_path.is_symlink()

    assert res.icon_path is not None and res.icon_path.is_file()
    assert res.icon_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    assert res.desktop_entry_path.is_file()
    entry_text = res.desktop_entry_path.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in entry_text
    assert "Name=CEFML — Controle de Estoque ML" in entry_text
    assert f"Path={res.app_dir}" in entry_text
    assert f"Icon={res.icon_path}" in entry_text
    assert "[Desktop Action Piloto]" in entry_text
    assert "--piloto" in entry_text

    assert res.desktop_shortcut_path == desktop_dir / "CEFML.desktop"
    assert res.desktop_shortcut_path.is_file()
    assert (stat.S_IMODE(res.desktop_shortcut_path.stat().st_mode) & 0o111) != 0

    # Uninstall removes shortcuts, icon, and symlink while preserving DB, `dados/`, `tabelas/`, and binary
    removed = desktop_linux.uninstall_linux_desktop_integration(
        home_dir=fake_home,
        xdg_data_home=xdg_data,
        remove_binary=False,
        refresh_caches=False,
    )
    assert res.desktop_entry_path in removed
    assert res.icon_path in removed
    assert res.desktop_shortcut_path in removed
    assert res.cli_symlink_path in removed
    assert not res.desktop_entry_path.exists()
    assert not res.desktop_shortcut_path.exists()
    assert not res.cli_symlink_path.exists()
    assert res.binary_path.exists()
    assert res.tables_dir.is_dir()
    assert res.data_dir.is_dir()
    assert db_file.exists() and db_file.read_bytes() == b"sqlite-sentinel"


def test_launcher_cli_desktop_flags_and_windows_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, dict]] = []

    def _fake_install(**kw):
        calls.append(("install", kw))
        return desktop_linux.LinuxDesktopInstallResult(
            exec_command='"/x/ControleEstoqueML"',
            binary_path=tmp_path / "ControleEstoqueML",
            icon_path=tmp_path / "icon.png",
            desktop_entry_path=tmp_path / "controle-estoque-ml.desktop",
            desktop_shortcut_path=tmp_path / "CEFML.desktop",
        )

    monkeypatch.setattr(launcher, "install_linux_desktop_integration", _fake_install)
    assert launcher.main(["--install-desktop", "--no-desktop-shortcut"]) == 0
    assert calls == [("install", {"create_desktop_shortcut": False})]
    assert "Atalho no menu instalado" in capsys.readouterr().out

    monkeypatch.setattr(
        launcher,
        "uninstall_linux_desktop_integration",
        lambda: [tmp_path / "controle-estoque-ml.desktop"],
    )
    assert launcher.main(["--uninstall-desktop"]) == 0
    assert "Removidos 1 arquivo" in capsys.readouterr().out

    # Conflicting flags rejected
    assert launcher.main(["--install-desktop", "--uninstall-desktop"]) == 1

    # Windows rejects --install-desktop cleanly
    monkeypatch.setattr(desktop_linux.os, "name", "nt")
    with pytest.raises(RuntimeError, match="Linux"):
        desktop_linux.install_linux_desktop_integration(home_dir=tmp_path, refresh_caches=False)


def test_open_browser_url_and_fatal_error_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.os, "name", "posix")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI999")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/lib")

    popen_calls: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None)
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda cmd, **kw: popen_calls.append((list(cmd), dict(kw))) or object(),
    )
    assert launcher._open_browser_url("http://127.0.0.1:8765/") is True
    assert popen_calls[0][0] == ["/usr/bin/xdg-open", "http://127.0.0.1:8765/"]
    assert popen_calls[0][1]["env"]["LD_LIBRARY_PATH"] == "/usr/lib"
    assert popen_calls[0][1]["start_new_session"] is True

    # Fallback to webbrowser.open when xdg-open is absent
    wb_calls: list[str] = []
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: None)
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: wb_calls.append(url) or True)
    assert launcher._open_browser_url("http://127.0.0.1:8765/") is True
    assert wb_calls == ["http://127.0.0.1:8765/"]

    # Fatal error calls zenity when DISPLAY is set
    run_calls: list[list[str]] = []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(
        launcher.subprocess,
        "run",
        lambda cmd, **_kw: run_calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0),
    )
    launcher._show_fatal_error("Falha de teste")
    assert run_calls and run_calls[0][0] == "/usr/bin/zenity"
    assert "--error" in run_calls[0]

    # Headless does not invoke GUI dialogs
    run_calls.clear()
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    launcher._show_fatal_error("Falha headless")
    assert run_calls == []


def test_detect_cloud_backup_suggestions_linux_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    for name in ("GoogleDrive", "Insync", "pCloudDrive", "MEGAsync", "Nextcloud"):
        (fake_home / name).mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(var, raising=False)

    suggestions = BackupService.detect_cloud_backup_suggestions()
    labels = {item["label"] for item in suggestions}
    assert {"Google Drive", "Insync", "pCloud", "MEGA", "Nextcloud"}.issubset(labels)
    assert all(item["path"].endswith("Backups-CEML") for item in suggestions)


def test_os_aware_templates_and_static_icon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "os_ui.db"
    backup_dir = tmp_path / "backups"
    migrate_database(db_path, backup_dir=backup_dir)

    # Linux view
    monkeypatch.setattr(updater, "_is_windows", lambda: False)
    monkeypatch.setattr(updater, "_is_linux", lambda: True)
    app_linux = create_app(
        db_path,
        primary_backup_dir=backup_dir,
        run_startup_tasks=False,
        shutdown_callback=lambda: None,
    )
    with TestClient(app_linux, base_url="http://127.0.0.1:8765") as client:
        icon = client.get("/static/ceml-icon.png")
        assert icon.status_code == 200
        assert icon.content[:8] == b"\x89PNG\r\n\x1a\n"

        estoque = client.get("/estoque")
        assert estoque.status_code == 200
        assert "ceml-icon.png" in estoque.text
        assert "http://" not in estoque.text and "https://" not in estoque.text

        backup = client.get("/backup")
        assert backup.status_code == 200
        assert "/home/usuario/Google Drive/Backups-CEML" in backup.text

        encerrado = client.post("/encerrar")
        assert encerrado.status_code == 200
        assert "menu de aplicativos" in encerrado.text
        assert "ControleEstoqueML.exe" not in encerrado.text
        assert "http://" not in encerrado.text and "https://" not in encerrado.text

    # Windows view preserved
    monkeypatch.setattr(updater, "_is_windows", lambda: True)
    monkeypatch.setattr(updater, "_is_linux", lambda: False)
    app_win = create_app(
        db_path,
        primary_backup_dir=backup_dir,
        run_startup_tasks=False,
        shutdown_callback=lambda: None,
    )
    with TestClient(app_win, base_url="http://127.0.0.1:8765") as client:
        backup_win = client.get("/backup")
        assert backup_win.status_code == 200
        assert "OneDrive\\BackupsEstoque" in backup_win.text

        encerrado_win = client.post("/encerrar")
        assert encerrado_win.status_code == 200
        assert "ControleEstoqueML.exe" in encerrado_win.text


def test_linux_installer_workflow_and_guide_artifacts() -> None:
    root = Path(__file__).resolve().parents[1]
    installer = root / "scripts" / "instalar-linux.sh"
    wf = root / ".github" / "workflows" / "windows-build.yml"
    guide = root / "GUIA_LINUX_MINT.md"

    assert installer.is_file()
    if sys.platform != "win32":
        syntax = subprocess.run(["bash", "-n", str(installer)], capture_output=True, text=True, check=False)
        assert syntax.returncode == 0, syntax.stderr
    inst_text = installer.read_text(encoding="utf-8")
    assert "ControleEstoqueML-linux-x86_64" in inst_text
    assert "--install-desktop" in inst_text
    assert "sha256sum" in inst_text

    wf_text = wf.read_text(encoding="utf-8")
    assert "build-windows:" in wf_text
    assert "build-linux:" in wf_text
    assert "ubuntu-22.04" in wf_text
    assert "ControleEstoqueML-linux-x86_64" in wf_text
    assert "CEFML-linux-x86_64.tar.gz" in wf_text
    assert "CEFML-windows.zip" in wf_text
    assert "ControleEstoqueML.exe" in wf_text
    assert "instalar-linux.sh" in wf_text

    assert guide.is_file()
    guide_text = guide.read_text(encoding="utf-8")
    for token in ("Linux Mint", "instalar-linux.sh", "ml_integration.json", "DPAPI", "Atualizações", "--importar-lote"):
        assert token in guide_text
