"""LLM bağlayıcısı: Gemini / Anthropic / OpenAI-uyumlu (Ollama dahil) / sahte.

AÇIKLAMA:
  * `LLM.sor(istem, sistem, json_mod, maks_token)` düz metin döndürür.
  * `json_cikar(metin)` model çıktısından JSON'u sağlam şekilde ayıklar (kod çiti, açıklama, kesik JSON).
  * Saatlik çağrı limiti (ayar: llm.saatlik_limit) kullanım kotanızı korur; aşılırsa LLMLimit fırlatılır
    ve döngü LLM gerektirmeyen işlere geçer.
  * Kalıcı hata (401/403 anahtar hatası) -> sağlayıcı 10 dk "bozuk" sayılır, ajan sezgisel moda düşer.
  * Anahtarlar yalnızca ortam değişkeni / .env: GEMINI_API_KEY (veya GOOGLE_API_KEY), ANTHROPIC_API_KEY,
    OPENAI_API_KEY. Ollama için anahtar gerekmez.
"""
import collections
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from . import ayar, gunluk


class LLMHata(Exception):
    def __init__(self, mesaj, kalici=False):
        super().__init__(mesaj)
        self.kalici = kalici


class LLMLimit(LLMHata):
    """Kota/hız sınırı (429 veya saatlik limit). bekle: önerilen bekleme (sn); sifir_kota: bu model için kota hiç yok."""
    def __init__(self, mesaj, bekle=300, sifir_kota=False):
        super().__init__(mesaj)
        self.bekle = bekle
        self.sifir_kota = sifir_kota


class LLMYok(LLMHata):
    pass


def json_cikar(metin):
    """Model çıktısından ilk geçerli JSON nesnesini/dizisini döndürür; bulamazsa ValueError."""
    if metin is None:
        raise ValueError("boş cevap")
    t = metin.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        pass
    for acan, kapayan in (("{", "}"), ("[", "]")):
        bas = t.find(acan)
        while bas != -1:
            derinlik, ic_metin, kacis = 0, False, False
            for i in range(bas, len(t)):
                c = t[i]
                if ic_metin:
                    if kacis:
                        kacis = False
                    elif c == "\\":
                        kacis = True
                    elif c == '"':
                        ic_metin = False
                    continue
                if c == '"':
                    ic_metin = True
                elif c == acan:
                    derinlik += 1
                elif c == kapayan:
                    derinlik -= 1
                    if derinlik == 0:
                        try:
                            return json.loads(t[bas:i + 1])
                        except ValueError:
                            break
            bas = t.find(acan, bas + 1)
    raise ValueError("JSON bulunamadı")


def kod_cikar(metin):
    """Model çıktısındaki Python kodunu döndürür. Çit (```) varsa ilk açılıştan SON kapanışa kadarını alır;
    böylece kodun kendi içindeki ``` dizileri (ör. istem metinleri) kodu yarıda kesmez."""
    t = (metin or "").strip()
    m = re.search(r"```[a-zA-Z0-9_+-]*[ \t]*\n", t)
    if not m:
        return t + "\n"
    govde = t[m.end():]
    son = govde.rfind("\n```")
    if son != -1:
        govde = govde[:son]
    elif govde.rstrip().endswith("```"):
        govde = govde.rstrip()[:-3]
    return govde.strip("\n") + "\n"


def _limit_hatasi(govde, retry_after=None):
    """429 gövdesinden/başlığından bekleme süresini, günlük kotayı ve sıfır kotayı çıkarır."""
    govde = govde or ""
    bekle = 60.0
    m = re.search(r'retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', govde)
    m2 = re.search(r"try again in (?:(\d+)m)?\s*(?:(\d+(?:\.\d+)?)s)?", govde, re.I)
    if m:
        bekle = float(m.group(1))
    elif m2 and (m2.group(1) or m2.group(2)):
        bekle = 60.0 * float(m2.group(1) or 0) + float(m2.group(2) or 0)
    elif retry_after and str(retry_after).strip().isdigit():
        bekle = float(retry_after)
    if re.search(r"PerDay|per day|daily", govde, re.I):
        bekle = max(bekle, 1800.0)   # günlük kota: yarım saat sonra tekrar yokla
    sifir = bool(re.search(r"limit:\s*0\b", govde))
    kisa = re.sub(r"\s+", " ", govde)[:200]
    return LLMLimit(f"HTTP 429 kota/hız sınırı: {kisa}", bekle=bekle, sifir_kota=sifir)


class LLM:
    def __init__(self):
        self._kilit = threading.Lock()
        self._cagrilar = collections.deque()
        self._bozuk = {}          # saglayici -> bozuk_bitis_ts
        self._kota = {}           # saglayici -> kota_bekleme_bitis_ts (429: bu sürede HTTP isteği hiç atılmaz)
        self._ollama = (0.0, False)   # (ts, çalışıyor_mu): yerel model yoklaması 60 sn önbelleklenir
        self.son_saglayici = ""       # en son başarılı cevabı veren sağlayıcı
        self.sahte = None         # test için: callable(istem, sistem) -> str
        self.toplam_cagri = 0
        self.son_hata = ""

    # ---- sağlayıcı seçimi ----
    def _uyumlu(self, s):
        """OpenAI-uyumlu üçüncü taraf sağlayıcı ayarı (groq, openrouter, cerebras, mistral, ... kullanıcı da ekleyebilir)."""
        u = (ayar.al("llm.uyumlu", {}) or {}).get(s)
        return u if isinstance(u, dict) and u.get("taban") else None

    def _anahtar(self, s):
        if s == "gemini":
            return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if s == "anthropic":
            return os.environ.get("ANTHROPIC_API_KEY")
        if s == "openai":
            return os.environ.get("OPENAI_API_KEY")
        u = self._uyumlu(s)
        return os.environ.get(u.get("anahtar_env", "")) if u else None

    def _ollama_var_mi(self):
        if time.time() - self._ollama[0] < 60:
            return self._ollama[1]
        try:
            taban = ayar.al("llm.ollama_taban").replace("/v1", "")
            with urllib.request.urlopen(taban + "/api/tags", timeout=1.5):
                var = True
        except Exception:  # noqa: BLE001
            var = False
        self._ollama = (time.time(), var)
        return var

    def sira(self):
        """Denenecek sağlayıcı sırası: ayarlı sıra + ayarda tanımlı ama sırada olmayan uyumlu sağlayıcılar."""
        tercih = ayar.al("llm.saglayici", "auto")
        if tercih not in ("auto", None):
            return [tercih]
        sira = list(ayar.al("llm.sira", []) or ["gemini", "anthropic", "openai", "ollama"])
        sira += [k for k in (ayar.al("llm.uyumlu", {}) or {}) if k not in sira]
        return sira

    def adaylar(self):
        """Kullanıma hazır (anahtarı olan / yerel modeli çalışan, kalıcı bozuk olmayan) sağlayıcılar, öncelik sırasıyla.
        Kota beklemesindekiler de listede kalır (`sor` onları atlar)."""
        simdi, out = time.time(), []
        for s in self.sira():
            if s == "yok":
                break
            if self._bozuk.get(s, 0) > simdi:
                continue
            if s == "ollama":
                if self._ollama_var_mi():
                    out.append(s)
            elif self._anahtar(s):
                out.append(s)
        return out

    def saglayici(self):
        if self.sahte or ayar.SAHTE:
            return "sahte"
        simdi = time.time()
        a = self.adaylar()
        hazir = [s for s in a if self._kota.get(s, 0) <= simdi]
        return (hazir or a or ["yok"])[0]

    def kota_dolu(self):
        """Tüm kullanılabilir sağlayıcılar kota beklemesinde mi? (Doluysa çağıran taraf boşuna LLM'e gitmesin.)"""
        a = self.adaylar()
        return bool(a) and all(self._kota.get(s, 0) > time.time() for s in a)

    def hazir(self):
        return self.saglayici() != "yok"

    def kullanim(self):
        with self._kilit:
            simdi = time.time()
            while self._cagrilar and self._cagrilar[0] < simdi - 3600:
                self._cagrilar.popleft()
            son_saat = len(self._cagrilar)
        adaylar = self.adaylar()
        tablo = []
        for s in adaylar:
            kalan = max(0, round(self._kota.get(s, 0) - simdi))
            tablo.append({"ad": s, "durum": "kota" if kalan else "hazir", "bekle_sn": kalan})
        hepsi_dolu = bool(adaylar) and all(t["durum"] == "kota" for t in tablo)
        return {"saglayici": self.son_saglayici or self.saglayici(), "son_saat": son_saat,
                "limit": ayar.al("llm.saatlik_limit"), "toplam": self.toplam_cagri, "son_hata": self.son_hata,
                "kota_bekleme_sn": min(t["bekle_sn"] for t in tablo) if hepsi_dolu else 0,
                "saglayicilar": tablo}

    def _limit_kontrol(self):
        with self._kilit:
            simdi = time.time()
            while self._cagrilar and self._cagrilar[0] < simdi - 3600:
                self._cagrilar.popleft()
            if len(self._cagrilar) >= int(ayar.al("llm.saatlik_limit", 150)):
                raise LLMLimit("Saatlik LLM çağrı limiti doldu")
            self._cagrilar.append(simdi)
            self.toplam_cagri += 1

    # ---- ana çağrı ----
    def sor(self, istem, sistem="", json_mod=False, maks_token=2048, sicaklik=0.3):
        """Sağlayıcıları sırayla dener: biri kota/hata verirse bir sonrakine geçer (tek sağlayıcıya bağımlı kalmaz)."""
        if self.sahte or ayar.SAHTE:
            self._limit_kontrol()
            if self.sahte:
                return self.sahte(istem, sistem)
            from . import sahte
            return sahte.llm_cevap(istem, sistem)
        adaylar = self.adaylar()
        if not adaylar:
            raise LLMYok("LLM sağlayıcısı yapılandırılmadı (anahtar yok)")
        simdi = time.time()
        hazir = [s for s in adaylar if self._kota.get(s, 0) <= simdi]
        if not hazir:   # hepsinin kotası dolu: boşuna istek atma, en yakın açılışı bildir
            kalan = min(self._kota[s] - simdi for s in adaylar)
            raise LLMLimit(f"Tüm sağlayıcıların kotası dolu ({', '.join(adaylar)}); {round(kalan)} sn sonra yeniden denenecek",
                           bekle=kalan)
        self._limit_kontrol()
        son_hata, limitler = None, []
        for s in hazir:
            fn = {"gemini": self._gemini, "anthropic": self._anthropic}.get(s, self._openai)
            try:
                cevap = fn(s, istem, sistem, json_mod, maks_token, sicaklik)
                if self.son_saglayici != s:
                    if self.son_saglayici:
                        gunluk.yaz("bilgi", "llm", f"LLM sağlayıcısı değişti: {self.son_saglayici} -> {s}")
                    self.son_saglayici = s
                return cevap
            except LLMLimit as e:
                self.son_hata = str(e)[:200]
                bekle = min(max(float(e.bekle), 20), 3600)
                self._kota[s] = time.time() + bekle
                limitler.append(e)
                gunluk.yaz("uyari", "llm", f"{s} kotası/hız sınırı doldu; {round(bekle)} sn boyunca ona istek atılmayacak"
                           + (" — sıradaki sağlayıcıya geçiliyor" if s != hazir[-1] else "") + f". Ayrıntı: {str(e)[:140]}")
                son_hata = e
            except LLMHata as e:
                self.son_hata = str(e)[:200]
                son_hata = e
                if e.kalici:
                    self._bozuk[s] = time.time() + 600
                    gunluk.yaz("hata", "llm", f"{s} kalıcı hata, 10 dk devre dışı: {e}")
                elif s != hazir[-1]:
                    gunluk.yaz("uyari", "llm", f"{s} hata verdi, sıradaki sağlayıcı deneniyor: {str(e)[:140]}")
        if len(limitler) == len(hazir):   # hepsi kota: görev ertelensin (sezgisel moda düşmesin)
            raise limitler[0]
        raise son_hata

    def sor_json(self, istem, sistem="", maks_token=2048, deneme=2):
        """JSON bekleyen çağrı; bozuk JSON gelirse bir kez 'sadece JSON' uyarısıyla tekrar dener."""
        son = None
        for i in range(deneme):
            ek = "" if i == 0 else "\n\nÖNCEKİ CEVAP GEÇERSİZ JSON'DU. Yalnızca geçerli JSON döndür, başka metin yazma."
            cevap = self.sor(istem + ek, sistem, json_mod=True, maks_token=maks_token)
            try:
                return json_cikar(cevap)
            except ValueError as e:
                son = e
        raise LLMHata(f"Geçerli JSON alınamadı: {son}")

    # ---- HTTP ----
    def _post(self, url, govde, basliklar):
        zaman = int(ayar.al("llm.zaman_asimi", 90))
        beklemeler = [3, 10, 30]
        for i in range(len(beklemeler) + 1):
            try:
                istek = urllib.request.Request(
                    url, data=json.dumps(govde).encode("utf-8"), method="POST",
                    headers={"Content-Type": "application/json", "User-Agent": "OzGelisimAjani/1.0", **basliklar})
                with urllib.request.urlopen(istek, timeout=zaman) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                try:
                    govde_e = e.read().decode("utf-8", "replace")[:900]
                except Exception:  # noqa: BLE001
                    govde_e = ""
                if e.code == 429:
                    raise _limit_hatasi(govde_e, e.headers.get("Retry-After") if e.headers else None) from e
                if e.code in (401, 403):
                    raise LLMHata(f"Yetki hatası {e.code}: {govde_e}", kalici=True) from e
                if e.code == 400:
                    raise LLMHata(f"Geçersiz istek 400: {govde_e}") from e
                if e.code == 404:
                    raise LLMHata(f"Model/uç nokta bulunamadı 404 (ayar.json llm.model'i kontrol edin): {govde_e}",
                                  kalici=True) from e
                if e.code in (500, 502, 503, 504) and i < len(beklemeler):
                    time.sleep(beklemeler[i])
                    continue
                raise LLMHata(f"HTTP {e.code}: {govde_e}") from e
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if i < len(beklemeler):
                    time.sleep(beklemeler[i])
                    continue
                raise LLMHata(f"Bağlantı hatası: {e}") from e
            except ValueError as e:
                raise LLMHata(f"Cevap çözülemedi: {e}") from e
        raise LLMHata("Tüm denemeler başarısız")

    GEMINI_YEDEK = ("gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash-lite")

    def _gemini(self, s, istem, sistem, json_mod, maks_token, sicaklik):
        govde = {"contents": [{"role": "user", "parts": [{"text": istem}]}],
                 "generationConfig": {"temperature": sicaklik, "maxOutputTokens": maks_token}}
        if sistem:
            govde["systemInstruction"] = {"parts": [{"text": sistem}]}
        if json_mod:
            govde["generationConfig"]["responseMimeType"] = "application/json"
        ilk = ayar.al("llm.model.gemini")
        adaylar = [ilk] + [m for m in self.GEMINI_YEDEK if m != ilk]
        d = None
        for i, model in enumerate(adaylar):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                d = self._post(url, govde, {"x-goog-api-key": self._anahtar("gemini")})
            except LLMHata as e:
                # Google eski modelleri kapatabiliyor (404): çalışan modeli kendisi bulur ve ayara yazar
                sifir = isinstance(e, LLMLimit) and e.sifir_kota   # bu model için ücretsiz kota yok: başka model dene
                if (" 404" in str(e) or sifir) and i < len(adaylar) - 1:
                    gunluk.yaz("uyari", "llm", f"Gemini modeli '{model}' kullanılamıyor{' (kota yok)' if sifir else ''}, '{adaylar[i + 1]}' deneniyor")
                    continue
                raise
            if model != ilk:
                ayar.koy("llm.model.gemini", model)
                gunluk.yaz("onarim", "llm", f"Gemini modeli otomatik değiştirildi: {ilk} -> {model}")
            break
        try:
            parcalar = d["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parcalar)
        except (KeyError, IndexError, TypeError) as e:
            raise LLMHata(f"Gemini boş/engellenmiş cevap: {str(d)[:200]}") from e

    def _anthropic(self, s, istem, sistem, json_mod, maks_token, sicaklik):
        govde = {"model": ayar.al("llm.model.anthropic"), "max_tokens": maks_token, "temperature": sicaklik,
                 "messages": [{"role": "user", "content": istem}]}
        if sistem:
            govde["system"] = sistem
        d = self._post("https://api.anthropic.com/v1/messages", govde,
                       {"x-api-key": self._anahtar("anthropic"), "anthropic-version": "2023-06-01"})
        try:
            return "".join(b.get("text", "") for b in d["content"] if b.get("type") == "text")
        except (KeyError, TypeError) as e:
            raise LLMHata(f"Anthropic beklenmeyen cevap: {str(d)[:200]}") from e

    def _oa_ayar(self, s):
        """(taban, model, başlıklar) — openai | ollama | ayarda tanımlı uyumlu sağlayıcı."""
        if s == "ollama":
            return ayar.al("llm.ollama_taban").rstrip("/"), ayar.al("llm.model.ollama"), {}
        if s == "openai":
            return (ayar.al("llm.openai_taban").rstrip("/"), ayar.al("llm.model.openai"),
                    {"Authorization": f"Bearer {self._anahtar('openai')}"})
        u = self._uyumlu(s)
        if not u:
            raise LLMHata(f"Bilinmeyen LLM sağlayıcısı: {s}", kalici=True)
        return u["taban"].rstrip("/"), u.get("model", ""), {"Authorization": f"Bearer {self._anahtar(s)}"}

    @staticmethod
    def _model_sec(idler):
        """Sağlayıcının model listesinden sohbet için uygun, güçlü-ama-hızlı bir model seçer."""
        kotu = ("embed", "whisper", "tts", "guard", "moderation", "vision", "image", "audio", "transcri", "rerank")
        uygun = [i for i in idler if not any(k in i.lower() for k in kotu)]
        for tercih in ("70b", "versatile", "large", "medium", "small", "flash", "instruct", "8b"):
            for i in uygun:
                if tercih in i.lower() and (":free" in i or "openrouter" not in i):
                    return i
        return uygun[0] if uygun else None

    def _model_bul(self, s, taban, bas):
        """Ayarlı model kaldırılmışsa (404) sağlayıcının /models listesinden uygununu bulup ayara yazar."""
        try:
            istek = urllib.request.Request(taban + "/models", headers={"User-Agent": "OzGelisimAjani/1.0", **bas})
            with urllib.request.urlopen(istek, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8"))
            idler = [m.get("id", "") for m in (d.get("data") if isinstance(d, dict) else d) or [] if isinstance(m, dict)]
            yeni = self._model_sec([i for i in idler if i])
        except Exception:  # noqa: BLE001
            return None
        if yeni:
            ayar.koy("llm.model." + s if s in ("openai", "ollama") else f"llm.uyumlu.{s}.model", yeni)
            gunluk.yaz("onarim", "llm", f"{s}: model otomatik seçildi -> {yeni}")
        return yeni

    def _openai(self, s, istem, sistem, json_mod, maks_token, sicaklik):
        taban, model, bas = self._oa_ayar(s)
        mesajlar = ([{"role": "system", "content": sistem}] if sistem else []) + [{"role": "user", "content": istem}]
        govde = {"model": model, "messages": mesajlar, "temperature": sicaklik, "max_tokens": maks_token}
        if json_mod:
            govde["response_format"] = {"type": "json_object"}
        try:
            try:
                d = self._post(taban + "/chat/completions", govde, bas)
            except LLMHata as e:
                if isinstance(e, LLMLimit):
                    raise
                if " 404" in str(e) and s != "ollama":   # model kaldırılmış/yanlış: listeden uygununu bul, bir kez dene
                    yeni = self._model_bul(s, taban, bas)
                    if yeni and yeni != govde["model"]:
                        govde["model"] = yeni
                        return self._openai_cevap(self._post(taban + "/chat/completions", govde, bas))
                if json_mod and "400" in str(e):   # bazı modeller response_format'ı reddeder
                    govde.pop("response_format", None)
                    d = self._post(taban + "/chat/completions", govde, bas)
                else:
                    raise
        except LLMLimit:
            raise
        return self._openai_cevap(d)

    @staticmethod
    def _openai_cevap(d):
        try:
            return d["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise LLMHata(f"OpenAI-uyumlu beklenmeyen cevap: {str(d)[:200]}") from e


llm = LLM()
