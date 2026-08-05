"""
Değerlendirme katmanı.

İki aşama:
  1. Deterministik puanlama — LLM yok, tekrarlanabilir, denetlenebilir.
  2. LLM özetleme — yalnızca eşiği geçenlere, yalnızca önüne konan metin üzerinden.

LLM'in hafızasından sayı üretmesi yasak. İstem bunu açıkça söyler ve çıktı
şeması her iddia için bildirim metninden bir dayanak alıntısı ister.
"""

from __future__ import annotations

import json
import logging
import re

import requests

log = logging.getLogger("degerlendir")

ISTEM_SISTEM = (
    "Sen bir finansal metin analistisin. SADECE sana verilen KAP bildirimi metnini "
    "kullanırsın. Kendi bilgi birikiminden hiçbir sayı, tarih, oran veya olay ekleme. "
    "Metinde olmayan bir bilgi sorulursa alanı null bırak. "
    "Yatırım tavsiyesi verme, al/sat önerme, fiyat hedefi üretme. "
    "Yalnızca geçerli JSON döndür; markdown, kod bloğu veya açıklama ekleme."
)

ISTEM_SEMA = """Aşağıdaki KAP bildirimini analiz et ve şu JSON şemasıyla yanıtla:

{
  "ozet": "en fazla 2 cümle, olgusal, yorumsuz",
  "kategori": "sermaye_islemi | finansal_rapor | sozlesme_ihale | ortaklik_yapisi | yonetim | soylenti_yanit | diger",
  "somut_tutar": "metinde geçen ana tutar ve para birimi, yoksa null",
  "taraf": "metinde geçen karşı taraf/kurum, yoksa null",
  "dayanak": "yukarıdaki alanları destekleyen, bildirimden birebir en fazla 15 kelimelik alıntı",
  "belirsizlik": "metnin cevaplamadığı, takip edilmesi gereken tek soru"
}

BİLDİRİM BAŞLIĞI: {baslik}
BİLDİRİM METNİ:
{metin}
"""


# ---------------------------------------------------------------------------
# 1. Deterministik puanlama
# ---------------------------------------------------------------------------

def puanla(bildirimler, fiyatlar, ayar) -> list:
    """Her bildirime puan ve gerekçe yazar, puana göre sıralı döndürür."""
    kelimeler = {k.lower(): v for k, v in ayar["onem"]["anahtar_kelimeler"].items()}
    f_ayar = ayar["fiyat"]

    for b in bildirimler:
        baslik = b.baslik.lower()
        for kelime, puan in kelimeler.items():
            if kelime in baslik:
                b.puan += puan
                b.gerekce.append(f"başlık: '{kelime}' (+{puan})")

        fd = fiyatlar.get(b.sembol)
        if fd and fd.degisim_yuzde is not None:
            if abs(fd.degisim_yuzde) >= f_ayar["hareket_esigi_yuzde"]:
                b.puan += f_ayar["hareket_puani"]
                b.gerekce.append(
                    f"fiyat {fd.degisim_yuzde:+.2f}% (+{f_ayar['hareket_puani']})")
            if fd.hacim_kat and fd.hacim_kat >= f_ayar["hacim_kat_esigi"]:
                b.puan += f_ayar["hacim_puani"]
                b.gerekce.append(
                    f"hacim {fd.hacim_kat:.1f}x ort. (+{f_ayar['hacim_puani']})")

    return sorted(bildirimler, key=lambda x: x.puan, reverse=True)


def elenenler(bildirimler, esik: int):
    gecen = [b for b in bildirimler if b.puan >= esik]
    elenen = len(bildirimler) - len(gecen)
    log.info("puanlama: %d bildirimden %d tanesi eşiği geçti, %d elendi",
             len(bildirimler), len(gecen), elenen)
    return gecen


# ---------------------------------------------------------------------------
# 2. LLM özetleme
# ---------------------------------------------------------------------------

def _cagir(taban_url: str, model: str, anahtar: str, mesajlar: list,
           sicaklik: float, maks_jeton: int, zaman_asimi: int = 90) -> str:
    r = requests.post(
        f"{taban_url}/chat/completions",
        headers={"Authorization": f"Bearer {anahtar}",
                 "Content-Type": "application/json"},
        json={"model": model, "messages": mesajlar,
              "temperature": sicaklik, "max_tokens": maks_jeton},
        timeout=zaman_asimi,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _json_ayikla(metin: str) -> dict | None:
    """Model markdown çitleri veya önsöz eklerse temizler."""
    if not metin:
        return None
    temiz = re.sub(r"^```(?:json)?|```$", "", metin.strip(), flags=re.M).strip()
    try:
        return json.loads(temiz)
    except json.JSONDecodeError:
        eslesme = re.search(r"\{.*\}", temiz, re.S)
        if eslesme:
            try:
                return json.loads(eslesme.group(0))
            except json.JSONDecodeError:
                pass
    return None


def ozetle(bildirim, ayar, anahtarlar: dict) -> dict | None:
    """
    Tek bildirimi özetler. Birincil kaynak başarısız olursa yedeğe düşer.
    Dönen sözlükte 'kaynak_model' alanı hangi modelin ürettiğini kaydeder —
    çıktının denetlenebilir olması için şart.
    """
    if not bildirim.icerik:
        return None

    l = ayar["llm"]
    mesajlar = [
        {"role": "system", "content": ISTEM_SISTEM},
        {"role": "user", "content": ISTEM_SEMA
            .replace("{baslik}", bildirim.baslik)
            .replace("{metin}", bildirim.icerik)},
    ]

    denemeler = [
        (l["taban_url"], l["model"], anahtarlar.get("birincil")),
        (l.get("yedek_taban_url"), l.get("yedek_model"), anahtarlar.get("yedek")),
    ]
    for taban, model, anahtar in denemeler:
        if not (taban and model and anahtar):
            continue
        try:
            ham = _cagir(taban, model, anahtar, mesajlar,
                         l["sicaklik"], l["maks_jeton"])
            veri = _json_ayikla(ham)
            if veri:
                veri["kaynak_model"] = model
                veri["dogrulanabilir"] = _dayanak_dogrula(veri, bildirim.icerik)
                return veri
            log.warning("%s: JSON ayrıştırılamadı (%s)", bildirim.bildirim_id, model)
        except requests.RequestException as exc:
            log.warning("%s: %s çağrısı başarısız: %s", bildirim.bildirim_id, model, exc)
    return None


def _dayanak_dogrula(veri: dict, kaynak_metin: str) -> bool:
    """
    Modelin verdiği alıntı gerçekten bildirimde geçiyor mu?
    Geçmiyorsa alıntı uydurulmuş demektir — kart arayüzde işaretlenir.
    """
    dayanak = (veri.get("dayanak") or "").strip()
    if not dayanak:
        return False
    normal = lambda s: re.sub(r"\s+", " ", s.lower())
    return normal(dayanak)[:60] in normal(kaynak_metin)
