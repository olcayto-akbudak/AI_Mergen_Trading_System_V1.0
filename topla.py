"""
Veri toplama katmanı.

Tek kural: buradan çıkan her sayı ve her metin bir kaynağa bağlıdır.
LLM bu modülü hiç görmez; yalnızca buradan çıkan çıktıyı özetler.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

import pandas as pd

log = logging.getLogger("topla")


@dataclass
class Bildirim:
    """Tek bir KAP bildirimi."""
    sembol: str
    bildirim_id: str
    tarih: str
    baslik: str
    url: str
    icerik: str = ""          # tam metin, yalnızca filtreyi geçerse doldurulur
    puan: int = 0
    gerekce: list[str] = field(default_factory=list)

    def sozluk(self) -> dict:
        return asdict(self)


@dataclass
class FiyatDurumu:
    sembol: str
    kapanis: float | None = None
    degisim_yuzde: float | None = None
    hacim: float | None = None
    hacim_kat: float | None = None
    hata: str | None = None


# ---------------------------------------------------------------------------
# KAP
# ---------------------------------------------------------------------------

def bildirimleri_getir(semboller: list[str], limit: int = 15,
                       gecikme_sn: float = 0.7) -> list[Bildirim]:
    """
    Verilen semboller için KAP bildirimlerini çeker.

    borsapy KAP'ı resmi bir API'den değil, sayfa kaynağındaki gömülü veriyi
    regex ile ayrıştırarak okur. Bu yüzden:
      - sembol başına bir HTTP isteği gerekir (toplu uç nokta yok)
      - KAP sayfa yapısını değiştirirse sessizce boş döner
    Her iki durum da loglanır, koşu düşmez.
    """
    import borsapy as bp

    cikti: list[Bildirim] = []
    for i, sembol in enumerate(semboller):
        try:
            df = bp.Ticker(sembol).news
            if not isinstance(df, pd.DataFrame) or df.empty:
                log.info("%s: bildirim yok veya ayrıştırılamadı", sembol)
                continue
            for _, satir in df.head(limit).iterrows():
                url = str(satir.get("URL", ""))
                bid = url.rstrip("/").split("/")[-1] if url else ""
                if not bid:
                    continue
                cikti.append(Bildirim(
                    sembol=sembol,
                    bildirim_id=bid,
                    tarih=str(satir.get("Date", "")),
                    baslik=str(satir.get("Title", "")).strip(),
                    url=url,
                ))
        except Exception as exc:
            log.warning("%s bildirimleri alınamadı: %s", sembol, exc)
        if i < len(semboller) - 1:
            time.sleep(gecikme_sn)   # KAP'a saygılı ol
    return cikti


def bildirim_metni(sembol: str, bildirim_id: str) -> str:
    """Bildirimin tam metni. HTML etiketleri temizlenir."""
    import re
    import borsapy as bp
    try:
        ham = bp.Ticker(sembol).get_news_content(bildirim_id)
    except Exception as exc:
        log.warning("%s/%s içeriği alınamadı: %s", sembol, bildirim_id, exc)
        return ""
    if not ham:
        return ""
    metin = re.sub(r"<script.*?</script>|<style.*?</style>", " ", ham,
                   flags=re.S | re.I)
    metin = re.sub(r"<[^>]+>", " ", metin)
    metin = re.sub(r"&nbsp;?", " ", metin)
    metin = re.sub(r"\s+", " ", metin).strip()
    return metin[:8000]


# ---------------------------------------------------------------------------
# Fiyat
# ---------------------------------------------------------------------------

def fiyat_durumu(semboller: list[str]) -> dict[str, FiyatDurumu]:
    """Son kapanış, günlük değişim ve hacmin 20 günlük ortalamaya oranı."""
    import borsapy as bp

    sonuc: dict[str, FiyatDurumu] = {}
    for sembol in semboller:
        try:
            gecmis = bp.Ticker(sembol).history(period="3mo", interval="1d")
            if gecmis is None or len(gecmis) < 21:
                sonuc[sembol] = FiyatDurumu(sembol, hata="yetersiz geçmiş")
                continue
            kapanis = gecmis["Close"]
            hacim = gecmis["Volume"]
            son, onceki = float(kapanis.iloc[-1]), float(kapanis.iloc[-2])
            ort_hacim = float(hacim.iloc[-21:-1].mean()) or 1.0
            sonuc[sembol] = FiyatDurumu(
                sembol=sembol,
                kapanis=round(son, 2),
                degisim_yuzde=round((son - onceki) / onceki * 100, 2),
                hacim=float(hacim.iloc[-1]),
                hacim_kat=round(float(hacim.iloc[-1]) / ort_hacim, 2),
            )
        except Exception as exc:
            sonuc[sembol] = FiyatDurumu(sembol, hata=str(exc)[:120])
    return sonuc


# ---------------------------------------------------------------------------
# Evren ve makro
# ---------------------------------------------------------------------------

def tum_bist_sembolleri() -> list[str]:
    """KAP'ın resmi BIST şirket listesi."""
    import borsapy as bp
    try:
        df = bp.companies()
        for sutun in ("Symbol", "symbol", "Kod", "Ticker"):
            if sutun in df.columns:
                return sorted({str(x).strip().upper() for x in df[sutun] if str(x).strip()})
        return sorted({str(x).strip().upper() for x in df.iloc[:, 0]})
    except Exception as exc:
        log.error("BIST şirket listesi alınamadı: %s", exc)
        return []


def makro_seriler(seriler: dict[str, str], evds_anahtar: str | None) -> dict:
    """TCMB EVDS'ten son değer ve önceki değere göre değişim."""
    if not evds_anahtar:
        return {"hata": "EVDS_API_KEY tanımlı değil"}
    import borsapy as bp
    bp.set_evds_key(evds_anahtar)
    cikti = {}
    for ad, kod in seriler.items():
        try:
            df = bp.evds_series(kod, period="3mo")
            if df is None or len(df) < 2:
                cikti[ad] = {"hata": "veri yok"}
                continue
            deger = df.iloc[:, -1].dropna()
            son, onceki = float(deger.iloc[-1]), float(deger.iloc[-2])
            cikti[ad] = {
                "deger": round(son, 4),
                "degisim": round(son - onceki, 4),
                "kod": kod,
                "kaynak": "TCMB EVDS",
            }
        except Exception as exc:
            cikti[ad] = {"hata": str(exc)[:120]}
    return cikti


def simdi() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
