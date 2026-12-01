# Google Video MCP (Gemini Omni Flash + Veo 3.1)

Claude'un Google'ın video modelleriyle doğrudan video üretmesini sağlayan bağdaştırıcı (MCP sunucusu).

**Önemli:** Google Flow'un herkese açık bir API'si yok. Bu sunucu, Flow'un içinde çalışan modellere (Gemini Omni Flash ve Veo 3.1) Google'ın resmi **Gemini API**'si üzerinden bağlanıyor. Ücretlendirme Flow aboneliğinden değil, **Gemini API faturalandırmasından** yapılır.

## Araçlar

| Araç | Ne yapar |
|---|---|
| `omni_generate_video` | Omni ile 3–10 sn video. Metinden, referans görselden veya önceki bir videoyu **düzenleyerek/uzatarak** |
| `veo_generate_video` | Veo 3.1 ile 4/6/8 sn sesli video (lite / fast / standard) |
| `check_video_job` | İşin durumunu ve hazır videonun linkini verir |
| `list_video_jobs` | Son işleri listeler |

## Kurulum (yaklaşık 15 dakika)

### 1. Gemini API anahtarı al
1. https://aistudio.google.com/apikey adresine git, **Create API key** de.
2. Video modelleri için projede **faturalandırmayı (billing) aç**. Ücretsiz katmanda video üretimi çalışmaz.

### 2. Sunucuyu yayına al (Render örneği)
1. Bu klasörü bir GitHub deposuna yükle.
2. https://render.com → **New → Blueprint** → depoyu seç (`render.yaml` otomatik okunur).
3. Ortam değişkenlerini doldur:
   - `GEMINI_API_KEY`: 1. adımdaki anahtar
   - `ACCESS_TOKEN`: Render otomatik üretir (gizli şifren, kimseyle paylaşma)
   - `PUBLIC_BASE_URL`: Render'ın verdiği adres, ör. `https://google-video-mcp.onrender.com`
4. Deploy et. `https://<adresin>/health` açıldığında `{"ok": true, ...}` görmelisin.

Railway, Fly.io veya Docker çalıştıran herhangi bir sunucu da olur.

### 3. Claude'a bağla
1. claude.ai → **Ayarlar → Bağlayıcılar (Connectors) → Özel bağlayıcı ekle**
2. URL: `https://<adresin>/mcp/<ACCESS_TOKEN>`
3. Kaydet. Artık Claude'a "Omni ile şu sahneyi üret" diyebilirsin.

## Bilmen gerekenler
- **Güvenlik:** URL'deki `ACCESS_TOKEN` tek koruma. URL'yi bilen herkes senin API kredini harcayabilir. Sızarsa token'ı değiştir.
- **Videolar** sunucu diskinde durur. Render'ın ücretsiz/starter planında disk yeniden başlatmada silinebilir; videoları hemen indir ya da kalıcı disk ekle.
- **İşler** bellekte tutulur, sunucu yeniden başlarsa iş listesi sıfırlanır.
- **Veo** ürettiği dosyaları Google tarafında yaklaşık 2 gün tutar; sunucu bunları hemen indirip kendi diskine kaydeder.
- **Omni düzenleme:** Hazır bir Omni videosunu değiştirmek için `check_video_job` sonucundaki `interaction_id`'yi `previous_interaction_id` olarak ver ("kediyi siyah yap", "5 saniye uzat" gibi).
- Bu sunucu, Gemini API'nin Aralık 2026'daki belgelerine göre yazıldı. Google alan adlarını değiştirirse küçük güncelleme gerekebilir.
