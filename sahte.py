"""Çevrimdışı SAHTE DÜNYA: gerçek ağ/LLM olmadan tüm hattı sınamak ve arayüzü denemek için.

AÇIKLAMA:
  OZ_SAHTE=1 ortam değişkeniyle (ya da `python baslat.py --demo`) devreye girer.
  * llm_cevap(): "### GÖREV: <ad>" etiketli istemlere deterministik, geçerli JSON/kod cevapları verir.
  * http(): akademik API'leri, Vikipedi, GitHub, DuckDuckGo, Scholar biçiminde sahte cevaplar üretir.
  * OZ_SAHTE_HATA=1 ile bazı adresler ilk denemede hata verir (yeniden deneme / atlama yollarını sınar).
  Gerçek bilgi içermez; yalnızca mekanizmayı doğrular.
"""
import json
import os
import random
import re
import threading
import urllib.parse
import zlib

from . import ag

_k = threading.Lock()
_sayac = {"kart": 0, "sorgu": 0, "sinav": 0, "denenen": {}}

KELIME = ("su akış dalga enerji model simülasyon ışık kırılma derinlik renk türbülans sediment ölçüm denklem "
          "viskozite basınç hız yoğunluk soğurma saçılma spektrum yansıma sınır tabaka akım gelgit kıyı "
          "numerical method boundary layer coefficient turbulence attenuation absorption scattering "
          "reflectance spectrum validation experiment parameter estimation gradient transport flux").split()


def sifirla():
    with _k:
        _sayac.update(kart=0, sorgu=0, sinav=0, denenen={})


# ======================= sahte LLM =======================
def _gorev(istem):
    m = re.search(r"### GÖREV: (\w+)", istem)
    return m.group(1) if m else "bilinmeyen"


def _idler(istem):
    bol = istem.split("KAYNAKLAR:")[0] if "KAYNAKLAR:" in istem else istem
    return re.findall(r"^- (\w+): ", bol, re.M)


def llm_cevap(istem, sistem=""):
    g = _gorev(istem)
    if g == "rubrik":
        return json.dumps({"altbasliklar": [
            {"id": f"a{i}", "ad": ad, "agirlik": 1 + i % 3, "anahtar": ["su", "model", ad.split()[0].lower(), "method"]}
            for i, ad in enumerate(["Temel kavramlar", "Fiziksel model", "Sayısal yöntemler", "Ölçüm ve veri",
                                    "Işık ve renk", "Derinlik etkisi", "Yazılım uygulaması", "Sınırlar ve hatalar"], 1)]},
            ensure_ascii=False)
    if g == "genislet":
        return json.dumps({"altbasliklar": [{"id": f"d{i}", "ad": f"İleri düzey konu {i}", "agirlik": 2,
                                             "anahtar": ["advanced", "ileri"]} for i in range(1, 7)]}, ensure_ascii=False)
    if g == "sorgu":
        idler = re.findall(r'"id": "(\w+)"', istem.split("Zayıf alt başlıklar:")[1].split("\n")[0]) or ["a1"]
        with _k:
            _sayac["sorgu"] += 4
            n = _sayac["sorgu"]
        return json.dumps({"sorgular": [{"sorgu": f"su akışı {KELIME[(n + i) % len(KELIME)]} {KELIME[(n * 3 + i) % len(KELIME)]} {n + i}",
                                         "dil": "en" if i % 4 else "tr", "aspect": idler[i % len(idler)]}
                                        for i in range(4)]}, ensure_ascii=False)
    if g == "gelistir":
        m = re.search(r"```\n(.*?)\n```", istem, re.S)
        kod = m.group(1) if m else ""
        hedef = "requestAnimationFrame(" if "requestAnimationFrame(" in kod else None
        if hedef and kod.count(hedef) == 1:
            return json.dumps({"hipotez": "sahte iyileştirme: yorum satırı ekle", "degisiklikler": [
                {"ara": hedef, "yerine": "/* oz */ " + hedef}]}, ensure_ascii=False)
        return json.dumps({"hipotez": "sahte: değişiklik yok", "degisiklikler": []}, ensure_ascii=False)
    if g == "yargic":
        return json.dumps({"daha_iyi": True, "gerekce": "sahte yargıç"}, ensure_ascii=False)
    if g == "alternatif":
        return json.dumps({"sorgular": ["alternatif ifade bir", "alternatif ifade iki"]}, ensure_ascii=False)
    if g == "ogren":
        idler = _idler(istem) or ["a1"]
        sonuc = []
        for i, blok in enumerate(re.findall(r"\[#(\d+)\] (.*?)\n(.*?)(?=\n\[#|\Z)", istem.split("KAYNAKLAR:")[1], re.S), 1):
            no, baslik, govde = int(blok[0]), blok[1].split(" | ")[0], blok[2].strip()
            if "SPAM" in baslik:
                sonuc.append({"no": no, "alakali": False, "kalite": 0, "bilgiler": []})
                continue
            with _k:
                _sayac["kart"] += 1
                n = _sayac["kart"]
            sonuc.append({"no": no, "alakali": True, "kalite": 0.85,
                          "bilgiler": [{"baslik": baslik[:80], "ozet": f"{baslik[:60]}: {govde[:160]} (bulgu {n})",
                                        "aspect": [idler[n % len(idler)]]}],
                          "elestiri": "örneklem küçük", "daha_iyi_ara": f"daha iyi {n}" if n % 5 == 0 else ""})
        return json.dumps({"degerlendirme": sonuc}, ensure_ascii=False)
    if g == "damit":
        return '''```python
"""KONU: sahte konu
AÇIKLAMA: Bu modül sahte LLM tarafından üretildi. Su ile ilgili örnek bir sabit ve fonksiyon içerir.
KAYNAKLAR: sahte
GÜVEN: 0.5
SINIRLAR: Yalnızca test amaçlı.
"""
import math

SUDA_ISIK_SONUMU = {"kirmizi": 0.45, "yesil": 0.02, "mavi": 0.01}  # 1/m, kaba değerler


def isik_orani(renk, derinlik_m):
    """Beer-Lambert: I/I0 = exp(-k*z)"""
    return math.exp(-SUDA_ISIK_SONUMU[renk] * derinlik_m)


def _test():
    assert 0 < isik_orani("kirmizi", 5) < isik_orani("mavi", 5) < 1
```'''
    if g == "sinav_soru":
        idler = _idler(istem) or ["a1"]
        return json.dumps({"sorular": [{"no": i, "soru": f"Soru {i}: su akışı hesabı", "aspect": idler[i % len(idler)]}
                                       for i in range(1, 7)]}, ensure_ascii=False)
    if g == "sinav_cevap":
        return json.dumps({"cevaplar": [{"no": i, "cevap": f"Cevap {i}"} for i in range(1, 7)]}, ensure_ascii=False)
    if g == "sinav_not":
        with _k:
            ilk = _sayac["sinav"] == 0
            _sayac["sinav"] += 1
        return json.dumps({"notlar": [{"no": i, "puan": 0.3 if ilk else 0.9, "neden": "sahte not"} for i in range(1, 7)]})
    if g == "dusun":
        return json.dumps({"yansima": "Bilgiler birbirini tamamlıyor; ölçüm tarafı zayıf kalmış olabilir.",
                           "acik_sorular": ["Ölçüm belirsizliği nasıl yayılır?"],
                           "sonraki_sorgular": ["measurement uncertainty propagation water"]}, ensure_ascii=False)
    if g == "teshis":
        return json.dumps({"eylem": ["bekle_tekrar", "atla"], "neden": "sahte teşhis"})
    if g == "yama":
        return "YAMA_YOK"
    return "{}"


# ======================= sahte HTTP =======================
def _ozet(tohum, n=45):
    r = random.Random(tohum)
    return " ".join(r.choice(KELIME) for _ in range(n))


def _sorgu(url):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    for k in ("search", "query", "gsrsearch", "q", "search_query"):
        if k in q:
            return q[k][0]
    return "ornek"


def _hata_mi(url):
    if os.environ.get("OZ_SAHTE_HATA") != "1":
        return False
    h = zlib.crc32(url.encode())
    if h % 6 == 0:
        with _k:
            gorulen = _sayac["denenen"].get(url, 0)
            _sayac["denenen"][url] = gorulen + 1
        return gorulen < 1   # ilk denemede hata, ikincide başarı
    return False


def _sahte_pdf(metin):
    """Minimal geçerli PDF (Flate sıkıştırmalı içerik akışı, TJ + kerning) — tam metin çıkarıcıyı denemek için."""
    kelimeler = metin.split(" ")
    satirlar = []
    for i in range(0, len(kelimeler), 8):
        parca = kelimeler[i:i + 8]
        satirlar.append("[" + "-300".join("(" + w.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")" for w in parca) + "] TJ 0 -14 Td")
    icerik = zlib.compress(("BT /F1 10 Tf 50 750 Td " + " ".join(satirlar) + " ET").encode("latin-1", "replace"))
    return (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/Contents 4 0 R>>endobj\n4 0 obj<</Filter/FlateDecode/Length " + str(len(icerik)).encode()
            + b">>\nstream\n" + icerik + b"\nendstream\nendobj\ntrailer<</Root 1 0 R>>\n%%EOF")


def http(url):
    if _hata_mi(url):
        raise ag.AgHata("sahte ağ hatası: " + url[:60])
    u = urllib.parse.urlparse(url)
    h, q = u.netloc, _sorgu(url)
    s = zlib.crc32(q.encode())
    if "SIFIRSONUC" in q:
        if "arxiv" in h:
            return b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        return b'{"results":[],"data":[],"items":[],"message":{"items":[]},"query":{"pages":{}}}'
    if "openalex" in h:
        isler = []
        for i in range(6):
            kel = _ozet(f"{s}-{i}").split()
            isler.append({"id": f"https://openalex.org/W{s % 100000}{i}", "doi": f"https://doi.org/10.1/{s % 99999}.{i}",
                          "title": ("SPAM reklam " if i == 5 and "spam" in q else "") + f"{q} çalışması {i}",
                          "publication_year": 2015 + i, "cited_by_count": 10 * i,
                          "abstract_inverted_index": {w: [j] for j, w in enumerate(kel) if w not in kel[:j]}})
        return json.dumps({"results": isler}).encode()
    if "semanticscholar" in h:
        return json.dumps({"data": [{"title": f"{q} analizi {i}", "abstract": _ozet(f"s2{s}{i}"), "year": 2018 + i % 5,
                                     "citationCount": 5 * i, "url": f"https://www.semanticscholar.org/paper/{s % 9999}{i}"}
                                    for i in range(5)]}).encode()
    if h in ("arxiv.org", "ar5iv.labs.arxiv.org") and (u.path.startswith("/html/") or u.path.startswith("/pdf/")):
        sp = zlib.crc32(u.path.split("/", 2)[-1].encode())   # makale kimliğine göre sabit
        if "TAMMETINYOK" in u.path or (u.path.startswith("/html/") and sp % 3 == 0) or (u.path.startswith("/pdf/") and sp % 5 == 0):
            raise ag.AgHata("sahte 404: " + u.path)   # bazı makalelerin HTML/PDF'i yok: bir sonrakini denemeli, sonunda özetle devam
        govde = " ".join(f"Bu çalışmada su akışı için bir model ve ölçüm yöntemi ile elde edilen sonuçlar {i} numaralı deneyde "
                         f"veri üzerinde incelenmiştir; bulgular %{(sp + i) % 90 + 5} oranında tutarlıdır." for i in range(60))
        if u.path.startswith("/pdf/"):
            return _sahte_pdf(govde)
        return f"<html><body><article><p>{govde}</p></article></body></html>".encode()
    if "arxiv" in h:
        girdi = "".join(f"<entry><id>http://arxiv.org/abs/{s % 9999}.{i:04d}</id><title>{q} arXiv {i}</title>"
                        f"<summary>{_ozet(f'ax{s}{i}')}</summary><published>2020-01-01T00:00:00Z</published></entry>"
                        for i in range(5))
        return f'<feed xmlns="http://www.w3.org/2005/Atom">{girdi}</feed>'.encode()
    if "crossref" in h:
        return json.dumps({"message": {"items": [
            {"title": [f"{q} crossref {i}"], "abstract": f"<jats:p>{_ozet(f'cr{s}{i}')}</jats:p>",
             "URL": f"https://doi.org/10.2/{s % 9999}.{i}", "issued": {"date-parts": [[2019, 1]]},
             "is-referenced-by-count": i} for i in range(5)]}}).encode()
    if "wikipedia" in h:
        return json.dumps({"query": {"pages": {str(i): {"title": f"{q} madde {i}", "index": i,
                                                          "extract": _ozet(f"wk{s}{i}", 60),
                                                          "fullurl": f"https://{h}/wiki/{s % 999}_{i}"}
                                                 for i in range(1, 4)}}}).encode()
    if "api.github.com" in h:
        if "/readme" in u.path:
            return ("# README\n" + _ozet(f"rd{u.path}", 80)).encode()
        return json.dumps({"items": [{"full_name": f"ornek/depo{s % 999}-{i}", "html_url": f"https://github.com/ornek/depo{s % 999}-{i}",
                                      "description": _ozet(f"gh{s}{i}", 12), "topics": ["su", "model"], "language": "Python",
                                      "stargazers_count": 100 * i, "pushed_at": "2024-05-01T00:00:00Z"}
                                     for i in range(1, 4)]}).encode()
    if "duckduckgo" in h:
        sat = "".join(f'<a class="result__a" href="//duckduckgo.com/l/?uddg=' +
                      urllib.parse.quote(f"https://ornek-site.test/{s % 9999}/{i}", safe="") +
                      f'&rut=x">{q} web {i}</a><a class="result__snippet">{_ozet(f"dd{s}{i}", 10)}</a>' for i in range(4))
        return f"<html><body>{sat}</body></html>".encode()
    if "ornek-site.test" in h:
        return f"<html><body><nav>menü</nav><p>{_ozet('sayfa' + u.path, 120)}</p></body></html>".encode()
    if "scholar.google" in h:
        return "".join(f'<div class="gs_r gs_or gs_scl"><h3 class="gs_rt"><a href="https://ornek.test/{s % 99}{i}">{q} scholar {i}</a></h3>'
                       f'<div class="gs_a">Yazar - 2021</div><div class="gs_rs">{_ozet(f"sc{s}{i}", 20)}</div>'
                       f'<a>Cited by {i * 3}</a></div>' for i in range(3)).encode()
    raise ag.AgHata("sahte dünyada bilinmeyen adres: " + url[:80])
