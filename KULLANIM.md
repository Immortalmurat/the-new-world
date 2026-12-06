# Öz-Gelişim Ajanı — Kullanım

Gereksinim: Python 3.10+ (yalnızca standart kütüphane; paket kurulumu YOK).

## Başlatma
```
python baslat.py                 # gerçek mod: arayüz tarayıcıda açılır (varsayılan http://127.0.0.1:8765)
python baslat.py --demo          # çevrimdışı sahte dünya (ağ/LLM gerekmez), veri_demo/ klasöründe
python baslat.py --port 9000 --tarayici-yok
```
Kapatmak için terminalde Ctrl+C (ajan güvenle durur; kaldığı yer kuyruktan sürer).

## Anahtarlar
`.env.ornek` dosyasını `.env` olarak kopyalayıp GEMINI / ANTHROPIC / OPENAI anahtarlarından birini yazın.
Anahtar yoksa ajan yine çalışır (sezgisel mod), ama bilgi kalitesi ve öz-sınav zayıf olur. Saatlik LLM çağrı sınırı
`ayar.json -> llm.saatlik_limit` (150).

## Arayüzde
- Konu ekle → ajan rubrik çıkarır, makale/kaynak okur, **şarj barı** 0→100 dolar. Dolunca öz-sınav yapar;
  yetersizse **izin kartı** çıkar: "İzin ver" → yeni, daha derin başlıklar eklenir, bar 100'ü aşar (altın renk).
- "Otomatik izin" (konu başına) veya `ayar.json -> guvenlik.otomatik_asim_izni: true` (hepsi) izni sormadan verir.
- F tuşu / tam ekran düğmesi, koyu/açık tema.

## Veri nerede (veri/)
`ajan.sqlite` (sıkıştırılmış bilgi kartları, kuyruk=kontrol noktası), `yedek/` (DB + kod zip'leri, döner),
`gunluk.jsonl`, `kalp.json`. Öğrenilen bilgi kod olarak: `bilgi/<konu>/bilgi.py` + `INDEKS.md` (diğer yapay zekâlar için).

## Notlar
- Google Scholar bot engeli nedeniyle varsayılan KAPALI (`kaynaklar.scholar`); OpenAlex, Semantic Scholar, arXiv,
  Crossref, Wikipedia, GitHub, DuckDuckGo açıktır.
- Testler: `python -m unittest discover -s testler -t .` (≈1–2 dk, ağ gerektirmez).

## Strateji öğrenmesi paneli
Arayüzde "Strateji öğrenmesi": hangi kaynak ve sorgu türünün ne kadar yeni bilgi getirdiği (ort. değer, elenen %, boş arama %).
Ajan bunu kendi başına kullanır; ayar gerekmez. Yaklaşık 10 öğrenilmiş kaynaktan sonra karar vermeye başlar.

## Otonom Geliştirme
Arayüzde "Otonom Geliştirme": bir .html dosyasının yolunu yaz (ya da dosya yükle), isteğe bağlı hedef ve araştırma konusu gir, "Geliştirmeyi başlat".
Bilgisayarında Chrome veya Edge kurulu olmalı (ölçüm için). Ajan her turda dosyayı ölçer, bir iyileştirme dener, daha iyiyse tutar, değilse geri alır.
Orijinal dosyaya dokunulmaz; memnun kalınca "Orijinale uygula" (önce yedek alınır). Kart üzerinde puan geçmişi, ekran görüntüsü ve hangi odakların işe yaradığı görünür.
