"""Tests for portable CEFML/ folder resolution and the full CSV mirror for spreadsheets & AI."""

from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ml_inventory import launcher
from ml_inventory.adapters.sqlite import connect_sqlite, migrate_database, transaction
from ml_inventory.adapters.web import paths
from ml_inventory.adapters.web.app import create_app
from ml_inventory.application import csv_mirror, finance, personal_finance
from ml_inventory.application.services import InventoryService


def _read_csv_rows(csv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), f"Expected UTF-8 BOM in {csv_path.name}"
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return list(reader.fieldnames or ()), list(reader)


def test_portable_paths_resolution_frozen_and_readonly_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in (
        "CONTROLE_ESTOQUE_DATA_DIR",
        "ML_INVENTORY_DATA_DIR",
        "CONTROLE_ESTOQUE_DB_PATH",
        "CONTROLE_ESTOQUE_MODO",
        "CONTROLE_ESTOQUE_TABELAS_DIR",
    ):
        monkeypatch.delenv(var, raising=False)

    app_root = tmp_path / "CEFML"
    app_root.mkdir()
    fake_exe = app_root / "ControleEstoqueML"
    fake_exe.write_bytes(b"\x7fELF")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr(paths, "_probe_dir_writable", lambda p: p == app_root)

    assert paths.resolve_portable_app_root() == app_root
    assert paths.resolve_data_dir(modo="real") == app_root / "dados"
    assert paths.resolve_data_dir(modo="piloto") == app_root / "dados-piloto"
    assert paths.resolve_tables_dir(modo="real") == app_root / "tabelas"
    assert paths.resolve_tables_dir(modo="piloto") == app_root / "tabelas-piloto"
    assert paths.resolve_tables_dir(data_dir=app_root / "dados") == app_root / "tabelas"
    assert paths.resolve_tables_dir(data_dir=app_root / "dados-piloto") == app_root / "tabelas-piloto"
    assert paths.resolve_db_path(modo="real") == app_root / "dados" / "inventory.db"
    assert paths.resolve_db_path(modo="piloto") == app_root / "dados-piloto" / "inventory-piloto.db"

    # Read-only frozen folder falls back to OS default
    monkeypatch.setattr(paths, "_probe_dir_writable", lambda _p: False)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    assert paths.resolve_portable_app_root() is None
    assert paths.resolve_data_dir(modo="real") == xdg / paths.APP_DIR_NAME
    assert paths.resolve_tables_dir(modo="real") == xdg / paths.APP_DIR_NAME / "tabelas"


def test_export_all_csv_tables_empty_and_populated_without_secrets(tmp_path: Path) -> None:
    empty_db = tmp_path / "empty.db"
    empty_tables = tmp_path / "empty_tabelas"
    empty_res = csv_mirror.export_all_csv_tables(empty_db, empty_tables)
    assert set(empty_res.files) == set(csv_mirror.EXPORTED_TABLE_FILENAMES)
    for fname in csv_mirror.EXPORTED_TABLE_FILENAMES:
        assert (empty_tables / fname).is_file()

    # Populated DB + fake secret file beside DB that must NEVER be exported
    app_root = tmp_path / "CEFML"
    data_dir = app_root / "dados"
    tables_dir = app_root / "tabelas"
    db_path = data_dir / "inventory.db"
    backup_dir = data_dir / "backups"
    migrate_database(db_path, backup_dir=backup_dir)

    secret_token = "SUPER-SECRET-OAUTH-TOKEN-NEVER-EXPORT-987654"
    (data_dir / "ml_integration.json").write_text(
        json.dumps({"client_secret": secret_token, "access_token": secret_token}),
        encoding="utf-8",
    )

    inv = InventoryService(db_path)
    prod = inv.register_product(
        codigo_interno="CALCA-PRETA-M",
        nome="Calça Preta M",
        modelo="Legging",
        cor="Preta",
        tamanho="M",
    )
    inv.record_opening(
        abertura_em="2026-12-01T09:00:00-03:00",
        physical_counts=[(prod.id, 10)],
    )
    with closing(connect_sqlite(db_path)) as conn, transaction(conn):
        finance.save_cost_rules(conn, "2026-12-01", "2,00", "1,00")
        finance.save_cost(conn, [prod.id], "2026-12-01", "25,00")
        finance.save_entry(
            conn,
            {
                "day": "2026-12-10",
                "kind": "expense",
                "description": "Campanha Ads Dezembro",
                "category": "Publicidade",
                "amount": "150,00",
                "paid_on": "2026-12-10",
                "origin": "ads-dez-1",
            },
        )
        personal_finance.create_entry(
            conn,
            {
                "day": "2026-12-12",
                "kind": "expense",
                "description": "Ração Pet",
                "category": "Pet Shop",
                "amount": "85,50",
            },
        )

    res = csv_mirror.export_all_csv_tables(db_path, tables_dir)
    assert res.tables_dir == tables_dir
    for fname in csv_mirror.EXPORTED_TABLE_FILENAMES:
        content_bytes = (tables_dir / fname).read_bytes()
        assert secret_token.encode("utf-8") not in content_bytes, f"Secret leaked in {fname}"

    dic_text = (tables_dir / "DICIONARIO_IA.md").read_text(encoding="utf-8")
    assert "Dicionário de Dados" in dic_text
    assert "ml_integration.json" in dic_text

    _, estoque_rows = _read_csv_rows(tables_dir / "estoque_atual.csv")
    assert len(estoque_rows) == 1
    assert estoque_rows[0]["codigo_interno"] == "CALCA-PRETA-M"
    assert estoque_rows[0]["casa_disponivel"] == "10"
    assert estoque_rows[0]["custo_base_brl"] == "25.00"
    assert estoque_rows[0]["custo_casa_brl"] == "27.00"
    assert estoque_rows[0]["valor_estoque_casa_brl"] == "270.00"

    _, custos_rows = _read_csv_rows(tables_dir / "custos_pecas.csv")
    assert any(r["tipo_registro"] == "REGRA_EXTRA" and r["casa_extra_brl"] == "2.00" for r in custos_rows)
    assert any(r["codigo_ou_anuncio"] == "CALCA-PRETA-M" and r["custo_total_full_brl"] == "28.00" for r in custos_rows)

    _, lanc_rows = _read_csv_rows(tables_dir / "financeiro_lancamentos.csv")
    assert any(r["descricao"] == "Campanha Ads Dezembro" and r["valor_brl"] == "150.00" for r in lanc_rows)

    _, pf_rows = _read_csv_rows(tables_dir / "financas_pessoais.csv")
    assert len(pf_rows) == 1
    assert pf_rows[0]["descricao"] == "Ração Pet"
    assert pf_rows[0]["valor_brl"] == "85.50"

    _, dre_rows = _read_csv_rows(tables_dir / "financeiro_dre_mensal.csv")
    assert any(r["mes"] == "2026-12" and r["ads_brl"] == "150.00" for r in dre_rows)

    _, resumo_rows = _read_csv_rows(tables_dir / "resumo_geral.csv")
    assert any(r["indicador"] == "casa_disponivel" and r["valor"] == "10" for r in resumo_rows)

    _, mov_rows = _read_csv_rows(tables_dir / "movimentacoes_estoque.csv")
    assert any(r["tipo"] == "ABERTURA" and r["delta_fisico"] == "10" for r in mov_rows)


def test_tabelas_web_routes_and_cli_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app_root = tmp_path / "CEFML"
    data_dir = app_root / "dados"
    tables_dir = app_root / "tabelas"
    db_path = data_dir / "inventory.db"
    backup_dir = data_dir / "backups"
    migrate_database(db_path, backup_dir=backup_dir)

    app = create_app(
        db_path,
        primary_backup_dir=backup_dir,
        tables_dir=tables_dir,
        run_startup_tasks=False,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        backup_page = client.get("/backup")
        assert backup_page.status_code == 200
        assert "Tabelas em CSV" in backup_page.text
        assert str(tables_dir) in backup_page.text
        assert "/tabelas/baixar-zip" in backup_page.text
        assert "http://" not in backup_page.text and "https://" not in backup_page.text

        refresh = client.post("/tabelas/atualizar", follow_redirects=False)
        assert refresh.status_code == 303
        assert (tables_dir / "estoque_atual.csv").is_file()

        zip_resp = client.get("/tabelas/baixar-zip")
        assert zip_resp.status_code == 200
        assert zip_resp.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
            names = set(zf.namelist())
            for fname in csv_mirror.EXPORTED_TABLE_FILENAMES:
                assert f"tabelas/{fname}" in names

        single = client.get("/tabelas/arquivo/estoque_atual.csv")
        assert single.status_code == 200
        assert "codigo_interno" in single.text

        traversal = client.get("/tabelas/arquivo/../dados/inventory.db")
        assert traversal.status_code == 404

        blocked = client.get("/tabelas/arquivo/ml_integration.json")
        assert blocked.status_code == 404

    cli_tables = tmp_path / "cli_tabelas"
    rc = launcher.main(["--exportar-tabelas", "--data-dir", str(data_dir), "--tabelas-dir", str(cli_tables)])
    assert rc == 0
    assert "Exportadas 12 tabelas" in capsys.readouterr().out
    assert (cli_tables / "DICIONARIO_IA.md").is_file()
    assert (cli_tables / "previsao_reposicao.csv").is_file()
