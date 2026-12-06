"""Yedekleme: veritabanı (sıkıştırılmış, sağlama toplamlı, döndürmeli) + kod anlık görüntüleri.

AÇIKLAMA:
  * db_yedekle(depo, neden)   -> veri/yedek/db-<ms>-<neden>.sqlite.gz (+ .sha256)
  * db_dogrula(yol)           -> gunzip + sha256 + PRAGMA quick_check
  * db_geri_yukle(depo)       -> en yeni SAĞLAM yedeği bulur, bozuk veritabanının yerine koyar
  * kod_yedekle(etiket)       -> ajan/, eklentiler/, testler/, baslat.py, ayar.json zip'i
  * kod_geri_yukle(zip)       -> zip'te olmayan (sonradan eklenen) kod dosyalarını da kaldırır
  Bu dosya KORUMALI listededir; ajan kendini yamarken bunu değiştiremez (güvenlik ağı).
"""
import gzip
import hashlib
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from . import ayar, gunluk

KOD_KLASORLERI = ("ajan", "eklentiler", "testler")
KOD_DOSYALARI = ("baslat.py", "ayar.json")


def _sha(yol):
    h = hashlib.sha256()
    with open(yol, "rb") as f:
        for blok in iter(lambda: f.read(1 << 20), b""):
            h.update(blok)
    return h.hexdigest()


def _liste(onek):
    ayar.YEDEK.mkdir(parents=True, exist_ok=True)
    out = []
    for p in ayar.YEDEK.glob(f"{onek}-*"):
        if p.suffix in (".gz", ".zip"):
            try:
                ms = int(p.name.split("-")[1])
            except (IndexError, ValueError):
                ms = int(p.stat().st_mtime * 1000)
            out.append((ms, p))
    return [p for _, p in sorted(out, reverse=True)]


def _dondur(onek, sakla):
    for p in _liste(onek)[sakla:]:
        for ek in ("", ".sha256"):
            try:
                Path(str(p) + ek).unlink()
            except OSError:
                pass


def db_yedekle(depo, neden="zamanli"):
    ayar.YEDEK.mkdir(parents=True, exist_ok=True)
    ms = int(time.time() * 1000)
    hedef = ayar.YEDEK / f"db-{ms}-{neden}.sqlite.gz"
    with tempfile.TemporaryDirectory() as t:
        ham = Path(t) / "anlik.sqlite"
        depo.yedekle_dosyaya(ham)
        with open(ham, "rb") as g, gzip.open(hedef, "wb", compresslevel=9) as z:
            shutil.copyfileobj(g, z)
        Path(str(hedef) + ".sha256").write_text(_sha(hedef), encoding="utf-8")
    _dondur("db", int(ayar.al("yedek.sakla", 12)))
    gunluk.yaz("sistem", "yedek", f"Veritabanı yedeği alındı ({neden}, {hedef.stat().st_size // 1024} KB)")
    return hedef


def db_dogrula(yol):
    yol = Path(yol)
    try:
        ss = Path(str(yol) + ".sha256")
        if ss.exists() and ss.read_text(encoding="utf-8").strip() != _sha(yol):
            return False
        with tempfile.TemporaryDirectory() as t:
            ham = Path(t) / "k.sqlite"
            with gzip.open(yol, "rb") as z, open(ham, "wb") as g:
                shutil.copyfileobj(z, g)
            c = sqlite3.connect(str(ham))
            try:
                return c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            finally:
                c.close()
    except (OSError, sqlite3.Error, EOFError):
        return False


def db_geri_yukle(depo):
    """Bozuk veritabanını en yeni sağlam yedekle değiştirir. Başarılıysa yedek yolunu döndürür."""
    for p in _liste("db"):
        if not db_dogrula(p):
            gunluk.yaz("uyari", "yedek", f"Yedek bozuk, atlanıyor: {p.name}")
            continue
        depo.kapat()
        bozuk = Path(depo.yol)
        for ek in ("", "-wal", "-shm"):
            f = Path(str(bozuk) + ek)
            if f.exists():
                try:
                    f.replace(Path(str(bozuk) + ek + ".bozuk"))
                except OSError:
                    f.unlink(missing_ok=True)
        with gzip.open(p, "rb") as z, open(bozuk, "wb") as g:
            shutil.copyfileobj(z, g)
        depo.yeniden_ac()
        gunluk.yaz("onarim", "yedek", f"Veritabanı yedekten geri yüklendi: {p.name}")
        return p
    return None


def kod_yedekle(etiket="zamanli"):
    ayar.YEDEK.mkdir(parents=True, exist_ok=True)
    ms = int(time.time() * 1000)
    hedef = ayar.YEDEK / f"kod-{ms}-{etiket}.zip"
    with zipfile.ZipFile(hedef, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for kl in KOD_KLASORLERI:
            for kok, dirs, dosyalar in os.walk(ayar.KOK / kl):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for d in dosyalar:
                    if d.endswith((".pyc", ".pyo")):
                        continue
                    tam = Path(kok) / d
                    z.write(tam, tam.relative_to(ayar.KOK).as_posix())
        for d in KOD_DOSYALARI:
            if (ayar.KOK / d).exists():
                z.write(ayar.KOK / d, d)
    _dondur("kod", int(ayar.al("yedek.sakla", 12)) * 2)
    return hedef


def kod_geri_yukle(zip_yolu, kok=None):
    kok = Path(kok or ayar.KOK)
    with zipfile.ZipFile(zip_yolu) as z:
        adlar = {n for n in z.namelist() if not n.endswith("/")}
        for n in adlar:   # yol kaçışı koruması
            hedef = (kok / n).resolve()
            if kok.resolve() not in hedef.parents and hedef != kok.resolve():
                raise ValueError(f"Güvensiz yol: {n}")
        for kl in KOD_KLASORLERI:
            for kk, dirs, dosyalar in os.walk(kok / kl):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for d in dosyalar:
                    tam = Path(kk) / d
                    if d.endswith((".pyc", ".pyo")):
                        continue
                    if tam.relative_to(kok).as_posix() not in adlar:
                        tam.unlink(missing_ok=True)
        z.extractall(kok)
    return len(adlar)


def son_kod_yedegi(etiket=None):
    for p in _liste("kod"):
        if etiket is None or p.name.endswith(f"-{etiket}.zip"):
            return p
    return None


def durum():
    d, k = _liste("db"), _liste("kod")
    return {"db_adet": len(d), "kod_adet": len(k),
            "son_db": d[0].stat().st_mtime if d else None,
            "son_kod": k[0].stat().st_mtime if k else None}
