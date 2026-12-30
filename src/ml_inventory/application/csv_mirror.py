"""Atomic CSV mirror and AI-readable dictionary exporting every CEFML screen view."""

from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from ml_inventory.adapters.sqlite.connection import connect_sqlite
from ml_inventory.application import finance, finance_balance, personal_finance
from ml_inventory.application.replenishment import ReplenishmentService
from ml_inventory.application.services import InventoryService
from ml_inventory.domain.errors import InventoryError
from ml_inventory.domain.normalization import SAO_PAULO_TZ

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

DICTIONARY_FILENAME = "DICIONARIO_IA.md"
EXPORTED_TABLE_FILENAMES: tuple[str, ...] = (
    DICTIONARY_FILENAME,
    "resumo_geral.csv",
    "estoque_atual.csv",
    "previsao_reposicao.csv",
    "custos_pecas.csv",
    "financeiro_dre_mensal.csv",
    "financeiro_vendas.csv",
    "financeiro_lancamentos.csv",
    "financas_pessoais.csv",
    "movimentacoes_estoque.csv",
    "pendencias_abertas.csv",
    "vendas_diarias.csv",
)


@dataclass(frozen=True)
class CsvExportResult:
    """Summary returned after regenerating the `tabelas/` directory."""

    tables_dir: Path
    files: tuple[str, ...]
    generated_at: str


def _fmt_money(cents: int | None) -> str:
    if cents is None:
        return ""
    return f"{int(cents) / 100:.2f}"


def _fmt_float(value: float | None, decimals: int = 4) -> str:
    if value is None:
        return ""
    return f"{float(value):.{decimals}f}"


def _fmt_bool(value: Any) -> str:
    if value is None:
        return ""
    return "SIM" if bool(value) else "NAO"


def _fmt_int(value: int | None) -> str:
    if value is None:
        return ""
    return str(int(value))


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;",
            (table_name,),
        ).fetchone()
    )


def _column_exists(conn: sqlite3.Connection, table_name: str, column_name: str) -> bool:
    if not _table_exists(conn, table_name):
        return False
    rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
    return any(str(r[1]) == column_name for r in rows)


def _atomic_write_text(dest: Path, content: str, *, encoding: str = "utf-8") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=".cefml_csv_", dir=str(dest.parent))
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _render_csv(headers: list[str], rows: Iterable[Iterable[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if val is None else val for val in row])
    return buf.getvalue()


def _collect_months(conn: sqlite3.Connection, current_month: str) -> list[str]:
    months: set[str] = {current_month}
    queries = [
        ("pedidos", "SELECT DISTINCT substr(data_venda, 1, 7) FROM pedidos"),
        ("finance_vendas_br", "SELECT DISTINCT competencia FROM finance_vendas_br"),
        ("finance_entry", "SELECT DISTINCT substr(day, 1, 7) FROM finance_entry"),
        ("finance_history", "SELECT DISTINCT month FROM finance_history"),
        ("finance_account_balances", "SELECT DISTINCT month FROM finance_account_balances"),
        ("finance_month_patrimony", "SELECT DISTINCT month FROM finance_month_patrimony"),
        ("pf_entries", "SELECT DISTINCT substr(day, 1, 7) FROM pf_entries"),
    ]
    for tbl, sql in queries:
        if not _table_exists(conn, tbl):
            continue
        for row in conn.execute(sql).fetchall():
            raw = str(row[0] or "").strip()
            if _MONTH_RE.fullmatch(raw):
                months.add(raw)
    return sorted(months)


def _effective_cost_for_products(
    conn: sqlite3.Connection,
    ref_day: str,
) -> dict[int, tuple[int | None, str | None]]:
    """Return latest known base cost `(cents, valid_from)` per product on or before ``ref_day``."""
    result: dict[int, tuple[int | None, str | None]] = {}
    if not _table_exists(conn, "finance_cost"):
        return result
    rows = conn.execute(
        """
        SELECT product_id, valid_from, cents
        FROM finance_cost
        WHERE substr(valid_from, 1, 10) <= ?
        ORDER BY product_id, valid_from DESC
        """,
        (ref_day[:10],),
    ).fetchall()
    for row in rows:
        pid = int(row["product_id"])
        if pid not in result:
            cents_val = None if row["cents"] is None else int(row["cents"])
            result[pid] = (cents_val, str(row["valid_from"]))
    return result


def _build_dictionary_md(*, modo_base: str, generated_at: str, current_month: str) -> str:
    return "\n".join(
        [
            "# Dicionário de Dados — CEFML (`tabelas/`)",
            "",
            f"- **Gerado em:** `{generated_at}`",
            f"- **Modo da base:** `{modo_base}`",
            f"- **Mês de referência do resumo:** `{current_month}`",
            "- **Codificação:** UTF-8 com BOM (`utf-8-sig`), separador vírgula (`,`), pronto para LibreOffice Calc, Excel e leitura por IA.",
            "- **Datas:** ISO `AAAA-MM-DD` (ou `AAAA-MM-DDTHH:MM:SS-03:00` quando incluir horário de São Paulo).",
            "- **Valores monetários:** reais (`BRL`) com 2 casas decimais e ponto decimal (ex.: `1234.56`). Célula vazia significa valor desconhecido/não informado (diferente de `0.00`).",
            "- **Privacidade:** credenciais e tokens da API do Mercado Livre (`ml_integration.json`) **nunca** são exportados nesta pasta.",
            "- **Fonte oficial:** estes arquivos são espelhos somente leitura gerados automaticamente a partir de `dados/inventory.db` (ou `dados-piloto/inventory-piloto.db`).",
            "",
            "## Arquivos disponíveis",
            "",
            "| Arquivo | Conteúdo | Granularidade |",
            "|---|---|---|",
            "| `resumo_geral.csv` | Totais de estoque, pendências, financeiro da loja (PJ), patrimônio e finanças pessoais (PF) do mês atual | 1 linha por indicador |",
            "| `estoque_atual.csv` | Saldo consolidado em Casa, reservado, avariado, disponível, em trânsito, Full oficial, devoluções e valoração | 1 linha por peça/grupo ativo |",
            "| `previsao_reposicao.csv` | Projeção de demanda, risco de ruptura no Full, `enviar_hoje` e `sugestao_compra` do fornecedor | 1 linha por SKU físico |",
            "| `custos_pecas.csv` | Custo base vigente/histórico por peça, custos de produtos fora de escopo e adicionais Casa/Full | 1 linha por registro/regra |",
            "| `financeiro_dre_mensal.csv` | DRE mensal da loja (receita, repasse ML, CMV, Ads, Pós-Ads, despesas, lucro, caixa e patrimônio) | 1 linha por mês (`AAAA-MM`) |",
            "| `financeiro_vendas.csv` | Operações comerciais com receita, tarifas, frete, descontos/bônus, reembolsos e `total_brl` | 1 linha por venda/pacote |",
            "| `financeiro_lancamentos.csv` | Despesas, ML Ads, compras de estoque, recebimentos e contas fixas/variáveis (PJ) | 1 linha por lançamento PJ |",
            "| `financas_pessoais.csv` | Gastos e entradas pessoais (PF), completamente isolados da loja | 1 linha por lançamento PF |",
            "| `movimentacoes_estoque.csv` | Histórico físico completo (abertura, compras, despachos, remessas, devoluções, ajustes e estornos) | 1 linha por movimentação |",
            "| `pendencias_abertas.csv` | Pendências abertas aguardando vínculo ou conferência | 1 linha por pendência |",
            "| `vendas_diarias.csv` | Série histórica diária por canal (`CASA`/`FULL`) com pedidos, unidades e receita conhecida | 1 linha por dia × canal |",
            "",
            "## Fórmulas oficiais do CEFML",
            "",
            "- **Disponível em Casa:** `casa_fisico - casa_reservado - casa_indisponivel`",
            "- **Receita líquida ML:** `receita_conhecida - reembolsos`",
            "- **Repasse líquido ML (Você recebeu):** `receita_liquida + creditos - tarifas - descontos + ajuste_relatorio`",
            "- **Sobra Pós-Ads:** `repasse_liquido_ml - cmv - ads`",
            "- **Resultado estimado (Lucro PJ):** `sobra_pos_ads - despesas_operacionais`",
            "- **Custo unitário Casa:** `custo_base + casa_extra`",
            "- **Custo unitário Full:** `custo_base + casa_extra + full_extra`",
            "- **Patrimônio total:** `saldos_contas + valor_estoque_calcas + estoque_extra`",
            "",
        ]
    )


def export_all_csv_tables(
    db_path: str | Path,
    tables_dir: str | Path,
    *,
    modo_base: str | None = None,
) -> CsvExportResult:
    """Export all visible CEFML views as atomic UTF-8-BOM CSV files plus `DICIONARIO_IA.md`."""
    db_file = Path(db_path)
    out_dir = Path(tables_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(SAO_PAULO_TZ)
    generated_at = now.isoformat(timespec="seconds")
    today_iso = now.date().isoformat()
    current_month = now.strftime("%Y-%m")

    if not db_file.exists() or db_file.stat().st_size == 0:
        files_map = _empty_tables_map(
            modo_base=modo_base or "REAL",
            generated_at=generated_at,
            current_month=current_month,
        )
        for filename, content in files_map.items():
            enc = "utf-8" if filename.endswith(".md") else "utf-8-sig"
            _atomic_write_text(out_dir / filename, content, encoding=enc)
        return CsvExportResult(
            tables_dir=out_dir,
            files=EXPORTED_TABLE_FILENAMES,
            generated_at=generated_at,
        )

    inv = InventoryService(db_file)
    cfg = inv.get_config()
    effective_modo = modo_base or str(cfg.get("modo_base") or "REAL")
    abertura_em = cfg.get("abertura_em")
    overview = inv.list_stock_overview(include_count_state=True)
    open_pend_summary = _safe_open_pendencias_count(inv, db_file)

    with closing(connect_sqlite(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        cost_rule = finance.current_cost_rule(conn, today_iso)
        casa_extra = int(cost_rule.get("casa_extra_cents", 0))
        full_extra = int(cost_rule.get("full_extra_cents", 0))
        effective_costs = _effective_cost_for_products(conn, today_iso)
        months = _collect_months(conn, current_month)

        current_fin = finance_balance.balance(conn, current_month)
        current_patrimony = finance.patrimony_summary(conn, current_month)
        current_pf = personal_finance.month_summary(conn, current_month)
        current_checklist = finance.checklist_for_month(conn, current_month)

        resumo_csv = _build_resumo_csv(
            generated_at=generated_at,
            current_month=current_month,
            modo_base=effective_modo,
            overview=overview,
            open_pend_summary=open_pend_summary,
            fin=current_fin,
            patrimony=current_patrimony,
            pf=current_pf,
            checklist=current_checklist,
        )
        estoque_csv = _build_estoque_csv(
            overview=overview,
            effective_costs=effective_costs,
            casa_extra=casa_extra,
            full_extra=full_extra,
        )
        reposicao_csv = _build_reposicao_csv(db_file, has_opening=bool(abertura_em))
        custos_csv = _build_custos_csv(conn, casa_extra=casa_extra, full_extra=full_extra)
        dre_csv = _build_dre_mensal_csv(conn, months)
        vendas_csv = _build_financeiro_vendas_csv(conn)
        lancamentos_csv = _build_lancamentos_csv(conn)
        pf_csv = _build_financas_pessoais_csv(conn)
        mov_csv = _build_movimentacoes_csv(conn)
        pend_csv = _build_pendencias_csv(conn)
        diarias_csv = _build_vendas_diarias_csv(conn)

    dictionary_md = _build_dictionary_md(
        modo_base=effective_modo,
        generated_at=generated_at,
        current_month=current_month,
    )

    payloads: dict[str, str] = {
        DICTIONARY_FILENAME: dictionary_md,
        "resumo_geral.csv": resumo_csv,
        "estoque_atual.csv": estoque_csv,
        "previsao_reposicao.csv": reposicao_csv,
        "custos_pecas.csv": custos_csv,
        "financeiro_dre_mensal.csv": dre_csv,
        "financeiro_vendas.csv": vendas_csv,
        "financeiro_lancamentos.csv": lancamentos_csv,
        "financas_pessoais.csv": pf_csv,
        "movimentacoes_estoque.csv": mov_csv,
        "pendencias_abertas.csv": pend_csv,
        "vendas_diarias.csv": diarias_csv,
    }
    for filename in EXPORTED_TABLE_FILENAMES:
        enc = "utf-8" if filename.endswith(".md") else "utf-8-sig"
        _atomic_write_text(out_dir / filename, payloads[filename], encoding=enc)

    return CsvExportResult(
        tables_dir=out_dir,
        files=EXPORTED_TABLE_FILENAMES,
        generated_at=generated_at,
    )


def build_csv_bundle_zip_bytes(
    db_path: str | Path,
    *,
    modo_base: str | None = None,
) -> bytes:
    """Export all tables to a temporary directory and return an in-memory `.zip` archive."""
    with tempfile.TemporaryDirectory(prefix="cefml_csv_zip_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        result = export_all_csv_tables(db_path, tmp_path, modo_base=modo_base)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for filename in result.files:
                zf.write(tmp_path / filename, arcname=f"tabelas/{filename}")
        return buf.getvalue()


def _safe_open_pendencias_count(inv: InventoryService, db_file: Path) -> int:
    try:
        from ml_inventory.application.imports import ImportService

        summary = ImportService(db_file).get_open_pendencias_summary()
        return int(summary.get("actionable_badge_count", 0))
    except Exception:
        with closing(connect_sqlite(db_file)) as conn:
            if not _table_exists(conn, "pendencias"):
                return 0
            row = conn.execute("SELECT COUNT(*) FROM pendencias WHERE status = 'ABERTA';").fetchone()
            return int(row[0]) if row else 0


def _empty_tables_map(*, modo_base: str, generated_at: str, current_month: str) -> dict[str, str]:
    return {
        DICTIONARY_FILENAME: _build_dictionary_md(
            modo_base=modo_base, generated_at=generated_at, current_month=current_month
        ),
        "resumo_geral.csv": _render_csv(["secao", "indicador", "valor", "unidade", "mes_referencia", "atualizado_em"], []),
        "estoque_atual.csv": _render_csv(_ESTOQUE_HEADERS, []),
        "previsao_reposicao.csv": _render_csv(_REPOSICAO_HEADERS, []),
        "custos_pecas.csv": _render_csv(_CUSTOS_HEADERS, []),
        "financeiro_dre_mensal.csv": _render_csv(_DRE_HEADERS, []),
        "financeiro_vendas.csv": _render_csv(_VENDAS_HEADERS, []),
        "financeiro_lancamentos.csv": _render_csv(_LANCAMENTOS_HEADERS, []),
        "financas_pessoais.csv": _render_csv(_PF_HEADERS, []),
        "movimentacoes_estoque.csv": _render_csv(_MOV_HEADERS, []),
        "pendencias_abertas.csv": _render_csv(_PEND_HEADERS, []),
        "vendas_diarias.csv": _render_csv(_DIARIAS_HEADERS, []),
    }


_ESTOQUE_HEADERS = [
    "produto_id",
    "codigo_interno",
    "nome",
    "modelo",
    "cor",
    "tamanho",
    "casa_fisico",
    "casa_reservado",
    "casa_avariado",
    "casa_disponivel",
    "em_transito_full",
    "full_aptas_venda",
    "full_nao_aptas",
    "full_a_caminho_relatorio",
    "devolucoes_em_transito",
    "data_posicao_full",
    "alerta_estoque_negativo",
    "ultima_contagem_qtd",
    "custo_base_brl",
    "custo_casa_brl",
    "custo_full_brl",
    "valor_estoque_casa_brl",
    "valor_estoque_full_brl",
]

_REPOSICAO_HEADERS = [
    "produto_id",
    "codigo_interno",
    "nome",
    "cor",
    "tamanho",
    "horizonte_semanas",
    "nivel_seguranca",
    "data_referencia",
    "casa_disponivel_livre",
    "full_aptas",
    "transito_full_reconciliado",
    "compras_em_caminho",
    "estoque_echelon",
    "taxa_diaria_total",
    "taxa_diaria_full",
    "taxa_diaria_casa",
    "base_previsao",
    "estoque_full_projetado_chegada",
    "dias_ate_zerar_full",
    "risco_ruptura_antes_chegada",
    "necessidade_full",
    "enviar_hoje",
    "falta_para_completar_full",
    "alvo_echelon_compra",
    "sugestao_compra",
    "acao_recomendada",
    "explicacao_resumo",
]

_CUSTOS_HEADERS = [
    "tipo_registro",
    "referencia_id",
    "codigo_ou_anuncio",
    "nome_ou_descricao",
    "vigencia_inicio",
    "custo_base_brl",
    "casa_extra_brl",
    "full_extra_brl",
    "custo_total_casa_brl",
    "custo_total_full_brl",
    "usa_extras_globais",
    "vigente_atual",
]

_DRE_HEADERS = [
    "mes",
    "receita_bruta_brl",
    "receita_conhecida_brl",
    "reembolsos_brl",
    "receita_liquida_brl",
    "creditos_frete_brl",
    "tarifas_fretes_brl",
    "descontos_bonus_brl",
    "ajuste_relatorio_brl",
    "repasse_liquido_ml_brl",
    "cmv_brl",
    "margem_antes_ads_brl",
    "ads_brl",
    "sobra_pos_ads_brl",
    "despesas_operacionais_brl",
    "despesas_totais_brl",
    "resultado_estimado_brl",
    "margem_pct",
    "compras_estoque_brl",
    "recebimentos_caixa_brl",
    "pagamentos_caixa_brl",
    "saldo_caixa_brl",
    "unidades_brutas",
    "pedidos_brutos",
    "pedidos_cancelados",
    "saldos_contas_brl",
    "valor_estoque_calcas_brl",
    "estoque_extra_brl",
    "patrimonio_total_brl",
    "pendencias_incompletas",
]

_VENDAS_HEADERS = [
    "fonte",
    "chave_financeira",
    "numero_venda",
    "pacote_id",
    "data_venda",
    "competencia",
    "mes_tarifas_ml",
    "canal",
    "unidades",
    "estado_ml",
    "cancelada_integral",
    "receita_produtos_brl",
    "acrescimo_liquido_brl",
    "tarifa_venda_brl",
    "receita_envio_brl",
    "tarifa_envio_brl",
    "descontos_bonus_brl",
    "cancelamentos_reembolsos_brl",
    "total_brl",
    "atualizado_em",
]

_LANCAMENTOS_HEADERS = [
    "id",
    "data",
    "competencia",
    "tipo",
    "categoria",
    "descricao",
    "valor_brl",
    "pago_em",
    "status_pagamento",
    "origem",
]

_PF_HEADERS = [
    "id",
    "data",
    "competencia",
    "tipo",
    "categoria",
    "descricao",
    "valor_brl",
    "observacoes",
]

_MOV_HEADERS = [
    "id",
    "ocorrido_em",
    "codigo_interno",
    "produto",
    "tipo",
    "delta_fisico",
    "delta_indisponivel",
    "quantidade_contada",
    "motivo",
    "referencia_tipo",
    "referencia_id",
    "alerta_estoque_negativo",
    "estorna_movimentacao_id",
]

_PEND_HEADERS = [
    "id",
    "tipo",
    "status",
    "anuncio_id",
    "variacao",
    "sku",
    "codigo_ml",
    "titulo_anuncio",
    "descricao",
    "origem_relatorio",
    "criada_em",
]

_DIARIAS_HEADERS = [
    "data",
    "canal",
    "pedidos",
    "unidades",
    "receita_produtos_conhecida_brl",
    "itens_sem_receita",
]


def _build_resumo_csv(
    *,
    generated_at: str,
    current_month: str,
    modo_base: str,
    overview: list[dict[str, Any]],
    open_pend_summary: int,
    fin: dict[str, Any],
    patrimony: dict[str, Any],
    pf: dict[str, Any],
    checklist: dict[str, Any],
) -> str:
    casa_disponivel = sum(max(0, int(r["balance"].disponivel)) for r in overview)
    casa_fisico = sum(max(0, int(r["balance"].fisico)) for r in overview)
    full_aptas = sum(max(0, int(r["full_aptas_venda"] or 0)) for r in overview)
    em_transito = sum(max(0, int(r["balance"].em_transito_full)) for r in overview)
    devolucoes = sum(max(0, int(r["balance"].devolucoes_em_transito)) for r in overview)
    contas_pendentes = int(checklist.get("pending_count", 0)) if isinstance(checklist, dict) else 0

    rows = [
        ("SISTEMA", "modo_base", modo_base, "texto", current_month, generated_at),
        ("SISTEMA", "pendencias_abertas", open_pend_summary, "qtd", current_month, generated_at),
        ("ESTOQUE", "skus_ativos", len(overview), "qtd", current_month, generated_at),
        ("ESTOQUE", "casa_disponivel", casa_disponivel, "pecas", current_month, generated_at),
        ("ESTOQUE", "casa_fisico", casa_fisico, "pecas", current_month, generated_at),
        ("ESTOQUE", "full_aptas_venda", full_aptas, "pecas", current_month, generated_at),
        ("ESTOQUE", "em_transito_full", em_transito, "pecas", current_month, generated_at),
        ("ESTOQUE", "devolucoes_em_transito", devolucoes, "pecas", current_month, generated_at),
        ("FINANCEIRO_PJ", "receita_bruta", _fmt_money(fin.get("gross_revenue")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "receita_conhecida", _fmt_money(fin.get("revenue")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "reembolsos", _fmt_money(fin.get("refunds")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "repasse_liquido_ml", _fmt_money(fin.get("ml_net_payout")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "cmv", _fmt_money(fin.get("cogs")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "ads_ml", _fmt_money(fin.get("ads_expenses")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "sobra_pos_ads", _fmt_money(fin.get("post_ads_result")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "despesas_operacionais", _fmt_money(fin.get("operating_expenses")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "resultado_estimado", _fmt_money(fin.get("result")), "BRL", current_month, generated_at),
        ("FINANCEIRO_PJ", "contas_checklist_pendentes", contas_pendentes, "qtd", current_month, generated_at),
        ("PATRIMONIO", "saldos_contas", _fmt_money(patrimony.get("accounts_total_cents")), "BRL", current_month, generated_at),
        ("PATRIMONIO", "valor_estoque_calcas", _fmt_money(patrimony.get("stock_valuation", {}).get("total_calcas_cents")), "BRL", current_month, generated_at),
        ("PATRIMONIO", "estoque_extra", _fmt_money(patrimony.get("extra_stock_cents")), "BRL", current_month, generated_at),
        ("PATRIMONIO", "patrimonio_total", _fmt_money(patrimony.get("total_patrimony_cents")), "BRL", current_month, generated_at),
        ("FINANCAS_PF", "gastos_pessoais", _fmt_money(pf.get("total_expenses")), "BRL", current_month, generated_at),
        ("FINANCAS_PF", "entradas_pessoais", _fmt_money(pf.get("total_incomes")), "BRL", current_month, generated_at),
        ("FINANCAS_PF", "saldo_pessoal", _fmt_money(pf.get("net_total")), "BRL", current_month, generated_at),
    ]
    return _render_csv(["secao", "indicador", "valor", "unidade", "mes_referencia", "atualizado_em"], rows)


def _build_estoque_csv(
    *,
    overview: list[dict[str, Any]],
    effective_costs: dict[int, tuple[int | None, str | None]],
    casa_extra: int,
    full_extra: int,
) -> str:
    rows: list[list[Any]] = []
    for entry in overview:
        prod = entry["product"]
        bal = entry["balance"]
        full_aptas = entry.get("full_aptas_venda")
        full_nao = entry.get("full_nao_aptas")
        full_ac = entry.get("full_a_caminho")
        full_ref = " / ".join(entry.get("full_reference_dates") or ())
        count_state = entry.get("count_state") or {}
        last_count = count_state.get("quantity")

        base_cents, _ = effective_costs.get(int(prod.id), (None, None))
        unit_casa = (base_cents + casa_extra) if base_cents is not None else None
        unit_full = (base_cents + casa_extra + full_extra) if base_cents is not None else None
        casa_qty = max(0, int(bal.fisico))
        full_qty = max(0, int(full_aptas or 0)) + max(0, int(bal.em_transito_full))
        val_casa = (casa_qty * unit_casa) if unit_casa is not None else None
        val_full = (full_qty * unit_full) if unit_full is not None else None

        rows.append(
            [
                prod.id,
                prod.codigo_interno,
                prod.nome,
                prod.modelo or "",
                prod.cor or "",
                prod.tamanho or "",
                bal.fisico,
                bal.reservado,
                bal.indisponivel,
                bal.disponivel,
                bal.em_transito_full,
                _fmt_int(full_aptas),
                _fmt_int(full_nao),
                _fmt_int(full_ac),
                bal.devolucoes_em_transito,
                full_ref,
                _fmt_bool(bal.alerta_estoque_negativo),
                _fmt_int(last_count),
                _fmt_money(base_cents),
                _fmt_money(unit_casa),
                _fmt_money(unit_full),
                _fmt_money(val_casa),
                _fmt_money(val_full),
            ]
        )
    return _render_csv(_ESTOQUE_HEADERS, rows)


def _build_reposicao_csv(db_file: Path, *, has_opening: bool) -> str:
    if not has_opening:
        return _render_csv(_REPOSICAO_HEADERS, [])
    try:
        plan = ReplenishmentService(db_file).generate_plan()
    except InventoryError:
        return _render_csv(_REPOSICAO_HEADERS, [])

    rows: list[list[Any]] = []
    nivel_label = plan.nivel_seguranca.value
    ref_iso = plan.data_referencia.isoformat()
    for item in plan.itens:
        actions: list[str] = []
        if item.enviar_hoje > 0:
            actions.append("ENVIAR_FULL")
        if item.sugestao_compra > 0:
            actions.append("COMPRAR_FORNECEDOR")
        if item.risco_ruptura_antes_chegada and item.necessidade_full > 0:
            actions.append("RISCO_RUPTURA")
        acao_txt = "+".join(actions) if actions else "OK"
        rows.append(
            [
                item.produto_id,
                item.codigo_interno,
                item.nome,
                item.cor or "",
                item.tamanho or "",
                plan.horizonte_semanas,
                nivel_label,
                ref_iso,
                item.casa_disponivel_livre,
                item.full_aptas,
                item.transito_full_reconciliado,
                item.compras_em_caminho,
                item.estoque_echelon,
                _fmt_float(item.taxa_diaria_total),
                _fmt_float(item.taxa_diaria_full),
                _fmt_float(item.taxa_diaria_casa),
                item.base_previsao,
                item.estoque_full_projetado_chegada,
                _fmt_int(item.dias_ate_zerar_full),
                _fmt_bool(item.risco_ruptura_antes_chegada),
                item.necessidade_full,
                item.enviar_hoje,
                item.falta_para_completar_full,
                item.alvo_echelon_compra,
                item.sugestao_compra,
                acao_txt,
                item.explicacao_resumo,
            ]
        )
    return _render_csv(_REPOSICAO_HEADERS, rows)


def _build_custos_csv(
    conn: sqlite3.Connection,
    *,
    casa_extra: int,
    full_extra: int,
) -> str:
    rows: list[list[Any]] = []

    if _table_exists(conn, "finance_cost_rules"):
        for r in conn.execute(
            "SELECT valid_from, casa_extra_cents, full_extra_cents FROM finance_cost_rules ORDER BY valid_from DESC;"
        ).fetchall():
            rows.append(
                [
                    "REGRA_EXTRA",
                    "",
                    "GLOBAL",
                    "Adicionais Casa e Full",
                    r["valid_from"],
                    "",
                    _fmt_money(r["casa_extra_cents"]),
                    _fmt_money(r["full_extra_cents"]),
                    "",
                    "",
                    "SIM",
                    "SIM" if int(r["casa_extra_cents"]) == casa_extra and int(r["full_extra_cents"]) == full_extra else "NAO",
                ]
            )

    if _table_exists(conn, "produtos"):
        latest_by_prod: dict[int, str] = {}
        cost_rows_by_prod: dict[int, list[sqlite3.Row]] = {}
        if _table_exists(conn, "finance_cost"):
            for cr in conn.execute(
                "SELECT product_id, valid_from, cents FROM finance_cost ORDER BY product_id, valid_from DESC;"
            ).fetchall():
                pid = int(cr["product_id"])
                cost_rows_by_prod.setdefault(pid, []).append(cr)
                if pid not in latest_by_prod:
                    latest_by_prod[pid] = str(cr["valid_from"])

        prods = conn.execute(
            """
            SELECT id, codigo_interno, nome
            FROM produtos
            WHERE eh_kit = 0 AND fora_de_escopo = 0 AND controla_estoque = 1
            ORDER BY nome COLLATE NOCASE, codigo_interno;
            """
        ).fetchall()
        for p in prods:
            pid = int(p["id"])
            hist = cost_rows_by_prod.get(pid)
            if not hist:
                rows.append(
                    [
                        "PECA",
                        pid,
                        p["codigo_interno"],
                        p["nome"],
                        "",
                        "",
                        _fmt_money(casa_extra),
                        _fmt_money(full_extra),
                        "",
                        "",
                        "SIM",
                        "SIM",
                    ]
                )
                continue
            for cr in hist:
                base = None if cr["cents"] is None else int(cr["cents"])
                rows.append(
                    [
                        "PECA",
                        pid,
                        p["codigo_interno"],
                        p["nome"],
                        cr["valid_from"],
                        _fmt_money(base),
                        _fmt_money(casa_extra),
                        _fmt_money(full_extra),
                        _fmt_money(base + casa_extra if base is not None else None),
                        _fmt_money(base + casa_extra + full_extra if base is not None else None),
                        "SIM",
                        "SIM" if str(cr["valid_from"]) == latest_by_prod.get(pid) else "NAO",
                    ]
                )

    if _table_exists(conn, "finance_external_cost"):
        latest_ext: dict[str, str] = {}
        ext_rows = conn.execute(
            "SELECT anuncio_id, valid_from, cents, usa_extras_globais, label FROM finance_external_cost ORDER BY anuncio_id, valid_from DESC;"
        ).fetchall()
        for er in ext_rows:
            aid = str(er["anuncio_id"])
            is_current = aid not in latest_ext
            if is_current:
                latest_ext[aid] = str(er["valid_from"])
            base = None if er["cents"] is None else int(er["cents"])
            use_extras = bool(er["usa_extras_globais"])
            ex_c = casa_extra if use_extras else 0
            ex_f = full_extra if use_extras else 0
            rows.append(
                [
                    "FORA_ESCOPO",
                    "",
                    aid,
                    str(er["label"] or aid),
                    er["valid_from"],
                    _fmt_money(base),
                    _fmt_money(ex_c),
                    _fmt_money(ex_f),
                    _fmt_money(base + ex_c if base is not None else None),
                    _fmt_money(base + ex_c + ex_f if base is not None else None),
                    _fmt_bool(use_extras),
                    "SIM" if is_current else "NAO",
                ]
            )

    return _render_csv(_CUSTOS_HEADERS, rows)


def _build_dre_mensal_csv(conn: sqlite3.Connection, months: list[str]) -> str:
    rows: list[list[Any]] = []
    for month in months:
        fin = finance_balance.balance(conn, month)
        pat = finance.patrimony_summary(conn, month)
        margin_val = fin.get("margin")
        rows.append(
            [
                month,
                _fmt_money(fin.get("gross_revenue")),
                _fmt_money(fin.get("revenue")),
                _fmt_money(fin.get("refunds")),
                _fmt_money(fin.get("net_revenue")),
                _fmt_money(fin.get("credits")),
                _fmt_money(fin.get("fees")),
                _fmt_money(fin.get("discounts")),
                _fmt_money(fin.get("report_adjustment")),
                _fmt_money(fin.get("ml_net_payout")),
                _fmt_money(fin.get("cogs")),
                _fmt_money(fin.get("margin_before_ads")),
                _fmt_money(fin.get("ads_expenses")),
                _fmt_money(fin.get("post_ads_result")),
                _fmt_money(fin.get("operating_expenses")),
                _fmt_money(fin.get("expenses")),
                _fmt_money(fin.get("result")),
                _fmt_float(margin_val, 2) if margin_val is not None else "",
                _fmt_money(fin.get("purchases")),
                _fmt_money(fin.get("receipts")),
                _fmt_money(fin.get("payments")),
                _fmt_money(fin.get("cash_result")),
                _fmt_int(fin.get("gross_units")),
                _fmt_int(fin.get("gross_orders")),
                _fmt_int(fin.get("cancelled_count")),
                _fmt_money(pat.get("accounts_total_cents")),
                _fmt_money(pat.get("stock_valuation", {}).get("total_calcas_cents")),
                _fmt_money(pat.get("extra_stock_cents")),
                _fmt_money(pat.get("total_patrimony_cents")),
                ";".join(fin.get("incomplete") or ()),
            ]
        )
    return _render_csv(_DRE_HEADERS, rows)


def _build_financeiro_vendas_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "finance_vendas_br"):
        return _render_csv(_VENDAS_HEADERS, rows)

    has_origem = _column_exists(conn, "finance_vendas_br", "origem")
    origem_expr = "origem" if has_origem else "'VENDAS_BR' AS origem"
    sql = f"""
        SELECT
            {origem_expr},
            chave_financeira, numero_venda, pacote_id, data_venda, competencia,
            mes_tarifas_ml, canal, unidades, estado_ml_bruto, cancelada_integral,
            receita_produtos_centavos, acrescimo_liquido_centavos, tarifa_venda_centavos,
            receita_envio_centavos, tarifa_envio_centavos, descontos_bonus_centavos,
            cancelamentos_reembolsos_centavos, total_centavos, updated_at
        FROM finance_vendas_br
        ORDER BY data_venda DESC, chave_financeira DESC;
    """
    for r in conn.execute(sql).fetchall():
        rows.append(
            [
                r["origem"],
                r["chave_financeira"],
                r["numero_venda"],
                r["pacote_id"] or "",
                r["data_venda"],
                r["competencia"],
                r["mes_tarifas_ml"] or "",
                r["canal"],
                r["unidades"],
                r["estado_ml_bruto"] or "",
                _fmt_bool(r["cancelada_integral"]),
                _fmt_money(r["receita_produtos_centavos"]),
                _fmt_money(r["acrescimo_liquido_centavos"]),
                _fmt_money(r["tarifa_venda_centavos"]),
                _fmt_money(r["receita_envio_centavos"]),
                _fmt_money(r["tarifa_envio_centavos"]),
                _fmt_money(r["descontos_bonus_centavos"]),
                _fmt_money(r["cancelamentos_reembolsos_centavos"]),
                _fmt_money(r["total_centavos"]),
                r["updated_at"],
            ]
        )
    return _render_csv(_VENDAS_HEADERS, rows)


def _build_lancamentos_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "finance_entry"):
        return _render_csv(_LANCAMENTOS_HEADERS, rows)

    for r in conn.execute(
        "SELECT id, day, kind, category, description, cents, paid_on, origin FROM finance_entry ORDER BY day DESC, id DESC;"
    ).fetchall():
        day_str = str(r["day"])
        rows.append(
            [
                r["id"],
                day_str,
                day_str[:7],
                r["kind"],
                r["category"],
                r["description"],
                _fmt_money(r["cents"]),
                r["paid_on"] or "",
                "PAGO" if r["paid_on"] else "PENDENTE",
                r["origin"],
            ]
        )
    return _render_csv(_LANCAMENTOS_HEADERS, rows)


def _build_financas_pessoais_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "pf_entries"):
        return _render_csv(_PF_HEADERS, rows)

    for r in conn.execute(
        "SELECT id, day, kind, category, description, cents, notes FROM pf_entries ORDER BY day DESC, id DESC;"
    ).fetchall():
        day_str = str(r["day"])
        rows.append(
            [
                r["id"],
                day_str,
                day_str[:7],
                r["kind"],
                r["category"],
                r["description"],
                _fmt_money(r["cents"]),
                r["notes"] or "",
            ]
        )
    return _render_csv(_PF_HEADERS, rows)


def _build_movimentacoes_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "movimentacoes") or not _table_exists(conn, "produtos"):
        return _render_csv(_MOV_HEADERS, rows)

    for r in conn.execute(
        """
        SELECT
            m.id, m.ocorrido_em, p.codigo_interno, p.nome AS produto_nome,
            m.tipo, m.delta_fisico, m.delta_indisponivel, m.quantidade_contada,
            m.motivo, m.referencia_tipo, m.referencia_id,
            m.alerta_estoque_negativo, m.estorna_movimentacao_id
        FROM movimentacoes m
        JOIN produtos p ON p.id = m.produto_id
        ORDER BY m.ocorrido_em DESC, m.id DESC;
        """
    ).fetchall():
        rows.append(
            [
                r["id"],
                r["ocorrido_em"],
                r["codigo_interno"],
                r["produto_nome"],
                r["tipo"],
                r["delta_fisico"],
                r["delta_indisponivel"],
                _fmt_int(r["quantidade_contada"]),
                r["motivo"] or "",
                r["referencia_tipo"] or "",
                _fmt_int(r["referencia_id"]),
                _fmt_bool(r["alerta_estoque_negativo"]),
                _fmt_int(r["estorna_movimentacao_id"]),
            ]
        )
    return _render_csv(_MOV_HEADERS, rows)


def _build_pendencias_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "pendencias"):
        return _render_csv(_PEND_HEADERS, rows)

    has_origem = _column_exists(conn, "pendencias", "origem_relatorio")
    origem_expr = "origem_relatorio" if has_origem else "'' AS origem_relatorio"
    sql = f"""
        SELECT
            id, tipo, status, anuncio_id, variacao_bruta, sku_bruto, codigo_ml_bruto,
            titulo_anuncio_bruto, descricao, {origem_expr}, created_at
        FROM pendencias
        WHERE status = 'ABERTA'
        ORDER BY created_at DESC, id DESC;
    """
    for r in conn.execute(sql).fetchall():
        rows.append(
            [
                r["id"],
                r["tipo"],
                r["status"],
                r["anuncio_id"] or "",
                r["variacao_bruta"] or "",
                r["sku_bruto"] or "",
                r["codigo_ml_bruto"] or "",
                r["titulo_anuncio_bruto"] or "",
                r["descricao"],
                r["origem_relatorio"] or "",
                r["created_at"],
            ]
        )
    return _render_csv(_PEND_HEADERS, rows)


def _build_vendas_diarias_csv(conn: sqlite3.Connection) -> str:
    rows: list[list[Any]] = []
    if not _table_exists(conn, "itens_pedido") or not _table_exists(conn, "pedidos"):
        return _render_csv(_DIARIAS_HEADERS, rows)

    has_rev = _column_exists(conn, "itens_pedido", "receita_produtos_centavos")
    rev_expr = "COALESCE(SUM(CASE WHEN ip.receita_produtos_centavos IS NOT NULL THEN ip.receita_produtos_centavos ELSE 0 END), 0)" if has_rev else "0"
    missing_expr = "SUM(CASE WHEN ip.receita_produtos_centavos IS NULL THEN 1 ELSE 0 END)" if has_rev else "COUNT(ip.id)"
    sql = f"""
        SELECT
            substr(p.data_venda, 1, 10) AS data_dia,
            ip.canal,
            COUNT(DISTINCT p.numero_venda) AS pedidos,
            SUM(ip.quantidade_pedida * ip.fator_quantidade) AS unidades,
            {rev_expr} AS receita_centavos,
            {missing_expr} AS sem_receita
        FROM itens_pedido ip
        JOIN pedidos p ON p.id = ip.pedido_id
        WHERE ip.estado_estoque != 'CANCELADO'
        GROUP BY data_dia, ip.canal
        ORDER BY data_dia DESC, ip.canal;
    """
    for r in conn.execute(sql).fetchall():
        rows.append(
            [
                r["data_dia"],
                r["canal"],
                int(r["pedidos"] or 0),
                int(r["unidades"] or 0),
                _fmt_money(r["receita_centavos"]),
                int(r["sem_receita"] or 0),
            ]
        )
    return _render_csv(_DIARIAS_HEADERS, rows)
