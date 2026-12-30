#!/usr/bin/env bash
set -euo pipefail

REPO="GustavoGeminiano/CEFML"
ASSET_BIN="ControleEstoqueML-linux-x86_64"
ASSET_SHA="ControleEstoqueML-linux-x86_64.sha256"
INSTALL_DIR="${HOME}/CEFML"
TARGET_BIN="${INSTALL_DIR}/ControleEstoqueML"
DATA_DIR="${INSTALL_DIR}/dados"
TABLES_DIR="${INSTALL_DIR}/tabelas"

die() {
  printf 'Erro: %s\n' "$*" >&2
  exit 1
}

check_elf_magic() {
  local file_path="$1"
  local magic=""
  if command -v od >/dev/null 2>&1; then
    magic="$(od -An -tx1 -N4 "$file_path" | tr -d ' \n')"
  else
    magic="$(head -c 4 "$file_path" | xxd -p 2>/dev/null || true)"
  fi
  [ "$magic" = "7f454c46" ] || die "O arquivo '$file_path' não é um executável Linux ELF válido."
}

download_url() {
  local url="$1"
  local dest="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --proto '=https' --tlsv1.2 "$url" -o "$dest"
  elif command -v wget >/dev/null 2>&1; then
    wget -q --https-only -O "$dest" "$url"
  else
    die "Instale 'curl' ou 'wget' para baixar a última versão do GitHub."
  fi
}

fetch_text() {
  local url="$1"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --proto '=https' --tlsv1.2 \
      -H "Accept: application/vnd.github+json" \
      -H "User-Agent: CEFML-Linux-Installer" \
      "$url"
  elif command -v wget >/dev/null 2>&1; then
    wget -q --https-only \
      --header="Accept: application/vnd.github+json" \
      --header="User-Agent: CEFML-Linux-Installer" \
      -O - "$url"
  else
    die "Instale 'curl' ou 'wget' para consultar a última versão do GitHub."
  fi
}

validate_release_url() {
  local url="$1"
  local expected_asset="$2"
  case "$url" in
    "https://github.com/${REPO}/releases/download/"*"/${expected_asset}")
      case "$url" in
        *..*|*\?*|*\#*|*@*|*\\*)
          die "URL de download inesperada para '${expected_asset}': $url"
          ;;
      esac
      ;;
    *)
      die "URL de download fora do repositório oficial para '${expected_asset}': $url"
      ;;
  esac
}

verify_sha256_manifest() {
  local manifest_path="$1"
  local bin_path="$2"
  local expected_name="$3"
  local expected_hash=""
  expected_hash="$(awk 'NF >= 1 && $1 ~ /^[0-9a-fA-F]{64}$/ { print tolower($1); exit }' "$manifest_path")"
  [ -n "$expected_hash" ] || die "Manifesto SHA-256 inválido em '$manifest_path'."
  local tmp_check
  tmp_check="$(mktemp)"
  printf '%s  %s\n' "$expected_hash" "$bin_path" > "$tmp_check"
  if ! sha256sum -c "$tmp_check" >/dev/null 2>&1; then
    rm -f "$tmp_check"
    die "Falha na verificação de integridade SHA-256 para '${expected_name}'."
  fi
  rm -f "$tmp_check"
}

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
[ "$OS_NAME" = "Linux" ] || die "Este instalador é exclusivo para Linux (detectado: ${OS_NAME})."
[ "$ARCH_NAME" = "x86_64" ] || [ "$ARCH_NAME" = "amd64" ] || die "Este instalador requer Linux 64 bits x86_64 (detectado: ${ARCH_NAME})."
command -v sha256sum >/dev/null 2>&1 || die "O comando 'sha256sum' é necessário para validar o arquivo."

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

SOURCE_BIN=""
TAG_LABEL="local"

if [ "$#" -ge 1 ]; then
  [ "$#" -eq 1 ] || die "Uso: $0 [caminho/para/${ASSET_BIN}]"
  LOCAL_BIN="$1"
  [ -f "$LOCAL_BIN" ] || die "Arquivo não encontrado: ${LOCAL_BIN}"
  check_elf_magic "$LOCAL_BIN"
  if [ -f "${LOCAL_BIN}.sha256" ]; then
    printf 'Verificando integridade SHA-256 de %s...\n' "$LOCAL_BIN"
    verify_sha256_manifest "${LOCAL_BIN}.sha256" "$LOCAL_BIN" "$(basename "$LOCAL_BIN")"
  else
    printf 'Aviso: arquivo %s.sha256 não encontrado ao lado do binário; seguindo apenas com validação ELF.\n' "$LOCAL_BIN" >&2
  fi
  SOURCE_BIN="$LOCAL_BIN"
else
  printf 'Consultando a última versão do CEFML em github.com/%s...\n' "$REPO"
  RELEASE_JSON="$TMP_DIR/release.json"
  fetch_text "https://api.github.com/repos/${REPO}/releases/latest" > "$RELEASE_JSON"

  if command -v python3 >/dev/null 2>&1; then
    PARSED="$(python3 - "$RELEASE_JSON" "$ASSET_BIN" "$ASSET_SHA" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)
tag = str(data.get("tag_name") or "").strip()
assets = {a.get("name"): a.get("browser_download_url") for a in data.get("assets") or [] if isinstance(a, dict)}
bin_url = str(assets.get(sys.argv[2]) or "").strip()
sha_url = str(assets.get(sys.argv[3]) or "").strip()
print(tag)
print(bin_url)
print(sha_url)
PY
)"
    TAG_LABEL="$(printf '%s\n' "$PARSED" | sed -n '1p')"
    BIN_URL="$(printf '%s\n' "$PARSED" | sed -n '2p')"
    SHA_URL="$(printf '%s\n' "$PARSED" | sed -n '3p')"
  else
    TAG_LABEL="$(grep -oE '"tag_name"[[:space:]]*:[[:space:]]*"[^"]+"' "$RELEASE_JSON" | head -n1 | sed -E 's/.*"([^"]+)"$/\1/' || true)"
    BIN_URL="$(grep -oE "\"browser_download_url\"[[:space:]]*:[[:space:]]*\"https://github\.com/${REPO}/releases/download/[^\"]+/${ASSET_BIN}\"" "$RELEASE_JSON" | head -n1 | sed -E 's/.*"([^"]+)"$/\1/' || true)"
    SHA_URL="$(grep -oE "\"browser_download_url\"[[:space:]]*:[[:space:]]*\"https://github\.com/${REPO}/releases/download/[^\"]+/${ASSET_SHA}\"" "$RELEASE_JSON" | head -n1 | sed -E 's/.*"([^"]+)"$/\1/' || true)"
  fi

  [ -n "$BIN_URL" ] && [ -n "$SHA_URL" ] || die "A última versão publicada (${TAG_LABEL:-desconhecida}) ainda não contém os arquivos para Linux (${ASSET_BIN})."
  validate_release_url "$BIN_URL" "$ASSET_BIN"
  validate_release_url "$SHA_URL" "$ASSET_SHA"

  printf 'Baixando CEFML %s para Linux...\n' "${TAG_LABEL}"
  download_url "$SHA_URL" "$TMP_DIR/$ASSET_SHA"
  download_url "$BIN_URL" "$TMP_DIR/$ASSET_BIN"

  check_elf_magic "$TMP_DIR/$ASSET_BIN"
  printf 'Verificando integridade SHA-256...\n'
  verify_sha256_manifest "$TMP_DIR/$ASSET_SHA" "$TMP_DIR/$ASSET_BIN" "$ASSET_BIN"
  SOURCE_BIN="$TMP_DIR/$ASSET_BIN"
fi

mkdir -p "$INSTALL_DIR" "$DATA_DIR" "$TABLES_DIR"
TMP_TARGET="${INSTALL_DIR}/.ControleEstoqueML.install.$$"
cp "$SOURCE_BIN" "$TMP_TARGET"
chmod 755 "$TMP_TARGET"
mv -f "$TMP_TARGET" "$TARGET_BIN"

printf 'Instalando atalho no Menu de Aplicativos e na Área de Trabalho...\n'
"$TARGET_BIN" --install-desktop

cat <<EOF

Instalação concluída com sucesso! (${TAG_LABEL})

- Pasta do programa:       ${INSTALL_DIR}
- Executável:              ${TARGET_BIN}
- Planilhas / IA (CSV):    ${TABLES_DIR}
- Banco de dados/backups:  ${DATA_DIR}
- Para abrir: procure por "CEFML" no Menu do Linux Mint (categoria Escritório/Finanças)
              ou dê dois cliques no atalho "CEFML" na Área de Trabalho.
- Para atualizar no futuro: abra a aba "Atualizações" dentro do próprio programa.
EOF
