# openMCP

`imgcli` projesinin SOLID ve clean code ile baştan yazılmış hali. ChatGPT/Codex
hesabının yeteneklerini (sohbet, web araştırması, Codex ajanı, görsel/GIF, ses,
realtime sesli oturum) tek pakette dört arayüzle sunar:

| Arayüz | Komut | Ne |
| --- | --- | --- |
| MCP sunucusu | `python -m openmcp mcp` | stdio JSON-RPC, 21 araç |
| Web arayüzü | `python -m openmcp web` | `http://127.0.0.1:8770` galeri, `/voice` sesli oturum |
| Proxy | `python -m openmcp proxy` | `http://127.0.0.1:8788/v1` OpenAI + Anthropic uyumlu |
| CLI | `python -m openmcp <komut>` | image, chat, research, speak, listen, agent, usage, models, accounts |

Gereksinim: Python 3.11+ (zstd yanıtları için 3.14+) ve `pip install websockets`.
Kimlik, Codex CLI'nin `~/.codex/auth.json` dosyasından gelir; token süresi
dolmadan kendiliğinden yenilenir, yenilenen değer aynı dosyaya atomik yazılır.

## Kurulum

```powershell
claude mcp add openmcp -- python -m openmcp mcp        # openMCP klasöründe çalıştır
# ya da kurup her yerden:
pip install -e C:\Users\deizer\Desktop\Project\openMCP
claude mcp add openmcp -- openmcp mcp
```

Ortam değişkenleri: `OPENMCP_HOME` (veri klasörü, varsayılan `openMCP/data`),
`CODEX_HOME` (varsayılan `~/.codex`), `CODEX_BIN` (codex yolu).
Eski galeriyi taşımak için `imgcli/out` klasörünü `openMCP/data/out` olarak kopyala.

## MCP araçları

| Grup | Araçlar |
| --- | --- |
| Metin | `chat`, `research`, `agent`, `usage`, `models` |
| Medya | `generate_image`, `edit_image`, `animate_image`, `list_gallery`, `get_image`, `speak`, `listen` |
| Sesli oturum | `voice_session`, `voice_delegate`, `voice_stop`, `voices` |
| Hesap | `account_status`, `use_account`, `refresh_account`, `login`, `login_status` |

## Proxy

```powershell
$env:OPENAI_BASE_URL = "http://127.0.0.1:8788/v1"; $env:OPENAI_API_KEY = "sk-local"
$env:ANTHROPIC_BASE_URL = "http://127.0.0.1:8788"; $env:ANTHROPIC_AUTH_TOKEN = "sk-local"
```

Gerçek akış (token token), araç çağrısı ↔ araç sonucu döngüsü, görseller ve
önbellek kullanımı (`cached_tokens` / `cache_read_input_tokens`) her iki biçimde
de iletilir. Anthropic `web_search` sunucu aracı Codex `web_search`'üne çevrilir.
API anahtarı doğrulanmaz; bu yüzden yalnızca `127.0.0.1`'de dinler.

## Mimari

```
openmcp/
  config.py, errors.py, container.py   ayarlar, hata türleri, kompozisyon kökü (DI)
  util/        jwt, uuid7, atomik JSON, MIME/data URL
  transport/   başlık sırasını koruyan HTTPS istemcisi, istemci kimlik profilleri
  auth/        AccountStore (kalıcılık) · OAuthClient (ağ) · AuthService (politika) · LoginManager (PKCE)
  codex/       ResponsesClient (WS/SSE taşıma stratejileri + ortak olay ayrıştırıcı),
               ChatService, ModelCatalog, UsageService, CodexAgent, AppServer
  images/      raster (PNG/palet), gif (sprite sheet→GIF), client (uç zarfı), gallery, service
  audio/       realtime TTS/ASR
  voice/       VoiceBroker (SDP sinyalleşmesi), DelegationRunner
  mcp/         protocol (araçtan bağımsız JSON-RPC), tools/<grup>.py, server
  web/         http_app (küçük yönlendirici + akış), jobs (iş kuyruğu), routes, static/
  proxy/       openai_chat, anthropic (çevirmenler), server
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

28 çevrimdışı test: PNG çözme, LZW gidiş-dönüş, sprite sheet→GIF, olay
ayrıştırma, OpenAI/Anthropic çevirisi ve akışı, hesap deposu ve token yenileme,
görsel servisi, iş kuyruğu, MCP protokolü, proxy rotaları.

## Bilinen uç davranışları (ölçüldü)

- Görsel ucu `size` parametresini yok sayıyor; en-boy oranını model seçiyor
  (eski kodda da aynı). GIF dilimleme gerçek boyuttan yapıldığı için etkilenmez.
- Görsel ucu `n`i yok sayıyor; varyasyonlar paralel ayrı isteklerdir.
- Üst düzey `instructions` önek önbelleğini tamamen kapatıyor (4 tur boyunca 0); sistem istemi
  bu yüzden gerçek istemci gibi `developer` mesajı olarak gönderilir.
- WS akışı masaüstü uygulamasının kaydıyla aynı: ön ısıtma (`generate:false`), konuşma başına
  açık bağlantı ve `previous_response_id` ile artımlı girdi. Konuşmanın 2. turundan itibaren
  %96–99 önbellek isabeti; geçmiş uyuşmazsa ya da bağlantı düşerse tam istekle yeni bağlantı.
- `prompt_cache_key` = `session-id` = konuşma kimliği (UUIDv7), kayıttaki gibi.
- `output_format: "gif"` hesap yetkisi istiyor; GIF bu yüzden yerelde kodlanır.
