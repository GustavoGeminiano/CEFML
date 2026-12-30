# Guia do Linux Mint — CEFML (Controle de Estoque e Finanças Mercado Livre)

Este guia mostra como instalar, migrar seus dados do Windows, ler as planilhas CSV (`tabelas/`) com planilhas ou IA, configurar backups na nuvem e atualizar o **CEFML** no **Linux Mint (21.x e 22.x, 64 bits)**.

---

## Estrutura da pasta portável `CEFML/`

Tudo fica reunido em uma única pasta visível na sua pasta pessoal (`~/CEFML`):

```text
~/CEFML/
├── ControleEstoqueML     (executável do programa)
├── tabelas/              (11 CSVs prontos + DICIONARIO_IA.md, atualizados automaticamente)
└── dados/                (banco inventory.db, backups/ e logs/)
```

> **Modo Piloto / Teste:** usa `dados-piloto/` e `tabelas-piloto/` dentro da mesma pasta, totalmente separados da operação real.
> **Privacidade:** credenciais e tokens da API do Mercado Livre (`ml_integration.json`) **nunca** entram em `tabelas/`.

---

## 1. Como instalar no Linux Mint (sem precisar de `sudo`)

### Opção A — Instalador automático (recomendado)

Baixe o arquivo `instalar-linux.sh` da página de [Releases do GitHub](https://github.com/GustavoGeminiano/CEFML/releases) e execute no terminal, na pasta onde ele foi salvo (geralmente `Downloads`):

```bash
cd ~/Downloads
bash instalar-linux.sh
```

O instalador:
1. Baixa a versão mais recente (`ControleEstoqueML-linux-x86_64`) e o arquivo `.sha256` oficial.
2. Confere a integridade por `SHA-256` e o cabeçalho ELF do binário.
3. Instala em `~/CEFML/ControleEstoqueML` com as subpastas `~/CEFML/tabelas` e `~/CEFML/dados` (sem `sudo`, permitindo **atualizar em 1 clique** dentro do app).
4. Instala o ícone, cria o atalho no **Menu do Linux Mint** e na **Área de Trabalho**, e cria um link de conveniência em `~/.local/bin/ControleEstoqueML`.

### Opção B — Baixar a pasta portável pronta (`CEFML-linux-x86_64.tar.gz`)

Baixe `CEFML-linux-x86_64.tar.gz` na página de [Releases](https://github.com/GustavoGeminiano/CEFML/releases) e extraia na sua pasta pessoal (`~`):

```bash
tar -xzf ~/Downloads/CEFML-linux-x86_64.tar.gz -C ~
~/CEFML/ControleEstoqueML --install-desktop
```

### Opção C — Instalação offline (a partir do executável avulso)

```bash
cd ~/Downloads
bash instalar-linux.sh ./ControleEstoqueML-linux-x86_64
```

Para remover apenas os atalhos e o ícone (preservando `~/CEFML/dados` e `~/CEFML/tabelas`):

```bash
~/CEFML/ControleEstoqueML --uninstall-desktop
```

---

## 2. Onde encontrar e abrir o programa

- **Menu do Linux Mint:** abra o menu e procure por **CEFML** (categorias **Escritório** / **Finanças**).
- **Área de Trabalho:** clique duas vezes no ícone **CEFML**.
- **Modo Piloto / Teste:** clique com o botão direito no ícone do menu e escolha **Abrir em Modo Piloto (Teste)** (ou execute `~/CEFML/ControleEstoqueML --piloto`).
- O aplicativo abre no navegador padrão em `http://127.0.0.1:8765`. Se abrir o atalho novamente enquanto já estiver rodando, ele apenas abre a tela existente sem duplicar o servidor.

---

## 3. Como usar a pasta `tabelas/` (planilhas e leitura por IA)

Sempre que o CEFML abre, importa planilhas ou salva alterações, ele atualiza automaticamente os 12 arquivos em `~/CEFML/tabelas/` (UTF-8 com BOM, compatíveis com LibreOffice Calc, Excel e qualquer IA):

- `DICIONARIO_IA.md` (explica cada arquivo e fórmula para outra IA)
- `resumo_geral.csv`
- `estoque_atual.csv`
- `previsao_reposicao.csv`
- `custos_pecas.csv`
- `financeiro_dre_mensal.csv`
- `financeiro_vendas.csv`
- `financeiro_lancamentos.csv`
- `financas_pessoais.csv`
- `movimentacoes_estoque.csv`
- `pendencias_abertas.csv`
- `vendas_diarias.csv`

Você também pode forçar a atualização ou baixar um `.zip` completo em **Mais opções → Backup → Tabelas em CSV**, ou pelo terminal:

```bash
~/CEFML/ControleEstoqueML --exportar-tabelas
```

---

## 4. Como migrar os dados do Windows para o Linux Mint

1. **No Windows:**
   - Abra o CEFML e vá em **Mais opções → Backup**.
   - Clique em **Criar backup agora**.
   - Clique em **Baixar** no arquivo `.db` mais recente (ou copie o `.db` da pasta do OneDrive/Google Drive).
2. **No Linux Mint:**
   - Abra o CEFML recém-instalado e vá em **Mais opções → Backup**.
   - Abra **Restaurar enviando um arquivo .db**, envie o arquivo vindo do Windows e clique em **Restaurar arquivo enviado**.
   - Todos os dados são restaurados em `~/CEFML/dados/inventory.db` e os CSVs em `~/CEFML/tabelas/` são regenerados automaticamente.
3. **Importante — Conta do Mercado Livre (API):**
   - **Não copie** o arquivo `ml_integration.json` do Windows para o Linux Mint (ele é criptografado com **DPAPI** vinculada ao perfil do Windows).
   - Se usar integração direta pela API, reconecte a conta uma única vez em **Mais opções → Conta Mercado Livre**.

---

## 5. Backup automático na nuvem no Linux Mint

Em **Mais opções → Backup**, o CEFML detecta automaticamente pastas locais de sincronização comuns no Linux (`Google Drive`, `GoogleDrive`, `google-drive`, `Meu Drive`, `My Drive`, `Dropbox`, `Nextcloud`, `ownCloud`, `Insync`, `pCloudDrive`, `MEGAsync`, `Sync` e `OneDrive`).

---

## 6. Como atualizar dentro do próprio programa

1. Abra o menu `☰` → **Atualizações**.
2. Clique em **Verificar atualizações agora**.
3. Se houver versão nova para Linux, clique em **Baixar e atualizar agora**.
4. O CEFML salva um backup de segurança, baixa `ControleEstoqueML-linux-x86_64`, confere ELF e `SHA-256`, substitui apenas o executável dentro de `~/CEFML/` (preservando `dados/` e `tabelas/`) e reinicia sozinho.

---

## 7. Uso via terminal e importação em lote (EchoFlow)

```bash
~/CEFML/ControleEstoqueML --importar-lote \
  "$HOME/Downloads/Vendas BR.xlsx" "$HOME/Downloads/Estoque Geral Full.xlsx"
codigo=$?
printf 'Código de saída: %s\n' "$codigo"
```

Ao terminar com código `0` ou `2`, a pasta `~/CEFML/tabelas/` também é atualizada automaticamente.

---

## 8. Como gerar o binário Linux localmente (desenvolvimento)

```bash
uv sync --extra dev --extra build
.venv/bin/pyinstaller --noconfirm ControleEstoqueML.spec
./dist/ControleEstoqueML --install-desktop
```

> Nas releases oficiais do GitHub Actions, o binário Linux é compilado em `ubuntu-22.04` (glibc 2.35) para funcionar tanto no **Linux Mint 21.x** quanto no **Linux Mint 22.x**.
