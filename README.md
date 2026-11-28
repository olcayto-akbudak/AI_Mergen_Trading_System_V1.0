# BIST Tarama Panosu

Sunucusuz, tamamen ücretsiz piyasa araştırma boru hattı. GitHub Actions veriyi
toplar ve JSON üretir, GitHub Pages statik panoyu servis eder. Ne VPS gerekir,
ne kişisel bir bilgisayarın açık olması, ne de tarayıcıda API anahtarı tutmak.

```
GitHub Actions (cron)          GitHub Pages
  KAP + yfinance + EVDS  ──►  docs/data/ozet.json  ──►  docs/index.html
  deterministik filtre                                   (Chromebook, telefon)
  LLM özet (yalnız eşiği geçenler)
```

## Depodaki mevcut durum

Bu README hedeflenen mimariyi anlatır. **Depo bu hâliyle aşağıdaki kurulum adımlarıyla çalışmaz:**

- `main.py`, `degerlendir` ve `topla` modüllerini `pipeline` paketi içinde arar. Depoda `pipeline/` klasörü yoktur; Python dosyaları kök klasördedir.
- `requirements.txt` ve `docs/` klasörü yoktur. `index.html` kök klasördedir.
- `tarama.yml` kök klasördedir. GitHub Actions yalnızca `.github/workflows/` altındaki iş akışlarını çalıştırdığı için tarama otomatik başlamaz.

## Kurulum (hedeflenen yapı)

1. Depoyu oluştur (**private** öner) ve dosyaları koy.
2. Settings → Secrets and variables → Actions → New repository secret:
   - `LLM_API_KEY` — Google AI Studio anahtarı (https://aistudio.google.com/apikey)
   - `LLM_YEDEK_API_KEY` — OpenRouter anahtarı (birincisi düşerse devreye girer)
   - `EVDS_API_KEY` — TCMB (https://evds3.tcmb.gov.tr → Profilim → API KEY KOPYALA)
3. Settings → Pages → Source: `Deploy from a branch`, branch `main`, klasör `/docs`.
4. Actions sekmesinden `BIST taraması` → `Run workflow` ile ilk koşuyu elle başlat.
5. Pano: `https://<kullanıcı>.github.io/<depo>/`

Yerelde denemek için ağa çıkmadan:

```bash
pip install -r requirements.txt
python -m pipeline.main --kuru      # örnek veriyle boru hattını test eder
python -m pipeline.main --dilim 0   # gerçek koşu, belirli dilim
```

## Tasarım kararları

**LLM veri kaynağı değildir.** Her sayı KAP, Yahoo Finance veya TCMB'den gelir.
LLM yalnızca önüne konan bildirim metnini özetler. İstem, hafızadan bilgi
eklemeyi açıkça yasaklar ve her çıktı için bildirimden birebir bir dayanak
alıntısı ister. `_dayanak_dogrula` bu alıntının kaynak metinde gerçekten geçip
geçmediğini kontrol eder — geçmiyorsa kart panoda **"alıntı metinde bulunamadı"**
rozetiyle işaretlenir. Bu, uydurmayı yakalayan tek otomatik mekanizmadır; kırmızı
rozet gördüğün kartın özetine güvenme.

**Katmanlı kapsam.** "Tüm BIST" veri katmanında karşılanır, LLM katmanında değil:

| Katman | Kapsam | Sıklık |
|---|---|---|
| A — izleme listesi | ~20 hisse | her koşu |
| B — tüm BIST | ~750 hisse, 8 dilim | her koşuda 1 dilim |
| Filtre | deterministik puan | LLM yok |
| LLM | eşiği geçen, günde en fazla 40 | ücretsiz kota içinde |

**Neden dilimli?** borsapy KAP'ı resmî bir API'den okumuyor — sayfa kaynağındaki
gömülü veriyi regex ile ayrıştırıyor ve **sembol başına bir HTTP isteği**
gerektiriyor. 750 şirketi her koşuda taramak hem KAP'a karşı kaba, hem de
engellenme riski. Dilimli tarama tüm listeyi ~2 günde bir tam dönüyor.

**Neden deterministik filtre?** Önem puanı anahtar kelime + fiyat/hacim eşiğinden
hesaplanır. Tekrarlanabilir, denetlenebilir ve bedava. `config.yaml` içindeki
ağırlıkları kendi tecrübene göre değiştir — asıl kalibrasyon burada yapılır,
prompt'ta değil.

## Bilinen sınırlar

- **KAP ayrıştırması kırılgan.** KAP sayfa yapısını değiştirirse bildirimler
  sessizce boş döner. Panodaki "yeni bildirim" sayısı günlerce 0 ise ilk
  bakılacak yer burasıdır.
- **Actions cron gecikir.** Yoğunlukta 5–30 dakika sapabilir; dakika hassasiyeti
  gerektiren hiçbir şey için kullanma.
- **Depo şişmesi.** Her koşu `docs/data/arşiv` altına dosya yazar. 30 günden
  eskiler budanıyor ama git geçmişi büyümeye devam eder; yılda bir squash gerekebilir.
- **Actions dakika kotası.** Public depoda sınırsız, private depoda aylık ücretsiz
  dakika kotası var. Günde 4 koşu × ~5 dk ≈ ayda 450 dk — rahat sığar, yine de
  Settings → Billing'den takip et.
- **Tam bildirim metni JSON'a yazılmaz.** Yalnızca özet, alıntı ve KAP linki
  saklanır. Kaynak metni yeniden yayımlamak istemiyoruz.

## Uyarı

Özetler bir dil modeli tarafından üretilir ve hatalı olabilir. Bu sistem
**dikkat yönlendiricidir, sinyal üreteci değildir** — "şuraya bak" der,
"şunu al" demez. Yatırım tavsiyesi değildir.
Geçmiş veriler veya sistemin çıktıları gelecekteki getiriyi garanti etmez.
