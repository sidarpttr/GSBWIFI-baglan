import argparse
import getpass
import platform
import re
import subprocess
import sys
import time
from urllib.parse import urljoin, urlparse

import requests


BASE_URL        = "https://wifi.gsb.gov.tr/"
SSID            = "GSBWIFI"
CONNECT_TIMEOUT = 30  # saniye

_VIEW_STATE_RE = re.compile(
    r'name="javax\.faces\.ViewState"[^>]*value="([^"]+)"', re.IGNORECASE
)
_PRIMEFACES_SOURCE_RE = re.compile(
    r"""PrimeFaces\.ab\(\{[^}]*?s\s*:\s*['"]([^'"]+)['"][^}]*?\}""",
    re.IGNORECASE | re.DOTALL,
)

OS = platform.system()  # "Windows" | "Linux" | "Darwin"


def log(msg: str) -> None:
    print(f"  → {msg}")


DEFAULT_CREDS_FILE = "credentials.txt"


def load_credentials(filepath: str):
    try:
        with open(filepath, encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        return None, None
    except OSError as e:
        print(f"  ✗ Dosya okunamadı ({filepath}): {e}")
        return None, None

    if not lines:
        return None, None

    if any("=" in line for line in lines):
        data = {}
        for line in lines:
            if "=" in line:
                key, _, val = line.partition("=")
                data[key.strip().lower()] = val.strip()
        username = data.get("username") or data.get("kullanici") or data.get("tc")
        password = data.get("password") or data.get("parola") or data.get("sifre")
        return username, password

    username = lines[0] if len(lines) > 0 else None
    password = lines[1] if len(lines) > 1 else None
    return username, password


# ═══════════════════════════════════════════════════════════════════════════════
# Wi-Fi bağlantı katmanı
# ═══════════════════════════════════════════════════════════════════════════════

def _run(cmd: list) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


# ── Windows ───────────────────────────────────────────────────────────────────

def _wifi_connected_windows() -> bool:
    r = _run(["netsh", "wlan", "show", "interfaces"])
    return SSID in r.stdout


def _wifi_connect_windows() -> bool:
    # Profil var mı kontrol et
    r = _run(["netsh", "wlan", "show", "profiles"])
    if SSID not in r.stdout:
        log(f"'{SSID}' profili bulunamadı, açık ağ profili oluşturuluyor…")
        profile_xml = f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{SSID}</name>
    <SSIDConfig>
        <SSID><name>{SSID}</name></SSID>
        <nonBroadcast>false</nonBroadcast>
    </SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>auto</connectionMode>
    <MSM>
        <security>
            <authEncryption>
                <authentication>open</authentication>
                <encryption>none</encryption>
                <useOneX>false</useOneX>
            </authEncryption>
        </security>
    </MSM>
</WLANProfile>"""
        import tempfile, os
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".xml", delete=False, encoding="utf-8"
        ) as f:
            f.write(profile_xml)
            tmp = f.name
        try:
            _run(["netsh", "wlan", "add", "profile", f"filename={tmp}"])
        finally:
            os.unlink(tmp)

    r = _run(["netsh", "wlan", "connect", f"name={SSID}"])
    if r.returncode != 0:
        log(f"netsh bağlantı hatası: {r.stderr.strip()}")
        return False

    deadline = time.time() + CONNECT_TIMEOUT
    while time.time() < deadline:
        if _wifi_connected_windows():
            return True
        time.sleep(2)
    return False


# ── Linux (nmcli) ─────────────────────────────────────────────────────────────

def _nmcli_available() -> bool:
    return _run(["which", "nmcli"]).returncode == 0


def _wifi_connected_linux_nm() -> bool:
    r = _run(["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"])
    return any(
        line.startswith("yes:") and SSID in line
        for line in r.stdout.splitlines()
    )


def _wifi_connect_linux_nm() -> bool:
    r = _run(["nmcli", "dev", "wifi", "connect", SSID])
    if r.returncode != 0:
        log(f"nmcli hatası: {r.stderr.strip()}")
        return False
    deadline = time.time() + CONNECT_TIMEOUT
    while time.time() < deadline:
        if _wifi_connected_linux_nm():
            return True
        time.sleep(2)
    return False


def _iwconfig_available() -> bool:
    return _run(["which", "iwconfig"]).returncode == 0


def _wifi_connected_linux_iw() -> bool:
    r = _run(["iwconfig"])
    return SSID in r.stdout


def _wifi_connect_linux_iw() -> bool:
    iface = None
    for line in _run(["iwconfig"]).stdout.splitlines():
        if "IEEE 802.11" in line or "ESSID" in line:
            iface = line.split()[0]
            break
    if not iface:
        log("Kablosuz arayüz bulunamadı (iwconfig).")
        return False
    _run(["sudo", "iwconfig", iface, "essid", SSID])
    _run(["sudo", "dhclient", iface])
    deadline = time.time() + CONNECT_TIMEOUT
    while time.time() < deadline:
        if _wifi_connected_linux_iw():
            return True
        time.sleep(2)
    return False


# ── macOS ─────────────────────────────────────────────────────────────────────

def _wifi_iface_macos():
    r = _run(["networksetup", "-listallhardwareports"])
    lines = r.stdout.splitlines()
    for i, line in enumerate(lines):
        if "Wi-Fi" in line or "AirPort" in line:
            for j in range(i + 1, min(i + 4, len(lines))):
                m = re.search(r"Device:\s+(\S+)", lines[j])
                if m:
                    return m.group(1)
    return None


def _wifi_connected_macos(iface: str) -> bool:
    r = _run(["networksetup", "-getairportnetwork", iface])
    return SSID in r.stdout


def _wifi_connect_macos() -> bool:
    iface = _wifi_iface_macos()
    if not iface:
        log("Wi-Fi arayüzü bulunamadı (networksetup).")
        return False
    r = _run(["networksetup", "-setairportnetwork", iface, SSID])
    if r.returncode != 0:
        log(f"networksetup hatası: {r.stderr.strip()}")
        return False
    deadline = time.time() + CONNECT_TIMEOUT
    while time.time() < deadline:
        if _wifi_connected_macos(iface):
            return True
        time.sleep(2)
    return False

def is_connected() -> bool:
    if OS == "Windows":
        return _wifi_connected_windows()
    elif OS == "Linux":
        if _nmcli_available():
            return _wifi_connected_linux_nm()
        elif _iwconfig_available():
            return _wifi_connected_linux_iw()
    elif OS == "Darwin":
        iface = _wifi_iface_macos()
        return _wifi_connected_macos(iface) if iface else False
    return False


def connect_to_gsbwifi() -> bool:
    log(f"'{SSID}' ağına bağlanılıyor… (OS: {OS})")

    if is_connected():
        log(f"Zaten '{SSID}' ağına bağlısınız.")
        return True

    if OS == "Windows":
        ok = _wifi_connect_windows()
    elif OS == "Linux":
        if _nmcli_available():
            ok = _wifi_connect_linux_nm()
        elif _iwconfig_available():
            ok = _wifi_connect_linux_iw()
        else:
            log("nmcli veya iwconfig bulunamadı. Lütfen NetworkManager kurun.")
            return False
    elif OS == "Darwin":
        ok = _wifi_connect_macos()
    else:
        log(f"Desteklenmeyen işletim sistemi: {OS}")
        return False

    if ok:
        log(f"'{SSID}' ağına başarıyla bağlanıldı.")
        time.sleep(2)  
    else:
        log(f"'{SSID}' ağına bağlanılamadı ({CONNECT_TIMEOUT}s timeout).")
    return ok

def resolve(path: str) -> str:
    return path if urlparse(path).scheme else urljoin(BASE_URL, path)


def decode_html(value: str) -> str:
    for entity, char in [
        ("&amp;", "&"), ("&quot;", '"'), ("&#39;", "'"),
        ("&colon;", ":"), ("&nbsp;", " "), ("&#47;", "/"), ("&#58;", ":"),
    ]:
        value = value.replace(entity, char)
    return value


def extract_view_state(html: str) -> str:
    m = _VIEW_STATE_RE.search(html)
    return m.group(1) if m else ""


def normalize_location(location) -> None:
    if not location:
        return None
    try:
        parsed = urlparse(location)
        resolved = parsed if parsed.scheme else urlparse(urljoin(BASE_URL, location))
        if resolved.netloc and resolved.netloc != urlparse(BASE_URL).netloc:
            return location
        return f"{resolved.path}?{resolved.query}" if resolved.query else resolved.path
    except Exception:
        return location


def looks_like_max_device(body: str, norm_loc) -> bool:
    if "Maksimum Cihaz Hakkı Dolu" in body:
        return True
    if "Maksimum giriş sayısına ulaştınız" in body:
        return True
    if norm_loc and norm_loc.startswith("/maksimumCihazHakkiDolu"):
        return True
    return False


def resolve_max_device(session: requests.Session, html: str, location_hint) -> bool:
    log("Önceki oturumu kapatmak için form analiz ediliyor…")
    view_state = extract_view_state(html)

    form_match = re.search(
        r'<form[^>]*action="([^"]*maksimumCihazHakkiDolu[^"]*)"[^>]*>([\s\S]*?Sonlandır[\s\S]*?)</form>',
        html, re.IGNORECASE,
    )
    if not form_match:
        log("Sonlandırma formu bulunamadı.")
        log(f"Sayfa başlangıcı: {html[:300]}")
        return False

    action_raw = form_match.group(1) or "/maksimumCihazHakkiDolu.html"
    form_html  = form_match.group(0) or ""

    btn_match = re.search(
        r'<button[^>]*id="([^"]+)"[^>]*>\s*<span[^>]*>Sonlandır</span>',
        form_html, re.IGNORECASE | re.DOTALL,
    )
    source = btn_match.group(1) if btn_match else None
    if not source:
        pf = _PRIMEFACES_SOURCE_RE.search(form_html)
        source = pf.group(1) if pf else None
    if not source:
        log("Sonlandırma butonu bulunamadı.")
        return False

    button_name = None
    if btn_match:
        nm = re.search(r'name="([^"]+)"', btn_match.group(0), re.IGNORECASE)
        button_name = nm.group(1) if nm else None
    button_param_key = button_name or source

    form_name_m = re.search(r'<form[^>]*name="([^"]+)"', form_html, re.IGNORECASE)
    form_name   = form_name_m.group(1) if form_name_m else None

    payload = {
        "javax.faces.partial.ajax":    "true",
        "javax.faces.partial.execute": "@all",
        "javax.faces.partial.render":  "@all",
        "javax.faces.source":          source,
        button_param_key:              button_param_key,
    }
    for m in re.finditer(
        r'<input[^>]+type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"',
        form_html, re.IGNORECASE,
    ):
        name, value = m.group(1), decode_html(m.group(2) or "")
        if name and name not in payload:
            payload[name] = value

    if view_state and "javax.faces.ViewState" not in payload:
        payload["javax.faces.ViewState"] = view_state
    if form_name and form_name not in payload:
        payload[form_name] = form_name

    ajax_resp = session.post(
        resolve(action_raw),
        data=payload,
        allow_redirects=False,
        timeout=(30, 60),
        headers={
            "Content-Type":     "application/x-www-form-urlencoded",
            "Faces-Request":    "partial/ajax",
            "X-Requested-With": "XMLHttpRequest",
            "Accept":           "application/xml, text/xml, */*; q=0.01",
            "Referer":          resolve(location_hint or "maksimumCihazHakkiDolu.html"),
            "Origin":           BASE_URL.rstrip("/"),
        },
    )

    resp_text = ajax_resp.text
    log(f"Sonlandırma isteği gönderildi (status: {ajax_resp.status_code}).")
    log(f"Sunucu cevabı (ilk 200): {resp_text[:200]}")

    redirect_m = re.search(r'<redirect\s+url="([^"]+)"', resp_text)
    if redirect_m:
        redirect_uri = resolve(decode_html(redirect_m.group(1)))
        session.get(redirect_uri, allow_redirects=True, timeout=(30, 60))
        log(f"Yönlendirme takip edildi: {urlparse(redirect_uri).path}")
        return True

    return ajax_resp.status_code < 400


def portal_login(username: str, password: str, attempt: int = 0, release_retries: int = 0) -> None:
    if attempt == 0:
        log("Portal girişi başlatılıyor…")
    else:
        log(f"Portal girişi tekrar deneniyor (deneme {attempt + 1}/3)…")

    if attempt > 2:
        raise RuntimeError("Maksimum cihaz limiti otomatik çözülemedi.")

    session = requests.Session()
    session.headers.update({
        "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "tr-TR,tr;q=0.8,en-US;q=0.5,en;q=0.3",
        "User-Agent":      "Yurtpal/1.0 (Python)",
    })

    login_uri = BASE_URL + "login.html"

    log("login.html alınıyor…")
    get_resp = session.get(login_uri, allow_redirects=True, timeout=(30, 60))
    if get_resp.status_code >= 400:
        raise RuntimeError(f"login.html erişilemedi: {get_resp.status_code}")

    view_state = extract_view_state(get_resp.text)

    log("Kimlik bilgileri gönderiliyor…")
    post_resp = session.post(
        BASE_URL + "j_spring_security_check",
        data={
            "j_username":            username,
            "j_password":            password,
            "javax.faces.ViewState": view_state,
        },
        allow_redirects=False,
        timeout=(30, 60),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer":      login_uri,
            "Origin":       BASE_URL.rstrip("/"),
        },
    )

    body         = post_resp.text
    raw_location = post_resp.headers.get("location")
    norm_loc     = normalize_location(raw_location)

    if not looks_like_max_device(body, norm_loc) and not body.strip() and raw_location:
        r = session.get(resolve(raw_location), allow_redirects=True, timeout=(30, 60))
        if r.status_code < 400:
            body = r.text

    if looks_like_max_device(body, norm_loc):
        log("Maksimum cihaz uyarısı algılandı, önceki oturum kapatılıyor…")
        if not body.strip() and raw_location:
            r = session.get(resolve(raw_location), allow_redirects=True, timeout=(30, 60))
            body = r.text if r.status_code < 400 else ""
        if not body.strip():
            raise RuntimeError("Maksimum cihaz sayfası alınamadı.")

        if resolve_max_device(session, body.strip(), norm_loc):
            delay = 2 << min(release_retries, 3)
            log(f"Oturum kapatıldı, {delay} saniye bekleniyor…")
            time.sleep(delay)
            if release_retries >= 3:
                raise RuntimeError("Oturum kapatıldı ama 3 denemeden sonra giriş yapılamadı.")
            portal_login(username, password, attempt + 1, release_retries + 1)
            return

        raise RuntimeError("Maksimum cihaz hakkı dolu, otomatik müdahale başarısız.")

    log(f"Sunucudan yanıt alındı (status: {post_resp.status_code}).")
    log("Portal girişi tamamlandı.")

def main() -> None:
    print('''
     .88888.  .d88888b   888888ba  dP   dP   dP dP  88888888b dP 
    d8'   `88 88.    "'  88    `8b 88   88   88 88  88        88 
    88        `Y88888b. a88aaaa8P' 88  .8P  .8P 88 a88aaaa    88 
    88   YP88       `8b  88   `8b. 88  d8'  d8' 88  88        88 
    Y8.   .88 d8'   .8P  88    .88 88.d8P8.d8P  88  88        88 
    `88888'   Y88888P   88888888P 8888' Y88'   dP  dP        dP                                                             
                                                             ''')
    parser = argparse.ArgumentParser(description="GSB Wi-Fi Otomatik Bağlantı ve Portal Girişi")
    parser.add_argument("--username",  "-u", help="TC kimlik no / kullanıcı adı")
    parser.add_argument("--password",  "-p", help="Parola")
    parser.add_argument("--file",      "-f", default=DEFAULT_CREDS_FILE,
                        help=f"Kimlik bilgisi dosyası (varsayılan: {DEFAULT_CREDS_FILE})")
    parser.add_argument("--skip-wifi",       action="store_true",
                        help="Wi-Fi bağlantısını atla, sadece portal girişi yap")
    args = parser.parse_args()

    username = args.username
    password = args.password

    if not username or not password:
        file_user, file_pass = load_credentials(args.file)
        if file_user or file_pass:
            log(f"Kimlik bilgileri '{args.file}' dosyasından okundu.")
        username = username or file_user
        password = password or file_pass

    if not username:
        username = input("Kullanıcı adı (TC No): ").strip()
    if not password:
        password = getpass.getpass("Parola: ")

    if not username or not password:
        print("Hata: kullanıcı adı ve parola zorunludur.")
        sys.exit(1)

    print(f"\n[GSB Wi-Fi — {OS}]")

    if not args.skip_wifi:
        print("\n[1/2] Wi-Fi Bağlantısı")
        if not connect_to_gsbwifi():
            print(f"\n✗ '{SSID}' ağına bağlanılamadı.")
            print("  İpucu: --skip-wifi ile bu adımı atlayabilirsiniz.")
            sys.exit(1)
    else:
        log("Wi-Fi adımı atlandı.")

    print("\n[2/2] Portal Girişi")
    try:
        portal_login(username, password)
        print("\n✓ Giriş başarılı! İnternet bağlantınız aktif.\n")
    except RuntimeError as exc:
        print(f"\n✗ Portal girişi başarısız: {exc}\n")
        sys.exit(1)
    except requests.RequestException as exc:
        print(f"\n✗ Ağ hatası: {exc}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()