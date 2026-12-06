#!/usr/bin/env python3
"""ÖZ-GELİŞİM AJANI — başlatıcı / gözcü (supervisor).

Kullanım:
    python baslat.py                 # ajanı başlatır, tarayıcıda arayüzü açar
    python baslat.py --demo          # çevrimdışı sahte dünya (anahtar/ağ gerekmez), ayrı veri klasörü
    python baslat.py --port 9000 --tarayici-yok

AÇIKLAMA (diğer yapay zekalar için):
  Bu dosya ajanı ALT SÜREÇ olarak çalıştırır ve ayakta tutar:
    * çökerse yeniden başlatır (üstel geri çekilme),
    * çıkış kodu 75 = ajan kendini yamaladı, yeniden başlat,
    * yama sonrası 90 sn (OZ_YAMA_PENCERE) içinde çökerse yamadan önceki kod yedeğine OTOMATİK döner,
    * 5 dk içinde 5 çökme -> son "iyi bilinen" kod sürümüne döner,
    * kalp atışı (veri/kalp.json) 3 dk güncellenmezse süreci öldürüp yeniden başlatır.
  Yalnızca standart kütüphane kullanır ve ajan paketini içe aktarmaz; ajan kodu bozulsa bile çalışır.
  Bu dosya KORUMALIDIR: ajan kendini yamarken buna dokunamaz.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

KOK = Path(__file__).resolve().parent
KOD_KLASORLERI = ("ajan", "eklentiler", "testler")
KOD_DOSYALARI = ("baslat.py",)
YAMA_PENCERESI = float(os.environ.get("OZ_YAMA_PENCERE") or 90)   # yama sonrası çökme izleme penceresi (sn)


def gun(m):
    print(time.strftime("[%H:%M:%S] ") + m, flush=True)


def veri_klasoru():
    return Path(os.environ.get("OZ_VERI") or KOK / "veri")


def gunluge_yaz(mesaj, seviye="onarim"):
    try:
        v = veri_klasoru()
        v.mkdir(parents=True, exist_ok=True)
        with open(v / "gunluk.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": time.time_ns() // 1000, "ts": time.time(), "seviye": seviye, "kaynak": "baslatici",
                                "mesaj": mesaj}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def kod_zip(hedef):
    with zipfile.ZipFile(hedef, "w", zipfile.ZIP_DEFLATED) as z:
        for kl in KOD_KLASORLERI:
            for kok, dirs, dosyalar in os.walk(KOK / kl):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for d in dosyalar:
                    if not d.endswith((".pyc", ".pyo")):
                        t = Path(kok) / d
                        z.write(t, t.relative_to(KOK).as_posix())
        for d in KOD_DOSYALARI:
            if (KOK / d).exists():
                z.write(KOK / d, d)


def kod_geri_yukle(zip_yolu):
    with zipfile.ZipFile(zip_yolu) as z:
        adlar = {n for n in z.namelist() if not n.endswith("/") and n != "ayar.json"}
        for n in adlar:
            h = (KOK / n).resolve()
            if KOK.resolve() not in h.parents:
                raise ValueError("güvensiz yol: " + n)
        for kl in KOD_KLASORLERI:
            for kk, dirs, dosyalar in os.walk(KOK / kl):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for d in dosyalar:
                    t = Path(kk) / d
                    if not d.endswith((".pyc", ".pyo")) and t.relative_to(KOK).as_posix() not in adlar:
                        t.unlink(missing_ok=True)
        for n in adlar:
            z.extract(n, KOK)


def yama_geri_al():
    """veri/yama_bekleyen.json varsa, yamadan önceki kod yedeğine döner. True: geri alındı."""
    kayit = veri_klasoru() / "yama_bekleyen.json"
    if not kayit.exists():
        return False
    try:
        k = json.loads(kayit.read_text(encoding="utf-8"))
        zip_yolu = veri_klasoru() / "yedek" / k["yedek"]
        if zip_yolu.exists():
            kod_geri_yukle(zip_yolu)
            gun(f"YAMA GERİ ALINDI: {k.get('dosya')} ({k.get('neden', '')[:80]})")
            gunluge_yaz(f"Yeni sürüm çöktü; yama geri alındı: {k.get('dosya')}")
        kayit.unlink(missing_ok=True)
        return True
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        gun(f"Yama geri alınamadı: {e}")
        kayit.unlink(missing_ok=True)
        return False


def iyi_bilinene_don():
    z = veri_klasoru() / "yedek" / "iyi_bilinen.zip"
    if z.exists():
        try:
            kod_geri_yukle(z)
            gun("Çökme döngüsü: son iyi bilinen kod sürümüne dönüldü")
            gunluge_yaz("Çökme döngüsü: son iyi bilinen kod sürümüne dönüldü")
            return True
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            gun(f"İyi bilinen sürüme dönülemedi: {e}")
    return False


def kalp_yasi():
    try:
        return time.time() - json.loads((veri_klasoru() / "kalp.json").read_text(encoding="utf-8"))["ts"]
    except (OSError, ValueError, KeyError):
        return None


def ana():
    ap = argparse.ArgumentParser(description="Öz-Gelişim Ajanı başlatıcısı")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--demo", action="store_true", help="çevrimdışı sahte dünya (ayrı veri klasörü)")
    ap.add_argument("--tarayici-yok", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    env = dict(os.environ)
    if a.demo:
        env["OZ_SAHTE"] = "1"
        env["OZ_VERI"] = str(KOK / "veri_demo")
        os.environ["OZ_VERI"] = env["OZ_VERI"]
        gun("DEMO modu: sahte kaynaklar/sahte LLM, veriler veri_demo/ klasöründe")
    if a.port:
        env["OZ_PORT"] = str(a.port)
    (veri_klasoru()).mkdir(parents=True, exist_ok=True)
    cokmeler, ilk = [], True
    proc = None
    try:
        while True:
            env["OZ_TARAYICI"] = "1" if (ilk and not a.tarayici_yok) else "0"
            ilk = False
            try:
                (veri_klasoru() / "kalp.json").unlink(missing_ok=True)
            except OSError:
                pass
            t0 = time.time()
            proc = subprocess.Popen([sys.executable, "-m", "ajan.calistir"], cwd=str(KOK), env=env)
            gun(f"Ajan başlatıldı (pid {proc.pid})")
            terfi = False
            while proc.poll() is None:
                time.sleep(1)
                calisma = time.time() - t0
                if calisma >= 120 and not terfi:
                    terfi = True
                    (veri_klasoru() / "yama_bekleyen.json").unlink(missing_ok=True)   # yama sınandı, kalıcı
                    try:
                        (veri_klasoru() / "yedek").mkdir(parents=True, exist_ok=True)
                        kod_zip(veri_klasoru() / "yedek" / "iyi_bilinen.zip")
                    except OSError:
                        pass
                yas = kalp_yasi()
                if calisma > 90 and yas is not None and yas > 180:
                    gun("Kalp atışı durdu (ajan takıldı); süreç yeniden başlatılıyor")
                    gunluge_yaz("Ajan takıldı (kalp atışı yok); yeniden başlatıldı", "hata")
                    proc.kill()
                    break
            rc = proc.wait()
            calisma = time.time() - t0
            if rc == 0:
                gun("Ajan normal şekilde kapandı")
                return 0
            if rc == 75:
                gun("Ajan yama sonrası yeniden başlatma istedi")
                continue
            gun(f"Ajan çöktü (çıkış kodu {rc}, {calisma:.0f} sn sonra)")
            gunluge_yaz(f"Ajan süreci çöktü (kod {rc}, {calisma:.0f} sn)", "hata")
            simdi = time.time()
            cokmeler = [c for c in cokmeler if simdi - c < 300] + [simdi]
            if calisma < YAMA_PENCERESI and yama_geri_al():
                continue
            if len(cokmeler) >= 5:
                iyi_bilinene_don()
                cokmeler.clear()
                time.sleep(30)
                continue
            time.sleep(min(60, 2 ** len(cokmeler)))
    except KeyboardInterrupt:
        gun("Kapatılıyor... (ajan güvenle durduruluyor)")
        if proc and proc.poll() is None:
            try:
                proc.wait(timeout=25)
            except subprocess.TimeoutExpired:
                proc.terminate()
        return 0


if __name__ == "__main__":
    sys.exit(ana())
