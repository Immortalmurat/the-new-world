"""Ağ katmanı: yeniden deneme, geri çekilme, ana makine (host) devre kesici.

AÇIKLAMA:
  * getir(url) bayt döndürür. 429/5xx/zaman aşımında üstel geri çekilmeyle yeniden dener;
    kalıcı 4xx hatalarında hemen vazgeçer.
  * Bir host art arda hata verirse devre kesici açılır (AgAtla): ajan o host'u bir süre
    ATLAR ve başka kaynağa/sorguya yönelir ("takılırsa atla / başka yol bul" ilkesi).
  * OZ_SAHTE=1 iken gerçek ağa çıkılmaz; sahte.py cevap üretir (demo ve testler).
"""
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import ayar, gunluk


class AgHata(Exception):
    pass


class AgAtla(AgHata):
    """Host geçici olarak devre dışı; bu kaynağı atla."""


_kilit = threading.Lock()
_yerel = threading.local()   # hizli: arama/okuma iş parçacıklarında az deneme + kısa bekleme
_host = {}   # host -> {"hata": int, "acilis": ts, "tur": int}
UA = "OzGelisimAjani/1.0 (arastirma ajani; yerel kullanim)"


_stat = {}   # host -> {"son": [(ok, sn)], "istek": int, "hata": int, "son_hata": str, "son_ts": float, "sira": int}
_stat_yaz = {"ts": 0.0}
PENCERE = 12


def _stat_yolu():
    return ayar.VERI / "kaynak_saglik.json"


def _stat_yukle():
    """Önceki çalışmadan kalan sağlık bilgisi (yeniden başlatmada yavaş siteyi yeniden öğrenmek zorunda kalmasın)."""
    try:
        d = json.loads(_stat_yolu().read_text(encoding="utf-8"))
        for k, v in d.items():
            _stat[k] = {"son": [tuple(x) for x in v.get("son", [])][-PENCERE:], "istek": int(v.get("istek", 0)),
                        "hata": int(v.get("hata", 0)), "son_hata": str(v.get("son_hata", ""))[:200],
                        "son_ts": float(v.get("son_ts", 0)), "sira": 0}
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _stat_kaydet(zorla=False):
    if not zorla and time.time() - _stat_yaz["ts"] < 20:
        return
    _stat_yaz["ts"] = time.time()
    try:
        with _kilit:
            d = {k: {kk: vv for kk, vv in v.items() if kk != "sira"} for k, v in _stat.items()}
        gecici = _stat_yolu().with_suffix(".tmp")
        gecici.write_text(json.dumps(d), encoding="utf-8")
        gecici.replace(_stat_yolu())
    except OSError:
        pass


def kayit(host, ok, sn, hata=""):
    """Bir isteğin sonucunu kaydeder (süre sn, hata metni)."""
    with _kilit:
        st = _stat.setdefault(host, {"son": [], "istek": 0, "hata": 0, "son_hata": "", "son_ts": 0.0, "sira": 0})
        st["istek"] += 1
        st["son"] = (st["son"] + [(1 if ok else 0, round(float(sn), 2))])[-PENCERE:]
        st["son_ts"] = time.time()
        if not ok:
            st["hata"] += 1
            st["son_hata"] = str(hata)[:200]
    _stat_kaydet()


def _durum_hesapla(st, atlama_kalan=0):
    son = st["son"]
    if atlama_kalan > 0:
        return "atlaniyor"
    if len(son) < 3:
        return "yeni"
    basari = [sn for ok, sn in son if ok]
    hata_orani = 1 - len(basari) / len(son)
    if hata_orani >= 0.7 or all(not ok for ok, _ in son[-3:]):
        return "engelli"
    if hata_orani >= 0.4:
        return "kararsiz"
    ort = sorted(basari)[len(basari) // 2] if basari else 0
    return "yavas" if ort >= YAVAS_SN else "saglikli"


YAVAS_SN = 8.0


def saglik():
    """Arayüz için: host başına durum (saglikli|yavas|kararsiz|engelli|atlaniyor|yeni), medyan süre, başarı oranı, son hata."""
    simdi, out = time.time(), []
    with _kilit:
        hostlar = {k: (dict(v, son=list(v["son"])), max(0, round(_host.get(k, {}).get("acilis", 0) - simdi)))
                   for k, v in _stat.items()}
    for k, (st, kalan) in hostlar.items():
        son = st["son"]
        basari = [sn for ok, sn in son if ok]
        out.append({"host": k, "durum": _durum_hesapla(st, kalan), "ort_sn": round(sorted(basari)[len(basari) // 2], 1) if basari else None,
                    "basari": round(100 * len(basari) / len(son)) if son else None, "istek": st["istek"],
                    "son_hata": st["son_hata"], "atlama_sn": kalan})
    sira = {"engelli": 0, "atlaniyor": 0, "kararsiz": 1, "yavas": 2, "yeni": 3, "saglikli": 4}
    return sorted(out, key=lambda x: (sira.get(x["durum"], 5), x["host"]))


def sirasi_mi(host, yoklama=4):
    """Geri plana alınmış (yavaş/engelli/kararsız) host'a her `yoklama`. denemede bir bakılır; sağlıklı host'a hep.
    Böylece yavaş site araştırmayı geciktirmez ama düzelince yeniden devreye girer."""
    with _kilit:
        st = _stat.get(host)
        if not st:
            return True
        atlama = max(0, _host.get(host, {}).get("acilis", 0) - time.time())
        d = _durum_hesapla(st, atlama)
        if d in ("saglikli", "yeni"):
            st["sira"] = 0
            return True
        if d == "atlaniyor":
            return False
        st["sira"] += 1
        if st["sira"] >= yoklama:
            st["sira"] = 0
            return True
        return False


def _host_adi(url):
    return urllib.parse.urlparse(url).netloc.lower()


def host_acik_mi(url):
    with _kilit:
        h = _host.get(_host_adi(url))
        return not (h and h["acilis"] > time.time())


def host_durumlari():
    with _kilit:
        simdi = time.time()
        return {k: round(v["acilis"] - simdi) for k, v in _host.items() if v["acilis"] > simdi}


def host_sifirla():
    with _kilit:
        _host.clear()
        _stat.clear()


def _basarisiz(host):
    with _kilit:
        h = _host.setdefault(host, {"hata": 0, "acilis": 0, "tur": 0})
        h["hata"] += 1
        if h["hata"] >= 3:
            h["tur"] += 1
            h["acilis"] = time.time() + min(7200, 300 * (2 ** (h["tur"] - 1)))
            h["hata"] = 0
            gunluk.yaz("uyari", "ag", f"{host} art arda hata verdi; {round((h['acilis'] - time.time()) / 60)} dk atlanacak")


def _basarili(host):
    with _kilit:
        if host in _host:
            _host[host].update(hata=0, tur=0, acilis=0)


def getir(url, *, baslik=None, zaman_asimi=25, deneme=3, maks_bayt=2_000_000, veri=None, yontem=None):
    host = _host_adi(url)
    if not host_acik_mi(url):
        raise AgAtla(f"{host} geçici olarak atlanıyor")
    if ayar.SAHTE:
        from . import sahte
        t0 = time.time()
        try:
            r = sahte.http(url)
            kayit(host, True, time.time() - t0)
            return r
        except AgHata as e:
            if str(e).startswith("sahte 404"):   # gerçek ağdaki 404 gibi: site arızalı sayılmaz
                kayit(host, True, time.time() - t0)
                raise
            kayit(host, False, time.time() - t0, e)
            _basarisiz(host)
            raise
    basliklar = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    basliklar.update(baslik or {})
    son_hata = None
    t0 = time.time()
    hizli = getattr(_yerel, "hizli", False)
    if hizli:
        deneme, zaman_asimi = min(deneme, 2), min(zaman_asimi, 15)
    tavan = 6 if hizli else 60
    for i in range(max(1, deneme)):
        try:
            istek = urllib.request.Request(url, data=veri, headers=basliklar, method=yontem)
            with urllib.request.urlopen(istek, timeout=zaman_asimi) as r:
                govde = r.read(maks_bayt + 1)
            if len(govde) > maks_bayt:
                govde = govde[:maks_bayt]
            _basarili(host)
            kayit(host, True, time.time() - t0)
            return govde
        except urllib.error.HTTPError as e:
            son_hata = e
            if e.code in (429, 500, 502, 503, 504, 408, 425):
                bekle = min(tavan, int(e.headers.get("Retry-After", 0) or 0) or (2 ** i) * 2)
            else:
                break   # 401/403/404 vb.: tekrar denemek boşuna
            if i < deneme - 1:
                time.sleep(bekle + random.random())
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            son_hata = e
            if i < deneme - 1:
                time.sleep((2 ** i) * 1.5 + random.random())
    if isinstance(son_hata, urllib.error.HTTPError) and son_hata.code in (400, 404, 410):
        kayit(host, True, time.time() - t0)   # site yanıt verdi; yalnızca bu kaynak yok (ör. README'si olmayan depo) → site arızalı sayılmaz
    else:
        _basarisiz(host)
        kayit(host, False, time.time() - t0, son_hata)
    raise AgHata(f"{url[:120]} alınamadı: {son_hata}")


def metin(url, **kw):
    b = getir(url, **kw)
    for kodlama in ("utf-8", "latin-1"):
        try:
            return b.decode(kodlama)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def json_getir(url, **kw):
    try:
        return json.loads(metin(url, **kw))
    except ValueError as e:
        _basarisiz(_host_adi(url))
        raise AgHata(f"JSON çözülemedi: {url[:100]}") from e


_stat_yukle()
