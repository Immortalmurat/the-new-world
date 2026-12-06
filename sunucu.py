"""Yerel web arayüzü sunucusu (yalnızca standart kütüphane).

AÇIKLAMA:
  * Yalnızca 127.0.0.1'e bağlanır. Host başlığı denetlenir (DNS-rebinding koruması); tüm POST istekleri
    her açılışta üretilen gizli jetonu (X-OZ-Token, sayfaya gömülür) ister (CSRF koruması).
  * Arayüzdeki tüm metinler istemcide `textContent` ile basılır (kaynaklardan gelen içerik güvenilmezdir).
  GET  /                    arayüz
  GET  /api/durum           konular, onaylar, sistem
  GET  /api/olaylar?son=ID  canlı akış (id'den yenilerini verir)
  GET  /api/konu/<id>       ayrıntı (alt başlık doluluğu, kod modülleri, yansımalar...)
  GET  /api/kod/<id>/<ad>   bilgi-kodu metni
  POST /api/konu | /api/konu/<id>/duraklat | /sil | /otomatik | /api/onay | /api/yedek | /api/ajan/duraklat
"""
import http.server
import json
import re
import secrets
import socketserver
import threading
import webbrowser

from pathlib import Path

from . import ayar, gelistir, gunluk, onarim, yedek

_srv = {"httpd": None, "port": None, "ajan": None, "token": secrets.token_urlsafe(18)}


class _Sunucu(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Isleyici(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OzAjan"

    def log_message(self, *a):
        pass

    # ---- yardımcılar ----
    def _gonder(self, kod, govde, tur="application/json; charset=utf-8"):
        if not isinstance(govde, (bytes, bytearray)):
            govde = json.dumps(govde, ensure_ascii=False).encode("utf-8")
        self.send_response(kod)
        self.send_header("Content-Type", tur)
        self.send_header("Content-Length", str(len(govde)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if kod >= 400:   # okunmamış gövde kalmış olabilir: bağlantıyı kapat (bozuk istek zinciri olmasın)
            self.send_header("Connection", "close")
            self.close_connection = True
        if tur.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(govde)

    def _host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        p = _srv["port"]
        return h in (f"127.0.0.1:{p}", f"localhost:{p}")

    def _govde(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > (2_300_000 if self._yol() == "/api/gelistir" else 65536):
            raise ValueError("istek çok büyük")
        ham = self.rfile.read(n) if n else b"{}"
        d = json.loads(ham.decode("utf-8") or "{}")
        if not isinstance(d, dict):
            raise ValueError("JSON nesnesi bekleniyordu")
        return d

    def _yol(self):
        return self.path.split("?")[0].rstrip("/") or "/"

    # ---- GET ----
    def do_GET(self):
        try:
            if not self._host_ok():
                return self._gonder(403, {"hata": "geçersiz host"})
            yol, ajan = self._yol(), _srv["ajan"]
            if yol == "/":
                h = (ayar.ARAYUZ / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", _srv["token"])
                return self._gonder(200, h.encode("utf-8"), "text/html; charset=utf-8")
            if yol == "/api/durum":
                return self._gonder(200, ajan.durum())
            if yol == "/api/olaylar":
                m = re.search(r"son=(\d+)", self.path)
                return self._gonder(200, {"olaylar": gunluk.olaylar(int(m.group(1)) if m else 0)})
            m = re.fullmatch(r"/api/konu/(\d+)", yol)
            if m:
                d = ajan.konu_detay(int(m.group(1)))
                return self._gonder(200 if d else 404, d or {"hata": "konu yok"})
            m = re.fullmatch(r"/api/gelistir/(\d+)/(gorsel|dosya)", yol)
            if m:
                pid, ne = int(m.group(1)), m.group(2)
                dosya = gelistir._proje_yolu(pid) / ("gorsel.png" if ne == "gorsel" else "en_iyi.html")
                if not dosya.exists():
                    return self._gonder(404, {"hata": "dosya yok"})
                return self._gonder(200, dosya.read_bytes(), "image/png" if ne == "gorsel" else "text/html; charset=utf-8")
            m = re.fullmatch(r"/api/kod/(\d+)/(\w+)", yol)
            if m:
                kod, surum = ajan.depo.kod_al(int(m.group(1)), m.group(2))
                if kod is None:
                    return self._gonder(404, {"hata": "kod yok"})
                return self._gonder(200, kod.encode("utf-8"), "text/plain; charset=utf-8")
            return self._gonder(404, {"hata": "bulunamadı"})
        except Exception as e:  # noqa: BLE001
            gunluk.yaz("hata", "sunucu", f"GET {self.path[:60]}: {type(e).__name__}: {e}")
            try:
                self._gonder(500, {"hata": "sunucu hatası"})
            except OSError:
                pass

    # ---- POST ----
    def do_POST(self):
        try:
            if not self._host_ok():
                return self._gonder(403, {"hata": "geçersiz host"})
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{_srv['port']}", f"http://localhost:{_srv['port']}"):
                return self._gonder(403, {"hata": "geçersiz kaynak"})
            if not secrets.compare_digest(self.headers.get("X-OZ-Token") or "", _srv["token"]):
                return self._gonder(403, {"hata": "jeton geçersiz"})
            yol, ajan, d = self._yol(), _srv["ajan"], None
            try:
                d = self._govde()
            except (ValueError, UnicodeDecodeError) as e:
                return self._gonder(400, {"hata": f"geçersiz istek: {e}"})
            depo = ajan.depo
            if yol == "/api/konu":
                ad = str(d.get("ad", "")).strip()
                if not ad or len(ad) > 200:
                    return self._gonder(400, {"hata": "konu adı 1-200 karakter olmalı"})
                if len(depo.konular()) >= 50:
                    return self._gonder(400, {"hata": "en fazla 50 konu"})
                kid, yeni = depo.konu_ekle(ad, str(d.get("aciklama", ""))[:2000])
                if yeni:
                    gunluk.yaz("sistem", "arayuz", f"Yeni konu eklendi: {ad[:80]}", konu=kid)
                return self._gonder(200, {"id": kid, "yeni": yeni})
            m = re.fullmatch(r"/api/konu/(\d+)/(duraklat|sil|otomatik)", yol)
            if m:
                kid, islem = int(m.group(1)), m.group(2)
                k = depo.konu(kid)
                if not k:
                    return self._gonder(404, {"hata": "konu yok"})
                if islem == "duraklat":
                    yeni = "aktif" if k["durum"] in ("duraklatildi",) else "duraklatildi"
                    if k["durum"] in ("izin_bekliyor", "yeterli") and yeni == "duraklatildi":
                        yeni = "duraklatildi"
                    depo.konu_guncelle(kid, durum=yeni)
                elif islem == "sil":
                    depo.konu_sil(kid)
                    gunluk.yaz("sistem", "arayuz", f"Konu silindi: {k['ad'][:80]}")
                else:
                    depo.konu_guncelle(kid, otomatik_asim=1 if d.get("deger") else 0)
                return self._gonder(200, {"tamam": True})
            if yol == "/api/gelistir":
                html, ad, kaynak_yol = d.get("icerik"), str(d.get("ad") or ""), None
                yol_dosya = str(d.get("yol") or "").strip().strip('"')
                if yol_dosya:
                    pth, yerr = gelistir.yol_coz(yol_dosya)
                    if pth is None:
                        return self._gonder(400, {"hata": yerr})
                    if pth.stat().st_size > gelistir.AZAMI_BOYUT:
                        return self._gonder(400, {"hata": "dosya 1,5 MB sınırını aşıyor"})
                    html, ad, kaynak_yol = pth.read_text(encoding="utf-8", errors="replace"), ad or pth.name, str(pth.resolve())
                konu_id = None
                konu_ad = str(d.get("konu") or "").strip()[:200]
                if konu_ad:
                    konu_id, _ = depo.konu_ekle(konu_ad, "Otonom Geliştirme projesi için araştırma konusu")
                p, hata = gelistir.olustur(ad, html, str(d.get("hedef") or ""), konu_id, kaynak_yol)
                if hata:
                    return self._gonder(400, {"hata": hata})
                return self._gonder(200, {"id": p["id"]})
            m = re.fullmatch(r"/api/gelistir/(\d+)/(duraklat|devam|sil|uygula)", yol)
            if m:
                pid, islem = int(m.group(1)), m.group(2)
                p = gelistir._yukle(pid)
                if not p:
                    return self._gonder(404, {"hata": "proje yok"})
                if islem == "sil":
                    gelistir.sil(pid)
                elif islem == "uygula":
                    ok, mesaj = gelistir.uygula(pid)
                    return self._gonder(200 if ok else 400, {"tamam": ok, "mesaj": mesaj})
                elif islem == "duraklat":
                    gelistir.guncelle(pid, durum="duraklatildi")
                else:
                    gelistir.guncelle(pid, durum="aktif" if p["puan"] is not None else "olculuyor", ardisik_basarisiz=0, son_islem=None)
                return self._gonder(200, {"tamam": True})
            if yol == "/api/onay":
                try:
                    oid = int(d.get("id"))
                except (TypeError, ValueError):
                    return self._gonder(400, {"hata": "geçersiz id"})
                o = depo.onay_karar(oid, bool(d.get("karar")))
                if o:
                    gunluk.yaz("sistem", "arayuz", f"İzin {'verildi' if d.get('karar') else 'reddedildi'}: {o['mesaj'][:80]}")
                return self._gonder(200, {"tamam": True})
            if yol == "/api/yedek":
                onarim.onleyici(depo, zorla=True)
                return self._gonder(200, {"tamam": True, "durum": yedek.durum()})
            if yol == "/api/ajan/duraklat":
                ajan.duraklat = not ajan.duraklat
                gunluk.yaz("sistem", "arayuz", "Ajan duraklatıldı" if ajan.duraklat else "Ajan devam ediyor")
                return self._gonder(200, {"duraklat": ajan.duraklat})
            return self._gonder(404, {"hata": "bulunamadı"})
        except Exception as e:  # noqa: BLE001
            gunluk.yaz("hata", "sunucu", f"POST {self.path[:60]}: {type(e).__name__}: {e}")
            try:
                self._gonder(500, {"hata": "sunucu hatası"})
            except OSError:
                pass


def baslat(ajan, port, tarayici=True, adres="127.0.0.1"):
    _srv["ajan"] = ajan
    httpd = None
    for p in range(port, port + 25):
        try:
            _srv["port"] = p
            httpd = _Sunucu((adres, p), Isleyici)
            break
        except OSError:
            continue
    if httpd is None:
        raise OSError(f"{port}-{port + 24} arası boş port bulunamadı")
    _srv["httpd"] = httpd
    threading.Thread(target=httpd.serve_forever, daemon=True, name="sunucu").start()
    url = f"http://127.0.0.1:{_srv['port']}/"
    try:
        (ayar.VERI / "port.txt").write_text(str(_srv["port"]), encoding="utf-8")
    except OSError:
        pass
    gunluk.yaz("sistem", "arayuz", f"Arayüz hazır: {url}")
    print(f"\n  >>> Arayüz: {url}\n", flush=True)
    if tarayici:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    return url


def port():
    return _srv["port"]


def jeton():
    return _srv["token"]


def durdur():
    h = _srv.get("httpd")
    if h:
        try:
            h.shutdown()
            h.server_close()
        except Exception:  # noqa: BLE001
            pass
        _srv["httpd"] = None
