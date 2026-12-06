"""Kalıcı bilgi deposu (SQLite, tek dosya, sıkıştırılmış gövdeler).

AÇIKLAMA (diğer yapay zekalar için):
  Tablolar
    konu     : araştırılan konular, rubrik (alt başlıklar), seviye, ilerleme, durum
    kart     : öğrenilmiş bilgi kartları (başlık + zlib sıkıştırılmış gövde + alt başlık etiketi + kalite)
    kaynak   : her konu için ziyaret edilmiş kaynaklar (aynı kaynağı iki kez işlemez)
    kod      : damıtılmış "bilgi-kodu" modülleri, sürümlü, zlib sıkıştırılmış
    sira     : iş kuyruğu = kontrol noktası. Çökme olursa 'yapiliyor' görevler 'bekliyor'a döner
               ve ajan KALDIĞI YERDEN devam eder.
    onay     : kullanıcıdan istenen izinler (ör. sınır aşımı)
    ders     : öz-onarımın öğrendiği (hata imzası, eylem) başarı/başarısızlık sayaçları
    dusunce  : yansıtma (metakognisyon) kayıtları
    meta     : küçük anahtar-değer
  Yinelenen kartlar "bottom-k" parmak iziyle (Jaccard tahmini) elenir -> hafıza küçük kalır.
"""
import hashlib
import json
import re
import sqlite3
import threading
import time
import zlib

from . import ayar


def sik(nesne):
    return zlib.compress(json.dumps(nesne, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)


def ac(veri):
    if veri is None:
        return None
    return json.loads(zlib.decompress(veri).decode("utf-8"))


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower())).strip()


def parmak_izi(metin, k=48):
    kelime = norm(metin).split()
    if len(kelime) < 3:
        kume = {zlib.crc32(w.encode("utf-8")) for w in kelime}
    else:
        kume = {zlib.crc32(" ".join(kelime[i:i + 3]).encode("utf-8")) for i in range(len(kelime) - 2)}
    return sorted(kume)[:k]


def benzerlik(a, b):
    if not a or not b:
        return 0.0
    k = min(len(a), len(b), 48)
    birlesik = sorted(set(a) | set(b))[:k]
    sa, sb = set(a), set(b)
    return sum(1 for h in birlesik if h in sa and h in sb) / max(1, len(birlesik))


def url_hash(url):
    return hashlib.sha1((url or "").strip().lower().encode("utf-8")).hexdigest()[:20]


_SEMA = """
CREATE TABLE IF NOT EXISTS konu(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ad TEXT NOT NULL, ad_norm TEXT NOT NULL UNIQUE,
  aciklama TEXT DEFAULT '', durum TEXT DEFAULT 'aktif', oncelik REAL DEFAULT 1.0,
  rubrik TEXT DEFAULT '', seviye INTEGER DEFAULT 1, ilerleme REAL DEFAULT 0,
  son_sinav REAL, sinav_ts REAL, otomatik_asim INTEGER DEFAULT 0, kaynak_tur TEXT DEFAULT 'kullanici',
  ts REAL);
CREATE TABLE IF NOT EXISTS kart(
  id INTEGER PRIMARY KEY AUTOINCREMENT, konu_id INTEGER NOT NULL, baslik TEXT, govde BLOB,
  aspect TEXT DEFAULT ',', url TEXT, tur TEXT, kalite REAL DEFAULT 0.5, iz TEXT,
  sikistirildi INTEGER DEFAULT 0, ts REAL);
CREATE INDEX IF NOT EXISTS kart_konu ON kart(konu_id);
CREATE TABLE IF NOT EXISTS kaynak(
  konu_id INTEGER, uh TEXT, url TEXT, baslik TEXT, tur TEXT, kalite REAL, ts REAL,
  PRIMARY KEY(konu_id, uh));
CREATE TABLE IF NOT EXISTS kod(
  id INTEGER PRIMARY KEY AUTOINCREMENT, konu_id INTEGER, ad TEXT, surum INTEGER, kod BLOB,
  aciklama TEXT, test TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS kod_konu ON kod(konu_id, ad);
CREATE TABLE IF NOT EXISTS sira(
  id INTEGER PRIMARY KEY AUTOINCREMENT, konu_id INTEGER, tur TEXT, veri TEXT DEFAULT '{}',
  oncelik INTEGER DEFAULT 0, durum TEXT DEFAULT 'bekliyor', deneme INTEGER DEFAULT 0,
  sonraki REAL DEFAULT 0, hata TEXT, ebeveyn INTEGER, ts REAL, bitis REAL, basla REAL);
CREATE INDEX IF NOT EXISTS sira_durum ON sira(durum, sonraki);
CREATE TABLE IF NOT EXISTS onay(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tur TEXT, konu_id INTEGER, mesaj TEXT, veri TEXT DEFAULT '{}',
  durum TEXT DEFAULT 'bekliyor', ts REAL, karar_ts REAL);
CREATE TABLE IF NOT EXISTS ders(
  imza TEXT, eylem TEXT, basari INTEGER DEFAULT 0, basarisiz INTEGER DEFAULT 0, ozet TEXT, ts REAL,
  PRIMARY KEY(imza, eylem));
CREATE TABLE IF NOT EXISTS dusunce(
  id INTEGER PRIMARY KEY AUTOINCREMENT, konu_id INTEGER, ts REAL, metin TEXT, veri TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class Depo:
    def __init__(self, yol=None):
        self.yol = str(yol or ayar.DB_YOLU)
        self._k = threading.RLock()
        ayar.klasorleri_hazirla()
        self._c = self._baglan()

    def _baglan(self):
        c = sqlite3.connect(self.yol, check_same_thread=False, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.executescript(_SEMA)
        c.commit()
        return c

    # ---- düşük seviye ----
    def _yaz(self, sql, args=()):
        with self._k:
            cur = self._c.execute(sql, args)
            self._c.commit()
            return cur.lastrowid

    def _oku(self, sql, args=()):
        with self._k:
            return [dict(r) for r in self._c.execute(sql, args).fetchall()]

    def _tek(self, sql, args=()):
        r = self._oku(sql, args)
        return r[0] if r else None

    def kapat(self):
        with self._k:
            try:
                self._c.commit()
                self._c.close()
            except sqlite3.Error:
                pass

    def yeniden_ac(self):
        with self._k:
            self.kapat()
            self._c = self._baglan()

    # ---- bütünlük / bakım ----
    def saglam_mi(self):
        try:
            with self._k:
                return self._c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        except sqlite3.Error:
            return False

    def yedekle_dosyaya(self, hedef):
        """Tutarlı anlık görüntü (SQLite online backup API)."""
        with self._k:
            self._c.commit()
            hedef_c = sqlite3.connect(str(hedef))
            try:
                self._c.backup(hedef_c)
            finally:
                hedef_c.close()

    def bakim(self, vacuum=False):
        with self._k:
            self._c.commit()
            self._c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if vacuum:
                self._c.execute("VACUUM")

    def boyut_bayt(self):
        t = 0
        for ek in ("", "-wal", "-shm"):
            try:
                t += __import__("os").path.getsize(self.yol + ek)
            except OSError:
                pass
        return t

    # ---- meta ----
    def meta_al(self, k, varsayilan=None):
        r = self._tek("SELECT v FROM meta WHERE k=?", (k,))
        return r["v"] if r else varsayilan

    def meta_koy(self, k, v):
        self._yaz("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    # ---- konu ----
    def konu_ekle(self, ad, aciklama="", oncelik=1.0, kaynak_tur="kullanici"):
        ad = (ad or "").strip()
        if not ad:
            raise ValueError("Konu adı boş olamaz")
        n = norm(ad)
        var = self._tek("SELECT id FROM konu WHERE ad_norm=?", (n,))
        if var:
            return var["id"], False
        kid = self._yaz("INSERT INTO konu(ad,ad_norm,aciklama,oncelik,kaynak_tur,ts) VALUES(?,?,?,?,?,?)",
                        (ad[:200], n, (aciklama or "")[:2000], float(oncelik), kaynak_tur, time.time()))
        return kid, True

    def konular(self):
        return self._oku("SELECT * FROM konu ORDER BY id")

    def konu(self, kid):
        return self._tek("SELECT * FROM konu WHERE id=?", (kid,))

    def konu_guncelle(self, kid, **alan):
        izinli = {"durum", "oncelik", "rubrik", "seviye", "ilerleme", "son_sinav", "sinav_ts",
                  "otomatik_asim", "aciklama"}
        kolon = [k for k in alan if k in izinli]
        if not kolon:
            return
        self._yaz(f"UPDATE konu SET {','.join(k + '=?' for k in kolon)} WHERE id=?",
                  [alan[k] for k in kolon] + [kid])

    def konu_sil(self, kid):
        with self._k:
            for t in ("kart", "kaynak", "kod", "sira", "dusunce"):
                self._c.execute(f"DELETE FROM {t} WHERE konu_id=?", (kid,))
            self._c.execute("DELETE FROM onay WHERE konu_id=?", (kid,))
            self._c.execute("DELETE FROM konu WHERE id=?", (kid,))
            self._c.commit()

    # ---- kart ----
    def kart_ekle(self, konu_id, baslik, ozet, aspect, url, tur, kalite, esik=0.7):
        """(kart_id, yeni_mi). Çok benzer kart varsa eklemez; kalitesi daha yüksekse günceller."""
        iz = parmak_izi(f"{baslik} {ozet}")
        with self._k:
            for r in self._c.execute("SELECT id,iz,kalite,aspect FROM kart WHERE konu_id=?", (konu_id,)).fetchall():
                if benzerlik(iz, json.loads(r["iz"] or "[]")) >= esik:
                    if kalite > (r["kalite"] or 0):
                        ek = set(filter(None, (r["aspect"] or "").split(",")))
                        ek |= set(aspect or [])
                        self._c.execute("UPDATE kart SET kalite=?, aspect=? WHERE id=?",
                                        (kalite, "," + ",".join(sorted(ek)) + ",", r["id"]))
                        self._c.commit()
                    return r["id"], False
            cur = self._c.execute(
                "INSERT INTO kart(konu_id,baslik,govde,aspect,url,tur,kalite,iz,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                (konu_id, (baslik or "")[:200], sik({"ozet": (ozet or "")[:1200]}),
                 "," + ",".join(sorted(set(aspect or []))) + ",", url, tur, float(kalite),
                 json.dumps(iz), time.time()))
            self._c.commit()
            return cur.lastrowid, True

    def kartlar(self, konu_id, sikistirilmamis=False, limit=None, ozetle=False):
        sql = "SELECT * FROM kart WHERE konu_id=?"
        if sikistirilmamis:
            sql += " AND sikistirildi=0"
        sql += " ORDER BY kalite DESC, id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        sonuc = []
        for r in self._oku(sql, (konu_id,)):
            g = ac(r.pop("govde")) or {}
            r["ozet"] = g.get("ozet", "")
            r["aspect"] = [a for a in (r["aspect"] or "").split(",") if a]
            r.pop("iz", None)
            sonuc.append(r)
        return sonuc

    def kart_sayisi(self, konu_id, sikistirilmamis=False):
        sql = "SELECT COUNT(*) n FROM kart WHERE konu_id=?" + (" AND sikistirildi=0" if sikistirilmamis else "")
        return self._tek(sql, (konu_id,))["n"]

    def kartlari_sikistir(self, kart_idleri, karakter=140):
        """Gövdeyi kısa özete indirger (bilgi koda aktarıldıktan sonra): minimum hafıza."""
        with self._k:
            for kid in kart_idleri:
                r = self._tek("SELECT govde FROM kart WHERE id=?", (kid,))
                if not r:
                    continue
                g = ac(r["govde"]) or {}
                kisa = (g.get("ozet", "") or "")[:karakter]
                self._c.execute("UPDATE kart SET govde=?, sikistirildi=1 WHERE id=?",
                                (sik({"ozet": kisa}), kid))
            self._c.commit()

    def kartlari_buda(self, konu_id, azami):
        """Kart sayısı azamiyi aşarsa en düşük kaliteli SIKIŞTIRILMIŞ kartları siler."""
        fazla = self.kart_sayisi(konu_id) - azami
        if fazla <= 0:
            return 0
        idler = [r["id"] for r in self._oku(
            "SELECT id FROM kart WHERE konu_id=? AND sikistirildi=1 ORDER BY kalite ASC, id ASC LIMIT ?",
            (konu_id, fazla))]
        with self._k:
            for i in idler:
                self._c.execute("DELETE FROM kart WHERE id=?", (i,))
            self._c.commit()
        return len(idler)

    # ---- kaynak ----
    def kaynak_goruldu(self, konu_id, url):
        return self._tek("SELECT 1 x FROM kaynak WHERE konu_id=? AND uh=?", (konu_id, url_hash(url))) is not None

    def kaynak_isle(self, konu_id, url, baslik, tur, kalite):
        self._yaz("INSERT OR REPLACE INTO kaynak(konu_id,uh,url,baslik,tur,kalite,ts) VALUES(?,?,?,?,?,?,?)",
                  (konu_id, url_hash(url), url, (baslik or "")[:200], tur, kalite, time.time()))

    def kaynak_sayisi(self, konu_id):
        return self._tek("SELECT COUNT(*) n FROM kaynak WHERE konu_id=?", (konu_id,))["n"]

    def kaynaklar(self, konu_id, limit=30):
        return self._oku("SELECT url,baslik,tur,kalite,ts FROM kaynak WHERE konu_id=? ORDER BY ts DESC LIMIT ?",
                         (konu_id, limit))

    # ---- kod ----
    def kod_kaydet(self, konu_id, ad, kod, aciklama, test):
        son = self._tek("SELECT MAX(surum) s FROM kod WHERE konu_id=? AND ad=?", (konu_id, ad))
        surum = (son["s"] or 0) + 1
        self._yaz("INSERT INTO kod(konu_id,ad,surum,kod,aciklama,test,ts) VALUES(?,?,?,?,?,?,?)",
                  (konu_id, ad, surum, sik(kod), (aciklama or "")[:600], test, time.time()))
        with self._k:   # yalnızca son 3 sürüm tutulur
            self._c.execute("DELETE FROM kod WHERE konu_id=? AND ad=? AND surum<=?", (konu_id, ad, surum - 3))
            self._c.commit()
        return surum

    def kod_listesi(self, konu_id):
        return self._oku("SELECT ad, MAX(surum) surum, aciklama, test, MAX(ts) ts FROM kod "
                         "WHERE konu_id=? GROUP BY ad", (konu_id,))

    def kod_al(self, konu_id, ad):
        r = self._tek("SELECT kod,surum FROM kod WHERE konu_id=? AND ad=? ORDER BY surum DESC LIMIT 1",
                      (konu_id, ad))
        return (ac(r["kod"]), r["surum"]) if r else (None, 0)

    # ---- kuyruk (kontrol noktası) ----
    def sira_ekle(self, konu_id, tur, veri=None, oncelik=0, sonraki=0.0, ebeveyn=None, tekil=False):
        v = json.dumps(veri or {}, ensure_ascii=False, sort_keys=True)
        if tekil:
            var = self._tek("SELECT id FROM sira WHERE konu_id IS ? AND tur=? AND veri=? "
                            "AND durum IN('bekliyor','yapiliyor')", (konu_id, tur, v))
            if var:
                return var["id"]
        return self._yaz("INSERT INTO sira(konu_id,tur,veri,oncelik,sonraki,ebeveyn,ts) VALUES(?,?,?,?,?,?,?)",
                         (konu_id, tur, v, oncelik, sonraki, ebeveyn, time.time()))

    def sira_sonraki(self, aktif_konular=None, turler=None):
        """En öncelikli hazır görevi alır ve 'yapiliyor' işaretler."""
        with self._k:
            sql = "SELECT * FROM sira WHERE durum='bekliyor' AND sonraki<=?"
            args = [time.time()]
            if turler:
                sql += f" AND tur IN ({','.join('?' * len(turler))})"
                args += list(turler)
            sql += " ORDER BY oncelik DESC, id ASC LIMIT 25"
            for r in self._c.execute(sql, args).fetchall():
                r = dict(r)
                if aktif_konular is not None and r["konu_id"] is not None and r["konu_id"] not in aktif_konular:
                    continue
                self._c.execute("UPDATE sira SET durum='yapiliyor', basla=? WHERE id=?", (time.time(), r["id"]))
                self._c.commit()
                r["veri"] = json.loads(r["veri"] or "{}")
                return r
            return None

    def sira_bitir(self, sid, durum="bitti", hata=None):
        self._yaz("UPDATE sira SET durum=?, hata=?, bitis=? WHERE id=?", (durum, (hata or "")[:500], time.time(), sid))

    def sira_ertele(self, sid, bekleme, veri=None, say=True):
        """Görevi 'bekleme' sn sonraya erteler. say=False: deneme hakkı tüketilmez (ör. LLM limiti beklemesi)."""
        art = 1 if say else 0
        if veri is not None:
            self._yaz("UPDATE sira SET durum='bekliyor', deneme=deneme+?, sonraki=?, veri=? WHERE id=?",
                      (art, time.time() + bekleme, json.dumps(veri, ensure_ascii=False, sort_keys=True), sid))
        else:
            self._yaz("UPDATE sira SET durum='bekliyor', deneme=deneme+?, sonraki=? WHERE id=?",
                      (art, time.time() + bekleme, sid))

    def sira_yarimlari_sifirla(self):
        with self._k:
            cur = self._c.execute("UPDATE sira SET durum='bekliyor' WHERE durum='yapiliyor'")
            self._c.commit()
            return cur.rowcount

    def sira_iptal(self, konu_id, turler):
        """Konunun bekleyen belirtilen türdeki görevlerini 'atlandi' yapar (ör. seviye tamamlanınca aramalar)."""
        with self._k:
            cur = self._c.execute(
                f"UPDATE sira SET durum='atlandi', bitis=? WHERE konu_id=? AND durum='bekliyor' "
                f"AND tur IN ({','.join('?' * len(turler))})", [time.time(), konu_id, *turler])
            self._c.commit()
            return cur.rowcount

    def sira_takilanlari_sifirla(self, saniye=1200):
        """Uzun süredir 'yapiliyor' görünen (takılmış) görevleri kuyruğa geri koyar."""
        with self._k:
            cur = self._c.execute("UPDATE sira SET durum='bekliyor' WHERE durum='yapiliyor' AND basla<?",
                                  (time.time() - saniye,))
            self._c.commit()
            return cur.rowcount

    def sira_fazlalari_buda(self, tur, azami):
        """Bekleyen 'tur' görevleri azamiyi aşarsa en eski/düşük öncelikli olanları atlandı yapar."""
        fazla = self.sira_say(tur=tur) - azami
        if fazla <= 0:
            return 0
        with self._k:
            cur = self._c.execute(
                "UPDATE sira SET durum='atlandi', bitis=? WHERE id IN (SELECT id FROM sira WHERE tur=? "
                "AND durum='bekliyor' ORDER BY oncelik ASC, id ASC LIMIT ?)", (time.time(), tur, fazla))
            self._c.commit()
            return cur.rowcount

    def sira_say(self, konu_id=None, tur=None, durum="bekliyor"):
        sql, args = "SELECT COUNT(*) n FROM sira WHERE durum=?", [durum]
        if konu_id is not None:
            sql += " AND konu_id=?"
            args.append(konu_id)
        if tur:
            sql += " AND tur=?"
            args.append(tur)
        return self._tek(sql, args)["n"]

    def sira_temizle(self, gun=3):
        self._yaz("DELETE FROM sira WHERE durum IN('bitti','atlandi') AND bitis<?", (time.time() - gun * 86400,))

    def sira_gecmis_sorgular(self, konu_id, limit=60):
        out = []
        for r in self._oku("SELECT veri FROM sira WHERE konu_id=? AND tur='arama' ORDER BY id DESC LIMIT ?",
                           (konu_id, limit)):
            try:
                out.append(json.loads(r["veri"]).get("sorgu", ""))
            except ValueError:
                pass
        return out

    # ---- onay ----
    def onay_ekle(self, tur, konu_id, mesaj, veri=None):
        var = self._tek("SELECT id FROM onay WHERE tur=? AND konu_id IS ? AND durum='bekliyor'", (tur, konu_id))
        if var:
            return var["id"]
        return self._yaz("INSERT INTO onay(tur,konu_id,mesaj,veri,ts) VALUES(?,?,?,?,?)",
                         (tur, konu_id, mesaj, json.dumps(veri or {}, ensure_ascii=False), time.time()))

    def onaylar(self, durum="bekliyor"):
        r = self._oku("SELECT * FROM onay WHERE durum=? ORDER BY id", (durum,))
        for x in r:
            x["veri"] = json.loads(x["veri"] or "{}")
        return r

    def onay_karar(self, oid, onay):
        self._yaz("UPDATE onay SET durum=?, karar_ts=? WHERE id=? AND durum='bekliyor'",
                  ("onay" if onay else "red", time.time(), oid))
        return self._tek("SELECT * FROM onay WHERE id=?", (oid,))

    def onay_durum(self, oid, durum):
        self._yaz("UPDATE onay SET durum=? WHERE id=?", (durum, oid))

    def onay_son(self, tur, konu_id):
        return self._tek("SELECT * FROM onay WHERE tur=? AND konu_id IS ? ORDER BY id DESC LIMIT 1", (tur, konu_id))

    # ---- ders (öz-onarım hafızası) ----
    def ders_al(self, imza):
        return self._oku("SELECT eylem,basari,basarisiz FROM ders WHERE imza=?", (imza,))

    def ders_say(self, imza, eylem, basari, ozet=""):
        with self._k:
            self._c.execute("INSERT OR IGNORE INTO ders(imza,eylem,ozet,ts) VALUES(?,?,?,?)",
                            (imza, eylem, ozet[:200], time.time()))
            kol = "basari" if basari else "basarisiz"
            self._c.execute(f"UPDATE ders SET {kol}={kol}+1, ts=? WHERE imza=? AND eylem=?",
                            (time.time(), imza, eylem))
            self._c.commit()

    def ders_ozet(self):
        return self._tek("SELECT COUNT(DISTINCT imza) imza, COALESCE(SUM(basari),0) basari, "
                         "COALESCE(SUM(basarisiz),0) basarisiz FROM ders")

    # ---- düşünce ----
    def dusunce_ekle(self, konu_id, metin, veri=None):
        return self._yaz("INSERT INTO dusunce(konu_id,ts,metin,veri) VALUES(?,?,?,?)",
                         (konu_id, time.time(), metin[:2000], json.dumps(veri or {}, ensure_ascii=False)))

    def dusunceler(self, konu_id, limit=8):
        r = self._oku("SELECT * FROM dusunce WHERE konu_id=? ORDER BY id DESC LIMIT ?", (konu_id, limit))
        for x in r:
            x["veri"] = json.loads(x["veri"] or "{}")
        return r
