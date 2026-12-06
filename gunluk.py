"""Günlük (log) sistemi + hata imzası.

AÇIKLAMA:
  * `yaz(seviye, kaynak, mesaj, **ek)` hem `veri/gunluk.jsonl` dosyasına hem bellekteki halkaya yazar.
    Günlük yazma ASLA istisna fırlatmaz (günlük yüzünden ajan çökmemeli).
  * `imza(exc)` aynı türden hataları aynı anahtarda toplar (hata türü + en iç çerçeve + rakamsız mesaj).
    Öz-onarım sistemi (onarim.py) çözümleri bu imzaya bağlı öğrenir.
  * Olay kimlikleri zamana dayalıdır; yeniden başlatmada geriye gitmez, arayüz olay kaçırmaz.
"""
import collections
import json
import os
import re
import threading
import time
import traceback

from . import ayar

_kilit = threading.Lock()
_halka = collections.deque(maxlen=800)
_son_id = 0
_SINIR = 4 * 1024 * 1024


def yaz(seviye, kaynak, mesaj, **ek):
    """seviye: bilgi | ogrenme | uyari | hata | onarim | sistem"""
    global _son_id
    try:
        with _kilit:
            _son_id = max(_son_id + 1, time.time_ns() // 1000)
            olay = {"id": _son_id, "ts": round(time.time(), 3), "seviye": seviye,
                    "kaynak": kaynak, "mesaj": str(mesaj)[:600]}
            if ek:
                olay["ek"] = {k: (v if isinstance(v, (int, float, bool, type(None))) else str(v)[:300])
                              for k, v in ek.items()}
            _halka.append(olay)
            try:
                ayar.VERI.mkdir(parents=True, exist_ok=True)
                yol = ayar.GUNLUK_YOLU
                if yol.exists() and yol.stat().st_size > _SINIR:
                    os.replace(yol, yol.with_suffix(".1.jsonl"))
                with open(yol, "a", encoding="utf-8") as f:
                    f.write(json.dumps(olay, ensure_ascii=False) + "\n")
            except OSError:
                pass
        return olay["id"]
    except Exception:  # noqa: BLE001 - günlük asla çökertmemeli
        return 0


def olaylar(son_id=0, sinir=300):
    with _kilit:
        return [e for e in _halka if e["id"] > son_id][-sinir:]


def son_hatalar(n=20):
    with _kilit:
        return [e for e in _halka if e["seviye"] == "hata"][-n:]


def imza(exc):
    """Hata imzası: 'TurAdi@dosya:fonksiyon#normalize_mesaj' (satır numarası yok, rakamlar silinir)."""
    tur = type(exc).__name__
    yer = "?"
    try:
        tb = traceback.extract_tb(exc.__traceback__)
        if tb:
            son = tb[-1]
            yer = f"{os.path.basename(son.filename)}:{son.name}"
    except Exception:  # noqa: BLE001
        pass
    mesaj = re.sub(r"\d+", "N", str(exc))[:80]
    mesaj = re.sub(r"https?://\S+", "URL", mesaj)
    return f"{tur}@{yer}#{mesaj}"


def iz(exc, sinir=1800):
    try:
        return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-sinir:]
    except Exception:  # noqa: BLE001
        return repr(exc)
