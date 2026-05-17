# GSB Wi-Fi Otomatik Giriş

GSBWIFI ağına bağlanıp portal girişini otomatik yapan Python scripti.

---

## Kurulum

```bash
pip install requests
```

---

## Kullanım

`credentials.txt` dosyasını oluşturun:

```
username=12345678901
password=SIFRENIZ
```

Scripti çalıştırın:

```bash
python main.py
```

---

## Seçenekler

| Parametre | Açıklama |
|---|---|
| `-f dosya.txt` | Farklı bir kimlik bilgisi dosyası kullan |
| `-u TC_NO` | Kullanıcı adını doğrudan gir |
| `-p SIFRE` | Parolayı doğrudan gir |
| `--skip-wifi` | Wi-Fi bağlantısını atla, sadece portal girişi yap |

---

## Notlar

- Kimlik bilgisi bulunamazsa script kullanıcı adı ve parolayı elle sorar.
- Maksimum cihaz limitine ulaşılırsa önceki oturum otomatik kapatılır ve tekrar giriş denenir.
- Linux'ta Wi-Fi bağlantısı için `nmcli` (NetworkManager) kurulu olmalıdır.