# AI_OKUBENI — Mimari (diğer yapay zekâlar ve araçlar için)

Amaç: kullanıcı olmadan çalışan, kendini geliştiren araştırma/öğrenme ajanı. Yalnızca Python stdlib. Bu bileşen
büyük bir projenin PARÇASIDIR; birleştirme noktaları: `ajan.dongu.Ajan` (çalıştırma), `ajan.depo.Depo` (durum),
`bilgi/<konu>/bilgi.py` (öğrenilenin kod hâli), `ajan/sunucu.py` (HTTP API), `eklentiler/dusunme.py` (takılabilir strateji).

## Süreçler
`baslat.py` (süpervizör, ajan paketini import etmez) → `python -m ajan.calistir` (işçi: `dongu.ana`) → web arayüzü
(127.0.0.1, `ajan/sunucu.py`). Çıkış kodu 0=normal, 75=yama sonrası yeniden başlat. Çökmede geri çekilmeli yeniden
başlatma; yama sonrası `OZ_YAMA_PENCERE` (90 sn) içinde çökerse `yama-oncesi` zip'e otomatik dönüş; 5 dk'da 5 çökme →
`iyi_bilinen.zip`; kalp atışı (`veri/kalp.json`) 180 sn eskirse işçi öldürülüp yeniden açılır.

## Dosya haritası
| Dosya | Görev |
|---|---|
| `ajan/ayar.py` | yollar, ayar.json, .env, `OZ_*` ortam değişkenleri |
| `ajan/gunluk.py` | JSONL günlük + bellek halkası; `imza(exc)` hata parmak izi |
| `ajan/depo.py` | SQLite (WAL): konu, kart (zlib), kaynak, kod, sira (=kontrol noktası), onay, ders, dusunce, meta |
| `ajan/yedek.py` | DB/kod yedekleri, döndürme, zip yol-gezinmesi koruması |
| `ajan/ag.py` | HTTP + yeniden deneme + host başına devre kesici |
| `ajan/llm.py` | Gemini/Anthropic/OpenAI-uyumlu(Ollama)/sahte; saatlik limit; `json_cikar`, `kod_cikar` |
| `ajan/kaynaklar.py` | OpenAlex, S2, arXiv, Crossref, Wikipedia, GitHub, DDG, (opsiyonel) Scholar; SSRF koruması |
| `ajan/ilerleme.py` | rubrik, kart→başlık eşleme, şarj barı hesabı (100'ü aşabilir) |
| `ajan/ogrenme.py` | rubrik kurma/genişletme, sorgu üretimi, damıtma, bilgiyi koda dönüştürme (`kod_dogrula`), öz-sınav, düşünme |
| `ajan/onarim.py` | hata sınıflama + öğrenen eylem seçimi, önleyici bakım, güvenli yama hattı, eklenti iyileştirme |
| `ajan/dongu.py` | ana döngü, görev işleyicileri, milestone tetikleyiciler, eklenti çalıştırıcı (ayrı süreç) |
| `ajan/sunucu.py` + `ajan/arayuz/index.html` | API ve tek dosyalık arayüz |
| `ajan/sahte.py` | çevrimdışı sahte LLM/HTTP (demo ve testler) |
| `eklentiler/dusunme.py` | `sonraki_adim(ctx)->dict|None`; ajan bunu araştırma çıktısından yeniden yazabilir |

## Temel mekanizmalar
- **Şarj barı**: konu için LLM (veya sezgisel) rubrik = ağırlıklı başlıklar × seviye. Kartlar başlıklara eşlenir; doygunluk
  eğrisiyle %'ye çevrilir. Seviye 1 dolunca: damıtma → öz-sınav (3 LLM çağrısı); skor < 0.75 ise `onay(sinir_asimi)`;
  onay → `rubrik_genislet` (seviye+1) → bar >100. Ret → konu 'yeterli'.
- **Öz-onarım**: hata → imza → sabit eylem sözlüğü (bekle_tekrar, kaynak_degistir, sorgu_degistir, parti_kucult,
  llm_atla, db_onar, atla). Başarı/başarısızlık sayaçları (`ders`) sırayı yeniden dizer; dizi daima `atla` ile biter.
  LLM kota hatası görevi tüketmez, bekler. Aynı imza 3 kez atlanırsa "Hata çözümü: …" araştırma konusu açılır ve LLM yaması denenir.
- **Güvenli yama**: yalnızca `ajan/`, `eklentiler/` içindeki .py; çekirdek güvenlik dosyaları korumalı; AST + tam test
  paketi yalıtılmış kopyada geçmeli; önce kod+DB yedeği; atomik yazma; çökmede süpervizör geri alır.
- **Bilgi→kod**: LLM'in yazdığı modül `kod_dogrula` ile (import beyaz listesi, yasak adlar, "AÇIKLAMA" docstring,
  `_test()`, `-I` alt süreç + rlimit + zaman aşımı) doğrulanır; kartlar ~140 karaktere sıkıştırılır.
- **Güvenlik**: güvenilmeyen metin önüne enjeksiyon-koruma ön yazısı; arayüz yalnızca textContent; CSRF jetonu + Host/Origin denetimi + CSP.

## Ortam değişkenleri
`OZ_KOK`, `OZ_VERI`, `OZ_SAHTE`, `OZ_SAHTE_HATA`, `OZ_PORT`, `OZ_TARAYICI`, `OZ_YAMA_TESTI`, `OZ_YAMA_PENCERE`.

## Test
`python -m unittest discover -s testler -t .` (122 test; ağ ve gerçek LLM gerekmez).

## Strateji öğrenmesi (ajan/strateji.py)
LLM'siz verim ölçümü: her kaynak ve sorgu türü için "yeni kart x kalite" değerinin EMA'sı tutulur (SQLite meta, `verim_v1`).
Kararlar: düşük verimli kaynak arka plana alınır (her 4. aramada yoklanır), verimli kaynaktan daha çok sonuç istenir,
sorgu türleri UCB1 ile sıralanır. Sorgu türleri `tur` alanıyla işaretlenir (terim, baslik, llm, sablon, alternatif, eklenti...).
Not: modül adı `veri` ile başlamamalı (test kopyası `veri*` desenini dışlar).

## Otonom Geliştirme (ajan/gelistir.py)
Seçilen HTML/three.js dosyasını ölçerek ilerletir. Döngü: ölç (başsız Chrome/Edge, DevTools Protocol: hata, ekran görüntüsü, gerçek kare hızı,
animasyon) -> odak seç (UCB) -> LLM'den küçük "ara/yerine" yamaları iste -> uygula -> yeniden ölç -> kabul/geri al.
Kabul: yeni hata/boş görüntü/animasyon kaybı/kare hızında %40+ düşüş YOK ve puan >= +1 (eşitse LLM yargıcı). Orijinal dosya korunur;
çalışma kopyaları veri/gelistirme/<id>/ altında. Araştırma ajanının ilgili konu kartları istemlere bilgi olarak girer.
Ayarlar (ayar.json): gelistirme.etkin, gelistirme.aralik (sn), gelistirme.olcum_sn, gelistirme.tarayici (yol) / OZ_TARAYICI.
