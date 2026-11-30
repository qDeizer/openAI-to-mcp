# openMCP

ChatGPT/Codex hesabının yeteneklerini (sohbet, web araması ve derin araştırma, Codex
ajanı, görsel/GIF, TTS/STT, canlı sesli oturum, realtime araç çağrısı, kalan kullanım)
**tek serviste** hem OpenAI uyumlu **API** hem **MCP** olarak sunar.

| Arayüz | Komut | Ne |
| --- | --- | --- |
| Birleşik sunucu | `python -m openmcp serve` | `:8788` → `/v1` API · `/mcp` MCP (HTTP) · `/` web · `/voice` canlı ses |
| MCP (stdio) | `python -m openmcp mcp` | stdio JSON-RPC (Claude Code vb.) |
| CLI | `python -m openmcp <komut>` | image, chat, search, research, speak, listen, agent, usage, models, accounts |

`proxy` ve `web` komutları geriye uyumluluk için `serve`'ü başlatır. Gereksinim:
Python 3.11+ ve `pip install websockets`. MP3/OGG/OPUS/M4A ses için `ffmpeg`
(`OPENMCP_FFMPEG` ya da PATH); WAV/PCM ffmpeg'siz çalışır. Kimlik Codex CLI'nin
`~/.codex/auth.json` dosyasından gelir; token kendiliğinden yenilenir.

## Kurulum

```powershell
python -m openmcp serve                                  # API + MCP + web, tek port
claude mcp add --transport http openmcp http://127.0.0.1:8788/mcp
# ya da stdio:
claude mcp add openmcp -- python -m openmcp mcp
```

Ortam değişkenleri: `OPENMCP_HOME` (veri klasörü), `CODEX_HOME` (varsayılan `~/.codex`),
`CODEX_BIN`, `OPENMCP_FFMPEG`, `OPENMCP_LIVE_BACKEND` (realtime | live), `OPENMCP_API_KEY` (virgülle birden çok; tanımlıysa `/v1` ve
`/mcp` isteklerinde `Authorization: Bearer`, `x-api-key` ya da tarayıcı realtime alt
protokolü `openai-insecure-api-key.<anahtar>` zorunlu).

## Özellik matrisi (API ↔ MCP)

| Yetenek | API (OpenAI/9router biçimi) | MCP aracı |
| --- | --- | --- |
| Sohbet (akış, araç çağrısı, görsel/dosya girdisi, `reasoning_effort`, `max_tokens`, `response_format` json_schema, `verbosity`, `reasoning_content`, kaynaklar) | `POST /v1/chat/completions`, `/v1/responses`, `/v1/messages` | `chat` (images, files, max_output_tokens, response_format, verbosity, web_search, tools, effort) |
| Token sayımı | `POST /v1/messages/count_tokens` | `count_tokens` |
| Modeller, yetenekler, ayarlar (vision, dosya, araç, effort seviyeleri, varsayılan effort, çıktı sınırı, bağlam, verbosity, aç/kapa) | `GET /v1/models`, `/v1/models/info` (9router), `GET\|PUT\|DELETE /v1/models/{id}/settings` | `models`, `model_settings` |
| Hızlı web araması | `POST /v1/search` (9router: `results[] + answer`) | `web_search` |
| Derin araştırma (kaynakçalı rapor, SSE akışı) | `POST /v1/research` (`stream: true`) | `research` |
| Görsel üret / düzenle / GIF | `POST /v1/images/generations`, `/v1/images/edits`, `/v1/images/animations` | `generate_image`, `edit_image`, `animate_image` |
| Galeri | `GET /v1/images`, `GET\|DELETE /v1/images/{ad}` | `list_gallery`, `get_image`, `delete_image` |
| TTS | `POST /v1/audio/speech` (wav, pcm, mp3, opus, aac, flac) | `speak` |
| STT / çeviri | `POST /v1/audio/transcriptions`, `/v1/audio/translations` (json, text, verbose_json, srt, vtt) | `listen` (`translate`) |
| Realtime kalıcı oturum (GA, araç çağrısı, ses, bağlam korunur) | `WS /v1/realtime?model=gpt-realtime` | `realtime_open`, `realtime_send`, `realtime_close` (sunucu soketi açık tutar) |
| Realtime tek tur (metin/ses + araçlar, araç döngüsü `items` ile) | `POST /v1/realtime/turn` | `realtime` |
| Realtime WebRTC + sideband | `POST /v1/realtime/calls`, `WS /v1/realtime?call_id=` | — |
| Canlı sesli oturum (ses + LLM + araçlar) | `POST /v1/live/sessions`, `/v1/realtime/calls[/{id}/hangup]`, `POST /v1/voice/delegate`, web `/voice` | `voice_session` (realtime \| live), `voice_hangup`, `voice_delegate`, `voices` |
| Kalan kullanım | `GET /v1/usage`, `GET /v1/key/status` (9router) | `usage` |
| Codex ajanı | `POST /v1/agent` | `agent` |
| Hesaplar | `GET /v1/accounts`, `POST /v1/accounts/{id}/activate\|refresh`, `DELETE /v1/accounts/{id}`, `POST /v1/accounts/import`, `POST /v1/accounts/login`, `GET /v1/accounts/login/{state}` | `account_status`, `use_account`, `refresh_account`, `login`, `login_status`, `import_account`, `remove_account` |

## Model ayarları

Varsayılanlar Codex kataloğundan gelir (girdi türleri → vision, desteklenen effort seviyeleri
ve varsayılanı, bağlam penceresi, paralel araç, verbosity). `data/model_settings.json`'da
model başına geçersiz kılınır (`PUT /v1/models/{id}/settings` ya da MCP `model_settings`).
Ayarlar her isteğe tek noktada (`ResponsesClient` politikası) uygulanır; API, MCP ve sesli
devirler aynı kuralları görür: effort yoksa varsayılan, izinsiz effort en yakın izinliye
çekilir, `max_output_tokens` sınırlanır, kapalı vision/dosya/araç isteği 400 döner, kapalı
model listelenmez.

```bash
curl -X PUT localhost:8788/v1/models/gpt-6-luna/settings -d '{"default_effort":"low","max_output_tokens":2000,"vision":false}'
```

Eşitlik `tests/test_parity.py` ile korunur: her yetenek için API rotası ve MCP aracı kayıtlı
olmalıdır; birine eklenip diğerine eklenmeyen özellik testi kırar.

## Canlı ses + LLM aynı sohbette (ChatGPT sesli modu gibi)

Varsayılan yol OpenAI'nin ses ajanı kalıbıdır: **GA Realtime WebRTC + function tool +
sideband**. İstemci yalnızca sesi taşır; ses modeli iş gerektiren istekte `ask_assistant`
aracını çağırır, sunucu bunu `wss://…/v1/realtime?call_id=` kanalında yakalar, LLM'e (web
araması açık, oturum geçmişiyle) yaptırır ve `function_call_output` + `response.create` ile
sonucu konuşturur. İstemcide devretme mantığı gerekmez.

```
istemci ──SDP offer──▶ /api/session · voice_session · /v1/live/sessions
            ◀──answer── (GA Realtime çağrısı, ses doğrudan OpenAI'ye)
sunucu  ══sideband WS (call_id)══▶ OpenAI
  ◀ response.function_call_arguments.done  name=ask_assistant {request}
  ▶ (DelegationRunner: LLM + web_search)
  ▶ conversation.item.create function_call_output · response.create  → model sonucu söyler
```

`POST /v1/live/sessions` (GA Live sözleşmesi, ör. Hermes `voice_chat_mode: gpt-live`) aynı
yola çevrilir (`OPENMCP_LIVE_BACKEND=realtime`, varsayılan). `OPENMCP_LIVE_BACKEND=live`
isteği `codex/live/sessions`'a olduğu gibi iletir; devretme o zaman istemcide
(`session.delegation.created` → `session.commentary.append`, MCP: `voice_session mode=live`
+ `voice_delegate`). Ölçüm: ChatGPT kimliğiyle GA Live oturumu açılıyor (201) ama medya
kanalında ICE kurulmuyor; GA Realtime çağrısı aynı ağda ~3 sn'de bağlanıyor.

Dahili `/voice` sayfası bu akışı kullanır (`?say=metin` mikrofonu TTS ile değiştirir,
test/demo için; ses oturum hazır olunca çalar).

Realtime araç çağrısı (OpenAI Realtime GA, kendi araçlarınızla): `WS /v1/realtime` içinde
`session.update` `tools` → `response.function_call_arguments.done` → istemci
`conversation.item.create` (`function_call_output`) + `response.create`. Relay olayları değiştirmez.

## Hermes bağlantısı (örnek `config.yaml`)

```yaml
custom_providers:
  - name: openMCP
    base_url: http://127.0.0.1:8788/v1
    key_env: OPENMCP_API_KEY
mcp_servers:
  openmcp:
    url: http://127.0.0.1:8788/mcp
    headers: {Authorization: "Bearer ${OPENMCP_API_KEY}"}
stt:
  provider: openai
  openai: {base_url: http://127.0.0.1:8788/v1, model: gpt-4o-mini-transcribe}
tts:
  provider: openai
  openai: {base_url: http://127.0.0.1:8788/v1, model: gpt-4o-mini-tts, voice: marin}
voice:
  voice_chat_mode: gpt-live          # /v1/live/sessions → realtime + sunucu devretmesi
  gpt_live: {base_url: http://127.0.0.1:8788/v1, api_key: local, voice: marin}
```

## İstemci paritesi: kimlik ve telemetri

Gerçek Codex masaüstü istemcisinin uçlara bıraktığı iz, çıkış isteklerinde de
birebir yeniden üretilir. **Cihaz kimliği** ([`auth/device.py`](openmcp/auth/device.py)):
`installation_id` + `oai-did` + çerezler + `chatgpt-account-id` makine üretilebilir
(tohum → deterministik UUID); `OPENMCP_DEVICE_SEED` aynı tohumu tekrar verir.
`oai-did` her kimlikli başlıkta ve çerezde taşınır. **Klasik sohbet ucu**
(`/backend-api/conversation`) artık çalışıyor: "Unusual activity" duvarı
**aşıldı**. Çözüm ([`codex/browser_solver.py`](openmcp/codex/browser_solver.py)):
uygulamanın birebir sentinel modülü (turnstile `dx` VM'i) **headless Edge/Chrome**
(CDP) içinde çalıştırılıp 3 sentinel başlığı üretilir; `Authorization: Bearer`
ile persona `chatgpt-paid` olur ve 403 kaybolur. Gövde **minimal** tutulur
(`action, messages, parent_message_id, model`; `conversation_mode` → 403,
`client_contextual_info` → 500). Tarayıcı yoksa Codex ucuna düşülür.
**Sentinel/webview** ([`codex/webview.py`](openmcp/codex/webview.py)): 60 sn'de
bir `sentinel/heartbeat` + `chat-requirements/prepare` akışı. Aşağıdakiler de eklenir:

- **`x-oai-attestation`** ([`codex/attestation.py`](openmcp/codex/attestation.py)):
  `{"v":1,"s":0,"t":"v1."+base64url(CBOR)}` zarfı; her sohbet isteğine **ve**
  realtime sideband WebSocket el sıkışmasına (`audio/realtime.py`) eklenir
  (yalnız ChatGPT/OAuth kimliğinde, API anahtarında değil). Kabuk, native
  DeviceCheck'in bulunmadığı platformlarda gerçek istemci gibi `error_code`
  dalına düşer.
- **Telemetri** ([`codex/telemetry.py`](openmcp/codex/telemetry.py),
  [`codex/tracker.py`](openmcp/codex/tracker.py)): kayıttaki üç akış da
  gönderilir — `codex/analytics-events/events` (turn/thread olayları),
  `ces/v1/telemetry/intake` (NDJSON debug log), `ab.chatgpt.com/otlp/v1/metrics`
  (OTLP/JSON, `statsig-api-key`, gerçek metric adları `codex.turn.*` /
  `codex.websocket.*`). Her tur tamamlandığında tek noktadan
  (`ResponsesClient._raw`) tetiklenir; en iyi çaba, sohbeti etkilemez.
- **Sistematik deney** ([`codex/probe.py`](openmcp/codex/probe.py),
  `openmcp probe --drop <başlık>`): tek bir başlığı/zamanlamayı değiştirip
  sonucu (`200` / `403 Unusual activity`) `probe_results.jsonl`'e kaydeder;
  "hangi başlık işaretletiyor / dakikada kaç istek" sorularını kontrollü yanıtlar.

## Mimari

```
openmcp/
  config.py, errors.py, container.py   ayarlar, hata türleri, kompozisyon kökü (DI)
  util/        jwt, uuid7, atomik JSON, MIME/data URL
  transport/   başlık sırasını koruyan HTTPS istemcisi, istemci kimlik profilleri
  auth/        AccountStore (kalıcılık) · OAuthClient (ağ) · AuthService (politika) · LoginManager (PKCE)
  codex/       ResponsesClient (WS/SSE taşıma stratejileri + ortak olay ayrıştırıcı),
               ChatService (sohbet, web araması, araştırma), ModelCatalog, ModelSettings, UsageService, CodexAgent
  images/      raster (PNG/palet), gif (sprite sheet→GIF), client (uç zarfı), gallery, service
  audio/       realtime (TTS/STT), codec (her biçim ↔ PCM16, ffmpeg)
  realtime/    upstream (ChatGPT kimliğiyle HTTP/WS), live (oturumlar), sideband (sunucu devretmesi),
               relay (WS), turn (tek tur), sessions (MCP için kalıcı realtime oturumları)
  voice/       DelegationRunner (sesli devirleri LLM'e yaptırır, web araması açık)
  mcp/         protocol (araçtan bağımsız JSON-RPC), http (Streamable HTTP), tools/<grup>.py, server
  web/         http_app (yönlendirici, akış, WebSocket, multipart), websocket, routes, static/
  proxy/       openai_chat, anthropic (çevirmenler), models, media, search, realtime, account, server
  server.py    birleşik sunucu: API + MCP + web tek portta (Mux, ApiKeyGuard)
```

- Her katman yalnızca altındakine bağımlıdır; nesneleri yalnızca `Container` kurar.
- Taşıma (WS/SSE) bir strateji: ikisi de aynı ham olayları üretir, tek bir
  `EventParser` metni, araç çağrılarını ve kullanımı çıkarır.
- Çevirmenler saf işlevlerdir (ağ yok), bu yüzden doğrudan test edilir.
- Uca özgü sabitler (sürüm, user-agent, originator) yalnızca `transport/identity.py`'de.

## Test

```powershell
python -m unittest discover -s tests -t .
```

285 çevrimdışı test: görsel/GIF, olay ayrıştırma (kaynak ve akıl yürütme dahil),
OpenAI/Anthropic çevirisi, hesap ve token yenileme, MCP (stdio ve HTTP), WebSocket
çerçeveleri, multipart, ses kodeki, API anahtarı koruması, realtime/live yardımcıları.

## Bilinen uç davranışları (ölçüldü)

- Görsel ucu `size` parametresini yok sayıyor; en-boy oranını model seçiyor
  (eski kodda da aynı). GIF dilimleme gerçek boyuttan yapıldığı için etkilenmez.
- Görsel ucu `n`i yok sayıyor; varyasyonlar paralel ayrı isteklerdir.
- Barındırılan araçlar (`web_search`) Codex WS taşımasında hiç olay döndürmüyor (90 sn
  sessizlik); aynı istek SSE'de ~4 sn. `auto` taşıma bu isteklerde doğrudan SSE kullanır.
- ChatGPT kimliğiyle: `wss://api.openai.com/v1/realtime` (araç çağrısı dahil) ve
  `POST api.openai.com/v1/realtime/calls` çalışıyor; GA Live yalnız
  `chatgpt.com/backend-api/codex/live/sessions` üzerinden (api.openai.com 403).
- Üst düzey `instructions` önek önbelleğini tamamen kapatıyor (4 tur boyunca 0); sistem istemi
  bu yüzden gerçek istemci gibi `developer` mesajı olarak gönderilir.
- WS akışı masaüstü uygulamasının kaydıyla aynı: ön ısıtma (`generate:false`), konuşma başına
  açık bağlantı ve `previous_response_id` ile artımlı girdi. Konuşmanın 2. turundan itibaren
  %96–99 önbellek isabeti; geçmiş uyuşmazsa ya da bağlantı düşerse tam istekle yeni bağlantı.
- `prompt_cache_key` = `session-id` = konuşma kimliği (UUIDv7), kayıttaki gibi.
- `output_format: "gif"` hesap yetkisi istiyor; GIF bu yüzden yerelde kodlanır.

## Kapsam ve sorumluluk

Bu proje, kendi ChatGPT/Codex hesabınızla kullanmak üzere bir köprüdür; bireysel
kullanım içindir. OpenAI Hizmet Şartları'nı ve ilgili sağlayıcı politikalarını
okuyup bunlara uymak kullanıcının sorumluluğundadır. Kod "olduğu gibi" sunulur
(ayrıca bir garanti verilmez).

## Lisans

MIT (bkz. [LICENSE](LICENSE)).
