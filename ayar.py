"""Yollar ve ayarlar.

AÇIKLAMA (diğer yapay zekalar için):
  * Tek doğruluk kaynağı kök klasördeki `ayar.json`. Dosya yoksa varsayılanlarla oluşturulur,
    eksik anahtarlar varsayılandan tamamlanır (derin birleştirme).
  * Gizli anahtarlar `ayar.json`a yazılmaz; ortam değişkeni ya da kök klasördeki `.env`
    dosyasından okunur (GEMINI_API_KEY, ANTHROPIC_API_KEY, OPENAI_API_KEY).
  * OZ_KOK ortam değişkeni kök klasörü değiştirir (testler bunu kullanır).
  * Bu dosya KORUMALI listededir: ajan kendi kendini yamarken buraya dokunamaz.
"""
import copy
import json
import os
import threading
from pathlib import Path

KOK = Path(os.environ.get("OZ_KOK") or Path(__file__).resolve().parent.parent).resolve()
VERI = Path(os.environ.get("OZ_VERI") or (KOK / "veri")).resolve()   # OZ_VERI: demo/test için ayrı veri klasörü
YEDEK = VERI / "yedek"
DB_YOLU = VERI / "bilgi.sqlite"
GUNLUK_YOLU = VERI / "gunluk.jsonl"
KALP_YOLU = VERI / "kalp.json"
AYAR_YOLU = KOK / "ayar.json"
BILGI_KLASORU = (VERI / "bilgi") if os.environ.get("OZ_VERI") else (KOK / "bilgi")
EKLENTI = KOK / "eklentiler"
ARAYUZ = Path(__file__).resolve().parent / "arayuz"

SAHTE = os.environ.get("OZ_SAHTE") == "1"   # çevrimdışı sahte dünya (demo/test)

VARSAYILAN = {
    "llm": {
        "saglayici": "auto",          # auto | gemini | anthropic | openai | ollama | yok
        "model": {
            "gemini": "gemini-3.5-flash-lite",
            "anthropic": "claude-sonnet-5-5",
            "openai": "gpt-4.1-mini",
            "ollama": "llama3.1",
        },
        # Sağlayıcı havuzu: sırayla denenir; biri kota/hata verirse sıradakine geçilir. Anahtarı olmayan atlanır.
        "sira": ["gemini", "groq", "openrouter", "cerebras", "mistral", "anthropic", "openai", "ollama"],
        "uyumlu": {   # OpenAI-uyumlu sağlayıcılar (ücretsiz katmanı olanlar). Yenisini buraya ekleyebilirsin.
            "groq": {"taban": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "anahtar_env": "GROQ_API_KEY"},
            "openrouter": {"taban": "https://openrouter.ai/api/v1", "model": "meta-llama/llama-3.3-70b-instruct:free",
                           "anahtar_env": "OPENROUTER_API_KEY"},
            "cerebras": {"taban": "https://api.cerebras.ai/v1", "model": "llama-3.3-70b", "anahtar_env": "CEREBRAS_API_KEY"},
            "mistral": {"taban": "https://api.mistral.ai/v1", "model": "mistral-small-latest", "anahtar_env": "MISTRAL_API_KEY"},
        },
        "openai_taban": "https://api.openai.com/v1",
        "ollama_taban": "http://127.0.0.1:11434/v1",
        "saatlik_limit": 150,         # saatte en çok LLM çağrısı (kullanım limitini korur)
        "zaman_asimi": 90,
    },
    "sunucu": {"adres": "127.0.0.1", "port": 8765},
    "dongu": {
        "adim_bekleme": 2.0,          # iki adım arası saniye
        "parti": 4,                   # tek LLM çağrısında işlenen kaynak sayısı
        "damit_esik": 12,             # bu kadar yeni karttan sonra bilgiyi koda dönüştür
        "dusun_aralik": 4,            # her N öğrenme partisinde bir yansıtma
        "sorgu_basina_sonuc": 10,
        "azami_deneme": 4,
    },
    "kaynaklar": {
        "openalex": True, "semanticscholar": True, "arxiv": True, "crossref": True,
        "wikipedia": True, "github": True, "ddg": True,
        "scholar": False,             # Google Scholar bot engelleyebilir; açık/kapalı denenebilir
    },
    "dil": ["en", "tr"],
    "bellek": {"konu_basi_azami_kart": 600, "sikistirilmis_ozet_karakter": 140},
    "yedek": {"aralik_dk": 30, "sakla": 12},
    "guvenlik": {
        "cekirdek_yama": True,         # ajan kendi kodunu (korumalı dosyalar hariç) test+yedekle yamalayabilir
        "otomatik_asim_izni": False,   # True ise "sınırı aşayım mı" sorusu otomatik onaylanır
    },
    "iletisim_eposta": "",             # OpenAlex/Crossref "nazik havuz" için (isteğe bağlı)
    "uyku_engelle": True,              # Windows'ta bilgisayarın uykuya geçmesini engeller
}

_kilit = threading.RLock()
_onbellek = None


def _birlestir(taban, ekle):
    for k, v in ekle.items():
        if isinstance(v, dict) and isinstance(taban.get(k), dict):
            _birlestir(taban[k], v)
        else:
            taban[k] = v
    return taban


def klasorleri_hazirla():
    for k in (VERI, YEDEK, BILGI_KLASORU, EKLENTI):
        k.mkdir(parents=True, exist_ok=True)


def yukle(zorla=False):
    global _onbellek
    with _kilit:
        if _onbellek is not None and not zorla:
            return _onbellek
        klasorleri_hazirla()
        ayar = copy.deepcopy(VARSAYILAN)
        if AYAR_YOLU.exists():
            try:
                _birlestir(ayar, json.loads(AYAR_YOLU.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                # bozuk ayar dosyasını sakla, varsayılanla devam et
                try:
                    AYAR_YOLU.replace(AYAR_YOLU.with_suffix(".bozuk.json"))
                except OSError:
                    pass
        try:
            AYAR_YOLU.write_text(json.dumps(ayar, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        _onbellek = ayar
        return ayar


def al(yol, varsayilan=None):
    """al('llm.saatlik_limit') -> değer"""
    ayar = yukle()
    d = ayar
    for p in yol.split("."):
        if not isinstance(d, dict) or p not in d:
            return varsayilan
        d = d[p]
    return d


def koy(yol, deger):
    with _kilit:
        ayar = yukle()
        d = ayar
        parcalar = yol.split(".")
        for p in parcalar[:-1]:
            d = d.setdefault(p, {})
        d[parcalar[-1]] = deger
        AYAR_YOLU.write_text(json.dumps(ayar, ensure_ascii=False, indent=2), encoding="utf-8")


def env_oku():
    """Kök klasördeki .env dosyasını ortam değişkenlerine ekler (var olanı ezmez)."""
    yol = KOK / ".env"
    if not yol.exists():
        return
    try:
        for satir in yol.read_text(encoding="utf-8-sig").splitlines():
            satir = satir.strip()
            if not satir or satir.startswith("#") or "=" not in satir:
                continue
            k, v = satir.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass
