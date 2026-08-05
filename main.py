"""
Koşu orkestratörü.

Akış:
    evren seç (katman A her koşu + katman B'nin bir dilimi)
      -> KAP bildirimleri
      -> daha önce görülenleri ele
      -> fiyat/hacim
      -> deterministik puanla
      -> eşiği geçenlerin tam metnini çek
      -> LLM özetle (tavana kadar)
      -> docs/data/*.json yaz

Kullanım:
    python -m pipeline.main                 # normal koşu
    python -m pipeline.main --kuru          # ağa çıkmaz, örnek veriyle test
    python -m pipeline.main --dilim 3       # belirli dilimi zorla
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import degerlendir, topla  # noqa: E402

KOK = Path(__file__).resolve().parent.parent
DURUM_YOLU = KOK / "pipeline" / "durum.json"

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("main")


# ---------------------------------------------------------------------------

def ayar_yukle() -> dict:
    return yaml.safe_load((KOK / "config.yaml").read_text(encoding="utf-8"))


def durum_yukle() -> dict:
    if DURUM_YOLU.exists():
        try:
            return json.loads(DURUM_YOLU.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.warning("durum.json bozuk, sıfırdan başlanıyor")
    return {"gorulen": {}, "dilim": 0, "son_kosu": None, "llm_sayac": {}}


def durum_yaz(durum: dict) -> None:
    # 45 günden eski bildirim kayıtlarını at, dosya şişmesin
    sinir = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    durum["gorulen"] = {k: v for k, v in durum["gorulen"].items() if v > sinir}
    DURUM_YOLU.write_text(json.dumps(durum, ensure_ascii=False, indent=1),
                          encoding="utf-8")


def evren_sec(ayar: dict, durum: dict, zorla_dilim: int | None) -> tuple[list[str], int]:
    """Katman A tamamı + katman B'nin sıradaki dilimi."""
    izleme = [s.upper() for s in ayar["katmanlar"]["izleme"]]
    tb = ayar["katmanlar"]["tum_bist"]
    if not tb.get("etkin"):
        return izleme, -1

    tumu = topla.tum_bist_sembolleri()
    if not tumu:
        log.warning("BIST listesi boş geldi, yalnızca izleme listesi taranacak")
        return izleme, -1

    n = max(1, int(tb["dilim_sayisi"]))
    dilim = zorla_dilim if zorla_dilim is not None else int(durum.get("dilim", 0)) % n
    kalanlar = [s for s in tumu if s not in izleme]
    parca = kalanlar[dilim::n]
    log.info("evren: %d izleme + %d dilim-%d (toplam BIST %d)",
             len(izleme), len(parca), dilim, len(tumu))
    return izleme + parca, dilim


def llm_kotasi_kaldi(ayar: dict, durum: dict) -> int:
    bugun = datetime.now(timezone.utc).date().isoformat()
    kullanilan = durum.get("llm_sayac", {}).get(bugun, 0)
    return max(0, int(ayar["onem"]["gunluk_llm_tavan"]) - kullanilan)


def llm_kotasi_dus(durum: dict, adet: int) -> None:
    bugun = datetime.now(timezone.utc).date().isoformat()
    durum.setdefault("llm_sayac", {})
    durum["llm_sayac"][bugun] = durum["llm_sayac"].get(bugun, 0) + adet
    durum["llm_sayac"] = {k: v for k, v in durum["llm_sayac"].items()
                          if k >= (datetime.now(timezone.utc).date()
                                   - timedelta(days=7)).isoformat()}


# ---------------------------------------------------------------------------

def kosu(kuru: bool = False, zorla_dilim: int | None = None) -> dict:
    ayar = ayar_yukle()
    durum = durum_yukle()

    anahtarlar = {
        "birincil": os.getenv("LLM_API_KEY", ""),
        "yedek": os.getenv("LLM_YEDEK_API_KEY", ""),
    }
    evds = os.getenv("EVDS_API_KEY", "")

    if kuru:
        from pipeline.ornek import ornek_veri
        semboller, dilim = ayar["katmanlar"]["izleme"][:3], -1
        bildirimler, fiyatlar, makro = ornek_veri()
    else:
        semboller, dilim = evren_sec(ayar, durum, zorla_dilim)
        log.info("KAP taranıyor: %d sembol", len(semboller))
        bildirimler = topla.bildirimleri_getir(semboller)
        yeni = [b for b in bildirimler if b.bildirim_id not in durum["gorulen"]]
        log.info("%d bildirim, %d tanesi yeni", len(bildirimler), len(yeni))
        bildirimler = yeni
        ilgili = sorted({b.sembol for b in bildirimler} | set(ayar["katmanlar"]["izleme"]))
        fiyatlar = topla.fiyat_durumu(ilgili)
        makro = topla.makro_seriler(ayar["makro"]["seriler"], evds)

    # --- deterministik aşama
    bildirimler = degerlendir.puanla(bildirimler, fiyatlar, ayar)
    gecenler = degerlendir.elenenler(bildirimler, ayar["onem"]["esik"])

    # --- LLM aşaması
    tavan = llm_kotasi_kaldi(ayar, durum)
    islenecek = gecenler[:tavan]
    if len(gecenler) > tavan:
        log.warning("günlük LLM tavanı: %d bildirim bugüne ertelendi", len(gecenler) - tavan)

    kartlar, llm_adet = [], 0
    for b in islenecek:
        if not kuru:
            b.icerik = topla.bildirim_metni(b.sembol, b.bildirim_id)
        analiz = degerlendir.ozetle(b, ayar, anahtarlar) if not kuru else {
            "ozet": "(kuru koşu — LLM çağrılmadı)", "kategori": "diger",
            "somut_tutar": None, "taraf": None, "dayanak": "", "belirsizlik": None,
            "kaynak_model": "yok", "dogrulanabilir": False,
        }
        if analiz:
            llm_adet += 1
        fd = fiyatlar.get(b.sembol)
        kartlar.append({
            **b.sozluk(),
            "icerik": "",                       # tam metni JSON'a koyma, telif+boyut
            "analiz": analiz,
            "fiyat": {
                "kapanis": getattr(fd, "kapanis", None),
                "degisim_yuzde": getattr(fd, "degisim_yuzde", None),
                "hacim_kat": getattr(fd, "hacim_kat", None),
            } if fd else None,
        })
        durum["gorulen"][b.bildirim_id] = topla.simdi()

    llm_kotasi_dus(durum, llm_adet)
    if dilim >= 0:
        durum["dilim"] = dilim + 1
    durum["son_kosu"] = topla.simdi()

    # --- fiyat hareketi olan ama bildirimi olmayanlar (ayrı bölüm)
    f_ayar = ayar["fiyat"]
    hareketler = [
        {"sembol": s, "degisim_yuzde": f.degisim_yuzde, "kapanis": f.kapanis,
         "hacim_kat": f.hacim_kat}
        for s, f in fiyatlar.items()
        if f.degisim_yuzde is not None
        and abs(f.degisim_yuzde) >= f_ayar["hareket_esigi_yuzde"]
    ]
    hareketler.sort(key=lambda x: abs(x["degisim_yuzde"]), reverse=True)

    cikti = {
        "guncellendi": topla.simdi(),
        "dilim": dilim,
        "istatistik": {
            "taranan_sembol": len(semboller),
            "yeni_bildirim": len(bildirimler),
            "esigi_gecen": len(gecenler),
            "llm_ozetlenen": llm_adet,
            "llm_kota_kalan": llm_kotasi_kaldi(ayar, durum),
        },
        "kartlar": kartlar,
        "hareketler": hareketler[:25],
        "makro": makro,
        "uyari": "Veriler KAP, Yahoo Finance ve TCMB EVDS kaynaklıdır. "
                 "Özetler bir dil modeli tarafından üretilmiştir ve hatalı olabilir. "
                 "Yatırım tavsiyesi değildir.",
    }

    cikti_dizin = KOK / ayar["cikti"]["dizin"]
    cikti_dizin.mkdir(parents=True, exist_ok=True)
    (cikti_dizin / "ozet.json").write_text(
        json.dumps(cikti, ensure_ascii=False, indent=1), encoding="utf-8")

    arsiv = cikti_dizin / "arsiv"
    arsiv.mkdir(exist_ok=True)
    (arsiv / f"{datetime.now(timezone.utc):%Y%m%d-%H%M}.json").write_text(
        json.dumps(cikti, ensure_ascii=False), encoding="utf-8")
    _arsiv_buda(arsiv, ayar["cikti"]["saklanan_gun"])

    if not kuru:
        durum_yaz(durum)
    log.info("bitti: %s", cikti["istatistik"])
    return cikti


def _arsiv_buda(dizin: Path, gun: int) -> None:
    sinir = (datetime.now(timezone.utc) - timedelta(days=gun)).strftime("%Y%m%d")
    for f in dizin.glob("*.json"):
        if f.stem.split("-")[0] < sinir:
            f.unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--kuru", action="store_true", help="ağa çıkmadan örnek veriyle test")
    p.add_argument("--dilim", type=int, default=None, help="taranacak dilimi zorla")
    a = p.parse_args()
    kosu(kuru=a.kuru, zorla_dilim=a.dilim)
