"""Verim öğrenmesi — LLM'siz, ölçerek öğrenen strateji katmanı.

Ajan her kaynağın ve her sorgu türünün gerçekte ne kadar YENİ bilgi getirdiğini ölçer:
  değer(öğe) = yeni kart sayısı x kalite   (alakasız/elenen öğe = 0, tekrar = 0; üst sınır 3)
Değerin üstel hareketli ortalaması (EMA) kaynak ve sorgu türü başına tutulur (genel + konu başına).
Kararlar (hepsi LLM'siz, açıklanabilir):
  - kaynak: yeterli örnek birikince en iyiye göre çok düşük verimliyse 'geri planda' (her 4. aramada yoklanır, düzelirse döner);
    çok verimliyse 'öne çıkan' (sorgu başına daha çok sonuç ister).
  - sorgu türü: UCB1 ile sıralanır (sömür + keşfet): verimli türler önce denenir, az denenenler de şans bulur.
Durum SQLite `meta` tablosunda saklanır (yedeklerle birlikte gider). Hata verirse ajanı asla çökertmez (çağıranlar sarar).
"""
import json
import math
import threading
import time

from . import gunluk

ANAHTAR = "verim_v1"
N_MIN = 10          # karar için gereken örnek (öğe) sayısı
ALFA = 0.15         # EMA hızı
DEGER_TAVAN = 3.0
GERI_ORAN = 0.25    # en iyinin %25'inin altı ve mutlak < GERI_MUTLAK -> geri plan
GERI_MUTLAK = 0.30
ONE_ORAN = 0.75     # en iyinin %75'i ve üstü ve mutlak >= ONE_MUTLAK -> öne çıkan
ONE_MUTLAK = 0.60
EN_AZ_ACIK = 2      # her aramada en az bu kadar kaynak geri plana alınmaz

_kilit = threading.RLock()
_son_durum = {}     # (grup, ad) -> son bildirilen durum (değişimde günlüğe yazmak için)
_yoklama = {}       # kaynak -> geri plandayken sayaç


def _yukle(depo):
    try:
        d = json.loads(depo.meta_al(ANAHTAR, "{}") or "{}")
    except (ValueError, TypeError):
        d = {}
    d.setdefault("kaynak", {})
    d.setdefault("tur", {})
    d.setdefault("konu", {})
    return d


def _kaydet(depo, d):
    depo.meta_koy(ANAHTAR, json.dumps(d, ensure_ascii=False, separators=(",", ":")))


def _kayit(grup, ad):
    return grup.setdefault(ad, {"n": 0, "ema": 0.0, "yeni": 0, "elenen": 0, "arama": 0, "bos": 0, "ts": 0})


def _ema_ekle(r, deger):
    r["ema"] = deger if r["n"] == 0 else (1 - ALFA) * r["ema"] + ALFA * deger
    r["n"] += 1
    r["ts"] = round(time.time())


def kaydet_arama(depo, kid, sonuclar, tur="diger"):
    """sonuclar: {kaynak: yeni_url_sayisi}. Hiç yeni URL getirmeyen arama 'boş' sayılır."""
    with _kilit:
        d = _yukle(depo)
        kd = d["konu"].setdefault(str(kid), {"kaynak": {}, "tur": {}})
        for kaynak, yeni_url in sonuclar.items():
            for grup in (d["kaynak"], kd["kaynak"]):
                r = _kayit(grup, kaynak)
                r["arama"] += 1
                r["bos"] += 1 if yeni_url == 0 else 0
        for grup in (d["tur"], kd["tur"]):
            r = _kayit(grup, tur)
            r["arama"] += 1
            r["bos"] += 1 if sum(sonuclar.values()) == 0 else 0
        _kaydet(depo, d)


def kaydet_ogeler(depo, kid, ogeler):
    """ogeler: [{"kaynak","tur","deger","elendi"}] — ogren_toplu çıktısı. Öğrenilen her öğe bir örnektir."""
    if not ogeler:
        return
    with _kilit:
        d = _yukle(depo)
        kd = d["konu"].setdefault(str(kid), {"kaynak": {}, "tur": {}})
        for o in ogeler:
            deger = max(0.0, min(DEGER_TAVAN, float(o.get("deger", 0))))
            for alan, ad in (("kaynak", o.get("kaynak") or "?"), ("tur", o.get("tur") or "diger")):
                for grup in (d[alan], kd[alan]):
                    r = _kayit(grup, ad)
                    _ema_ekle(r, deger)
                    if o.get("elendi"):
                        r["elenen"] += 1
                    if deger > 0:
                        r["yeni"] += 1
        # çok eski konu kayıtlarını şişirmesin
        if len(d["konu"]) > 60:
            for k in sorted(d["konu"], key=lambda x: int(x))[:-60]:
                d["konu"].pop(k, None)
        _kaydet(depo, d)
        _degisimleri_bildir(d, kid)


def _secili(d, alan, ad, kid):
    """Konu yeterince örnek biriktirdiyse konunun, yoksa genel kaydı (yoksa iyimser önsel)."""
    kd = d["konu"].get(str(kid), {}).get(alan, {}) if kid is not None else {}
    r = kd.get(ad)
    if r and r["n"] >= N_MIN:
        return r, "konu"
    g = d[alan].get(ad)
    if g and g["n"] > 0:
        return g, "genel"
    return {"n": 0, "ema": 1.0, "arama": 0, "bos": 0, "yeni": 0, "elenen": 0}, "onsel"


def _durum_ve_en_iyi(d, alan, ad, kid):
    r, _ = _secili(d, alan, ad, kid)
    if r["n"] < N_MIN:
        return "ogreniyor", r
    tablo = d["konu"].get(str(kid), {}).get(alan, {}) if kid is not None else {}
    olgun = [x["ema"] for x in list(tablo.values()) + list(d[alan].values()) if x["n"] >= N_MIN]
    en_iyi = max(olgun) if olgun else r["ema"]
    if r["ema"] < GERI_ORAN * en_iyi and r["ema"] < GERI_MUTLAK:
        return "geri_plan", r
    if r["ema"] >= ONE_ORAN * en_iyi and r["ema"] >= ONE_MUTLAK and len(olgun) > 1:
        return "one_cikan", r
    return "normal", r


def _degisimleri_bildir(d, kid):
    for alan in ("kaynak", "tur"):
        for ad in list(d[alan]):
            durum, r = _durum_ve_en_iyi(d, alan, ad, kid)
            onceki = _son_durum.get((alan, ad))
            _son_durum[(alan, ad)] = durum
            if onceki is None or onceki == durum or durum == "ogreniyor":
                continue
            etiket = {"geri_plan": "düşük verimli → arka plana alındı (arada yoklanacak)", "one_cikan": "verimli → öne çıkarıldı",
                      "normal": "normal verime döndü"}[durum]
            gunluk.yaz("bilgi", "strateji", f"{'Kaynak' if alan == 'kaynak' else 'Sorgu türü'} '{ad}': {etiket} "
                       f"(ort. değer {r['ema']:.2f}, {int(r['n'])} örnek)", konu=kid)


def kaynak_durumu(depo, ad, kid=None):
    with _kilit:
        return _durum_ve_en_iyi(_yukle(depo), "kaynak", ad, kid)[0]


def kaynak_sirasi_mi(depo, ad, kid=None, yoklama=4):
    """Geri plandaki kaynağa her `yoklama`. aramada bir bakılır (düzelmişse geri döner); diğerlerine hep."""
    with _kilit:
        durum = _durum_ve_en_iyi(_yukle(depo), "kaynak", ad, kid)[0]
        if durum != "geri_plan":
            _yoklama[ad] = 0
            return True
        _yoklama[ad] = _yoklama.get(ad, 0) + 1
        if _yoklama[ad] >= yoklama:
            _yoklama[ad] = 0
            return True
        return False


def kaynak_sayisi(depo, ad, kid, taban):
    """Öne çıkan kaynaktan sorgu başına daha çok sonuç iste (üst sınır 20)."""
    return min(20, int(taban * 1.5)) if kaynak_durumu(depo, ad, kid) == "one_cikan" else taban


def tur_puani(depo, tur, kid=None):
    """UCB1: ortalama verim + keşif payı. Hiç denenmemiş tür iyimser puan alır (önce denenir)."""
    with _kilit:
        d = _yukle(depo)
    r, _ = _secili(d, "tur", tur, kid)
    toplam = sum(x["n"] for x in d["tur"].values()) + 2
    return r["ema"] + 0.5 * math.sqrt(2 * math.log(toplam) / (r["n"] + 1))


def sirala(depo, adaylar, kid=None):
    """Sorgu adaylarını türlerinin UCB puanına göre sıralar (kararlı: aynı puandakiler kendi sırasını korur)."""
    puan = {}
    for a in adaylar:
        t = a.get("tur", "diger")
        if t not in puan:
            puan[t] = tur_puani(depo, t, kid)
    return sorted(adaylar, key=lambda a: -puan[a.get("tur", "diger")])


def tablo(depo, kid=None):
    """Arayüz için: genel kaynak ve sorgu türü tabloları (verime göre sıralı)."""
    with _kilit:
        d = _yukle(depo)
    out = {}
    for alan in ("kaynak", "tur"):
        satirlar = []
        for ad, r in d[alan].items():
            durum, _ = _durum_ve_en_iyi(d, alan, ad, kid)
            satirlar.append({"ad": ad, "n": int(r["n"]), "ort": round(r["ema"], 2), "durum": durum, "arama": r["arama"],
                             "bos_oran": round(100 * r["bos"] / r["arama"]) if r["arama"] else 0,
                             "elenen_oran": round(100 * r["elenen"] / r["n"]) if r["n"] else 0})
        satirlar.sort(key=lambda x: (-x["ort"] if x["n"] >= N_MIN else 99, x["ad"]))
        out[alan] = satirlar
    return out


def icgoru(depo, kid=None, en_cok=4):
    """Düşünme/yansıtma eklentisine ve günlüğe: kısa, okunur çıkarımlar."""
    t = tablo(depo, kid)
    out = []
    for alan, etiket in (("kaynak", "kaynak"), ("tur", "sorgu türü")):
        olgun = [x for x in t[alan] if x["n"] >= N_MIN]
        if len(olgun) >= 2:
            iyi, kotu = olgun[0], olgun[-1]
            out.append(f"En verimli {etiket}: {iyi['ad']} ({iyi['ort']}); en düşük: {kotu['ad']} ({kotu['ort']}, %{kotu['elenen_oran']} elendi)")
    return out[:en_cok]
