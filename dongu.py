"""Otonom ana döngü.

AÇIKLAMA (diğer yapay zekalar için):
  Ajan iş kuyruğunu (depo.sira) tüketir. Her görev türü bir işleyicidir:
    rubrik -> planla -> arama -> ogren -> (damit | dusun) -> sinav -> (izin) -> rubrik genişlemesi
  * Kuyruk = kontrol noktası: çökme/yeniden başlatmadan sonra 'yapiliyor' görevler 'bekliyor'a döner,
    ajan KALDIĞI YERDEN sürer.
  * Her görev try/except içinde çalışır; hata onarim.hata_isle'ye gider (öğrenen eylem seçimi, atlama,
    alternatif sorgu, çözülemeyen hatayı araştırma konusuna çevirme).
  * Planlayıcı yalnızca bir konunun kuyruğu boşaldığında yeni iş üretir.
  * Çıkış kodu: 0 = normal, 75 = yama sonrası yeniden başlatma isteği (baslat.py yeniden açar).
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time

from . import ag, ayar, gelistir, gunluk, ilerleme, kaynaklar, ogrenme, onarim, strateji, yedek
from .depo import Depo
from .llm import LLMHata, LLMLimit, LLMYok, llm as global_llm

TOHUM_KONU = ("Öğrenen ve öğrendiğini daha derin düşünmek için kullanan yapay zekâ sistemleri (metakognisyon)",
              "Yansıtıcı ajanlar (Reflexion, Self-Refine), öz-eleştiri ve metakognisyon, ajan bellek mimarileri, "
              "bilgiyi koda/beceriye dönüştüren sistemler (Voyager benzeri), kendi kendini geliştiren ajanlar, bilgi "
              "damıtma. Makaleleri, siteleri ve kodları incele; bulduğunu kullan, eleştir, daha iyisini ara.")


_EKLENTI_KOSUCU = """
import json, runpy, sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
except Exception:
    pass
ctx = json.loads(sys.stdin.read())
g = runpy.run_path(sys.argv[1], run_name="dusunme_eklentisi")
sys.stdout.write("\\n@@SONUC@@" + json.dumps(g["sonraki_adim"](ctx), ensure_ascii=False))
"""


class KaynakHatasi(ag.AgHata):
    def __init__(self, mesaj, kaynak=None):
        super().__init__(mesaj)
        self.kaynak = kaynak


class _YokLLM:
    """Görev için LLM'in kapatıldığı (llm_atla) durumda sezgisel yollara düşürmek için."""
    def hazir(self):
        return False


class Ajan:
    def __init__(self, depo=None, llm=None):
        ayar.yukle()
        self.depo = depo or Depo()
        self.llm = llm or global_llm
        self.durak = threading.Event()
        self.baslangic = time.time()
        self.aktif = {"gorev": None, "konu": None, "ts": 0}
        self.duraklat = False
        self.parti_sayaci, self.ilerleme_gecmisi, self.elestiriler, self.son_parti = {}, {}, {}, {}
        self.hesaplar = {}
        self.ardisik_hata = 0
        self._kilit = threading.RLock()
        self.sistem_hatalari = 0
        self.hizlandir = False   # testler: bekleme yok
        self._gel_son = 0.0

    # ------------------------------------------------------------------ hazırlık
    def hazirlan(self):
        if not self.depo.saglam_mi():
            gunluk.yaz("hata", "ajan", "Açılışta veritabanı bozuk görünüyor, yedekten dönülüyor")
            if yedek.db_geri_yukle(self.depo):
                ogrenme.bilgi_klasorunu_yenile(self.depo)
        n = self.depo.sira_yarimlari_sifirla()
        if n:
            gunluk.yaz("onarim", "ajan", f"Yarım kalan {n} görev bulundu; kaldığı yerden sürdürülecek")
        if not self.depo.konular():
            self.depo.konu_ekle(TOHUM_KONU[0], TOHUM_KONU[1], oncelik=2.0, kaynak_tur="tohum")
            gunluk.yaz("sistem", "ajan", "İlk araştırma konusu eklendi: öğrenen/yansıtan sistemler (metakognisyon)")
        ilk_calisma = self.depo.meta_al("ilk_calisma")
        if not ilk_calisma:
            self.depo.meta_koy("ilk_calisma", time.time())
        gunluk.yaz("sistem", "ajan", f"Ajan başladı. LLM: {self.llm.saglayici()}; kaynaklar: {', '.join(kaynaklar.etkin())}")
        if self.llm.saglayici() == "yok":
            gunluk.yaz("uyari", "ajan", "LLM anahtarı bulunamadı: sezgisel (düşük kalite) modda çalışılıyor. "
                                         ".env dosyasına GEMINI_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY ekleyin.")

    # ------------------------------------------------------------------ eklenti
    def eklenti_calistir(self, ctx):
        """eklentiler/dusunme.py -> sonraki_adim(ctx). AYRI SÜREÇTE, süre ve bellek sınırlı çalışır:
        sonsuz döngü / bellek bombası / çökme ajanı etkilemez, süreç öldürülür. 3 ardışık hatada devre dışı kalır."""
        yol = ayar.EKLENTI / "dusunme.py"
        if not yol.exists():
            return None
        try:
            env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP") if k in os.environ}
            env["PYTHONIOENCODING"] = "utf-8"
            p = subprocess.run([sys.executable, "-I", "-c", _EKLENTI_KOSUCU, str(yol)], input=json.dumps(ctx, ensure_ascii=False),
                               capture_output=True, text=True, encoding="utf-8", timeout=6, env=env, cwd=str(ayar.VERI))
            if p.returncode != 0:
                raise RuntimeError((p.stderr.strip().splitlines() or [f"çıkış kodu {p.returncode}"])[-1][:200])
            if "@@SONUC@@" not in p.stdout:
                raise RuntimeError("eklenti sonuç döndürmedi")
            v = json.loads(p.stdout.split("@@SONUC@@", 1)[1])
            self.depo.meta_koy("eklenti_hata", 0)
            if not isinstance(v, dict):
                return None
            sorgular = [str(x)[:150] for x in (v.get("ek_sorgular") or []) if str(x).strip()][:5]
            return {"ek_sorgular": sorgular, "not": str(v.get("not", ""))[:300]}
        except Exception as e:  # noqa: BLE001 - eklenti ajanı çökertemez (zaman aşımı dahil)
            n = int(self.depo.meta_al("eklenti_hata", 0)) + 1
            self.depo.meta_koy("eklenti_hata", n)
            gunluk.yaz("hata", "eklenti", f"Eklenti hatası ({n}/3): {type(e).__name__}: {str(e)[:150]}")
            if n >= 3 and yol.exists():
                try:
                    yol.replace(yol.with_suffix(".py.devre"))
                    gunluk.yaz("onarim", "eklenti", "Eklenti 3 kez hata verdi, devre dışı bırakıldı (dusunme.py.devre)")
                    self.depo.meta_koy("eklenti_hata", 0)
                except OSError:
                    pass
            return None

    # ------------------------------------------------------------------ yardımcılar
    def _llm(self, veri):
        return _YokLLM() if veri.get("llm_atla") else self.llm

    def _rubrik(self, konu):
        try:
            return json.loads(konu["rubrik"]) if konu.get("rubrik") else []
        except ValueError:
            return []

    def ilerleme_guncelle(self, konu_id):
        k = self.depo.konu(konu_id)
        if not k:
            return None
        rb = self._rubrik(k)
        if not rb:
            return None
        hesap = ilerleme.hesapla(rb, self.depo.kartlar(konu_id))
        yeni = ilerleme.sicak_ilerleme(k["ilerleme"], hesap["ilerleme"])
        if yeni != k["ilerleme"]:
            self.depo.konu_guncelle(konu_id, ilerleme=yeni)
            if int(yeni // 10) > int(k["ilerleme"] // 10):
                gunluk.yaz("ogrenme", "ilerleme", f"'{k['ad'][:60]}' şarj barı %{yeni:.0f}", konu=konu_id, ilerleme=yeni)
        hesap["ilerleme"] = yeni
        self.hesaplar[konu_id] = hesap
        self.ilerleme_gecmisi.setdefault(konu_id, []).append(yeni)
        self.ilerleme_gecmisi[konu_id] = self.ilerleme_gecmisi[konu_id][-12:]
        return hesap

    def _sira(self, konu_id, tur, veri=None, oncelik=0, tekil=True):
        return self.depo.sira_ekle(konu_id, tur, veri or {}, oncelik=oncelik, tekil=tekil)

    def _arama_ekle(self, kid, sorgu, aspect, dil="en", derinlik=1, oncelik=4, kaynak_listesi=None, tur="diger"):
        """Takip aramaları (eleştiri/eklenti/yansıtma kaynaklı) kuyruğu şişirmesin: konu başına en çok 10 bekleyen arama."""
        if self.depo.sira_say(kid, tur="arama") >= 10:
            return False
        self.depo.sira_ekle(kid, "arama", {"sorgu": sorgu, "dil": dil, "aspect": aspect, "derinlik": derinlik, "tur": tur,
                                           "kaynaklar": kaynak_listesi or ogrenme._varsayilan_kaynaklar("", dil)},
                            oncelik=oncelik, tekil=True)
        return True

    def _gelistirme_baslat(self):
        """Geliştirme KENDİ iş parçacığında çalışır: uzun ölçümler/LLM bekleyişleri araştırma döngüsünü ve arayüz
        düğmelerini (duraklat/sil) asla bekletmez."""
        def dongu():
            while not self.durak.is_set():
                try:
                    yapildi = False if self.duraklat else self._gelistirme_adimi()
                except Exception as e:  # noqa: BLE001
                    gunluk.yaz("hata", "gelistir", f"Geliştirme iş parçacığı hatası: {type(e).__name__}: {e}")
                    yapildi = False
                self.durak.wait(2.0 if yapildi else 5.0)
        threading.Thread(target=dongu, daemon=True, name="gelistirme").start()

    def _gelistirme_adimi(self):
        """Otonom Geliştirme: araştırma işleriyle dönüşümlü, en çok `gelistirme.aralik` sn'de bir tur (LLM kotası doluysa atlanır)."""
        try:
            if not ayar.al("gelistirme.etkin", True) or time.time() - self._gel_son < float(ayar.al("gelistirme.aralik", 30)):
                return False
            p = gelistir.siradaki()
            if p is None:
                return False
            ilk = p["puan"] is None
            if not ilk and (not self.llm.hazir() or self.llm.kota_dolu()):
                return False
            self._gel_son = time.time()
            gelistir.adim(p, self.llm, self.depo)
            return True
        except (LLMLimit, LLMYok) as e:
            self._gel_son = time.time() + 120
            gunluk.yaz("uyari", "gelistir", f"LLM şu an kullanılamıyor, geliştirme bekliyor: {str(e)[:100]}")
            return False
        except Exception as e:  # noqa: BLE001 - geliştirme hatası araştırmayı durdurmaz
            self._gel_son = time.time() + 60
            gunluk.yaz("hata", "gelistir", f"Geliştirme adımı çöktü: {type(e).__name__}: {e}", imza=gunluk.imza(e))
            return False

    def _verim_sirasi(self, kaynak, kid):
        try:
            return strateji.kaynak_sirasi_mi(self.depo, kaynak, kid)
        except Exception:
            return True

    def _verim_sayi(self, kaynak, kid, taban):
        try:
            return strateji.kaynak_sayisi(self.depo, kaynak, kid, taban)
        except Exception:
            return taban

    def _verim_icgoru(self, kid):
        try:
            return strateji.icgoru(self.depo, kid)
        except Exception:
            return []

    def _verim_tablo(self):
        try:
            return strateji.tablo(self.depo)
        except Exception:
            return {"kaynak": [], "tur": []}

    def tetikle(self, kid):
        """Kilometre taşları (kuyruk boşalmasını beklemeden): seviye tamamlandı -> damıt + sına; kart birikti -> damıt."""
        d = self.depo
        k = d.konu(kid)
        hesap = self.hesaplar.get(kid)
        if not k or k["durum"] != "aktif" or not hesap:
            return
        seviye = max(a["seviye"] for a in self._rubrik(k))
        unsq = d.kart_sayisi(kid, True)
        if ilerleme.seviye_tamam_mi(None, hesap, seviye):
            n = d.sira_iptal(kid, ("arama", "ogren", "planla", "dusun"))
            if unsq >= 4:
                self._sira(kid, "damit", {}, 9)
            self._sira(kid, "sinav", {"seviye": seviye}, 8)
            gunluk.yaz("ogrenme", "ilerleme", f"'{k['ad'][:50]}': seviye {seviye} dolu (bar %{k['ilerleme']:.0f}); "
                                              f"öz-sınav planlandı", konu=kid)
        elif unsq >= max(int(ayar.al("dongu.damit_esik", 12)), int(d.meta_al(f"damit_sonraki:{kid}", 0))):
            self._sira(kid, "damit", {}, 6)

    # ------------------------------------------------------------------ planlayıcı
    def planla_hepsi(self):
        d, cfg_esik = self.depo, int(ayar.al("dongu.damit_esik", 12))
        for k in d.konular():
            kid = k["id"]
            if d.sira_say(kid) > 0 or d.sira_say(kid, durum="yapiliyor") > 0:
                continue
            if k["durum"] == "yeterli":
                if time.time() - float(d.meta_al(f"yenile:{kid}", 0)) > 86400:
                    d.meta_koy(f"yenile:{kid}", time.time())
                    self._sira(kid, "planla", {"ipucu": ["güncel gelişmeler", "recent advances 2026"], "yenile": True}, 1)
                continue
            if k["durum"] != "aktif":
                continue
            if not k["rubrik"]:
                self._sira(kid, "rubrik", {}, 10)
                continue
            hesap = self.ilerleme_guncelle(kid)
            seviye = max(a["seviye"] for a in self._rubrik(k))
            if hesap and ilerleme.seviye_tamam_mi(None, hesap, seviye):
                self._sira(kid, "sinav", {"seviye": seviye}, 8)
                continue
            if d.kart_sayisi(kid, True) >= max(cfg_esik, int(d.meta_al(f"damit_sonraki:{kid}", 0))):
                self._sira(kid, "damit", {}, 6)
            self._sira(kid, "planla", {}, 3)

    def onaylari_isle(self):
        d = self.depo
        for durum in ("onay", "red"):
            for o in d.onaylar(durum):
                k = d.konu(o["konu_id"]) if o["konu_id"] else None
                if o["tur"] == "sinir_asimi" and k:
                    if durum == "onay":
                        rb = self._rubrik(k)
                        hesap = self.hesaplar.get(k["id"]) or self.ilerleme_guncelle(k["id"]) or {"zayif": []}
                        try:
                            yeni = ogrenme.rubrik_genislet(d, self._llm({}), k, rb, hesap, o["veri"])
                        except LLMHata as e:
                            gunluk.yaz("hata", "onay", f"Genişletme başarısız ({e}); sezgisel yol deneniyor")
                            yeni = ogrenme.rubrik_genislet(d, _YokLLM(), k, rb, hesap, o["veri"])
                        seviye = max(a["seviye"] for a in yeni)
                        d.konu_guncelle(k["id"], rubrik=json.dumps(rb + yeni, ensure_ascii=False), seviye=seviye,
                                        durum="aktif")
                        gunluk.yaz("ogrenme", "onay", f"İzin verildi: '{k['ad'][:50]}' sınırı aşıyor "
                                                       f"(seviye {seviye}, +{len(yeni)} alt başlık)", konu=k["id"])
                        self.ilerleme_guncelle(k["id"])
                    else:
                        d.konu_guncelle(k["id"], durum="yeterli")
                        gunluk.yaz("bilgi", "onay", f"İzin reddedildi: '{k['ad'][:50]}' mevcut sınırda kalacak", konu=k["id"])
                d.onay_durum(o["id"], f"{durum}_isledi")

    # ------------------------------------------------------------------ görev işleyicileri
    def g_rubrik(self, g):
        k = self.depo.konu(g["konu_id"])
        if not k or k["rubrik"]:
            return
        rb = ogrenme.rubrik_kur(self.depo, self._llm(g["veri"]), k)
        self.depo.konu_guncelle(k["id"], rubrik=json.dumps(rb, ensure_ascii=False))
        ogrenme.bilgi_yaz(self.depo, k)

    def g_planla(self, g):
        k = self.depo.konu(g["konu_id"])
        if not k or not k["rubrik"]:
            return
        rb = self._rubrik(k)
        hesap = self.hesaplar.get(k["id"]) or self.ilerleme_guncelle(k["id"])
        llm = self._llm(g["veri"])
        n = 0
        for s in ogrenme.sorgu_uret(self.depo, llm, k, rb, hesap, sayi=4, ipucu=g["veri"].get("ipucu")):
            s["derinlik"] = 0
            self.depo.sira_ekle(k["id"], "arama", s, oncelik=3, tekil=True)
            n += 1
        for q in g["veri"].get("ek_sorgular", []):
            aspect = (hesap["zayif"] or [rb[0]["id"]])[0]
            n += 1 if self._arama_ekle(k["id"], q, aspect, derinlik=0, tur="eklenti") else 0
        if n:
            gunluk.yaz("bilgi", "planla", f"'{k['ad'][:50]}': {n} yeni arama planlandı", konu=k["id"])

    def g_arama(self, g):
        k = self.depo.konu(g["konu_id"])
        v = g["veri"]
        if not k:
            return
        sayi = int(ayar.al("dongu.sorgu_basina_sonuc", 10))
        bulunan, hatalar, kullanilan = {}, [], []
        isler, geri, vgeri = [], [], []
        tur = v.get("tur") or "diger"
        kaynak_listesi = list(v.get("kaynaklar") or [])
        for kaynak in kaynak_listesi:
            host = kaynaklar.host_adi(kaynak, v.get("dil", "en"))
            if not ag.host_acik_mi("https://" + host + "/"):
                hatalar.append((kaynak, ag.AgAtla(f"{kaynak} atlanıyor")))
            elif not ayar.SAHTE and not ag.sirasi_mi(host):
                geri.append(kaynak)   # yavaş/engelli: arka plana alındı, arada bir yoklanır
            elif not ayar.SAHTE and not self._verim_sirasi(kaynak, k["id"]):
                vgeri.append(kaynak)   # ölçülen verimi çok düşük: arka plan (arada yoklanır)
            else:
                n_k = self._verim_sayi(kaynak, k["id"], sayi)
                isler.append((kaynak, (lambda kk=kaynak, nn=n_k: kaynaklar.ara(kk, v["sorgu"], nn, v.get("dil", "en")))))
        while len(isler) < 2 and vgeri:   # her aramada en az 2 kaynak çalışsın
            kk = vgeri.pop(0)
            isler.append((kk, (lambda kk=kk: kaynaklar.ara(kk, v["sorgu"], sayi, v.get("dil", "en")))))
        if vgeri:
            gunluk.yaz("bilgi", "arama", f"Düşük verimli kaynaklar bu aramada atlandı: {', '.join(vgeri)}", konu=k["id"])
            geri += vgeri
        if not isler and geri:   # hepsi arka plandaysa araştırma durmasın: en az birini zorla dene
            kk = geri.pop(0)
            isler.append((kk, (lambda kk=kk: kaynaklar.ara(kk, v["sorgu"], sayi, v.get("dil", "en")))))
        if geri:
            gunluk.yaz("bilgi", "arama", f"Arka plana alınan kaynaklar (yavaş/engelli): {', '.join(geri)}", konu=k["id"])
        t0, surel = time.time(), []
        sonuclar = kaynaklar.paralel(isler, butce=45)   # kaynaklar aynı anda sorgulanır (eskiden sırayla: dakikalar sürebiliyordu)
        for kaynak, _ in isler:
            sonuc, hata, sn = sonuclar[kaynak]
            surel.append(f"{kaynak} {sn:.0f}sn")
            if hata is None:
                for o in sonuc:
                    bulunan.setdefault(o["url"], o)
                kullanilan.append(kaynak)
            elif isinstance(hata, (ag.AgHata, ag.AgAtla)):
                hatalar.append((kaynak, hata))
                gunluk.yaz("uyari", "arama", f"{kaynak} başarısız ({str(hata)[:90]}); diğer kaynaklarla sürülüyor")
            else:
                raise hata
        gunluk.yaz("bilgi", "arama", f"Arama {time.time() - t0:.0f} sn sürdü ({', '.join(surel)})", konu=k["id"])
        if not bulunan and hatalar and len(hatalar) + len(geri) == len(kaynak_listesi):
            raise KaynakHatasi(f"tüm kaynaklar başarısız: {hatalar[0][1]}", hatalar[0][0])
        yeni = [o for o in bulunan.values() if not self.depo.kaynak_goruldu(k["id"], o["url"])]
        try:   # hangi kaynak bu aramada kaç YENİ url getirdi
            yeni_url = set(o["url"] for o in yeni)
            strateji.kaydet_arama(self.depo, k["id"], {kk: sum(1 for o in (sonuclar[kk][0] or []) if o["url"] in yeni_url)
                                                    for kk in kullanilan}, tur)
        except Exception as e:
            gunluk.yaz("uyari", "verim", f"arama verimi kaydedilemedi: {e}")
        for o in yeni:
            o["sorgu_turu"] = tur
        if not yeni:
            n = onarim.bos_sonuc(self.depo, self.llm, g)
            gunluk.yaz("bilgi", "arama", f"'{v['sorgu']}': yeni kaynak yok ({len(bulunan)} sonuç görülmüştü)"
                       + (f"; {n} alternatif ifade denenecek" if n else ""))
            return
        parti = int(v.get("parti", ayar.al("dongu.parti", 4)))
        yeni.sort(key=lambda o: (o["tur"] != "makale", -o.get("atif", 0)))
        for i in range(0, len(yeni), parti):
            self.depo.sira_ekle(k["id"], "ogren", {"ogeler": yeni[i:i + parti], "aspect": v.get("aspect"),
                                                   "sorgu": v["sorgu"], "parti": parti}, oncelik=5)
        gunluk.yaz("bilgi", "arama", f"'{v['sorgu']}': {len(yeni)} yeni kaynak bulundu ({', '.join(kullanilan)})",
                   konu=k["id"])

    def g_ogren(self, g):
        k = self.depo.konu(g["konu_id"])
        v = g["veri"]
        if not k or not k["rubrik"]:
            return
        rb = self._rubrik(k)
        s = ogrenme.ogren_toplu(self.depo, self._llm(v), k, rb, v.get("ogeler", []), v.get("aspect"))
        kid = k["id"]
        try:
            strateji.kaydet_ogeler(self.depo, kid, s.get("ogeler"))
        except Exception as e:
            gunluk.yaz("uyari", "verim", f"verim kaydedilemedi: {e}")
        gunluk.yaz("ogrenme", "ogren",
                   f"'{k['ad'][:45]}': {s['yeni']} yeni bilgi, {s['tekrar']} tekrar, {s['elenen']} elendi"
                   + (" (sezgisel)" if s["sezgisel"] else "")
                   + (f"; {s['tam_metin']} makale tam metinle" if s.get("tam_metin") else ""), konu=kid)
        self.son_parti[kid] = (self.son_parti.get(kid, []) + [s["yeni"]])[-8:]
        self.elestiriler[kid] = (self.elestiriler.get(kid, []) + s["elestiriler"])[-20:]
        for q in s["daha_iyi"][:2]:   # eleştirmenin önerdiği daha iyi aramalar
            self._arama_ekle(kid, q, v.get("aspect") or rb[0]["id"], tur="elestiri")
        hesap = self.ilerleme_guncelle(kid)
        self.parti_sayaci[kid] = self.parti_sayaci.get(kid, 0) + 1
        ctx = {"konu": k["ad"], "ilerleme": hesap["ilerleme"], "son_ilerlemeler": self.ilerleme_gecmisi.get(kid, []),
               "zayif": [a["ad"] for a in rb if a["id"] in set(hesap["zayif"][:3])],
               "elestiriler": self.elestiriler.get(kid, []), "son_parti_kartlari": self.son_parti.get(kid, []),
               "verim_icgoruleri": self._verim_icgoru(kid)}
        e = self.eklenti_calistir(ctx)
        if e and e["ek_sorgular"]:
            gunluk.yaz("ogrenme", "eklenti", f"Yansıtma stratejisi: {e['not'] or 'ek aramalar'}", konu=kid)
            for q in e["ek_sorgular"][:3]:
                self._arama_ekle(kid, q, (hesap["zayif"] or [rb[0]["id"]])[0], tur="eklenti")
        if self.parti_sayaci[kid] % int(ayar.al("dongu.dusun_aralik", 4)) == 0:
            self._sira(kid, "dusun", {}, 6)
        self.tetikle(kid)

    def g_damit(self, g):
        k = self.depo.konu(g["konu_id"])
        if not k or not k["rubrik"]:
            return
        sonuc = ogrenme.damit(self.depo, self._llm(g["veri"]), k, self._rubrik(k))
        if sonuc is None:
            n = self.depo.kart_sayisi(k["id"], True)
            self.depo.meta_koy(f"damit_sonraki:{k['id']}", n + 6)
        else:
            self.depo.meta_koy(f"damit_sonraki:{k['id']}", 0)
            if time.time() - float(self.depo.meta_al("damit_yedek", 0)) > 300:
                self.depo.meta_koy("damit_yedek", time.time())
                yedek.db_yedekle(self.depo, "damit")

    def g_sinav(self, g):
        k = self.depo.konu(g["konu_id"])
        if not k or not k["rubrik"] or k["durum"] != "aktif":
            return
        rb = self._rubrik(k)
        s = ogrenme.sinav(self.depo, self._llm(g["veri"]), k, rb)
        if s is None:
            self.depo.konu_guncelle(k["id"], durum="yeterli")
            gunluk.yaz("uyari", "sinav", f"'{k['ad'][:50]}' %{k['ilerleme']:.0f}: LLM olmadığı için öz-sınav yapılamadı; "
                                         f"konu 'yeterli' sayıldı", konu=k["id"])
            return
        self.depo.konu_guncelle(k["id"], son_sinav=s["puan"], sinav_ts=time.time())
        if s["puan"] >= 0.75:
            self.depo.konu_guncelle(k["id"], durum="yeterli")
            gunluk.yaz("ogrenme", "sinav", f"'{k['ad'][:50]}' öz-sınavı geçti (puan {s['puan']:.2f}); konu yeterli", konu=k["id"])
            return
        mesaj = (f"'{k['ad'][:60]}' şarj barı %{k['ilerleme']:.0f} oldu ama kendi sınavımda yalnızca "
                 f"{s['puan'] * 100:.0f}/100 aldım. Daha derin alt başlıklar ekleyip bar sınırını aşmak için izin istiyorum.")
        oid = self.depo.onay_ekle("sinir_asimi", k["id"], mesaj, {"puan": s["puan"], "zayif": s["zayif"], "notlar": s["notlar"]})
        self.depo.konu_guncelle(k["id"], durum="izin_bekliyor")
        gunluk.yaz("ogrenme", "sinav", f"Öz-sınav puanı {s['puan']:.2f}: sınır aşımı için kullanıcıdan izin isteniyor", konu=k["id"])
        if k["otomatik_asim"] or ayar.al("guvenlik.otomatik_asim_izni", False):
            self.depo.onay_karar(oid, True)
            gunluk.yaz("bilgi", "onay", "Otomatik izin ayarı açık: sınır aşımı onaylandı", konu=k["id"])

    def g_dusun(self, g):
        k = self.depo.konu(g["konu_id"])
        if not k or not k["rubrik"]:
            return
        rb = self._rubrik(k)
        hesap = self.hesaplar.get(k["id"]) or self.ilerleme_guncelle(k["id"])
        r = ogrenme.dusun(self.depo, self._llm(g["veri"]), k, rb, hesap, self.elestiriler.get(k["id"], []))
        gunluk.yaz("ogrenme", "dusun", r["yansima"][:300], konu=k["id"])
        for q in r["sonraki_sorgular"]:
            self._arama_ekle(k["id"], q, (hesap["zayif"] or [rb[0]["id"]])[0], tur="dusunme")
        ogrenme.bilgi_yaz(self.depo, k)

    ISLEYICILER = {"rubrik": "g_rubrik", "planla": "g_planla", "arama": "g_arama", "ogren": "g_ogren",
                   "damit": "g_damit", "sinav": "g_sinav", "dusun": "g_dusun"}

    # ------------------------------------------------------------------ ana adım
    def adim(self):
        """Bir döngü adımı. True: iş yapıldı, False: boşta."""
        d = self.depo
        self.onaylari_isle()
        self.planla_hepsi()
        aktif = {k["id"] for k in d.konular() if k["durum"] in ("aktif", "yeterli")}
        g = d.sira_sonraki(aktif_konular=aktif)
        if g is None:
            self.aktif.update(gorev=None, konu=None)
            self.bakim_gorevleri()
            return False
        k = d.konu(g["konu_id"]) if g["konu_id"] else None
        self.aktif.update(gorev=g["tur"], konu=(k or {}).get("ad"), ts=time.time())
        isleyici = getattr(self, self.ISLEYICILER.get(g["tur"], ""), None)
        if isleyici is None:
            d.sira_bitir(g["id"], "atlandi", "bilinmeyen görev türü")
            return True
        try:
            isleyici(g)
            onarim.basarili(d, g)
            d.sira_bitir(g["id"], "bitti")
            self.ardisik_hata = 0
        except Exception as e:  # noqa: BLE001 - tek görev hatası döngüyü durdurmaz
            ctx = {"kaynak": getattr(e, "kaynak", None)}
            try:
                onarim.hata_isle(d, self.llm, g, e, ctx)
            except Exception as e2:  # noqa: BLE001
                gunluk.yaz("hata", "ajan", f"hata_isle bile çöktü: {type(e2).__name__}: {e2}")
                d.sira_bitir(g["id"], "atlandi", f"hata işleyici çöktü: {e2}")
            self.sistem_hatalari += 1
        finally:
            self.aktif.update(gorev=None, konu=None)
        return True

    def bakim_gorevleri(self):
        onarim.onleyici(self.depo)
        simdi = time.time()
        if simdi - float(self.depo.meta_al("sorun_kontrol", 0)) > 1800:
            self.depo.meta_koy("sorun_kontrol", simdi)
            onarim.sorun_konularini_degerlendir(self.depo, self.llm)
            onarim.eklenti_iyilestir(self.depo, self.llm)

    # ------------------------------------------------------------------ çalıştırma
    def calistir(self):
        self.hazirlan()
        self._kalp_baslat()
        self._gelistirme_baslat()
        while not self.durak.is_set() and not onarim.YENIDEN_BASLAT.is_set():
            try:
                if self.duraklat:
                    self.durak.wait(1)
                    continue
                is_yapildi = self.adim()
                self.ardisik_hata = 0
                bekle = float(ayar.al("dongu.adim_bekleme", 2.0)) if is_yapildi else 10.0
                if self.hizlandir:
                    bekle = 0.01
                self.durak.wait(bekle)
            except Exception as e:  # noqa: BLE001 - döngü dış katman koruması
                self.ardisik_hata += 1
                gunluk.yaz("hata", "ajan", f"Döngü hatası ({self.ardisik_hata}): {type(e).__name__}: {e}", imza=gunluk.imza(e))
                if self.ardisik_hata >= 10:
                    gunluk.yaz("hata", "ajan", "Art arda 10 döngü hatası: başlatıcı yeniden başlatacak")
                    return 1
                self.durak.wait(min(60, 2 ** self.ardisik_hata))
        if onarim.YENIDEN_BASLAT.is_set():
            gunluk.yaz("sistem", "ajan", "Yama sonrası yeniden başlatma isteniyor")
            return 75
        return 0

    def _kalp_baslat(self):
        def kalp():
            if os.name == "nt" and ayar.al("uyku_engelle", True):
                try:
                    import ctypes
                    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
                except Exception:  # noqa: BLE001
                    pass
            while not self.durak.is_set():
                try:
                    tmp = ayar.KALP_YOLU.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"ts": time.time(), "pid": os.getpid(), "saglikli": True,
                                               "gorev": self.aktif.get("gorev"), "baslangic": self.baslangic}), encoding="utf-8")
                    os.replace(tmp, ayar.KALP_YOLU)
                except OSError:
                    pass
                self.durak.wait(3)
        threading.Thread(target=kalp, daemon=True, name="kalp").start()

    # ------------------------------------------------------------------ arayüz için
    def konu_ozeti(self, k):
        d = self.depo
        rb = self._rubrik(k)
        hesap = self.hesaplar.get(k["id"])
        return {"id": k["id"], "ad": k["ad"], "durum": k["durum"], "ilerleme": k["ilerleme"], "seviye": k["seviye"],
                "kart": d.kart_sayisi(k["id"]), "kaynak": d.kaynak_sayisi(k["id"]), "kod": len(d.kod_listesi(k["id"])),
                "son_sinav": k["son_sinav"], "otomatik_asim": bool(k["otomatik_asim"]), "tur": k["kaynak_tur"],
                "alt_sayisi": len(rb), "bekleyen": d.sira_say(k["id"]),
                "son_dusunce": (d.dusunceler(k["id"], 1) or [{}])[0].get("metin"),
                "calisiyor": self.aktif.get("konu") == k["ad"], "zayif": (hesap or {}).get("zayif", [])[:3]}

    def durum(self):
        d = self.depo
        ders = d.ders_ozet() or {}
        return {"konular": [self.konu_ozeti(k) for k in d.konular()],
                "onaylar": d.onaylar(), "aktif": dict(self.aktif), "duraklat": self.duraklat,
                "sistem": {"calisma_sn": int(time.time() - self.baslangic), "llm": self.llm.kullanim(),
                           "yedek": yedek.durum(), "hafiza_kb": d.boyut_bayt() // 1024,
                           "hata_sayisi": self.sistem_hatalari, "ogrenilen_cozum": ders.get("imza", 0),
                           "cozum_basari": ders.get("basari", 0), "cozum_basarisiz": ders.get("basarisiz", 0),
                           "atlanan_hostlar": ag.host_durumlari(), "kaynak_saglik": ag.saglik(), "verim": self._verim_tablo(), "gelistirme": gelistir.ozet_liste(), "bekleyen_gorev": d.sira_say(),
                           "kaynaklar": kaynaklar.etkin(), "demo": ayar.SAHTE}}

    def konu_detay(self, kid):
        d = self.depo
        k = d.konu(kid)
        if not k:
            return None
        rb = self._rubrik(k)
        hesap = ilerleme.hesapla(rb, d.kartlar(kid)) if rb else {"alt": [], "zayif": []}
        return {"ozet": self.konu_ozeti(k), "alt": hesap["alt"], "kodlar": d.kod_listesi(kid),
                "dusunceler": d.dusunceler(kid, 6), "kaynaklar": d.kaynaklar(kid, 15),
                "kartlar": [{"baslik": c["baslik"], "ozet": c["ozet"][:200], "kalite": c["kalite"]}
                            for c in d.kartlar(kid, limit=8)],
                "aciklama": k["aciklama"]}


def ana(port=None, tarayici=True):
    """İşlem girişi: ajan + web arayüzü. Çıkış kodu baslat.py'ye döner."""
    ayar.env_oku()
    ayar.yukle()
    from . import sunucu
    ajan = Ajan()

    def durdur(*_):
        ajan.durak.set()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(s, durdur)
        except (ValueError, OSError):
            pass
    sunucu.baslat(ajan, port or int(ayar.al("sunucu.port", 8765)), tarayici=tarayici)
    kod = ajan.calistir()
    sunucu.durdur()
    ajan.depo.bakim()
    return kod
