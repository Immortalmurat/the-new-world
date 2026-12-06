"""Araştırma kaynakları (akademik + kod + web) ve sayfa okuyucu.

AÇIKLAMA:
  Her kaynak `Öğe` sözlükleri döndürür: {url, baslik, ozet, yil, atif, tur, kaynak}
    tur: makale | kod | web | ansiklopedi
  Kaynaklar: openalex, semanticscholar, arxiv, crossref (akademik, resmi API, captcha yok),
             wikipedia (ansiklopedi), github (kod depoları + README), ddg (genel web araması),
             scholar (Google Scholar HTML; bot engeli olabilir, varsayılan KAPALI).
  Ayrıştırıcılar (`_ayristir_*`) ağdan bağımsızdır, ayrı test edilir.
  SSRF koruması: yalnızca http(s); yerel/özel IP'ye çözünen adresler okunmaz.
"""
import html
import ipaddress
import re
import socket
import zlib
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from . import ag, ayar

ATOM = {"a": "http://www.w3.org/2005/Atom"}


def _temiz(s, n=1500):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


def _q(sorgu):
    sorgu = re.sub(r"[\x00-\x1f]", " ", sorgu or "").strip()[:200]
    return urllib.parse.quote_plus(sorgu)


def _eposta():
    e = ayar.al("iletisim_eposta", "")
    return f"&mailto={urllib.parse.quote(e)}" if e else ""


def _oge(url, baslik, ozet, yil, atif, tur, kaynak):
    return {"url": url, "baslik": _temiz(baslik, 250), "ozet": _temiz(ozet), "yil": yil or 0,
            "atif": int(atif or 0), "tur": tur, "kaynak": kaynak}


def arxiv_kimlik(url):
    """http://arxiv.org/abs/2301.12345v2 -> 2301.12345v2 ; eski biçim: hep-th/9901001 ; arXiv değilse None."""
    m = re.search(r"arxiv\.org/(?:abs|pdf|html)/([a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?|\d{4}\.\d{4,5}(?:v\d+)?)", url or "", re.I)
    return m.group(1) if m else None


# ---------------- ayrıştırıcılar ----------------
def _ayristir_openalex(d):
    out = []
    for w in (d or {}).get("results", []):
        inv = w.get("abstract_inverted_index") or {}
        kelimeler = {}
        for k, konumlar in inv.items():
            for p in konumlar:
                kelimeler[p] = k
        ozet = " ".join(kelimeler[i] for i in sorted(kelimeler))
        url = w.get("doi") or w.get("id") or ""
        if w.get("title") and url:
            o = _oge(url, w["title"], ozet, w.get("publication_year"), w.get("cited_by_count"), "makale", "openalex")
            yer = w.get("best_oa_location") or {}
            pdf = yer.get("pdf_url") or (w.get("open_access") or {}).get("oa_url")
            if isinstance(pdf, str) and pdf.startswith("http"):
                o["pdf"] = pdf
            out.append(o)
    return out


def _ayristir_s2(d):
    out = []
    for p in (d or {}).get("data", []) or []:
        if p.get("title") and p.get("url"):
            o = _oge(p["url"], p["title"], p.get("abstract"), p.get("year"), p.get("citationCount"), "makale", "semanticscholar")
            pdf = (p.get("openAccessPdf") or {}).get("url")
            if isinstance(pdf, str) and pdf.startswith("http"):
                o["pdf"] = pdf
            out.append(o)
    return out


def _ayristir_arxiv(xml_metin):
    out = []
    try:
        kok = ET.fromstring(xml_metin)
    except ET.ParseError:
        return out
    for e in kok.findall("a:entry", ATOM):
        baslik = (e.findtext("a:title", "", ATOM) or "").strip()
        url = (e.findtext("a:id", "", ATOM) or "").strip()
        yil = (e.findtext("a:published", "", ATOM) or "")[:4]
        if baslik and url:
            o = _oge(url, baslik, e.findtext("a:summary", "", ATOM), int(yil) if yil.isdigit() else 0, 0, "makale", "arxiv")
            aid = arxiv_kimlik(url)
            if aid:
                o["arxiv"] = aid
                o["pdf"] = f"https://arxiv.org/pdf/{aid}"
            out.append(o)
    return out


def _ayristir_crossref(d):
    out = []
    for w in ((d or {}).get("message") or {}).get("items", []):
        baslik = (w.get("title") or [""])[0]
        yil = ((w.get("issued") or {}).get("date-parts") or [[0]])[0][0]
        if baslik and w.get("URL"):
            out.append(_oge(w["URL"], baslik, w.get("abstract"), yil, w.get("is-referenced-by-count"),
                            "makale", "crossref"))
    return out


def _ayristir_wiki(d, dil):
    sayfalar = ((d or {}).get("query") or {}).get("pages") or {}
    out = []
    for p in sorted(sayfalar.values(), key=lambda x: x.get("index", 99)):
        if p.get("extract"):
            url = p.get("fullurl") or f"https://{dil}.wikipedia.org/wiki/" + urllib.parse.quote(p["title"].replace(" ", "_"))
            out.append(_oge(url, p["title"], p["extract"], 0, 0, "ansiklopedi", "wikipedia"))
    return out


def _ayristir_github(d):
    out = []
    for r in (d or {}).get("items", []):
        ozet = f"{r.get('description') or ''} Konular: {', '.join(r.get('topics') or [])}. " \
               f"Dil: {r.get('language')}. Yıldız: {r.get('stargazers_count')}."
        out.append(_oge(r["html_url"], r["full_name"], ozet, (r.get("pushed_at") or "")[:4] and int((r.get("pushed_at") or "0")[:4]),
                        r.get("stargazers_count"), "kod", "github"))
    return out


def _ayristir_ddg(h):
    out = []
    bloklar = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)',
                         h or "", re.S)
    for href, baslik, geri in bloklar:
        if "uddg=" in href:
            href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
        elif href.startswith("//"):
            href = "https:" + href
        m = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', geri, re.S)
        if href.startswith("http") and "duckduckgo.com" not in href:
            out.append(_oge(href, baslik, m.group(1) if m else "", 0, 0, "web", "ddg"))
    return out


def _ayristir_scholar(h):
    h = h or ""
    if "gs_captcha" in h or "unusual traffic" in h or "recaptcha" in h.lower():
        raise ag.AgAtla("Google Scholar bot doğrulaması istedi")
    out = []
    for blok in re.split(r'<div class="gs_r gs_or gs_scl', h)[1:]:
        m = re.search(r'<h3 class="gs_rt"[^>]*>(?:<span[^>]*>.*?</span>)*\s*<a href="([^"]+)"[^>]*>(.*?)</a>', blok, re.S)
        if not m:
            continue
        s = re.search(r'<div class="gs_rs">(.*?)</div>', blok, re.S)
        a = re.search(r"Cited by (\d+)|Alıntılanma sayısı:\s*(\d+)", blok)
        y = re.search(r"\b(19|20)\d{2}\b", re.sub(r"<[^>]+>", " ", (re.search(r'<div class="gs_a">(.*?)</div>', blok, re.S) or [None, ""])[1]))
        out.append(_oge(m.group(1), m.group(2), s.group(1) if s else "", int(y.group(0)) if y else 0,
                        int(next(g for g in a.groups() if g)) if a else 0, "makale", "scholar"))
    return out


# ---------------- ağ üzerinden aramalar ----------------
def _openalex(q, n, dil):
    return _ayristir_openalex(ag.json_getir(
        f"https://api.openalex.org/works?search={_q(q)}&per-page={n}&select=id,doi,title,publication_year,"
        f"cited_by_count,abstract_inverted_index,best_oa_location,open_access{_eposta()}"))


def _s2(q, n, dil):
    return _ayristir_s2(ag.json_getir(
        f"https://api.semanticscholar.org/graph/v1/paper/search?query={_q(q)}&limit={n}"
        f"&fields=title,abstract,year,citationCount,url,openAccessPdf"))


def _arxiv(q, n, dil):
    kelimeler = re.findall(r"\w+", q)[:6] or ["a"]
    sq = urllib.parse.quote(" AND ".join(f"all:{k}" for k in kelimeler))
    return _ayristir_arxiv(ag.metin(f"https://export.arxiv.org/api/query?search_query={sq}&start=0&max_results={n}"))


def _crossref(q, n, dil):
    return _ayristir_crossref(ag.json_getir(
        f"https://api.crossref.org/works?query={_q(q)}&rows={n}"
        f"&select=title,abstract,DOI,URL,issued,is-referenced-by-count{_eposta()}"))


def _wiki(q, n, dil):
    dil = dil if dil in ("tr", "en") else "en"
    return _ayristir_wiki(ag.json_getir(
        f"https://{dil}.wikipedia.org/w/api.php?action=query&generator=search&gsrsearch={_q(q)}&gsrlimit={min(n, 8)}"
        f"&prop=extracts|info&exintro=1&explaintext=1&exlimit=max&inprop=url&format=json&redirects=1"), dil)


def _github(q, n, dil):
    bas = {"Accept": "application/vnd.github+json"}
    import os
    if os.environ.get("GITHUB_TOKEN"):
        bas["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return _ayristir_github(ag.json_getir(
        f"https://api.github.com/search/repositories?q={_q(q)}&sort=stars&per_page={min(n, 8)}", baslik=bas))


def _ddg(q, n, dil):
    h = ag.metin(f"https://html.duckduckgo.com/html/?q={_q(q)}")
    sonuc = _ayristir_ddg(h)
    if not sonuc and re.search(r"anomaly|challenge|captcha|unusual traffic", h or "", re.I):
        ag.kayit("html.duckduckgo.com", False, 0, "bot doğrulaması istedi")
        raise ag.AgHata("DuckDuckGo bot doğrulaması istedi")
    return sonuc[:n]


def _scholar(q, n, dil):
    return _ayristir_scholar(ag.metin(f"https://scholar.google.com/scholar?q={_q(q)}&hl=en"))[:n]


KAYNAKLAR = {"openalex": _openalex, "semanticscholar": _s2, "arxiv": _arxiv, "crossref": _crossref,
             "wikipedia": _wiki, "github": _github, "ddg": _ddg, "scholar": _scholar}
AKADEMIK = ("openalex", "semanticscholar", "arxiv", "crossref")


_HOST = {"openalex": "api.openalex.org", "semanticscholar": "api.semanticscholar.org", "arxiv": "export.arxiv.org",
         "crossref": "api.crossref.org", "github": "api.github.com", "ddg": "html.duckduckgo.com",
         "scholar": "scholar.google.com"}


def host_adi(kaynak, dil="en"):
    return f"{dil if dil in ('tr', 'en') else 'en'}.wikipedia.org" if kaynak == "wikipedia" else _HOST.get(kaynak, kaynak)


def etkin():
    ac = ayar.al("kaynaklar", {})
    return [k for k in KAYNAKLAR if ac.get(k)]


def ara(kaynak, sorgu, sayi=10, dil="en"):
    if kaynak not in KAYNAKLAR:
        raise ag.AgHata(f"Bilinmeyen kaynak: {kaynak}")
    ag._yerel.hizli = True
    try:
        return KAYNAKLAR[kaynak](sorgu, sayi, dil)
    finally:
        ag._yerel.hizli = False


def paralel(isler, butce=45, azami=6):
    """isler: [(anahtar, fonksiyon)] -> {anahtar: (sonuc, hata, sure_sn)}. Hepsi aynı anda; toplam süre `butce` sn ile sınırlı.
    Yetişemeyen iş 'zaman aşımı' hatası sayılır (iş parçacığı kendi ağ zaman aşımıyla biter)."""
    import concurrent.futures as cf
    import time as _t
    sonuc, t0 = {}, _t.time()
    if not isler:
        return sonuc
    ex = cf.ThreadPoolExecutor(max_workers=min(azami, len(isler)))
    vadeli = {}

    def sar(f):
        b = _t.time()
        try:
            return f(), None, _t.time() - b
        except Exception as e:  # noqa: BLE001
            return None, e, _t.time() - b
    for anahtar, f in isler:
        vadeli[anahtar] = ex.submit(sar, f)
    for anahtar, fut in vadeli.items():
        kalan = max(0.1, butce - (_t.time() - t0))
        try:
            sonuc[anahtar] = fut.result(timeout=kalan)
        except cf.TimeoutError:
            sonuc[anahtar] = (None, ag.AgHata("zaman aşımı (bütçe doldu)"), butce)
    ex.shutdown(wait=False, cancel_futures=True)
    return sonuc


# ---------------- sayfa okuma ----------------
class _MetinCikar(HTMLParser):
    ATLA = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parcalar, self._atla = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.ATLA:
            self._atla += 1

    def handle_endtag(self, tag):
        if tag in self.ATLA and self._atla:
            self._atla -= 1

    def handle_data(self, data):
        if not self._atla and data.strip():
            self.parcalar.append(data.strip())


def html_metne(h, sinir=6000):
    p = _MetinCikar()
    try:
        p.feed(h or "")
    except Exception:  # noqa: BLE001 - bozuk HTML
        pass
    return re.sub(r"\s+", " ", " ".join(p.parcalar))[:sinir]


def guvenli_url(url):
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = u.hostname.lower()
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        return False
    if ayar.SAHTE:
        return True
    try:
        adresler = {i[4][0] for i in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    for a in adresler:
        try:
            ip = ipaddress.ip_address(a.split("%")[0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def sayfa_oku(url, sinir=3000):
    if not guvenli_url(url):
        raise ag.AgHata("Güvenli olmayan/yerel adres okunmayacak")
    if re.search(r"\.(pdf|zip|png|jpe?g|gif|mp4|docx?|pptx?|xlsx?)(\?|$)", url, re.I):
        raise ag.AgHata("Metin olmayan dosya türü")
    return html_metne(ag.metin(url, zaman_asimi=20, deneme=2, maks_bayt=800_000), sinir)


# ---------------- tam metin (arXiv HTML / açık erişim PDF) ----------------
_LIG = {"\x0b": "ff", "\x0c": "fi", "\x0d": "fl", "\x0e": "ffi", "\x0f": "ffl", "\ufb00": "ff", "\ufb01": "fi",
        "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'}
_YAYGIN = set("the of and to in is a for that with on as by are this we be from an or it at which can our not has was using "
              "based results method data model bir ve ile için bu da de olarak çok daha gibi olan en ise".split())


def _pdf_dize(ham):
    """PDF literal string -> metin (\\ kaçışları, sekizlik kodlar)."""
    out, i, n = [], 0, len(ham)
    esc = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "(": "(", ")": ")", "\\": "\\"}
    while i < n:
        c = ham[i]
        if c == "\\" and i + 1 < n:
            d = ham[i + 1]
            if d in esc:
                out.append(esc[d])
                i += 2
            elif d.isdigit():
                j = i + 1
                while j < n and j < i + 4 and ham[j].isdigit():
                    j += 1
                out.append(chr(int(ham[i + 1:j], 8) & 0xFF))
                i = j
            elif d in "\r\n":
                i += 2
            else:
                out.append(d)
                i += 2
        else:
            out.append(c)
            i += 1
    return "".join(_LIG.get(ch, ch) for ch in "".join(out))


_TJ = re.compile(rb"\[(.*?)\]\s*TJ|(\((?:\\.|[^\\()])*\))\s*(?:Tj|'|\")|(-?[\d.]+)\s+(-?[\d.]+)\s+T[dD]|(T\*)", re.S)
_DIZE = re.compile(rb"\((?:\\.|[^\\()])*\)|(-?\d+\.?\d*)", re.S)


def _metin_kalitesi(t):
    """Çıkarılan metin okunabilir mi? (özel kodlamalı/taranmış PDF'lerde çöp çıkar)."""
    if len(t) < 800:
        return False
    harf = sum(1 for c in t if c.isalpha() or c == " ")
    kel = re.findall(r"[^\W\d_]+", t.lower())
    if not kel or harf / len(t) < 0.75:
        return False
    return sum(1 for k in kel if k in _YAYGIN) / len(kel) >= 0.08


def pdf_metni(ham, sinir=400_000, pypdf_dene=True):
    """PDF baytlarından düz metin. Önce (kuruluysa) pypdf; yoksa saf-Python çıkarıcı (Flate akışları, Tj/TJ).
    Özel yazı tipi kodlamalı (ToUnicode gerektiren) veya taranmış PDF'de okunur metin çıkmazsa None döner."""
    if not ham or not ham.startswith(b"%PDF"):
        return None
    if b"/Encrypt" in ham[-4000:] or b"/Encrypt" in ham[:4000]:
        return None
    try:
        if not pypdf_dene:
            raise ImportError
        import io
        import pypdf  # type: ignore
        okuyucu = pypdf.PdfReader(io.BytesIO(ham))
        t = "\n".join((sy.extract_text() or "") for sy in okuyucu.pages[:60])
        t = re.sub(r"\s+", " ", t)
        if _metin_kalitesi(t):
            return t[:sinir]
    except Exception:  # noqa: BLE001 - pypdf yok/bozuk: saf-Python yola düş
        pass
    parcalar = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", ham, re.S):
        veri = m.group(1)
        try:
            veri = zlib.decompressobj().decompress(veri)
        except zlib.error:
            pass   # sıkıştırılmamış olabilir
        if b"BT" not in veri or b"ET" not in veri:
            continue
        satir = []
        for g in _TJ.finditer(veri):
            if g.group(1) is not None:
                for e in _DIZE.finditer(g.group(1)):
                    if e.group(1) is not None:
                        try:
                            if float(e.group(1)) < -180:
                                satir.append(" ")
                        except ValueError:
                            pass
                    else:
                        satir.append(_pdf_dize(e.group(0)[1:-1].decode("latin-1")))
            elif g.group(2) is not None:
                satir.append(_pdf_dize(g.group(2)[1:-1].decode("latin-1")))
            elif g.group(5) is not None:
                satir.append("\n")
            else:
                try:
                    if abs(float(g.group(4))) > 1:
                        satir.append("\n")
                except ValueError:
                    pass
        parcalar.append("".join(satir))
        if sum(len(x) for x in parcalar) > sinir * 2:
            break
    t = "\n".join(parcalar)
    t = re.sub(r"-\n(?=[a-zçğıöşü])", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:sinir] if _metin_kalitesi(t) else None


def uygun_bolumler(metin, kelimeler, sinir=4500):
    """Uzun metinden konuyla en ilgili ~500 karakterlik parçaları (orijinal sırayla) seçer; kaynakça kısmını atar."""
    if not metin:
        return ""
    kes = max(metin.rfind("References"), metin.rfind("REFERENCES"), metin.rfind("Bibliography"), metin.rfind("Kaynakça"))
    if kes > len(metin) * 0.6:
        metin = metin[:kes]
    cumleler = re.split(r"(?<=[.!?])\s+", metin)
    parcalar, cur = [], ""
    for c in cumleler:
        cur += c + " "
        if len(cur) >= 500:
            parcalar.append(cur.strip())
            cur = ""
    if cur.strip():
        parcalar.append(cur.strip())
    kel = [k.lower() for k in kelimeler if k and len(k) > 2][:40]

    def puan(p):
        pl = p.lower()
        s_ = sum(1 for k in kel if k in pl) + 0.5 * sum(pl.count(w) for w in ("%", "=", "result", "bulgu", "sonuç"))
        return s_ / (1 + 0.0005 * len(p))
    sirali = sorted(range(len(parcalar)), key=lambda i: -puan(parcalar[i]))
    secili, toplam = [], 0
    for i in sirali:
        if toplam + len(parcalar[i]) > sinir:
            continue
        secili.append(i)
        toplam += len(parcalar[i])
    return " … ".join(parcalar[i] for i in sorted(secili))


def tam_metin(oge, kelimeler=()):
    """Makalenin tam metninden konuyla ilgili bölümleri döndürür; olmazsa None.
    Sıra: arXiv HTML (arxiv.org/html, ar5iv) -> açık erişim PDF (arXiv PDF, OpenAlex/Semantic Scholar bağlantısı)."""
    aid = oge.get("arxiv") or arxiv_kimlik(oge.get("url", ""))
    ham = None
    if aid:
        temel = re.sub(r"v\d+$", "", aid)
        for adres in (f"https://arxiv.org/html/{aid}", f"https://ar5iv.labs.arxiv.org/html/{temel}"):
            try:
                t = html_metne(ag.metin(adres, zaman_asimi=20, deneme=1, maks_bayt=3_000_000), 300_000)
                if len(t) > 3000 and _metin_kalitesi(t):
                    ham = t
                    break
            except (ag.AgHata, ag.AgAtla):
                continue
    pdf = oge.get("pdf") or (f"https://arxiv.org/pdf/{aid}" if aid else None)
    if ham is None and pdf and guvenli_url(pdf):
        try:
            ham = pdf_metni(ag.getir(pdf, zaman_asimi=25, deneme=1, maks_bayt=6_000_000))
        except (ag.AgHata, ag.AgAtla):
            ham = None
    if not ham:
        return None
    return uygun_bolumler(ham, kelimeler) or None


def zenginlestir(oge, kelimeler=(), tam=False):
    """Özeti kısa web/kod kaynaklarında tam sayfa/README metnini ekler; tam=True ise makalenin tam metninden
    ilgili bölümleri `oge["tam"]` olarak ekler. Hata olursa sessizce özetle devam."""
    ag._yerel.hizli = True
    try:
        if tam and oge["tur"] == "makale" and (oge.get("arxiv") or oge.get("pdf")):
            t = tam_metin(oge, kelimeler)
            if t:
                oge["tam"] = t
        if oge["tur"] == "kod" and oge["kaynak"] == "github" and len(oge["ozet"]) < 900:
            ad = oge["baslik"]
            readme = ag.metin(f"https://api.github.com/repos/{ad}/readme",
                              baslik={"Accept": "application/vnd.github.raw+json"}, deneme=1, maks_bayt=200_000)
            oge["ozet"] = (oge["ozet"] + " README: " + _temiz(readme, 1800))[:2400]
        elif oge["tur"] == "web" and len(oge["ozet"]) < 400:
            oge["ozet"] = (oge["ozet"] + " " + sayfa_oku(oge["url"], 2200))[:2600]
    except (ag.AgHata, ag.AgAtla):
        pass
    finally:
        ag._yerel.hizli = False
    return oge
