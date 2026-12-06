"""Rubrik (alt başlıklar) ve şarj barı hesabı.

AÇIKLAMA:
  Bir konu, "gerçekten özümsemek için bilinmesi gereken" alt başlıklara (rubrik) ayrılır.
  Her alt başlığın hedefi H kanıt birimidir. Bir karttan gelen kanıt = kalite (0..1).
  Bir alt başlığın doluluğu  c = min(1, Σkalite * çeşitlilik / H)
     çeşitlilik = 1.0 (>=2 farklı alan adından kanıt) | 0.7 (tek kaynaktan çok kart)
  İlerleme (şarj barı) = 100 * Σ_{tüm alt başlıklar} ağırlık*c  /  W1
     W1 = yalnızca SEVİYE-1 alt başlıkların toplam ağırlığı.
  Seviye-1 tamamlanınca bar tam 100 olur. Kullanıcı "sınırı aş" iznini verirse daha derin
  alt başlıklar (seviye 2, 3, ...) rubriğe eklenir; W1 sabit kaldığı için bar monoton olarak
  100'ün ÜZERİNE çıkar (ör. 100 -> 150). Bar asla geri düşmez.
"""
import re
import urllib.parse

GENEL_ALT_BASLIKLAR = [
    ("Tanım ve temel kavramlar", 2, ["tanım", "definition", "kavram", "concept", "overview", "nedir"]),
    ("Temel ilkeler ve kuramlar", 2, ["theory", "kuram", "principle", "ilke", "law", "yasa"]),
    ("Matematiksel / fiziksel model", 2, ["model", "equation", "denklem", "formula", "mathematical", "physics"]),
    ("Yöntemler ve algoritmalar", 2, ["method", "yöntem", "algorithm", "algoritma", "technique", "approach"]),
    ("Ölçüm, veri ve doğrulama", 1, ["data", "veri", "measurement", "ölçüm", "validation", "experiment", "deney"]),
    ("Uygulamalar ve gerçek dünya örnekleri", 1, ["application", "uygulama", "case study", "real world", "örnek"]),
    ("Kod / yazılım uygulamaları", 1, ["code", "software", "implementation", "library", "simulation", "kod"]),
    ("Sınırlar, hatalar ve yaygın yanlışlar", 1, ["limitation", "sınır", "error", "hata", "uncertainty", "pitfall"]),
    ("Güncel araştırma ve açık sorular", 1, ["recent", "güncel", "survey", "review", "state of the art", "future"]),
]


def sezgisel_rubrik(konu, seviye=1):
    return [{"id": f"s{seviye}a{i + 1}", "ad": f"{konu}: {ad}", "agirlik": w, "anahtar": ank, "hedef": 3.0,
             "seviye": seviye}
            for i, (ad, w, ank) in enumerate(GENEL_ALT_BASLIKLAR)]


def rubrik_dogrula(ham, seviye=1, onek=None):
    """LLM çıktısını güvenli, biçimli bir rubriğe çevirir. Geçersizse ValueError."""
    liste = ham.get("altbasliklar") if isinstance(ham, dict) else ham
    if not isinstance(liste, list) or len(liste) < 3:
        raise ValueError("rubrik en az 3 alt başlık içermeli")
    onek = onek or f"s{seviye}a"
    out, gorulen = [], set()
    for i, a in enumerate(liste[:24]):
        if not isinstance(a, dict) or not str(a.get("ad", "")).strip():
            continue
        ad = str(a["ad"]).strip()[:140]
        if ad.lower() in gorulen:
            continue
        gorulen.add(ad.lower())
        try:
            w = max(1.0, min(3.0, float(a.get("agirlik", 1))))
        except (TypeError, ValueError):
            w = 1.0
        ank = [str(k).lower()[:40] for k in (a.get("anahtar") or []) if str(k).strip()][:10]
        ank = ank or [t for t in re.findall(r"\w{3,}", ad.lower())][:5] or [ad.lower()[:40]]
        out.append({"id": f"{onek}{i + 1}", "ad": ad, "agirlik": w, "anahtar": ank, "hedef": 3.0, "seviye": seviye})
    if len(out) < 3:
        raise ValueError("geçerli alt başlık sayısı yetersiz")
    return out


def _alan(url):
    try:
        h = urllib.parse.urlparse(url or "").netloc.lower()
        return h[4:] if h.startswith("www.") else h
    except ValueError:
        return ""


def kart_aspectleri(kart, rubrik):
    """Kartın etiketli alt başlıkları; yoksa anahtar kelime eşleşmesiyle tahmin."""
    idler = {a["id"] for a in rubrik}
    etiket = [x for x in kart.get("aspect", []) if x in idler]
    if etiket:
        return etiket
    metin = f"{kart.get('baslik', '')} {kart.get('ozet', '')}".lower()
    kelimeler = set(re.findall(r"\w+", metin))
    skorlar = []
    for a in rubrik:
        # tek kelimelik anahtar: kelime başı eşleşmesi (Türkçe ekler için 'akış' ~ 'akışı'); çok kelimeli: ifade
        s = sum(1 for k in a["anahtar"] if k and ((k in metin) if " " in k else any(w.startswith(k) for w in kelimeler)))
        if s:
            skorlar.append((s, a["id"]))
    skorlar.sort(reverse=True)
    return [i for _, i in skorlar[:2]]


def hesapla(rubrik, kartlar):
    """-> {'ilerleme': float, 'alt': [{id,ad,seviye,agirlik,doluluk,kart,alan}], 'zayif': [...], 'seviye1_tamam': bool}"""
    if not rubrik:
        return {"ilerleme": 0.0, "alt": [], "zayif": [], "seviye1_tamam": False}
    kanit = {a["id"]: [] for a in rubrik}
    for k in kartlar:
        for aid in kart_aspectleri(k, rubrik):
            kanit[aid].append(k)
    alt, toplam, w1, w1_dolu = [], 0.0, 0.0, 0.0
    for a in rubrik:
        kl = kanit[a["id"]]
        s = sum(max(0.0, min(1.0, float(k.get("kalite", 0.5)))) for k in kl)
        alanlar = {_alan(k.get("url")) for k in kl if k.get("url")}
        cesit = 1.0 if (len(alanlar) >= 2 or len(kl) <= 1) else 0.7
        c = min(1.0, s * cesit / a["hedef"])
        alt.append({"id": a["id"], "ad": a["ad"], "seviye": a["seviye"], "agirlik": a["agirlik"],
                    "doluluk": round(c, 3), "kart": len(kl), "alan": len(alanlar)})
        toplam += a["agirlik"] * c
        if a["seviye"] == 1:
            w1 += a["agirlik"]
            w1_dolu += a["agirlik"] * c
    w1 = w1 or 1.0
    ilerleme = round(100.0 * toplam / w1, 2)
    zayif = [x["id"] for x in sorted(alt, key=lambda x: (x["doluluk"], -x["agirlik"])) if x["doluluk"] < 0.999]
    return {"ilerleme": ilerleme, "alt": alt, "zayif": zayif,
            "seviye1_tamam": (w1_dolu / w1) >= 0.999,
            "seviye_tamam": {s: all(x["doluluk"] >= 0.999 for x in alt if x["seviye"] == s)
                             for s in {x["seviye"] for x in alt}}}


def seviye_tamam_mi(rubrik, hesap, seviye):
    """Verilen seviyedeki tüm alt başlıklar dolu mu?"""
    return bool(hesap.get("seviye_tamam", {}).get(seviye))


def sicak_ilerleme(eski, yeni):
    """Bar asla geri düşmez (kart budama/sıkıştırma küçük sapmalar yaratabilir)."""
    return round(max(float(eski or 0), float(yeni)), 2)


def bar_etiketi(ilerleme):
    return f"{ilerleme:.1f}%" + (" (sınır aşıldı)" if ilerleme > 100 else "")
