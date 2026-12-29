# Helper — Postagem Diária 24/7 na Nuvem (Modo Híbrido)

Esta pasta contém tudo o que roda **no GitHub Actions com o seu computador desligado**:

- **`.github/workflows/daily-tiktok-post.yml`** — agenda diária às **09:00 (`America/Sao_Paulo`)** (`0 12 * * *` UTC) + botão manual `workflow_dispatch`.
- **`scripts/cloud_poster.py`** — baixa o `.mp4` + `.txt` mais antigo da Release `fila-tiktok`, publica via API oficial do TikTok, atualiza automaticamente tokens rotacionados nos Secrets e remove o asset enviado para não duplicar.
- **`scripts/tiktok_poster.py` & `scripts/caption_validator.py`** — cópias sincronizadas do uploader oficial com suporte a `creator_info/query` e validação de legenda/hashtags.
- **`docs/`** — site estático pronto para **GitHub Pages** (`index.html`, `terms.html`, `privacy.html`, `callback.html`, `demo.html`, `app-icon.png` `1024×1024`), exigido na auditoria de **Direct Post** do TikTok.

## Como publicar tudo no GitHub em 1 comando

1. Crie um **Personal Access Token (Classic)** no GitHub com escopos `repo` e `workflow` (em *GitHub → Settings → Developer settings → Personal access tokens → Tokens (classic)*).
2. Adicione no `e:\Videosexplicativos\.env`:
   ```env
   GITHUB_TOKEN=ghp_seu_token
   GITHUB_REPO=seu-usuario/helper-tiktok-cloud
   ```
3. Execute no workspace:
   ```powershell
   python e:\Videosexplicativos\scripts\cloud_sync.py --deploy-repo
   ```
   Isso cria o repositório (público, para o GitHub Pages ficar grátis), sobe todos os arquivos, cria a Release `fila-tiktok`, ativa o GitHub Pages em `/docs` e criptografa seus tokens do TikTok nos Secrets do repositório.

## Uso semanal (abastecer a fila quando ligar o PC)

- Enviar vídeos prontos de `out/fila-tiktok/` para a nuvem:
  ```powershell
  python e:\Videosexplicativos\scripts\cloud_sync.py --push
  ```
- Ver quantos dias de vídeos ainda estão na fila da nuvem:
  ```powershell
  python e:\Videosexplicativos\scripts\cloud_sync.py --status
  ```
- Atualizar apenas os tokens/chaves (`TIKTOK_MODE=direct`, etc.) depois de aprovar a auditoria:
  ```powershell
  python e:\Videosexplicativos\scripts\cloud_sync.py --sync-secrets
  ```

> **Importante:** Assim que o workflow na nuvem estiver rodando, mantenha a automação local **Postagem Diária TikTok** desativada para não duplicar envios.
