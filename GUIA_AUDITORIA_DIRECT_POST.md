# Guia — Auditoria de Produção do TikTok (**Direct Post**)

Para sair do **Sandbox (`inbox`/rascunhos)** e publicar **automaticamente com legenda e hashtags** (`TIKTOK_MODE=direct`), o TikTok exige passar pela revisão do app **Helper** em **Production**.

*(Use as URLs geradas após rodar `cloud_sync.py --deploy-repo` — troque `<SEU-USER>/<SEU-REPO>` pelos seus valores reais.)*

## 1. Preencher App Details em Production (`developers.tiktok.com`)
- **App Icon (`1024×1024` PNG):** envie `cloud/docs/app-icon.png`.
- **App Name:** `Helper`
- **Category:** `Education` (ou `Social / Content Creation`)
- **Description (em inglês):**
  > Helper is a creator tool that uploads and publishes original 9:16 educational videos (physics, biology, anatomy, and history) directly to the creator's authorized TikTok account using TikTok Login Kit and Content Posting API with explicit creator publishing controls.
- **Website / Web/Desktop URL:** `https://<SEU-USER>.github.io/<SEU-REPO>/`
- **Terms of Service URL:** `https://<SEU-USER>.github.io/<SEU-REPO>/terms.html`
- **Privacy Policy URL:** `https://<SEU-USER>.github.io/<SEU-REPO>/privacy.html`

## 2. Products & Scopes em Production
- **Login Kit → Redirect URI (Web/Desktop):**
  `https://<SEU-USER>.github.io/<SEU-REPO>/callback.html`
- **Content Posting API → Direct Post:** ative a chave **Direct Post**.
- **Scopes obrigatórios:**
  - `user.info.basic`
  - `video.upload`
  - `video.publish`
  - `video.list`

## 3. Como gravar o Demo Video obrigatório (~45–60s)
O revisor do TikTok precisa ver o fluxo completo sem cortes confusos:
1. Abra `https://<SEU-USER>.github.io/<SEU-REPO>/` mostrando o app e o link para **Direct Post Preview**.
2. Mostre a tela de login oficial do **TikTok OAuth** (`--auth-url`), autorize sua conta e mostre o redirecionamento em `callback.html`.
3. Abra **`demo.html`** (ou grave mostrando o app):
   - Mostre o `@creator` carregado via `creator_info/query`;
   - Edite a legenda e hashtags;
   - Selecione explicitamente a **Privacidade** (mostrando que **não** vem pré-selecionada);
   - Marque **Comment / Duet / Stitch** (mostrando que começam desmarcados);
   - Ative brevemente **Disclose video content** para demonstrar a opção comercial e o aviso de **Music Usage Confirmation**;
   - Clique em **Post to TikTok**.
4. *(Opcional)* Mostre o vídeo aparecendo no perfil do TikTok.

## 4. Checklist de submissão (Direct Post UX Compliance)
- [x] Consulta `POST /v2/post/publish/creator_info/query/` implementada (`tiktok_poster.py --creator-info`).
- [x] Privacidade **não** pré-selecionada na UI de revisão (`demo.html`).
- [x] Comment / Duet / Stitch **desmarcados** por padrão na UI (`demo.html`).
- [x] Aviso de **Commercial Content Disclosure** e **Music Usage Confirmation** visível (`demo.html`).
- [x] Páginas reais de **Terms of Service**, **Privacy Policy** e **Redirect URI** no ar via HTTPS (GitHub Pages).

## 5. Após aprovação do TikTok
1. Troque `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET` (chaves de **Production**, não Sandbox), `TIKTOK_REDIRECT_URI` (`https://<SEU-USER>.github.io/<SEU-REPO>/callback.html`) e `TIKTOK_MODE=direct` no `e:\Videosexplicativos\.env`.
2. Gere o novo login OAuth em Production e salve os tokens:
   ```powershell
   python e:\Videosexplicativos\scripts\tiktok_poster.py --auth-url
   python e:\Videosexplicativos\scripts\tiktok_poster.py --exchange-code "URL_OU_CODE" --save-env
   ```
3. Valide as permissões da conta:
   ```powershell
   python e:\Videosexplicativos\scripts\tiktok_poster.py --creator-info
   ```
4. Envie os novos tokens e `TIKTOK_MODE=direct` para a nuvem:
   ```powershell
   python e:\Videosexplicativos\scripts\cloud_sync.py --sync-secrets
   ```
Pronto! A partir daí, o GitHub Actions publica **todo dia às 09:00 BRT diretamente no perfil com legenda e hashtags verificadas**, mesmo com seu PC desligado.
