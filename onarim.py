"""Öz-onarım ve güvenli öz-geliştirme.

AÇIKLAMA (diğer yapay zekalar için):
  1) HATA ÖĞRENME. Her hata bir "imza"ya (gunluk.imza) bağlanır. Eylem sözlüğü sabittir (güvenli):
       bekle_tekrar, kaynak_degistir, sorgu_degistir, parti_kucult, llm_atla, db_onar, atla
     Hangi imzaya hangi eylemin işe yaradığı `ders` tablosunda sayılır (başarı/başarısızlık).
     Sıradaki deneme için önce öğrenilmiş işe yarayan eylem, sonra kategori varsayılanları seçilir;
     dizi daima `atla` ile biter (sonsuz döngü yok). Görev atlanırsa kaldığı yer kuyrukta kayıtlıdır.
  2) ÇÖZEMEDİĞİ SORUN. Aynı imza 3 kez atlanırsa ajan o hata hakkında bir ARAŞTIRMA KONUSU açar
     ("Hata çözümü: ...") ve çözümü kendisi öğrenmeye çalışır; yeterince öğrenince yama önerir.
  3) ÖNLEYİCİ BAKIM. Veritabanı sağlığı, takılı görevler, kuyruk şişmesi, disk, yedek zamanı.
  4) GÜVENLİ YAMA HATTI (yama_uygula): yol denetimi -> korumalı dosya reddi -> sözdizimi -> yalıtılmış
     kopyada TÜM testler -> kod yedeği -> atomik yazma -> yeniden başlatma isteği. Başlatıcı (baslat.py)
     yeni sürüm 90 sn içinde çökerse otomatik geri alır. Korumalı: baslat.py, onarim/yedek/ayar/gunluk/depo,
     sahte.py ve testler/ — güvenlik ağı ve testler ajan tarafından değiştirilemez.
"""
import ast
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path

from . import ag, ayar, gunluk, ogrenme, yedek
from .llm import LLMHata, LLMLimit, LLMYok

EYLEMLER = ("bekle_tekrar", "kaynak_degistir", "sorgu_degistir", "parti_kucult", "llm_atla", "db_onar", "atla")
KORUMALI = {"baslat.py", "ajan/onarim.py", "ajan/yedek.py", "ajan/ayar.py", "ajan/gunluk.py", "ajan/depo.py",
            "ajan/sahte.py", "ajan/__init__.py"}
IZINLI_KOKLER = ("ajan/", "eklentiler/")
IZINLI_UZANTI = (".py", ".html")
YENIDEN_BASLAT = threading.Event()

VARSAYILAN_DIZI = {
    "ag": ["bekle_tekrar", "kaynak_degistir", "sorgu_degistir", "atla"],
    "llm_limit": ["bekle_tekrar", "bekle_tekrar", "llm_atla", "atla"],
    "llm_yok": ["llm_atla", "atla"],
    "llm_kalici": ["llm_atla", "atla"],
    "llm": ["bekle_tekrar", "parti_kucult", "llm_atla", "atla"],
    "veritabani": ["db_onar", "bekle_tekrar", "atla"],
    "veri": ["parti_kucult", "llm_atla", "atla"],
    "diger": ["bekle_tekrar", "parti_kucult", "atla"],
}


def kategori(exc):
    if isinstance(exc, LLMLimit):
        return "llm_limit"
    if isinstance(exc, LLMYok):
        return "llm_yok"
    if isinstance(exc, LLMHata):
        return "llm_kalici" if exc.kalici else "llm"
    if isinstance(exc, (ag.AgHata, urllib.error.URLError, TimeoutError, ConnectionError)):
        return "ag"
    if isinstance(exc, sqlite3.Error):
        return "veritabani"
    if isinstance(exc, (ValueError, KeyError, TypeError, IndexError, json.JSONDecodeError)):
        return "veri"
    return "diger"


# ======================= eylem seçimi =======================
def eylem_dizisi(depo, imza, kat):
    varsayilan = list(VARSAYILAN_DIZI.get(kat, VARSAYILAN_DIZI["diger"]))
    ders = {d["eylem"]: d for d in depo.ders_al(imza) if d["eylem"] in EYLEMLER}
    ogrenilmis = sorted((e for e, d in ders.items() if d["basari"] > 0 and e != "atla"),
                        key=lambda e: -(ders[e]["basari"] / (ders[e]["basari"] + ders[e]["basarisiz"])))
    elenmis = {e for e, d in ders.items() if d["basari"] == 0 and d["basarisiz"] >= 3}
    dizi = []
    for e in ogrenilmis + [x for x in varsayilan if x not in elenmis]:
        if e not in dizi:
            dizi.append(e)
    if "atla" in dizi:
        dizi.remove("atla")
    return dizi + ["atla"]


def eylem_sec(depo, imza, kat, deneme):
    dizi = eylem_dizisi(depo, imza, kat)
    return dizi[min(deneme, len(dizi) - 1)]


def basarili(depo, gorev):
    """Görev, daha önce hata verdikten sonra başarıyla bittiyse uygulanan eylemin başarısını sayar."""
    son = (gorev.get("veri") or {}).get("_son")
    if son and son.get("imza") and son.get("eylem") in EYLEMLER:
        depo.ders_say(son["imza"], son["eylem"], True)


# ======================= hata işleme =======================
def hata_isle(depo, llm, gorev, exc, ctx=None):
    ctx = ctx or {}
    imza = gunluk.imza(exc)
    kat = kategori(exc)
    veri = dict(gorev.get("veri") or {})
    onceki = veri.get("_son")
    if onceki and onceki.get("imza") == imza and onceki.get("eylem") in EYLEMLER:
        depo.ders_say(imza, onceki["eylem"], False, str(exc))
    deneme = int(gorev.get("deneme", 0))
    azami = int(ayar.al("dongu.azami_deneme", 4))
    if kat == "llm_limit":   # kota dolması görevin suçu değil: her zaman bekle, asla atlama/deneme tüketme
        eylem = "bekle_tekrar"
    else:
        eylem = "atla" if deneme + 1 >= azami else eylem_sec(depo, imza, kat, deneme)
    gunluk.yaz("hata", "onarim", f"[{gorev.get('tur')}] {type(exc).__name__}: {str(exc)[:160]} -> eylem: {eylem}",
               imza=imza, deneme=deneme)
    karar = {"eylem": eylem, "imza": imza, "kategori": kat, "atlandi": False, "bekle": 0}
    veri["_son"] = {"imza": imza, "eylem": eylem}
    sid = gorev["id"]

    if eylem == "sorgu_degistir" and not (gorev.get("tur") == "arama" and veri.get("sorgu")
                                          and int(veri.get("derinlik", 0)) < 2):
        eylem = karar["eylem"] = "bekle_tekrar"
    if eylem == "kaynak_degistir":
        kal = [k for k in (veri.get("kaynaklar") or []) if k != ctx.get("kaynak")]
        if ctx.get("kaynak") and kal and len(kal) < len(veri.get("kaynaklar") or []):
            veri["kaynaklar"] = kal
            depo.sira_ertele(sid, 3, veri)
            karar["bekle"] = 3
            return karar
        eylem = karar["eylem"] = "bekle_tekrar"

    if eylem == "bekle_tekrar":
        bekle = (int(min(max(getattr(exc, "bekle", 300), 30), 900)) if kat == "llm_limit"
                 else min(600, 20 * 2 ** deneme))
        depo.sira_ertele(sid, bekle, veri, say=(kat != "llm_limit"))
        karar["bekle"] = bekle
    elif eylem == "parti_kucult":
        veri["parti"] = max(1, int(veri.get("parti", ayar.al("dongu.parti", 4))) // 2)
        depo.sira_ertele(sid, 5, veri)
        karar["bekle"] = 5
    elif eylem == "llm_atla":
        veri["llm_atla"] = True
        depo.sira_ertele(sid, 5, veri)
        karar["bekle"] = 5
    elif eylem == "db_onar":
        if not depo.saglam_mi():
            if yedek.db_geri_yukle(depo):
                ogrenme.bilgi_klasorunu_yenile(depo)
            else:
                gunluk.yaz("hata", "onarim", "Veritabanı bozuk ve sağlam yedek bulunamadı")
        depo.sira_ertele(sid, 10, veri)
        karar["bekle"] = 10
    elif eylem == "sorgu_degistir":
        _alternatifleri_ekle(depo, llm, gorev, veri, f"{kat}: {exc}")
        depo.sira_bitir(sid, "atlandi", f"alternatife çevrildi: {exc}")
        karar["atlandi"] = True
    else:   # atla
        depo.sira_bitir(sid, "atlandi", f"{type(exc).__name__}: {exc}")
        karar["atlandi"] = True
        _sorun_say(depo, llm, imza, exc)
    return karar


def _alternatifleri_ekle(depo, llm, gorev, veri, neden):
    konu = depo.konu(gorev["konu_id"]) if gorev.get("konu_id") else None
    if not konu:
        return 0
    try:
        alt = ogrenme.alternatif_sorgu(depo, llm, konu, veri["sorgu"], neden)
    except LLMHata:
        alt = ogrenme.alternatif_sorgu(depo, _YokLLM(), konu, veri["sorgu"], neden)
    n = 0
    for s in alt:
        depo.sira_ekle(gorev["konu_id"], "arama",
                       {"sorgu": s, "dil": veri.get("dil", "en"), "aspect": veri.get("aspect"),
                        "kaynaklar": veri.get("kaynaklar") or [], "derinlik": int(veri.get("derinlik", 0)) + 1,
                        "tur": "alternatif"},
                       oncelik=gorev.get("oncelik", 0), ebeveyn=gorev["id"], tekil=True)
        n += 1
    gunluk.yaz("onarim", "alternatif", f"'{veri['sorgu']}' yerine {n} farklı arama ifadesi denenecek")
    return n


class _YokLLM:
    def hazir(self):
        return False


def bos_sonuc(depo, llm, gorev):
    """Sorgu hata vermeden ama sonuçsuz kaldı: farklı ifadelerle devam et (derinlik sınırlı)."""
    veri = gorev.get("veri") or {}
    if int(veri.get("derinlik", 0)) >= 2:
        return 0
    return _alternatifleri_ekle(depo, llm, gorev, veri, "sonuç yok")


def _sorun_say(depo, llm, imza, exc):
    anahtar = f"sorun:{imza}"
    n = int(depo.meta_al(anahtar, 0)) + 1
    depo.meta_koy(anahtar, n)
    if n == 3:
        ozet = f"{type(exc).__name__}: {str(exc)[:80]}"
        kid, yeni = depo.konu_ekle(
            f"Hata çözümü: {ozet}"[:120],
            f"IMZA: {imza}\nİZ:\n{gunluk.iz(exc, 900)}\nBu hata ajanın kendi çalışmasında 3 kez çözülemedi; "
            f"nedenini ve çözümünü araştır.", oncelik=1.5, kaynak_tur="sorun")
        if yeni:
            gunluk.yaz("onarim", "sorun", f"Çözülemeyen hata için araştırma konusu açıldı: {ozet}", konu=kid)
        _yama_dene(depo, llm, imza, gunluk.iz(exc, 3000), None)


# ======================= önleyici bakım =======================
_son_bakim = {"saglik": 0.0, "yedek": 0.0, "kod_yedek": 0.0}


def onleyici(depo, zorla=False):
    """Sorun çıkmadan önce düzeltir. Yapılan işlemlerin listesini döndürür."""
    yapilan, simdi = [], time.time()
    if zorla or simdi - _son_bakim["saglik"] > 600:
        _son_bakim["saglik"] = simdi
        if not depo.saglam_mi():
            gunluk.yaz("hata", "onarim", "Veritabanı bütünlük denetimi başarısız; yedekten dönülüyor")
            if yedek.db_geri_yukle(depo):
                ogrenme.bilgi_klasorunu_yenile(depo)
                yapilan.append("db_geri_yuklendi")
        n = depo.sira_takilanlari_sifirla(1200)
        if n:
            gunluk.yaz("onarim", "bakim", f"{n} takılı görev kuyruğa geri alındı")
            yapilan.append(f"takili:{n}")
        b = depo.sira_fazlalari_buda("arama", 300) + depo.sira_fazlalari_buda("ogren", 100)
        if b:
            yapilan.append(f"buda:{b}")
        depo.sira_temizle()
        depo.bakim()
        try:
            bos = shutil.disk_usage(str(ayar.VERI)).free
            if bos < 300 * 2 ** 20:
                gunluk.yaz("uyari", "bakim", f"Disk alanı az ({bos >> 20} MB); eski günlük/yedekler budanıyor")
                yedek._dondur("db", 3)
                yedek._dondur("kod", 3)
                yapilan.append("disk_az")
        except OSError:
            pass
    aralik = int(ayar.al("yedek.aralik_dk", 30)) * 60
    if zorla or simdi - _son_bakim["yedek"] > aralik:
        _son_bakim["yedek"] = simdi
        try:
            if depo.saglam_mi():
                yedek.db_yedekle(depo, "zamanli")
                yapilan.append("db_yedek")
        except Exception as e:  # noqa: BLE001 - yedek hatası ajanı durdurmamalı
            gunluk.yaz("hata", "yedek", f"Yedek alınamadı: {e}")
    if zorla or simdi - _son_bakim["kod_yedek"] > 6 * 3600:
        _son_bakim["kod_yedek"] = simdi
        try:
            yedek.kod_yedekle("zamanli")
            yapilan.append("kod_yedek")
        except Exception as e:  # noqa: BLE001
            gunluk.yaz("hata", "yedek", f"Kod yedeği alınamadı: {e}")
    return yapilan


# ======================= güvenli yama hattı =======================
def _yol_denetle(rel):
    """-> (normalize_yol, hata_mesaji|None)"""
    rel = (rel or "").replace("\\", "/").strip()
    if not rel or rel.startswith("/") or re.match(r"^[a-zA-Z]:", rel) or ".." in Path(rel).parts:
        return None, "geçersiz yol"
    rel = Path(rel).as_posix()
    if rel in KORUMALI or rel.startswith("testler/"):
        return None, "korumalı dosya (güvenlik ağı/testler) ajan tarafından değiştirilemez"
    if not rel.startswith(IZINLI_KOKLER):
        return None, "yalnızca ajan/ ve eklentiler/ altındaki dosyalar yamalanabilir"
    if not rel.endswith(IZINLI_UZANTI):
        return None, "yalnızca .py ve .html yamalanabilir"
    if not rel.startswith("eklentiler/") and not ayar.al("guvenlik.cekirdek_yama", True):
        return None, "çekirdek yama ayar.json'da kapalı (guvenlik.cekirdek_yama)"
    return rel, None


def _sanal_kopya(hedef):
    for kl in ("ajan", "eklentiler", "testler"):
        if (ayar.KOK / kl).exists():
            shutil.copytree(ayar.KOK / kl, hedef / kl, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if (ayar.KOK / "baslat.py").exists():
        shutil.copy2(ayar.KOK / "baslat.py", hedef / "baslat.py")


def testleri_calistir(kok, zaman_asimi=300):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "LANG")}
    env.update(OZ_KOK=str(kok), OZ_SAHTE="1", OZ_YAMA_TESTI="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    try:
        p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "testler", "-t", ".", "-p", "test_*.py"],
                           cwd=str(kok), env=env, capture_output=True, text=True, timeout=zaman_asimi)
    except subprocess.TimeoutExpired:
        return False, "testler zaman aşımına uğradı"
    cikti = (p.stdout + "\n" + p.stderr).strip()
    return p.returncode == 0, cikti[-1200:]


def yama_uygula(rel, icerik, neden, depo=None, test_fn=None):
    """Bir dosyayı güvenle değiştirir. (ok, mesaj). test_fn: testler için enjekte edilebilir (kok)->(ok,mesaj)."""
    rel, hata = _yol_denetle(rel)
    if hata:
        return False, hata
    if not isinstance(icerik, str) or not icerik.strip() or len(icerik.encode("utf-8")) > 200_000:
        return False, "geçersiz/çok büyük içerik"
    if rel.endswith(".py"):
        try:
            ast.parse(icerik)
        except SyntaxError as e:
            return False, f"sözdizimi hatası satır {e.lineno}: {e.msg}"
        if rel.startswith("eklentiler/"):
            ok, m = ogrenme.kod_dogrula(icerik, test=True)
            if not ok:
                return False, f"eklenti kuralları: {m}"
    hedef = ayar.KOK / rel
    if hedef.exists() and hedef.read_text(encoding="utf-8") == icerik:
        return False, "içerik zaten aynı"
    with tempfile.TemporaryDirectory() as t:
        kok = Path(t)
        _sanal_kopya(kok)
        (kok / rel).parent.mkdir(parents=True, exist_ok=True)
        (kok / rel).write_text(icerik, encoding="utf-8")
        ok, cikti = (test_fn or testleri_calistir)(kok)
    if not ok:
        gunluk.yaz("onarim", "yama", f"Yama REDDEDİLDİ ({rel}): testler geçmedi")
        return False, "testler geçmedi: " + cikti[-400:]
    if depo is not None:
        try:
            yedek.db_yedekle(depo, "yama-oncesi")
        except Exception as e:  # noqa: BLE001
            gunluk.yaz("uyari", "yama", f"DB yedeği alınamadı: {e}")
    zip_yolu = yedek.kod_yedekle("yama-oncesi")
    hedef.parent.mkdir(parents=True, exist_ok=True)
    gecici = hedef.with_suffix(hedef.suffix + ".yeni")
    gecici.write_text(icerik, encoding="utf-8")
    os.replace(gecici, hedef)
    kayit = {"ts": time.time(), "dosya": rel, "neden": neden[:300], "yedek": zip_yolu.name}
    try:
        with open(ayar.VERI / "yama_kayit.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(kayit, ensure_ascii=False) + "\n")
    except OSError:
        pass
    (ayar.VERI / "yama_bekleyen.json").write_text(json.dumps(kayit), encoding="utf-8")
    gunluk.yaz("onarim", "yama", f"Yama uygulandı: {rel} ({neden[:100]}). Yeniden başlatılıyor.")
    YENIDEN_BASLAT.set()
    return True, "uygulandı"


def _yamalanabilir_dosya(iz):
    """İzdeki (traceback) en içteki yamalanabilir ajan dosyasını bulur."""
    adaylar = re.findall(r'File "([^"]+)", line \d+', iz or "")
    for yol in reversed(adaylar):
        try:
            rel = Path(yol).resolve().relative_to(ayar.KOK).as_posix()
        except (ValueError, OSError):
            continue
        r, hata = _yol_denetle(rel)
        if r and not hata:
            return r
    return None


def _yama_dene(depo, llm, imza, iz, bilgi_kodu):
    if not (llm.hazir() and ayar.al("guvenlik.cekirdek_yama", True)):
        return False
    simdi = time.time()
    if simdi - float(depo.meta_al("yama_son", 0)) < 3600 or simdi - float(depo.meta_al(f"yama:{imza}", 0)) < 6 * 3600:
        return False
    rel = _yamalanabilir_dosya(iz)
    if not rel or not (ayar.KOK / rel).exists():
        gunluk.yaz("bilgi", "yama", "Hata korumalı/yamalanamaz bir yerden geliyor; yalnızca araştırma konusu açık kalır")
        return False
    depo.meta_koy("yama_son", simdi)
    depo.meta_koy(f"yama:{imza}", simdi)
    kaynak = (ayar.KOK / rel).read_text(encoding="utf-8")
    if len(kaynak) > 40000:
        return False
    istem = f"""### GÖREV: yama
Aşağıdaki Python dosyasında şu hata tekrar tekrar oluşuyor.
HATA İZİ:
{iz[-1800:]}
{('ARAŞTIRILMIŞ BİLGİ MODÜLÜ:' + chr(10) + bilgi_kodu[:4000]) if bilgi_kodu else ''}
DOSYA ({rel}):
```python
{kaynak}
```
Hatayı gideren EN KÜÇÜK değişiklikle dosyanın TAMAMINI döndür; davranışı ve genel arayüzü koru. Emin değilsen yalnızca
YAMA_YOK yaz. Yalnızca kod (```python çiti serbest) ya da YAMA_YOK."""
    try:
        cevap = llm.sor(istem, maks_token=8000, sicaklik=0.1)
    except LLMHata as e:
        gunluk.yaz("uyari", "yama", f"Yama önerisi alınamadı: {e}")
        return False
    if "YAMA_YOK" in cevap[:40]:
        return False
    from .llm import kod_cikar
    ok, mesaj = yama_uygula(rel, kod_cikar(cevap), f"otomatik düzeltme: {imza[:120]}", depo)
    gunluk.yaz("onarim" if ok else "uyari", "yama", f"Otomatik yama sonucu: {mesaj[:200]}")
    return ok


def sorun_konularini_degerlendir(depo, llm):
    """Çözüm araştırması yeterince ilerleyen sorun konuları için (bir kez) bilgiyle destekli yama dene."""
    for k in depo.konular():
        if k.get("kaynak_tur") != "sorun" or k["ilerleme"] < 50 or depo.meta_al(f"sorun_yama:{k['id']}"):
            continue
        depo.meta_koy(f"sorun_yama:{k['id']}", time.time())
        m = re.search(r"IMZA: (.+)", k.get("aciklama") or "")
        iz = (k.get("aciklama") or "").split("İZ:")[-1]
        kod, _ = depo.kod_al(k["id"], "bilgi")
        if m:
            _yama_dene(depo, llm, m.group(1).strip(), iz, kod)


# ======================= eklenti iyileştirme (bulduğunu kullan, eleştir, daha iyisini ara) =======================
def eklenti_iyilestir(depo, llm, konu_adi_parcasi="metakognisyon"):
    """İlk araştırma konusunun bilgi-koduyla `eklentiler/dusunme.py` stratejisini yeniden yazdırır; testten geçerse uygular."""
    if not llm.hazir() or time.time() - float(depo.meta_al("eklenti_son", 0)) < 6 * 3600:
        return False
    konu = next((k for k in depo.konular() if konu_adi_parcasi in k["ad"].lower() and k["ilerleme"] >= 40), None)
    if not konu:
        return False
    kod, _ = depo.kod_al(konu["id"], "bilgi")
    yol = ayar.EKLENTI / "dusunme.py"
    if not kod or not yol.exists():
        return False
    depo.meta_koy("eklenti_son", time.time())
    istem = f"""### GÖREV: eklenti
Aşağıda ajanın "ne arayacağını yansıtarak seçen" strateji eklentisi var. Araştırılmış bilgi-modülünü kullanarak
eklentiyi İYİLEŞTİR (ör. durağanlık algılama, soru-cevaplı yansıtma, çelişki arama). Arayüzü koru:
`sonraki_adim(ctx) -> dict | None`; ctx anahtarları: konu, ilerleme, son_ilerlemeler (liste), zayif (liste),
elestiriler (liste), son_parti_kartlari (liste). Dönüş: {{"ek_sorgular":[en çok 5 str], "not":"..."}} ya da None.
Kurallar: docstring'de AÇIKLAMA bölümü, `_test()` fonksiyonu, yalnızca izinli importlar
({', '.join(sorted(ogrenme.IZINLI_IMPORT))}), dosya/ağ/eval yok.
ARAŞTIRILMIŞ BİLGİ:
{kod[:5000]}
MEVCUT EKLENTİ:
```python
{yol.read_text(encoding='utf-8')}
```
Yalnızca yeni kodun tamamı (```python çiti serbest) ya da YAMA_YOK."""
    try:
        cevap = llm.sor(istem, maks_token=6000, sicaklik=0.2)
    except LLMHata:
        return False
    if "YAMA_YOK" in cevap[:40]:
        return False
    from .llm import kod_cikar
    ok, mesaj = yama_uygula("eklentiler/dusunme.py", kod_cikar(cevap), "araştırma bulgusuyla eklenti iyileştirme", depo)
    gunluk.yaz("onarim" if ok else "uyari", "eklenti", f"Eklenti iyileştirme: {mesaj[:200]}")
    return ok
