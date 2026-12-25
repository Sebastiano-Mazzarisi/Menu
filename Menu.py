from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "locali.json"
INPUT = ROOT / "ingresso"
CURRENT = ROOT / "menu"
ARCHIVE = ROOT / "archivio"
LOGOS = ROOT / "loghi"
PROFILE = ROOT / "profilo"
DATA = ROOT / "dati"
# FILE TEMPORANEI (dal 09/11/2026, richiesta di Nino): tutto ciò che serve solo durante un giro e poi
# si butta (foto appena scaricate, parti dei menu, foto ingrandite per l'OCR, cartelle di lavoro
# dei video, schermate di diagnostica, cache del browser) va in C:\Temp\Menu, FUORI da Dropbox:
# così Dropbox non deve sincronizzare e poi cancellare migliaia di file a ogni giro.
TEMP = Path(r"C:\Temp\Menu") if sys.platform == "win32" else Path(tempfile.gettempdir()) / "Menu"
try:
    TEMP.mkdir(parents=True, exist_ok=True)
except OSError:  # C:\Temp non creabile (permessi): cartella temporanea normale di Windows
    TEMP = Path(tempfile.gettempdir()) / "Menu"
    TEMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(TEMP)  # anche tempfile.mkdtemp (video del PDF, Reel, Storia) lavora qui
ERRORS = TEMP / "errori"  # schermate di diagnostica (tenute 2 giorni): prima erano in Menu\errori
BROWSER_CACHE = TEMP / "cache-browser"  # cache del browser: prima dentro profilo\ (in Dropbox)
# vecchie posizioni in Dropbox: svuotate una volta da make_folders (vedi sotto)
OLD_TEMP_PLACES = (ROOT / "errori", DATA / "catture", DATA / "ocr_temp.png")
STATE = DATA / "stato.json"
MONITOR_ORDER = DATA / "ordine_monitor.json"  # ordine delle righe del Monitor quando vi si preme un pulsante
IN_PROGRESS = DATA / "in_corso.json"  # locale che si sta controllando adesso (pallina gialla nel Monitor)
OUTPUT = ROOT / "Menu.html"
WEB_PAGE = ROOT / "index.html"  # pagina pubblicata su GitHub Pages (cellulare)
# stessa pagina per l'amministratore: aperta con ?v=57 la pagina passa qui, così "+Home" salva
# un indirizzo che contiene già l'amministratore (iPhone a volte perde la parte "?v=57")
ADMIN_PAGE = ROOT / "admin.html"
WEB_URL = "https://sebastiano-mazzarisi.github.io/Menu/"
ICONS = ROOT / "icone"
# logo del sito: nel titolo al posto della scritta "Menu" e icona dell'app ("Aggiungi a Home");
# se manca si usa il vecchio loghi/Menu.jpg
APP_LOGO = LOGOS / "Logo-Menu.jpg" if (LOGOS / "Logo-Menu.jpg").exists() else LOGOS / "Menu.jpg"
SONG = "Menu.mp3"  # nella cartella Menu: musica che parte cliccando sul logo del titolo (se manca, logo non cliccabile)
TITLE_LOGO = "logo-titolo.png"  # in icone/: il logo ritagliato (senza bordo bianco) per il titolo
ICON_SIZES = {"icona-512.png": 512, "icona-192.png": 192, "icona-180.png": 180, "favicon.png": 64}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
TEXT_EXTENSION = ".json"  # menu testuali letti da un sito (es. Pane & Co)
MENU_EXTENSIONS = IMAGE_EXTENSIONS | {TEXT_EXTENSION}
MONTHS = {"gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6, "luglio": 7,
          "agosto": 8, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12}


def remove_file(path: Path) -> bool:
    """Cancella un file di lavoro senza mai fermare il programma.

    Su Windows un file appena creato può restare bloccato per qualche istante
    (Dropbox che lo sincronizza, l'antivirus, il programma che lo ha letto):
    si riprova per circa 3 secondi e, se è ancora occupato, lo si lascia lì.
    Verrà tolto in un giro successivo o ignorato: non è mai un motivo per fermarsi."""
    for attempt in range(6):
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError:
            time.sleep(0.5)
        except OSError:
            break
    print(f"  (file {path.name} occupato da un altro programma: lo lascio, verrà tolto più avanti)")
    return False


def move_file(source: Path, target: Path) -> Path:
    """Sposta un file anche da un disco all'altro (es. da C:\\Temp\\Menu a Dropbox): Path.replace
    funziona solo sullo stesso disco, quindi se fallisce si copia e si cancella l'originale."""
    try:
        source.replace(target)
    except OSError:
        shutil.move(str(source), str(target))
    return target


def slugify(value: str) -> str:
    clean = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", clean.lower()).strip("-") or "locale"


def make_folders() -> None:
    for folder in (INPUT, CURRENT, ARCHIVE, LOGOS, PROFILE, ERRORS, DATA, TEMP):
        folder.mkdir(parents=True, exist_ok=True)
    # le schermate di diagnostica servono solo per pochi giorni: tolgo quelle più vecchie di 2 giorni
    limit = datetime.now().timestamp() - 2 * 86400
    for item in ERRORS.glob("*.png"):
        try:
            if item.stat().st_mtime < limit:
                item.unlink()
        except OSError:
            pass
    # cartelle di lavoro dei video rimaste da un giro interrotto (finestra chiusa, PC spento)
    for leftover in TEMP.glob("menu-*"):
        try:
            if leftover.is_dir() and leftover.stat().st_mtime < datetime.now().timestamp() - 86400:
                shutil.rmtree(leftover, ignore_errors=True)
        except OSError:
            pass
    # i file temporanei stavano in Dropbox fino all'08/11/2026: le vecchie copie si tolgono
    for old in OLD_TEMP_PLACES:
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
        elif old.exists():
            remove_file(old)
    # vecchia cache del browser dentro profilo\Default (ora in C:\Temp\Menu\cache-browser)
    for name in ("Cache", "Code Cache", "GPUCache"):
        old = PROFILE / "Default" / name
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def image_date(path: Path) -> date:
    patterns = (r"(20\d{2})[-_](\d{2})[-_](\d{2})", r"(\d{2})[-_](\d{2})[-_](20\d{2})")
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, path.stem)
        if match:
            parts = [int(piece) for piece in match.groups()]
            try:
                return date(parts[0], parts[1], parts[2]) if index == 0 else date(parts[2], parts[1], parts[0])
            except ValueError:
                pass
    return datetime.fromtimestamp(path.stat().st_mtime).date()


AUXILIARY_FILES = ("_avviso_controllo",)  # file di servizio: non sono mai un menu


def newest_image(folder: Path) -> Path | None:
    images = [item for item in folder.glob("*") if item.is_file() and item.suffix.lower() in MENU_EXTENSIONS
              and not any(mark in item.stem for mark in AUXILIARY_FILES)]
    # prima il menu di oggi; un menu con data futura (es. evento di domenica pubblicato il
    # sabato) non prende il posto di quello di oggi, ma vale più dei menu dei giorni passati
    today = date.today()
    return max(images, key=lambda item: (image_date(item) == today, image_date(item), item.stat().st_mtime),
               default=None)


def copy_current(shop: dict[str, Any], source: Path, menu_day: date) -> Path:
    extension = source.suffix.lower() if source.suffix.lower() in MENU_EXTENSIONS else ".jpg"
    for old in CURRENT.glob(f"{shop['id']}.*"):
        if old.suffix.lower() != extension and old.suffix.lower() in MENU_EXTENSIONS:
            remove_file(old)
    target = CURRENT / f"{shop['id']}{extension}"
    changed = not target.exists() or file_hash(target) != file_hash(source)
    if changed:
        shutil.copy2(source, target)
        archive_folder = ARCHIVE / shop["id"]
        archive_folder.mkdir(parents=True, exist_ok=True)
        archive = archive_folder / f"{menu_day.isoformat()}_{datetime.now():%H%M%S}{extension}"
        shutil.copy2(source, archive)
    return target


def remove_current(shop: dict[str, Any]) -> None:
    """Rimuove soltanto le copie generate; ingresso e archivio restano intatti."""
    for candidate in CURRENT.glob(f"{shop['id']}.*"):
        if candidate.is_file() and candidate.suffix.lower() in MENU_EXTENSIONS:
            remove_file(candidate)


@dataclass
class Result:
    image: Path | None
    menu_day: date | None
    source: str
    checked_at: str
    error: str = ""


EXPAND_JS = """(selector) => {
 const root = document.querySelector(selector);
 if (!root) return false;
 const more = [...root.querySelectorAll('[role=button], span, div')].find(el =>
   /^(altro|mostra altro|see more)\\s*(\\.\\.\\.|…)?$/i.test((el.textContent || '').trim()) && el.children.length <= 1);
 if (!more) return false;
 more.click();
 return true;
}"""


def expand_more(page: Any, selector: str) -> None:
    """Apre "Altro..." / "See more" finché il testo del post è completo (i menu lunghi
    Facebook li divide in più parti). Il clic è fatto da JavaScript, così non lo blocca
    nessuna finestra sovrapposta."""
    for _ in range(4):
        try:
            if not page.evaluate(EXPAND_JS, selector):
                return
        except Exception:
            return
        page.wait_for_timeout(900)


# descrizioni automatiche delle foto che Facebook mette nel testo del post ("Potrebbe essere
# un'immagine raffigurante matrice di biglietti e testo"): non sono del locale, si tolgono
PHOTO_DESCRIPTION = re.compile(
    r"\s*(?:potrebbe essere (?:un['’]immagine|una foto|un['’]illustrazione|un grafico|un meme|un primo piano|"
    r"un['’]opera d['’]arte|una schermata)|may be (?:an image|a photo|a graphic|an illustration|a meme|a closeup|"
    r"art|a screenshot))\b[^\n]*|\s*(?:nessuna descrizione della foto disponibile|no photo description available)\.?",
    re.IGNORECASE)


def strip_photo_descriptions(text: str) -> str:
    """Toglie le descrizioni automatiche delle foto di Facebook (vedi PHOTO_DESCRIPTION)."""
    return PHOTO_DESCRIPTION.sub("", text or "").strip()


def clean_post_text(text: str) -> str:
    """Toglie i comandi di Facebook rimasti in fondo al testo: "… Altro...", "Vedi meno", "See less".
    Le lettere "decorative" che molti locali usano nei post (𝐌𝐄𝐍𝐔, 𝟑 𝐍𝐎𝐕𝐄𝐌𝐁𝐑𝐄, 𝑨𝑵𝑪𝑯𝑬) diventano
    lettere e numeri normali (NFKC), altrimenti i controlli "è un menu?" non le riconoscono."""
    import unicodedata
    text = "".join(unicodedata.normalize("NFKC", c) if 0x1D400 <= ord(c) <= 0x1D7FF else c for c in (text or ""))
    text = strip_photo_descriptions(text)
    return re.sub(r"\s*(…|\.\.\.)?\s*(altro|mostra altro|see more|vedi meno|mostra meno|see less)\s*(\.\.\.|…)?\s*$",
                  "", text or "", flags=re.IGNORECASE).strip()


def dismiss_dialogs(page: Any) -> None:
    """Chiude le finestre che coprono la pagina: cookie di Facebook/Instagram (rifiuta quelli
    facoltativi) e l'invito ad accedere. Senza questo i post restano nascosti dietro."""
    for label in ("Rifiuta cookie facoltativi", "Decline optional cookies", "Rifiuta i cookie facoltativi",
                  "Consenti solo i cookie essenziali", "Only allow essential cookies"):
        try:
            button = page.get_by_role("button", name=label).first
            if button.is_visible(timeout=500):
                button.click(timeout=2000)
                page.wait_for_timeout(1500)
                break
        except Exception:
            continue
    for selector in ("div[role='dialog'] [aria-label='Chiudi']", "div[role='dialog'] [aria-label='Close']"):
        try:
            close = page.locator(selector).first
            if close.is_visible(timeout=500):
                close.click(timeout=2000)
                page.wait_for_timeout(1000)
        except Exception:
            continue


# foto grande al centro del visualizzatore delle storie (non avatar né miniature laterali)
STORY_IMAGE_JS = """() => {
 const imgs = [...document.querySelectorAll('img')].filter(img => {
   const r = img.getBoundingClientRect(); const s = getComputedStyle(img);
   return img.complete && img.naturalWidth >= 200 && img.naturalHeight >= 200 && r.width >= 200
     && r.height >= 200 && s.visibility !== 'hidden' && s.display !== 'none'
     && r.right > innerWidth * .35 && r.left < innerWidth * .75 && r.top < innerHeight && r.bottom > 0;
 });
 imgs.sort((a, b) => { const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
   return y.width * y.height - x.width * x.height; });
 return imgs.length ? {src: imgs[0].currentSrc || imgs[0].src, alt: imgs[0].alt || '',
   w: imgs[0].naturalWidth, h: imgs[0].naturalHeight} : null;
}"""
# Facebook mostra prima un'anteprima sfocata e piccola (es. 320x240) e poi la foto vera:
# si accetta solo una foto con il lato minore di almeno STORY_MIN_SIDE pixel
STORY_MIN_SIDE = 400
# "1 h", "5 min", "adesso" accanto al nome in alto nel visualizzatore = storia delle ultime ore
STORY_RECENT_JS = """() => {
 const re = /(^|[^\\p{L}\\p{N}])(\\d{1,2}\\s*(m|min|h)|adesso|ora)(?![\\p{L}\\p{N}])/iu;
 const hit = [...document.querySelectorAll('*')].find(el => {
   const t = (el.innerText || el.textContent || '').trim();
   if (!t || t.length > 80 || !re.test(t)) return false;
   const r = el.getBoundingClientRect();
   return r.width > 0 && r.height > 0 && r.height < 60 && r.top >= 0 && r.top < 140
     && r.left > innerWidth * .35 && r.left < innerWidth;
 });
 if (!hit) return '';
 // intestazione della storia: risalgo dall'età finché compare anche il nome del profilo
 let box = hit, head = (hit.innerText || '').trim();
 for (let i = 0; i < 6 && box.parentElement; i++) {
   box = box.parentElement;
   const t = (box.innerText || '').trim();
   if (t.length > 160) break;
   head = t;
 }
 return head;
}"""


# nome del profilo visibile in alto nel visualizzatore della storia (seconda verifica del proprietario)
STORY_OWNER_JS = """(name) => {
 const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
 const want = norm(name);
 return [...document.querySelectorAll('a, span, strong, h2, h3')].some(el => {
   if (norm(el.innerText) !== want) return false;
   const r = el.getBoundingClientRect();
   return r.width > 0 && r.height > 0 && r.top >= 0 && r.top < 160 && r.left > innerWidth * .3;
 });
}"""


class BrowserCollector:
    def __init__(self, visible: bool) -> None:
        self.visible = visible
        self.playwright = None
        self.context = None
        self.profile_key = ""
        self.last_text = ""
        self.last_alt = ""
        self.last_posted: date | None = None  # giorno di pubblicazione del post letto (se si capisce)
        self.last_sequence: list[Path] = []  # parti della storia dopo quella letta (menu su più parti)

    def start(self, source: dict[str, Any] | None = None) -> None:
        source = source or {}
        configured_profile = source.get("profilo", "")
        profile = Path(os.path.expandvars(configured_profile)) if configured_profile else PROFILE
        profile_key = str(profile.resolve())
        if self.context and self.profile_key == profile_key:
            return
        if self.context:
            self.stop()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Playwright non installato: pip install -r requirements.txt") from exc
        self.playwright = sync_playwright().start()
        offscreen = bool(source.get("fuori_schermo")) and not self.visible
        options: dict[str, Any] = {
            # "fuori_schermo": Chrome vero (non headless, che Facebook tratta diversamente per le
            # storie) ma con la finestra spostata fuori dallo schermo: non si vede nulla
            "headless": not self.visible and not offscreen,
            "viewport": {"width": 1280, "height": 900},
            "locale": "it-IT",
        }
        # cache del browser fuori da Dropbox (C:\Temp\Menu\cache-browser\<profilo>): i login restano nel profilo
        cache_arg = f"--disk-cache-dir={BROWSER_CACHE / profile.name}"
        options["args"] = [cache_arg]
        if offscreen:
            options["args"].append("--window-position=-32000,-32000")
        if source.get("canale"):
            options["channel"] = source["canale"]
        try:
            self.context = self.playwright.chromium.launch_persistent_context(str(profile), **options)
        except Exception as exc:
            if profile == PROFILE:
                raise
            # profilo collegato occupato (es. Stato.py lo sta usando): ripiego sul profilo normale
            print(f"  profilo {profile.name} non disponibile ({str(exc).splitlines()[0][:80]}): uso il profilo normale")
            options.pop("channel", None)
            options["args"] = [f"--disk-cache-dir={BROWSER_CACHE / PROFILE.name}"]
            options["headless"] = not self.visible
            profile, profile_key = PROFILE, str(PROFILE.resolve())
            self.context = self.playwright.chromium.launch_persistent_context(str(profile), **options)
        self.profile_key = profile_key

    def stop(self) -> None:
        if self.context:
            self.context.close()
            self.context = None
        if self.playwright:
            self.playwright.stop()
            self.playwright = None
        self.profile_key = ""

    def login(self) -> None:
        self.start()
        page = self.context.pages[0] if self.context.pages else self.context.new_page()
        page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=60000)
        page = self.context.new_page()
        page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
        input("Accedi nei due siti, poi torna qui e premi INVIO...")

    def save_missing_logo(self, shop: dict[str, Any], page: Any) -> None:
        """Locale nuovo senza logo in loghi\\: salva UNA VOLTA la foto del profilo della sua pagina
        Facebook (o Instagram) come loghi\\<campo "logo"> (predefinito <id>.jpg). Da quel momento
        sito, PDF, video e post usano quel logo come per tutti gli altri locali. Per cambiarlo basta
        sostituire il file in loghi\\ (il programma non lo riscrive più)."""
        if shop_logo_source(shop) is not None:
            return
        try:
            address = page.evaluate("""() => {
                const big = [...document.querySelectorAll('svg image')]
                    .map(x => x.getAttribute('xlink:href') || x.getAttribute('href') || '')
                    .filter(u => /fbcdn/.test(u) && /ctp=s(1[6-9][0-9]|[2-9][0-9][0-9])x/.test(u));
                if (big.length) return big[0];
                const ig = document.querySelector('header img');
                return ig ? ig.src : '';
            }""")
            if not address:
                print(f"  {shop['nome']} - logo non trovato sulla pagina")
                return
            data = page.request.get(address, timeout=30000).body()
            import io
            from PIL import Image
            picture = Image.open(io.BytesIO(data)).convert("RGB")
            LOGOS.mkdir(parents=True, exist_ok=True)
            target = LOGOS / Path(shop.get("logo") or f"{shop['id']}.jpg").name
            picture.save(target, quality=92)
            print(f"  {shop['nome']} - logo salvato in loghi\\{target.name} ({picture.width}x{picture.height})")
        except Exception as error:  # il logo non deve mai fermare la lettura del menu
            print(f"  {shop['nome']} - logo non salvato: {error}")

    def capture(self, shop: dict[str, Any], source: dict[str, Any]) -> Path | None:
        self.start(source)
        page = self.context.new_page()
        story_day: date | None = None
        try:
            page.goto(source["url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(int(source.get("attesa_secondi", 6)) * 1000)
            dismiss_dialogs(page)
            self.save_missing_logo(shop, page)
            if source.get("apri_storia"):
                opened = False
                if source.get("utente"):
                    try:
                        avatar = page.locator(
                            f'img[alt*="profilo di {source["utente"]}" i]'
                        ).first
                        avatar.locator("..").click(timeout=5000)
                        page.wait_for_timeout(5000)
                        opened = "/stories/" in page.url and "/highlights/" not in page.url
                    except Exception:
                        pass
                for selector in source.get(
                    "selettori_apertura",
                    ["a[href*='/stories/']:not([href*='/highlights/'])", "header img"],
                ):
                    if opened:
                        break
                    try:
                        candidate = page.locator(selector).first
                        if candidate.is_visible(timeout=1500):
                            candidate.click(timeout=3000)
                            page.wait_for_timeout(5000)
                            opened = "/stories/" in page.url
                            if opened:
                                break
                    except Exception:
                        continue
                if not opened:
                    raise RuntimeError("nessuna Storia pubblicata in questo momento (o non si è aperta)")
                part = int(source.get("parte_storia", 0))
                if part:
                    # parte 2, 3...: la storia può avere più fotografie (es. prima una pubblicità,
                    # poi il menu). Si avanza con la freccia destra restando nella storia del locale
                    owner_url = page.url.split("?")[0].rstrip("/").rsplit("/", 1)[0]
                    for _ in range(part):
                        page.keyboard.press("ArrowRight")
                        page.wait_for_timeout(2500)
                    user = source.get("utente", "")
                    if "/stories/" not in page.url or (user and f"/stories/{user}/" not in page.url) \
                            or not page.url.startswith(owner_url):
                        raise RuntimeError(f"nessun'altra parte della storia (parte {part + 1})")
                if source.get("richiede_recente"):
                    visible_text = page.locator("body").inner_text(timeout=5000)
                    # età scritta accanto al nome del profilo ("7 h", "15 min"): si cerca dopo il nome
                    user = source.get("utente", "")
                    near = visible_text[visible_text.find(user):] if user and user in visible_text else visible_text
                    story_day = story_age_day(near)
                    if story_day is None:
                        raise RuntimeError("la Storia non risulta pubblicata nelle ultime 24 ore")
                    if story_day < date.today():
                        # pubblicata ieri (es. letta dopo mezzanotte): NON è il menu di oggi.
                        # browser_result la salva con la sua data e toglie un eventuale "menu di oggi" sbagliato
                        print(f"  {shop['nome']} - la storia è stata pubblicata il {story_day:%d/%m}: non è di oggi")
            selector = source.get("selettore", "")
            # riquadro del post (es. [aria-posinset='1']): si scorre finché compare IL POST, non
            # la sua foto. Un post solo testo (es. "MENÙ DI GIOVEDÌ" scritto nel post) non ha
            # foto: cercare la foto faceva scorrere la pagina fino in fondo, il post spariva
            # dalla pagina e il menu non veniva letto.
            box = re.match(r"\s*(\[aria-posinset='\d+'\])", selector or "")
            container = box.group(1) if box else ""
            if selector and source.get("scorri"):
                # Facebook carica i post solo scorrendo la pagina
                for _ in range(int(source.get("scorri_max", 12))):
                    if page.locator(container or selector).count():
                        break
                    page.mouse.wheel(0, 1200)
                    page.wait_for_timeout(1500)
                if container and page.locator(container).count():
                    try:
                        page.locator(container).first.scroll_into_view_if_needed(timeout=3000)
                    except Exception:
                        pass
                    for _ in range(4):  # la foto del post può arrivare un attimo dopo il testo
                        if page.locator(selector).count():
                            break
                        page.wait_for_timeout(1000)
            self.last_text = ""
            self.last_posted = story_day  # giorno della storia (se è una storia), altrimenti None
            if source.get("selettore_testo"):
                expand_more(page, source["selettore_testo"])
                for _ in range(3):
                    try:
                        self.last_text = clean_post_text(
                            page.locator(source["selettore_testo"]).first.inner_text(timeout=3000))
                    except Exception:
                        pass
                    if self.last_text.strip():
                        break
                    page.wait_for_timeout(1000)
            # giorno di pubblicazione: intestazione del post ("6 ore fa", "ieri alle 18:30"...),
            # cioè il testo del riquadro del post PRIMA del messaggio
            if container and page.locator(container).count():
                try:
                    whole = page.locator(container).first.inner_text(timeout=3000)
                    first_line = next((line.strip() for line in self.last_text.splitlines() if line.strip()), "")
                    header = whole.split(first_line[:40])[0] if first_line and first_line[:40] in whole else whole[:150]
                    # la data scritta sulla pagina spesso è mascherata o abbreviata ("1 sett"): la
                    # descrizione del link della data ("Giovedì 8 ottobre 2026 alle ore 14:26") è precisa
                    labels = page.locator(container).first.evaluate(
                        "el => [...el.querySelectorAll('a[aria-label]')].map(a => a.getAttribute('aria-label'))"
                        ".filter(t => /\\b20\\d\\d\\b|\\bore\\b|\\bieri\\b|\\bfa\\b/i.test(t || '')).slice(0, 2).join('\\n')")
                    self.last_posted = post_day(f"{labels}\n{header}" if labels else header)
                except Exception:
                    pass
            if selector and not page.locator(selector).count():
                if self.last_text.strip():
                    self.last_alt = ""
                    return None  # post solo testo (es. menu scritto nel post): lo gestisce acquire
                seen_box = ""
                if container and page.locator(container).count():
                    try:  # cosa c'è nel post, per capire dal registro perché non si legge
                        seen_box = " ".join(line.strip() for line in page.locator(container).first.inner_text(timeout=2000).splitlines()
                                            if line.strip() and line.strip() != "Facebook")[:120]
                    except Exception:
                        pass
                raise RuntimeError(f"nessun elemento trovato con il selettore {selector}"
                                   + (f" (nel post: {seen_box})" if seen_box else " (post non caricato)"))
            if selector and source.get("_foto"):  # 2ª, 3ª... foto dello stesso post (menu su più foto)
                if page.locator(selector).count() <= int(source["_foto"]):
                    raise RuntimeError(f"nel post non c'è la foto {int(source['_foto']) + 1}")
                target = page.locator(selector).nth(int(source["_foto"]))
            else:
                target = page.locator(selector).first if selector else self._largest_media(page)
            if target is None:
                raise RuntimeError("nessuna immagine grande visibile")
            # Facebook scrive nel testo alternativo dell'immagine le parole che legge nella foto
            # (es. "...il seguente testo: 'Siamo chiusi da domenica 4/10 a mercoledì 7/10'")
            try:
                self.last_alt = target.get_attribute("alt", timeout=2000) or ""
            except Exception:
                self.last_alt = ""
            CAPTURES.mkdir(parents=True, exist_ok=True)
            destination = CAPTURES / f"{shop['id']}.jpg"  # va in ingresso solo se è un menu
            save_media(self.context, page, target, destination)
            self.last_sequence = []
            if source.get("apri_storia") and not selector:
                try:  # menu su più parti della storia ("1/5", "2/5"...): vedi story_sequence
                    self.last_sequence = self.story_sequence(page, shop, source, destination)
                except Exception as exc:
                    print(f"  {shop['nome']} - parti successive della storia non lette: {exc}")
            return destination
        except Exception:
            debug = ERRORS / f"{shop['id']}_{datetime.now():%Y%m%d_%H%M%S}.png"
            try:
                page.screenshot(path=str(debug), full_page=False)
            except Exception:
                pass
            raise
        finally:
            page.close()

    def story_sequence(self, page: Any, shop: dict[str, Any], source: dict[str, Any], first: Path) -> list[Path]:
        """Parti della storia che seguono quella appena salvata, lette NELLA STESSA apertura (riaprendo
        la storia Instagram riparte dalla prima parte non ancora vista, quindi i numeri delle parti
        cambiano). Solo se la parte salvata dice "1/N", oppure se la fonte ha "menu_su_piu_parti" e
        la parte ha la data di oggi o di domani. Restituisce i file C:\\Temp\\Menu\\catture\\<id>_seguito_K.jpg."""
        text = ocr_image(first)
        counter = page_counter(text)
        if counter and counter[0] == 1:
            total = counter[1]
        elif source.get("menu_su_piu_parti") and (plausible_menu_date(f"{self.last_text}\n{text}") or date.min) >= date.today():
            total = MAX_MENU_PARTS
        else:
            return []
        user = source.get("utente", "")
        frames: list[Path] = []
        for step in range(1, total):
            page.keyboard.press("ArrowRight")
            page.wait_for_timeout(1800)
            if "/stories/" not in page.url or (user and f"/stories/{user}/" not in page.url):
                break  # finita la storia del locale
            target = self._largest_media(page)
            if target is None:
                break
            path = CAPTURES / f"{shop['id']}_seguito_{step}.jpg"
            try:
                save_media(self.context, page, target, path)
            except Exception:
                break
            frames.append(path)
        return frames

    def first_post(self, shop: dict[str, Any], url: str) -> tuple[str, Path | None]:
        """Testo e foto dell'ultimo post (Facebook) o dell'ultimo post (Instagram)."""
        self.start(with_facebook_login({"url": url}))
        page = self.context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(6000)
            dismiss_dialogs(page)
            if "instagram.com" in url:
                post, text_css, image_css = "main", "", "a[href*='/p/'] img"
            else:
                post = "[aria-posinset='1']"
                text_css, image_css = f"{post} [data-ad-preview='message']", f"{post} a[href*='/photo'] img"
            for _ in range(12):  # Facebook carica i post solo scorrendo
                if page.locator(post).count():
                    break
                page.mouse.wheel(0, 1200)
                page.wait_for_timeout(1500)
            text = ""
            if text_css and page.locator(text_css).count():
                expand_more(page, text_css)
                text = page.locator(text_css).first.inner_text(timeout=3000)
            elif page.locator(post).count():
                text = page.locator(post).first.inner_text(timeout=3000)[:1500]  # post solo testo
            image = None
            if page.locator(image_css).count():
                target = page.locator(image_css).first
                text += "\n" + (target.get_attribute("alt", timeout=2000) or "")
                # foto usata solo per cercare un avviso di chiusura: va in C:\Temp\Menu\catture,
                # MAI in ingresso (se il programma si interrompe non deve sembrare un menu)
                CAPTURES.mkdir(parents=True, exist_ok=True)
                image = CAPTURES / f"{shop['id']}_avviso_controllo.jpg"
                try:
                    save_media(self.context, page, target, image)
                except Exception:
                    image = None
            return text, image
        finally:
            page.close()

    def capture_fb_story(self, shop: dict[str, Any], source: dict[str, Any]) -> Path | None:
        """Storia Facebook (es. Le delizie di Michela): apre il profilo, clicca la storia attiva,
        scarica la foto grande al centro del visualizzatore. Usa il profilo Chrome già collegato
        a Facebook (quello di Stato.py, %LOCALAPPDATA%\\StatoFacebook\\chrome).
        Restituisce None se in questo momento non c'è nessuna storia recente (non è un errore)."""
        self.start(source)
        page = self.context.new_page()
        try:
            page.goto(source["url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(int(source.get("attesa_secondi", 5)) * 1000)
            dismiss_dialogs(page)
            if "/login" in page.url or page.locator("input[type='password']").filter(visible=True).count():
                raise RuntimeError("Facebook chiede l'accesso: il profilo Chrome non è collegato")
            if "/stories/" not in page.url:
                labelled = page.get_by_role("link", name=re.compile(r"visualizza storia|view story", re.I))
                generic = page.locator("a[href*='/stories/']:not([href*='/stories/create'])")
                story = labelled.or_(generic).filter(visible=True).first
                try:
                    story.wait_for(state="visible", timeout=20000)
                    story.click()
                    page.wait_for_url(re.compile(r"facebook\.com/stories/"), timeout=15000)
                except Exception:
                    print(f"  {shop['nome']} - nessuna storia attiva sul profilo in questo momento")
                    return None
            if page.get_by_text(re.compile(r"non è più disponibile|is no longer available", re.I)).count():
                print(f"  {shop['nome']} - storia non più disponibile")
                return None
            open_story = page.get_by_text(re.compile(r"^(Clicca per visualizzare la storia|Click to view story)$", re.I)).first
            pause = page.get_by_role("button", name=re.compile(r"^(Metti in pausa|Pause)$")).first
            bucket = re.sub(r"(facebook\.com/stories/[^/?#]+).*", r"\1", page.url)
            destination = INPUT / shop["id"] / f"{date.today().isoformat()}_storia.jpg"
            # la storia può avere più parti (foto, video...): si prende la prima FOTO di oggi
            # a piena risoluzione; video e anteprime sfocate vengono saltati
            for part in range(int(source.get("parti_max", 8))):
                if part:
                    page.keyboard.press("ArrowRight")
                    page.wait_for_timeout(1500)
                    if not page.url.startswith(bucket):
                        break  # finite le parti della storia di questo profilo
                candidate = None
                for _ in range(80):  # circa 20 secondi per far arrivare la foto vera
                    try:
                        if open_story.is_visible():
                            open_story.click(timeout=2000)
                        if pause.is_visible():
                            pause.click(timeout=1000)
                    except Exception:
                        pass
                    found = page.evaluate(STORY_IMAGE_JS)
                    if found:
                        candidate = found
                        if min(found.get("w", 0), found.get("h", 0)) >= STORY_MIN_SIDE:
                            break
                    page.wait_for_timeout(250)
                if not candidate or min(candidate.get("w", 0), candidate.get("h", 0)) < STORY_MIN_SIDE:
                    print(f"  {shop['nome']} - parte {part + 1} della storia: nessuna foto nitida (video o anteprima), passo alla successiva")
                    continue
                age = ""
                for _ in range(15):
                    age = page.evaluate(STORY_RECENT_JS) or ""
                    if age:
                        break
                    page.wait_for_timeout(300)
                owner = source.get("nome_profilo", shop["nome"])
                if age and plain(owner) not in plain(age) and not page.evaluate(STORY_OWNER_JS, owner):
                    # Facebook è passato da solo alla storia di un ALTRO profilo (es. "Stefy Giorgio"):
                    # le parti della storia del locale sono finite
                    print(f"  {shop['nome']} - parte {part + 1}: è la storia di un altro profilo "
                          f"({' '.join(age.split())[:40]}), mi fermo")
                    break
                if story_age_day(age) != date.today():
                    print(f"  {shop['nome']} - parte {part + 1} della storia non risulta di oggi: non la uso")
                    continue
                response = self.context.request.get(candidate["src"], timeout=30000)
                body = response.body() if response.ok else b""
                if not image_is_sharp(body):
                    print(f"  {shop['nome']} - parte {part + 1}: Facebook ha dato solo un'immagine piccola, passo alla successiva")
                    continue
                destination.write_bytes(body)
                self.last_text = ""
                self.last_alt = candidate.get("alt", "")
                return destination
            # nessuna foto buona adesso: una foto salvata stamattina viene ritrovata dalla fonte
            # "cartella" (con i suoi controlli); qui si tolgono solo le anteprime sfocate
            if destination.exists() and not image_is_sharp(destination.read_bytes()):
                remove_file(destination)  # anteprima sfocata salvata da una versione precedente
            print(f"  {shop['nome']} - nessuna foto nitida di oggi nella storia")
            return None
        except Exception:
            debug = ERRORS / f"{shop['id']}_{datetime.now():%Y%m%d_%H%M%S}.png"
            try:
                page.screenshot(path=str(debug))
            except Exception:
                pass
            raise
        finally:
            page.close()

    def snapshot_source(self, shop: dict[str, Any], source: dict[str, Any]) -> bytes | None:
        """Fotografia (JPEG) della fonte così come appare adesso: il post Facebook, la storia
        Facebook/Instagram aperta, il sito del locale. Serve alla Panorama; non salva nulla."""
        self.start(source)
        page = self.context.new_page()
        try:
            page.goto(source["url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(int(source.get("attesa_secondi", 6)) * 1000)
            dismiss_dialogs(page)
            kind = source.get("tipo", "")
            if kind == "storia_facebook" or source.get("apri_storia"):
                if source.get("utente"):  # Instagram: clic sulla foto del profilo
                    link = page.locator(f'img[alt*="profilo di {source["utente"]}" i]').first.locator("..")
                else:
                    link = page.locator("a[href*='/stories/']:not([href*='/stories/create'])"
                                        ":not([href*='/highlights/'])").filter(visible=True).first
                try:
                    link.click(timeout=8000)
                    page.wait_for_timeout(5000)
                    for text in ("Clicca per visualizzare la storia", "Click to view story"):
                        button = page.get_by_text(text, exact=True).first
                        if button.is_visible():
                            button.click(timeout=2000)
                            page.wait_for_timeout(2500)
                    pause = page.get_by_role("button", name=re.compile(r"^(Metti in pausa|Pausa|Pause)$")).first
                    if pause.is_visible():
                        pause.click(timeout=1500)
                except Exception:
                    pass  # nessuna storia attiva: si fotografa il profilo
            else:
                box = re.match(r"\s*(\[aria-posinset='\d+'\])", source.get("selettore", "") or "")
                if box:
                    for _ in range(int(source.get("scorri_max", 12))):
                        if page.locator(box.group(1)).count():
                            break
                        page.mouse.wheel(0, 1200)
                        page.wait_for_timeout(1500)
                    if page.locator(box.group(1)).count():
                        try:
                            page.locator(box.group(1)).first.scroll_into_view_if_needed(timeout=3000)
                            page.wait_for_timeout(1500)
                            return page.locator(box.group(1)).first.screenshot(type="jpeg", quality=80, timeout=10000)
                        except Exception:
                            pass
            return page.screenshot(type="jpeg", quality=80)
        except Exception as exc:
            print(f"  {shop['nome']} - fonte non fotografata: {str(exc).splitlines()[0][:90]}")
            return None
        finally:
            page.close()

    @staticmethod
    def _largest_media(page: Any) -> Any:
        best = None
        best_score = 0.0
        for css in ("img", "video"):
            items = page.locator(css)
            for index in range(min(items.count(), 100)):
                item = items.nth(index)
                try:
                    box = item.bounding_box()
                    if not box or box["width"] < 280 or box["height"] < 280:
                        continue
                    score = box["width"] * box["height"]
                    if score > best_score:
                        best, best_score = item, score
                except Exception:
                    continue
        return best


def save_media(context: Any, page: Any, target: Any, destination: Path) -> None:
    """Salva l'immagine (o il fotogramma del video) mostrata da target in destination.

    - indirizzo http(s): scarica il file originale;
    - video (es. storia Instagram con musica): usa l'immagine di copertina ("poster") se c'è,
      altrimenti il fotogramma corrente del video, pulito (senza i comandi sovrapposti);
    - indirizzo "blob:" o "data:" (Instagram/Facebook a volte mostrano così le foto): il file
      non si può scaricare da fuori, quindi lo legge la pagina stessa; se non riesce, fotografa
      l'elemento. Prima questo caso dava l'errore 'Protocol "blob:" not supported'."""
    info = target.evaluate("e => ({tag: e.tagName.toLowerCase(), src: e.currentSrc || e.src || '', poster: e.poster || ''})")
    url = info.get("poster") if info.get("tag") == "video" and info.get("poster") else info.get("src", "")
    if url.startswith(("http://", "https://")):
        try:
            response = context.request.get(url, timeout=30000)
            content_type = response.headers.get("content-type", "").split(";")[0].lower()
            if response.ok and content_type in {"image/jpeg", "image/png", "image/webp"}:
                destination.write_bytes(response.body())
                return
        except Exception:
            pass
    elif url.startswith(("blob:", "data:")) and info.get("tag") == "img":
        try:
            encoded = page.evaluate(
                """async url => { const blob = await (await fetch(url)).blob();
                     return await new Promise(ok => { const r = new FileReader();
                       r.onload = () => ok(String(r.result).split(',')[1] || ''); r.readAsDataURL(blob); }); }""",
                url)
            if encoded:
                import base64
                destination.write_bytes(base64.b64decode(encoded))
                return
        except Exception:
            pass
    if info.get("tag") in ("video", "img"):
        # fotogramma del video (o foto) "pulito", alla sua risoluzione: disegnato su una tela, quindi
        # SENZA le scritte e i pulsanti che Instagram/Facebook sovrappongono (nome del profilo,
        # musica, barra "Rispondi a...", adesivi). La fotografia dello schermo li includeva.
        for _ in range(6):
            try:
                encoded = page.evaluate(
                    """v => { const w = v.videoWidth || v.naturalWidth, h = v.videoHeight || v.naturalHeight;
                         if (!w || (v.tagName === 'VIDEO' && v.readyState < 2)) return '';
                         const c = document.createElement('canvas');
                         c.width = w; c.height = h;
                         c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
                         return c.toDataURL('image/jpeg', 0.92).split(',')[1] || ''; }""",
                    target.element_handle())
            except Exception:
                encoded = ""
            if encoded:
                import base64
                destination.write_bytes(base64.b64decode(encoded))
                return
            page.wait_for_timeout(500)  # il fotogramma può arrivare un attimo dopo
    target.screenshot(path=str(destination), type="jpeg", quality=92)


def image_is_sharp(data: bytes) -> bool:
    """True se i byte sono un'immagine vera con il lato minore di almeno STORY_MIN_SIDE pixel
    (scarta le anteprime sfocate e piccole che Facebook mostra mentre carica)."""
    if len(data) < 5000:
        return False
    try:
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(data)) as picture:
            return min(picture.size) >= STORY_MIN_SIDE
    except Exception:
        return False


def download_image(url: str, destination: Path) -> Path:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Menu/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response:
        content_type = response.headers.get("Content-Type", "")
        if not content_type.startswith("image/"):
            raise RuntimeError(f"la risposta non è un'immagine ({content_type})")
        destination.write_bytes(response.read())
    return destination


def menu_page_date(day_text: str) -> date:
    """Converte '4 Ottobre' in una data, scegliendo l'anno più vicino a oggi."""
    match = re.search(r"(\d{1,2})\s+([a-zà]+)", day_text.lower())
    if not match or match.group(2) not in MONTHS:
        raise RuntimeError(f"data non riconosciuta: {day_text!r}")
    today = date.today()
    found = date(today.year, MONTHS[match.group(2)], int(match.group(1)))
    if (found - today).days > 180:
        found = found.replace(year=today.year - 1)
    elif (today - found).days > 180:
        found = found.replace(year=today.year + 1)
    return found


def clean_text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_paneeco(page: str, keywords: list[str]) -> tuple[date, list[dict[str, Any]]]:
    """Estrae data e sezioni 'del giorno' dalla pagina menu di paneeco.it."""
    header = re.search(r'class="menu-header__title"[^>]*>(.*?)</h1>', page, re.S)
    if not header:
        raise RuntimeError("data del menu non trovata nella pagina")
    menu_day = menu_page_date(clean_text(header.group(1)))
    sections = []
    for block in page.split('<section class="menu-category')[1:]:
        title_match = re.search(r'class="menu-category__title"[^>]*>(.*?)</h2>', block, re.S)
        title = clean_text(title_match.group(1)) if title_match else ""
        if not title or not any(key.lower() in title.lower() for key in keywords):
            continue
        items = []
        for article in re.findall(r'<article class="menu-item".*?</article>', block, re.S):
            def field(css: str) -> str:
                found = re.search(rf'class="menu-item__{css}"[^>]*>(.*?)</(?:p|span)>', article, re.S)
                return clean_text(found.group(1)) if found else ""
            if field("name"):
                items.append({"nome": field("name"), "prezzo": field("price"), "descrizione": field("description")})
        if items:
            sections.append({"titolo": title, "piatti": items})
    if not sections:
        raise RuntimeError("nessuna sezione 'del giorno' trovata")
    return menu_day, sections


def download_menu_page(shop: dict[str, Any], source: dict[str, Any]) -> tuple[Path, date]:
    request = urllib.request.Request(source["url"], headers={"User-Agent": "Mozilla/5.0 Menu/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response:
        page = response.read().decode("utf-8", errors="replace")
    menu_day, sections = parse_paneeco(page, source.get("sezioni", ["del giorno"]))
    destination = INPUT / shop["id"] / f"{menu_day.isoformat()}_sito.json"
    save_json(destination, {"data": menu_day.isoformat(), "fonte": source["url"], "sezioni": sections})
    return destination, menu_day


def date_in_text(text: str) -> date | None:
    """Cerca nel testo una data tipo '4 Ottobre' o '04/10'."""
    if not text:
        return None
    for number, month in re.findall(r"(\d{1,2})\s+([a-zà]+)", text.lower()):
        if month in MONTHS:
            try:
                return menu_page_date(f"{number} {month}")
            except (RuntimeError, ValueError):
                pass
    match = re.search(r"\b(\d{1,2})[/.-](\d{1,2})\b", text)
    if match:
        try:
            return menu_page_date(f"{int(match.group(1))} {list(MONTHS)[int(match.group(2)) - 1]}")
        except (IndexError, RuntimeError, ValueError):
            pass
    return None


# giorno della settimana scritto subito prima di una data: "Giovedì 16 ottobre", "gio. 16/10"
WEEKDAY_BEFORE = re.compile(r"\b(luned[iì]|marted[iì]|mercoled[iì]|gioved[iì]|venerd[iì]|sabato|domenica|"
                            r"lun|mar|mer|gio|ven|sab|dom)\.?,?\s*$")
WRONG_DATES_SEEN: set[tuple[date, date]] = set()  # correzioni già scritte nel registro in questo giro


def fix_weekday_date(day: date, before: str) -> date:
    """Data e giorno della settimana che non vanno d'accordo, es. "Giovedì 16 ottobre" quando il
    16 è venerdì (errore del locale: volevano scrivere giovedì 15). Una delle due cose è sbagliata:
    si prende, tra la data scritta e il giorno della settimana più vicino a quella data (al massimo
    3 giorni prima o dopo), quella più vicina a oggi; a parità vale il giorno della settimana."""
    match = WEEKDAY_BEFORE.search(before)
    if not match:
        return day
    wanted = WEEKDAYS[match.group(1)[:3]]
    if day.weekday() == wanted:
        return day
    shift = (wanted - day.weekday()) % 7
    other = day + timedelta(days=shift if shift <= 3 else shift - 7)
    today = date.today()
    chosen = other if abs((other - today).days) <= abs((day - today).days) else day
    if (day, chosen) not in WRONG_DATES_SEEN:
        WRONG_DATES_SEEN.add((day, chosen))
        print(f"  data incoerente: \"{match.group(1)} {day.day}\" ma il {day:%d/%m} è "
              f"{DAY_NAMES[day.weekday()]}: uso {DAY_NAMES[chosen.weekday()]} {chosen:%d/%m}")
    return chosen


def dates_in_text(text: str) -> list[date]:
    """Tutte le date nel testo, nell'ordine: '4 ottobre', '4/10', '4.10' ...
    Se prima della data c'è un giorno della settimana che non corrisponde, la data viene
    corretta (vedi fix_weekday_date)."""
    found: list[tuple[int, date]] = []
    lowered = (text or "").lower()
    for match in re.finditer(r"(\d{1,2})\s+([a-zà]+)", lowered):
        if match.group(2) in MONTHS:
            try:
                day = menu_page_date(f"{match.group(1)} {match.group(2)}")
                found.append((match.start(), fix_weekday_date(day, lowered[max(0, match.start() - 14):match.start()])))
            except (RuntimeError, ValueError):
                pass
    for match in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})\b", lowered):
        try:
            month = list(MONTHS)[int(match.group(2)) - 1]
            day = menu_page_date(f"{int(match.group(1))} {month}")
            found.append((match.start(), fix_weekday_date(day, lowered[max(0, match.start() - 14):match.start()])))
        except (IndexError, RuntimeError, ValueError):
            pass
    return [day for _, day in sorted(found)]


WEEKDAYS = {"lun": 0, "mar": 1, "mer": 2, "gio": 3, "ven": 4, "sab": 5, "dom": 6}


def fix_ocr_dates(text: str) -> str:
    """Corregge gli errori tipici dell'OCR sulle date: "8/ IO" -> "8/10", "7110" -> "7/10"."""
    fixed = re.sub(r"(?<=[/.\-])\s*[IlO|]{1}[O0]\b|(?<=[/.\-])\s*[1Il|][O0o]\b", "10", text)
    fixed = re.sub(r"\b[IlO|][O0]\b", "10", fixed)          # "IO" isolato dopo una barra spezzata
    fixed = re.sub(r"(\d{1,2})\s*/\s*(\d{1,2})", r"\1/\2", fixed)  # "8/ 10" -> "8/10"
    # "7110" = "7/10" (la barra letta come 1): giorno 1-31, mese 1-12
    fixed = re.sub(r"\b([1-9]|[12]\d|3[01])[1Il|](1[0-2]|0?[1-9])\b", r"\1/\2", fixed)
    return fixed


def closure_period(text: str) -> tuple[date, date] | None:
    """Riconosce un avviso di chiusura ("Siamo chiusi da domenica 4/10 a mercoledì 7/10").

    Restituisce (primo giorno, ultimo giorno di chiusura) oppure None. Regole, in ordine:
    1. "da <giorno> [data] a <giorno> [data]": usa le date se lette, altrimenti i nomi dei
       giorni (es. "da domenica a mercoledì 7/10" -> domenica 4/10 - mercoledì 7/10);
    2. due date qualsiasi nel testo;
    3. una sola data con "fino" -> da oggi fino a quella data.
    Il testo letto dall'OCR viene prima corretto (vedi fix_ocr_dates)."""
    # cerco le date solo vicino alla parola chiave: così "aperti da lunedì a sabato,
    # domenica chiusi" o un "chiuso il lunedì" in fondo a una pagina non diventano chiusure
    for keyword in re.finditer(r"\bchius[oiae]\b|\bchiusura\b|\bferie\b", text or "", re.IGNORECASE):
        segment = text[keyword.start():keyword.start() + 160]
        segment = re.split(r"[.!?;](?:\s|$)", segment)[0]  # solo la frase dell'avviso
        found = closure_in_segment(segment)
        if found:
            return found
    return reopening_period(text)


# 28/11/2026 (richiesta di Nino): un avviso può non dire "chiusi" ma solo quando si riapre, es.
# Via Roma Gastronomia "CI VEDIAMO MARTEDÌ 1/12/2026" (foto) con "la riapertura prevista per domani
# è rimandata a martedì" (testo). Vuol dire: chiusi da oggi fino al giorno prima della data indicata.
REOPEN_WORDS = r"\bci\s+vediamo\b|\briapertura\b|\briapr(?:e|iamo|iremo|ir[àa])\b|\briapriamo\b"
# "ci vediamo sabato 29/11 alla sagra" in un post col menu non è una chiusura: "ci vediamo" vale solo
# se nel testo c'è anche una di queste parole, oppure se il testo è corto (scritta di un cartello/foto)
REOPEN_CONTEXT = r"riapert|riapr|chius|ferie|imprevist|rimandat|pausa|vacanz|riposo"
REOPEN_MAX_DAYS = 60  # una riapertura più lontana di così non è un avviso di questi giorni


def reopening_period(text: str) -> tuple[date, date] | None:
    """Avviso di riapertura ("Ci vediamo martedì 1/12/2026", "Riapriamo il 3 dicembre",
    "riapertura lunedì 7/12"): restituisce (oggi, giorno prima della riapertura) oppure None.
    Serve una data scritta (un "martedì" da solo, in un post vecchio, darebbe la settimana sbagliata)
    e la data deve essere dopo oggi ed entro REOPEN_MAX_DAYS giorni; "domani" non vale per lo stesso
    motivo (non si sa di quando è il post)."""
    text = text or ""
    short = len(" ".join(text.split())) <= 120
    context = re.search(REOPEN_CONTEXT, text, re.IGNORECASE)
    today = date.today()
    for keyword in re.finditer(REOPEN_WORDS, text, re.IGNORECASE):
        if keyword.group(0).lower().startswith("ci") and not (context or short):
            continue
        segment = text[keyword.start():keyword.start() + 120]
        segment = re.split(r"[.!?;](?:\s|$)", segment)[0]  # solo la frase dell'avviso
        segment = fix_ocr_dates(segment)
        days = []  # data con l'anno scritto ("1/12/2026"): vale quell'anno (un avviso vecchio resta vecchio)
        for found in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", segment):
            try:
                days.append(date(int(found.group(3)), int(found.group(2)), int(found.group(1))))
            except ValueError:
                pass
        for day in days or dates_in_text(segment):
            if today < day <= today + timedelta(days=REOPEN_MAX_DAYS):
                return today, day - timedelta(days=1)
    return None


def closure_in_segment(text: str) -> tuple[date, date] | None:
    """Regole di closure_period applicate al pezzo di testo che segue la parola chiave."""
    text = fix_ocr_dates(text)
    lowered = text.lower()
    day_word = r"(lun|mar|mer|gio|ven|sab|dom)[a-zàèéìòù]*"
    date_part = r"\s*(\d{1,2}/\d{1,2}|\d{1,2}\s+[a-z]+)?"
    match = re.search(rf"\bdal?\s+{day_word}{date_part}\s+(?:a|al|fino\s+a[l]?)\s+{day_word}{date_part}", lowered)
    # "dal 6 al 16 novembre", "dall'8 al 12/11": il mese è scritto solo dopo il secondo giorno
    numbers = re.search(r"\bdal(?:l['’]|\s)\s*(\d{1,2})\s+(?:al|a|fino\s+al?)\s+(\d{1,2})(\s+[a-zà]+|/\d{1,2})", lowered)
    if numbers and not match:
        last_dates = dates_in_text(numbers.group(2) + numbers.group(3))
        if last_dates:
            last = last_dates[0]
            try:
                first = last.replace(day=int(numbers.group(1)))
            except ValueError:
                first = None
            if first and first > last:  # "dal 28 al 3 novembre": il primo giorno è del mese prima
                previous = last.replace(day=1) - timedelta(days=1)
                try:
                    first = previous.replace(day=int(numbers.group(1)))
                except ValueError:
                    first = None
            if first and first <= last:
                return first, last
    if match:
        first_name, first_text, last_name, last_text = match.groups()
        first_dates = dates_in_text(first_text or "")
        last_dates = dates_in_text(last_text or "")
        today = date.today()
        if last_dates:
            last = last_dates[0]
        else:  # prossimo <giorno> a partire da oggi
            last = today + timedelta(days=(WEEKDAYS[last_name] - today.weekday()) % 7)
        if first_dates:
            first = first_dates[0]
        else:  # ultimo <giorno> non successivo alla fine della chiusura
            first = last - timedelta(days=(last.weekday() - WEEKDAYS[first_name]) % 7)
        if first <= last:
            return first, last
    days = dates_in_text(text)
    if len(days) >= 2:
        return min(days[0], days[1]), max(days[0], days[1])
    if len(days) == 1 and re.search(r"\bfino\b", text, re.IGNORECASE):
        return min(date.today(), days[0]), days[0]
    if not days and re.search(r"\boggi\b", text, re.IGNORECASE):  # "oggi siamo chiusi"
        return date.today(), date.today()
    return None


def closure_today(text: str) -> tuple[date, date] | None:
    """Periodo di chiusura solo se comprende oggi."""
    closed = closure_period(text)
    return closed if closed and closed[0] <= date.today() <= closed[1] else None


def save_closure(folder: Path, closed: tuple[date, date], image: Path | None = None, text: str = "") -> Path:
    """Salva l'avviso come menu di oggi: AAAA-MM-GG_chiusura_fino_AAAAMMGG.jpg (la foto)
    oppure .json (avviso solo testuale, mostrato come testo nella scheda)."""
    stem = f"{date.today().isoformat()}_chiusura_fino_{closed[1]:%Y%m%d}"
    if image:
        dated = folder / f"{stem}{image.suffix}"
        if dated != image:
            shutil.copy2(image, dated)
        return dated
    dated = folder / f"{stem}{TEXT_EXTENSION}"
    save_json(dated, {"data": date.today().isoformat(), "fonte": "avviso", "sezioni": [
        {"titolo": "Avviso di chiusura", "piatti": [{"nome": " ".join(strip_photo_descriptions(text).split())[:600], "prezzo": "", "descrizione": ""}]}]})
    return dated


NOTICE_STATE = DATA / "avvisi.json"
NOTICE_MINUTES = 60  # ogni quanto rileggere i post per cercare avvisi (impostazioni > avvisi_ogni_minuti)


def page_text(url: str) -> str:
    """Testo visibile di una pagina web (senza tag), per cercare avvisi sui siti."""
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Menu/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read().decode("utf-8", errors="replace")
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    return html.unescape(re.sub(r"<[^>]+>", " ", raw))


def check_notice(shop: dict[str, Any], browser: "BrowserCollector | None", checked: str) -> Result | None:
    """Cerca un avviso di chiusura nell'ultimo post (Facebook/Instagram) o nel sito del locale,
    sia nel testo sia dentro la foto (OCR). Al massimo una volta ogni NOTICE_MINUTES per locale."""
    url = shop.get("url", "")
    if not url:
        return None
    state = read_json(NOTICE_STATE, {})
    last = state.get(shop["id"], "")
    if last and (datetime.now() - datetime.fromisoformat(last)).total_seconds() < NOTICE_MINUTES * 60:
        return None
    state[shop["id"]] = datetime.now().isoformat(timespec="seconds")
    save_json(NOTICE_STATE, state)
    folder = INPUT / shop["id"]
    image: Path | None = None
    try:
        if "facebook.com" in url or "instagram.com" in url:
            if browser is None:
                return None
            text, image = browser.first_post(shop, url)
        else:
            text = page_text(url)
    except Exception as exc:
        print(f"  {shop['nome']} - controllo avvisi non riuscito: {str(exc)[:120]}")
        return None
    photo_text = ocr_image(image) if image else ""
    learn_rest_days(shop, f"{text}\n{photo_text}")
    closed = closure_today(f"{text}\n{photo_text}")
    if not closed:
        if image:
            remove_file(image)  # foto usata solo per cercare l'avviso
        return None
    print(f"  {shop['nome']} - avviso di chiusura dal {closed[0]:%d/%m} al {closed[1]:%d/%m}")
    from_photo = image is not None and closure_today(photo_text) is not None
    saved = save_closure(folder, closed, image if from_photo else None, text)
    if image:
        remove_file(image)
    return Result(saved, date.today(), "avviso", checked)


OCR_SCRIPT = ROOT / "ocr.ps1"
OCR_CACHE = DATA / "ocr.json"
SCHEDULE_STATE = DATA / "pianificazione.json"  # orari applicati all'attività "Menu" di Windows


def ocr_lines(path: Path) -> str:
    """Testo scritto dentro la foto, RIGA PER RIGA (righe separate da "\n"), letto con l'OCR
    integrato di Windows (ocr.ps1). Serve al pulsante "Testo" (taccuino) della scheda del sito e,
    unito in una riga sola, a ocr_image.

    I risultati sono ricordati in dati/ocr.json per impronta del file: la stessa foto
    non viene riletta a ogni giro. Su sistemi diversi da Windows restituisce ""."""
    if sys.platform != "win32" or not OCR_SCRIPT.exists() or not path.exists():
        return ""
    import subprocess
    key = "v4:" + file_hash(path)  # v4: foto ingrandita, righe separate, righe vuote tra i gruppi
    cache = read_json(OCR_CACHE, {})
    if key in cache:
        return cache[key]
    source = path
    try:  # l'OCR di Windows legge meglio le scritte grandi: ingrandisco la foto (se c'è Pillow)
        from PIL import Image
        with Image.open(path) as picture:
            factor = max(1, min(3, 2000 // max(picture.size)))
            if factor > 1:
                source = TEMP / "ocr_temp.png"  # fuori da Dropbox, cancellata subito dopo l'OCR
                picture.convert("RGB").resize((picture.width * factor, picture.height * factor),
                                              Image.LANCZOS).save(source)
    except Exception:
        source = path
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OCR_SCRIPT),
                               str(source)], capture_output=True, timeout=90, encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        print(f"  OCR non riuscito: {exc}")
        return ""
    finally:
        if source != path:
            remove_file(source)  # la foto ingrandita serviva solo all'OCR
    if done.returncode != 0:
        print(f"  OCR non riuscito: {(done.stderr or '').strip()[:200]}")
        return ""
    # una riga vuota (al massimo una di fila) dove ocr.ps1 ha visto uno spazio grande tra due righe
    kept: list[str] = []
    for line in done.stdout.splitlines():
        clean = " ".join(line.split())
        if clean or (kept and kept[-1]):
            kept.append(clean)
    text = "\n".join(kept).strip()
    cache = read_json(OCR_CACHE, {})  # riletta: intanto può averla aggiornata un'altra foto
    cache[key] = text
    save_json(OCR_CACHE, dict(list(cache.items())[-200:]))  # tiene solo le ultime 200 foto
    return text


def ocr_image(path: Path) -> str:
    """Testo scritto dentro la foto in una riga sola (per date, avvisi di chiusura, nomi)."""
    return " ".join(ocr_lines(path).split())


# ---------------------------------------------------------------------------------------------
# LETTURA CON L'INTELLIGENZA ARTIFICIALE SUL PC (Ollama) - per i menu scritti a mano (es. la
# lavagna col gesso di Fantasia), che l'OCR di Windows non sa leggere. Tutto gira sul PC: niente
# account, niente internet, niente costi. Se Ollama non c'è o è spento, si va avanti come prima.
# Impostazioni (facoltative) in locali.json > impostazioni:
#     "lettura_ia": {"attiva": true, "modello": "qwen2.5vl:7b", "indirizzo": "http://localhost:11434"}
# Quando si usa (menu_photo_text):
#   - locali con "testo": {"attivo": false} (scritti a mano) o "testo": {"lettore": "ia"};
#   - qualunque altra foto da cui l'OCR di Windows tira fuori meno di AI_MIN_WORDS parole vere.
# Il risultato è ricordato in dati/ocr.json per impronta della foto e modello: ogni foto si legge
# una volta sola. Un errore (Ollama spento, tempo scaduto) NON viene ricordato: si riprova al giro dopo.
# ---------------------------------------------------------------------------------------------
AI_DEFAULTS = {"attiva": True, "modello": "qwen2.5vl:7b", "indirizzo": "http://localhost:11434"}
AI_MIN_WORDS = 8          # meno parole vere di così dall'OCR di Windows = foto "difficile"
AI_TIMEOUT = 600          # secondi per una foto (la prima volta il modello va caricato in memoria)
AI_NONE = "NESSUN MENU"   # risposta del modello quando nella foto non c'è un menu scritto
AI_PROMPT = (
    "Questa è la foto del menu del giorno di una rosticceria italiana, spesso scritto a mano "
    "(anche col gesso su una lavagna). Trascrivi ESATTAMENTE il testo scritto, in italiano, "
    "una voce per riga, nello stesso ordine della foto, con i prezzi come sono scritti "
    "(es. € 5,50). Scrivi i titoli di sezione (es. PRIMI, SECONDI, CONTORNI) su una riga da soli. "
    "Correggi solo le parole che la grafia rende incerte, scegliendo il nome di piatto italiano "
    "più probabile. Non aggiungere niente che non sia scritto: niente commenti, niente "
    "spiegazioni, niente elenchi puntati, niente grassetti. Se nella foto non c'è un menu "
    "scritto rispondi soltanto: " + AI_NONE)
AI_PROMPT_PIATTI = (      # aggiunta per i locali che hanno i loro piatti soliti in ricettario.json
    "\nQuesto locale scrive spesso questi piatti: {piatti}.\nSe la scritta che vedi è uno di questi "
    "piatti usa quel nome; se è un piatto diverso trascrivi quello che vedi. Non scrivere MAI "
    "piatti che nella foto non ci sono.")
AI_LATO = 1500            # con i piatti soliti la foto si porta a questa misura: il gesso si legge meglio
_ai_state: dict[str, Any] = {}


def ai_settings() -> dict[str, Any]:
    return {**AI_DEFAULTS, **(read_json(CONFIG, {}).get("impostazioni", {}).get("lettura_ia", {}) or {})}


def ai_available(settings: dict[str, Any]) -> bool:
    """Ollama risponde e ha il modello? (controllato al massimo una volta ogni 10 minuti)."""
    now = time.time()
    if _ai_state.get("checked", 0) > now - 600:
        return bool(_ai_state.get("ok"))
    ok = False
    try:
        with urllib.request.urlopen(settings["indirizzo"].rstrip("/") + "/api/tags", timeout=3) as answer:
            names = [m.get("name", "") for m in json.loads(answer.read().decode("utf-8")).get("models", [])]
        wanted = settings["modello"]
        ok = any(n == wanted or n.split(":")[0] == wanted.split(":")[0] and ":" not in wanted
                 or n == wanted + ":latest" for n in names)
        if not ok:
            print(f"  Lettura IA: in Ollama manca il modello {wanted} (Installa-lettore-IA.bat)")
    except Exception:
        ok = False  # Ollama non installato o spento: nessun messaggio, si va avanti con l'OCR di Windows
    _ai_state.update(checked=now, ok=ok)
    return ok


def ollama_chat(settings: dict[str, Any], prompt: str, images: list[str] | None = None) -> str:
    """Una domanda al modello di Ollama sul PC (con eventuali foto in base64): la risposta in testo."""
    message: dict[str, Any] = {"role": "user", "content": prompt}
    if images:
        message["images"] = images
    body = {"model": settings["modello"], "stream": False, "keep_alive": "2m",
            "options": {"temperature": 0, "num_ctx": 8192}, "messages": [message]}
    request = urllib.request.Request(settings["indirizzo"].rstrip("/") + "/api/chat",
                                     data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=AI_TIMEOUT) as answer:
        return str(json.loads(answer.read().decode("utf-8")).get("message", {}).get("content", ""))


def clean_ai_reply(reply: str) -> str:
    """Pulizia della risposta del modello: niente simboli di formattazione, niente righe vuote ripetute."""
    kept: list[str] = []
    for line in str(reply).splitlines():
        if line.strip().startswith("```"):
            continue
        line = re.sub(r"^[\s>#*•·\-–]+", "", line).replace("**", "").replace("__", "")
        line = " ".join(line.split()).strip("` ")
        if line or (kept and kept[-1]):
            kept.append(line)
    return "\n".join(kept).strip()


def piatti_soliti(locale: str) -> str:
    """I piatti che il locale scrive di solito (ricettario.json), da suggerire all'IA. "" se non ci sono."""
    try:
        import Ricettario
        return Ricettario.elenco_per_ia(locale) if locale else ""
    except Exception:
        return ""


def ai_lines(path: Path, force: bool = False, locale: str = "") -> str:
    """Testo del menu letto dalla foto con il modello di Ollama, RIGA PER RIGA. "" se non si può.
    Se del locale si conoscono i piatti soliti, la foto viene ingrandita e l'IA li riceve come aiuto."""
    settings = ai_settings()
    if not settings.get("attiva", True) or not path or not path.exists():
        return ""
    piatti = piatti_soliti(locale)
    key = ("ia2:" if piatti else "ia1:") + settings["modello"] + ":" + file_hash(path)
    cache = read_json(OCR_CACHE, {})
    if key in cache and not force:
        return cache[key]
    if not ai_available(settings):
        return ""
    import base64
    try:  # foto non più grande di 1600 punti: il modello legge bene ed è più veloce
        from PIL import Image, ImageOps
        import io
        with Image.open(path) as picture:
            picture = picture.convert("RGB")
            if piatti:
                scala = AI_LATO / max(picture.size)
                picture = picture.resize((round(picture.width * scala), round(picture.height * scala)), Image.LANCZOS)
                picture = ImageOps.autocontrast(picture, cutoff=1)
            else:
                picture.thumbnail((1600, 1600))
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=92)
            data = buffer.getvalue()
    except Exception:
        data = path.read_bytes()
    started = time.time()
    try:
        domanda = AI_PROMPT + (AI_PROMPT_PIATTI.format(piatti=piatti) if piatti else "")
        reply = ollama_chat(settings, domanda, [base64.b64encode(data).decode("ascii")])
    except Exception as exc:
        print(f"  Lettura IA non riuscita ({path.name}): {exc}")
        return ""
    text = clean_ai_reply(reply)
    if text.upper().strip(" .") == AI_NONE or AI_NONE in text.upper() and len(text) < 40:
        text = ""
    print(f"  Lettura IA di {path.name}: {len(text.splitlines())} righe in {time.time() - started:.0f} s")
    cache = read_json(OCR_CACHE, {})  # riletta: intanto può averla aggiornata un'altra foto
    cache[key] = text
    save_json(OCR_CACHE, dict(list(cache.items())[-200:]))
    return text


# ---------------------------------------------------------------------------------------------
# CORREZIONE DEL TESTO LETTO (secondo passaggio, solo testo, stesso modello di Ollama)
# Nelle foto scritte a mano qualche parola esce storpiata ("PATATE ALEORNO" invece di "PATATE AL
# FORNO", "SPINACI NOI" invece di "SPINACI NOCI"). Il modello elenca le parole lette male nella
# forma "SBAGLIATA => GIUSTA" e il programma le sostituisce, solo se la correzione è fatta di
# lettere (mai prezzi o numeri) e somiglia alla parola letta. Il risultato è ricordato in
# dati/ocr.json ("corr5:<modello>:<impronta del testo>"); l'ultima correzione, con la risposta del
# modello e le scelte fatte, è in dati/correzione-ia-ultima.txt.
# Dopo questa correzione si applicano comunque le "correzioni_ocr" fisse di locali.json.
# ---------------------------------------------------------------------------------------------
AI_FIX_MIN_RATIO = 0.6
# Parole vere di cucina: se il modello propone di "correggere" una di queste, la proposta si scarta
# (es. 16/12/2026 "FAVE E CICORIE" era diventato "FAGIOLI E CICORIE"). Si aggiungono da sole anche
# le parole giuste di "correzioni_ocr" (locali.json) e quelle dei menu scritti a macchina già letti
# (dati/ocr.json, solo OCR di Windows) che compaiono in almeno due menu diversi. Per aggiungerne altre a mano:
# locali.json > impostazioni > "parole_vere": ["seppie", "tiella", ...].
PAROLE_VERE_BASE = """
a ad al alla alle allo agli ai all con di da del della delle dello dei degli e ed in il la le lo gli i
o per su sul sulla sui tra fra un una uno senza misto mista misti miste ripieno ripiena ripieni ripiene
primi primo piatti piatto secondi secondo contorni contorno antipasti antipasto dolci dolce menu giorno
fritto fritta fritti fritte forno griglia grigliato grigliata grigliati grigliate brace arrosto arrosti
lesso lessi lesse vapore umido sugo ragu ragù salsa crema vellutata zuppa minestra minestrone brodo
pasta pastasciutta orecchiette cavatelli strascinati troccoli lasagna lasagne cannelloni timballo
tagliatelle fettuccine spaghetti linguine penne rigatoni mezzi paccheri farfalle fusilli trofie trofiette
gnocchi ravioli tortellini risotto riso venere orzo farro cous couscous polenta parmigiana parmigiane
fave cicorie cicoria fagioli ceci lenticchie piselli cime rape broccoli cavolo cavolfiore cavoli verza
patate patata purè pure zucca zucchine zucchina melanzane melanzana peperoni peperone pomodoro pomodori
pomodorino pomodorini cipolla cipolle cipollotti carciofi carciofo funghi fungo asparagi spinaci bietole
insalata rucola radicchio lattuga finocchi sedano carote carota olive olio capperi acciughe alici aglio
basilico prezzemolo menta rosmarino origano peperoncino pesto noci mandorle pistacchi pinoli uvetta
carne manzo vitello maiale agnello capretto coniglio pollo tacchino salsiccia salsicce polpette polpetta
polpettone bombette braciole bracioline involtini spezzatino stracotto stufato trippa fegato bistecca
cotoletta cotolette scaloppine arrosto straccetti filetto lonza capocollo pancetta prosciutto cotto
crudo speck salame mortadella wurstel hamburger
pesce pesci baccalà merluzzo orata spigola branzino salmone tonno pesce spada seppie seppia calamari
calamaro polpo cozze vongole gamberi gamberetti scampi mare frutti frittura alla
formaggio formaggi mozzarella mozzarelle burrata ricotta pecorino parmigiano caciocavallo scamorza
provola stracciatella gorgonzola caprino emmental uova uovo frittata frittatine
focaccia focacce panzerotti panzerotto calzone calzoni pizza pizze rustico rustici sformato tortino
torta crostata tiramisù tiramisu cartellate sgagliozze popizze pettole pane bruschetta crostini
farinella agrodolce cacciatora pizzaiola paesana nonna casereccio casereccia mediterranea
""".split()


def _parole_vere() -> set[str]:
    """Insieme delle parole vere (maiuscole) che la correzione IA non deve mai cambiare."""
    parole = {w.upper() for w in PAROLE_VERE_BASE}
    try:
        settings = read_json(CONFIG, {}).get("impostazioni", {}) or {}
        parole |= {str(w).upper() for w in settings.get("parole_vere", []) if w}
        for pair in settings.get("correzioni_ocr", []) or []:
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[1]:
                parole |= {w.upper() for w in re.findall(r"[A-Za-zÀ-ÿ']+", str(pair[1]))}
    except Exception:
        pass
    try:  # parole dei menu già letti che ricorrono in almeno due menu diversi
        conta: dict[str, int] = {}
        for chiave, testo in (read_json(OCR_CACHE, {}) or {}).items():
            # solo i menu letti dall'OCR di Windows (stampati): le letture IA delle foto scritte a mano
            # ("ia…") e le correzioni ("corr…") possono contenere proprio le parole storpiate
            if not isinstance(testo, str) or not str(chiave).startswith("v"):
                continue
            for w in {w.upper() for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", testo)}:
                conta[w] = conta.get(w, 0) + 1
        parole |= {w for w, n in conta.items() if n >= 2}
    except Exception:
        pass
    return parole
AI_FIX_LOG = DATA / "correzione-ia-ultima.txt"  # ultima correzione: risposta del modello e scelte riga per riga
AI_FIX_PROMPT = (
    "Qui sotto c'è il menu del giorno di una rosticceria italiana, letto da una foto scritta a "
    "mano. Alcune parole sono state lette male e NON sono parole italiane vere. Trova queste "
    "parole e scrivi per ognuna la parola (o le parole) di cucina italiana giusta, nel formato:\n"
    "SBAGLIATA => GIUSTA\n"
    "una per riga. Esempi di correzioni: LASAGNA ALEORNO => LASAGNA AL FORNO, POLPETE => POLPETTE, "
    "CARCOFI => CARCIOFI, MAR => MARE, NOI => NOCI. Considera il piatto intero per capire la "
    "parola giusta. Non correggere le parole già giuste e non cambiare i numeri. Se non c'è niente "
    "da correggere scrivi soltanto: NIENTE\n\nMENU:\n")


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+(?:[.,]\d+)?", text or "")


def ai_correct(text: str, force: bool = False) -> str:
    """Testo letto dall'IA con le parole storpiate corrette (vedi sopra). Se non si può, il testo com'è.
    Il modello indica solo le coppie "SBAGLIATA => GIUSTA"; la sostituzione la fa il programma,
    parola intera per parola intera, e una coppia si usa solo se:
      - la parola sbagliata c'è davvero nel testo ed è fatta solo di lettere;
      - la correzione è fatta solo di lettere, spazi, apostrofi (nessun numero o prezzo);
      - la correzione somiglia alla parola letta (somiglianza >= AI_FIX_MIN_RATIO): non può
        diventare un altro piatto."""
    import difflib
    import hashlib
    if not text or not text.strip():
        return text
    settings = ai_settings()
    if not settings.get("attiva", True) or settings.get("correggi", True) is False:
        return text
    key = "corr5:" + settings["modello"] + ":" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    cache = read_json(OCR_CACHE, {})
    if key in cache and not force:
        return cache[key]
    if not ai_available(settings):
        return text
    started = time.time()
    try:
        reply = clean_ai_reply(ollama_chat(settings, AI_FIX_PROMPT + text))
    except Exception as exc:
        print(f"  Correzione IA non riuscita: {exc}")
        return text
    letters = r"A-Za-zÀ-ÿ"
    vere = _parole_vere()
    result = text
    notes: list[str] = []
    changed = 0
    for row in reply.splitlines():
        parts = re.split(r"\s*(?:=>|->|→)\s*", row.strip(), maxsplit=1)
        if len(parts) != 2:
            continue
        # via i commenti tra parentesi del modello, es. "(già corretto)", "(corretto)"
        right_side = re.sub(r"\((?:[^)]*corrett[^)]*)\)", " ", parts[1], flags=re.IGNORECASE)
        # si confronta parola per parola ("PATATE ALEORNO/INSALATA => PATATE AL FORNO/INSALATA")
        # e si tiene solo il pezzo che cambia ("ALEORNO" -> "AL FORNO")
        w_words = re.findall(rf"[{letters}']+", parts[0])
        r_words = re.findall(rf"[{letters}']+", right_side)
        if re.search(r"\d", right_side) and _digits(parts[0]) != _digits(right_side):
            notes.append(f"SCARTATA (numeri cambiati) {row.strip()!r}")
            continue
        while w_words and r_words and w_words[0].upper() == r_words[0].upper():
            w_words, r_words = w_words[1:], r_words[1:]
        while w_words and r_words and w_words[-1].upper() == r_words[-1].upper():
            w_words, r_words = w_words[:-1], r_words[:-1]
        if not w_words or not r_words:
            continue  # niente da cambiare, oppure il modello toglierebbe parole: non si fa
        wrong, right = " ".join(w_words), " ".join(r_words)
        # una parola già vera non si tocca (es. "FAVE" non deve diventare "FAGIOLI"); si corregge
        # solo se almeno una delle parole lette non è una parola conosciuta
        if all(w.upper() in vere for w in w_words):
            notes.append(f"SCARTATA (è già una parola vera) {wrong!r} -> {right!r}")
            continue
        ratio = difflib.SequenceMatcher(None, wrong.upper(), right.upper()).ratio()
        if ratio < AI_FIX_MIN_RATIO and not (len(wrong) <= 4 and right.upper().startswith(wrong.upper()[:2])):
            notes.append(f"SCARTATA (troppo diversa, {ratio:.2f}) {wrong!r} -> {right!r}")
            continue
        pattern = re.compile(rf"(?<![{letters}])" + r"\W+".join(re.escape(w) for w in w_words)
                             + rf"(?![{letters}])", re.IGNORECASE)
        if not pattern.search(result):
            notes.append(f"SCARTATA (non è nel testo) {wrong!r} -> {right!r}")
            continue

        def keep_case(found: re.Match, right: str = right) -> str:
            word = found.group(0)
            return right.upper() if word.upper() == word else right.lower() if word.lower() == word else right
        result = pattern.sub(keep_case, result)
        notes.append(f"CORRETTA {wrong!r} -> {right!r}")
        changed += 1
    try:
        AI_FIX_LOG.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}  modello {settings['modello']}\n\n"
                              f"=== RISPOSTA DEL MODELLO ===\n{reply}\n\n=== SCELTE ===\n"
                              + ("\n".join(notes) or "nessuna correzione proposta") + "\n", encoding="utf-8")
    except Exception:
        pass
    print(f"  Correzione IA: {changed} parole corrette in {time.time() - started:.0f} s")
    cache = read_json(OCR_CACHE, {})
    cache[key] = result
    save_json(OCR_CACHE, dict(list(cache.items())[-200:]))
    return result


def real_words(text: str) -> int:
    return len(re.findall(r"[A-Za-zÀ-ÿ]{3,}", text or ""))


def con_ricettario(testo: str, locale: str, note: list[str] | None = None) -> str:
    """Riconosce i piatti soliti del locale nel testo letto dall'IA (Ricettario.py + ricettario.json):
    unisce le righe spezzate, scrive i nomi giusti, toglie i prezzi improbabili. Se il modulo o il
    file mancano, o qualcosa va storto, il testo resta com'è."""
    try:
        import Ricettario
        return Ricettario.riconosci(testo, locale, note_uscita=note,
                                    vere=[w.upper() for w in PAROLE_VERE_BASE]) or testo
    except Exception as exc:
        print(f"  Ricettario non usato: {exc}")
        return testo


def leggi_a_mano(letto: str, locale: str) -> str:
    """Dal testo letto dall'IA a quello da pubblicare: ricettario, correzione delle parole rimaste
    (IA), di nuovo ricettario (così un piatto riconosciuto non può essere rovinato dalla correzione)."""
    return con_ricettario(ai_correct(con_ricettario(letto, locale)), locale)


def menu_photo_text(path: Path | None, shop: dict[str, Any]) -> str:
    """Testo del MENU scritto nella foto, riga per riga, per il pulsante "Testo" del sito, il
    riassunto e la ricerca di Putignano Utile: OCR di Windows e, per i menu scritti a mano o quando
    l'OCR legge poco, la lettura con l'intelligenza artificiale sul PC (Ollama)."""
    if not path or not path.is_file():
        return ""
    rules = shop.get("testo", {}) or {}
    a_mano = rules.get("attivo", True) is False or rules.get("lettore") == "ia"
    text = "" if a_mano else ocr_lines(path)
    if a_mano or real_words(text) < AI_MIN_WORDS:
        letto = ai_lines(path, locale=shop.get("id", ""))
        if real_words(letto) > real_words(text):
            return leggi_a_mano(letto, shop.get("id", ""))
    return text


DAY_NAMES = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
REST_STATE = DATA / "riposi.json"


def rest_days_in_text(text: str) -> set[int]:
    """Giorni di riposo settimanale scritti in un post o in una foto degli orari, es.
    "Lunedì GIORNO DI CHIUSURA", "chiuso il lunedì", "riposo settimanale: domenica".
    Restituisce i numeri dei giorni (0 = lunedì). Un "lunedì chiuso" isolato conta solo
    se il testo è una tabella di orari (almeno tre orari tipo 9:30 - 20:00)."""
    lowered = (text or "").lower()
    day = r"(lun|mar|mer|gio|ven|sab|dom)[a-zàèéìòù]*"
    found: set[int] = set()
    patterns = [rf"\b{day}\W+giorno di chiusura", rf"\b{day}\W+(?:riposo|chiusura) settimanale",
                rf"(?:riposo|chiusura) settimanale\W+(?:il\s+)?{day}", rf"\bchius[oai]\s+(?:il|ogni)\s+{day}"]
    if len(re.findall(r"\d{1,2}[:.]\d{2}\s*-\s*\d{1,2}[:.]\d{2}", lowered)) >= 3:
        patterns.append(rf"\b{day}\W{{0,3}}chius[oaiu]")
    for pattern in patterns:
        for match in re.finditer(pattern, lowered):
            found.add(WEEKDAYS[match.group(1)])
    return found


def learn_rest_days(shop: dict[str, Any], text: str) -> None:
    """Ricorda (dati/riposi.json) i giorni di riposo trovati nei post del locale."""
    days = rest_days_in_text(text)
    if not days:
        return
    state = read_json(REST_STATE, {})
    known = set(state.get(shop["id"], []))
    if not days <= known:
        state[shop["id"]] = sorted(known | days)
        save_json(REST_STATE, state)
        print(f"  {shop['nome']} - giorno di riposo settimanale: {', '.join(DAY_NAMES[d] for d in sorted(days))}")


def rest_days(shop: dict[str, Any]) -> set[int]:
    """Giorni di riposo: quelli scritti in locali.json ("riposo": ["lunedì"]) più quelli letti nei post."""
    configured = {WEEKDAYS[name.strip().lower()[:3]] for name in shop.get("riposo", []) if name.strip()[:3].lower() in WEEKDAYS}
    return configured | set(read_json(REST_STATE, {}).get(shop["id"], []))


def fixed_menu_days(shop: dict[str, Any]) -> set[int]:
    """Giorni in cui vale il "menu fisso" del locale (locali.json: "menu_fisso": {"giorni":
    ["martedì", "mercoledì", "giovedì", "venerdì"]}): numeri 0 = lunedì. Vuoto se non c'è."""
    names = (shop.get("menu_fisso") or {}).get("giorni", [])
    return {WEEKDAYS[name.strip().lower()[:3]] for name in names if name.strip()[:3].lower() in WEEKDAYS}


def fixed_menu_valid(shop: dict[str, Any], published: date | None, today: date | None = None) -> bool:
    """True se un menu pubblicato il giorno "published" vale ancora oggi come menu fisso: oggi è
    uno dei giorni del menu fisso e il menu è di questa settimana (pubblicato da domenica scorsa
    in poi, mai nel futuro). Es. Guagliò: menu del martedì valido anche mercoledì-venerdì."""
    today = today or date.today()
    days = fixed_menu_days(shop)
    if not days or published is None or today.weekday() not in days:
        return False
    week_start = today - timedelta(days=today.weekday() + 1)  # domenica prima del lunedì
    return week_start <= published <= today


def apply_fixed_menu(shop: dict[str, Any], result: Result) -> Result:
    """Menu fisso: il menu di questa settimana (es. pubblicato martedì) diventa il menu di OGGI
    in tutti i giorni indicati in "menu_fisso", così sito, PDF, video e post lo mostrano tutta la
    settimana come per gli altri locali. Fuori da quei giorni non cambia niente."""
    if result.image and result.menu_day and result.menu_day != date.today() \
            and fixed_menu_valid(shop, result.menu_day):
        print(f"  {shop['nome']} - menu fisso del {result.menu_day:%d/%m}: vale anche oggi")
        return Result(result.image, date.today(), result.source, result.checked_at, result.error)
    return result


def rest_day_sign(shop: dict[str, Any], target: Path) -> None:
    """Salva il cartello "CHIUSO" (vedi rest_day_sign_image) come foto del menu del giorno di riposo."""
    rest_day_sign_image(shop).save(target, quality=92, optimize=True)


def rest_day_sign_image(shop: dict[str, Any]):
    """Cartello "CHIUSO" (1080x1350, si legge bene sul cellulare) mostrato al posto del menu nel
    giorno di riposo: logo, nome e indirizzo completo del locale, CHIUSO in grande, il giorno e
    quando riapre. Viene ridisegnato anche per i PDF, così ha sempre l'aspetto attuale."""
    from PIL import Image, ImageDraw
    today = date.today()
    days = rest_days(shop)
    reopen = next((today + timedelta(days=k) for k in range(1, 8) if (today + timedelta(days=k)).weekday() not in days), None)
    width, height = 1080, 1350
    image = Image.new("RGB", (width, height), (255, 253, 247))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((40, 40, width - 40, height - 40), radius=48, outline=(200, 40, 40), width=14)
    logo = video_logo({"logo": shop_logo_source(shop), "nome": shop["nome"]}, 260).convert("RGBA")
    image.paste(logo, ((width - 260) // 2, 120), logo)
    add_link(image, ((width - 260) // 2, 120, (width + 260) // 2, 380), source_link(shop))  # logo -> fonte
    font, name = video_fit_text(draw, shop["nome"], 74, True, width - 160)
    draw.text((width / 2, 450), name, font=font, fill=(40, 40, 40), anchor="mt")
    box = sign_address(draw, width / 2, 540, full_address(shop), width - 160)
    if shop.get("indirizzo"):  # nome + indirizzo = una sola zona da toccare per la mappa
        add_link(image, union_box(draw.textbbox((width / 2, 450), name, font=font, anchor="mt"), box),
                 maps_link(shop.get("nome", ""), shop["indirizzo"]))
    draw.text((width / 2, 740), "CHIUSO", font=video_font(190, bold=True), fill=(200, 40, 40), anchor="mm")
    draw.text((width / 2, 900), f"Oggi è {DAY_NAMES[today.weekday()]}", font=video_font(58, bold=True),
              fill=(40, 40, 40), anchor="mt")
    draw.text((width / 2, 980), "giorno di riposo settimanale", font=video_font(46),
              fill=(90, 90, 90), anchor="mt")
    if reopen:
        draw.text((width / 2, 1100), f"Riapre {DAY_NAMES[reopen.weekday()]} {reopen.day}", font=video_font(52, bold=True),
                  fill=(30, 120, 60), anchor="mt")
    app_link(image, draw, (width / 2, height - 110), "tinyurl.com/menurosticcerie", video_font(34), "mm")
    return image


def rest_day_result(shop: dict[str, Any], folder: Path, checked: str) -> Result:
    """Oggi è il giorno di riposo: la scheda mostra il cartello "CHIUSO" al posto del menu e il menu
    non viene cercato (né su Facebook né altrove: sicuramente non c'è)."""
    today = date.today()
    path = folder / f"{today.isoformat()}_riposo.jpg"
    if not path.exists():
        for old in folder.glob(f"{today.isoformat()}_riposo.*"):  # vecchio avviso solo testo
            remove_file(old)
        rest_day_sign(shop, path)
        print(f"  {shop['nome']} - oggi è chiuso (riposo settimanale): cartello CHIUSO, menu non cercato")
    return Result(path, today, "riposo settimanale", checked)


def clear_old_rest_signs(folder: Path) -> None:
    """Nei giorni di apertura toglie i cartelli dei riposi passati: la scheda torna al menu."""
    today = date.today().isoformat()
    for old in folder.glob("*_riposo.*"):
        if not old.name.startswith(today):
            remove_file(old)


def closure_note(path: Path | None) -> str:
    """"Chiuso fino al 07/10" se il file è un avviso di chiusura salvato da closure_period."""
    if path and path.stem.endswith("_riposo"):
        return "Chiusura settimanale"  # scritta rossa in grassetto nel riquadro della lista
    match = re.search(r"_chiusura_fino_(\d{4})(\d{2})(\d{2})", path.stem) if path else None
    return f"Chiuso fino al {match.group(3)}/{match.group(2)}" if match else ""


def fix_stale_written_date(shop: dict[str, Any], written: date | None, posted: date | None) -> date | None:
    """Data scritta nel menu PRIMA del giorno in cui il post è stato pubblicato (es. A Braciami,
    post di sabato 7/11 con scritto "06/11/2026"): un menu non si pubblica dopo il suo giorno,
    quindi la data è un errore del locale (copiata dal post del giorno prima) e vale il giorno di
    pubblicazione. Se il giorno di pubblicazione non si conosce, resta la data scritta."""
    if written and posted and written < posted:
        print(f"  {shop['nome']} - data scritta {written:%d/%m} ma post pubblicato il {posted:%d/%m}: "
              f"uso {posted:%d/%m} (data sbagliata nel post)")
        return posted
    return written


def text_post_result(shop: dict[str, Any], source: dict[str, Any], folder: Path, text: str, checked: str,
                     posted: date | None = None) -> Result:
    """Post senza foto: avviso di chiusura oppure menu scritto nel testo del post.
    Il menu viene salvato come AAAA-MM-GG_testo.json e mostrato riga per riga nella scheda."""
    name = source.get("nome", "browser")
    print(f"  {shop['nome']} - testo letto (post senza foto): {' '.join(text.split())[:160]}")
    learn_rest_days(shop, text)
    closed = closure_today(text)
    if closed:
        print(f"  {shop['nome']} - avviso di chiusura dal {closed[0]:%d/%m} al {closed[1]:%d/%m}")
        return Result(save_closure(folder, closed, None, text), date.today(), name, checked)
    clean = "\n".join(line.strip() for line in clean_post_text(text).splitlines() if line.strip())
    if not text_is_menu(text, source):
        # es. "Polpette fritte... Menu su Whatsapp": la parola "menu" da sola non basta.
        # Se in un giro precedente questo stesso testo era stato preso per un menu, lo tolgo
        for wrong in folder.glob("*_testo.json"):
            if read_json(wrong, {}).get("testo") == clean:
                DISCARDED.mkdir(parents=True, exist_ok=True)
                move_file(wrong, DISCARDED / f"{shop['id']}_{wrong.name}")
                print(f"  {shop['nome']} - tolto {wrong.name} (non era un menu): ora in dati/scartati")
        raise NotAMenu("il post (solo testo) non sembra un menu")
    written_day = plausible_menu_date(clean)  # data o giorno scritto nel post ("MENÙ DI SABATO")
    written_day = fix_stale_written_date(shop, written_day, posted)  # data vecchia in un post nuovo
    for earlier in sorted(folder.glob("*_testo.json")):  # stesso testo già visto: resta la sua data
        if read_json(earlier, {}).get("testo") == clean:
            if written_day and written_day != image_date(earlier):
                corrected = folder / f"{written_day.isoformat()}_testo.json"
                move_file(earlier, corrected)
                return Result(corrected, written_day, name, checked)
            return Result(earlier, image_date(earlier), name, checked)
    # senza data scritta vale il giorno di pubblicazione del post (un post di ieri non è di oggi)
    day = written_day or (posted if posted and posted < date.today() else date.today())
    lines = [line for line in clean.splitlines() if not line.lower().startswith(("altro", "mostra"))]
    lines = cut_post_lines(lines, source)
    path = folder / f"{day.isoformat()}_testo.json"
    save_json(path, {"data": day.isoformat(), "testo": clean, "sezioni": [
        {"titolo": "Menu del giorno", "piatti": [{"nome": line, "prezzo": "", "descrizione": ""} for line in lines]}]})
    return Result(path, day, name, checked)


def cut_post_lines(lines: list[str], source: dict[str, Any]) -> list[str]:
    """Righe del menu dentro un post lungo (fonte con "testo_dopo" / "testo_prima_di", espressioni
    regolari senza maiuscole/minuscole): si tengono le righe PRIMA della prima che corrisponde a
    "testo_prima_di" e DOPO l'ultima, sopra quella, che corrisponde a "testo_dopo". Es. Da Giuseppe:
    dopo "...ti aspettano oggi", prima di "Dai sapori..." (indirizzo, telefono e hashtag via).
    Se una delle due non si trova, quel taglio non si fa."""
    start, end = 0, len(lines)
    if source.get("testo_prima_di"):
        found = [i for i, line in enumerate(lines) if re.search(source["testo_prima_di"], line, re.I)]
        if found:
            end = found[0]
    if source.get("testo_dopo"):  # l'ULTIMA riga che corrisponde, prima della fine del menu
        found = [i for i in range(end) if re.search(source["testo_dopo"], lines[i], re.I)]
        if found:
            start = found[-1] + 1
    kept = lines[start:end] or lines
    return [re.sub(r"^[\-–—•*_·]+\s*", "", line) for line in kept]  # "- Lasagna" -> "Lasagna"


MENU_WORDS = ["menu", "menù", "primi", "secondi", "contorni", "del giorno", "piatti", "antipasti"]

# frasi che da sole dicono "questo è il menu di un giorno" (non basta la parola "menù":
# "il menù è ricco e goloso, menu su Whatsapp" accompagna una foto pubblicitaria)
MENU_PHRASES = re.compile(
    r"men[uù]\s+(?:del\s+giorno|di\s+oggi|giornaliero|d['’]asporto|di\s+(?:luned|marted|mercoled|gioved|venerd|sabato|domenica))"
    r"|piatti\s+del\s+giorno|proposte\s+del\s+giorno|oggi\s+(?:trovate|abbiamo|vi\s+proponiamo|propon\w*)"
    # "L'Eclettico oggi propone... CAVATELLI COZZE E VONGOLE..." (il nome del locale sta in mezzo)
    r"|\bpropone\s*(?:\.{2,}|…|:)|\bla\s+proposta\s+di\s+oggi"
    # "Menù del / giorno GIOVEDÌ" (Impasta): l'OCR spesso perde "Menù del" scritto grande
    r"|\bgiorno\s+(?:luned|marted|mercoled|gioved|venerd|sabato|domenica)", re.IGNORECASE)
# anche al singolare: "PRIMO ... SECONDO ..." (La Stella Blu, 5/11: menu scartato perché c'erano
# solo "primo" e "secondo", non "primi" e "secondi"). Le sezioni si contano con sections_in()
MENU_SECTIONS = re.compile(r"\b(?:antipast[oi]|prim[oi]|second[oi]|contorn[oi]|dolc[ei]|frutta)\b", re.IGNORECASE)


def sections_in(text: str) -> int:
    """Quante sezioni diverse del menu (antipasti, primi, secondi, contorni, dolci, frutta) ci sono
    nel testo: "primo" e "primi" contano come una sola."""
    return len({found.lower()[:4] for found in MENU_SECTIONS.findall(text or "")})
# nomi di piatti e ingredienti: un elenco di piatti è un menu anche senza la parola "menu"
# (es. L'Eclettico: "oggi propone... CAVATELLI COZZE E VONGOLE, ORECCHIETTE CON POLPETTINE,
# PESCE SPADA ALLA PIASTRA, PAILLARD AI FERRI, CAROTE VICHY")
DISH_WORDS = re.compile(
    r"\b(?:spaghett\w*|pennett\w*|penne|cavatell\w*|orecchiett\w*|troccol\w*|fusill\w*|rigatoni|paccheri|"
    r"lasagn\w*|tagliatell\w*|fettuccin\w*|gnocch\w*|ravioli|risott\w*|minestr\w*|zupp\w*|vellutat\w*|"
    r"pasta|riso|ragù|ragu|sugo|arrabbiata|carbonara|amatriciana|parmigiana|polpett\w*|polpettin\w*|"
    r"braciol\w*|salsicc\w*|bombett\w*|arrosto|arrost\w*|rosticin\w*|maiale|manzo|vitello|pollo|tacchino|"
    r"agnello|cotolett\w*|scaloppin\w*|paillard|bistecc\w*|tagliata|spezzatino|stinco|pesce|spada|"
    r"salmone|tonno|merluzzo|baccal\w*|orata|branzino|calamar\w*|seppi\w*|gamber\w*|cozze|vongole|"
    r"frittur\w*|fritt\w*|grigliat\w*|griglia|piastra|ferri|forno|verdur\w*|insalat\w*|patat\w*|"
    r"carot\w*|zucchin\w*|melanzan\w*|peperon\w*|funghi|ceci|fave|lenticchie|fagioli|legumi|cime|"
    r"rape|friarielli|caponata|frittat\w*|mozzarell\w*|burrata|focacc\w*|panzerott\w*|tiella)\b",
    re.IGNORECASE)

# modi di cottura e parole generiche: non bastano da sole per dire che il testo elenca dei piatti
COOKING_WORDS = re.compile(r"(?:pesce|forno|griglia|grigliat\w*|piastra|ferri|fritt\w*|frittur\w*|arrost\w*|sugo)",
                           re.IGNORECASE)


def looks_like_dishes(text: str) -> bool:
    """Il testo elenca dei piatti? Almeno quattro nomi di piatti/ingredienti diversi, oppure tre
    in un vero elenco (righe o voci brevi separate da a capo, virgole, punti elenco).
    Tre parole sparse in una frase pubblicitaria non bastano: "Da Impasta i panzerotti fritti li
    trovi di sera... Rosticceria - Focacceria" (post di Impasta dell'8/10) NON è un menu."""
    # le parole di cottura e "pesce" da sole non fanno un piatto: "Il cefalo: un pesce semplice...
    # perfetto al forno, alla griglia o in padella" (La Stella Blu, 5/11) è una pubblicità, non un
    # menu. Contano solo insieme a veri nomi di piatti/ingredienti (es. "pesce spada alla piastra")
    def dishes(piece: str) -> set[str]:
        return {plain(word) for word in DISH_WORDS.findall(piece)}

    def real(found: set[str]) -> set[str]:
        return {word for word in found if not COOKING_WORDS.fullmatch(word)}

    found = dishes(text or "")
    if len(found) >= 4 and len(real(found)) >= 3:
        return True
    items, words = 0, set()
    for piece in re.split(r"[\n,;•●·▪–]|\s-\s|\.\s", text or ""):
        size = len(re.findall(r"[A-Za-zÀ-ÿ']+", piece))
        if 1 <= size <= 8 and real(dishes(piece)):
            items += 1
            words.update(dishes(piece))
    return items >= 3 and len(words) >= 3 and len(real(words)) >= 2
POST_MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
               "settembre", "ottobre", "novembre", "dicembre"]


def text_is_menu(text: str, source: dict[str, Any]) -> bool:
    """Il testo (del post o scritto nella foto) è un menu? Una frase tipo "menù del giorno",
    almeno due sezioni (primi, secondi, contorni...), una data, o una frase scelta per quel
    locale in "parole_menu" diversa dalle parole generiche (es. "oggi trovate")."""
    if MENU_PHRASES.search(text) or sections_in(text) >= 2:
        return True
    if looks_like_dishes(text):
        return True
    own = [word for word in source.get("parole_menu", []) if word not in MENU_WORDS]
    if any(word in text.lower() for word in own):
        return True
    return bool(plausible_menu_date(text)) and any(word in text.lower() for word in MENU_WORDS)


def text_lists_menu(text: str, source: dict[str, Any]) -> bool:
    """Il testo del post contiene davvero un menu (non solo la parola o una frase di invito):
    almeno due sezioni (primi, secondi, contorni...), una data o un giorno della settimana
    del menu, o una frase scelta per quel locale in "parole_menu"."""
    if sections_in(text) >= 2 or plausible_menu_date(text or ""):
        return True
    if looks_like_dishes(text):
        return True
    own = [word for word in source.get("parole_menu", []) if word not in MENU_WORDS]
    return any(word in (text or "").lower() for word in own)


def photo_has_writing(photo_text: str, alt: str) -> bool:
    """La foto contiene scritte? (OCR con almeno 4 parole vere, o Facebook che la descrive con "testo")."""
    words = re.findall(r"[A-Za-zÀ-ÿ]{3,}", photo_text or "")
    return len(words) >= 4 or "testo" in (alt or "").lower()


def story_age_day(text: str) -> date | None:
    """Giorno di pubblicazione di una storia dalla sua età scritta accanto al nome:
    "adesso", "15 min", "7 h", "3 ore". Prima bastava "ultime 24 ore": dopo mezzanotte la storia
    di ieri mattina ("15 h") risultava di oggi. None se l'età non c'è (storia più vecchia o non letta)."""
    now = datetime.now()
    match = re.search(r"(?<![\w])(\d{1,2})\s*(min|minuti|minuto|m|h|ore|ora)(?![\w])|(?<![\w])(adesso)(?![\w])",
                      text or "", re.IGNORECASE)
    if not match:
        return None
    if match.group(3):
        return now.date()
    number, unit = int(match.group(1)), match.group(2).lower()
    return (now - (timedelta(hours=number) if unit in ("h", "ore", "ora") else timedelta(minutes=number))).date()


def post_day(header: str) -> date | None:
    """Giorno di pubblicazione da quello che Facebook scrive accanto al nome nel post:
    "20 minuti fa", "6 ore fa", "circa un'ora fa", "ieri alle 18:30", "un giorno fa", "2 giorni fa",
    "7 ottobre alle ore 12:00", "1 sett", "Giovedì 8 ottobre 2026 alle ore 14:26" (descrizione
    del link della data, letta da BrowserCollector). Si guarda solo l'inizio del post (prima del testo)."""
    head = " ".join(header.split("\n")[:6]).lower()[:200]
    now = datetime.now()
    patterns = [
        (r"\b(\d+)\s*(?:min|minuti|minuto)\b", lambda n: now - timedelta(minutes=n)),
        (r"\b(\d+)\s*(?:h|ore|ora)\b", lambda n: now - timedelta(hours=n)),
        (r"\b(?:un['’]ora|circa un['’]ora)\b", lambda n: now - timedelta(hours=1)),
        (r"\bieri\b", lambda n: now - timedelta(days=1)),
        # "1 sett", "2 settimane", "3 mesi", "1 anno": post vecchi rimasti in cima alla pagina
        (r"\b(\d+)\s*(?:sett|settimana|settimane)\b", lambda n: now - timedelta(weeks=n)),
        (r"\buna settimana fa\b", lambda n: now - timedelta(weeks=1)),
        (r"\b(\d+)\s*(?:mese|mesi)\b", lambda n: now - timedelta(days=30 * n)),
        (r"\b(\d+)\s*(?:anno|anni)\b", lambda n: now - timedelta(days=365 * n)),
        (r"\b(\d+)\s*(?:g|giorni)\b", lambda n: now - timedelta(days=n)),
        (r"\bun giorno fa\b", lambda n: now - timedelta(days=1)),
    ]
    for pattern, when in patterns:
        match = re.search(pattern, head)
        if match:
            number = int(match.group(1)) if match.groups() and match.group(1) else 0
            return when(number).date()
    match = re.search(r"\b(\d{1,2})\s+(" + "|".join(POST_MONTHS) + r")\b(?:\s+(20\d{2}))?", head)
    if match:
        year = int(match.group(3) or now.year)
        try:
            day = date(year, POST_MONTHS.index(match.group(2)) + 1, int(match.group(1)))
        except ValueError:
            return None
        return day if day <= now.date() else date(year - 1, day.month, day.day)
    return None


_RANGE_DAY = r"(?:(?:luned|marted|mercoled|gioved|venerd)[iì]|sabato|domenica)\W{0,3}"
_RANGE_END = r"(?:\s*[/.]\s*(\d{1,2})\b|\s+(" + "|".join(MONTHS) + r"))?"
MENU_RANGE = re.compile(
    r"\bda(?:l|ll['’])?\s+(?:" + _RANGE_DAY + r")?(\d{1,2})" + _RANGE_END +
    r"\s+(?:a|al|all['’]|fino\s+a(?:l)?)\s*(?:" + _RANGE_DAY + r")?(\d{1,2})" + _RANGE_END, re.IGNORECASE)


def menu_range(text: str) -> tuple[date, date] | None:
    """Periodo di validità scritto nel menu: "IL MENU DA MARTEDÌ 3 A VENERDÌ 6 NOVEMBRE", "dal 3 al
    6/11", "dal 30 ottobre al 2 novembre". Il mese può mancare in una o in tutte e due le date: si
    prende quello che rende il periodo più vicino a oggi. Solo periodi da 1 a 14 giorni.
    Caso che l'ha reso necessario: Guagliò, 5/11/2026, menu valido dal martedì al venerdì: prima si
    leggeva solo "6 novembre" e il menu risultava di domani invece che di oggi."""
    today = date.today()
    fixed = fix_ocr_dates(text or "")
    for match in MENU_RANGE.finditer(fixed):
        d1, m1n, m1w, d2, m2n, m2w = match.groups()
        if not (m1n or m1w or m2n or m2w or re.search(_RANGE_DAY, match.group(0), re.IGNORECASE)):
            continue  # "da 5 a 7" senza mese né giorno della settimana: può essere un prezzo o un orario
        if re.match(r"\s*(?:€|euro|eur\b|%|pers|anni|ore\b|minut|cm\b|kg\b|pezz|[.,:]\d)", fixed[match.end():], re.IGNORECASE):
            continue
        def month_of(number: str | None, word: str | None) -> int | None:
            if word:
                return MONTHS[word.lower()]
            return int(number) if number and 1 <= int(number) <= 12 else None
        m1, m2 = month_of(m1n, m1w), month_of(m2n, m2w)
        candidates = []
        for end_month in ([m2] if m2 else [(today.month - 2) % 12 + 1, today.month, today.month % 12 + 1]):
            for start_month in ([m1] if m1 else [end_month, (end_month - 2) % 12 + 1]):
                try:
                    end = menu_page_date(f"{int(d2)} {list(MONTHS)[end_month - 1]}")
                    start = menu_page_date(f"{int(d1)} {list(MONTHS)[start_month - 1]}")
                except (RuntimeError, ValueError):
                    continue
                if 1 <= (end - start).days <= 13:
                    candidates.append((start, end))
        if candidates:
            return min(candidates, key=lambda pair: 0 if pair[0] <= today <= pair[1]
                       else min(abs((pair[0] - today).days), abs((pair[1] - today).days)))
    return None


def plausible_menu_date(text: str) -> date | None:
    """Data del menu scritta nel post o nella foto (es. "Menu del giorno Sabato 3/10"),
    accettata solo se è tra 7 giorni fa e domani (evita prezzi o date lontane).
    Menu valido per più giorni ("dal martedì 3 al venerdì 6", vedi menu_range): se oggi è nel
    periodo vale per OGGI; se il periodo inizia domani vale per domani; se è finito da poco vale
    per il suo ultimo giorno."""
    if not text:
        return None
    period = menu_range(text)
    if period:
        start, end = period
        today = date.today()
        if start <= today <= end:
            return today
        if (start - today).days == 1:
            return start
        if 0 < (today - end).days <= 7:
            return end
        return None
    for day in dates_in_text(fix_ocr_dates(text)):
        if -7 <= (day - date.today()).days <= 1:
            return day
    # nessuna data ma il giorno della settimana: "MENÙ DI SABATO", "Menu del giorno lunedì"
    # nomi interi ("giorno" non deve valere come "giovedì")
    match = re.search(r"\bmen[uù]\b[^\n]{0,25}?\b(luned[iì]|marted[iì]|mercoled[iì]|gioved[iì]|venerd[iì]|sabato|domenica)\b",
                      text.lower())
    if match:
        today = date.today()
        name = match.group(1)[:3]
        return today - timedelta(days=(today.weekday() - WEEKDAYS[name]) % 7)
    return None


ALL_SHOPS: list[dict[str, Any]] = []  # tutti i locali di locali.json (impostato da run)
# nomi di locale che sono anche parole comuni ("fantasia di verdure"): per questi conta solo il telefono
COMMON_NAME_WORDS = {"fantasia", "impasta"}


def plain(text: str) -> str:
    """Minuscolo e senza accenti: "IMPASTAMÒ" -> "impastamo"."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", text or "").lower() if not unicodedata.combining(c))


def other_shop_named(text: str, shop: dict[str, Any]) -> str:
    """Nome dell'ALTRO locale a cui appartiene il menu letto, se nel testo (post o foto) compare
    il suo telefono o il suo nome e non quello del locale controllato. Es. Le delizie di Michela
    che ricondivide nella sua storia il menu di Impastamò ("IMPASTAMÒ ... 3925361536")."""
    flat, digits = plain(text), re.sub(r"\D", "", text or "")
    own = plain(shop.get("nome", ""))
    own_phone = re.sub(r"\D", "", shop.get("telefono", ""))
    if (own and re.search(rf"\b{re.escape(own)}\b", flat)) or (len(own_phone) >= 8 and own_phone in digits):
        return ""
    for other in ALL_SHOPS:
        if other.get("id") == shop.get("id"):
            continue
        phone = re.sub(r"\D", "", other.get("telefono", ""))
        name = plain(re.sub(r"\s*\(.*?\)", "", other.get("nome", ""))).strip()
        if len(phone) >= 8 and phone in digits:
            return other["nome"]
        if name and name not in COMMON_NAME_WORDS and len(name) >= 5 and re.search(rf"\b{re.escape(name)}\b", flat):
            return other["nome"]
    return ""


class NotAMenu(RuntimeError):
    """Il post letto non è un menu (pubblicità, foto di un piatto, auguri...)."""


DISCARDED = DATA / "scartati"  # foto tolte da ingresso perché non erano il menu di quel giorno
CAPTURES = TEMP / "catture"  # foto appena scaricate, prima di sapere se sono un menu (fuori da Dropbox)


def place_capture(folder: Path, image: Path) -> Path:
    """Sposta una foto da C:\\Temp\\Menu\\catture in ingresso/<id> come AAAA-MM-GG_online.jpg (menu di oggi)."""
    if image.parent == folder:
        return image
    final = folder / f"{date.today().isoformat()}_online{image.suffix}"
    move_file(image, final)
    return final


# ------------------------------------------------------------------------------------------------
# MENU SU PIÙ IMMAGINI (dall'08/11/2026, es. L'Eclettico Bistrot: storia Instagram in 5 parti con
# "1/5", "2/5"... in alto a destra). Se l'immagine accettata come menu dice "1/N" (oppure il locale
# ha "menu_su_piu_parti": true nella fonte di locali.json), si leggono anche le parti successive
# della storia (o le foto successive dello stesso post) e si uniscono in UNA immagine a griglia
# (join_menu_parts), che diventa il menu del giorno. Una parte vale come seguito se dice "K/N"
# oppure ha la stessa data del menu. Il risultato è ricordato in dati/parti-menu.json: se la prima
# immagine non cambia, ai giri successivi non si rilegge tutto.
# ------------------------------------------------------------------------------------------------
MENU_PARTS = DATA / "parti-menu.json"
MAX_MENU_PARTS = 8


def page_counter(text: str) -> tuple[int, int] | None:
    """Numero di pagina scritto nell'immagine: "1/5", "2 / 5", "1 di 5" -> (1, 5). Non le date
    ("8/11", "1/12/2026"): numero <= totale, totale tra 2 e MAX_MENU_PARTS, niente "/" dopo."""
    for match in re.finditer(r"(?<![\d/.,])([1-9])\s*(?:/|di)\s*([2-9])(?![\d/.,])", text or ""):
        number, total = int(match.group(1)), int(match.group(2))
        if number <= total <= MAX_MENU_PARTS:
            return number, total
    return None


def join_menu_parts(images: list[Path], target: Path, frame_width: int = 720) -> None:
    """Unisce le parti del menu in una griglia: si sceglie il numero di colonne che le rende più
    grandi possibile dentro lo spazio del menu nella pagina A4 (circa 1100 x 1400), nell'ordine
    da sinistra a destra e dall'alto in basso, con un piccolo spazio bianco tra una e l'altra."""
    from PIL import Image
    frames = []
    for path in images:
        with Image.open(path) as picture:
            frame = picture.convert("RGB")
        frames.append(frame.resize((frame_width, max(1, round(frame.height * frame_width / frame.width))), Image.LANCZOS))
    cell_h, gap = max(frame.height for frame in frames), 16
    area_w, area_h = 1100, 1400
    best = 1
    best_scale = 0.0
    for columns in range(1, len(frames) + 1):
        rows = -(-len(frames) // columns)
        width, height = columns * frame_width + (columns - 1) * gap, rows * cell_h + (rows - 1) * gap
        scale = min(area_w / width, area_h / height)
        if scale > best_scale:
            best, best_scale = columns, scale
    rows = -(-len(frames) // best)
    sheet = Image.new("RGB", (best * frame_width + (best - 1) * gap, rows * cell_h + (rows - 1) * gap), "white")
    for index, frame in enumerate(frames):
        x, y = (index % best) * (frame_width + gap), (index // best) * (cell_h + gap)
        sheet.paste(frame, (x, y))
    sheet.save(target, "JPEG" if target.suffix.lower() in (".jpg", ".jpeg") else None, quality=90)


def add_menu_parts(shop: dict[str, Any], source: dict[str, Any], browser: "BrowserCollector",
                   result: Result) -> Result:
    """Menu su più immagini: aggiunge le parti successive alla prima (vedi sopra). Se qualcosa non
    va resta il menu di una sola immagine, come prima."""
    first = result.image
    if not first or not first.is_file() or first.suffix.lower() not in IMAGE_EXTENSIONS \
            or not result.menu_day or result.menu_day < date.today() or "_chiusura_" in first.name:
        return result
    first_text = f"{browser.last_text}\n{ocr_image(first)}"
    counter = page_counter(ocr_image(first)) or page_counter(browser.last_text)
    if not (counter and counter[0] == 1) and not source.get("menu_su_piu_parti"):
        return result
    total = counter[1] if counter and counter[0] == 1 else MAX_MENU_PARTS
    story = bool(source.get("apri_storia") and not source.get("selettore"))
    sequence = list(getattr(browser, "last_sequence", []) or []) if story else []
    if story and not sequence:
        return result  # nessuna parte successiva letta insieme alla prima (vedi story_sequence)
    sign = file_hash(first)
    memo = read_json(MENU_PARTS, {})
    done = memo.get(shop["id"], {})
    saved = Path(done.get("file", ""))
    if done.get("prima") == sign and done.get("data") == date.today().isoformat() and saved.is_file():
        shutil.copy2(saved, first)  # stessa prima parte di un giro fa: si riusa l'unione già fatta
        return result
    menu_day = plausible_menu_date(first_text)
    parts_dir = CAPTURES / f"{shop['id']}_parti"
    shutil.rmtree(parts_dir, ignore_errors=True)
    parts_dir.mkdir(parents=True, exist_ok=True)
    keep_first = parts_dir / f"01{first.suffix}"
    shutil.copy2(first, keep_first)
    images = [keep_first]
    numbers = {1: keep_first} if counter and counter[0] == 1 else {}
    seen = {sign}
    for step in range(1, total):
        if story:  # già lette nella stessa apertura della storia
            if step > len(sequence):
                break
            image = sequence[step - 1]
        else:
            try:
                image = browser.capture(shop, {**source, "_foto": step})
            except Exception as exc:
                print(f"  {shop['nome']} - parte {step + 1} del menu non letta ({str(exc).splitlines()[0][:80]})")
                break
        if image is None or not image.is_file():
            break
        digest = file_hash(image)
        if digest in seen:  # la stessa parte letta due volte (la storia non era ancora andata avanti)
            continue
        text = ocr_image(image)
        found = page_counter(text)
        same_day = bool(menu_day and plausible_menu_date(text) == menu_day)
        if not ((found and (not counter or found[1] == counter[1])) or same_day):
            print(f"  {shop['nome']} - parte {step + 1}: non è il seguito del menu, mi fermo")
            break
        seen.add(digest)
        kept = parts_dir / f"{len(images) + 1:02d}{image.suffix}"
        shutil.copy2(image, kept)
        if found and found[0] not in numbers:
            numbers[found[0]] = kept
        images.append(kept)
    if numbers and len(numbers) == len(images):  # tutte numerate: nell'ordine 1/N, 2/N...
        images = [numbers[key] for key in sorted(numbers)]
    if len(images) < 2:
        return result
    try:
        join_menu_parts(images, first)
    except Exception as exc:
        print(f"  {shop['nome']} - parti del menu non unite: {exc}")
        shutil.copy2(keep_first, first)
        return result
    stored = parts_dir.parent / f"{shop['id']}_menu_unito{first.suffix}"
    shutil.copy2(first, stored)
    memo[shop["id"]] = {"prima": sign, "data": date.today().isoformat(), "file": str(stored), "parti": len(images)}
    save_json(MENU_PARTS, memo)
    print(f"  {shop['nome']} - menu su {len(images)} immagini" + (f" (scritto {counter[0]}/{counter[1]})" if counter else "")
          + ": unite in una sola")
    return result


def post_variants(source: dict[str, Any]) -> list[dict[str, Any]]:
    """La fonte per il 1°, 2°, 3°... post della pagina ("post_da_controllare", 5 se non indicato):
    nei selettori [aria-posinset='1'] diventa '2', '3'...
    Per una storia Instagram ("apri_storia"): la 1ª, 2ª, 3ª... parte della storia ("parti_storia", 3)."""
    if source.get("apri_storia") and not source.get("selettore"):
        parts = int(source.get("parti_storia", 3))
        return [{**source, "parte_storia": number} for number in range(parts)]
    count = int(source.get("post_da_controllare", 5))
    if "posinset='1'" not in source.get("selettore", ""):
        return [source]
    return [{**source, **{key: source[key].replace("posinset='1'", f"posinset='{number}'")
                          for key in ("selettore", "selettore_testo") if source.get(key)}}
            for number in range(1, count + 1)]


def picture_print(path: Path) -> tuple[list[int], list[int]] | None:
    """Impronta visiva di una foto: in grigi ridotta a 16x16 (l'aspetto generale) e a 128x128
    (abbastanza fine da vedere le scritte). None se la foto non si apre."""
    try:
        from PIL import Image
        with Image.open(path) as picture:
            gray = picture.convert("L")
            return (list(gray.resize((16, 16)).getdata()),
                    list(gray.resize((128, 128), Image.LANCZOS).getdata()))
    except Exception:
        return None


def same_print(first: tuple[list[int], list[int]] | None, second: tuple[list[int], list[int]] | None) -> bool:
    """Due impronte sono della stessa foto (anche ricompressa o in un'altra misura)?
    Non basta l'aspetto generale: molti locali usano ogni giorno lo stesso modello grafico e
    cambiano solo le righe dei piatti (es. La Stella Blu: a 16x16 il menu del 3, del 4 e del 5/11
    sembravano la stessa foto, e il 5/11 i menu dei giorni prima sono stati tolti per errore).
    Quindi a 128x128 i punti davvero diversi devono essere quasi zero: la stessa foto ricompressa
    ne ha 0, due menu con lo stesso modello e piatti diversi circa lo 0,3-0,4%."""
    if not first or not second:
        return False
    (small_a, fine_a), (small_b, fine_b) = first, second
    if sum(abs(x - y) for x, y in zip(small_a, small_b)) / len(small_a) >= 6:
        return False
    changed = sum(1 for x, y in zip(fine_a, fine_b) if abs(x - y) > 40)
    return changed / len(fine_a) < 0.001


def same_picture(first: Path, second: Path) -> bool:
    """Stessa foto? Identica byte per byte, oppure uguale a occhio (Facebook può dare la stessa
    foto ricompressa o in un'altra misura): vedi same_print."""
    try:
        if file_hash(first) == file_hash(second):
            return True
        return same_print(picture_print(first), picture_print(second))
    except Exception:
        return False


def drop_copies(shop: dict[str, Any], folder: Path, keep: Path) -> None:
    """La stessa foto salvata in ingresso con un'altra data (es. letta come "16 ottobre" prima che
    la data sbagliata venisse corretta in 15): la copia con la data sbagliata va in dati/scartati,
    altrimenti il giorno dopo verrebbe presa per il menu di quel giorno."""
    # impronta visiva (vedi same_print): due catture della stessa storia non sono sempre
    # identiche byte per byte, ma due menu con lo stesso modello grafico NON sono la stessa foto
    try:
        mark, seen = file_hash(keep), picture_print(keep)
    except OSError:
        return
    kept_day = image_date(keep)
    for other in folder.glob(f"*_online{keep.suffix}"):
        if other == keep or not other.is_file() or not 0 < (image_date(other) - kept_day).days <= 3:
            continue  # solo le copie con una data successiva (al massimo 3 giorni), quelle pericolose
        same = file_hash(other) == mark
        if not same and seen:
            same = same_print(seen, picture_print(other))
        if same:
            DISCARDED.mkdir(parents=True, exist_ok=True)
            move_file(other, DISCARDED / f"{shop['id']}_copia_{other.name}")
            print(f"  {shop['nome']} - tolto {other.name}: è la stessa foto di {keep.name} (ora in dati/scartati)")


def discard_wrong_menu(shop: dict[str, Any], folder: Path, image: Path) -> None:
    """Il post appena letto NON è un menu. Se la stessa foto era stata salvata in ingresso come
    menu (es. con un controllo meno severo, o prima di una correzione), era un errore: la sposto
    in dati/scartati, così né la pagina né il Monitor la mostrano più come menu di quel giorno.
    Poi elimino la foto appena scaricata."""
    try:
        for saved in folder.glob("*_online.*"):
            if saved.suffix.lower() in IMAGE_EXTENSIONS and same_picture(saved, image):
                DISCARDED.mkdir(parents=True, exist_ok=True)
                move_file(saved, DISCARDED / f"{shop['id']}_{saved.name}")
                print(f"  {shop['nome']} - tolto {saved.name}: era questa foto, che non è un menu (ora in dati/scartati)")
    finally:
        remove_file(image)


POSTS_SEEN = DATA / "post-visti.json"  # quando è comparso ogni post in cima alla pagina (per locale)


def post_first_seen_day(shop: dict[str, Any], source: dict[str, Any], text: str, image: Path | None) -> date | None:
    """Giorno di pubblicazione ricavato da quando il post è COMPARSO in cima alla pagina, senza
    leggere la data su Facebook (che non sempre si legge). Il programma ricorda in
    dati/post-visti.json il post in cima a ogni giro: se un post nuovo prende il posto di un altro
    visto LO STESSO GIORNO (es. A Braciami: alle 9:00 il post di ieri, alle 9:30 uno nuovo), è stato
    pubblicato quel giorno. Se il post di prima era stato visto un giorno precedente (es. primo giro
    del mattino) non si può sapere: None. Solo per il primo post della pagina (posinset 1)."""
    selector = source.get("selettore", "") or ""
    if "posinset" in selector and "posinset='1'" not in selector:
        return None
    words = re.sub(r"[^a-z0-9]+", "", (text or "").lower())[:120]  # inizio del testo (stabile tra un giro e l'altro)
    if len(words) >= 20:
        sign = hashlib.sha1(words.encode("utf-8")).hexdigest()[:16]
    elif image is not None and image.is_file():
        sign = "foto-" + file_hash(image)[:16]
    else:
        return None
    seen = read_json(POSTS_SEEN, {})
    entry = seen.setdefault(shop["id"], {})
    posts = entry.setdefault("post", {})
    now = datetime.now()
    last = entry.get("ultimo") or {}
    if sign not in posts:
        before = last.get("visto") if last.get("firma") and last.get("firma") != sign else ""
        posts[sign] = {"visto": now.isoformat(timespec="seconds"), "dopo": before}
        while len(posts) > 30:  # si tengono solo gli ultimi post
            posts.pop(next(iter(posts)))
    entry["ultimo"] = {"firma": sign, "visto": now.isoformat(timespec="seconds")}
    save_json(POSTS_SEEN, seen)
    info = posts[sign]
    try:
        first, before = datetime.fromisoformat(info["visto"]).date(), info.get("dopo") or ""
        if before and datetime.fromisoformat(before).date() == first:
            return first
    except (TypeError, ValueError):
        pass
    return None


MENU_IN_PHOTO: dict[str, bool] = {}  # abitudine "menu scritto nella foto" per locale (calcolata una volta per giro)


def writes_menu_in_photo(shop: dict[str, Any], source: dict[str, Any] | None = None) -> bool:
    """Il locale pubblica SEMPRE il menu come foto con il menu scritto dentro (es. Impasta e La
    Stella Blu: cartello grafico "Menù del giorno" con i piatti)? Lo impara da solo guardando gli
    ultimi menu salvati in ingresso (esclusi quelli di oggi): se almeno 5 e almeno l'80% hanno,
    letti con l'OCR, un menu scritto nella foto, il locale "scrive il menu nella foto".
    Per questi locali una foto di un piatto (teglia di pasta, misto mare...) non è mai il menu,
    anche se il testo del post parla di "primi, secondi e contorni" o elenca cibi: è pubblicità.
    Vale per tutti i locali, nessuna impostazione da scrivere in locali.json; i locali che
    scrivono il menu nel testo del post ("menu_nel_testo") o a mano (OCR illeggibile, es. Fantasia)
    non superano la soglia e non sono toccati dalla regola."""
    if shop["id"] in MENU_IN_PHOTO:
        return MENU_IN_PHOTO[shop["id"]]
    source = source or next((item for item in shop.get("fonti", []) if item.get("tipo") == "browser"), {})
    answer = False
    if not source.get("menu_nel_testo"):
        folder = INPUT / shop["id"]
        today = date.today()
        saved = sorted((item for item in folder.glob("*_online.*")
                        if item.suffix.lower() in IMAGE_EXTENSIONS and image_date(item) < today),
                       key=lambda item: item.name, reverse=True)[:8]
        if len(saved) >= 5:
            written = 0
            for item in saved:
                try:
                    written += bool(text_is_menu(ocr_image(item), source))
                except Exception:
                    pass
            answer = written >= 0.8 * len(saved)
            if answer:
                print(f"  {shop['nome']} - scrive sempre il menu nella foto ({written} degli ultimi {len(saved)} menu)")
    MENU_IN_PHOTO[shop["id"]] = answer
    return answer


def photo_lacks_written_menu(shop: dict[str, Any], source: dict[str, Any] | None, photo_text: str) -> bool:
    """True se il locale scrive sempre il menu nella foto (writes_menu_in_photo) ma in QUESTA foto
    non c'è un menu scritto (es. solo il logo "La Stella Blu PESCHERIA" su una foto di gamberi)."""
    if text_is_menu(photo_text or "", source or {}):
        return False
    # foto piena di scritte (15 o più parole) letta male dall'OCR: probabilmente è comunque il
    # menu, non si scarta (le pubblicità hanno al massimo il logo o una frase)
    if len(re.findall(r"[A-Za-zÀ-ÿ]{3,}", photo_text or "")) >= 15:
        return False
    return writes_menu_in_photo(shop, source)


def browser_result(shop: dict[str, Any], source: dict[str, Any], folder: Path, browser: "BrowserCollector",
                   checked: str) -> Result:
    """Un post Facebook/Instagram (fonte "browser"): menu, avviso o NotAMenu se non è un menu.
    La foto viene scaricata in C:\\Temp\\Menu\\catture e spostata in ingresso solo se viene usata, così
    un post che non è un menu non cancella mai il menu già salvato oggi."""
    if browser is None:
        raise RuntimeError("browser non disponibile")
    image = browser.capture(shop, source)
    # giorno di pubblicazione: quello letto su Facebook, altrimenti quello in cui il post è comparso
    try:
        appeared = post_first_seen_day(shop, source, browser.last_text, image)
    except Exception:
        appeared = None
    published = browser.last_posted or appeared
    excluded = [word for word in source.get("parole_escluse", []) if word and word.lower() in (browser.last_text or "").lower()]
    if excluded:
        # post del locale che non è il menu del giorno (es. Guagliò: "degustazione" della domenica)
        if image is not None:
            discard_wrong_menu(shop, folder, image)
        for wrong in folder.glob("*_testo.json"):  # lo stesso post salvato prima come menu scritto
            if excluded[0].lower() in str(read_json(wrong, {}).get("testo", "")).lower():
                DISCARDED.mkdir(parents=True, exist_ok=True)
                move_file(wrong, DISCARDED / f"{shop['id']}_{wrong.name}")
                print(f"  {shop['nome']} - tolto {wrong.name} (non era il menu): ora in dati/scartati")
        raise NotAMenu(f"post escluso (contiene \"{excluded[0]}\")")
    if image is None:  # post solo testo
        return text_post_result(shop, source, folder, browser.last_text, checked, published)
    if source.get("menu_nel_testo") and (browser.last_text or "").strip():
        # il locale scrive il menu nel testo del post e le foto sono solo piatti (es. Da Giuseppe,
        # "PRANZO DI OGGI DA GIUSEPPE!" + elenco): vale il testo, la foto resta in C:\Temp\Menu\catture.
        # 28/11/2026: prima però si legge la foto, che può essere un avviso di chiusura o riapertura
        # (Via Roma: testo "riapertura rimandata a martedì", foto "CI VEDIAMO MARTEDÌ 1/12/2026")
        photo_text = ocr_image(image)
        closed = closure_today(f"{browser.last_text}\n{photo_text}")
        if closed and closure_today(photo_text):
            print(f"  {shop['nome']} - avviso di chiusura (foto) dal {closed[0]:%d/%m} al {closed[1]:%d/%m}")
            image, _ = keep_first_seen(folder, image)
            return Result(save_closure(folder, closed, image), date.today(), source.get("nome", "browser"), checked)
        return text_post_result(shop, source, folder, browser.last_text, checked, published)
    photo_text = ocr_image(image)  # testo scritto nella foto (es. avviso di chiusura)
    seen = " ".join(f"{browser.last_text} {photo_text or browser.last_alt}".split())
    if seen:
        print(f"  {shop['nome']} - testo letto: {seen[:160]}")  # utile nel registro
    owner = other_shop_named(f"{browser.last_text}\n{photo_text}", shop)
    if owner:
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu(f"è il menu di {owner}")
    learn_rest_days(shop, f"{browser.last_text}\n{photo_text}")
    closed = closure_period(f"{browser.last_text}\n{browser.last_alt}\n{photo_text}")
    if closed:
        print(f"  {shop['nome']} - avviso di chiusura dal {closed[0]:%d/%m} al {closed[1]:%d/%m}")
    if closed and closed[0] <= date.today() <= closed[1]:
        # avviso di chiusura valido oggi: lo pubblico come "menu del giorno"
        image, _ = keep_first_seen(folder, image)
        if image.suffix.lower() in IMAGE_EXTENSIONS and closure_today(photo_text):
            return Result(save_closure(folder, closed, image), date.today(), source.get("nome", "browser"), checked)
        return Result(save_closure(folder, closed, None, browser.last_text), date.today(),
                      source.get("nome", "browser"), checked)
    # post vecchio (2 o più giorni fa) rimasto in cima alla pagina, es. una pubblicità dell'8/10
    # letta il 17/10: non è mai il menu di oggi. Se la stessa foto era già stata salvata come
    # menu, viene tolta (discard_wrong_menu)
    old = browser.last_posted
    if old and (date.today() - old).days >= 2 and not fixed_menu_valid(shop, old):  # menu fisso: vale tutta la settimana
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu(f"post vecchio, pubblicato il {old:%d/%m}")
    # controllo approfondito (clic sul locale nel Monitor), secondo passaggio: si parte dall'idea
    # che il programma abbia sbagliato a scartare. Una storia/post DI OGGI con delle scritte viene
    # accettata anche se i controlli normali dicono "non sembra un menu"
    fresh = browser.last_posted == date.today()  # storia o post pubblicato oggi (età letta sulla pagina)
    if source.get("_tollerante") and fresh and photo_has_writing(photo_text, browser.last_alt):
        print(f"  {shop['nome']} - CONTROLLO APPROFONDITO: accetto questa {'storia' if source.get('apri_storia') else 'pubblicazione'} "
              f"di oggi come menu (i controlli normali l'avevano scartata)")
        return Result(place_capture(folder, image), date.today(), source.get("nome", "browser"), checked)
    if photo_lacks_written_menu(shop, source, photo_text):
        # il locale scrive sempre il menu nella foto: una foto senza menu scritto è pubblicità
        # (es. Impasta 19/11: teglia di fusilli + "ogni giorno prepariamo primi, secondi e contorni")
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu("il locale scrive sempre il menu nella foto, in questa foto non c'è")
    # l'ultimo post è davvero un menu? (non una pubblicità, una foto di un piatto, ecc.)
    words = source.get("parole_menu", MENU_WORDS)
    seen_all = f"{browser.last_text} {photo_text}"
    excluded = [word for word in source.get("parole_escluse", []) if word and word.lower() in seen_all.lower()]
    if excluded:
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu(f"post escluso (contiene \"{excluded[0]}\")")
    if words and not any(word in seen_all.lower() for word in words) and not looks_like_dishes(seen_all) \
            and not MENU_PHRASES.search(seen_all):
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu("il post non sembra un menu")
    if not photo_has_writing(photo_text, browser.last_alt) and not text_lists_menu(browser.last_text, source):
        # foto SENZA scritte (es. una teglia di pasta): il menu allora deve essere scritto nel
        # post, con le portate (primi, secondi...) o la data. Una frase come "il menù del giorno
        # te lo portiamo a casa" (pubblicità "Pranzo Pass" di Impasta) non basta.
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu("foto senza scritte e post senza un menu scritto")
    readable = len(re.findall(r"[A-Za-zÀ-ÿ]{3,}", photo_text or "")) >= 6
    if not text_is_menu(f"{browser.last_text}\n{photo_text}", source) and (
            readable or (not photo_has_writing(photo_text, browser.last_alt)
                         and not text_is_menu(browser.last_text, source))):
        # né il testo del post né le scritte della foto dicono "menu del giorno", sezioni
        # (primi, secondi...) o una data: es. la foto pubblicitaria del "Pranzo Pass" con
        # "menù" nel testo del post. Se la foto è scritta a mano e non si legge (es. Fantasia)
        # vale la regola di prima: foto con scritte e "menu" nel testo del post.
        discard_wrong_menu(shop, folder, image)
        raise NotAMenu("né il post né la foto sembrano un menu")
    text_day = plausible_menu_date(browser.last_text) or plausible_menu_date(photo_text)
    text_day = fix_stale_written_date(shop, text_day, published)  # data vecchia in un post nuovo
    if text_day:
        # data scritta nel post (es. "menù del giorno 4 Ottobre"): rinomino il file con quella data
        dated = folder / f"{text_day.isoformat()}_online{image.suffix}"
        if dated != image:
            move_file(image, dated)
        drop_copies(shop, folder, dated)
        return Result(dated, text_day, source.get("nome", "browser"), checked)
    posted = browser.last_posted
    if posted and posted < date.today():
        # post pubblicato in un giorno precedente (es. ieri sera, letto dopo mezzanotte):
        # vale per quel giorno, non per oggi
        print(f"  {shop['nome']} - post pubblicato il {posted:%d/%m}: non è il menu di oggi")
        # i post sono dal più recente: se l'ultimo menu è di un giorno precedente, una foto
        # salvata come "menu di oggi" in un giro precedente era sbagliata (es. foto pubblicitaria
        # letta dopo mezzanotte): la tolgo da ingresso (resta in dati/scartati, non si perde)
        for stale in folder.glob(f"{date.today().isoformat()}_online.*"):
            DISCARDED.mkdir(parents=True, exist_ok=True)
            move_file(stale, DISCARDED / f"{shop['id']}_{stale.name}")
            print(f"  {shop['nome']} - tolto {stale.name} (non era il menu di oggi): ora in dati/scartati")
        dated = folder / f"{posted.isoformat()}_online{image.suffix}"
        move_file(image, dated)
        return Result(dated, posted, source.get("nome", "browser"), checked)
    if source.get("data") == "novita":
        image, new_day = keep_first_seen(folder, image)
        return Result(place_capture(folder, image), new_day, source.get("nome", "browser"), checked)
    return Result(place_capture(folder, image), date.today(), source.get("nome", "browser"), checked)


FACEBOOK_LOGIN: dict[str, Any] = {}  # profilo Chrome collegato a Facebook (impostato da run)


def with_facebook_login(source: dict[str, Any]) -> dict[str, Any]:
    """Le pagine Facebook vanno lette con il profilo Chrome collegato a Facebook (quello delle
    storie, es. Le delizie di Michela). Senza accesso Facebook mostra una selezione di post vecchi
    e spesso NON il menu appena pubblicato: per questo ogni fonte facebook.com senza un suo
    "profilo" usa quello collegato. Per tornare al profilo scollegato: "profilo": "profilo"."""
    if FACEBOOK_LOGIN and "facebook.com" in source.get("url", "") and not source.get("profilo"):
        return {**FACEBOOK_LOGIN, **source}
    return source


def find_facebook_login(shops: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any]:
    """Profilo collegato a Facebook: impostazioni > "profilo_facebook" oppure quello della prima
    fonte facebook.com che ne indica uno (oggi la storia di Le delizie di Michela)."""
    if settings.get("profilo_facebook"):
        return {"profilo": settings["profilo_facebook"], "canale": settings.get("canale_facebook", "chrome"),
                "fuori_schermo": True}
    for shop in shops:
        for source in shop.get("fonti", []):
            if "facebook.com" in source.get("url", "") and source.get("profilo"):
                return {key: source[key] for key in ("profilo", "canale", "fuori_schermo") if key in source}
    return {}


def keep_first_seen(folder: Path, captured: Path) -> tuple[Path, date]:
    """Se l'immagine catturata è identica a una già presente, non è un menu nuovo:
    elimina la copia appena scaricata e mantiene la data della prima volta in cui è comparsa."""
    digest = file_hash(captured)
    earlier = [item for item in folder.glob("*") if item.is_file() and item != captured
               and item.suffix.lower() in IMAGE_EXTENSIONS and file_hash(item) == digest]
    if earlier:
        first = min(earlier, key=lambda item: (image_date(item), item.stat().st_mtime))
        remove_file(captured)
        return first, image_date(first)
    return captured, date.today()


PUBLISHED_AT = DATA / "pubblicazione.json"  # ora dell'ultimo aggiornamento mostrata nel titolo
REPORTED = DATA / "segnalati.json"  # impronte delle foto/testi segnalati come sbagliati, per locale
SUSPECT: set[str] = set()  # locali segnalati in questo giro (clic sul nome nel Monitor)


def reported_hashes(shop: dict[str, Any]) -> set[str]:
    return set(read_json(REPORTED, {}).get(shop["id"], []))


def is_reported(shop: dict[str, Any], path: Path | None) -> bool:
    """La foto (o il testo) è identica a una segnalata come sbagliata per questo locale?"""
    return bool(path and path.is_file() and file_hash(path) in reported_hashes(shop))


def report_wrong(shop: dict[str, Any], folder: Path) -> None:
    """Segnalazione dal Monitor (clic sul nome del locale): il menu di oggi è probabilmente sbagliato.
    Le foto/testi di oggi del locale vanno in dati/scartati e la loro impronta viene ricordata in
    dati/segnalati.json: quella stessa foto non verrà più accettata per quel locale."""
    today = date.today().isoformat()
    marks = read_json(REPORTED, {})
    known = set(marks.get(shop["id"], []))
    shown = [item for item in CURRENT.glob(f"{shop['id']}.*") if item.is_file()]
    shown_hashes = {file_hash(item) for item in shown}
    files = [item for item in folder.glob("*") if item.is_file() and not item.stem.endswith("_riposo")]
    # si toglie la foto che la pagina mostra davvero (può essere anche di un altro giorno, es. un
    # evento di domani); solo se non si trova si tolgono le foto/testi di oggi
    candidates = [item for item in files if file_hash(item) in shown_hashes] or \
        [item for item in files if item.name.startswith(today)]
    candidates += shown
    for item in candidates:
        known.add(file_hash(item))
        if item.parent == folder:
            DISCARDED.mkdir(parents=True, exist_ok=True)
            move_file(item, DISCARDED / f"{shop['id']}_segnalato_{item.name}")
            print(f"  {shop['nome']} - SEGNALATO: tolto {item.name} (ora in dati/scartati), non verrà più usato")
    marks[shop["id"]] = sorted(known)
    save_json(REPORTED, marks)
    if not candidates:
        print(f"  {shop['nome']} - SEGNALATO: nessun menu di oggi da togliere, controllo approfondito")


def acquire(shop: dict[str, Any], browser: BrowserCollector | None, online: bool,
            skip_if_today: str | None = None) -> Result:
    """Cerca il menu del locale provando le fonti nell'ordine.

    skip_if_today: se non è None e in ingresso c'è già un menu di oggi, non va online
    (modalità automatica: evita accessi inutili a Facebook/Instagram); il valore è
    il nome della fonte da mostrare."""
    checked = datetime.now().astimezone().isoformat(timespec="seconds")
    errors: list[str] = []
    folder = INPUT / shop["id"]
    folder.mkdir(parents=True, exist_ok=True)
    for leftover in folder.glob("*_avviso_controllo.*"):
        # foto di servizio rimasta in ingresso da un giro interrotto (versioni vecchie): via
        DISCARDED.mkdir(parents=True, exist_ok=True)
        move_file(leftover, DISCARDED / f"{shop['id']}_{leftover.name}")
        print(f"  {shop['nome']} - tolto {leftover.name} (foto di servizio, non è un menu)")
    if shop["id"] in SUSPECT:
        report_wrong(shop, folder)
        skip_if_today = None  # controllo approfondito: si ricontrolla tutto online
    if date.today().weekday() in rest_days(shop):
        return rest_day_result(shop, folder, checked)
    clear_old_rest_signs(folder)
    if online and skip_if_today is not None:
        latest = newest_image(folder)
        if latest and latest.stem.endswith("_storia") and not image_is_sharp(latest.read_bytes()):
            remove_file(latest)  # anteprima sfocata di una storia: va ricatturata
            latest = newest_image(folder)
        # un menu solo testo viene comunque riletto: il post può essere stato completato o corretto
        if latest and image_date(latest) == date.today() and latest.suffix.lower() in IMAGE_EXTENSIONS \
                and latest.stem.endswith("_online") and photo_lacks_written_menu(shop, None, ocr_image(latest)):
            # menu di oggi preso in un giro precedente (o da una versione precedente del programma)
            # ma senza menu scritto, per un locale che lo scrive sempre nella foto: era una pubblicità.
            # Via in dati/scartati e si ricontrolla online (il vero menu può essere uscito dopo)
            DISCARDED.mkdir(parents=True, exist_ok=True)
            move_file(latest, DISCARDED / f"{shop['id']}_{latest.name}")
            print(f"  {shop['nome']} - tolto {latest.name}: nella foto non c'è il menu scritto (ora in dati/scartati)")
            latest = newest_image(folder)
        if latest and image_date(latest) == date.today() and not latest.stem.endswith("_testo") \
                and not is_reported(shop, latest):
            return Result(latest, date.today(), skip_if_today, checked)
    if online:
        notice = check_notice(shop, browser, checked)
        if notice:
            return notice
    result = acquire_sources(shop, browser, online, folder, checked)
    skipped: set[str] = set()
    while result.image and is_reported(shop, result.image) and len(skipped) < 6:
        # è la stessa foto/testo segnalata come sbagliata: non si usa, si riprova senza quella fonte
        print(f"  {shop['nome']} - {result.image.name} era stato segnalato come sbagliato: non lo uso")
        if result.image.parent == folder:
            DISCARDED.mkdir(parents=True, exist_ok=True)
            move_file(result.image, DISCARDED / f"{shop['id']}_segnalato_{result.image.name}")
        skipped.add(result.source)
        result = acquire_sources(shop, browser, online, folder, checked, skipped)
    # anche una foto messa a mano in ingresso o scaricata può essere un avviso di chiusura
    image = result.image
    if image and image.suffix.lower() in IMAGE_EXTENSIONS and "_chiusura_fino_" not in image.name:
        closed = closure_today(ocr_image(image))
        if closed:
            print(f"  {shop['nome']} - avviso di chiusura (foto) dal {closed[0]:%d/%m} al {closed[1]:%d/%m}")
            return Result(save_closure(folder, closed, image), date.today(), result.source, checked)
    return apply_fixed_menu(shop, photo_as_text(shop, result, folder))


def photo_as_text(shop: dict[str, Any], result: Result, folder: Path) -> Result:
    """"foto_come_testo": true in locali.json (es. Sfizi, che pubblica il menu come una schermata
    di testo con "Buongiorno e buon appetito... Ecco il menù del giorno" in testa e "Attenzione!!
    allergeni" in fondo): la foto viene letta (OCR), tagliata con le regole "testo" del locale e
    salvata come AAAA-MM-GG_testo.json. Sito, PDF, video e post mostrano così SOLO i piatti, riga
    per riga, come per i menu scritti nel post. Se la lettura dà meno di 2 righe resta la foto."""
    image = result.image
    if not (shop.get("foto_come_testo") and image and image.suffix.lower() in IMAGE_EXTENSIONS
            and result.menu_day and not any(mark in image.stem for mark in ("_chiusura", "_riposo"))):
        return result
    text = clean_menu_text(ocr_lines(image), shop, read_json(CONFIG, {}).get("impostazioni", {}))
    lines = [re.sub(r"^[\s\-–—•*_·]+", "", line).strip() for line in text.splitlines()]
    lines = join_dish_lines([line for line in lines if line])  # "...straccetti di" + "brasciola"
    if len(lines) < 2:
        return result
    path = folder / f"{result.menu_day.isoformat()}_testo.json"
    save_json(path, {"data": result.menu_day.isoformat(), "testo": "\n".join(lines), "da_foto": image.name,
                     "sezioni": [{"titolo": "Menu del giorno", "piatti": [
                         {"nome": line, "prezzo": "", "descrizione": ""} for line in lines]}]})
    return Result(path, result.menu_day, result.source, result.checked_at, result.error)


def acquire_sources(shop: dict[str, Any], browser: BrowserCollector | None, online: bool,
                    folder: Path, checked: str, skipped: set[str] | None = None) -> Result:
    """Prova le fonti del locale nell'ordine indicato in locali.json (saltando quelle in skipped,
    che hanno appena dato una foto segnalata come sbagliata)."""
    errors: list[str] = []
    for source in shop.get("fonti", [{"tipo": "cartella"}]):
        if not source.get("attiva", True):
            continue
        source = with_facebook_login(source)
        kind = source.get("tipo", "cartella")
        if skipped and kind != "cartella" and source.get("nome", kind) in skipped:
            continue
        if shop["id"] in SUSPECT and kind == "browser":
            # controllo approfondito: si guardano più post e più parti della storia del solito
            source = {**source, "post_da_controllare": max(10, int(source.get("post_da_controllare", 5))),
                      "parti_storia": max(6, int(source.get("parti_storia", 3)))}
        try:
            if kind == "cartella":
                image = newest_image(folder)
                # foto di oggi salvata da una versione precedente ma che è il menu di un ALTRO
                # locale (es. storia di Michela con il menu di Impastamò): via in dati/scartati
                while image and is_reported(shop, image):
                    DISCARDED.mkdir(parents=True, exist_ok=True)
                    move_file(image, DISCARDED / f"{shop['id']}_segnalato_{image.name}")
                    print(f"  {shop['nome']} - tolto {image.name}: era stato segnalato come sbagliato")
                    image = newest_image(folder)
                while image and image_date(image) == date.today() and image.suffix.lower() in IMAGE_EXTENSIONS:
                    owner = other_shop_named(ocr_image(image), shop)
                    if not owner:
                        break
                    DISCARDED.mkdir(parents=True, exist_ok=True)
                    move_file(image, DISCARDED / f"{shop['id']}_{image.name}")
                    print(f"  {shop['nome']} - tolto {image.name}: era il menu di {owner} (ora in dati/scartati)")
                    image = newest_image(folder)
                if image:
                    return Result(image, image_date(image), "cartella", checked, "; ".join(errors))
                raise RuntimeError("nessuna immagine")
            if not online:
                continue
            destination = folder / f"{date.today().isoformat()}_online.jpg"
            if kind == "immagine":
                image = download_image(source["url"], destination)
            elif kind == "pagina":
                image, page_day = download_menu_page(shop, source)
                return Result(image, page_day, source.get("nome", kind), checked)
            elif kind == "storia_facebook":
                if browser is None:
                    raise RuntimeError("browser non disponibile")
                image = browser.capture_fb_story(shop, source)
                if image is None:
                    raise RuntimeError("nessuna storia di oggi in questo momento")
                owner = other_shop_named(ocr_image(image), shop)
                if owner:
                    # la storia mostrava il menu di un altro locale (ricondiviso, o Facebook è passato
                    # da solo alla storia successiva): non è il menu di questo locale
                    DISCARDED.mkdir(parents=True, exist_ok=True)
                    move_file(image, DISCARDED / f"{shop['id']}_{image.name}")
                    print(f"  {shop['nome']} - la storia mostra il menu di {owner}: non la uso (ora in dati/scartati)")
                    raise RuntimeError(f"la storia mostra il menu di {owner}")
                image, new_day = keep_first_seen(folder, image)  # stessa foto di ieri = non è il menu di oggi
                return Result(image, new_day, source.get("nome", kind), checked)
            elif kind == "browser":
                if browser is None:
                    raise RuntimeError("browser non disponibile")
                # se il primo post non è un menu (pubblicità, foto, post in evidenza...) guarda i successivi
                # e anche se un post non si riesce a leggere (video, reel, post senza testo né foto,
                # post caricato in ritardo): un post illeggibile non deve fermare la ricerca
                tries = post_variants(source)
                what = "parte della storia" if source.get("apri_storia") and not source.get("selettore") else "post"
                # controllo approfondito: se nessun post/parte supera i controlli normali, secondo
                # passaggio "tollerante" (si presume che lo scarto sia un errore del programma)
                passes = [False, True] if shop["id"] in SUSPECT else [False]
                older: Result | None = None  # storia: ultima parte valida di un giorno precedente
                for lenient in passes:
                    if lenient:
                        print(f"  {shop['nome']} - CONTROLLO APPROFONDITO: nessun menu riconosciuto, "
                              f"ricontrollo presumendo che lo scarto sia un errore")
                    try:
                        for number, variant in enumerate(tries, 1):
                            variant = {**variant, "_tollerante": lenient}
                            try:
                                found = browser_result(shop, variant, folder, browser, checked)
                                if what == "parte della storia" and found.menu_day and found.menu_day < date.today() \
                                        and number < len(tries):
                                    # le storie vanno dalla più VECCHIA alla più nuova (al contrario dei
                                    # post): una parte di ieri non vuol dire che oggi non ci sia il menu,
                                    # si guardano le parti dopo; se nessuna è di oggi vale questa
                                    older = found
                                    print(f"  {shop['nome']} - {what} {number}: è del {found.menu_day:%d/%m}, guardo le parti dopo")
                                    continue
                                try:  # menu su più immagini ("1/5", "2/5"...): si uniscono
                                    return add_menu_parts(shop, variant, browser, found)
                                except Exception as exc:
                                    print(f"  {shop['nome']} - parti successive del menu non lette: {exc}")
                                    return found
                            except NotAMenu as exc:
                                print(f"  {shop['nome']} - {what} {number}: scartato ({exc})")
                                if number == len(tries):
                                    if older:
                                        return older
                                    raise
                            except Exception as exc:
                                stop = number >= 2 and ("nessun elemento" in str(exc) or "nessun'altra parte" in str(exc))
                                print(f"  {shop['nome']} - {what} {number} non leggibile ({str(exc).splitlines()[0][:90]})")
                                if number == len(tries) or stop:
                                    if older:  # finita la storia: vale l'ultima parte di un giorno precedente
                                        return older
                                    raise  # finiti i post (o la pagina non ne carica altri)
                    except Exception:
                        if lenient or len(passes) == 1:
                            raise
            else:
                raise RuntimeError(f"tipo fonte sconosciuto: {kind}")
            return Result(image, date.today(), source.get("nome", kind), checked)
        except Exception as exc:
            errors.append(f"{kind}: {exc}")
            if kind != "cartella":
                # perché la fonte online non ha dato il menu: va nel registro (prima restava nascosto)
                print(f"  {shop['nome']} - {source.get('nome', kind)}: non usata ({str(exc).splitlines()[0][:120]})")
    old = newest_image(folder)
    return Result(old, image_date(old) if old else None, "ultimo disponibile" if old else "nessuna", checked, "; ".join(errors))


def status_label(menu_day: date | None, error: str) -> tuple[str, str]:
    if menu_day == date.today():
        return ("Oggi", "fresh")
    if menu_day:
        return ("Non di oggi", "stale")
    return (("Errore" if error else "Non disponibile"), "missing")


def write_manifest() -> str:
    """Scrive manifest.webmanifest con le icone "versionate" e restituisce la versione.

    La versione (?v=...) dipende dal contenuto dell'icona: quando il logo cambia
    l'indirizzo cambia e iPhone/Android non possono usare l'icona vecchia in cache."""
    icon = ICONS / "icona-512.png"
    iv = file_hash(icon)[:10] if icon.exists() else "0"
    manifest = {
        "name": "Menu", "short_name": "Menu", "description": "Menu del giorno delle rosticcerie",
        "start_url": "./", "scope": "./", "display": "standalone",
        "background_color": "#121915", "theme_color": "#121915", "lang": "it",
        # serve a Chrome/Android per dire alla pagina se Menu è già installato (getInstalledRelatedApps)
        "related_applications": [{"platform": "webapp", "url": WEB_URL + "manifest.webmanifest"}],
        "icons": [
            {"src": f"icone/icona-192.png?v={iv}", "sizes": "192x192", "type": "image/png"},
            {"src": f"icone/icona-512.png?v={iv}", "sizes": "512x512", "type": "image/png"},
            {"src": f"icone/icona-512.png?v={iv}", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    (ROOT / "manifest.webmanifest").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # versione amministratore: aggiunta alla Home da una pagina aperta con ?v=57, l'app si apre con ?v=57
    admin = {**manifest, "start_url": "./admin.html", "id": "./admin.html",
             "related_applications": [{"platform": "webapp", "url": WEB_URL + "manifest-admin.webmanifest"}]}
    (ROOT / "manifest-admin.webmanifest").write_text(json.dumps(admin, ensure_ascii=False, indent=2), encoding="utf-8")
    return iv


def sort_key_name(name: str) -> str:
    """Chiave per l'ordine alfabetico italiano: senza accenti e senza maiuscole."""
    return "".join(ch for ch in unicodedata.normalize("NFD", name) if not unicodedata.combining(ch)).casefold()


def display_order(shops: list[dict[str, Any]], results: list[dict[str, Any]]) -> list[int]:
    """Ordine delle schede: prima le rosticcerie "Oggi" (fascia verde: menu, avviso di chiusura o
    riposo pubblicato oggi), poi le altre; in ciascun gruppo in ordine alfabetico. La pagina rifà
    lo stesso ordinamento quando cambia il giorno."""
    today = date.today().isoformat()
    def key(i: int) -> tuple[bool, str]:
        published = results[i].get("menu_date") == today
        return (not published, sort_key_name(shops[i].get("nome", "")))
    return sorted(range(len(shops)), key=key)


# Modello della pagina (Menu.html, index.html, admin.html). Le parti @@NOME@@ vengono riempite da
# generate_html: @@PAYLOAD@@ = dati dei locali e dei menu, @@IV@@ = versione delle icone,
# @@TV@@ = versione del logo del titolo, @@SONG@@ = musica, @@TITLE@@ = data di oggi.
# Design ottobre 2026 (copia del precedente in backup/2026-10-10-2314/Menu.py).
PAGE_TEMPLATE = r'''<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#e9ece6" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#121915" media="(prefers-color-scheme: dark)">
<meta name="color-scheme" content="light dark"><title>Menu</title>
<meta property="og:title" content="Menu"><meta property="og:description" content="Menu del giorno delle rosticcerie">
<meta property="og:type" content="website"><meta property="og:url" content="@@WEB_URL@@">
<meta property="og:image" content="@@WEB_URL@@icone/icona-512.png?v=@@IV@@"><meta property="og:image:width" content="512"><meta property="og:image:height" content="512">
<script>/* ?v=57 = amministratore: si passa a admin.html (stessa pagina), il cui indirizzo resta anche
   nell'app aggiunta alla Home; lì il manifest "amministratore" fa riaprire l'app sempre su admin.html */
/* link delle foto su Facebook: ...#pdf-<id> apre subito il PDF del menu di quel locale */
if(/^#pdf-[a-z0-9-]+$/.test(location.hash))location.replace('pdf/'+location.hash.slice(5)+'.pdf?t='+Date.now());
(function(){const adm=location.pathname.endsWith('/admin.html');
if(!adm&&new URLSearchParams(location.search).get('v')==='57'){location.replace('admin.html'+location.hash);return}
document.write('<link rel="manifest" href="'+(adm?'manifest-admin':'manifest')+'.webmanifest?v=@@IV@@">')})()</script><link rel="icon" type="image/png" href="icone/favicon.png?v=@@IV@@">
<link rel="apple-touch-icon" sizes="180x180" href="icone/icona-180.png?v=@@IV@@"><meta name="apple-mobile-web-app-title" content="Menu">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
/* Design 2026-10: testata fissa con data e Comuni a pillole; elenco diviso in "Menu di oggi" e
   "Non ancora aggiornati"; scheda del menu a tutto schermo con barra azioni in basso.
   Tema chiaro = carta da banco, tema scuro = lavagna da rosticceria: segue l'impostazione del telefono.
   Tutti i colori sono qui sotto (variabili --...): per cambiarli basta toccare questi due elenchi. */
:root{--bg:#e9ece6;--surface:#fff;--surface2:#f4f6f1;--ink:#18221d;--muted:#5d6b63;--line:#d5dbd3;
  --accent:#b8700a;--ok:#1d7f46;--ok-soft:#dff1e5;--warn:#b4501a;--warn-soft:#fbe7da;
  --sheet:#101613;--sheet-ink:#eef1ea;--sheet-muted:#a9b5ad;--shadow:0 1px 2px #18221d14,0 6px 18px #18221d12;
  --f-display:"Bricolage Grotesque",ui-rounded,system-ui,sans-serif;
  --f-body:"Atkinson Hyperlegible",system-ui,-apple-system,"Segoe UI",sans-serif;--r:14px;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#121915;--surface:#1b2520;--surface2:#16201b;--ink:#eef1ea;--muted:#9aa89f;--line:#2a3630;
  --accent:#f2b134;--ok:#6fd394;--ok-soft:#1c3a28;--warn:#f39a62;--warn-soft:#3b2619;
  --sheet:#0b100d;--shadow:0 1px 0 #ffffff08 inset,0 8px 24px #0006;color-scheme:dark}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;background:var(--bg);color:var(--ink);font-family:var(--f-body);font-size:16px;line-height:1.4;-webkit-tap-highlight-color:transparent}
button{font:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
[hidden]{display:none!important}

/* ---------- testata ---------- */
.top{position:sticky;top:0;z-index:10;padding-top:env(safe-area-inset-top,0px);background:color-mix(in srgb,var(--bg) 90%,transparent);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.top-in{max-width:1180px;margin:auto;padding:12px 16px 0;display:grid;grid-template-columns:auto 1fr auto auto auto;gap:12px;align-items:center}
@media (max-width:420px){.top-in{gap:6px;padding-left:10px;padding-right:10px}.homebtn{padding:0 7px!important;font-size:13px!important;height:34px!important}.fbbtn{padding:0 9px!important;font-size:13px!important;height:34px!important}#reload{width:32px;height:40px}.brand{margin-left:6px}}
/* logo di Menu: riquadro bianco con la stessa misura e gli stessi angoli dei loghi dei locali (56 px),
   con 6 px di margine bianco intorno al logo intero, allineato a loro
   (10 px = il margine interno delle schede) */
.brand{box-sizing:border-box;width:56px;height:56px;border-radius:11px;background:#fff;padding:6px;margin-left:10px;overflow:hidden;box-shadow:var(--shadow)}
.brand img{width:100%;height:100%;object-fit:contain;display:block}
.day{min-width:0;cursor:pointer}
h1{margin:0;font-family:var(--f-display);font-weight:800;font-size:clamp(22px,5.4vw,30px);line-height:1.05;letter-spacing:-.01em}
h1 .wd{font-weight:600;color:var(--muted)}
.day p{margin:3px 0 0;font-size:14px;color:var(--muted);font-variant-numeric:tabular-nums}
.day p b{color:var(--ok)}
.iconbtn{width:44px;height:44px;border-radius:12px;display:grid;place-items:center;color:var(--muted)}
.iconbtn:hover{background:var(--surface2);color:var(--ink)}
.iconbtn svg{width:22px;height:22px}
/* "+ Home": apre la guida per mettere Menu sulla schermata Home (nascosto se la pagina è già aperta dalla Home) */
.homebtn{height:38px;padding:0 11px;border-radius:10px;background:var(--accent);color:var(--surface);font-weight:800;font-size:15px;white-space:nowrap}
.homebtn:hover{filter:brightness(1.08)}
@media (max-width:420px){.homebtn{padding:0 8px;font-size:14px;height:36px}}
/* "FB": apre la pagina Facebook "Menu rosticcerie" (sul telefono di solito nell'app Facebook) */
.fbbtn{display:inline-flex;align-items:center;justify-content:center;height:38px;padding:0 10px;border-radius:10px;background:#1877F2;color:#fff;font-weight:800;font-size:15px;text-decoration:none;white-space:nowrap;flex:none}
.fbbtn:hover{filter:brightness(1.08)}
@media (max-width:420px){.fbbtn{padding:0 8px;font-size:14px;height:36px}}
/* i bottoni dei Comuni vanno a capo se non entrano nella larghezza */
.towns{max-width:1180px;margin:auto;display:flex;flex-wrap:wrap;gap:8px;padding:12px 16px}
.towns::-webkit-scrollbar{display:none}
.chip{flex:none;display:flex;align-items:center;gap:8px;height:38px;padding:0 14px 0 12px;border-radius:999px;background:var(--surface);border:1px solid var(--line);font-weight:700;font-size:15px;white-space:nowrap}
.chip .frac{font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums}
.chip .frac.full{color:var(--ok)}
.chip[aria-pressed="true"]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.chip[aria-pressed="true"] .frac{color:inherit;opacity:.75}

/* ---------- elenco ---------- */
main{max-width:1180px;margin:auto;padding:4px 16px calc(48px + env(safe-area-inset-bottom,0px))}
.group{margin-top:16px}
.group h2{margin:0 0 10px;font-family:var(--f-display);font-weight:600;font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);display:flex;align-items:center;gap:8px}
.group h2 .dot{width:8px;height:8px;border-radius:50%;background:var(--ok)}
.group.late h2 .dot{background:var(--warn)}
.group.closed h2 .dot{background:#c62828}
.group.closed .card .note{color:#c62828;font-weight:800;font-size:15px}
.group.closed .card .logo{filter:grayscale(.6);opacity:.75}
.list{display:grid;gap:10px;grid-template-columns:repeat(auto-fill,minmax(min(100%,340px),1fr))}
.card{display:grid;grid-template-columns:56px 1fr auto;gap:14px;align-items:center;width:100%;text-align:left;padding:10px 12px 10px 10px;border-radius:var(--r);background:var(--surface);box-shadow:var(--shadow);transition:transform .15s ease}
.card:hover{transform:translateY(-2px)}
.card:active{transform:scale(.985)}
.card .logo{width:56px;height:56px;border-radius:11px;object-fit:cover;background:#fff;display:block}
.card .t{min-width:0}
.card .n{font-family:var(--f-display);font-weight:800;font-size:18px;line-height:1.15;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.card .c{font-size:14px;color:var(--muted);display:block;margin-top:2px}
.card .note{display:block;margin-top:3px;font-size:13px;font-weight:700;color:var(--warn);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.card .end{display:flex;align-items:center;gap:8px}
.tag{font-size:12px;font-weight:700;padding:4px 9px;border-radius:999px;white-space:nowrap;background:var(--warn-soft);color:var(--warn)}
.chev{font-size:24px;line-height:1;color:var(--muted)}
.count{min-width:26px;padding:2px 8px;border-radius:999px;background:var(--ink);color:var(--bg);font-size:13px;font-weight:700;text-align:center;font-variant-numeric:tabular-nums}
.group.late .card .logo{filter:saturate(.35);opacity:.8}
.empty-list{padding:40px 0;text-align:center;color:var(--muted)}
.foot{margin:28px 0 0;text-align:center;font-size:13px;color:var(--muted)}

/* amministratore (?v=57): riga Info con i click di oggi */
.infocard{display:flex;align-items:center;gap:12px;width:100%;margin-top:14px;padding:10px 14px;border-radius:var(--r);border:2px dashed var(--accent);background:var(--surface);text-align:left}
.infocard .total{min-width:44px;height:44px;padding:0 8px;border-radius:10px;display:grid;place-items:center;background:var(--accent);color:var(--surface);font-family:var(--f-display);font-weight:800;font-size:22px;font-variant-numeric:tabular-nums}
.infocard b{font-family:var(--f-display);font-size:18px}
.infocard small{display:block;color:var(--muted);font-size:13px}
/* Info (solo amministratore) nella testata, primo bottone della riga dei Comuni */
.towns .infocard{flex:none;width:auto;margin:0;height:38px;padding:0 14px 0 4px;gap:8px;border-radius:999px}
.towns .infocard .total{min-width:30px;height:30px;padding:0 6px;border-radius:999px;font-size:16px}
.towns .infocard>span+span{display:flex;align-items:baseline;gap:6px;white-space:nowrap}
.towns .infocard b{font-size:15px}
.towns .infocard small{display:inline;font-size:12px}

/* ---------- scheda del menu ---------- */
#detail{padding:0;border:0;margin:0;width:100vw;max-width:100vw;height:100vh;height:100dvh;max-height:100dvh;background:var(--sheet);color:var(--sheet-ink);overflow:hidden}
#detail::backdrop{background:#000b}
@media(min-width:900px){#detail{width:min(860px,94vw);height:92dvh;margin:auto;border-radius:20px;box-shadow:0 30px 80px #000a}
  #detail .sh-head{cursor:move;user-select:none;-webkit-user-select:none;touch-action:none}
  #detail .dgrip{display:block}}
/* PC: angolo per ridimensionare la scheda (sul telefono la scheda è a tutto schermo) */
.dgrip{display:none;position:absolute;right:0;bottom:0;z-index:6;width:22px;height:22px;cursor:nwse-resize;touch-action:none;background:linear-gradient(135deg,transparent 50%,#8f9c94 50%,#8f9c94 58%,transparent 58%,transparent 70%,#8f9c94 70%,#8f9c94 78%,transparent 78%)}
#detail .sheet{height:100%;display:flex;flex-direction:column;outline:none}
.sh-head{flex:none;display:grid;grid-template-columns:44px 1fr 44px;gap:10px;align-items:center;padding:calc(10px + env(safe-area-inset-top,0px)) 12px 10px}
.sh-head .lg{width:44px;height:44px;border-radius:10px;object-fit:cover;background:#fff}
.sh-title{min-width:0}
#name{margin:0;font-family:var(--f-display);font-weight:800;font-size:20px;line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#addr{margin:3px 0 0;font-size:13px;color:var(--sheet-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.stamp{display:inline-block;margin-right:6px;padding:1px 7px;border-radius:6px;font-weight:700;font-size:12px;vertical-align:1px}
.stamp.ok{background:#1c3a28;color:#7be0a0}.stamp.late{background:#3b2619;color:#f6a674}
#close{width:44px;height:44px;border-radius:50%;background:#ffffff14;display:grid;place-items:center}
#close svg{width:20px;height:20px}
#meta{flex:none;margin:0 12px 8px;padding:8px 12px;border-radius:10px;background:#3b2619;color:#f6c9a8;font-size:14px;font-weight:700}
#stage{flex:1;min-height:0;position:relative;overflow:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain}
#stage img{display:block;margin:auto;max-width:100%;max-height:100%;object-fit:contain;cursor:zoom-in;transition:opacity .18s}
#stage.fit img{height:100%}
#stage.zoom img{max-height:none;max-width:none;width:180%;cursor:zoom-out}
.hint{position:absolute;left:50%;bottom:10px;transform:translateX(-50%);font-size:12px;color:#cfd8d2;background:#0009;padding:4px 10px;border-radius:999px;pointer-events:none;transition:opacity .4s;white-space:nowrap}
.txt{max-width:640px;margin:auto;padding:4px 20px 24px}
.txt h4{margin:22px 0 6px;font-family:var(--f-display);font-weight:600;font-size:13px;letter-spacing:.1em;text-transform:uppercase;color:#f2b134}
.dish{display:grid;grid-template-columns:1fr auto;column-gap:16px;padding:10px 0;border-bottom:1px dashed #ffffff1f}
.dish b{font-variant-numeric:tabular-nums;color:#f6e7c8;white-space:nowrap}
.dish small{grid-column:1/-1;color:#9aa89f;font-size:14px;margin-top:2px}
.nomenu{padding:60px 24px;text-align:center;color:var(--sheet-muted)}
.bar{flex:none;display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:8px;padding:10px 12px calc(10px + env(safe-area-inset-bottom,0px));border-top:1px solid #ffffff14;background:#0b100d}
.acts{display:flex;justify-content:center;gap:2px;min-width:0}
.act{display:flex;flex-direction:column;align-items:center;gap:3px;min-width:54px;padding:6px 4px;border-radius:12px;color:#e7ece8;text-decoration:none;font-size:12px;font-weight:700}
.act svg{width:24px;height:24px}
.act:hover{background:#ffffff12}
.act.call{color:#f2b134}
.nav{width:48px;height:48px;border-radius:50%;display:grid;place-items:center;background:#ffffff12;color:#eef1ea}
.nav svg{width:22px;height:22px}
#pos{font-size:12px;color:#8f9c94;text-align:center;font-variant-numeric:tabular-nums;margin-top:2px}

/* ---------- finestra "Testo" (taccuino): il menu trasformato in testo ---------- */
.act{background:none;border:0;cursor:pointer;font:inherit;font-size:12px;font-weight:700}
#textdlg{position:fixed;z-index:20;left:8px;top:40%;width:min(440px,calc(100vw - 16px));height:45dvh;display:flex;flex-direction:column;border-radius:16px;background:var(--surface);color:var(--ink);border:1px solid var(--line);box-shadow:0 18px 50px #000c;overflow:hidden;min-width:220px;min-height:160px}
.th{flex:none;display:grid;grid-template-columns:auto 1fr 40px;gap:8px;align-items:center;padding:8px 8px 8px 10px;border-bottom:1px solid var(--line);background:var(--surface2);cursor:move;touch-action:none;user-select:none;-webkit-user-select:none}
.th .drag{display:grid;gap:3px;padding:4px 2px}
.th .drag i{display:block;width:16px;height:2px;border-radius:2px;background:var(--muted)}
#tname{margin:0;font-family:var(--f-display);font-weight:800;font-size:17px;line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#tsub{margin:3px 0 0;font-size:13px;color:var(--muted)}
#textdlg .x{width:40px;height:40px;border-radius:50%;background:var(--surface2);display:grid;place-items:center}
#textdlg .x svg{width:20px;height:20px}
#tbody{flex:1;min-height:0;overflow:auto;padding:4px 14px 14px;-webkit-overflow-scrolling:touch}
#tbody h4{margin:18px 0 4px;font-family:var(--f-display);font-weight:600;font-size:13px;letter-spacing:.1em;text-transform:uppercase;color:var(--accent)}
#tbody .tl{display:grid;grid-template-columns:1fr auto;column-gap:12px;padding:6px 0;border-bottom:1px dashed var(--line);font-size:15px}
#tbody .tl b{font-variant-numeric:tabular-nums;white-space:nowrap}
#tbody .tl.gap{margin-top:14px;border-top:1px solid var(--line)}
#tbody .wait{padding:50px 10px;text-align:center;color:var(--muted)}
#tbody progress{display:block;width:70%;margin:14px auto 0;accent-color:var(--accent)}
.tbar{flex:none;display:flex;align-items:center;gap:10px;padding:8px 30px 8px 14px;border-top:1px solid var(--line)}
.tgrip{position:absolute;right:0;bottom:0;width:28px;height:28px;cursor:nwse-resize;touch-action:none;background:linear-gradient(135deg,transparent 50%,var(--muted) 50%,var(--muted) 58%,transparent 58%,transparent 70%,var(--muted) 70%,var(--muted) 78%,transparent 78%)}
#tnote{flex:1;font-size:12px;color:var(--muted)}
#tcopy{flex:none;padding:8px 12px;border-radius:12px;background:var(--ink);color:var(--bg);font-weight:700;font-size:14px}

/* ---------- statistiche (amministratore) ---------- */
#stats{width:min(480px,calc(100vw - 16px));max-width:calc(100vw - 16px);max-height:90dvh;padding:0;border:0;border-radius:18px;background:var(--sheet);color:var(--sheet-ink);box-shadow:0 30px 80px #000a}
#stats::backdrop{background:#000b}
#stats .modal-head{display:flex;align-items:center;justify-content:space-between;padding:14px 16px;border-bottom:1px solid #ffffff1a}
#stats h2{margin:0;font-family:var(--f-display);font-size:19px}
#stats .x{width:40px;height:40px;border-radius:50%;background:#ffffff14;font-size:18px}
.statwrap{padding:8px 10px 16px;overflow:auto;max-height:calc(90dvh - 70px)}
#stats table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
#stats th,#stats td{padding:5px 5px;line-height:1.25;white-space:nowrap;border-bottom:1px solid #ffffff14;text-align:right}
#stats th:first-child,#stats td:first-child{text-align:left;white-space:normal;width:100%}
#stats th{color:#f2b134;font-size:13px;cursor:pointer;user-select:none}
#stats th::after{content:attr(data-dir);font-size:10px;margin-left:3px}
#stats tfoot td{font-weight:800;border-top:2px solid #f2b134;border-bottom:0}
.statnote{margin:10px 0 0;color:var(--sheet-muted);font-size:13px}
/* grafici sotto la tabella Info (come nel vecchio sito Rosticcerie): visite per giorno e per ora */
.chart{margin:22px auto 0;max-width:420px}
.chart h3{margin:0 0 10px;text-align:center;font-family:var(--f-display);font-size:16px;color:#fff}
.chart .row{display:flex;align-items:center;gap:8px;margin-bottom:5px}
.chart .lab{flex:0 0 44px;text-align:right;font-size:14px;color:#fff;font-variant-numeric:tabular-nums}
.chart .track{flex:1 1 auto;height:18px;border-radius:4px;background:#fef3c7;overflow:hidden}
.chart .fill{height:100%;border-radius:4px;background:#49a95c}
.chart .pct{flex:0 0 40px;font-size:13px;color:#fff;font-variant-numeric:tabular-nums}
.charts .wait{margin-top:18px;text-align:center;color:var(--sheet-muted);font-size:13px}

/* ---------- musica (tocco sul logo) ---------- */
#player{position:fixed;z-index:50;left:50%;bottom:calc(16px + env(safe-area-inset-bottom,0px));transform:translateX(-50%);display:flex;flex-wrap:wrap;align-items:center;gap:12px;row-gap:8px;width:min(340px,calc(100vw - 32px));padding:10px 12px;border-radius:18px;background:var(--surface);color:var(--ink);border:1px solid var(--line);box-shadow:0 14px 40px #0005;touch-action:none;user-select:none;-webkit-user-select:none}
#player.moved{transform:none}
#player .pp{width:48px;height:48px;border-radius:50%;display:grid;place-items:center;background:var(--accent);color:var(--surface)}
#player .pp svg{width:22px;height:22px;fill:currentColor}
#player .grip{flex:1;align-self:stretch;display:flex;flex-direction:column;justify-content:center;cursor:grab;min-width:0}
#player .grip b{font-family:var(--f-display);font-size:15px}
#player .tm{font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums;cursor:pointer}
#player.drag .grip{cursor:grabbing}
#player .px{width:36px;height:36px;border-radius:50%;background:var(--surface2);font-size:16px;font-weight:700}
#player .seek{display:none;flex-basis:100%}
#player.big .seek{display:block}
#player .seek input{width:100%;height:28px;margin:0;accent-color:var(--accent);cursor:pointer;touch-action:auto}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style></head><body>
<header class="top">
  <div class="top-in">
    <button class="brand" id="brand" aria-label="Menu"><img src="icone/@@TITLE_LOGO@@?v=@@TV@@" alt="Menu"></button>
    <div class="day" id="day" title="Tocca per ricaricare"><h1 id="title">@@TITLE@@</h1><p id="sub"></p></div>
    <button type="button" class="homebtn" id="homeBtn" onclick="aiutoHomeApri()" title="Come mettere Menu sulla schermata Home">+ Home</button>
    <a class="fbbtn" id="fbBtn" href="@@FB_URL@@" target="_blank" rel="noopener" title="Pagina Facebook Menu rosticcerie" aria-label="Pagina Facebook Menu rosticcerie">FB</a>
    <button class="iconbtn" id="reload" aria-label="Aggiorna" title="Aggiorna"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/></svg></button>
  </div>
  <nav class="towns" id="towns" aria-label="Comuni"></nav>
</header>
<main id="main"></main>
<dialog id="detail" aria-label="Menu"><div class="sheet" tabindex="-1" autofocus>
  <div class="sh-head">
    <img class="lg" id="dLogo" alt="">
    <div class="sh-title"><h3 id="name"></h3><p id="addr"></p></div>
    <button id="close" aria-label="Chiudi"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
  </div>
  <p id="meta" hidden></p>
  <div id="stage" class="fit"></div>
  <div class="bar">
    <button class="nav" id="prev" aria-label="Rosticceria precedente"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg></button>
    <div>
      <div class="acts">
        <a class="act call" id="phone"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2"/></svg>Chiama</a>
        <a class="act" id="map" target="_blank" rel="noopener"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-7-6.2-7-11.5A7 7 0 0 1 19 9.5C19 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.5"/></svg>Mappa</a>
        <button type="button" class="act" id="notes" title="Il menu scritto come testo"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h4"/><path d="M3 7h3M3 12h3M3 17h3"/></svg>Testo</button>
        <a class="act" id="source" target="_blank" rel="noopener"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg><span id="sourceL">Fonte</span></a>
      </div>
      <div id="pos"></div>
    </div>
    <button class="nav" id="next" aria-label="Rosticceria successiva"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></button>
  </div>
</div>
<span class="dgrip" title="Trascina per ridimensionare (doppio clic sulla testata: misura normale)" aria-hidden="true"></span>
<div id="textdlg" role="dialog" aria-label="Testo del menu" hidden>
  <div class="th" title="Trascina per spostare"><span class="drag" aria-hidden="true"><i></i><i></i><i></i></span><div class="sh-title"><h3 id="tname"></h3><p id="tsub"></p></div>
    <button type="button" class="x" id="tclose" aria-label="Chiudi"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
  <div id="tbody"></div>
  <div class="tbar"><span id="tnote"></span><button type="button" id="tcopy">Copia testo</button></div>
  <span class="tgrip" title="Trascina per ridimensionare" aria-hidden="true"></span>
</div></dialog>

<script>const DATA=@@PAYLOAD@@;
/* Registro dei click sul foglio Google "Menu" (Apps Script in Registro_click.gs).
   ?v=57 nell'indirizzo = amministratore: quei click non vengono registrati. Senza ?v=57 si registra
   sempre, anche sullo stesso dispositivo (non viene ricordato nulla). */
const Q=new URLSearchParams(location.search);const ADMIN=Q.get('v')==='57'||/\/admin(\.html)?$/.test(location.pathname);/* dispositivo dell'amministratore: basta averci aperto una volta la versione amministratore (?v=57 o admin.html) perché da quel browser visite e click non vengano più contati, anche aprendo il sito normale; ?v=0 lo toglie */const MINE=(()=>{try{if(ADMIN)localStorage.setItem('menu_admin','1');if(Q.get('v')==='0')localStorage.removeItem('menu_admin');return localStorage.getItem('menu_admin')==='1'}catch(e){return ADMIN}})(),NOCOUNT=ADMIN||MINE;
try{localStorage.removeItem('menuAdmin')}catch(e){}
function deviceLabel(){const u=navigator.userAgent||'';let o='Altro',b='Altro';
if(/iPad/.test(u))o='iPad';else if(/iPhone/.test(u))o='iPhone';else if(/Android/.test(u))o='Android';else if(/Macintosh/.test(u))o='Mac';else if(/Windows/.test(u))o='Windows';else if(/Linux/.test(u))o='Linux';
if(/Edg\//.test(u))b='Edge';else if(/OPR\//.test(u))b='Opera';else if(/CriOS\//.test(u)||/Chrome\//.test(u))b='Chrome';else if(/FxiOS\//.test(u)||/Firefox\//.test(u))b='Firefox';else if(/Safari\//.test(u))b='Safari';return o+' / '+b}
let placeP=null;function approxPlace(){if(!placeP)placeP=fetch('https://ipwho.is/',{cache:'no-store'}).then(r=>r.json()).then(d=>d&&d.success!==false?[d.city,d.region,d.country_code].filter(Boolean).join(', '):'').catch(()=>'');return placeP}
/* invio di visite e click al registro (Registro_click.gs). Prima fetch con keepalive: su iOS (soprattutto
   dall'icona sulla Home) sendBeacon risponde true anche quando poi la richiesta non parte, e il ripiego non
   scattava mai. sendBeacon resta come riserva se fetch manca o fallisce. LOGSTATO = ultimo esito, per ?debug=1 */
let LOGSTATO='nessun invio';
function postLog(body){if(!DATA.log){LOGSTATO='manca DATA.log';return}
  /* metodo "immagine": una GET con i dati nell'indirizzo; le immagini si caricano in qualunque browser,
     anche dentro le app di Facebook e Instagram, senza CORS né sendBeacon */
  if(DATA.logGet){try{const px=new Image();(window.__logPx=window.__logPx||[]).push(px);px.onload=px.onerror=()=>{LOGSTATO='GET consegnata '+new Date().toLocaleTimeString('it-IT');if(window.mostraDebug)mostraDebug()};px.src=DATA.log+'?azione=registra&t='+Date.now()+'&d='+encodeURIComponent(body);LOGSTATO='GET in corso…';return}catch(e){LOGSTATO='errore GET: '+e.message}}const beacon=why=>{try{const ok=!!(navigator.sendBeacon&&navigator.sendBeacon(DATA.log,new Blob([body],{type:'text/plain'})));LOGSTATO=(why?why+' → ':'')+'sendBeacon '+(ok?'accodato':'rifiutato')}catch(e){LOGSTATO='errore sendBeacon: '+e.message}if(window.mostraDebug)mostraDebug()};
  if(window.fetch){try{LOGSTATO='fetch in corso…';fetch(DATA.log,{method:'POST',mode:'no-cors',keepalive:true,headers:{'Content-Type':'text/plain'},body}).then(()=>{LOGSTATO='fetch consegnata '+new Date().toLocaleTimeString('it-IT');if(window.mostraDebug)mostraDebug()}).catch(e=>beacon('fetch fallita ('+e.message+')'));return}catch(e){beacon('fetch non avviata')}}else beacon('');}
function sendLog(body){if(NOCOUNT){LOGSTATO='non inviato: questo dispositivo non viene contato';if(window.mostraDebug)mostraDebug();return}postLog(body)}
/* ?debug=1: barra in basso con lo stato del registro su QUESTO dispositivo (da fotografare e mandare)
   + "Prova invio" (scrive una riga "Prova di funzionamento", che il foglio non conta) + "Conta questo dispositivo" */
if(Q.get('debug')==='1'){window.mostraDebug=()=>{let box=document.getElementById('dbgbar');if(!box){if(!document.body){document.addEventListener('DOMContentLoaded',window.mostraDebug);return}box=document.createElement('div');box.id='dbgbar';box.style.cssText='position:fixed;left:0;right:0;bottom:0;z-index:99999;background:#111;color:#fff;font:12px/1.4 system-ui,sans-serif;padding:8px 10px calc(8px + env(safe-area-inset-bottom));word-break:break-all;max-height:45vh;overflow:auto';document.body.appendChild(box);
    box.addEventListener('click',ev=>{const b=ev.target.closest('button');if(!b)return;if(b.dataset.a==='prova')postLog(JSON.stringify({rosticceria:'Prova di funzionamento',dispositivo:'DEBUG '+deviceLabel(),posizione:''}));if(b.dataset.a==='conta'){try{localStorage.removeItem('menu_admin')}catch(e){}LOGSTATO='segno amministratore tolto: ricarica la pagina'}window.mostraDebug()})}
  const sa=(window.matchMedia&&matchMedia('(display-mode: standalone)').matches)||navigator.standalone===true;let mem='?';try{mem=localStorage.getItem('menu_admin')}catch(e){mem='non leggibile'}
  box.innerHTML='<b>Diagnosi registro click</b><br>ADMIN: '+ADMIN+' · MINE: '+MINE+' (menu_admin='+mem+') · webdriver: '+!!navigator.webdriver+' · <b>NOCOUNT: '+NOCOUNT+'</b><br>Aperta dalla Home: '+sa+' · fetch: '+!!window.fetch+' · sendBeacon: '+!!navigator.sendBeacon+'<br>Registro: …'+String(DATA.log||'(vuoto)').slice(-24)+'<br>Ultimo invio: <b>'+LOGSTATO+'</b><br>'+navigator.userAgent.slice(0,160)+'<br><button data-a="prova" style="margin:6px 6px 0 0;padding:6px 10px;border-radius:8px;background:#fff;color:#111">Prova invio</button><button data-a="conta" style="margin:6px 0 0;padding:6px 10px;border-radius:8px;background:#fff;color:#111">Conta questo dispositivo</button>'};
  window.mostraDebug()}
/* chi viene contato: tutti tranne il dispositivo dell'amministratore (ADMIN/MINE); il Panorama apre ?v=57 */
if(!NOCOUNT&&DATA.log){approxPlace();/* visita alla pagina: una per apertura del sito (foglio "Visite") */if(DATA.visite)Promise.race([approxPlace(),new Promise(r=>setTimeout(()=>r(''),1500))]).then(p=>sendLog(JSON.stringify({tipo:'visita',pagina:decodeURIComponent(location.hash.slice(1))||'iniziale',dispositivo:deviceLabel(),posizione:p||''})))}
function logClick(name){if(NOCOUNT||!DATA.log)return;Promise.race([approxPlace(),new Promise(r=>setTimeout(()=>r(''),1500))]).then(p=>sendLog(JSON.stringify({rosticceria:name,dispositivo:deviceLabel(),posizione:p||''})))}

/* ---------- date ---------- */
const GG=['domenica','lunedì','martedì','mercoledì','giovedì','venerdì','sabato'],MM=['gennaio','febbraio','marzo','aprile','maggio','giugno','luglio','agosto','settembre','ottobre','novembre','dicembre'];
const col=new Intl.Collator('it',{sensitivity:'base'});
function isoToday(){const n=new Date();return n.getFullYear()+'-'+String(n.getMonth()+1).padStart(2,'0')+'-'+String(n.getDate()).padStart(2,'0')}
let TODAY=isoToday();
const isOk=i=>DATA.results[i].menu_date===TODAY;
/* etichetta della data del menu: Oggi / Domani / Ieri / 8 ott; senza data: Non disponibile o Errore */
function dateLabel(r){if(!r.menu_date)return r.error&&!r.image&&!(r.sections||[]).length?'Errore':'Non disponibile';
  const d=new Date(r.menu_date+'T12:00'),k=Math.round((d-new Date(TODAY+'T12:00'))/864e5);
  if(k===0)return'Oggi';if(k===1)return'Domani';if(k===-1)return'Ieri';return d.getDate()+' '+MM[d.getMonth()].slice(0,3)}
function longDate(iso){const d=new Date(iso+'T12:00');return GG[d.getDay()]+' '+d.getDate()+' '+MM[d.getMonth()]}

/* ---------- Comuni: pillole in alto; il Comune scelto resta nell'indirizzo (#Noci) così
   funzionano "indietro", ricaricamento e preferiti. Senza Comune (o #Tutti) = tutti i locali. ---------- */
let TOWN=decodeURIComponent(location.hash.slice(1))||'Tutti';
function townList(){const c={};DATA.shops.forEach((s,i)=>{const k=s.comune||'Altro';(c[k]=c[k]||[]).push(i)});
  return [['Tutti',DATA.shops.map((s,i)=>i)]].concat(Object.entries(c).sort((a,b)=>(b[1].length-a[1].length)||col.compare(a[0],b[0])))}
function drawTowns(){const nav=document.getElementById('towns'),list=townList();if(!list.some(t=>t[0]===TOWN))TOWN='Tutti';nav.innerHTML='';
  list.forEach(([k,ids])=>{const ok=ids.filter(isOk).length,b=document.createElement('button');b.type='button';b.className='chip';
    b.setAttribute('aria-pressed',k===TOWN);b.title=ok+' locali su '+ids.length+' con il menu di oggi';
    b.innerHTML='<span></span><span class="frac'+(ok===ids.length?' full':'')+'"></span>';b.children[0].textContent=k;b.children[1].textContent=ok+'/'+ids.length;
    b.onclick=()=>{if(k===TOWN)return;location.hash=k==='Tutti'?'':encodeURIComponent(k)};nav.append(b)});
  const inf=document.querySelector('.infocard');if(inf)nav.prepend(inf); /* Info (amministratore) resta primo nella testata */
  const sel=nav.querySelector('[aria-pressed="true"]');if(sel&&sel.scrollIntoView)sel.scrollIntoView({block:'nearest',inline:'nearest'})}

let renderStats=null; /* disegna i numeri dell'amministratore (vedi in fondo) */
/* ---------- elenco: prima "Menu di oggi" (menu, avviso di chiusura o riposo di oggi), poi
   "Non ancora aggiornati"; in ciascun gruppo in ordine alfabetico. Rifatto quando cambia il giorno. ---------- */
let ORDER=[];
function drawList(){const m=document.getElementById('main');m.querySelectorAll('.group,.foot,.empty-list').forEach(e=>e.remove());
  const vis=DATA.shops.map((s,i)=>i).filter(i=>TOWN==='Tutti'||(DATA.shops[i].comune||'Altro')===TOWN).sort((a,b)=>col.compare(DATA.shops[a].nome,DATA.shops[b].nome));
  /* chiusi oggi (riposo settimanale o avviso di chiusura): gruppo a parte in fondo, con il cartello */
  const chiuso=i=>isOk(i)&&/^Chius/.test(DATA.results[i].nota||''),chiusi=vis.filter(chiuso);
  const gg=GG[new Date(TODAY+'T12:00').getDay()];
  const tChiusi=chiusi.length&&chiusi.every(i=>/settimanale/.test(DATA.results[i].nota))?'Chiusi '+(gg==='domenica'?'la ':'il ')+gg:'Chiusi oggi';
  const groups=[['Menu di oggi',vis.filter(i=>isOk(i)&&!chiuso(i)),''],['Non ancora aggiornati',vis.filter(i=>!isOk(i)),'late'],[tChiusi,chiusi,'closed']];
  ORDER=groups.flatMap(g=>g[1]);
  const info=m.querySelector('.infocard');
  groups.forEach(([title,ids,cls])=>{if(!ids.length)return;const g=document.createElement('section');g.className='group '+cls;
    g.innerHTML='<h2><span class="dot"></span><span></span></h2><div class="list"></div>';g.querySelector('h2 span+span').textContent=title+' · '+ids.length;
    ids.forEach(i=>{const s=DATA.shops[i],r=DATA.results[i],b=document.createElement('button');b.type='button';b.className='card';b.dataset.index=i;
      b.innerHTML='<img class="logo" alt="" width="56" height="56" loading="lazy"><span class="t"><span class="n"></span><span class="c"></span></span><span class="end"><span class="count" hidden></span><span></span></span>';
      const lg=b.querySelector('.logo');if(s.logo)lg.src=s.logo;else lg.style.visibility='hidden';
      b.querySelector('.n').textContent=s.nome;b.querySelector('.c').textContent=s.comune||'';
      if(r.nota){const n=document.createElement('span');n.className='note';n.textContent=r.nota;b.querySelector('.t').append(n)}
      const e=b.querySelector('.end span+span');if(isOk(i)){e.className='chev';e.textContent='›'}else{e.className='tag';e.textContent=dateLabel(r)}
      b.onclick=()=>openCard(i);g.lastChild.append(b)});
    m.insertBefore(g,info)});
  if(!vis.length){const e=document.createElement('p');e.className='empty-list';e.textContent='Nessun locale in questo Comune.';m.insertBefore(e,info)}
  const f=document.createElement('p');f.className='foot';f.textContent='Tocca una rosticceria per vedere il menu. Nel menu scorri col dito a destra o a sinistra per passare alla successiva.';m.append(f);
  if(typeof renderStats==='function')renderStats()}

/* ---------- testata ---------- */
function drawHead(){const d=new Date(TODAY+'T12:00'),g=GG[d.getDay()];const h=document.getElementById('title');h.innerHTML='<span class="wd"></span> ';
  h.firstChild.textContent=g[0].toUpperCase()+g.slice(1);h.append(d.getDate()+' '+MM[d.getMonth()]);
  const ok=DATA.shops.filter((s,i)=>isOk(i)).length,p=document.getElementById('sub');p.innerHTML='<b></b>';p.firstChild.textContent=ok+'/'+DATA.shops.length;
  p.title=ok+' locali su '+DATA.shops.length+' con il menu di oggi';
  p.append(DATA.ora&&DATA.data===TODAY?' alle ore '+DATA.ora:'')}  /* es. "12/13 alle ore 19:00" */
function refresh(){TODAY=isoToday();drawHead();drawTowns();drawList()}

/* ---------- pulizia dei menu scritti: "●LASAGNA AL FORNO 5,0" diventa "Lasagna al forno  € 5,00",
   le righe "PRIMI PIATTI" diventano titoli, "MENÙ DI SABATO" sparisce ---------- */
/* riga-titolo di sezione: "PRIMI PIATTI", "Secondi", "Contorni del giorno"... */
function isHead(n){return !/\d/.test(n)&&n.split(/\s+/).length<=4&&((n===n.toUpperCase()&&/PIATT|PRIM|SECOND|CONTORN|ANTIPAST|DOLC|FRITT|PIZZ/i.test(n))||/^(i |gli |le )?(primi|secondi|contorni|antipasti|dolci|fritti|pizze|panini|insalate|non possono mancare)( piatti| del giorno)?:?$/i.test(n))}
function cleanSections(secs){const out=[];let cur=null;const cap=t=>t.charAt(0).toUpperCase()+t.slice(1).toLowerCase();
  (secs||[]).forEach(sec=>{cur={titolo:sec.titolo,piatti:[]};out.push(cur);
    let gap=false;
    (sec.piatti||[]).forEach(p=>{const raw=p.nome||'';let n=raw.replace(/^[●•·\-\s]+/,'').trim(),pr=(p.prezzo||'').trim();if(!n){gap=true;return}
      if(/^MEN[UÙ] (DI|DEL) /i.test(n))return;
      if(!pr&&!/^[●•]/.test(raw)&&isHead(n)){cur={titolo:cap(n.replace(/:$/,'')),piatti:[]};out.push(cur);gap=false;return}
      const m=n.match(/\s(?:€\s*(\d{1,3}(?:[,.]\d{1,2})?)|(\d{1,3}[,.]\d{1,2})\s*€?|(\d{1,3})\s*€)$/);if(m&&!pr){pr=m[1]||m[2]||m[3];n=n.slice(0,m.index).trim()}
      if(pr){pr=pr.replace('€','').trim().replace('.',',');if(/^\d+,\d$/.test(pr))pr+='0';if(/^\d+(,\d+)?$/.test(pr))pr='€ '+pr}
      /* righe (quasi) tutte maiuscole -> normali; l'OCR scambia la I con la l ("Dl", "Al" = DI, AI) */
      const up=(n.match(/\p{Lu}/gu)||[]).length,lo=(n.match(/\p{Ll}/gu)||[]).length;
      if(up>=3&&up>=lo*4)n=cap(n.replace(/\bDl\b/g,'DI').replace(/\bAl\b/g,'AI'));
      n=n.charAt(0).toUpperCase()+n.slice(1);
      /* virgole scritte bene: niente spazio prima, uno spazio dopo ("salmone,crema" -> "salmone, crema") */
      n=n.replace(/\s+,/g,',').replace(/,(?=\p{L})/gu,', ');
      /* "Contorni vari 3,00" = sezione Contorni, scritta come Primi e Secondi */
      if(/^contorni\b/i.test(n)&&!/^contorni/i.test(cur.titolo||'')){cur={titolo:'Contorni',piatti:[]};out.push(cur)}
      cur.piatti.push({nome:n,prezzo:pr,descrizione:p.descrizione||'',gap:gap&&cur.piatti.length>0});gap=false})});
  /* una sezione senza piatti resta se ha un titolo (es. "Antipasti del giorno", "Contorni del giorno":
     il locale li ha ma non li elenca) */
  return out.filter(s=>s.piatti.length||s.titolo)}

/* ---------- scheda del menu (Panorama usa openCard(i), #detail .sheet e #name) ---------- */
const dlg=document.getElementById('detail'),stage=document.getElementById('stage');let cur=0;
const imgUrl=r=>r.image+'?v='+(r.v||DATA.v);
/* cartello "In attesa del menù di oggi" per i locali aperti oggi il cui menu non c'è ancora:
   stesso formato del cartello CHIUSO (1080x1350, cornice, logo, nome, scritta grande), disegnato
   qui nella pagina con la data di oggi; al posto del menu vecchio */
const SIGNS={};
function waitSign(s){const key=s.nome+'|'+TODAY+'|'+(s.ora_media||'');if(SIGNS[key])return SIGNS[key];
  return SIGNS[key]=new Promise(ok=>{const W=1080,H=1350,c=document.createElement('canvas');c.width=W;c.height=H;const x=c.getContext('2d');
    const F='"Atkinson Hyperlegible",system-ui,"Segoe UI",sans-serif',col='#c77a0a';
    const fit=(t,size,bold,max)=>{do{x.font=(bold?'800 ':'400 ')+size+'px '+F;size-=2}while(x.measureText(t).width>max&&size>20)};
    const draw=logo=>{x.fillStyle='#fffdf7';x.fillRect(0,0,W,H);x.strokeStyle=col;x.lineWidth=14;x.beginPath();
      if(x.roundRect)x.roundRect(47,47,W-94,H-94,48);else x.rect(47,47,W-94,H-94);x.stroke();
      x.textAlign='center';x.textBaseline='middle';
      if(logo){x.save();x.beginPath();if(x.roundRect)x.roundRect(410,120,260,260,40);else x.rect(410,120,260,260);x.clip();x.fillStyle='#fff';x.fillRect(410,120,260,260);
        const k=Math.min(260/logo.width,260/logo.height),w=logo.width*k,h=logo.height*k;x.drawImage(logo,540-w/2,250-h/2,w,h);x.restore()}
      else{x.fillStyle='#fff';x.fillRect(410,120,260,260);x.fillStyle='#222';fit(s.nome.slice(0,1).toUpperCase(),120,true,200);x.fillText(s.nome.slice(0,1).toUpperCase(),540,250)}
      x.fillStyle='#282828';fit(s.nome,74,true,W-160);x.fillText(s.nome,540,485);
      x.fillStyle='#6e6e6e';fit(s.comune||'',44,false,W-160);x.fillText(s.comune||'',540,570);
      const d=new Date(TODAY+'T12:00'),g=GG[d.getDay()],when=g[0].toUpperCase()+g.slice(1)+' '+d.getDate()+' '+MM[d.getMonth()];let py=1060;
      /* 11/11/2026: l'orario medio di pubblicazione e' l'informazione piu' importante (riquadro arancione
         pieno, ora grande in bianco), come nel cartello dei PDF (wait_sign_image); senza orario: cartello semplice */
      if(s.ora_media){x.fillStyle=col;fit('IN ATTESA',120,true,W-260);x.fillText('IN ATTESA',540,690);
        x.fillStyle='#5a5a5a';fit('del menù di oggi · '+when,42,false,W-260);x.fillText('del menù di oggi · '+when,540,790);
        x.fillStyle=col;x.beginPath();if(x.roundRect)x.roundRect(170,860,W-340,250,40);else x.rect(170,860,W-340,250);x.fill();
        x.fillStyle='#fff';fit('Orario medio di pubblicazione',40,true,W-440);x.fillText('Orario medio di pubblicazione',540,915);
        fit(s.ora_media,150,true,W-500);x.fillText(s.ora_media,540,1025);py=1165}
      else{x.fillStyle=col;fit('IN ATTESA',150,true,W-160);x.fillText('IN ATTESA',540,730);
        x.fillStyle='#282828';fit('del menù di oggi',64,true,W-160);x.fillText('del menù di oggi',540,850);
        x.fillStyle='#5a5a5a';fit(when,46,false,W-160);x.fillText(when,540,935)}
      if(s.telefono){x.fillStyle='#5a5a5a';fit('Per ordinare: '+s.telefono,40,false,W-160);x.fillText('Per ordinare: '+s.telefono,540,py)}
      x.fillStyle='#828282';fit('tinyurl.com/menurosticcerie',34,false,W-160);x.fillText('tinyurl.com/menurosticcerie',540,H-110);
      ok(c.toDataURL('image/jpeg',.9))};
    if(!s.logo){draw(null);return}const l=new Image();l.onload=()=>draw(l);l.onerror=()=>draw(null);l.src=s.logo})}
function openCard(i,dir){cur=i;const s=DATA.shops[i],r=DATA.results[i];logClick(s.nome);
  document.getElementById('dLogo').src=s.logo||'';document.getElementById('dLogo').style.visibility=s.logo?'':'hidden';
  document.getElementById('name').textContent=s.nome;
  const ad=document.getElementById('addr');ad.innerHTML='<span class="stamp '+(isOk(i)?'ok':'late')+'"></span>';
  const lab=dateLabel(r);ad.firstChild.textContent=r.menu_date&&lab!=='Oggi'?lab+' · '+longDate(r.menu_date):lab;ad.append(s.indirizzo_breve||s.indirizzo||'');
  const meta=document.getElementById('meta');meta.textContent=r.nota||'';meta.hidden=!r.nota;
  stage.innerHTML='';stage.className='fit';stage.scrollTop=0;stage.scrollLeft=0;
  const attesa=!isOk(i);
  if(attesa){const im=new Image();im.alt=s.nome+': in attesa del menù di oggi';stage.append(im);
    waitSign(s).then(u=>{if(cur===i)im.src=u});
    im.onclick=()=>{const z=stage.classList.toggle('zoom');stage.classList.toggle('fit',!z)}}
  else if(r.image){const im=new Image();im.alt='Menu di '+s.nome;im.src=imgUrl(r);
    im.onclick=()=>{const z=stage.classList.toggle('zoom');stage.classList.toggle('fit',!z);if(z)requestAnimationFrame(()=>{stage.scrollLeft=(stage.scrollWidth-stage.clientWidth)/2;stage.scrollTop=(stage.scrollHeight-stage.clientHeight)/3})};
    stage.append(im);const h=document.createElement('div');h.className='hint';h.textContent='Tocca la foto per ingrandire';stage.append(h);setTimeout(()=>{h.style.opacity=0},1800)}
  else if((r.sections||[]).length){const t=document.createElement('div');t.className='txt';
    cleanSections(r.sections).forEach(sec=>{const h=document.createElement('h4');h.textContent=sec.titolo;t.append(h);
      sec.piatti.forEach(p=>{const d=document.createElement('div');d.className='dish';d.innerHTML='<span></span><b></b>'+(p.descrizione?'<small></small>':'');
        d.children[0].textContent=p.nome;d.children[1].textContent=p.prezzo;if(p.descrizione)d.children[2].textContent=p.descrizione;t.append(d)})});
    stage.append(t)}
  else{const e=document.createElement('div');e.className='nomenu';e.textContent=r.menu_date?'Il menu di questa data non è pubblicato (vedi archivio).':'Il menu non è ancora stato pubblicato. Riprova più tardi o chiama il locale.';stage.append(e)}
  const ph=document.getElementById('phone');ph.hidden=!s.telefono;ph.title=s.telefono||'';ph.href='tel:'+(s.telefono||'').replace(/[^+\d]/g,'');
  const mp=document.getElementById('map');mp.hidden=!s.indirizzo;mp.href='https://www.google.com/maps/search/?api=1&query='+encodeURIComponent(s.nome.replace(/\s*\(.*\)/,'')+', '+(s.indirizzo||''));
  const so=document.getElementById('source');so.hidden=!s.url;so.href=s.url||'';
  /* "Testo" solo dove serve: c'è un menu; per i locali scritti a mano ("testo": {"attivo": false}) solo se il PC l'ha letto (lettura IA) */
  /* finché è in prova il pulsante si vede solo all'amministratore (?v=57 / admin.html); con
     "testo_per_tutti": true in locali.json > impostazioni lo vedono tutti */
  const nt=document.getElementById('notes');nt.hidden=attesa||!(ADMIN||DATA.testo_per_tutti)||((s.testo||{}).attivo===false&&!r.testo)||!(r.image||(r.sections||[]).length);
  document.getElementById('sourceL').textContent=/instagram\./.test(s.url||'')?'Instagram':/facebook\./.test(s.url||'')?'Facebook':'Sito';
  const k=ORDER.indexOf(i);document.getElementById('pos').textContent=k>=0?(k+1)+' di '+ORDER.length:'';
  if(!dlg.open){dpPlace();dlg.showModal()}
  if(dir&&stage.animate)stage.animate([{opacity:.3,transform:'translateX('+(dir*24)+'px)'},{opacity:1,transform:'none'}],{duration:200,easing:'ease-out'});
  /* le foto vicine si scaricano in anticipo: passando alla successiva compaiono subito */
  [-1,1].forEach(d=>{if(k<0)return;const j=ORDER[(k+d+ORDER.length)%ORDER.length],n=DATA.results[j];if(n&&n.image&&isOk(j)){const p=new Image();p.src=imgUrl(n)}});
  if(tdlg&&!tdlg.hidden){if(document.getElementById('notes').hidden)closeText();else openText()}}
/* scheda precedente / successiva in modo circolare: frecce in basso, tasti ← → e, sul telefono,
   scorrimento del dito a destra o a sinistra (non con la foto ingrandita) */
function step(d){const n=ORDER.length;if(!n)return;const k=ORDER.indexOf(cur);openCard(ORDER[((k<0?0:k)+d+n)%n],d)}
document.getElementById('prev').onclick=()=>step(-1);document.getElementById('next').onclick=()=>step(1);
document.getElementById('close').onclick=()=>dlg.close();
dlg.addEventListener('click',e=>{if(e.target===dlg)dlg.close()});
document.addEventListener('keydown',e=>{if(!dlg.open)return;if(e.key==='ArrowLeft'){e.preventDefault();step(-1)}else if(e.key==='ArrowRight'){e.preventDefault();step(1)}});
let tx=null,ty=0;stage.addEventListener('touchstart',e=>{if(e.touches.length!==1||stage.classList.contains('zoom')){tx=null;return}tx=e.touches[0].clientX;ty=e.touches[0].clientY},{passive:true});
stage.addEventListener('touchmove',e=>{if(e.touches.length!==1)tx=null},{passive:true});
stage.addEventListener('touchend',e=>{if(tx===null)return;const t=e.changedTouches[0],dx=t.clientX-tx,dy=t.clientY-ty;tx=null;
  if(Math.abs(dx)>50&&Math.abs(dx)>1.5*Math.abs(dy)&&!(window.visualViewport&&visualViewport.scale>1.05))step(dx<0?1:-1)});

/* ---------- PC: la scheda si SPOSTA trascinando la testata (nome del locale) e si
   RIDIMENSIONA dall'angolo in basso a destra; doppio clic sulla testata = misura e posizione
   normali. Posizione e misure sono ricordate su questo dispositivo. Sul telefono resta a tutto
   schermo. ---------- */
const DP={};try{Object.assign(DP,JSON.parse(localStorage.getItem('menuScheda')||'{}'))}catch(e){}
const isWide=()=>document.documentElement.clientWidth>=900;
function dpClear(){['inset','left','top','width','height','margin','maxWidth','maxHeight'].forEach(k=>{dlg.style[k]=''})}
function dpSet(x,y,w,h){const W=document.documentElement.clientWidth,H=innerHeight;w=Math.max(420,Math.min(w,W));h=Math.max(320,Math.min(h,H));
  x=Math.max(0,Math.min(x,W-w));y=Math.max(0,Math.min(y,H-h));
  Object.assign(dlg.style,{inset:'auto',margin:'0',left:x+'px',top:y+'px',width:w+'px',height:h+'px',maxWidth:'none',maxHeight:'none'})}
function dpPlace(){if(!isWide()||DP.w==null){dpClear();return}dpSet(DP.x,DP.y,DP.w,DP.h)}
function dpSave(){const r=dlg.getBoundingClientRect();Object.assign(DP,{x:Math.round(r.left),y:Math.round(r.top),w:Math.round(r.width),h:Math.round(r.height)});try{localStorage.setItem('menuScheda',JSON.stringify(DP))}catch(e){}}
function dpDrag(handle,move){let sx=0,sy=0,r0=null;
  handle.addEventListener('pointerdown',e=>{if(!isWide()||e.button>0||e.target.closest('button,a'))return;sx=e.clientX;sy=e.clientY;r0=dlg.getBoundingClientRect();handle.setPointerCapture(e.pointerId);e.preventDefault()});
  handle.addEventListener('pointermove',e=>{if(r0)move(r0,e.clientX-sx,e.clientY-sy)});
  ['pointerup','pointercancel'].forEach(t=>handle.addEventListener(t,()=>{if(!r0)return;r0=null;dpSave()}))}
dpDrag(dlg.querySelector('.sh-head'),(r,dx,dy)=>dpSet(r.left+dx,r.top+dy,r.width,r.height));
dpDrag(dlg.querySelector('.dgrip'),(r,dx,dy)=>dpSet(r.left,r.top,r.width+dx,r.height+dy));
dlg.querySelector('.sh-head').addEventListener('dblclick',e=>{if(e.target.closest('button'))return;Object.keys(DP).forEach(k=>delete DP[k]);try{localStorage.removeItem('menuScheda')}catch(x){}dpClear()});
window.addEventListener('resize',()=>{if(dlg.open)dpPlace()});

/* ---------- "Testo" (taccuino): il menu trasformato in testo in una finestra.
   Menu scritto (Pane & Co...) = il suo testo; menu in foto = testo letto dal PC con l'OCR di
   Windows (campo "testo" dei dati); se il PC non l'ha letto, il telefono prova da sé con
   Tesseract.js (scaricato solo la prima volta che serve, ~3 MB). La lettura può avere errori. ---------- */
var tdlg=document.getElementById('textdlg'),tbody=document.getElementById('tbody');let TXT='',tjob=0;
/* Regole del locale (locali.json > "testo"): da quale riga partire e dove fermarsi, sostituzioni.
   Una regola è l'inizio della riga (senza badare a maiuscole e accenti) oppure, con "re:", un'espressione
   regolare. Se la riga di partenza o di arrivo non c'è, si tiene tutto (meglio troppo che niente). */
const NORM=x=>(x||'').normalize('NFD').replace(/[̀-ͯ]/g,'').toLowerCase().trim();
function lineMatch(line,pat){if(!pat)return false;if(/^re:/i.test(pat)){try{return new RegExp(pat.slice(3),'i').test(NORM(line))}catch(e){return false}}return NORM(line).startsWith(NORM(pat))}
function applyRules(text,R){R=R||{};let L=(text||'').split('\n');
  /* "correzioni_ocr" (locali.json > impostazioni, per tutti i locali) e poi "sostituisci" del locale */
  (DATA.correzioni_ocr||[]).concat(R.sostituisci||[]).forEach(p=>{if(p&&p.length===2)L=L.map(l=>l.split(p[0]).join(p[1]))});
  /* "togli": pezzi di testo da togliere dalle righe (es. il pulsante "PRENOTA ORA" dentro la foto);
     con loro se ne vanno anche simboli e "e" rimasti appesi in fondo alla riga */
  (R.togli||[]).forEach(t=>{if(!t)return;const re=new RegExp(t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi');
    L=L.map(l=>re.test(l)?l.replace(re,' ').replace(/[\s&+|·•\-–—]+$/,'').replace(/\s+(e|ed)$/i,'').trim():l)});
  let a=0;const p=R.inizia_da||R.inizia_dopo;if(p){const i=L.findIndex(l=>lineMatch(l,p));if(i>=0)a=R.inizia_da?i:i+1}
  let b=L.length;const q=R.finisce_con||R.finisce_prima_di;if(q){const j=L.findIndex((l,k)=>k>=a&&lineMatch(l,q));if(j>=0)b=R.finisce_con?j+1:j}
  return L.slice(a,b).join('\n')}
/* Ricompone le righe lette dalla foto: un prezzo da solo su una riga va al piatto di sopra
   ("{8,00", "€1200" -> "€ 12,00"); un piatto spezzato su due righe viene riunito quando la riga
   finisce con una virgola o con "e, con, al, alla, di..." oppure la successiva comincia con
   "e, ed, con, al, di..." in minuscolo. "{" vicino a un numero è sempre "€". */
const PRICE_ONLY=/^(?:€\s*)?(\d{1,4}(?:[,.]\d{1,2})?)\s*€?$/,HAS_PRICE=/(\d[,.]\d{1,2}\s*€?|\d\s*€)$/;
const JOIN_END=/(,|\b(e|ed|con|al|alla|alle|allo|ai|agli|di|del|della|dei|delle|in|a|da|su|per|il|la|le|lo|gli|un|una))$/i,JOIN_START=/^(e|ed|con|al|alla|alle|allo|ai|agli|di|del|della|dei|delle|in)\b/;
function linesToSections(text){
  /* le righe vuote (spazio grande tra gruppi di pietanze nella foto) restano: diventano un rigo vuoto */
  const L=(text||'').replace(/(\d)\s*\{/g,'$1€').replace(/\{\s*(?=\d)/g,'€').split('\n')
    .map(l=>l.replace(/^[\s●•·_\-–,.;:]+/,'').trim()).filter(l=>!l||/[\p{L}\d]/u.test(l))
    /* prezzo all'inizio della riga ("35€ — Vino...", letto anche "35C Vino..."): va in fondo, se lì non c'è già */
    .map(l=>{if(!l)return l;const m=l.match(/^(\d{1,3}(?:[,.]\d{1,2})?)\s*[€C]\s*[—–\-]?\s+(?=\p{L})/u);if(!m)return l;const rest=l.slice(m[0].length);return HAS_PRICE.test(rest)?rest:rest+' '+m[1]+'€'});
  const out=[];
  L.forEach(l=>{if(!l){if(out.length&&out[out.length-1])out.push('');return}
    const m=l.match(PRICE_ONLY),prev=out[out.length-1];
    /* prezzo ripetuto (scritto sia prima sia dopo, "35€ — Vino ... 35€"): si tiene una volta sola */
    if(m&&prev&&HAS_PRICE.test(prev)&&(prev.match(/(\d{1,4}(?:[,.]\d{1,2})?)\s*€?$/)||[])[1]===m[1])return;
    if(m&&prev&&(l.includes('€')||/[,.]/.test(m[1]))&&!HAS_PRICE.test(prev)&&!isHead(prev)){let v=m[1].replace('.',',');if(!v.includes(',')&&v.length>=3)v=v.slice(0,-2)+','+v.slice(-2);out[out.length-1]=prev+' '+v+'€';return}
    if(prev&&!HAS_PRICE.test(prev)&&!isHead(prev)&&!isHead(l)&&(JOIN_END.test(prev)||JOIN_START.test(l))){out[out.length-1]=prev+' '+l;return}
    out.push(l)});
  while(out.length&&!out[out.length-1])out.pop();
  return cleanSections([{titolo:'',piatti:out.map(l=>({nome:l}))}])}
function showText(secs,note){tbody.innerHTML='';const out=[];
  /* menu a prezzo fisso (es. "Il pranzo dei Santi Medici"): nessuna sezione, un solo prezzo in fondo
     per tutto il menu -> nel testo copiato le portate sono staccate da una riga vuota */
  const all=secs.flatMap(x=>x.piatti),fixed=secs.length===1&&!secs[0].titolo&&all.length>=3&&all.filter(x=>x.prezzo).length===1&&!!all[all.length-1].prezzo;
  secs.forEach(sec=>{if(sec.titolo){const h=document.createElement('h4');h.textContent=sec.titolo;tbody.append(h);out.push('','== '+sec.titolo+' ==')}
    sec.piatti.forEach(p=>{const d=document.createElement('div');d.className='tl';d.innerHTML='<span></span><b></b>';d.children[0].textContent=p.nome+(p.descrizione?' ('+p.descrizione+')':'');d.children[1].textContent=p.prezzo;tbody.append(d);
      /* testo copiato: "Piatto (€ 6,00)"; le sezioni staccate da una riga vuota e tra == (es. "== Primi ==") */
      if(p.gap)d.classList.add('gap');
      if((fixed||p.gap)&&out.length&&out[out.length-1]!=='')out.push('');
      out.push(p.nome+(p.descrizione?' ('+p.descrizione+')':'')+(p.prezzo?' ('+p.prezzo+')':''))})});
  if(!secs.length){tbody.innerHTML='<div class="wait">Nella foto non ho trovato testo leggibile.</div>'}
  TXT=out.join('\n').trim();document.getElementById('tnote').textContent=note;document.getElementById('tcopy').hidden=!TXT}
let tessP=null;function tesseract(){if(!tessP)tessP=new Promise((ok,ko)=>{const sc=document.createElement('script');sc.src='https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js';sc.onload=()=>ok(window.Tesseract);sc.onerror=()=>{tessP=null;ko(new Error('rete'))};document.head.append(sc)});return tessP}
function openText(){const i=cur,s=DATA.shops[i],r=DATA.results[i],job=++tjob;tdlg.dataset.i=i;
  document.getElementById('tname').textContent=s.nome;document.getElementById('tsub').textContent=r.menu_date?'Menu di '+longDate(r.menu_date):'';
  TXT='';document.getElementById('tcopy').hidden=true;if(tdlg.hidden){tdlg.hidden=false;tpPlace()}tbody.scrollTop=0;
  if(!r.image&&(r.sections||[]).length){showText(cleanSections(r.sections),'Testo pubblicato dal locale.');return}
  if(!r.image){showText([],'');tbody.innerHTML='<div class="wait">Per questo locale non c\'è ancora un menu da leggere.</div>';return}
  if(r.testo){showText(linesToSections(applyRules(r.testo,s.testo)),'Testo letto automaticamente dalla foto: può contenere errori.');return}
  tbody.innerHTML='<div class="wait">Sto leggendo la foto del menu…<progress max="1" value="0"></progress></div>';document.getElementById('tnote').textContent='La prima volta può volerci qualche secondo.';
  const bar=tbody.querySelector('progress');
  tesseract().then(T=>T.recognize(new URL(imgUrl(r),location.href).href,'ita',{logger:m=>{if(job===tjob&&bar&&m.status==='recognizing text')bar.value=m.progress}}))
    .then(res=>{if(job!==tjob)return;const t=(res&&res.data&&res.data.text)||'';r.testo=t;showText(linesToSections(applyRules(t,s.testo)),'Testo letto automaticamente dalla foto: può contenere errori.')})
    .catch(()=>{if(job!==tjob)return;tbody.innerHTML='<div class="wait">Non sono riuscito a leggere la foto (serve la connessione a internet). Riprova più tardi.</div>';document.getElementById('tnote').textContent=''})}
/* la finestra del testo resta sopra la foto e si può SPOSTARE (trascinando la testata) e
   RIDIMENSIONARE (angolo in basso a destra), per confrontare testo e originale; la foto sotto si
   può ancora ingrandire. Cambiando locale (‹ › o dito) il testo segue il nuovo locale.
   Posizione e misure sono ricordate su questo dispositivo. */
const TP={};try{Object.assign(TP,JSON.parse(localStorage.getItem('menuTesto')||'{}'))}catch(e){}
function tpPlace(){const W=document.documentElement.clientWidth,H=innerHeight;
  const w=Math.max(220,Math.min(TP.w||Math.min(440,W-16),W-8)),h=Math.max(160,Math.min(TP.h||Math.round(H*.45),H-8));
  const wide=W>=900;/* prima volta: su PC a destra della scheda, sul telefono in basso sopra la barra */
  const x=Math.max(0,Math.min(TP.x!=null?TP.x:wide?W-w-16:Math.round((W-w)/2),W-w)),y=Math.max(0,Math.min(TP.y!=null?TP.y:wide?Math.round((H-h)/2):H-h-96,H-h));
  Object.assign(tdlg.style,{left:x+'px',top:y+'px',width:w+'px',height:h+'px'})}
function tpSave(){const r=tdlg.getBoundingClientRect();Object.assign(TP,{x:Math.round(r.left),y:Math.round(r.top),w:Math.round(r.width),h:Math.round(r.height)});try{localStorage.setItem('menuTesto',JSON.stringify(TP))}catch(e){}}
function tpDrag(handle,move){let sx=0,sy=0,r0=null;
  handle.addEventListener('pointerdown',e=>{if(e.target.closest('button'))return;sx=e.clientX;sy=e.clientY;r0=tdlg.getBoundingClientRect();handle.setPointerCapture(e.pointerId);e.preventDefault();e.stopPropagation()});
  handle.addEventListener('pointermove',e=>{if(!r0)return;move(r0,e.clientX-sx,e.clientY-sy)});
  ['pointerup','pointercancel'].forEach(t=>handle.addEventListener(t,()=>{if(!r0)return;r0=null;tpSave()}))}
tpDrag(tdlg.querySelector('.th'),(r,dx,dy)=>{const W=document.documentElement.clientWidth,H=innerHeight;
  tdlg.style.left=Math.max(0,Math.min(r.left+dx,W-r.width))+'px';tdlg.style.top=Math.max(0,Math.min(r.top+dy,H-r.height))+'px'});
tpDrag(tdlg.querySelector('.tgrip'),(r,dx,dy)=>{const W=document.documentElement.clientWidth,H=innerHeight;
  tdlg.style.width=Math.max(220,Math.min(r.width+dx,W-r.left))+'px';tdlg.style.height=Math.max(160,Math.min(r.height+dy,H-r.top))+'px'});
['touchstart','touchmove','touchend'].forEach(t=>tdlg.addEventListener(t,e=>e.stopPropagation(),{passive:true}));
window.addEventListener('resize',()=>{if(!tdlg.hidden)tpPlace()});
function closeText(){tdlg.hidden=true;tjob++}
document.getElementById('notes').onclick=()=>{if(!tdlg.hidden&&tdlg.dataset.i==String(cur))closeText();else openText()};
document.getElementById('tclose').onclick=closeText;
dlg.addEventListener('close',closeText);
dlg.addEventListener('cancel',e=>{if(!tdlg.hidden){e.preventDefault();closeText()}});  /* ESC: prima chiude il testo */
/* righi lunghi del testo copiato: a capo tra le parole entro "testo_larghezza" caratteri (locali.json >
   impostazioni, predefinito 50), preferendo dopo una virgola nella seconda metà del rigo; il prezzo
   "(€ 8,00)" e i titoli "== Primi ==" non vengono mai spezzati */
function wrapLine(line){const W=Math.max(20,DATA.testo_larghezza||50);if(line.length<=W||/^==/.test(line))return line;
  let rest=line.replace(/\((€)\s/g,'($1\u00a0'),out=[];
  while(rest.length>W){let cut=rest.lastIndexOf(', ',W-1);cut=cut>=W/2?cut+1:rest.lastIndexOf(' ',W);if(cut<=0)cut=rest.indexOf(' ',W);if(cut<=0)break;
    out.push(rest.slice(0,cut).trim());rest=rest.slice(cut).trim()}
  /* il prezzo non resta mai da solo sull'ultimo rigo: va a capo con l'ultima parola */
  if(out.length&&/^\(€\u00a0[\d.,]+\)$/.test(rest)){const prev=out.pop(),i=prev.lastIndexOf(' ');if(i>0){out.push(prev.slice(0,i));rest=prev.slice(i+1)+' '+rest}else rest=prev+' '+rest}
  out.push(rest);return out.join('\n').replace(/\u00a0/g,' ')}
document.getElementById('tcopy').onclick=()=>{const b=document.getElementById('tcopy'),done=()=>{b.textContent='Copiato';setTimeout(()=>{b.textContent='Copia testo'},1500)};
  /* in testa al testo copiato: nome del locale, "Menu di domenica 11 ottobre" e una riga di "=" */
  const sub=document.getElementById('tsub').textContent.trim(),head=[document.getElementById('tname').textContent.trim()].concat(sub?[sub]:[]).concat(['='.repeat(30)]).join('\n');
  const full=head+'\n\n'+TXT.split('\n').map(wrapLine).join('\n');
  if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(full).then(done).catch(()=>selectAll());else selectAll();
  function selectAll(){const rg=document.createRange();rg.selectNodeContents(tbody);const sl=getSelection();sl.removeAllRanges();sl.addRange(rg)}};

window.addEventListener('hashchange',()=>{TOWN=decodeURIComponent(location.hash.slice(1))||'Tutti';if(location.href.endsWith('#'))history.replaceState(null,'',location.pathname+location.search);if(dlg.open)dlg.close();refresh();window.scrollTo(0,0)});
/* tocco sulla data o sul pulsante ↻: ricarica la pagina dal server, senza cache */
const hardReload=()=>{const u=new URL(location.href);u.searchParams.set('r',Date.now());location.replace(u.href)};
document.getElementById('day').onclick=hardReload;document.getElementById('reload').onclick=hardReload;
let loaded=Date.now();document.addEventListener('visibilitychange',()=>{if(document.visibilityState!=='visible')return;if(Date.now()-loaded>300000){location.reload();return}if(isoToday()!==TODAY)refresh()});

/* ---------- musica: tocco sul logo (se Menu.mp3 c'è). Il riquadro si può trascinare;
   tocco sul tempo = barra per spostarsi nel brano ---------- */
const SONG='@@SONG@@';let audio=null;const PLAY='<svg viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>',PAUSE='<svg viewBox="0 0 24 24"><path d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>';
function player(){let p=document.getElementById('player');if(p)return p;p=document.createElement('div');p.id='player';p.hidden=true;
  p.innerHTML='<button type="button" class="pp" aria-label="Pausa"></button><span class="grip" title="Trascina per spostare"><b>Menu</b><span class="tm">0:00 / 0:00</span></span><button type="button" class="px" aria-label="Chiudi">✕</button><div class="seek"><input type="range" min="0" max="0" step="0.1" value="0" aria-label="Posizione"></div>';
  document.body.append(p);const pp=p.querySelector('.pp');const show=()=>{const on=audio&&!audio.paused;pp.innerHTML=on?PAUSE:PLAY;pp.setAttribute('aria-label',on?'Pausa':'Riproduci')};
  audio=new Audio(SONG);audio.preload='auto';['play','pause','ended'].forEach(e=>audio.addEventListener(e,show));
  const tm=p.querySelector('.tm'),mmss=x=>{x=Math.floor(isFinite(x)?x:0);return Math.floor(x/60)+':'+String(x%60).padStart(2,'0')},sk=p.querySelector('.seek input');let seeking=false;
  const tick=()=>{tm.textContent=mmss(audio.currentTime)+' / '+mmss(audio.duration);if(isFinite(audio.duration))sk.max=audio.duration;if(!seeking)sk.value=audio.currentTime};
  sk.addEventListener('input',()=>{seeking=true;audio.currentTime=+sk.value;tm.textContent=mmss(+sk.value)+' / '+mmss(audio.duration)});sk.addEventListener('change',()=>{seeking=false});
  ['timeupdate','loadedmetadata','durationchange','seeked'].forEach(e=>audio.addEventListener(e,tick));
  pp.onclick=()=>{if(audio.paused){if(!audio.ended)audio.currentTime=Math.max(0,audio.currentTime-2);audio.play().catch(()=>{})}else audio.pause()};
  let dx=0,dy=0,drag=false,sx=0,sy=0,onTime=false;
  p.addEventListener('pointerdown',e=>{if(e.target.closest('button,input'))return;const r=p.getBoundingClientRect();if(!p.classList.contains('moved')){p.classList.add('moved');p.style.left=r.left+'px';p.style.top=r.top+'px';p.style.bottom='auto'}
    drag=true;sx=e.clientX;sy=e.clientY;onTime=!!e.target.closest('.tm');p.classList.add('drag');dx=e.clientX-r.left;dy=e.clientY-r.top;p.setPointerCapture(e.pointerId);e.preventDefault()});
  p.addEventListener('pointermove',e=>{if(!drag)return;const W=document.documentElement.clientWidth,H=innerHeight;p.style.left=Math.min(Math.max(0,e.clientX-dx),W-p.offsetWidth)+'px';p.style.top=Math.min(Math.max(0,e.clientY-dy),H-p.offsetHeight)+'px'});
  ['pointerup','pointercancel'].forEach(t=>p.addEventListener(t,e=>{if(!drag)return;drag=false;p.classList.remove('drag');if(t==='pointerup'&&onTime&&Math.abs(e.clientX-sx)<6&&Math.abs(e.clientY-sy)<6){p.classList.toggle('big');tick()}}));
  p.querySelector('.px').onclick=()=>{audio.pause();audio.currentTime=0;p.hidden=true};show();return p}
document.getElementById('brand').onclick=()=>{if(!SONG)return;const p=player();p.hidden=false;audio.currentTime=audio.ended?0:audio.currentTime;audio.play().catch(()=>{})};
if(SONG)document.getElementById('brand').title='Ascolta';

refresh();

/* ---------- Solo amministratore (?v=57): click di oggi accanto a ogni locale e riga "Info" con il
   totale; un tocco su "Info" apre la tabella Rosticceria / Oggi / Mese / Anno / Tutto.
   I numeri arrivano da Registro_click.gs (?azione=statistiche). L'ultimo risultato è conservato sul
   dispositivo e mostrato subito, poi aggiornato appena arriva quello nuovo. ---------- */
if(ADMIN&&DATA.log){const info=document.createElement('button');info.type='button';info.className='infocard';info.innerHTML='<span class="total">–</span><span><b>Info</b><small class="visits">Click e visite</small></span>';document.getElementById('towns').prepend(info);
const sd=document.createElement('dialog');sd.id='stats';sd.innerHTML='<div class="modal-head"><h2>Clic per rosticceria</h2><button type="button" class="x" aria-label="Chiudi">✕</button></div><div class="statwrap"><table><thead><tr><th data-k="nome">Rosticceria</th><th data-k="oggi">Oggi</th><th data-k="mese">Mese</th><th data-k="anno">Anno</th><th data-k="tutto">Tutto</th></tr></thead><tbody></tbody><tfoot></tfoot></table><p class="statnote"></p><div class="charts"></div></div>';document.body.append(sd);
sd.querySelector('.x').onclick=()=>sd.close();
/* ordine della tabella: alfabetico all'apertura; clic su un titolo = crescente per quella colonna,
   un altro clic sullo stesso titolo = decrescente; alla chiusura si torna all'ordine alfabetico */
const SRT={k:null,d:1};sd.querySelectorAll('th[data-k]').forEach(th=>{th.onclick=()=>{if(SRT.k===th.dataset.k&&SRT.d===1)SRT.d=-1;else{SRT.k=th.dataset.k;SRT.d=1}renderStats()}});
sd.addEventListener('close',()=>{SRT.k=null;SRT.d=1;renderStats()});sd.addEventListener('click',e=>{if(e.target===sd)sd.close()});
let ST=null,loading=false;try{ST=JSON.parse(localStorage.getItem('menuStats')||'null')}catch(e){}
const P=['oggi','mese','anno','tutto'],today=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Europe/Rome'});
function rowOf(d,n){const ns=[n].concat((DATA.shops.find(s=>s.nome===n)||{}).nomi_precedenti||[]);const z={};P.forEach(k=>z[k]=0);ns.forEach(x=>{const r=(d.righe||{})[x]||{};P.forEach(k=>z[k]+=r[k]||0)});if(d.data!==today()){z.oggi=0}return z}
function cell(t,v){const c=document.createElement(t);c.textContent=v;return c}
renderStats=function(){const tw=document.getElementById('towns');if(tw.firstChild!==info)tw.prepend(info);if(!ST)return;
  document.querySelectorAll('.card').forEach(card=>{const b=card.querySelector('.count');b.textContent=rowOf(ST,DATA.shops[+card.dataset.index].nome).oggi;b.hidden=false});
  const ab=new Intl.Collator('it',{sensitivity:'base'}).compare;const names=DATA.shops.map(s=>s.nome).sort(ab),old=DATA.shops.flatMap(s=>s.nomi_precedenti||[]);Object.keys(ST.righe||{}).forEach(n=>{if(!names.includes(n)&&!old.includes(n))names.push(n)});const tot={oggi:0,mese:0,anno:0,tutto:0};
  if(SRT.k)names.sort((a,b)=>(SRT.k==='nome'?ab(a,b):(rowOf(ST,a)[SRT.k]-rowOf(ST,b)[SRT.k]))*SRT.d||ab(a,b));
  sd.querySelectorAll('th[data-k]').forEach(th=>{th.dataset.dir=th.dataset.k===SRT.k?(SRT.d===1?'▲':'▼'):''});
  const tb=sd.querySelector('tbody');tb.innerHTML='';names.forEach(n=>{const z=rowOf(ST,n);const tr=document.createElement('tr');tr.append(cell('td',n));P.forEach(k=>{tot[k]+=z[k];tr.append(cell('td',z[k]))});tb.append(tr)});
  const tf=sd.querySelector('tfoot');tf.innerHTML='';const tr=document.createElement('tr');tr.append(cell('td','Totale'));P.forEach(k=>tr.append(cell('td',tot[k])));tf.append(tr);
  info.querySelector('.total').textContent=tot.oggi;const V=ST.visite&&ST.data===today()?ST.visite:(ST.visite?{oggi:0,mese:ST.visite.mese,anno:ST.visite.anno,tutto:ST.visite.tutto}:null);
  sd.querySelector('.statnote').textContent=(V?'Visite alla pagina: oggi '+V.oggi+' · mese '+V.mese+' · anno '+V.anno+' · tutto '+V.tutto+'. ':'')+(loading?'Aggiornamento in corso… ':'')+(ST.ora?'Dati delle '+ST.ora:'');
  drawCharts();
  info.querySelector('.visits').textContent=(tot.oggi===1?'1 click oggi':tot.oggi+' click oggi')+(V?' · '+V.oggi+(V.oggi===1?' visita':' visite'):'')}
/* Istogrammi orizzontali "Distribuzione settimanale" (Lun-Dom) e "Distribuzione oraria" (ore 01-24:
   l'ora "24" è la fascia 00:00-00:59) delle visite alla pagina, in percentuale sul totale. Barra piena
   = 50% (giorni) o 30% (ore), come nel vecchio sito Rosticcerie. Dati da Registro_click.gs. */
function drawCharts(){const box=sd.querySelector('.charts');if(!box)return;
  if(!ST||!Array.isArray(ST.settimana)||!Array.isArray(ST.ore)){box.innerHTML='<p class="wait">Per i grafici per giorno e per ora va aggiornato Registro_click.gs (vedi LEGGIMI.txt).</p>';return}
  const chart=(title,labels,values,full)=>{const tot=values.reduce((a,b)=>a+(b||0),0)||1;const c=document.createElement('div');c.className='chart';
    const h=document.createElement('h3');h.textContent=title;c.append(h);
    labels.forEach((l,i)=>{const pct=Math.round((values[i]||0)/tot*100);const r=document.createElement('div');r.className='row';r.title=(values[i]||0)+' visite';
      r.innerHTML='<span class="lab"></span><div class="track"><div class="fill"></div></div><span class="pct"></span>';
      r.children[0].textContent=l;r.querySelector('.fill').style.width=Math.min(pct/full*100,100)+'%';r.children[2].textContent=pct+'%';c.append(r)});
    return c};
  const w=ST.settimana,o=ST.ore;box.innerHTML='';
  box.append(chart('Distribuzione settimanale',['Lun.','Mar.','Mer.','Gio.','Ven.','Sab.','Dom.'],[1,2,3,4,5,6,0].map(i=>w[i]),50));
  box.append(chart('Distribuzione oraria',Array.from({length:24},(_,k)=>String(k+1).padStart(2,'0')),Array.from({length:24},(_,k)=>o[(k+1)%24]),30))}
function loadStats(){if(loading)return;loading=true;renderStats();fetch(DATA.log+'?azione=statistiche&t='+Date.now(),{cache:'no-store'}).then(r=>r.json()).then(d=>{if(!d||!d.righe)return;d.ora=new Date().toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit'});ST=d;try{localStorage.setItem('menuStats',JSON.stringify(d))}catch(e){}}).catch(()=>{}).finally(()=>{loading=false;renderStats()})}
info.onclick=()=>{renderStats();sd.showModal();loadStats()};
renderStats();loadStats();setInterval(loadStats,60000);document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')loadStats()})}
</script>
<!-- Proposta "Aggiungi alla schermata Home": compare SOLO se il collegamento non c'è già.
     Le istruzioni sono immagini (icone/home-ios.jpg, icone/home-android.jpg, ricavate da icone/Home.jpg,
     e icone/home-pc.jpg per il PC, con la stessa grafica: carattere Aptos, icone prese dalle altre due).
     Android: se Chrome può installare l'app compare anche il bottone a un tocco; "beforeinstallprompt"
     arriva solo se Menu non è installato, e getInstalledRelatedApps lo conferma.
     iPhone: Safari non può sapere se l'icona c'è già: c'è il bottone "Ce l'ho già sulla Home".
     Mai quando la pagina è aperta dall'icona sulla Home (display-mode standalone), mai su PC.
     Il bottone "+ Home" in alto apre la stessa guida quando si vuole (iPhone: solo iPhone; Android: solo
     Android, con il bottone a un tocco se possibile; PC: tutte e due); è nascosto se si è già nella app.
     PC Windows (Chrome o Edge): in cima alla guida c'è "Installa Menu sul PC" che, con un clic, installa
     Menu come app con la sua icona sul desktop e nel menu Start (come le icone della Home dei cellulari);
     se il browser non lo permette (es. Firefox, o già installata) ci sono le istruzioni a parole. -->
<style>
#aiutoHome{position:fixed;left:10px;right:10px;bottom:calc(10px + env(safe-area-inset-bottom));z-index:9999;max-width:560px;margin:0 auto;
  background:#fff;color:#111;border:2px solid var(--accent);border-radius:16px;box-shadow:0 10px 34px rgba(0,0,0,.35);
  padding:12px;font:16px/1.4 "Atkinson Hyperlegible",system-ui,sans-serif;display:none;max-height:calc(100vh - 40px);overflow:auto}
#aiutoHome.attivo{display:block}
#aiutoHome .t{font-weight:800;font-size:17px;margin:0 36px 8px 2px;display:flex;align-items:center;gap:10px}
#aiutoHome .t img{width:34px;height:34px;border-radius:9px}
#aiutoHome .guida{display:block;width:100%;height:auto;border-radius:8px}
#aiutoHome .x{position:absolute;top:6px;right:8px;background:none;border:0;font-size:28px;line-height:1;color:#555;cursor:pointer;padding:4px 8px}
#aiutoHome .ok{margin:0 0 10px;width:100%;padding:13px;border:0;border-radius:10px;background:var(--accent);color:#fff;font:inherit;font-weight:700;cursor:pointer}
#aiutoHome .st{margin:12px 2px 6px;font-weight:800;font-size:16px}
#aiutoHome .st:first-child{margin-top:0}
#aiutoHome .pc{margin:0 2px 4px;font-size:15px}
#aiutoHome .gia{margin-top:10px;width:100%;padding:11px;border:1.5px solid #bbb;border-radius:10px;background:#f4f6f1;color:#111;font:inherit;font-weight:700;cursor:pointer}
</style>
<div id="aiutoHome" role="dialog" aria-label="Aggiungi alla schermata Home">
  <button class="x" aria-label="Chiudi" onclick="aiutoHomeChiudi()">×</button>
  <div class="t"><img src="icone/icona-180.png?v=@@IV@@" alt="">Metti "Menu" sulla Home o sul desktop</div>
  <div id="aiutoHomeTesto"></div>
  <button class="gia" onclick="aiutoHomeChiudi()">✔︎ Ce l'ho già sulla Home</button>
</div>
<script>
(function(){
  var CH='menu_aiutoHome_chiuso',ua=navigator.userAgent||'';
  var ios=/iPhone|iPad|iPod/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
  var android=/Android/i.test(ua);
  var suHome=(window.matchMedia&&matchMedia('(display-mode: standalone)').matches)||navigator.standalone===true;
  var box=document.getElementById('aiutoHome'),txt=document.getElementById('aiutoHomeTesto');
  window.aiutoHomeChiudi=function(){box.classList.remove('attivo');try{localStorage.setItem(CH,'1')}catch(e){}};
  var guida=function(q){return '<img class="guida" src="icone/home-'+q+'.jpg?v=@@IV@@" alt="Come aggiungere Menu alla schermata Home">'};
  var mostrato=false,rich=null;
  /* contenuto della guida: solo la parte del proprio telefono; sul PC tutte e due */
  var riempi=function(){
    if(ios){txt.innerHTML=guida('ios');return}
    if(android){txt.innerHTML=(rich?'<button class="ok" id="aiutoHomeOk">📲 Aggiungi alla schermata Home</button>':'')+guida('android');
      if(rich)document.getElementById('aiutoHomeOk').onclick=function(){rich.prompt();rich.userChoice.then(function(s){if(s.outcome==='accepted')aiutoHomeChiudi()})};return}
    txt.innerHTML='<div class="st">Questo computer</div>'+(rich?'<button class="ok" id="aiutoHomePc">💻 Installa Menu sul PC</button>':'')
      +guida('pc')
      +'<div class="st">iPhone</div>'+guida('ios')+'<div class="st">Android</div>'+guida('android');
    if(rich)document.getElementById('aiutoHomePc').onclick=function(){rich.prompt();rich.userChoice.then(function(s){if(s.outcome==='accepted'){rich=null;aiutoHomeChiudi()}})}};
  /* bottone "+ Home" in alto: apre la guida in qualunque momento */
  window.aiutoHomeApri=function(){mostrato=true;riempi();box.classList.add('attivo');box.scrollTop=0};
  if(suHome){var hb=document.getElementById('homeBtn');if(hb)hb.style.display='none';try{localStorage.setItem(CH,'1')}catch(e){}return}
  var chiuso=false;try{chiuso=localStorage.getItem(CH)==='1'}catch(e){}
  /* PC: la richiesta di installazione (Chrome/Edge) si tiene da parte per il bottone "Installa Menu sul PC" */
  if(!(ios||android)){window.addEventListener('beforeinstallprompt',function(ev){ev.preventDefault();rich=ev;if(box.classList.contains('attivo'))riempi()});
    window.addEventListener('appinstalled',function(){rich=null;aiutoHomeChiudi()})}
  /* Android: la richiesta di installazione si tiene sempre da parte, per il bottone "+ Home" */
  if(android&&chiuso)window.addEventListener('beforeinstallprompt',function(ev){ev.preventDefault();rich=ev});
  if(chiuso||!(ios||android))return;
  if(ios){setTimeout(function(){if(!mostrato){mostrato=true;riempi();box.classList.add('attivo')}},2500);return}
  /* Android */
  var mostra=function(){if(mostrato)return;mostrato=true;riempi();box.classList.add('attivo')};
  /* già installato? (Chrome lo sa; in WhatsApp & C. la domanda non è possibile) */
  var installato=navigator.getInstalledRelatedApps?navigator.getInstalledRelatedApps().then(function(a){return !!(a&&a.length)}).catch(function(){return false}):Promise.resolve(false);
  window.addEventListener('beforeinstallprompt',function(ev){ev.preventDefault();rich=ev;installato.then(function(si){if(!si)mostra()})});
  window.addEventListener('appinstalled',function(){aiutoHomeChiudi()});
  /* Chrome che NON propone l'installazione di solito vuol dire "già installata": allora si mostra la
     guida solo dove Chrome non può dirlo (browser interno di WhatsApp/Facebook) */
  setTimeout(function(){if(rich||mostrato)return;
    if(/; wv\)|WhatsApp|FBAN|FBAV|Instagram/.test(ua))mostra()},4000);
})();
</script>
</body></html>
'''


def generate_html(settings: dict[str, Any], shops: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
    """Scrive la pagina del sito (Menu.html sul PC, index.html e admin.html per GitHub Pages).

    La pagina è costruita nel telefono a partire dai dati (DATA): elenco, Comuni, scheda del menu
    e numeri dell'amministratore. Qui si preparano solo i dati e le versioni dei file."""
    order = display_order(shops, results)
    shops, results = [shops[i] for i in order], [results[i] for i in order]
    logos = make_shop_logos(shops)
    public_shops = [{**{key: shop.get(key, "") for key in ("nome", "telefono", "indirizzo", "url")},
                     # indirizzo da mostrare nella scheda: "Via ... numero - Comune"
                     "indirizzo_breve": short_address(shop),
                     "comune": shop_town(shop),
                     # orario medio di pubblicazione per il cartello IN ATTESA ("" se non c'è ancora)
                     "ora_media": usual_time(shop),
                     # miniatura del logo (icone/logo-<id>.jpg?v=...): vuota se il locale non ha logo
                     "logo": logos.get(shop["id"], ""),
                     # regole per il pulsante "Testo" (vedi LEGGIMI.txt > Regole del testo)
                     "testo": shop.get("testo", {}),
                     # nomi usati prima di un cambio di nome: i loro click restano sommati al locale
                     "nomi_precedenti": shop.get("nomi_precedenti", [])} for shop in shops]
    # niente orari di controllo nella pagina: se i menu non cambiano la pagina resta identica
    # e la pubblicazione automatica non crea un nuovo invio a ogni giro
    public_results = [{key: value for key, value in result.items() if key != "checked_at"} for result in results]
    # versione di ogni foto = impronta del suo contenuto: se il menu cambia ma il file ha lo stesso
    # nome (es. menu/eclettico.jpg riscaricato più pulito), l'indirizzo cambia e browser e
    # telefoni non mostrano la copia vecchia rimasta in memoria
    for shop, item in zip(shops, public_results):
        picture = ROOT / item["image"] if item.get("image") else None
        if picture and picture.is_file():
            item["v"] = file_hash(picture)[:10]
            # testo letto nella foto (OCR di Windows o, per i menu scritti a mano, lettura IA sul PC;
            # già in memoria in dati/ocr.json): lo mostra il pulsante "Testo" (taccuino) della scheda,
            # tagliato secondo le regole "testo" del locale in locali.json, e lo usa la ricerca di
            # Putignano Utile. Se manca, il telefono prova a leggerlo da sé (non per i menu a mano).
            text = menu_photo_text(picture, shop)
            if text:
                item["testo"] = text
    version = hashlib.sha1(json.dumps(public_results, sort_keys=True).encode()).hexdigest()[:10]
    # ora dell'ultimo aggiornamento pubblicato ("aggiornato alle 09:43"): cambia solo quando cambia
    # il contenuto, così un giro senza novità non crea una nuova pubblicazione
    stamp = read_json(PUBLISHED_AT, {})
    if stamp.get("v") != version or stamp.get("data") != date.today().isoformat() or not stamp.get("ora"):
        stamp = {"v": version, "data": date.today().isoformat(), "ora": datetime.now().strftime("%H:%M")}
        save_json(PUBLISHED_AT, stamp)
    payload = json.dumps({"shops": public_shops, "results": public_results, "v": version,
                          "titolo": settings.get("titolo", "Menu - {data}"),
                          "ora": stamp["ora"], "data": stamp["data"],
                          # pulsante "Testo" (taccuino): false = solo amministratore (in prova)
                          "testo_per_tutti": bool(settings.get("testo_per_tutti", False)),
                          # correzioni di parole lette male dall'OCR, valide per tutti i locali
                          "correzioni_ocr": settings.get("correzioni_ocr", []),
                          # testo copiato: righi più lunghi di così vanno a capo (predefinito 50)
                          "testo_larghezza": settings.get("testo_larghezza", 50),
                          "log": settings.get("registro_click_url", ""),
                          # visite alla pagina (foglio "Visite"): solo dopo aver aggiornato Registro_click.gs
                          "visite": bool(settings.get("registra_visite", False)),
                          # invio come richiesta GET "immagine" (funziona anche nei browser interni di
                          # Facebook/Instagram): solo con Registro_click.gs aggiornato (azione=registra)
                          "logGet": bool(settings.get("registro_get", False))}, ensure_ascii=False).replace("</", "<\\/")
    days = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
    today = date.today()
    today_text = f"{days[today.weekday()]} {today.day} {list(MONTHS)[today.month - 1]}"
    iv = write_manifest()  # versione delle icone: cambia quando cambia il logo
    # versione del logo del titolo (sua impronta): se cambia, browser e telefoni scaricano quello nuovo
    tv = file_hash(ICONS / TITLE_LOGO)[:10] if (ICONS / TITLE_LOGO).exists() else iv
    # musica del logo: la sua impronta nell'indirizzo fa scaricare la nuova quando il file cambia
    song = f"{SONG}?v={file_hash(ROOT / SONG)[:10]}" if (ROOT / SONG).is_file() else ""
    document = PAGE_TEMPLATE
    # @@PAYLOAD@@ per ultimo: i dati (nomi, menu) non vengono mai toccati dalle altre sostituzioni
    for key, value in (("@@WEB_URL@@", WEB_URL), ("@@IV@@", iv), ("@@TV@@", tv), ("@@TITLE_LOGO@@", TITLE_LOGO),
                       ("@@SONG@@", song), ("@@FB_URL@@", f"https://www.facebook.com/{FACEBOOK_PAGE}"), ("@@TITLE@@", html.escape(today_text)), ("@@PAYLOAD@@", payload)):
        document = document.replace(key, value)
    OUTPUT.write_text(document, encoding="utf-8")
    WEB_PAGE.write_text(document, encoding="utf-8")
    ADMIN_PAGE.write_text(document, encoding="utf-8")


def make_icons(force: bool = False) -> bool:
    """Ricava le icone dell'app (e il logo del titolo) da loghi/Logo-Menu.jpg se il logo è più
    recente delle icone.

    Restituisce True se le icone sono state rigenerate."""
    if not APP_LOGO.exists():
        return False
    newest = ICONS / "icona-512.png"
    if not force and newest.exists() and (ICONS / TITLE_LOGO).exists() \
            and newest.stat().st_mtime >= APP_LOGO.stat().st_mtime:
        return False
    try:
        from PIL import Image
    except ImportError:
        print("Icone non aggiornate: manca Pillow (pip install pillow).")
        return False
    ICONS.mkdir(exist_ok=True)
    with Image.open(APP_LOGO) as logo:
        logo = logo.convert("RGB")
        side = min(logo.size)
        left, top = (logo.width - side) // 2, (logo.height - side) // 2
        square = logo.crop((left, top, left + side, top + side))
        for name, size in ICON_SIZES.items():
            square.resize((size, size), Image.LANCZOS).save(ICONS / name, optimize=True)
        # logo del titolo: si toglie il bordo bianco (resta un piccolo margine) e si tiene alto 200 px
        from PIL import ImageChops
        background = Image.new("RGB", logo.size, logo.getpixel((2, 2)))
        box = ImageChops.difference(logo, background).convert("L").point(lambda v: 255 if v > 28 else 0).getbbox()
        if box:
            pad = int(max(box[2] - box[0], box[3] - box[1]) * 0.06)
            box = (max(0, box[0] - pad), max(0, box[1] - pad), min(logo.width, box[2] + pad), min(logo.height, box[3] + pad))
            title = logo.crop(box)
        else:
            title = logo
        title.thumbnail((600, 300), Image.LANCZOS)  # nitido anche grande sugli schermi Retina
        title.save(ICONS / TITLE_LOGO, optimize=True)
    print(f"Icone dell'app e logo del titolo rigenerati da loghi/{APP_LOGO.name}")
    return True


LOGO_SIDE = 160  # pixel della miniatura (mostrata a 64 px: nitida anche sugli schermi Retina)


def shop_logo_source(shop: dict[str, Any]) -> Path | None:
    """Logo del locale: il file indicato in locali.json ("logo": "fantasia.jpg", cercato nella
    cartella loghi), altrimenti
    loghi/<id>.jpg|.jpeg|.png|.webp. None se non c'è."""
    if shop.get("logo"):
        name = Path(shop["logo"])
        for path in ((name,) if name.is_absolute() else (LOGOS / name, ROOT / name)):
            if path.is_file():
                return path
    for extension in (".jpg", ".jpeg", ".png", ".webp"):
        path = LOGOS / f"{shop['id']}{extension}"
        if path.is_file():
            return path
    return None


def short_address(shop: dict) -> str:
    """Indirizzo mostrato nella scheda: solo via e numero, un trattino e il Comune
    (es. "Via Nicola Losavio 10 - Putignano", "Via Mazzini 28 - Castellana"). In locali.json
    resta l'indirizzo completo (con CAP e provincia), che serve a Google Maps."""
    address = (shop.get("indirizzo") or "").strip()
    street = re.split(r"\s*,\s*|\s+-\s+", address, maxsplit=1)[0].strip()
    town = shop_town(shop)
    return f"{street} - {town}" if street and town else street


def shop_town(shop: dict) -> str:
    """Comune mostrato in alto a destra nel riquadro: campo "comune" di locali.json;
    se manca viene ricavato dall'indirizzo ("..., 70017 Putignano (BA)" oppure "... - Noci")."""
    town = (shop.get("comune") or "").strip()
    if town:
        return town
    address = (shop.get("indirizzo") or "").strip()
    match = re.search(r"\b\d{5}\s+([^,(]+?)\s*(?:\(|,|$)", address)
    if match:
        return match.group(1).strip()
    if " - " in address:
        return address.rsplit(" - ", 1)[1].strip()
    return ""


def full_address(shop: dict) -> str:
    """Indirizzo completo del locale (campo "indirizzo" di locali.json, es. "Via Nicola Losavio 10,
    70017 Putignano (BA)") mostrato nei PDF e nei cartelli CHIUSO / IN ATTESA; se manca, il Comune."""
    return (shop.get("indirizzo") or "").strip() or shop_town(shop)


def sign_address(draw, x: float, y: float, address: str, width: int) -> None:
    """Indirizzo sotto il nome nei cartelli CHIUSO / IN ATTESA (centrato in x, dall'alto in y):
    su una riga se ci sta (carattere da 44 a 36), altrimenti su due righe spezzate alla prima
    virgola ("Via Estramurale a Levante 11" / "70017 Putignano (BA)"). Restituisce il riquadro
    occupato (per il link alla mappa nel PDF)."""
    color = (110, 110, 110)
    for size in range(44, 35, -2):
        font = video_font(size)
        if draw.textlength(address, font=font) <= width:
            draw.text((x, y), address, font=font, fill=color, anchor="mt")
            return draw.textbbox((x, y), address, font=font, anchor="mt")
    first, _, second = address.partition(",")
    lines = [first.strip(), second.strip()] if second.strip() else [address]
    boxes = []
    for number, line in enumerate(lines):
        font, line = video_fit_text(draw, line, 38, False, width)
        draw.text((x, y + number * 48), line, font=font, fill=color, anchor="mt")
        boxes.append(draw.textbbox((x, y + number * 48), line, font=font, anchor="mt"))
    return (min(b[0] for b in boxes), boxes[0][1], max(b[2] for b in boxes), boxes[-1][3])


def maps_link(name: str, address: str) -> str:
    """Link dell'indirizzo nei PDF: pagina mappa.html del sito dei PDF, che apre Apple Maps su
    iPhone/iPad/Mac e Google Maps su tutti gli altri (Android, Windows...). Vedi MAP_PAGE_HTML."""
    from urllib.parse import quote
    query = ", ".join(part for part in (re.sub(r"\s*\(.*?\)", "", name or "").strip(), (address or "").strip()) if part)
    return f"{pdf_site()[0]}mappa.html?q={quote(query)}"


def source_link(shop: dict) -> str:
    """Pagina da cui si prende il menu del locale (Facebook, Instagram o sito): la prima fonte
    online attiva di locali.json con un "url", altrimenti il campo "url" del locale. Nei PDF è il
    link del LOGO (pagina del menu e cartelli CHIUSO / IN ATTESA)."""
    for source in shop.get("fonti", []):
        if source.get("attiva", True) and source.get("tipo") not in ("cartella", "immagine") and source.get("url"):
            return source["url"]
    return (shop.get("url") or "").strip()


def tel_link(phone: str) -> str:
    """"tel:0804054139" dal numero scritto in locali.json ("080-405.41.39"): solo cifre e +."""
    first = re.split(r"\s*(?:/|,|;|\bo\b)\s*", (phone or "").strip())[0]
    digits = re.sub(r"[^+\d]", "", first)
    return f"tel:{digits}" if digits else ""


def add_link(image, box, uri: str, tip: str = "") -> None:
    """Ricorda sull'immagine una zona cliccabile (x0, y0, x1, y1 in pixel) da mettere nel PDF.
    tip = fumetto mostrato passandoci sopra con il mouse (se manca lo sceglie pdf_link_tip)."""
    if uri and box:
        box = tuple(round(v) for v in box)
        image.info.setdefault("links", []).append((box, uri))
        if tip:
            image.info.setdefault("tips", {})[f"{box}|{uri}"] = tip


def pdf_link_tip(uri: str) -> str:
    """Fumetto PREDEFINITO di una zona cliccabile del PDF, ricavato dal link (07/11/2026): vale per
    tutte le zone senza un fumetto scelto (logo, nome, indirizzo, telefono, farmacia...)."""
    from urllib.parse import urlparse
    page = re.fullmatch(r"#pagina=(\d+)", uri)
    if page:
        return "Torna alla prima pagina" if page.group(1) == "1" else f"Vai alla pagina {page.group(1)}"
    if uri.startswith("tel:"):
        return f"Chiama il numero {uri[4:]}"
    if "mappa.html" in uri:
        return "Apri la mappa con l'indirizzo"
    if uri == SHORT_URL or "menurosticcerie" in uri.lower() and "tinyurl" in uri.lower():
        return "Apri l'app Menu con tutti i menu di oggi"
    host = urlparse(uri).netloc.lower()
    if "facebook" in host:
        return "Apri la pagina Facebook da cui è preso il menu"
    if "instagram" in host:
        return "Apri la pagina Instagram da cui è preso il menu"
    if uri.lower().endswith(".pdf"):
        return "Apri il PDF"
    return f"Apri il sito {host.removeprefix('www.')}" if host else "Apri il collegamento"


def pdf_string(text: str) -> str:
    """Testo per il PDF in UTF-16 (accenti e simboli sempre giusti in ogni visualizzatore)."""
    return "<FEFF" + text.encode("utf-16-be").hex().upper() + ">"


def app_link(image, draw, xy, text: str, font, anchor: str) -> None:
    """Scrive in grigio la riga con "tinyurl.com/menurosticcerie" e la rende cliccabile nel PDF:
    toccandola si apre l'app Menu (SHORT_URL). Usata in TUTTE le pagine dei PDF (menu, cartelli
    CHIUSO e IN ATTESA); nella prima pagina di menu.pdf il link lo mette summary_a4_page."""
    draw.text(xy, text, font=font, fill=(130, 130, 130), anchor=anchor)
    add_link(image, draw.textbbox(xy, text, font=font, anchor=anchor), SHORT_URL)


def union_box(*boxes):
    """Rettangolo che contiene tutti i rettangoli dati (x0, y0, x1, y1)."""
    boxes = [b for b in boxes if b]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def move_links(links, scale: float, dx: float, dy: float):
    """Zone cliccabili di un'immagine rimpicciolita (scale) e incollata in (dx, dy)."""
    return [((x0 * scale + dx, y0 * scale + dy, x1 * scale + dx, y1 * scale + dy), uri)
            for (x0, y0, x1, y1), uri in links]


PDF_JPEG_QUALITY = 72  # qualità JPEG delle pagine nei PDF: 72 = file circa metà di 92, testo ancora nitido


def save_pdf(images, target: Path, dpi: int = 150) -> None:
    """PDF con una pagina per immagine (JPEG) e i link cliccabili ricordati con add_link
    (indirizzo -> mappa, telefono -> chiamata, tinyurl.com/menurosticcerie -> app). Un link
    "#pagina=N" è INTERNO: porta all'inizio della pagina N dello stesso PDF (pulsanti della prima
    pagina di menu.pdf). Scritto a mano, senza librerie in più: Pillow salva i PDF ma non sa
    mettere i link.
    FUMETTI (07/11/2026): sopra ogni link c'è anche un pulsante INVISIBILE del modulo PDF (campo
    /Btn con /TU) con la stessa azione: i visualizzatori per computer (Acrobat, Edge, Firefox,
    Chrome) mostrano il fumetto solo sui pulsanti, non sui link semplici. Sotto resta il link
    normale, per i visualizzatori che i pulsanti non li gestiscono (molti cellulari).
    Oggetti: 1 catalogo, 2 pagine, poi 3 per pagina (immagine, contenuto, pagina: la pagina N è
    l'oggetto 3*N+5), infine i pulsanti, numerati dopo l'ultima pagina."""
    import io
    images = list(images)
    objects: list[bytes] = []
    kids = []
    widgets: list[bytes] = []
    first_widget = 3 + 3 * len(images)
    for image in images:
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=PDF_JPEG_QUALITY, optimize=True)
        jpeg = buffer.getvalue()
        w, h = image.width * 72 / dpi, image.height * 72 / dpi
        k = 72 / dpi
        annots = []
        tips = image.info.get("tips", {})
        this_page = len(objects) + 5  # numero dell'oggetto pagina che si sta scrivendo
        for (x0, y0, x1, y1), uri in image.info.get("links", []):
            safe = uri.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            # zona da toccare alta almeno 28 punti: col dito sul cellulare una riga di testo piccola
            # (l'indirizzo) altrimenti è difficile da prendere
            bottom, top = h - y1 * k - 4, h - y0 * k + 4
            if top - bottom < 28:
                bottom, top = (bottom + top) / 2 - 14, (bottom + top) / 2 + 14
            target_page = re.fullmatch(r"#pagina=(\d+)", uri)
            if target_page:  # link INTERNO: salta all'inizio della pagina N (1 = prima) di questo PDF
                number = int(target_page.group(1)) - 1
                if not 0 <= number < len(images):
                    continue  # pagina che in questo PDF non c'è (es. PDF del singolo locale)
                # gli oggetti di ogni pagina sono 3 (immagine, contenuto, pagina): la pagina N è l'oggetto 3*N+5
                destination = f"[{3 * number + 5} 0 R /XYZ 0 {images[number].height * 72 / dpi:.2f} null]"
                action = f"/Dest {destination}"
                button_action = f"/A << /Type /Action /S /GoTo /D {destination} >>"
            else:
                action = f"/A << /Type /Action /S /URI /URI ({safe}) >>"
                button_action = action
            rect = f"[{x0 * k - 4:.1f} {bottom:.1f} {x1 * k + 4:.1f} {top:.1f}]"
            tip = pdf_string(tips.get(f"{(x0, y0, x1, y1)}|{uri}") or pdf_link_tip(uri))
            # SOLO il link (07/11/2026, 12:15): i pulsanti invisibili con fumetto messi sopra
            # bloccavano il clic in Chrome/Edge (regressione), quindi tolti. Il fumetto resta nel
            # link come /Contents (lo mostrano solo alcuni visualizzatori)
            annots.append(f"<< /Type /Annot /Subtype /Link /Border [0 0 0] /F 4 /Rect {rect} {action} /Contents {tip} >>")
        image_id, content_id, page_id = len(objects) + 3, len(objects) + 4, len(objects) + 5
        objects.append(f"<< /Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
                       f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg)} >>\nstream\n"
                       .encode() + jpeg + b"\nendstream")
        content = f"q {w:.2f} 0 0 {h:.2f} 0 0 cm /Im0 Do Q".encode()
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.2f} {h:.2f}] /Contents {content_id} 0 R "
                       f"/Resources << /XObject << /Im0 {image_id} 0 R >> >> /Annots [{' '.join(annots)}] >>".encode())
        kids.append(f"{page_id} 0 R")
    fields = " ".join(f"{first_widget + number} 0 R" for number in range(len(widgets)))
    catalog = f"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [{fields}] >> >>" if widgets \
        else "<< /Type /Catalog /Pages 2 0 R >>"
    objects = [catalog.encode(),
               f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()] + objects + widgets
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    # 09/11/2026: se il PDF è aperto in un altro programma (visualizzatore PDF, anteprima di
    # Esplora risorse) Windows lo blocca: si riprova per circa 15 secondi prima di arrendersi
    for attempt in range(16):
        try:
            target.write_bytes(bytes(out))
            break
        except PermissionError:
            if attempt == 15:
                raise PermissionError(f"{target.name} è aperto in un altro programma: chiudilo e riprova")
            time.sleep(1)


# pagina del sito dei PDF aperta toccando un indirizzo: Apple Maps su iPhone/iPad/Mac, Google Maps altrove
MAP_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Mappa</title>
<style>a{display:block;margin:14px 0;padding:14px;border-radius:12px;background:#2e7d32;color:#fff;
text-align:center;text-decoration:none;font-weight:700}a.g{background:#1565c0}</style></head>
<body style="font:18px system-ui,sans-serif;margin:1.5em;max-width:480px"><p id="t"></p>
<a id="ap" href="#">Apri in Mappe (Apple)</a><a id="go" class="g" href="#">Apri in Google Maps</a><script>
var q=new URLSearchParams(location.search).get('q')||'';
var apple=/iPhone|iPad|iPod|Macintosh/.test(navigator.userAgent);
var ap='https://maps.apple.com/?q='+encodeURIComponent(q),go='https://www.google.com/maps/search/?api=1&query='+encodeURIComponent(q);
document.getElementById('t').textContent=q;document.getElementById('ap').href=ap;document.getElementById('go').href=go;
// su iPhone le app (Mappe) si aprono solo col tocco: restano i due pulsanti; altrove si va subito a Google Maps
if(!apple)location.replace(go);
</script></body></html>
"""


def make_shop_logos(shops: list[dict[str, Any]]) -> dict[str, str]:
    """Miniature quadrate dei loghi in icone/logo-<id>.jpg (leggere: pochi KB l'una), rifatte
    solo quando il logo cambia. Il logo intero viene centrato nel quadrato (non tagliato), con
    il colore del bordo del logo come sfondo. Restituisce {id: "icone/logo-<id>.jpg?v=..."}."""
    logos: dict[str, str] = {}
    try:
        from PIL import Image
    except ImportError:
        print("Loghi non aggiornati: manca Pillow (pip install pillow).")
        Image = None
    ICONS.mkdir(exist_ok=True)
    for shop in shops:
        source = shop_logo_source(shop)
        target = ICONS / f"logo-{shop['id']}.jpg"
        if source and Image and (not target.exists() or target.stat().st_mtime < source.stat().st_mtime):
            try:
                with Image.open(source) as picture:
                    picture = picture.convert("RGBA")
                    flat = Image.new("RGB", picture.size, "white")
                    flat.paste(picture, mask=picture.split()[3])
                    side = max(flat.size)
                    square = Image.new("RGB", (side, side), flat.getpixel((0, 0)))
                    square.paste(flat, ((side - flat.width) // 2, (side - flat.height) // 2))
                    square.resize((LOGO_SIDE, LOGO_SIDE), Image.LANCZOS).save(target, quality=88, optimize=True)
            except Exception as error:
                print(f"  {shop['nome']} - logo non leggibile ({source.name}): {error}")
        if target.exists():
            logos[shop["id"]] = f"icone/{target.name}?v={file_hash(target)[:8]}"
    return logos


def publish() -> None:
    """Invia a GitHub (repository Menu) la pagina e i menu correnti.

    Prima di inviare scarica le eventuali modifiche fatte sul sito di GitHub
    (es. un logo caricato dal browser). In caso di conflitto prevale il PC."""
    import subprocess

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def commit() -> None:
        git("add", "-A")
        if git("status", "--porcelain").stdout.strip():
            git("commit", "-m", f"Menu {datetime.now():%Y-%m-%d %H:%M}")

    if not (ROOT / ".git").exists():
        print("Pubblicazione saltata: la cartella non è ancora collegata a GitHub (vedi LEGGIMI.txt).")
        return
    commit()
    pulled = git("pull", "--rebase", "-X", "theirs")
    if pulled.returncode != 0:
        git("rebase", "--abort")
        print("Pubblicazione NON riuscita (download da GitHub):\n" + (pulled.stderr or pulled.stdout).strip())
        return
    if make_icons():  # il logo può essere arrivato da GitHub
        commit()
    # quanti invii locali non sono ancora su GitHub (non dipende dalla lingua di git)
    ahead = git("rev-list", "--count", "origin/main..HEAD").stdout.strip()
    if ahead == "0":
        print("Pubblicazione: nessuna modifica da inviare.")
        return
    pushed = git("push", "-u", "origin", "main")
    if pushed.returncode != 0:
        print("Pubblicazione NON riuscita:\n" + pushed.stderr.strip())
    else:
        print(f"Pubblicato: {WEB_URL}")


def add_shop(config: dict[str, Any]) -> None:
    print("\nNuova rosticceria (INVIO lascia vuoto)")
    name = input("Nome: ").strip()
    if not name:
        raise SystemExit("Nome obbligatorio.")
    shop_id = slugify(input(f"Identificativo [{slugify(name)}]: ").strip() or name)
    shop = {
        "id": shop_id,
        "nome": name,
        "telefono": input("Telefono: ").strip(),
        "indirizzo": input("Indirizzo: ").strip(),
        "comune": input("Comune (mostrato in alto a destra nel riquadro): ").strip(),
        "url": input("Pagina Facebook, Instagram o sito: ").strip(),
        "logo": "",
        "fonti": [{"tipo": "cartella", "attiva": True}],
    }
    config.setdefault("locali", []).append(shop)
    (INPUT / shop_id).mkdir(parents=True, exist_ok=True)
    save_json(CONFIG, config)
    print(f"Creato ingresso/{shop_id}. Inserisci lì una foto del menu e rilancia Menu.py.")


AUTO_LOG = DATA / "automatico.log"
AUTO_LOCK = DATA / "automatico.lock"

# Misura dei tempi: nel registro, dopo ogni fase, una riga "  [tempo] <fase>: N s (ore hh:mm:ss)"
# (rientrata: il Monitor non la confonde con le righe che legge). Serve a vedere quale fase rallenta
# il giro; non cambia niente del funzionamento. TIMER = inizio della fase in corso e del giro.
TIMER = {"fase": time.time(), "giro": time.time()}


def tick(label: str, total: bool = False) -> None:
    """Scrive quanto è durata la fase appena finita (o tutto il giro, con total=True)."""
    now = time.time()
    seconds = now - TIMER["giro" if total else "fase"]
    print(f"  [tempo] {label}: {seconds:.0f} s (ore {datetime.now():%H:%M:%S})")
    TIMER["fase"] = now


def schedule_plan(settings: dict[str, Any]) -> dict[str, Any]:
    """Orari del controllo automatico, da locali.json > impostazioni > automatico:
    {"dalle": "08:00", "alle": "20:00", "ogni_minuti": 30} (questi sono anche i valori predefiniti)."""
    window = settings.get("automatico", {})
    every = window.get("ogni_minuti", 30)
    try:
        every = max(5, int(every))
    except (TypeError, ValueError):
        every = 30
    return {"dalle": window.get("dalle", "08:00"), "alle": window.get("alle", "20:00"), "ogni_minuti": every}


def in_time_window(settings: dict[str, Any]) -> bool:
    """True se adesso è dentro la fascia "automatico" di locali.json (predefinita 08:00-20:00)."""
    plan = schedule_plan(settings)
    now = datetime.now().strftime("%H:%M")
    return plan["dalle"] <= now <= plan["alle"]


def create_schedule(settings: dict[str, Any]) -> bool:
    """Crea (o ricrea) l'attività "Menu" di Windows con gli orari di locali.json: ogni giorno dalle
    "dalle" alle "alle" (compresa), ogni "ogni_minuti" minuti a orari fissi (es. 08:00, 08:30 ...
    20:00). Lancia "pythonw Menu.py --automatico" senza aprire finestre. Gli orari applicati sono
    ricordati in dati/pianificazione.json. Usata da --pianifica, Pianifica.bat, dal pulsante
    Pianifica del Monitor e, da sola, quando gli orari in locali.json cambiano."""
    if sys.platform != "win32":
        print("Pianificazione: solo su Windows.")
        return False
    import subprocess
    plan = schedule_plan(settings)
    start = datetime.strptime(plan["dalle"], "%H:%M")
    end = datetime.strptime(plan["alle"], "%H:%M")
    span = int((end - start).total_seconds() // 60)
    if span < 0:
        span += 24 * 60  # fascia che passa la mezzanotte (es. 22:00-02:00)
    span += 1  # un minuto in più: anche il giro delle "alle" (es. 20:00) viene eseguito
    exe = Path(sys.executable).with_name("pythonw.exe")
    exe = exe if exe.exists() else Path(sys.executable)
    # Creata da XML (non dalle opzioni rapide di schtasks) per fissare le impostazioni che
    # bloccavano l'avvio: niente stop/rifiuto su batteria, recupero se il PC era spento alle 08:00.
    xml_file = DATA / "menu_attivita.xml"
    DATA.mkdir(exist_ok=True)
    arguments = html.escape(f'"{ROOT / "Menu.py"}" --automatico', quote=False)
    start_at = f"{date.today().isoformat()}T{plan['dalle']}:00"
    xml = f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start_at}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      <Repetition>
        <Interval>PT{plan['ogni_minuti']}M</Interval>
        <Duration>PT{span // 60}H{span % 60}M</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <WakeToRun>true</WakeToRun>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <AllowHardTerminate>true</AllowHardTerminate>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <ExecutionTimeLimit>PT72H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{html.escape(str(exe))}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{html.escape(str(ROOT))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>'''
    xml_file.write_text(xml, encoding="utf-16")
    done = subprocess.run(["schtasks", "/Create", "/F", "/TN", "Menu", "/XML", str(xml_file)],
                          capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0:
        print("Pianificazione NON riuscita: " + (done.stderr or done.stdout).strip())
        return False
    # Seconda attività, separata dal controllo delle rosticcerie: parte ogni ora alle hh:15,
    # anche di notte, e richiama soltanto la rassegna delle notizie.
    news_xml_file = DATA / "notizie_attivita.xml"
    news_arguments = html.escape(f'"{ROOT / "Menu.py"}" --notizie-auto', quote=False)
    news_xml = xml.replace(start_at, f"{date.today().isoformat()}T00:15:00", 1)
    news_xml = news_xml.replace(f"<Interval>PT{plan['ogni_minuti']}M</Interval>",
                                "<Interval>PT60M</Interval>", 1)
    news_xml = re.sub(r"<Duration>PT[^<]+</Duration>", "<Duration>PT23H1M</Duration>", news_xml, count=1)
    news_xml = news_xml.replace(arguments, news_arguments, 1)
    news_xml_file.write_text(news_xml, encoding="utf-16")
    news_done = subprocess.run(["schtasks", "/Create", "/F", "/TN", "Menu Notizie", "/XML", str(news_xml_file)],
                               capture_output=True, text=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if news_done.returncode != 0:
        print("Pianificazione notizie NON riuscita: " + (news_done.stderr or news_done.stdout).strip())
        return False
    save_json(SCHEDULE_STATE, {**plan, "versione": SCHEDULE_VERSION})
    print(f"Pianificazione attiva: menu ogni {plan['ogni_minuti']} minuti dalle {plan['dalle']} alle "
          f"{plan['alle']}; notizie ogni ora alle hh:15.")
    return True


SCHEDULE_VERSION = 4  # v4: attività separata "Menu Notizie", ogni ora alle hh:15


def task_exists() -> bool:
    """True se le attività "Menu" e "Menu Notizie" esistono in Utilità di pianificazione."""
    import subprocess
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return all(subprocess.run(["schtasks", "/Query", "/TN", name], capture_output=True, text=True,
                              creationflags=flags).returncode == 0 for name in ("Menu", "Menu Notizie"))


def ensure_schedule(settings: dict[str, Any]) -> None:
    """Ricrea l'attività di Windows se: gli orari in locali.json sono cambiati, la versione delle
    impostazioni è diversa, oppure l'attività non esiste più (cancellata o rimossa da Windows)."""
    if sys.platform != "win32":
        return
    wanted = {**schedule_plan(settings), "versione": SCHEDULE_VERSION}
    if read_json(SCHEDULE_STATE, {}) != wanted or not task_exists():
        create_schedule(settings)


def start_auto_log() -> None:
    """In modalità automatica (pythonw, senza finestra) scrive i messaggi in dati/automatico.log."""
    DATA.mkdir(exist_ok=True)
    if AUTO_LOG.exists() and AUTO_LOG.stat().st_size > 500_000:  # tiene il log piccolo
        lines = AUTO_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]
        AUTO_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    stream = AUTO_LOG.open("a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = stream
    print(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} ===")


def kill_previous_run() -> None:
    """Chiude un giro precedente rimasto bloccato (con il suo browser e le sue finestre)."""
    try:
        pid = int(AUTO_LOCK.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    if pid == os.getpid() or sys.platform != "win32":
        return
    import subprocess
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(f"Chiuso un controllo precedente rimasto bloccato (processo {pid}).")
    AUTO_LOCK.unlink(missing_ok=True)


def lock_owner_alive(lock: Path) -> bool:
    """True se il programma che ha creato il file di blocco (numero di processo scritto dentro)
    è ancora in esecuzione. Se la finestra del controllo è stata chiusa a metà, il blocco resta
    sul disco ma il processo non c'è più: quel blocco va ignorato e cancellato."""
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p,
                                                  ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return kernel.GetLastError() == 5  # accesso negato: il processo esiste
    try:
        code = ctypes.c_ulong()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # 259 = ancora attivo
            return False
        name = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return "python" in name.value.lower()  # numero riusato da un altro programma: non conta
        return True
    finally:
        kernel.CloseHandle(handle)


def take_lock(max_wait_minutes: int = 20) -> bool:
    """Evita due esecuzioni contemporanee (giro automatico e giro manuale).

    Se un altro giro è in corso aspetta che finisca (al massimo max_wait_minutes), così
    l'orario fisso del controllo automatico viene rispettato anche dopo un controllo
    manuale. Un blocco più vecchio di 30 minuti è considerato abbandonato."""
    import time
    if AUTO_LOCK.exists() and not lock_owner_alive(AUTO_LOCK):
        AUTO_LOCK.unlink(missing_ok=True)  # giro precedente interrotto (finestra chiusa): blocco abbandonato
    if AUTO_LOCK.exists() and time.time() - AUTO_LOCK.stat().st_mtime >= 30 * 60:
        kill_previous_run()
    waited = False
    deadline = time.time() + max_wait_minutes * 60
    while AUTO_LOCK.exists() and lock_owner_alive(AUTO_LOCK) and time.time() - AUTO_LOCK.stat().st_mtime < 30 * 60:
        if time.time() > deadline:
            kill_previous_run()  # aspettato troppo: chiudo il giro bloccato e parto
            break
        if not waited:
            print("Un altro controllo è in corso: attendo che finisca...")
            waited = True
        time.sleep(5)
    AUTO_LOCK.write_text(str(os.getpid()), encoding="utf-8")
    return True


def menu_fingerprints(results: list[dict[str, Any]]) -> dict[str, str]:
    """Impronta del menu pubblicato per ogni locale (data + contenuto immagine o testo)."""
    prints = {}
    for result in results:
        image = ROOT / result["image"] if result.get("image") else None
        if not (image and image.exists()) and not result.get("sections"):
            continue  # nessun menu pubblicato per questo locale
        content = file_hash(image) if image and image.exists() else json.dumps(result.get("sections"), sort_keys=True)
        prints[result["id"]] = hashlib.sha1(f"{result.get('menu_date')}|{content}".encode()).hexdigest()
    return prints


BEEP_VOLUME = 0.5  # volume dei beep del PC (1 = pieno come il vecchio winsound.Beep, 0.5 = metà)


def beep_three_times() -> None:
    """Tre beep bassi a un secondo di distanza (solo Windows), a VOLUME DIMEZZATO.
    winsound.Beep non permette di scegliere il volume: il suono viene costruito qui come WAV
    (onda quadra a 250 Hz come il vecchio Beep, 0,4 s di suono e 0,6 s di pausa) e suonato da memoria."""
    try:
        import struct
        import winsound
    except ImportError:
        return
    rate, tone, pause, freq = 22050, 0.4, 0.6, 250
    peak = int(32767 * BEEP_VOLUME)
    samples = []
    for index in range(3):
        count = int(rate * tone)
        for k in range(count):
            edge = min(1.0, k / 200, (count - k) / 200)  # attacco e chiusura morbidi: niente "clic"
            samples.append(int(peak * edge * (1 if (k * freq * 2 // rate) % 2 == 0 else -1)))
        if index < 2:
            samples += [0] * int(rate * pause)
    data = struct.pack(f"<{len(samples)}h", *samples)
    wav = (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
           + b"data" + struct.pack("<I", len(data)) + data)
    try:
        winsound.PlaySound(wav, winsound.SND_MEMORY)
    except Exception:
        pass


PHONE_CONFIG = DATA / "notifica.json"  # {"bark": "https://api.day.app/CHIAVE"} - resta solo sul PC
# suono della notifica: trebeep-piano.caf = gli stessi tre beep di trebeep.caf a VOLUME DIMEZZATO
# (va caricato una volta nell'app Bark: Suoni > carica suono). Per tornare al vecchio: "trebeep".
PHONE_SOUND = "trebeep-piano"


def notify_phone(message: str) -> None:
    """Notifica sul cellulare con l'app Bark (iPhone): titolo "Menu", il testo delle novità e il
    suono "trebeep" (tre beep: basso, alto, basso; il file trebeep.caf va caricato
    una volta nell'app). Toccando la notifica si apre il sito. L'indirizzo con la chiave personale
    sta in dati/notifica.json, che non viene pubblicato su GitHub. Senza quel file non fa nulla."""
    base = str(read_json(PHONE_CONFIG, {}).get("bark", "")).strip().rstrip("/")
    if not base:
        return
    if not base.startswith("http"):
        base = f"https://api.day.app/{base}"  # basta anche la sola chiave
    payload = {"title": "Menu", "body": message, "sound": PHONE_SOUND, "group": "Menu", "url": WEB_URL}
    try:
        request = urllib.request.Request(base, data=json.dumps(payload).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
        print("  notifica inviata al cellulare")
    except Exception as exc:  # una notifica non riuscita non deve fermare il programma
        print(f"  notifica al cellulare non riuscita: {exc}")


OVERVIEW = DATA / "panorama"  # PDF creati dal pulsante "Panorama" del Monitor


def make_overview(config: dict[str, Any], browser: "BrowserCollector") -> Path:
    """Pulsante "Panorama" del Monitor: un solo PDF con, per ogni locale, la scheda come appare
    sul sito (a sinistra) e la fonte come appare adesso (a destra: post Facebook, storia
    Facebook/Instagram o sito del locale). Prima pagina: la pagina iniziale del sito."""
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont
    shops = config.get("locali", [])
    FACEBOOK_LOGIN.clear()
    FACEBOOK_LOGIN.update(find_facebook_login(shops, config.get("impostazioni", {})))
    states = {item.get("id"): item for item in read_json(STATE, {}).get("results", [])}
    width, height, margin = 1754, 1240, 40  # A4 orizzontale a 150 dpi

    def font(size: int) -> Any:
        for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
        return ImageFont.load_default()

    def paste(sheet: Any, data: bytes | None, box: tuple[int, int, int, int], empty: str) -> None:
        x0, y0, x1, y1 = box
        draw = ImageDraw.Draw(sheet)
        draw.rectangle(box, outline="#94a3b8", width=2)
        if not data:
            draw.text((x0 + 20, y0 + 20), empty, fill="#b91c1c", font=font(28))
            return
        picture = Image.open(BytesIO(data)).convert("RGB")
        picture.thumbnail((x1 - x0 - 8, y1 - y0 - 8))
        sheet.paste(picture, (x0 + (x1 - x0 - picture.width) // 2, y0 + (y1 - y0 - picture.height) // 2))

    site = (ROOT / "Menu.html").as_uri() + "?v=57"  # versione amministratore: le schede aperte NON contano come click
    pages = []
    browser.start({})
    page = browser.context.new_page()
    page.set_viewport_size({"width": 1100, "height": 1300})
    page.goto(site + "#Tutti", wait_until="load")
    page.wait_for_timeout(1500)
    cover = Image.new("RGB", (width, height), "white")
    ImageDraw.Draw(cover).text((margin, margin), f"Panorama menu - {datetime.now():%d/%m/%Y %H:%M}",
                               fill="#0f172a", font=font(44))
    paste(cover, page.screenshot(type="jpeg", quality=80, full_page=True),
          (margin, 120, width - margin, height - margin), "")
    pages.append(cover)
    shots: dict[str, bytes | None] = {}
    for shop in shops:
        try:
            # la pagina elenca i locali in un altro ordine (prima quelli aggiornati): la scheda si
            # cerca per NOME, e si fotografa solo quando il titolo mostra davvero quel locale
            found = page.evaluate("name => { const i = DATA.shops.findIndex(s => s.nome === name);"
                                  " if (i >= 0) openCard(i); return i; }", shop["nome"])
            if found < 0:
                raise RuntimeError("locale non presente nella pagina")
            page.wait_for_function("name => (document.querySelector('#name').textContent || '').startsWith(name)",
                                   arg=shop["nome"], timeout=5000)
            page.wait_for_timeout(1500)
            shots[shop["id"]] = page.locator("#detail .sheet").screenshot(type="jpeg", quality=80)
            page.evaluate("document.querySelector('#detail').close()")
        except Exception:
            shots[shop["id"]] = None
    page.close()
    today = date.today().isoformat()
    for index, shop in enumerate(shops, 1):
        print(f"[{index}/{len(shops)}] {shop['nome']}")
        source = next((with_facebook_login(item) for item in shop.get("fonti", [])
                       if item.get("attiva", True) and item.get("tipo") not in ("cartella", "immagine")
                       and item.get("url")), None)
        origin = browser.snapshot_source(shop, source) if source else None
        state = states.get(shop["id"], {})
        day = state.get("menu_date", "")
        sheet = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(sheet)
        colour = "#15803d" if day == today else "#c2410c"
        status = "menu di OGGI" if day == today else (f"ultimo menu del {day[8:10]}/{day[5:7]}" if day else "nessun menu")
        draw.rectangle((0, 0, 14, height), fill=colour)
        draw.text((margin, 24), f"{shop['nome']}  -  {shop.get('comune', '')}", fill="#0f172a", font=font(44))
        draw.text((margin, 84), f"{status}   (fonte: {state.get('source', '-')})", fill=colour, font=font(30))
        draw.text((margin, 130), "Sul sito", fill="#334155", font=font(26))
        draw.text((width // 2 + 10, 130), f"Fonte adesso: {source.get('nome', '') if source else '-'}  "
                  f"{(source or {}).get('url', '')[:70]}", fill="#334155", font=font(22))
        paste(sheet, shots.get(shop["id"]), (margin, 170, width // 2 - 10, height - margin), "scheda non disponibile")
        paste(sheet, origin, (width // 2 + 10, 170, width - margin, height - margin),
              "fonte non disponibile" if source else "nessuna fonte online")
        pages.append(sheet)
    OVERVIEW.mkdir(parents=True, exist_ok=True)
    target = OVERVIEW / f"Panorama_{datetime.now():%Y-%m-%d_%H%M}.pdf"
    pages[0].save(target, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    for old in sorted(OVERVIEW.glob("Panorama_*.pdf"))[:-10]:
        remove_file(old)  # si tengono solo le ultime 10
    return target


# ------------------------------------------------------------------------------------------------
# PAGINE DEI MENU PER I PDF: caratteri, loghi, cartelli CHIUSO / IN ATTESA (1080 x 1350).
# I nomi "video_..." sono rimasti dal vecchio video dei menu, tolto il 20/10/2026.
# ------------------------------------------------------------------------------------------------
VIDEO_W, VIDEO_H = 1080, 1350
VIDEO_BG, VIDEO_INK, VIDEO_MUTED = (18, 25, 21), (245, 242, 235), (170, 180, 172)


def video_font(size: int, bold: bool = False):
    """Carattere per le scritte dei PDF: Segoe UI su Windows, altrimenti DejaVu o quello di Pillow."""
    from PIL import ImageFont
    names = (["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else
             ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"])
    folders = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/usr/share/fonts/truetype/dejavu")]
    for name in names:
        for folder in folders:
            if (folder / name).is_file():
                return ImageFont.truetype(str(folder / name), size)
    return ImageFont.load_default()


def menu_lines(sections: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """Sezioni di un menu di testo (stato.json "sections" o archivio\\<id>\\*.json "sezioni") ->
    righe (testo, è un titolo di sezione) per photo_menu_text."""
    lines: list[tuple[str, bool]] = []
    for section in sections or []:
        title = section.get("titolo") or section.get("nome") or ""
        if title:
            lines.append((title, True))
        for dish in section.get("piatti", []):
            raw = (dish.get("nome") or "").strip()
            text = raw.lstrip("●•·-* ").strip()
            if text:
                # "PRIMI PIATTI", "MENÙ DI SABATO": intestazioni scritte come piatti (senza pallino)
                lines.append((text, raw == text and text.isupper() and len(text) <= 28))
    return lines


def video_shops(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Rosticcerie con il menu di oggi in ORDINE ALFABETICO (per i PDF):
    per ognuna nome, paese, logo e foto del menu o righe dei piatti."""
    shops = {shop["id"]: shop for shop in config.get("locali", [])}
    today = date.today().isoformat()
    towns: dict[str, int] = {}
    for shop in shops.values():
        towns[shop_town(shop)] = towns.get(shop_town(shop), 0) + 1
    found = []
    for item in read_json(STATE, {}).get("results", []):
        shop = shops.get(item.get("id"))
        if not shop or item.get("menu_date") != today:
            continue
        picture = ROOT / item["image"] if item.get("image") else None
        lines = menu_lines(item.get("sections") or [])  # (testo, è un titolo di sezione)
        if not (picture and picture.is_file()) and not lines:
            continue
        found.append({"id": shop["id"], "nome": shop.get("nome", ""), "comune": shop_town(shop),
                      "indirizzo": full_address(shop), "telefono": shop.get("telefono", ""),
                      "fonte_url": source_link(shop), "logo": shop_logo_source(shop),
                      "foto": picture if picture and picture.is_file() else None, "righe": lines})
    found.sort(key=lambda e: sort_key_name(e["nome"]))  # ordine alfabetico, come nell'app e nel PDF
    # per le prove: locali.json > impostazioni > riassunto > "solo_primi": 3 = solo le prime 3
    # rosticcerie nei PDF (togliere la riga per tornare a tutte)
    limit = int(config.get("impostazioni", {}).get("riassunto", {}).get("solo_primi", 0) or 0)
    if limit > 0:
        print(f"PROVA: solo le prime {limit} rosticcerie (impostazioni > riassunto > solo_primi)")
        found = found[:limit]
    return found


def video_rounded(image, radius: int):
    """Immagine con gli angoli arrotondati (maschera alfa)."""
    from PIL import Image, ImageDraw
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius, fill=255)
    image = image.convert("RGBA")
    image.putalpha(mask)
    return image


def video_fit_text(draw, text: str, font_size: int, bold: bool, width: int):
    """Carattere che fa stare il testo nella larghezza (rimpicciolisce fino a 60%), più il testo
    eventualmente accorciato con "…"."""
    size = font_size
    while size > font_size * 0.6:
        font = video_font(size, bold)
        if draw.textlength(text, font=font) <= width:
            return font, text
        size -= 2
    font = video_font(size, bold)
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return font, text + "…"


def video_logo(entry: dict[str, Any], side: int):
    """Logo quadrato su sfondo bianco con angoli arrotondati (o le iniziali se manca)."""
    from PIL import Image, ImageDraw
    square = Image.new("RGB", (side, side), "white")
    if entry["logo"]:
        try:
            with Image.open(entry["logo"]) as logo:
                logo = logo.convert("RGBA")
                inner = round(side * 0.9)
                scale = min(inner / logo.width, inner / logo.height)
                logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.LANCZOS)
                square.paste(logo, ((side - logo.width) // 2, (side - logo.height) // 2), logo)
        except Exception:
            entry = dict(entry, logo=None)
    if not entry["logo"]:
        initials = "".join(word[0] for word in entry["nome"].split()[:2]).upper()
        draw = ImageDraw.Draw(square)
        font = video_font(side // 3, bold=True)
        draw.text((side / 2, side / 2), initials, font=font, fill=VIDEO_BG, anchor="mm")
    return video_rounded(square, 28)


def wait_sign_image(shop: dict[str, Any]):
    """Cartello "IN ATTESA del menù di oggi" (1080x1350), uguale a quello disegnato dalla pagina
    (waitSign nel PAGE_TEMPLATE): per i locali aperti oggi il cui menu non c'è ancora."""
    from PIL import Image, ImageDraw
    today = date.today()
    width, height, color = 1080, 1350, (199, 122, 10)
    image = Image.new("RGB", (width, height), (255, 253, 247))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((40, 40, width - 40, height - 40), radius=48, outline=color, width=14)
    logo = video_logo({"logo": shop_logo_source(shop), "nome": shop.get("nome", "")}, 260).convert("RGBA")
    image.paste(logo, ((width - 260) // 2, 120), logo)
    add_link(image, ((width - 260) // 2, 120, (width + 260) // 2, 380), source_link(shop))  # logo -> fonte
    font, name = video_fit_text(draw, shop.get("nome", ""), 74, True, width - 160)
    draw.text((width / 2, 450), name, font=font, fill=(40, 40, 40), anchor="mt")
    box = sign_address(draw, width / 2, 540, full_address(shop), width - 160)
    if shop.get("indirizzo"):  # nome + indirizzo = una sola zona da toccare per la mappa
        add_link(image, union_box(draw.textbbox((width / 2, 450), name, font=font, anchor="mt"), box),
                 maps_link(shop.get("nome", ""), shop["indirizzo"]))
    when = f"{SUMMARY_WEEKDAYS[today.weekday()]} {today.day} {list(MONTHS)[today.month - 1]}"
    # 11/11/2026 (richieste di Nino): l'ORARIO MEDIO DI PUBBLICAZIONE (lo stesso della tabella "Chi
    # pubblica il menu") è l'informazione più importante del cartello: riquadro arancione pieno al
    # centro, etichetta piccola e ora molto grande in bianco, lontano dai margini. Tolto il rigo
    # "Appena pubblicato compare qui". Se l'orario non c'è ancora (locale nuovo): cartello senza riquadro.
    usual = usual_time(shop)
    if usual:
        draw.text((width / 2, 690), "IN ATTESA", font=video_font(120, bold=True), fill=color, anchor="mm")
        draw.text((width / 2, 790), f"del menù di oggi · {when}", font=video_font(42), fill=(90, 90, 90), anchor="mm")
        draw.rounded_rectangle((170, 860, width - 170, 1110), radius=40, fill=color)
        label_font, label = video_fit_text(draw, "Orario medio di pubblicazione", 40, True, width - 340 - 100)
        draw.text((width / 2, 915), label, font=label_font, fill=(255, 255, 255), anchor="mm")
        draw.text((width / 2, 1020), usual, font=video_font(150, bold=True), fill=(255, 255, 255), anchor="mm")
        phone_y = 1165
    else:
        draw.text((width / 2, 730), "IN ATTESA", font=video_font(150, bold=True), fill=color, anchor="mm")
        draw.text((width / 2, 850), "del menù di oggi", font=video_font(64, bold=True), fill=(40, 40, 40), anchor="mm")
        draw.text((width / 2, 935), when, font=video_font(46), fill=(90, 90, 90), anchor="mm")
        phone_y = 1060
    if shop.get("telefono"):
        text, small = f"Per ordinare: {shop['telefono']}", video_font(40)
        draw.text((width / 2, phone_y), text, font=small, fill=(90, 90, 90), anchor="mm")
        add_link(image, draw.textbbox((width / 2, phone_y), text, font=small, anchor="mm"), tel_link(shop["telefono"]))
    app_link(image, draw, (width / 2, height - 110), "tinyurl.com/menurosticcerie", video_font(34), "mm")
    return image


SIGN_TOP = 215          # 18/11/2026: cartelli CHIUSO / IN ATTESA nel foglio A4 da y=215 in giù (prima centrati, y=189)
SIGN_BUTTONS_Y = 135   # 18/11/2026: fila dei bottoni sopra i cartelli, sotto il giorno della settimana (prima y=80)


def all_shop_pages(config: dict[str, Any]) -> list[dict[str, Any]]:
    """TUTTI i locali di locali.json (prima chi ha pubblicato oggi, poi chi è in attesa, ciascun
    gruppo in ordine alfabetico, come nella prima pagina di menu.pdf), ognuno con la sua pagina di oggi:
    "menu" (il menu di oggi), "chiuso" (cartello CHIUSO del riposo settimanale) o "attesa"
    (cartello IN ATTESA: aperto oggi ma il menu non c'è ancora).
    Ogni elemento: {"entry", "tipo", "a4" (immagine A4 a 150 dpi, con i link per save_pdf)}."""
    from PIL import Image
    day = date.today()
    when = f"{SUMMARY_WEEKDAYS[day.weekday()]} {day.day} {list(MONTHS)[day.month - 1]} {day.year}"
    ready = {entry["id"]: entry for entry in video_shops(config)}
    shops = sorted(config.get("locali", []), key=lambda shop: sort_key_name(shop.get("nome", "")))
    limit = int(config.get("impostazioni", {}).get("riassunto", {}).get("solo_primi", 0) or 0)
    if limit > 0:
        shops = [shop for shop in shops if shop["id"] in ready][:limit]
    pages = []
    for number, shop in enumerate(shops, 1):
        entry = ready.get(shop["id"]) or {"id": shop["id"], "nome": shop.get("nome", ""), "comune": shop_town(shop),
                                          "indirizzo": full_address(shop), "telefono": shop.get("telefono", ""),
                                          "fonte_url": source_link(shop),
                                          "logo": shop_logo_source(shop), "foto": None, "righe": []}
        if entry.get("foto") and Path(entry["foto"]).stem.endswith("_riposo"):
            kind, sign = "chiuso", rest_day_sign_image(shop)
        elif shop["id"] in ready:
            kind, sign = "menu", None
        else:
            kind, sign = "attesa", wait_sign_image(shop)
            # 18/11/2026 (richiesta di Nino): a chi aspetta interessa PREVEDERE il menu di oggi. Se in
            # archivio c'è il menu dello stesso giorno della settimana scorsa, al posto del cartello
            # IN ATTESA si mostra QUEL menu, con in alto una fascia arancione: "Il menu di oggi è
            # previsto per le HH:MM" (orario medio) e "Qui sotto il menu di <giorno> scorso <data>".
            # Senza menu della settimana scorsa resta il cartello IN ATTESA.
            try:
                last_week = day - timedelta(days=7)
                path = archived_menu_on(str(shop["id"]), last_week)
                past = archived_entry(entry, path) if path else None
            except Exception as exc:
                past = None
                print(f"{shop.get('nome', '')}: menu della settimana scorsa non letto ({exc})")
            if past is not None:
                banner = last_week_banner(shop, last_week)
                menu = photo_menu(past)
                past_when = day_text(last_week)
                pages.append({"entry": past, "tipo": kind, "menu": menu, "quando": past_when, "banner": banner,
                              "a4": photo_page(past, menu, past_when, banner=banner)})
                continue
        if sign is not None:  # cartello: al centro della pagina A4
            links = sign.info.get("links", [])
            sign = sign.convert("RGB").resize((VIDEO_W, VIDEO_H), Image.LANCZOS)
            a4 = Image.new("RGB", (1240, 1754), "white")
            scale = min(1100 / sign.width, 1614 / sign.height)
            fitted = sign.resize((round(sign.width * scale), round(sign.height * scale)), Image.LANCZOS)
            # 18/11/2026 (richiesta di Nino): anche sui cartelli CHIUSO e IN ATTESA il giorno della
            # settimana in alto a destra, grande, con lo stesso carattere del telefono delle schede del
            # menu (grassetto 48). Il cartello scende un poco (dy almeno SIGN_TOP) per lasciare spazio
            # al giorno e, in menu.pdf, alla fila dei bottoni (pdf_buttons_page, y=SIGN_BUTTONS_Y)
            dx, dy = (1240 - fitted.width) // 2, max(SIGN_TOP, (1754 - fitted.height) // 2)
            a4.paste(fitted, (dx, dy))
            from PIL import ImageDraw
            ImageDraw.Draw(a4).text((1240 - 70, 70 + 44), SUMMARY_WEEKDAYS[day.weekday()],
                                    font=video_font(48, bold=True), fill=(40, 40, 40), anchor="rs")
            a4.info["links"] = move_links(links, scale * VIDEO_W / 1080, dx, dy)  # cartelli disegnati a 1080x1350
            pages.append({"entry": entry, "tipo": kind, "a4": a4})
            continue
        menu = photo_menu(entry)
        # "menu" e "quando" servono a pdf_buttons_page per rifare la pagina con i bottoni di menu.pdf
        pages.append({"entry": entry, "tipo": kind, "a4": photo_page(entry, menu, when), "menu": menu, "quando": when})
    # ORDINE DELLE SCHEDE (09/11/2026, richiesta di Nino): lo stesso della prima pagina di menu.pdf
    # (summary_data): prima, in ordine alfabetico, i locali che oggi hanno pubblicato (riquadri verdi,
    # compresi i cartelli CHIUSO), poi, sempre in ordine alfabetico, quelli ancora in attesa (arancioni).
    # Vale per menu.pdf, per il video (stesse pagine) e quindi per Reel e Storia.
    today = date.today().isoformat()
    published = {item.get("id") for item in read_json(STATE, {}).get("results", []) if item.get("menu_date") == today}
    waiting = lambda page: (page["entry"]["id"] not in published) if published else page["tipo"] == "attesa"
    pages.sort(key=lambda page: (waiting(page), sort_key_name(page["entry"].get("nome", ""))))
    return pages


# BOTTONI VERDI DELLE PAGINE DEI LOCALI IN menu.pdf (07/11/2026, richiesta di Nino)
# Sotto la linea della testata, rientrati nel rigo: (Inizio) primo foglio, (Fine) foglio delle
# notizie, (PDF) PDF del solo locale da stampare, (Mappa) Google Maps / Apple Maps sull'indirizzo,
# (Chiama) telefono del locale. SOLO in menu.pdf: il PDF del singolo locale (quello da stampare),
# il video, il Reel e ascolta.html restano senza bottoni (lì non si possono toccare).
PDF_BUTTON_GREEN = (46, 139, 87)
PDF_BUTTON_RED = (200, 40, 63)   # bottone "♥ Salva" (pagina del locale: Home/desktop, Condividi)


def pdf_buttons(entry: dict[str, Any], news_page: int) -> list[tuple[str, str, str]]:
    """I bottoni della pagina di un locale: (scritta, link, fumetto). Mappa e Chiama solo se in
    locali.json ci sono indirizzo e telefono, Origini solo se la fonte ha un indirizzo web.
    "#pagina=N" = salto interno a menu.pdf (vedi save_pdf)."""
    name = entry.get("nome", "")
    buttons = [("♥ Salva", shop_page_url(entry["id"]),  # 09/11/2026: pagina del locale (Home/desktop, Condividi)
                f"Metti {name} sul telefono o sul desktop, o condividilo"),
               ("Inizio", "#pagina=1", "Torna alla prima pagina"),
               ("Fine", f"#pagina={news_page}", "Vai alle ultime pagine: chi pubblica il menu, notizie, meteo e farmacia di turno"),
               ("PDF", f"{pdf_site()[0]}{entry['id']}.pdf",  # 18/11/2026: menu degli ultimi giorni
                f"Apri il PDF del solo menu di {name}, da stampare" if shop_pdf_days() == 1
                else f"Apri il PDF di {name} con i menu degli ultimi {shop_pdf_days()} giorni")]
    if entry.get("indirizzo"):
        buttons.append(("Mappa", maps_link(name, entry["indirizzo"]), f"Apri la mappa: {entry['indirizzo']}"))
    if tel_link(entry.get("telefono", "")):
        buttons.append(("Chiama", tel_link(entry["telefono"]), f"Chiama {name}: {entry['telefono']}"))
    source = (entry.get("fonte_url") or "").strip()
    if source.startswith("http"):  # 07/11/2026: pagina da cui il programma prende il menu
        buttons.append(("Origini", source, f"Apri la pagina da cui è preso il menu di {name}"))
    return buttons


def draw_pdf_buttons(image, draw, center: float, y: float, buttons: list[tuple[str, str, str]], k: float = 1.0) -> int:
    """Disegna in fila i bottoni verdi (pillole con scritta bianca), la fila CENTRATA su x=center
    (07/11/2026: centrati nel rigo), dall'alto in y, e li rende cliccabili nel PDF.
    Restituisce l'altezza della fila."""
    # "♥ ..." = bottone ROSSO con un cuore disegnato (il carattere ♥ manca in alcuni font)
    heart = lambda label: label.startswith("♥")
    text_of = lambda label: label[1:].strip() if heart(label) else label
    while True:  # 09/11/2026: se la fila non entra nella pagina, bottoni un po' più piccoli
        font = video_font(round(30 * k), bold=True)
        height, pad, gap = round(58 * k), round(30 * k), round(20 * k)
        widths = [draw.textlength(text_of(label), font=font) + 2 * pad + (round(height * .62) if heart(label) else 0)
                  for label, _, _ in buttons]
        total = sum(widths) + gap * (len(buttons) - 1)
        if total <= image.width - 80 or k <= 0.6:
            break
        k -= 0.05
    x = center - total / 2
    for (label, uri, tip), width in zip(buttons, widths):
        box = (x, y, x + width, y + height)
        draw.rounded_rectangle(box, radius=height // 2, fill=PDF_BUTTON_RED if heart(label) else PDF_BUTTON_GREEN)
        if heart(label):
            size = height * .42
            hx, hy = x + pad * .8 + size / 2, y + height / 2
            r = size / 4  # due cerchi e un triangolo
            draw.ellipse((hx - 2 * r, hy - 1.6 * r, hx, hy + .4 * r), fill="white")
            draw.ellipse((hx, hy - 1.6 * r, hx + 2 * r, hy + .4 * r), fill="white")
            draw.polygon([(hx - 1.93 * r, hy - .2 * r), (hx + 1.93 * r, hy - .2 * r), (hx, hy + 2 * r)], fill="white")
            draw.text((x + width / 2 + size * .45, y + height / 2), text_of(label), font=font, fill="white", anchor="mm")
        else:
            draw.text((x + width / 2, y + height / 2), label, font=font, fill="white", anchor="mm")
        add_link(image, box, uri, tip)
        x += width + gap
    return height


def pdf_buttons_page(page: dict[str, Any], news_page: int):
    """Pagina A4 del locale PER menu.pdf, con i bottoni verdi. Pagina del menu: rifatta con
    photo_page(buttons=...), che lascia sotto la linea della testata lo spazio per la fila
    (il menu scende un poco). Cartelli CHIUSO / IN ATTESA: fila nel margine bianco in alto."""
    buttons = pdf_buttons(page["entry"], news_page)
    if page.get("menu") is not None:
        return photo_page(page["entry"], page["menu"], page["quando"], buttons=buttons, banner=page.get("banner"))
    from PIL import ImageDraw
    a4 = page["a4"].copy()
    a4.info["links"] = list(page["a4"].info.get("links", []))
    a4.info["tips"] = dict(page["a4"].info.get("tips", {}))
    draw_pdf_buttons(a4, ImageDraw.Draw(a4), a4.width / 2, SIGN_BUTTONS_Y, buttons)  # sotto il giorno della settimana
    return a4


# ------------------------------------------------------------------------------------------------
# SITO DEI PDF (le foto singole dei menu per Facebook non si fanno più dal 20/10/2026)
# ------------------------------------------------------------------------------------------------
# PDF dei menu su un sito SENZA nome e cognome: l'organizzazione GitHub "menurosticcerie" con il
# repository "menurosticcerie.github.io" -> https://menurosticcerie.github.io/<id>.pdf
# (nome dell'organizzazione modificabile in locali.json > impostazioni > "sito_pdf").
# Copia locale del repository: cartella pdf-sito (fuori dal sito Menu, vedi .gitignore).
PDF_SITE_DIR = ROOT / "pdf-sito"


def pdf_site(settings: dict[str, Any] | None = None) -> tuple[str, str]:
    """(indirizzo del sito dei PDF, indirizzo git del repository)."""
    org = ((settings or read_json(CONFIG, {}).get("impostazioni", {})).get("sito_pdf") or "menurosticcerie").strip()
    return f"https://{org}.github.io/", f"https://github.com/{org}/{org}.github.io.git"


def progress(text: str) -> None:
    """Scritta di avanzamento (finestra e registro): righe non rientrate, quindi sempre visibili."""
    print(text)


def megabytes(value: float) -> str:
    """3355443 -> "3,2 MB" (con la virgola, come si scrive in italiano)."""
    return f"{value / 1048576:.1f} MB".replace(".", ",")


def bytes_to_send(branch: str) -> int:
    """Quanti byte (circa) git deve mandare a GitHub: dimensione dei file della nuova versione che
    GitHub non ha ancora (refs/remotes/origin/<branch>). Git non lo dice prima di inviare."""
    hide = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    base = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"], cwd=PDF_SITE_DIR,
                          capture_output=True, text=True, creationflags=hide).stdout.strip()
    listing = subprocess.run(["git", "rev-list", "--objects", branch] + (["--not", base] if base else []),
                             cwd=PDF_SITE_DIR, capture_output=True, text=True, creationflags=hide).stdout
    ids = "\n".join(line.split()[0] for line in listing.splitlines() if line.strip())
    if not ids:
        return 0
    sizes = subprocess.run(["git", "cat-file", "--batch-check=%(objectsize)"], cwd=PDF_SITE_DIR, input=ids + "\n",
                           capture_output=True, text=True, creationflags=hide).stdout
    return sum(int(n) for n in sizes.split() if n.isdigit())


# file già compressi: git non cerca le differenze dentro (-delta), così prepara l'invio molto prima
GIT_BINARY_ATTRIBUTES = "*.pdf -delta\n*.mp4 -delta\n*.mp3 -delta\n*.jpg -delta\n*.jpeg -delta\n*.png -delta\n"


# INVIO LENTO A GITHUB (11/11/2026). Dal registro: gli invii del sito dei PDF vanno O a piena velocità
# (600-2000 KB/s, 5-6 secondi) O bloccati intorno a 40 KB/s (1-5 minuti), senza vie di mezzo e senza
# legame con la grandezza: non è la linea, è il collegamento con GitHub in quel momento.
# 11/11/2026: provati i "modi" di invio (HTTP/1.1, pacchetto intero, solo IPv4). 18/11/2026: dalle 40
# prove registrate in dati\invio-github.json i modi NON cambiano niente (tutti e quattro sia veloci sia
# bloccati a ~40 KB/s, e i blocchi arrivano a gruppi di 1-2 ore): tolta la rotazione dei modi, si usa
# sempre il modo normale (l'unico in cui si vede davvero quanto è stato inviato).
# RIMEDIO DEL 18/11/2026 - SORVEGLIANZA DELL'INVIO E CAMBIO DI SERVER: mentre git invia, il programma
# misura la velocità sugli ultimi PUSH_WINDOW secondi; se dopo PUSH_GRACE secondi va sotto PUSH_SLOW_KB
# (cioè è nel "blocco" a ~40 KB/s) interrompe l'invio (su GitHub non cambia niente: l'invio vale solo
# se arriva intero) e lo rifà SUBITO con un ALTRO server di GitHub (github.com ha più indirizzi IP;
# git lo forza con http.curloptResolve, il certificato resta quello di github.com). Fino a PUSH_TRIES
# server diversi; l'ultimo tentativo va comunque fino in fondo. La velocità di ogni server è in
# dati\invio-github.json ("server"): la volta dopo si parte dal server andato più forte di recente.
# Così un invio bloccato costa ~15 secondi invece di 2-4 minuti.
PUSH_STATE = DATA / "invio-github.json"   # {"server": {ip: {"kb_s", "ora"}}, "prove": [{"ora", "server", "mb", "secondi", "kb_s", "esito"}]}
PUSH_SLOW_KB = 150                        # sotto questa velocità (KB/s) l'invio è "lento"
PUSH_GRACE = 12                           # secondi dall'inizio della scrittura prima di giudicare
PUSH_WINDOW = 6                           # secondi su cui si misura la velocità
PUSH_TRIES = 4                            # server provati al massimo (l'ultimo va fino in fondo)
GITHUB_HOST = "github.com"
# 18/11/2026 (07:55): server FISSO per tutti gli invii (Europa; quello andato meglio nelle prove).
# "" = quello dato dal DNS. Sorveglianza e cambio di server (sopra) restano nel codice ma non si usano.
PUSH_SERVER = "140.82.121.4"
# indirizzi noti di github.com (Europa per primi); si aggiungono quelli dati dal DNS al momento
GITHUB_IPS = ("140.82.121.3", "140.82.121.4", "140.82.112.3", "140.82.112.4", "140.82.113.3",
              "140.82.113.4", "140.82.114.3", "140.82.114.4")


def github_servers() -> list[str]:
    """Indirizzi IP di github.com nell'ordine in cui provarli: prima quelli andati veloci di recente
    (dati\\invio-github.json > "server"), poi quelli mai provati (DNS di adesso, poi GITHUB_IPS),
    in fondo quelli andati lenti. Lento di più di 6 ore fa = come mai provato."""
    import socket
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(GITHUB_HOST, 443, socket.AF_INET, socket.SOCK_STREAM):
            if info[4][0] not in found:
                found.append(info[4][0])
    except OSError:
        pass
    found += [ip for ip in GITHUB_IPS if ip not in found]
    known = read_json(PUSH_STATE, {}).get("server", {})
    now = datetime.now()

    def rank(ip: str) -> tuple[int, float]:
        item = known.get(ip)
        try:
            age = (now - datetime.fromisoformat(item["ora"])).total_seconds() if item else None
        except (KeyError, ValueError, TypeError):
            age = None
        if age is None:
            return 1, 0
        if item.get("kb_s", 0) >= PUSH_SLOW_KB:
            return 0, -item["kb_s"]
        return (1, 0) if age > 6 * 3600 else (2, age * -1)
    return sorted(found, key=rank)


def push_record(server: str, size: int, seconds: float, outcome: str) -> str:
    """Scrive in dati\\invio-github.json la velocità di un tentativo d'invio (riuscito o interrotto
    perché lento) e la ricorda per quel server. Restituisce il testo per il registro."""
    speed = size / 1000 / seconds if seconds > 0 else 0
    state = read_json(PUSH_STATE, {})
    state.pop("modo", None)  # vecchia rotazione dei modi (fino al 18/11/2026)
    stamp = datetime.now().isoformat(timespec="seconds")
    if server and (size >= 1_500_000 or outcome == "lento"):
        state.setdefault("server", {})[server] = {"kb_s": round(speed), "ora": stamp}
    state["prove"] = (state.get("prove", []) + [{"ora": stamp, "server": server or "DNS", "mb": round(size / 1_000_000, 1),
                                                "secondi": round(seconds), "kb_s": round(speed), "esito": outcome}])[-60:]
    save_json(PUSH_STATE, state)
    return f"{speed:.0f} KB/s, server {server or 'DNS'}"


def kill_tree(process: subprocess.Popen) -> None:
    """Ferma git e i suoi processi figli (git-remote-https)."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            process.kill()
    except Exception:
        pass
    try:
        process.wait(timeout=10)
    except Exception:
        pass


def push_with_progress(git, branch: str, server: str = "", watch: bool = True) -> subprocess.CompletedProcess:
    """git push --force con i MB inviati su quelli da inviare che avanzano sulla stessa riga
    ("Invio a GitHub: 1,2 MB di circa 3,1 MB"). server = IP di github.com da usare ("" = quello del
    DNS). watch=True: se l'invio va piano (vedi sopra) lo interrompe e restituisce returncode -9 con
    stdout "LENTO <KB/s>". Il totale è una stima (bytes_to_send)."""
    import threading
    try:
        total = bytes_to_send(branch)
    except Exception:
        total = 0
    if total:
        progress(f"Da inviare a GitHub: circa {megabytes(total)}" + (f" (server {server})" if server else ""))
    units = {"B": 1, "KiB": 1024, "MiB": 1048576, "GiB": 1073741824, "KB": 1000, "MB": 1000000, "GB": 1000000000}
    resolve = ["-c", f"http.curloptResolve={GITHUB_HOST}:443:{server}"] if server else []
    command = ["git", "-c", "user.name=Menu", "-c", "user.email=menu@localhost", "-c", "core.compression=1",
               "-c", "pack.compression=1", *resolve, "push", "--progress", "--force", "origin", branch]
    process = subprocess.Popen(command, cwd=PDF_SITE_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    shared = {"lines": [], "sent": 0.0, "percent": 0, "writing_since": None, "shown": ""}
    screen = sys.__stdout__

    def reader() -> None:  # legge l'avanzamento di git in un filo a parte: il controllo non si blocca
        piece = b""
        while True:
            byte = process.stderr.read(1)
            if not byte:
                break
            if byte not in (b"\r", b"\n"):
                piece += byte
                continue
            line = piece.decode("utf-8", "replace").strip()
            piece = b""
            if not line:
                continue
            shared["lines"].append(line)
            match = re.search(r"(Writing objects|Scrittura degli oggetti)[^:]*:\s*(\d+)%", line)
            if not match:
                continue
            if shared["writing_since"] is None:
                shared["writing_since"] = time.time()
            size = re.search(r"([\d.,]+)\s*([KMG]?i?B)\b", line)
            shared["sent"] = float(size.group(1).replace(",", ".")) * units.get(size.group(2), 1) if size else 0
            shared["percent"] = int(match.group(2))
            text = f"Invio a GitHub: {megabytes(shared['sent'])}" + \
                   (f" di circa {megabytes(max(total, shared['sent']))}" if total else " inviati")
            if text != shared["shown"] and screen:
                shared["shown"] = text
                try:
                    screen.write("\r" + text.ljust(50))
                    screen.flush()
                except Exception:
                    pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    samples: list[tuple[float, float]] = []
    slow = 0.0
    started = time.time()
    while process.poll() is None:
        time.sleep(0.5)
        if not watch:
            continue
        now = time.time()
        since = shared["writing_since"]
        if since is None:
            if now - started > 60 and total > 1_500_000:  # la scrittura non parte nemmeno: collegamento fermo
                slow = 0.0
                break
            continue
        samples.append((now, shared["sent"]))
        samples = [item for item in samples if now - item[0] <= PUSH_WINDOW]
        if now - since < PUSH_GRACE or shared["percent"] >= 95 or now - samples[0][0] < PUSH_WINDOW - 1:
            continue
        rate = (samples[-1][1] - samples[0][1]) / 1000 / max(0.5, samples[-1][0] - samples[0][0])
        if rate < PUSH_SLOW_KB:
            slow = rate
            break
    if process.poll() is None:  # invio lento: si interrompe (GitHub non cambia, l'invio vale solo se intero)
        kill_tree(process)
        thread.join(timeout=5)
        if shared["shown"] and screen:
            try:
                screen.write("\n")
                screen.flush()
            except Exception:
                pass
        sent = shared["sent"]
        seconds = time.time() - (shared["writing_since"] or started)
        return subprocess.CompletedProcess(command, -9, f"LENTO {slow:.0f} {sent:.0f} {seconds:.1f}",
                                           "invio interrotto perché lento")
    thread.join(timeout=10)
    out = process.stdout.read().decode("utf-8", "replace")
    if shared["shown"] and screen:
        try:
            screen.write("\n")
            screen.flush()
        except Exception:
            pass
    return subprocess.CompletedProcess(command, process.returncode, out, "\n".join(shared["lines"][-5:]))


def publish_pdf_site() -> bool:
    """Invia i PDF di pdf-sito al repository <org>.github.io (la prima volta lo scarica).
    True se l'invio è riuscito (o non c'era niente da inviare)."""
    site, repo = pdf_site()

    def git(*args: str, cwd: Path = PDF_SITE_DIR) -> subprocess.CompletedProcess:
        # nome e email fissi per i commit: non dipendono dalla configurazione di git sul PC
        # core.compression=1: PDF, video e immagini sono già compressi, ricomprimerli forte è tempo perso
        return subprocess.run(["git", "-c", "user.name=Menu", "-c", "user.email=menu@localhost",
                               "-c", "core.compression=1", *args], cwd=cwd,
                              text=True, capture_output=True, encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    if not (PDF_SITE_DIR / ".git").exists():
        files = {f.name: f.read_bytes() for f in PDF_SITE_DIR.glob("*.pdf")} if PDF_SITE_DIR.exists() else {}
        shutil.rmtree(PDF_SITE_DIR, ignore_errors=True)
        cloned = git("clone", repo, str(PDF_SITE_DIR), cwd=ROOT)
        if cloned.returncode != 0:
            print(f"Sito dei PDF non raggiungibile ({repo}): {(cloned.stderr or cloned.stdout).strip()[:200]}")
            PDF_SITE_DIR.mkdir(exist_ok=True)
            for name, data in files.items():
                (PDF_SITE_DIR / name).write_bytes(data)
            return False
        for name, data in files.items():
            (PDF_SITE_DIR / name).write_bytes(data)
    index = PDF_SITE_DIR / "index.html"  # pagina semplice: chi apre il sito trova il link all'app
    if not index.exists():
        index.write_text('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                         '<title>Menu rosticcerie</title><p style="font:18px sans-serif;margin:2em">Menu del giorno '
                         'delle rosticcerie: <a href="https://tinyurl.com/menurosticcerie">apri l\'app</a></p>',
                         encoding="utf-8")
    # Solo le versioni di OGGI nel repository (catena che riparte ogni giorno, vedi sotto): tenere
    # tutta la storia lo farebbe crescere di centinaia di MB al giorno. Il commit si costruisce
    # con i comandi di base di git (write-tree / commit-tree / update-ref): niente cambi di ramo, quindi
    # nessuno stato a metà se qualcosa si interrompe; un ramo rimasto storto si ripara da solo.
    branch = "main"
    lock = PDF_SITE_DIR / ".git" / "index.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime > 300:
        remove_file(lock)  # blocco rimasto da un giro interrotto
    git("symbolic-ref", "HEAD", f"refs/heads/{branch}")
    try:  # 07/11/2026: niente ricerca delle differenze dentro i file già compressi (solo sul PC, non va su GitHub)
        attributes = PDF_SITE_DIR / ".git" / "info" / "attributes"
        attributes.parent.mkdir(parents=True, exist_ok=True)
        if (attributes.read_text(encoding="utf-8") if attributes.is_file() else "") != GIT_BINARY_ATTRIBUTES:
            attributes.write_text(GIT_BINARY_ATTRIBUTES, encoding="utf-8")
    except OSError:
        pass
    progress("Preparo i file per GitHub...")
    added = git("add", "-A")
    tree = git("write-tree").stdout.strip()
    current = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{tree}}").stdout.strip()
    if added.returncode != 0 or not tree:
        print(f"PDF NON pubblicati: git add non riuscito: {(added.stderr or added.stdout).strip()[:200]}")
        return False
    if tree != current:
        # INVIO DELLE SOLE DIFFERENZE: git manda solo i file cambiati se la nuova versione è "figlia"
        # di quella che GitHub ha già (refs/remotes/origin/main); un commit senza genitore gli fa
        # rinviare TUTTO ogni volta (video e mp3 compresi, ~14 MB). Per non far crescere il
        # repository, la catena riparte da zero una volta al giorno: la prima pubblicazione di ogni
        # giorno è un commit senza genitore (invio completo), le altre sono figlie (invio piccolo);
        # GitHub butta da solo le versioni dei giorni prima.
        base = git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}").stdout.strip()
        if base and git("log", "-1", "--format=%cs", base).stdout.strip() != date.today().isoformat():
            base = ""
        parent = ["-p", base] if base else []
        made = git("commit-tree", tree, *parent, "-m", f"Menu {datetime.now():%Y-%m-%d %H:%M}")
        commit = made.stdout.strip()
        if made.returncode != 0 or not commit:
            print(f"PDF NON pubblicati: commit non riuscito: {(made.stderr or made.stdout).strip()[:200]}")
            return False
        git("update-ref", f"refs/heads/{branch}", commit)
        git("reset", "--quiet")  # indice allineato al nuovo commit
        for other in git("for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split():
            if other != branch:
                git("branch", "-D", other)  # es. "nuova-versione" rimasto dalla versione precedente
        # pulizia delle versioni vecchie UNA VOLTA AL GIORNO (07/11/2026; prima a ogni giro, lenta):
        # alla prima pubblicazione del giorno (commit senza genitore) quelle dei giorni prima non
        # servono più; le versioni di oggi restano fino a domani (al massimo circa 200 MB in pdf-sito\.git)
        cleaned = PDF_SITE_DIR / ".git" / "menu-pulizia.txt"
        last_clean = cleaned.read_text(encoding="utf-8").strip() if cleaned.is_file() else ""
        if not base or last_clean != date.today().isoformat():
            git("reflog", "expire", "--expire=now", "--all")
            progress("Tolgo dal PC le versioni che non servono più...")
            git("gc", "--prune=now", "--quiet")
            try:
                cleaned.write_text(date.today().isoformat(), encoding="utf-8")
            except OSError:
                pass
    # se nello stesso momento un altro invio aggiorna il sito (es. Rifai-PDF.bat mentre gira il
    # controllo automatico) GitHub rifiuta con "cannot lock ref": si aspetta un attimo e si riprova
    # 18/11/2026 (07:55, Nino): i server di GitHub vanno tutti uguali e le prove (interrompere l'invio
    # lento e passare a un altro server) facevano solo perdere tempo: si usa SEMPRE il server fisso
    # PUSH_SERVER, senza sorveglianza. Solo se con quello l'invio fallisce si riprova col server del DNS.
    # I rifiuti veri (es. "cannot lock ref") si riprovano come prima.
    try:
        size = bytes_to_send(branch)
    except Exception:
        size = 0
    servers = [PUSH_SERVER, ""] if PUSH_SERVER else [""]
    started = time.time()
    tries = rejected = 0
    server = ""
    notes = []
    while True:
        server = servers[min(tries - rejected, len(servers) - 1)] if tries else servers[0]
        begun = time.time()
        pushed = push_with_progress(git, branch, server, watch=False)
        tries += 1
        if pushed.returncode == 0:
            if size >= 1_500_000:
                notes.append(push_record(server, size, time.time() - begun, "ok"))
            break
        text = (pushed.stderr or pushed.stdout or "").lower()
        if tries >= 5:
            break
        if "lock" in text or "rejected" in text or "rifiutat" in text:
            rejected += 1
            print(f"Invio dei PDF rifiutato da GitHub, riprovo tra {10 * rejected} secondi...")
            time.sleep(10 * rejected)
        else:
            print(f"Invio non riuscito con il server {server or 'del DNS'}: riprovo con il server del DNS...")
    # nel registro: quanto è durato l'invio vero e proprio (rete + GitHub), il resto è il lavoro sul PC
    print(f"  invio vero e proprio a GitHub (rete + risposta di GitHub): {time.time() - started:.0f} s, "
          f"{tries} tentativ{'o' if tries == 1 else 'i'}" + (f" ({'; '.join(notes)})" if notes else ""))
    if pushed.returncode != 0:
        print(f"PDF NON pubblicati su {site}: {(pushed.stderr or pushed.stdout).strip()[:200]}")
        return False
    # GitHub ha la nuova versione: è lei la base per l'invio delle sole differenze la prossima volta
    sent = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").stdout.strip()
    if sent:
        git("update-ref", f"refs/remotes/origin/{branch}", sent)
    print(f"PDF pubblicati su {site}")
    return True


def photo_page(entry: dict[str, Any], menu, when: str, size: tuple[int, int] = (1240, 1754),
               footer: str = "Tutti i menu di oggi: tinyurl.com/menurosticcerie",
               buttons: list[tuple[str, str, str]] | None = None,
               banner: tuple[str, str] | None = None):
    """Pagina bianca del menu (la stessa del PDF): in alto logo piccolo e, alla sua destra, nome,
    data e indirizzo completo (tre righe); sotto il
    menu intero, il più grande possibile, con i colori originali; in fondo una riga grigia.
    size=(1240, 1754) = A4 a 150 dpi per il PDF. buttons = bottoni verdi sotto la linea della
    testata (solo per menu.pdf, vedi pdf_buttons_page)."""
    from PIL import Image, ImageDraw
    page_w, page_h = size
    k = page_w / 1240                       # tutto in proporzione alla larghezza dell'A4
    margin, logo_side = round(70 * k), round(120 * k)
    page = Image.new("RGB", (page_w, page_h), "white")
    draw = ImageDraw.Draw(page)
    logo = video_logo(entry, logo_side).convert("RGBA")
    page.paste(logo, (margin, margin), logo)
    add_link(page, (margin, margin, margin + logo_side, margin + logo_side), entry.get("fonte_url", ""))  # logo -> fonte
    text_x = margin + logo_side + round(28 * k)
    # tre righe alla destra del logo: nome, "Menu di ...", indirizzo completo
    # riga 1: nome a sinistra, telefono a destra con lo stesso carattere (cliccabile nel PDF)
    phone = (entry.get("telefono") or "").strip()
    phone_room = draw.textlength(phone, font=video_font(round(48 * k), True)) + round(40 * k) if phone else 0
    if not phone:  # senza telefono sulla riga del nome c'è il giorno della settimana (vedi sotto)
        phone_room = max((draw.textlength(day, font=video_font(round(48 * k), True)) for day in SUMMARY_WEEKDAYS
                          if when.lower().startswith(day.lower())), default=0) + round(40 * k)
    name_font, name = video_fit_text(draw, entry["nome"], round(48 * k), True, page_w - text_x - margin - phone_room)
    draw.text((text_x, margin + round(44 * k)), name, font=name_font, fill=(40, 40, 40), anchor="ls")
    if phone:
        draw.text((page_w - margin, margin + round(44 * k)), phone, font=name_font, fill=(40, 40, 40), anchor="rs")
        add_link(page, draw.textbbox((page_w - margin, margin + round(44 * k)), phone, font=name_font, anchor="rs"),
                 tel_link(phone))
    # 18/11/2026 (richiesta di Nino): in alto a destra, SOTTO il telefono, il giorno della settimana
    # del menu ("Mercoledì") con lo stesso carattere del telefono; senza telefono va sulla riga del nome
    weekday = next((day for day in SUMMARY_WEEKDAYS if when.lower().startswith(day.lower())), "")
    weekday_room = 0
    if weekday:
        weekday_y = margin + round((100 if phone else 44) * k)
        draw.text((page_w - margin, weekday_y), weekday, font=name_font, fill=(40, 40, 40), anchor="rs")
        weekday_room = draw.textlength(weekday, font=name_font) + round(30 * k) if phone else 0
    draw.text((text_x, margin + round(83 * k)), f"Menu di {when.lower()}",
              font=video_font(round(31 * k)), fill=(110, 110, 110), anchor="ls")
    address = entry.get("indirizzo") or entry.get("comune", "")
    address_font, address = video_fit_text(draw, address, round(28 * k), False, page_w - text_x - margin - weekday_room)
    draw.text((text_x, margin + round(117 * k)), address, font=address_font, fill=(110, 110, 110), anchor="ls")
    if entry.get("indirizzo"):  # nome, "Menu di ..." e indirizzo: tutti aprono la mappa
        uri = maps_link(entry.get("nome", ""), entry["indirizzo"])
        name_box = draw.textbbox((text_x, margin + round(44 * k)), name, font=name_font, anchor="ls")
        address_box = draw.textbbox((text_x, margin + round(117 * k)), address, font=address_font, anchor="ls")
        right = max(name_box[2], address_box[2])
        if phone:  # sulla riga del nome a destra c'è il telefono: la zona si ferma prima
            right = min(right, page_w - margin - draw.textlength(phone, font=name_font) - round(30 * k))
        add_link(page, (text_x, name_box[1], right, address_box[3]), uri)
        add_link(page, address_box, uri)  # l'indirizzo intero, anche se più lungo
    top = margin + logo_side + round(30 * k)
    draw.line((margin, top - round(14 * k), page_w - margin, top - round(14 * k)), fill=(200, 200, 200), width=2)
    if buttons:  # fila di bottoni verdi sotto la linea, centrata nel rigo; il menu scende sotto
        top += draw_pdf_buttons(page, draw, page_w / 2, top + round(4 * k), buttons, k) + round(24 * k)
    if banner:  # 18/11/2026: fascia arancione del menu della settimana scorsa (locale ancora in attesa)
        big, small = banner
        height = round(150 * k)
        draw.rounded_rectangle((margin, top, page_w - margin, top + height), radius=round(28 * k), fill=WAIT_ORANGE)
        big_font, big = video_fit_text(draw, big, round(46 * k), True, page_w - 2 * margin - round(60 * k))
        small_font, small = video_fit_text(draw, small, round(32 * k), False, page_w - 2 * margin - round(60 * k))
        draw.text((page_w / 2, top + round(52 * k)), big, font=big_font, fill="white", anchor="mm")
        draw.text((page_w / 2, top + round(108 * k)), small, font=small_font, fill="white", anchor="mm")
        top += height + round(24 * k)
    bottom = page_h - margin - round(30 * k)
    flat = Image.new("RGB", menu.size, "white")
    flat.paste(menu, (0, 0), menu)
    scale = min((page_w - 2 * margin) / flat.width, (bottom - top) / flat.height)
    flat = flat.resize((max(1, round(flat.width * scale)), max(1, round(flat.height * scale))), Image.LANCZOS)
    page.paste(flat, ((page_w - flat.width) // 2, top))
    app_link(page, draw, (page_w / 2, page_h - margin), footer, video_font(round(26 * k)), "ms")
    return page


# ------------------------------------------------------------------------------------------------
# PDF DEL SINGOLO LOCALE CON GLI ULTIMI GIORNI (18/11/2026, richiesta di Nino)
# Il bottone "PDF" delle pagine di menu.pdf apre https://menurosticcerie.github.io/<id>.pdf. Prima
# conteneva solo la pagina di oggi; ora contiene gli ULTIMI 8 GIORNI, così si capisce in quale
# giorno della settimana un locale fa un certo piatto (es. "Fave e cicorie" solo il mercoledì):
#   pagina 1     = oggi, come prima (menu di oggi, cartello CHIUSO o cartello IN ATTESA);
#   pagine 2...  = i 7 giorni precedenti, dal più recente al più vecchio, una pagina per ogni
#                  giorno in cui il locale ha pubblicato il menu. Il menu di quel giorno si prende
#                  dall'archivio (archivio\<id>\AAAA-MM-GG_HHMMSS.jpg/.png/.json): se in un giorno ci
#                  sono più versioni (menu corretto dal locale) vale l'ULTIMA. I giorni senza menu
#                  (riposo, chiusura, menu non pubblicato) non hanno pagina: la data scritta in testa a
#                  ogni pagina ("Menu di mercoledì 11 novembre 2026") dice di che giorno è.
# Le pagine sono uguali a quelle di oggi (photo_page), senza bottoni.
# Numero di giorni (oggi compreso): locali.json > impostazioni > "pdf_giorni" (facoltativo, 8 se manca;
# 1 = solo oggi, come prima del 18/11/2026).
# VELOCITÀ e INVIO A GITHUB: il PDF di un locale si riscrive SOLO se è cambiato qualcosa (la pagina di
# oggi o i file d'archivio usati); l'impronta di ogni locale è in dati\pdf-locali.json. Così le pagine
# dei giorni passati non si ridisegnano a ogni giro e git non rimanda file uguali. Il PDF di ogni
# locale si rifà quindi quando il locale pubblica (o cambia) il menu e una volta a inizio giornata.
SHOP_PDF_STATE = DATA / "pdf-locali.json"   # {"<id>": "<impronta>"}
SHOP_PDF_DAYS = 1   # 18/11/2026 (07:35 -> 08:40): Nino ha rinunciato alle 8 pagine; si torna a solo oggi
WAIT_ORANGE = (199, 122, 10)  # arancione dei cartelli IN ATTESA


def archived_menu_on(shop_id: str, day: date) -> Path | None:
    """L'ULTIMO menu archiviato del locale per quel giorno (archivio\\<id>\\AAAA-MM-GG_*), o None."""
    folder = ARCHIVE / shop_id
    if not folder.is_dir():
        return None
    files = [path for path in folder.glob(f"{day.isoformat()}_*") if path.is_file()
             and path.suffix.lower() in MENU_EXTENSIONS and ARCHIVE_NAME.match(path.stem)]
    return max(files, key=lambda path: path.stem, default=None)


def last_week_banner(shop: dict[str, Any], last_week: date) -> tuple[str, str]:
    """Le due righe della fascia arancione sopra il menu della settimana scorsa."""
    usual = usual_time(shop)
    big = f"Il menu di oggi è previsto per le {usual}" if usual else "Il menu di oggi non è ancora pubblicato"
    small = f"Qui sotto il menu di {SUMMARY_WEEKDAYS[last_week.weekday()].lower()} " \
            f"{'scorsa' if last_week.weekday() == 6 else 'scorso'}, " \
            f"{last_week.day} {list(MONTHS)[last_week.month - 1]}"
    return big, small


def shop_pdf_days(settings: dict[str, Any] | None = None) -> int:
    """Giorni (oggi compreso) nel PDF del singolo locale: impostazioni > "pdf_giorni", altrimenti 8."""
    try:
        value = (settings or read_json(CONFIG, {}).get("impostazioni", {})).get("pdf_giorni", SHOP_PDF_DAYS)
        return max(1, min(31, int(value)))
    except (TypeError, ValueError):
        return SHOP_PDF_DAYS


def day_text(day: date) -> str:
    """date(2026, 11, 11) -> "Mercoledì 11 novembre 2026" (come in all_shop_pages)."""
    return f"{SUMMARY_WEEKDAYS[day.weekday()]} {day.day} {list(MONTHS)[day.month - 1]} {day.year}"


def archived_menus(shop_id: str, days: int) -> list[tuple[date, Path]]:
    """Per ognuno dei days-1 giorni prima di oggi (dal più recente) l'ULTIMO menu archiviato di
    quel giorno: [(giorno, file), ...]. I giorni senza menu in archivio mancano."""
    folder = ARCHIVE / shop_id
    if days <= 1 or not folder.is_dir():
        return []
    today = date.today()
    wanted = {(today - timedelta(days=n)).isoformat() for n in range(1, days)}
    latest: dict[str, Path] = {}
    for path in folder.iterdir():
        match = ARCHIVE_NAME.match(path.stem)
        if not match or not path.is_file() or path.suffix.lower() not in MENU_EXTENSIONS:
            continue
        if match.group(1) in wanted and (match.group(1) not in latest or path.stem > latest[match.group(1)].stem):
            latest[match.group(1)] = path
    return [(date.fromisoformat(key), latest[key]) for key in sorted(latest, reverse=True)]


def archived_entry(entry: dict[str, Any], path: Path) -> dict[str, Any] | None:
    """Il locale (stessi nome, logo, indirizzo, telefono) con il menu di un file d'archivio: foto, o
    righe dei piatti se è un menu di testo (.json: "sezioni", oppure solo "testo"). None se vuoto."""
    if path.suffix.lower() != TEXT_EXTENSION:
        return {**entry, "foto": path, "righe": []}
    data = read_json(path, {})
    lines = menu_lines(data.get("sezioni") or [])
    if not lines and data.get("testo"):
        text = clean_post_text(data["testo"])
        lines = [(row.strip(), False) for row in text.splitlines() if row.strip()]
    return {**entry, "foto": None, "righe": lines} if lines else None


def write_shop_pdfs(config: dict[str, Any], pages: list[dict[str, Any]]) -> None:
    """Scrive pdf-sito\\<id>.pdf di ogni locale: la pagina di oggi e i menu dei giorni precedenti
    (vedi sopra). Riscrive solo i PDF cambiati (impronte in dati\\pdf-locali.json)."""
    import hashlib
    days = shop_pdf_days(config.get("impostazioni", {}))
    saved = read_json(SHOP_PDF_STATE, {})
    prints, rewritten = {}, 0
    for page in pages:
        entry = page["entry"]
        target = PDF_SITE_DIR / f"{entry['id']}.pdf"
        history = archived_menus(str(entry["id"]), days)
        stamp = hashlib.md5()
        stamp.update(f"v1|{days}|{date.today().isoformat()}|{page['a4'].info.get('links', [])}".encode())
        stamp.update(page["a4"].tobytes())
        for day, path in history:
            try:
                info = path.stat()
                stamp.update(f"|{path.name}|{info.st_size}|{info.st_mtime_ns}".encode())
            except OSError:
                pass
        prints[str(entry["id"])] = stamp.hexdigest()
        if saved.get(str(entry["id"])) == prints[str(entry["id"])] and target.is_file():
            continue
        images = [page["a4"]]
        for day, path in history:
            try:
                past = archived_entry(entry, path)
                if past is not None:
                    images.append(photo_page(past, photo_menu(past), day_text(day)))
            except Exception as exc:
                print(f"PDF di {entry.get('nome', '')}: menu del {day:%d/%m} non messo ({path.name}: {exc})")
        save_pdf(images, target)
        rewritten += 1
    save_json(SHOP_PDF_STATE, prints)
    print(f"PDF dei singoli locali (ultimi {days} giorni): {rewritten} riscritti, {len(pages) - rewritten} invariati")


def photo_menu(entry: dict[str, Any], width: int = 1000):
    """Il menu della rosticceria come immagine: la foto intera o, se è solo testo, i piatti riscritti."""
    return photo_menu_picture(entry, width) if entry["foto"] else photo_menu_text(entry, width)


def photo_wrap(draw, text: str, font, width: int) -> list[str]:
    """Spezza il testo in righe che stanno nella larghezza (a parole)."""
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


def photo_menu_text(entry: dict[str, Any], width: int):
    """Menu solo testo riscritto per intero: titoli delle sezioni e piatti, righe lunghe a capo."""
    from PIL import Image, ImageDraw
    title_font, dish_font = video_font(44, bold=True), video_font(38)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    rows: list[tuple[str, Any, tuple, int, int]] = []  # testo, carattere, colore, x, altezza riga
    for text, title in entry["righe"]:
        if title:
            for k, part in enumerate(photo_wrap(probe, text, title_font, width - 120)):
                rows.append((part, title_font, (180, 100, 10), 60, (74 if k == 0 and rows else 58)))
        else:
            for k, part in enumerate(photo_wrap(probe, text, dish_font, width - 170)):
                rows.append((("• " if k == 0 else "   ") + part, dish_font, (30, 35, 32), 84, 52))
    height = 56 + sum(row[4] for row in rows) + 40
    card = Image.new("RGB", (width, height), (250, 247, 240))
    draw = ImageDraw.Draw(card)
    y = 48
    for text, font, color, x, step in rows:
        y += step - 52 if step > 58 else 0
        draw.text((x, y), text, font=font, fill=color)
        y += 52 if step <= 58 else 58
    return video_rounded(card, 24)


def photo_menu_picture(entry: dict[str, Any], width: int):
    """La foto del menu intera, larga quanto l'immagine: ingrandita bene e un po' più nitida."""
    from PIL import Image, ImageFilter
    with Image.open(entry["foto"]) as photo:
        photo = photo.convert("RGB")
        scale = width / photo.width
        photo = photo.resize((width, max(1, round(photo.height * scale))), Image.LANCZOS)
        if scale > 1.05:
            photo = photo.filter(ImageFilter.UnsharpMask(radius=max(1.0, scale * 0.7), percent=70, threshold=2))
    return video_rounded(photo, 24)


# ------------------------------------------------------------------------------------------------
# MENU COMPLETO OGNI 30 MINUTI (a ogni giro automatico, dopo l'aggiornamento dei menu)
# Sul sito senza nome e cognome (https://menurosticcerie.github.io/, cartella pdf-sito):
#   <id>.pdf   = PDF A4 di ogni locale (menu di oggi, cartello CHIUSO o cartello IN ATTESA) e, dal
#                18/11/2026, i menu dei 7 giorni precedenti dall'archivio (write_shop_pdfs)
#   menu.pdf   = PDF unico con TUTTI i locali in ordine alfabetico  -> pulsante "call to action"
#                della Pagina Facebook (indirizzo fisso, si imposta una volta sola)
#   video.mp4  = video con ESATTAMENTE le pagine di menu.pdf, una dopo l'altra (stessa grafica)
#   index.html = apre subito menu.pdf (chi va su https://menurosticcerie.github.io/ trova il PDF)
#   mappa.html = apre Apple Maps o Google Maps quando si tocca un indirizzo nel PDF
# I link fissi a menu.pdf e video.mp4 sono nei commenti di due post della Pagina ("I menu in pdf",
# "I menu in video"), creati una volta con Post-link-Facebook.bat (vedi publish_link_posts).
# Si rifà tutto solo se qualcosa è cambiato (impronta in dati/completo.json): niente lavoro e
# niente invii inutili. Il repository tiene una sola versione (vedi publish_pdf_site).
# ------------------------------------------------------------------------------------------------
COMPLETE_STATE = DATA / "completo.json"
COMPLETE_PDF, COMPLETE_VIDEO = "menu.pdf", "video.mp4"
SITE_SONG = "menu.mp3"   # copia di Menu.mp3 sul sito dei PDF (ricopiata ogni volta che Menu.mp3 cambia)
LISTEN_PAGE = "ascolta.html"   # link MP3 della didascalia: audio in sottofondo + le pagine del PDF
LISTEN_IMAGES = "pagine"       # cartella del sito con le pagine di menu.pdf in JPG (per ascolta.html)
OLD_VIDEO_FILES = ("video.html",)  # pagina del vecchio video: tolta dal sito dei PDF
VIDEO_PAGE_SECONDS = 7.0   # quanto resta ferma ogni pagina del PDF nel video
# compressione del video (circa metà dimensione rispetto a 30 fps / 1240 px / crf 20 / audio 128k):
# le pagine sono ferme, quindi 10 fotogrammi al secondo bastano; larghezza 1080 px
VIDEO_FPS = 10
VIDEO_WIDTH = 1080
VIDEO_CRF = 29          # più alto = file più piccolo e qualità un po' più bassa (20-30)
VIDEO_AUDIO = "64k"
# musica di sottofondo facoltativa: Facebook\musica-video.m4a (o .mp3); se manca il video è muto
VIDEO_MUSIC = (ROOT / "Facebook" / "musica-video.m4a", ROOT / "Facebook" / "musica-video.mp3")


def video_ffmpeg() -> str | None:
    """Programma ffmpeg per scrivere l'MP4: quello di imageio-ffmpeg (installato da solo la prima
    volta con pip, circa 30 MB) oppure un ffmpeg già presente nel sistema."""
    for attempt in range(2):
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            if attempt == 0:
                print("Installo imageio-ffmpeg (serve una sola volta per creare i video)...")
                subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "imageio-ffmpeg"], check=False)
    return shutil.which("ffmpeg")


def make_pdf_video(pages: list[dict[str, Any]], target: Path) -> Path | None:
    """Video con ESATTAMENTE le stesse immagini delle pagine di menu.pdf (page["a4"], A4 verticale
    1240x1754), nello stesso ordine, ognuna ferma VIDEO_PAGE_SECONDS secondi, stacchi netti.
    Le immagini vanno a ffmpeg come elenco con le durate (concat): pochi secondi anche ogni 30 minuti."""
    ffmpeg = video_ffmpeg()
    if not ffmpeg or not pages:
        print("Video non creato: manca ffmpeg (pip install imageio-ffmpeg)." if pages else "Video non creato: nessuna pagina.")
        return None
    seconds = VIDEO_PAGE_SECONDS * len(pages)
    work = Path(tempfile.mkdtemp(prefix="menu-video-"))
    try:
        lines = []
        for index, page in enumerate(pages):
            name = f"{index:03d}.png"
            image = page["a4"].convert("RGB")
            if image.width % 2 or image.height % 2:  # l'MP4 vuole misure pari
                image = image.crop((0, 0, image.width // 2 * 2, image.height // 2 * 2))
            image.save(work / name)
            lines += [f"file '{name}'", f"duration {VIDEO_PAGE_SECONDS:.2f}"]
        lines.append(f"file '{len(pages) - 1:03d}.png'")  # l'ultima va ripetuta perché valga la sua durata
        (work / "elenco.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        command = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(work / "elenco.txt")]
        music = next((path for path in VIDEO_MUSIC if path.is_file()), None)
        if music:  # musica ripetuta se più corta; abbassata dolcemente negli ultimi 2 secondi
            command += ["-stream_loop", "-1", "-i", str(music), "-map", "0:v", "-map", "1:a",
                        "-af", f"afade=t=out:st={max(0.0, seconds - 2):.2f}:d=2", "-c:a", "aac", "-b:a", VIDEO_AUDIO]
        command += ["-t", f"{seconds:.2f}", "-vf", f"fps={VIDEO_FPS},scale={VIDEO_WIDTH}:-2:flags=lanczos,format=yuv420p",
                    "-c:v", "libx264", "-preset", "slow", "-crf", str(VIDEO_CRF), "-tune", "stillimage",
                    "-profile:v", "high", "-level", "4.1", "-g", str(round(VIDEO_FPS * VIDEO_PAGE_SECONDS)),
                    "-movflags", "+faststart", str(target)]
        print(f"Creo il video con le {len(pages)} pagine del PDF...")
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if done.returncode != 0 or not target.is_file():
        print(f"Video non creato: ffmpeg ha dato un errore. {(done.stderr or '').strip()[:300]}")
        return None
    print(f"Video pronto: {target.name} ({target.stat().st_size // 1024} KB)")
    return target
INDEX_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Menu rosticcerie</title>
<meta http-equiv="refresh" content="0; url=menu.pdf"></head>
<body style="font:18px system-ui,sans-serif;margin:2em"><p><a href="menu.pdf">Tutti i menu di oggi (PDF)</a></p>
<p><a href="https://tinyurl.com/menurosticcerie">Apri l'app Menu</a></p></body></html>
"""


# Pagina "ascolta" (link MP3 del post): un link diretto all'mp3 apre il lettore scuro del browser;
# qui invece in alto c'è una barra audio piccola e sotto si scorrono le pagine di menu.pdf mentre
# si ascolta. I browser (soprattutto iPhone e l'app di Facebook) non fanno partire il suono senza un
# tocco: si prova a partire da soli, altrimenti il pulsante grande "Tocca per ascoltare".
# Toccando una pagina si apre il PDF di quel locale (con indirizzo e telefono cliccabili).
LISTEN_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Menu rosticcerie - ascolta</title>
<style>
body{margin:0;background:#eee;font:16px system-ui,-apple-system,sans-serif;color:#222}
.bar{position:sticky;top:0;z-index:2;background:#fff;box-shadow:0 2px 6px #0003;padding:8px 10px;
display:flex;align-items:center;gap:10px}
.bar button{flex:none;border:0;border-radius:24px;background:#2e7d32;color:#fff;font-size:17px;
font-weight:700;padding:10px 18px;cursor:pointer}
.bar button.on{background:#555}.bar audio{flex:1;min-width:0;height:36px}
.pages{max-width:820px;margin:0 auto;padding:10px}
.pages a{display:block;margin:0 0 12px}.pages img{display:block;width:100%;height:auto;background:#fff;
box-shadow:0 1px 4px #0003}
.links{text-align:center;padding:4px 10px 24px}.links a{margin:0 10px;color:#1565c0}
</style></head><body>
<div class="bar"><button id="b">&#9654; Tocca per ascoltare</button>
<audio id="a" src="@@SONG@@" controls preload="auto" autoplay></audio></div>
<div class="pages">@@PAGES@@</div>
<div class="links"><a href="menu.pdf">PDF</a><a href="video.mp4">Video</a>
<a href="https://tinyurl.com/menurosticcerie">App</a></div>
<script>
var a=document.getElementById('a'),b=document.getElementById('b');
function show(){var p=a.paused;b.innerHTML=p?'&#9654; Tocca per ascoltare':'&#10074;&#10074; Pausa';b.className=p?'':'on'}
b.onclick=function(){if(a.paused)a.play();else a.pause()};
a.onplay=a.onpause=a.onended=show;
var t=a.play();if(t&&t.catch)t.catch(function(){});show();
</script></body></html>
"""


def write_listen_page(pages: list[dict[str, Any]]) -> None:
    """ascolta.html + pagine/NN.jpg (le stesse pagine di menu.pdf, nello stesso ordine)."""
    folder = PDF_SITE_DIR / LISTEN_IMAGES
    shutil.rmtree(folder, ignore_errors=True)  # via le pagine vecchie (i locali possono cambiare)
    folder.mkdir(parents=True, exist_ok=True)
    version = datetime.now().strftime("%Y%m%d%H%M")  # così il cellulare non mostra pagine vecchie
    items = []
    for index, page in enumerate(pages):
        name = f"{index:02d}.jpg"
        page["a4"].convert("RGB").save(folder / name, quality=PDF_JPEG_QUALITY, optimize=True)
        shop = page["entry"].get("id")
        target = COMPLETE_PDF if shop == "riepilogo" else f"{shop}.pdf"
        image = f'<img src="{LISTEN_IMAGES}/{name}?v={version}" width="1240" height="1754" alt=""' + \
                (' loading="lazy"' if index > 1 else "") + ">"
        items.append(f'<a href="{target}">{image}</a>')
    # impronta della musica nell'indirizzo: se Menu.mp3 cambia, il telefono scarica quella nuova
    song = PDF_SITE_DIR / SITE_SONG
    song_url = f"{SITE_SONG}?v={file_hash(song)[:10]}" if song.is_file() else SITE_SONG
    html = LISTEN_PAGE_HTML.replace("@@SONG@@", song_url).replace("@@PAGES@@", "\n".join(items))
    (PDF_SITE_DIR / LISTEN_PAGE).write_text(html, encoding="utf-8")


def complete_fingerprint(config: dict[str, Any]) -> str:
    """Impronta di quello che finisce nei PDF e nel video: giorno, locali, menu di oggi, versione di Menu.py."""
    today = date.today().isoformat()
    parts: list[Any] = [today, file_hash(Path(__file__))]
    # musica del video: se si sostituisce il file, PDF e video si rifanno al giro successivo
    parts.append([file_hash(path) if path.is_file() else "" for path in VIDEO_MUSIC])
    # Menu.mp3 (link "Ascolta" del post): se cambia si ricopia sul sito e si rifà il post
    parts.append(file_hash(ROOT / SONG) if (ROOT / SONG).is_file() else "")
    for shop in config.get("locali", []):
        parts.append([shop.get("id"), shop.get("nome"), shop.get("telefono"), shop.get("riposo")])
    for item in read_json(STATE, {}).get("results", []):
        if item.get("menu_date") == today:
            image = ROOT / item["image"] if item.get("image") else None
            parts.append([item.get("id"), file_hash(image) if image and image.is_file() else "",
                          json.dumps(item.get("sections") or [], ensure_ascii=False, sort_keys=True)])
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def info_cards() -> list[tuple[Path, list]]:
    """Schede 1080x1350 da mettere nell'ultime pagine di menu.pdf, nell'ordine Notizie, Meteo,
    Farmacia: le immagini già fatte per Facebook (dati\\notizie, dati\\meteo, dati\\farmacia).
    Notizie e meteo solo se sono di oggi; la farmacia anche dei giorni prima (vale per il fine
    settimana in arrivo, al massimo 6 giorni). Ogni elemento: (immagine, zone cliccabili)."""
    today = date.today()
    found = []
    for folder, days in ((NEWS, 0), (WEATHER, 0), (PHARMACY, 6)):
        images = sorted((path for path in folder.glob("????-??-??.jpg")), reverse=True) if folder.is_dir() else []
        for path in images:
            try:
                age = (today - date.fromisoformat(path.stem)).days
            except ValueError:
                continue
            if 0 <= age <= days:
                links = read_json(path.with_name(path.stem + "-link.json"), [])
                found.append((path, [(tuple(box), uri) for box, uri in links]))
            break
    return found


def info_fingerprint() -> str:
    """Impronta delle schede dell'ultime pagine di menu.pdf (cambia quando ne cambia una o quando
    cambiano le sue zone cliccabili, es. il -link.json della farmacia appena creato)."""
    parts = [file_hash(card) + json.dumps(links, sort_keys=True) for card, links in info_cards()
             if card.parent not in (NEWS, WEATHER)]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def refresh_pharmacy_links(config: dict[str, Any]) -> None:
    """Farmacia di OGGI creata senza zone cliccabili (manca AAAA-MM-GG-link.json, es. fatta prima
    del 04/11/2026 o da una versione vecchia): la rifà da sola SENZA pubblicare su Facebook
    (make_pharmacy), così farmacia.pdf e l'ultimo foglio di menu.pdf diventano cliccabili.
    Solo per l'immagine di oggi (una dei giorni prima potrebbe riferirsi a un altro fine settimana).
    Se non riesce (sito della fonte irraggiungibile) riprova al giro successivo."""
    stem = PHARMACY / date.today().isoformat()
    if not stem.with_suffix(".jpg").is_file() or stem.with_name(stem.name + "-link.json").is_file():
        return
    if not pharmacy_settings(config.get("impostazioni", {})).get("attivo", True):
        return
    print("Farmacia di oggi senza link cliccabili: la rifaccio (senza pubblicare su Facebook).")
    try:
        make_pharmacy(config)
    except Exception as exc:
        print(f"Farmacia non rifatta (riprovo al prossimo giro): {exc}")


INFO_CARD_WIDTH = 1090  # larghezza della scheda nella pagina A4 (1240): margini laterali 75 px (04/11/2026: dimezzati, prima 940 = 150 px)


def info_pages() -> list:
    """Ultime pagine di menu.pdf (dopo i locali): Farmacia, UNA PER FOGLIO, A4 come
    le altre pagine (1240x1754). La scheda (1080x1350, quella dei post) è rimpicciolita a 940 px e
    messa al centro, con margini larghi su tutti i lati: così le scritte restano lontane dai bordi
    anche se la pagina viene ritagliata in verticale 9:16 per un Reel (al centro di una A4 un
    riquadro 9:16 alto quanto la pagina è largo circa 987 px). Indirizzi e telefoni della farmacia
    cliccabili (zone salvate da make_pharmacy)."""
    from PIL import Image
    width, height = 1240, 1754
    scale = INFO_CARD_WIDTH / 1080
    card_w, card_h = INFO_CARD_WIDTH, round(1350 * scale)
    dx, dy = (width - card_w) // 2, (height - card_h) // 2
    pages = []
    for path, card_links in info_cards():
        if path.parent in (NEWS, WEATHER):
            continue  # Notizie e Meteo restano attivi altrove, ma non entrano nel PDF generale.
        page = Image.new("RGB", (width, height), (244, 239, 230))
        with Image.open(path) as opened:
            card = opened.convert("RGB").resize((card_w, card_h), Image.LANCZOS)
        page.paste(card, (dx, dy))
        page.info["links"] = move_links(card_links, scale, dx, dy)
        pages.append(page)
    return pages


def publish_complete(config: dict[str, Any], force: bool = False, only_pdf: bool = False,
                     with_video: bool = False) -> bool:
    """PDF di ogni locale, PDF completo e video con le stesse pagine sul sito dei PDF (vedi sopra).
    only_pdf=True (Rifai-solo-PDF.bat, --solo-pdf): rifà e pubblica SOLO i PDF (più mappa.html e le
    pagine di ascolta.html), senza video e senza toccare il post di Facebook; l'impronta in
    completo.json non cambia, così il giro automatico rifà il video se serve.
    VIDEO SOLO QUANDO SERVE (18/11/2026, Nino): video.mp4 NON si rifà più a ogni giro (3,7 MB in più
    da mandare a GitHub ogni volta) ma solo con with_video=True: quando esce il Reel del giorno
    (reel_post), con Rifai-PDF-e-video.bat (--completo) o se video.mp4 non c'è ancora. Il post
    "I menu in video" dice l'ora del video (completo.json > "video_ora"), non quella del PDF."""
    refresh_pharmacy_links(config)  # farmacia di oggi senza zone cliccabili: la rifà (niente Facebook)
    stamp = complete_fingerprint(config)
    info = info_fingerprint()
    saved = read_json(COMPLETE_STATE, {})
    if not force and saved.get("impronta") == stamp \
            and (PDF_SITE_DIR / COMPLETE_PDF).is_file() and (PDF_SITE_DIR / COMPLETE_VIDEO).is_file():
        if saved.get("info") != info and not only_pdf:
            # cambiate solo notizie/meteo/farmacia (ultima pagina): si rifà SOLO il PDF, senza
            # video e senza ripubblicare su Facebook (le notizie cambiano ogni ora)
            print("Ultime pagine di menu.pdf (notizie, meteo, farmacia) cambiate: rifaccio solo i PDF.")
            if publish_complete(config, force=True, only_pdf=True):
                save_json(COMPLETE_STATE, {**read_json(COMPLETE_STATE, {}), "info": info})
            return True
        print("Menu completo (PDF e video): niente di nuovo da pubblicare.")
        return True
    TIMER["fase"] = time.time()
    pages = all_shop_pages(config)
    tick("pagine dei PDF (immagini A4)")
    if not pages:
        return False
    PDF_SITE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Solo PDF: PDF di {len(pages)} locali e PDF unico (il video NON si rifà e NON si rinvia)..." if only_pdf else
          f"Menu completo: PDF di {len(pages)} locali, PDF unico (con la pagina riepilogativa) e video...")
    write_shop_pdfs(config, pages)  # 18/11/2026: oggi + i giorni precedenti dall'archivio
    tick("PDF dei singoli locali")
    try:  # 09/11/2026: pagina di ogni locale con il cuore (Metti sul telefono / Condividi)
        write_shop_pages(config, pages)
    except Exception as exc:
        print(f"Pagine dei locali (r/) non create: {exc}")
    try:  # primo foglio del PDF unico e prima immagine del video: la pagina riepilogativa (A4)
        # i suoi pulsanti portano alla pagina del locale: riepilogo = pagina 1, i locali dalla 2
        page_of = {str(page["entry"]["id"]): number for number, page in enumerate(pages, 2)}
        pages = [{"entry": {"id": "riepilogo"}, "tipo": "riepilogo", "a4": summary_a4_page(config, page_of)}] + pages
    except Exception as exc:
        print(f"Pagina riepilogativa non creata: {exc}")
    tick("pagina riepilogativa (prima pagina)")
    try:  # ULTIME pagine di menu.pdf: notizie, meteo e farmacia, una per foglio (info_pages)
        extra = info_pages()
    except Exception as exc:
        extra = []
        print(f"Pagine notizie/meteo/farmacia non create: {exc}")
    try:  # 11/11/2026: subito dopo l'ultimo locale la tabella "Chi pubblica il menu" (nomi cliccabili)
        where = {str(page["entry"]["id"]): number for number, page in enumerate(pages, 1) if page["tipo"] != "riepilogo"}
        table = frequency_page(config, where)
        if table is not None:
            extra = [table] + extra
    except Exception as exc:
        print(f"Pagina \"Chi pubblica il menu\" non creata: {exc}")
    tick("pagine finali (Chi pubblica il menu, notizie, meteo, farmacia)")
    # pagine dei locali con i bottoni verdi (Inizio, Fine, PDF, Mappa, Chiama): SOLO in menu.pdf.
    # Fine = primo foglio dopo i locali (le notizie; se mancano, meteo o farmacia; se non c'è
    # nessuna scheda, l'ultima pagina)
    news_page = len(pages) + 1 if extra else len(pages)
    pdf_pages = []
    for page in pages:
        if page["tipo"] == "riepilogo":
            pdf_pages.append(page["a4"])
            continue
        try:
            pdf_pages.append(pdf_buttons_page(page, news_page))
        except Exception as exc:
            print(f"Bottoni non messi nella pagina di {page['entry'].get('nome', '')}: {exc}")
            pdf_pages.append(page["a4"])
    save_pdf(pdf_pages + extra, PDF_SITE_DIR / COMPLETE_PDF)
    tick("PDF unico menu.pdf")
    (PDF_SITE_DIR / "mappa.html").write_text(MAP_PAGE_HTML, encoding="utf-8")  # link degli indirizzi
    try:  # modulo "Suggerisci rosticceria" (link nella didascalia del post dei menu)
        write_suggest_page(config)
    except Exception as exc:
        print(f"Pagina suggerisci.html non scritta: {exc}")
    song, online = ROOT / SONG, PDF_SITE_DIR / SITE_SONG  # musica dell'app (Menu.mp3) sul sito dei PDF:
    if song.is_file() and (not online.is_file() or file_hash(song) != file_hash(online)):
        shutil.copy2(song, online)                        # ricopiata ogni volta che Menu.mp3 cambia
    if only_pdf:
        try:
            write_listen_page(pages)
        except Exception as exc:
            print(f"Pagina ascolta.html non creata: {exc}")
        ok = publish_pdf_site()
        print(f"PDF pubblicati: {pdf_site(config.get('impostazioni', {}))[0]}{COMPLETE_PDF}" if ok else "PDF NON pubblicati.")
        return ok
    if with_video or not (PDF_SITE_DIR / COMPLETE_VIDEO).is_file():
        video = make_pdf_video(pages, PDF_SITE_DIR / COMPLETE_VIDEO)
        tick("video")
    else:
        video = None
        print("Video non rifatto: si rifà solo quando esce il Reel del giorno (o con Rifai-PDF-e-video.bat).")
    try:  # pagina del link MP3: audio in sottofondo mentre si guardano le pagine
        write_listen_page(pages)
    except Exception as exc:
        print(f"Pagina ascolta.html non creata: {exc}")
    tick("pagina ascolta.html")
    (PDF_SITE_DIR / "index.html").write_text(INDEX_PAGE_HTML, encoding="utf-8")
    for name in OLD_VIDEO_FILES:
        remove_file(PDF_SITE_DIR / name)
    sent = publish_pdf_site()
    tick("invio del sito dei PDF a GitHub")
    if not sent:
        return False
    old_state = read_json(COMPLETE_STATE, {})
    new_state = {"impronta": stamp, "info": info, "ora": datetime.now().isoformat(timespec="seconds"),
                 "locali": sum(1 for page in pages if page["tipo"] != "riepilogo"),
                 "pronti": sum(1 for page in pages if page["tipo"] == "menu"), "video": bool(video)}
    if video:  # ora e conteggio del video (riga "Aggiornato" del post "I menu in video")
        new_state.update({"video_ora": new_state["ora"], "video_pronti": new_state["pronti"],
                          "video_locali": new_state["locali"]})
    else:
        new_state.update({key: old_state[key] for key in ("video_ora", "video_pronti", "video_locali") if key in old_state})
    save_json(COMPLETE_STATE, new_state)
    site = pdf_site(config.get("impostazioni", {}))[0]
    print(f"Menu completo pubblicato: {site}{COMPLETE_PDF}" + (f" e {site}{COMPLETE_VIDEO}" if video else ""))
    # PDF e video cambiati: sulla Pagina si rifà l'UNICO post (immagine del giorno + didascalia con
    # "Ultimo aggiornamento" e i due link), il precedente viene cancellato (vedi daily_summary)
    if summary_settings(config.get("impostazioni", {})).get("facebook", True) and read_json(FACEBOOK_CONFIG, {}).get("token"):
        try:
            daily_summary(config, force=True, refresh_pdf=False)
        except Exception as exc:
            print(f"Post della Pagina non aggiornato: {exc}")
    return True


# ------------------------------------------------------------------------------------------------
# RIASSUNTO DEL GIORNO PER FACEBOOK (vedi LEGGIMI.txt > Riassunto delle 11:30)
# Ogni giorno, al primo giro automatico dalle "ora" in poi (predefinito 11:30), dopo aver
# ricontrollato TUTTE le rosticcerie, Menu.py crea in dati/riassunti/ un'immagine (AAAA-MM-GG.jpg)
# e il testo del post (AAAA-MM-GG.txt) e, se il collegamento ufficiale con Facebook è stato fatto
# (Collega-Facebook.bat), li pubblica sulla Pagina. Impostazioni in locali.json > impostazioni >
# "riassunto": {"attivo": true, "ora": "11:30", "facebook": true}.
# ------------------------------------------------------------------------------------------------
SUMMARIES = DATA / "riassunti"
SUMMARY_STATE = SUMMARIES / "stato.json"   # {"data": "AAAA-MM-GG", "creato": true, "pubblicato": "id del post", ...}
FACEBOOK_CONFIG = DATA / "facebook.json"   # {"pagina_id", "pagina_nome", "token", ...} - resta solo sul PC (dati/ non va su GitHub)
FACEBOOK_PAGE = "MenuRosticcerie"          # Pagina da collegare (nome utente o id)
FACEBOOK_APP_ID = "923658737433113"        # app "Menu rosticcerie Pubblicazione" su Meta for Developers (non segreto)
GRAPH = "https://graph.facebook.com"
SUMMARY_WEEKDAYS = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
# piatti "principali" da mettere per primi nel riassunto (primi e secondi prima dei contorni)
MAIN_DISHES = re.compile(
    r"\b(?:spaghett|orecchiett|cavatell|capunti|strascinat|fricell|lasagn|tortellin|cannellon|riso|risott|farro|"
    r"trofie|fusill|penne|pennett|pasta|gnocch|minestr|zupp|polpett|pollo|capocollo|tagliata|salmone|zampina|"
    r"scaloppin|braciol|bombett|bocconcin|cotolett|parmigian|straccett|pesce|seppi|calamar|baccal)", re.I)


def summary_settings(settings: dict[str, Any]) -> dict[str, Any]:
    # il post è sempre l'immagine riassuntiva (la vecchia voce "formato" non serve più)
    return {"attivo": True, "ora": "11:30", "facebook": True, **settings.get("riassunto", {})}


def all_menus_ready(config: dict[str, Any]) -> bool:
    """Tutte le rosticcerie di locali.json hanno già il menu di oggi?"""
    today = date.today().isoformat()
    done = {item.get("id") for item in read_json(STATE, {}).get("results", []) if item.get("menu_date") == today}
    shops = [shop["id"] for shop in config.get("locali", [])]
    return bool(shops) and all(shop in done for shop in shops)


# Prima di ogni riassunto pubblicato c'è SEMPRE un controllo completo di tutte le rosticcerie
# (giro automatico delle 11:30 con args.tutti, oppure --riassunto): il post non parte con dati vecchi.
def summary_due(settings: dict[str, Any], config: dict[str, Any] | None = None) -> bool:
    """È ora di fare il riassunto di oggi? Una volta al giorno: APPENA tutte le rosticcerie hanno
    il menu di oggi (se si passa config), altrimenti all'ora impostata (11:30) con la situazione
    di quel momento. Se la pubblicazione su Facebook non è riuscita si riprova ai giri successivi
    (al massimo 3 volte)."""
    plan = summary_settings(settings)
    if not plan["attivo"]:
        return False
    state = read_json(SUMMARY_STATE, {})
    if state.get("data") == date.today().isoformat() and not (
            state.get("da_ripubblicare") and int(state.get("tentativi", 0)) < 3):
        return False
    hour, minute = (int(part) for part in str(plan["ora"]).split(":")[:2])
    if datetime.now() >= datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0):
        return True
    return config is not None and all_menus_ready(config)


def clean_menu_text(text: str, shop: dict[str, Any], settings: dict[str, Any]) -> str:
    """Testo letto nella foto con le stesse correzioni del pulsante "Testo" del sito
    (impostazioni > correzioni_ocr, poi "sostituisci" e "togli" del locale)."""
    rules = shop.get("testo", {}) or {}
    for pair in list(settings.get("correzioni_ocr", [])) + list(rules.get("sostituisci", [])):
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            text = text.replace(pair[0], pair[1])
    for word in rules.get("togli", []):
        text = text.replace(word, "")
    return cut_by_rules(text, rules)


def rule_line_match(line: str, pattern: str) -> bool:
    """Come lineMatch del sito: senza maiuscole e accenti la riga COMINCIA con il testo indicato;
    con "re:" davanti è un'espressione regolare cercata in tutta la riga."""
    if not pattern:
        return False
    plain_line = plain(line).strip()
    if pattern.lower().startswith("re:"):
        try:
            return re.search(pattern[3:], plain_line, re.IGNORECASE) is not None
        except re.error:
            return False
    return plain_line.startswith(plain(pattern).strip())


def cut_by_rules(text: str, rules: dict[str, Any]) -> str:
    """Regole "inizia_da" / "inizia_dopo" / "finisce_con" / "finisce_prima_di" del locale (come
    applyRules del pulsante "Testo"): così anche il post del giorno, il PDF e il video non riportano
    le righe di saluto prima del menu (es. Sfizi: "Buongiorno e buon appetito... Ecco il menù del
    giorno") né quelle dopo ("Attenzione!! allergeni"). Se la riga non c'è si tiene tutto."""
    lines = text.split("\n")
    start = 0
    begin = rules.get("inizia_da") or rules.get("inizia_dopo")
    if begin:
        found = next((i for i, line in enumerate(lines) if rule_line_match(line, begin)), None)
        if found is not None:
            start = found if rules.get("inizia_da") else found + 1
    end = len(lines)
    stop = rules.get("finisce_con") or rules.get("finisce_prima_di")
    if stop:
        found = next((i for i in range(start, len(lines)) if rule_line_match(lines[i], stop)), None)
        if found is not None:
            end = found + 1 if rules.get("finisce_con") else found
    return "\n".join(lines[start:end])


# parola finale che dice "il nome del piatto continua alla riga dopo" ("Tagliata di manzo, rucola, grana e")
DANGLING = re.compile(r"(?:[,;]|\b(?:e|ed|con|al|alla|allo|ai|agli|alle|di|del|della|dello|dei|degli|delle|a|in|su|sul|"
                      r"sulla|da|per|tra|fra|o))\s*$", re.IGNORECASE)


def join_dish_lines(lines: list[str]) -> list[str]:
    """Nei menu in foto il nome lungo di un piatto va a capo: "Riso basmati con bresaola, rucola e" +
    "limone". Una riga che finisce con "e", "con", "al", una virgola... continua nella riga seguente
    (saltando righe vuote e prezzi) se quella comincia in minuscolo, oppure se sono entrambe in
    MAIUSCOLO ("TRANCIO DI SALMONE AL" + "PEPE ROSA"). Altrimenti resta tagliata e viene scartata."""
    # un testo su una riga sola con i punti elenco ("Primi • Impanata • Fave e cicorie") = più righe
    rows = [piece.strip() for line in lines for piece in re.split(r"\s*[•●▪]\s*", line or "")]
    joined: list[str] = []
    i = 0
    while i < len(rows):
        line = rows[i]
        i += 1
        while line and DANGLING.search(line):
            j = i
            while j < len(rows) and (not rows[j] or re.fullmatch(r"[€\d\s.,{}]+", rows[j])):
                j += 1  # righe vuote e prezzi ("€ 8,00") in mezzo
            if j >= len(rows):
                break
            following = re.sub(r"^[\s•●·▪\-–_'’*]+", "", rows[j])
            caps = lambda text: (lambda ls: bool(ls) and sum(c.isupper() for c in ls) >= 0.7 * len(ls))(
                re.findall(r"[A-Za-zÀ-ÿ]", text))
            whole_word = re.search(r"[A-Za-zÀ-ÿ]{4,}", following)  # non un pezzo letto male ("str")
            if following and whole_word and (following[0].islower() or (caps(line) and caps(following))):
                line = f"{line} {following}"
                i = j + 1
            else:
                break
        joined.append(line)
    return joined


def summary_dishes(lines: list[str], limit: int = 2) -> list[str]:
    """Dalle righe del menu tiene solo quelle che sono davvero piatti, leggibili e corte
    (scarta pezzi letti male dall'OCR come "vhelloèlla" o "Spagh i"), primi e secondi per primi."""
    found: list[str] = []
    for line in join_dish_lines(lines):
        line = re.sub(r"^[\s•●·▪\-–_'’*]+", "", line or "")
        line = re.sub(r"\s*€\s*\d+(?:[.,]\d+)?|\s*\d+[.,]\d{1,2}\s*€?", "", line)
        line = re.sub(r"\s+,", ",", line).strip(" .,;:")
        if not 5 <= len(line) <= 55 or not DISH_WORDS.search(line) or DANGLING.search(line):
            continue  # troppo corta/lunga, non è un piatto, oppure tagliata a metà ("grana e")
        if re.search(r"[^\wÀ-ÿ\s,'’]", line):
            continue
        letters = re.findall(r"[A-Za-zÀ-ÿ]", line)
        if letters and sum(char.isupper() for char in letters) >= 0.7 * len(letters):  # TUTTO MAIUSCOLO
            line = re.sub(r"\bDl\b", "DI", re.sub(r"\bAl\b", "AI", line))  # OCR: "Dl" = DI
            line = line[0].upper() + line[1:].lower()
        if not line[0].isupper():
            continue
        words = re.findall(r"[A-Za-zÀ-ÿ]+", line)
        if any(len(word) == 1 and word.lower() not in ("e", "a", "o", "è") for word in words):
            continue
        if any(len(word) > 3 and not re.search(r"[aeiouàèéìòù]", word, re.I) for word in words):
            continue
        if any(len(word) > 14 for word in words):
            continue
        if plain(line) not in {plain(item) for item in found}:
            found.append(line)
    found.sort(key=lambda dish: 0 if MAIN_DISHES.search(dish) else 1)
    return found[:limit]


def summary_data(config: dict[str, Any]) -> dict[str, Any]:
    """Locali con il menu di oggi (con due piatti ciascuno) e quelli ancora in attesa."""
    settings = config.get("impostazioni", {})
    shops = {shop["id"]: shop for shop in config.get("locali", [])}
    today = date.today().isoformat()
    ready, waiting = [], []
    for item in read_json(STATE, {}).get("results", []):
        shop = shops.get(item.get("id"))
        if not shop:
            continue
        entry = {"id": shop["id"], "nome": shop.get("nome", ""), "comune": shop_town(shop), "piatti": []}
        if item.get("menu_date") != today:
            waiting.append(entry)
            continue
        if item.get("nota"):
            entry["nota"] = item["nota"]  # es. chiusura
        if item.get("sections"):
            lines = [dish.get("nome", "") for section in item["sections"] for dish in section.get("piatti", [])]
        else:
            picture = ROOT / item["image"] if item.get("image") else None
            text = menu_photo_text(picture, shop)
            lines = clean_menu_text(text, shop, settings).splitlines()
        entry["piatti"] = summary_dishes(lines)
        ready.append(entry)
    towns: dict[str, int] = {}
    for shop in shops.values():
        towns[shop_town(shop)] = towns.get(shop_town(shop), 0) + 1
    # Ordine puro alfabetico (A→Z, senza raggruppare per Comune), come nel menu.pdf
    by_name = lambda entry: sort_key_name(entry["nome"])
    return {"pronti": sorted(ready, key=by_name), "attesa": sorted(waiting, key=by_name),
            "totale": len(shops), "giorno": date.today(), "ora": datetime.now().strftime("%H:%M")}


def summary_text(data: dict[str, Any]) -> str:
    """Testo del post, pensato per il cellulare: una riga per rosticceria con i suoi piatti
    (nell'immagine non ci stanno leggibili), poi chi è in arrivo, link corto e hashtag dei paesi."""
    day = data["giorno"]
    title = f"{SUMMARY_WEEKDAYS[day.weekday()].lower()} {day.day} {list(MONTHS)[day.month - 1]}"
    ready = data["pronti"]
    count = (f"Tutte e {data['totale']} le rosticcerie hanno pubblicato il menu del giorno!"
             if len(ready) == data["totale"] else
             f"{len(ready)} rosticcerie su {data['totale']} hanno già pubblicato il menu del giorno:")
    lines = []
    for entry in ready:
        dishes = " · ".join(entry["piatti"]) or entry.get("nota") or "menu in foto nell'app"
        lines.append(f"✅ {entry['nome']} ({entry['comune']}): {dishes}")
    waiting = ", ".join(entry["nome"] for entry in data["attesa"])
    towns = []
    for entry in ready + data["attesa"]:
        tag = "#" + re.sub(r"[^A-Za-z]", "", unicodedata.normalize("NFKD", entry["comune"]).encode("ascii", "ignore").decode())
        if len(tag) > 1 and tag not in towns:
            towns.append(tag)
    return (f"🍽️ Che si mangia oggi? Ecco i menu di {title}!\n\n{count}\n\n" + "\n".join(lines)
            + (f"\n\n⏳ In arrivo: {waiting}" if waiting else "")
            + "\n\n📄 Tutti i menu completi in un PDF, con indirizzi e numeri per prenotare: tocca «Scopri di più» "
            + f"sulla Pagina oppure {pdf_site()[0]}{COMPLETE_PDF}"
            + f"\n👉 App Menu: {SHORT_URL}\n\n"
            + " ".join(towns + ["#menudelgiorno", "#rosticceria"]))


SHORT_URL = "https://tinyurl.com/menurosticcerie"  # link corto all'app (senza nome e cognome)


def summary_html(data: dict[str, Any], height: int = 1350) -> str:
    """Pagina 1080x1350 da fotografare, PENSATA PER IL CELLULARE: nel feed l'immagine è larga
    circa 390 punti (un terzo), quindi solo scritte grandi (nessuna sotto i 26 px = ~10 punti
    sul telefono). Tutte le rosticcerie su due colonne con logo e nome: chi ha il menu di oggi
    in evidenza con il segno verde, le altre sbiadite con "in arrivo". I piatti stanno nel
    testo del post, dove sul telefono si leggono bene."""
    day = data["giorno"]
    title = f"{SUMMARY_WEEKDAYS[day.weekday()]} {day.day} {list(MONTHS)[day.month - 1]}"
    cards = []
    for entry, ready in [(entry, True) for entry in data["pronti"]] + [(entry, False) for entry in data["attesa"]]:
        logo = ICONS / f"logo-{entry['id']}.jpg"
        picture = f'<img src="{logo.as_uri()}">' if logo.exists() else '<span class="nologo"></span>'
        mark = '<div class="ck">✓</div>' if ready else ""
        state = html.escape(entry["comune"])  # sotto il nome il Comune, per tutti (dal 08/11/2026)
        cards.append(f'<div class="cd{"" if ready else " no"}" data-id="{html.escape(str(entry["id"]))}">{picture}'
                     f'<div class="tx"><div class="n">'
                     f'{html.escape(entry["nome"])}</div><div class="p">{state}</div></div>{mark}</div>')
    count = (f'<b>{len(data["pronti"])} su {data["totale"]}</b> con il menu'
             if len(data["pronti"]) < data["totale"] else f'<b>Tutte e {data["totale"]}</b> con il menu')
    logo = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f'''<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
:root{{--k:1}}*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:1080px;height:{height}px;position:relative;overflow:hidden;background:#f4efe6;color:#1e1a16;padding:46px 44px;
  font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.hd{{display:flex;align-items:center;gap:24px}}
.hd img{{width:120px;height:120px;border-radius:26px;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.1);object-fit:contain}}
.kk{{font-size:32px;letter-spacing:.06em;text-transform:uppercase;color:#b8700a;font-weight:700}}
h1{{font-size:78px;line-height:1;margin:2px 0 0;letter-spacing:-.02em}}
.st{{margin:calc(26px*var(--k)) 0 calc(22px*var(--k));display:flex;align-items:center;gap:18px;font-size:40px;font-weight:700}}
.st b{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-size:58px;color:#1d7f46}}
.pill{{margin-left:auto;background:#1d7f46;color:#fff;border-radius:999px;padding:8px 22px;font-size:34px;font-weight:700}}
.g{{display:grid;grid-template-columns:1fr 1fr;gap:calc(14px*var(--k)) 16px}}
.cd{{display:flex;align-items:center;gap:16px;background:#fff;border-radius:22px;padding:calc(12px*var(--k)) 14px;
  box-shadow:0 3px 10px rgba(60,40,10,.10);min-width:0;border:3px solid #1d7f46}}
.cd.no{{background:#fff8ee;border-color:#e8921e}}  /* in arrivo: cornice arancione, logo a colori */
.cd img,.nologo{{width:calc(104px*var(--k));height:calc(104px*var(--k));border-radius:16px;object-fit:cover;flex:none;background:#eee}}
.tx{{flex:1;min-width:0}}
.n{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800;font-size:calc(38px*var(--k));line-height:1.05;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}}
.cd.no .n{{color:#1e1a16}}
.p{{font-size:calc(28px*var(--k));color:#6b5f52;margin-top:4px}}
.cd.no .p{{color:#b4501a;font-weight:400}}  /* senza menu: Comune in arancione, non grassetto */
.ck{{flex:none;width:58px;height:58px;border-radius:50%;background:#1d7f46;color:#fff;font-size:36px;display:grid;place-items:center;font-weight:700}}
.ft{{position:absolute;left:44px;right:44px;bottom:36px;text-align:center;border-top:3px solid #e3d9c9;padding-top:20px;background:#f4efe6}}
.ft .u{{font-size:52px}}
.ft .u span{{color:#b8700a}}
</style></head><body><div class="c"><div class="corpo">
<div class="hd"><img src="{logo}"><div><div class="kk">Menu di oggi</div><h1 class="D">{html.escape(title)}</h1></div></div>
<div class="st"><span>{count}</span><span class="pill">ore {data["ora"]}</span></div>
<div class="g">{"".join(cards)}</div></div>
<div class="ft"><div class="u D">tinyurl.com/<span>menurosticcerie</span></div></div>
</div></body></html>'''


SUMMARY_W, SUMMARY_H = 1200, 628   # 1.91:1, il formato delle immagini dei post con link di Facebook


def summary_wide_html(data: dict[str, Any]) -> str:
    """Immagine ORIZZONTALE del post del giorno (1200x628, fotografata a doppia risoluzione): è
    l'anteprima del post con link, toccandola si apre menu.pdf. A sinistra logo, data, quanti hanno
    il menu e l'ora; a destra TUTTE le rosticcerie su DUE colonne: con il menu = cornice verde e
    spunta, non ancora = cornice ARANCIONE e "in arrivo", logo sempre a colori."""
    day = data["giorno"]
    weekday, rest = SUMMARY_WEEKDAYS[day.weekday()], f"{day.day} {list(MONTHS)[day.month - 1]}"
    cards = []
    for entry, ready in [(entry, True) for entry in data["pronti"]] + [(entry, False) for entry in data["attesa"]]:
        logo = ICONS / f"logo-{entry['id']}.jpg"
        picture = f'<img src="{logo.as_uri()}">' if logo.exists() else '<span class="nologo"></span>'
        mark = '<div class="ck">✓</div>' if ready else ""
        state = html.escape(entry["comune"])  # sotto il nome il Comune, per tutti (dal 08/11/2026)
        cards.append(f'<div class="cd{"" if ready else " no"}">{picture}<div class="tx"><div class="n">'
                     f'{html.escape(entry["nome"])}</div><div class="p">{state}</div></div>{mark}</div>')
    ready, total = len(data["pronti"]), data["totale"]
    count = f'<b>{ready} su {total}</b>' if ready < total else f'<b>Tutte e {total}</b>'
    logo = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
:root{{--k:1}}*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:{SUMMARY_W}px;height:{SUMMARY_H}px;position:relative;overflow:hidden;background:#f4efe6;color:#1e1a16;
  font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif;display:flex}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.sx{{width:330px;flex:none;padding:28px 22px 22px 28px;display:flex;flex-direction:column}}
.sx img{{width:96px;height:96px;border-radius:22px;background:#fff;box-shadow:0 3px 10px rgba(0,0,0,.1);object-fit:contain}}
.kk{{margin-top:18px;font-size:21px;letter-spacing:.06em;text-transform:uppercase;color:#b8700a;font-weight:700}}
.dd{{font-size:52px;line-height:1;margin-top:4px;letter-spacing:-.02em}}
.st{{margin-top:22px;font-size:28px;font-weight:700;line-height:1.15}}
.st b{{display:block;font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-size:54px;color:#1d7f46}}
.pill{{margin-top:16px;align-self:flex-start;background:#1d7f46;color:#fff;border-radius:999px;padding:7px 18px;font-size:26px;font-weight:700}}
.ft{{margin-top:auto;font-size:21px;font-weight:700;color:#b8700a;line-height:1.2}}
.corpo{{flex:1;padding:18px 22px 18px 0;display:flex;align-items:center}}
.g{{width:100%;display:grid;grid-template-columns:1fr 1fr;gap:calc(9px*var(--k)) 10px}}
.cd{{display:flex;align-items:center;gap:10px;background:#fff;border-radius:14px;padding:calc(5px*var(--k)) 9px;
  box-shadow:0 2px 6px rgba(60,40,10,.10);min-width:0;border:3px solid #1d7f46}}
.cd.no{{background:#fff8ee;border-color:#e8921e}}
.cd img,.nologo{{width:calc(56px*var(--k));height:calc(56px*var(--k));border-radius:10px;object-fit:cover;flex:none;background:#eee}}
.tx{{flex:1;min-width:0}}
.n{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800;font-size:calc(24px*var(--k));line-height:1.05;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.p{{font-size:calc(18px*var(--k));color:#6b5f52;margin-top:1px}}
.cd.no .p{{color:#b4501a;font-weight:400}}  /* senza menu: Comune in arancione, non grassetto */
.ck{{flex:none;width:32px;height:32px;border-radius:50%;background:#1d7f46;color:#fff;font-size:20px;display:grid;place-items:center;font-weight:700}}
</style></head><body><div class="c">
<div class="sx"><img src="{logo}"><div class="kk">Menu di oggi</div><div class="dd D">{html.escape(weekday)}<br>{html.escape(rest)}</div>
<div class="st">{count}con il menu</div><div class="pill">ore {data["ora"]}</div>
<div class="ft">Tocca l'immagine per aprire tutti i menu (PDF)</div></div>
<div class="corpo"><div class="g">{"".join(cards)}</div></div>
</div></body></html>"""


def summary_caption_time() -> str:
    """Ora (hh:mm) dell'ultima pubblicazione di PDF e video, quella scritta nel post del giorno."""
    try:
        return datetime.fromisoformat(read_json(COMPLETE_STATE, {}).get("ora", "")).strftime("%H:%M")
    except (TypeError, ValueError):
        return datetime.now().strftime("%H:%M")


CAPTION_TOP = "_" * 38      # riga sopra i link nella didascalia del post (58 fino al 02/11/2026)
CAPTION_BOTTOM = "_" * 37   # riga sotto i link (57 fino al 02/11/2026)


def hashtag_line(*topics: str) -> str:
    """Crea una riga di hashtag Facebook leggibili, senza accenti, spazi o duplicati."""
    tags = []
    for topic in topics:
        plain = unicodedata.normalize("NFKD", str(topic)).encode("ascii", "ignore").decode()
        words = re.findall(r"[A-Za-z0-9]+", plain)
        tag = "#" + "".join(word[:1].upper() + word[1:] for word in words)
        if len(tag) > 1 and tag.casefold() not in {item.casefold() for item in tags}:
            tags.append(tag)
    return " ".join(tags)


def with_hashtags(text: str, *topics: str) -> str:
    """Mette gli hashtag nell'ultimo rigo; sostituisce un'eventuale vecchia riga di soli hashtag."""
    tag_line = hashtag_line(*topics)
    lines = text.rstrip().splitlines()
    if lines and re.fullmatch(r"\s*(?:#[A-Za-z0-9]+\s*)+", lines[-1]):
        lines[-1] = tag_line
    elif tag_line:
        if lines:
            lines.append("")
        lines.append(tag_line)
    return "\n".join(lines)


def summary_caption(data: dict[str, Any]) -> str:
    """Didascalia del post dei menu, SEMPLIFICATA il 04/11/2026 (voluta da Nino), es.
        https://tinyurl.com/menurostpdf
        Menu 4 novembre ore 09:00
        ==========
        https://tinyurl.com/suggrost
        Suggerisci rosticceria
        ==========
        https://tinyurl.com/menurostmp3
        Ascolta la descrizione di Menu
        ==========
    Primo link = menu.pdf, secondo = suggerisci.html, terzo (dal 07/11/2026) = ascolta.html (Menu.mp3
    in sottofondo mentre si scorrono le pagine), tutti con link corti TinyURL (short_link).
    Data e ora = ultima pubblicazione di PDF e video (dati/completo.json)."""
    try:
        when = datetime.fromisoformat(read_json(COMPLETE_STATE, {}).get("ora", ""))
    except (TypeError, ValueError):
        when = datetime.now()
    pdf = short_link(pdf_site()[0] + COMPLETE_PDF, MENU_PDF_ALIASES)
    lines = [pdf, f"Menu {when.day} {list(MONTHS)[when.month - 1]} ore {when:%H:%M}", CAPTION_LINE]
    suggest = suggest_link()
    if suggest:
        lines += [suggest, "Suggerisci rosticceria", CAPTION_LINE]
    listen = listen_link()
    if listen:
        lines += [listen, "Ascolta la descrizione di Menu", CAPTION_LINE]
    towns = [entry["comune"] for entry in data["pronti"] + data["attesa"]]
    return with_hashtags("\n".join(lines), "menu del giorno", "rosticcerie", *towns)


CAPTION_LINE = "=" * 10   # riga di separazione della didascalia del post dei menu (dal 04/11/2026)


A4_SUMMARY_HEIGHT = round(1080 * 1754 / 1240)   # 1528: pagina riepilogativa con le proporzioni dell'A4


def render_summary(data: dict[str, Any], target: Path, height: int = 1350, scale: float = 1.0,
                   boxes: list | None = None) -> Path:
    """Fotografa la pagina riepilogativa (summary_html, larga 1080) in target: 1080x1350 per il post
    di Facebook, oppure alta A4_SUMMARY_HEIGHT e ingrandita (scale) a 1240x1754 per il PDF/video.
    Le righe si stringono finché tutto sta sopra il piede (tanti locali = righe più basse).
    Con boxes=[] ci mette le zone (in pixel dell'immagine) dei pulsanti delle rosticcerie
    (("locale", id), (x0, y0, x1, y1)) e della scritta tinyurl (("app", ""), ...): servono per i
    link della prima pagina di menu.pdf."""
    page_file = target.with_suffix(".html")
    page_file.write_text(summary_html(data, height), encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": height}, device_scale_factor=scale)
            page.goto(page_file.as_uri(), wait_until="load", timeout=60000)
            try:
                page.evaluate("document.fonts.ready.then(() => true)")
            except Exception:
                pass
            page.evaluate("""() => { const c = document.querySelector('.corpo'), f = document.querySelector('.ft');
                let k = 1; while (k > 0.55 && c.getBoundingClientRect().bottom > f.getBoundingClientRect().top - 16) {
                  k -= 0.05; document.documentElement.style.setProperty('--k', k); } }""")
            page.wait_for_timeout(300)
            if boxes is not None:
                found = page.evaluate("""() => {
                  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
                  return [...document.querySelectorAll('.cd[data-id]')].map(e => ['locale', e.dataset.id, box(e)])
                    .concat([...document.querySelectorAll('.ft .u')].map(e => ['app', '', box(e)])); }""")
                boxes.extend(((kind, key), tuple(v * scale for v in rect)) for kind, key, rect in found)
            page.screenshot(path=str(target), type="jpeg", quality=90)
        finally:
            browser.close()
    return target


def summary_a4_page(config: dict[str, Any], page_of: dict[str, int] | None = None):
    """PRIMO FOGLIO del PDF e prima immagine del video: la stessa pagina riepilogativa del post di
    Facebook (logo, data, "N su 13 con il menu", ora, rosticcerie su due colonne) ma in formato A4
    verticale 1240x1754 come le altre pagine. L'ora è quella di adesso (= ora del PDF).
    Link nel PDF: ogni pulsante di rosticceria porta all'inizio della SUA pagina di menu.pdf
    (page_of = id del locale -> numero di pagina, 1 = questa) e la scritta tinyurl.com/menurosticcerie
    apre l'app."""
    from PIL import Image
    data = summary_data(config)
    data["ora"] = datetime.now().strftime("%H:%M")
    SUMMARIES.mkdir(parents=True, exist_ok=True)
    boxes: list = []
    target = render_summary(data, SUMMARIES / "riepilogo-a4.jpg", A4_SUMMARY_HEIGHT, 1240 / 1080, boxes)
    with Image.open(target) as image:
        fx, fy = 1240 / image.width, 1754 / image.height
        page = image.convert("RGB").resize((1240, 1754), Image.LANCZOS)
    names = {shop.get("id"): shop.get("nome", "") for shop in config.get("locali", [])}
    for (kind, key), (x0, y0, x1, y1) in boxes:
        uri = SHORT_URL if kind == "app" else (f"#pagina={page_of[key]}" if page_of and key in page_of else "")
        tip = "" if kind == "app" else f"Vai al menu di {names.get(key, key)}"
        add_link(page, (x0 * fx, y0 * fy, x1 * fx, y1 * fy), uri, tip)
    return page


def make_summary(config: dict[str, Any]) -> tuple[Path, str] | None:
    """Crea dati/riassunti/AAAA-MM-GG.jpg e .txt. None se oggi nessun locale ha ancora il menu."""
    data = summary_data(config)  # anche con 0 menu: l'immagine mostra tutti "in arrivo"
    SUMMARIES.mkdir(parents=True, exist_ok=True)
    stem = SUMMARIES / date.today().isoformat()
    data["ora"] = summary_caption_time()  # stessa ora della didascalia: ultima pubblicazione del PDF
    text = summary_caption(data)
    stem.with_suffix(".txt").write_text(text, encoding="utf-8")
    image = render_summary(data, stem.with_suffix(".jpg"))  # VERTICALE 1080x1350, intera sul cellulare
    print(f"Riassunto creato: {image.name} ({len(data['pronti'])} su {data['totale']} rosticcerie)")
    return image, text


def facebook_call(path: str, params: dict[str, str] | None = None, files: dict[str, Path] | None = None,
                  version: str = "", base: str = "", method: str = "") -> dict[str, Any]:
    """Chiamata all'interfaccia ufficiale di Facebook (Graph API). Con "files" è un invio multipart
    (foto). Gli errori di Facebook diventano RuntimeError con il messaggio di Facebook."""
    import urllib.error
    import urllib.parse
    url = f"{base or GRAPH}/{version + '/' if version else ''}{path}"
    params = params or {}
    if method == "DELETE":  # cancellazione di un post o di un video della Pagina
        request = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), method="DELETE")
    elif method == "POST" and files is None:  # invio di soli testi (es. un commento)
        request = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode("utf-8"), method="POST")
    elif files is None:  # lettura (GET)
        request = urllib.request.Request(url + ("?" + urllib.parse.urlencode(params) if params else ""))
    else:  # invio di una foto (POST multipart)
        boundary = "----menu" + hashlib.sha1(str(time.time()).encode()).hexdigest()[:16]
        chunks: list[bytes] = []
        for key, value in params.items():
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        for key, file in files.items():
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{file.name}"\r\n'
                          f'Content-Type: {"video/mp4" if file.suffix.lower() == ".mp4" else "image/jpeg"}\r\n\r\n'.encode()
                          + file.read_bytes() + b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        request = urllib.request.Request(url, data=b"".join(chunks), method="POST",
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(request, timeout=900 if files else 90) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read().decode("utf-8")).get("error", {})
        except Exception:
            error = {}
        code = error.get("code")
        message = error.get("message") or str(exc)
        if code == 190:
            raise RuntimeError(f"collegamento Facebook scaduto o revocato ({message}): rifai Collega-Facebook.bat") from exc
        if code in (10, 200) or "permission" in message.lower():
            raise RuntimeError(f"permesso mancante ({message}): rifai Collega-Facebook.bat concedendo "
                               "pages_manage_posts e pages_manage_engagement") from exc
        raise RuntimeError(f"Facebook ha risposto: {message}") from exc


def publish_summary_facebook(image: Path, text: str) -> str:
    """Pubblica la foto con il testo sulla Pagina. Restituisce l'id del post."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        raise LookupError("collegamento Facebook non ancora fatto (Collega-Facebook.bat)")
    params = {"published": "true", "access_token": link["token"]}
    if text:  # senza testo: la foto esce SENZA descrizione (meteo e farmacia)
        params["message"] = text
    answer = facebook_call(f"{link['pagina_id']}/photos", params,
                           files={"source": image}, version=link.get("versione", ""))
    return answer.get("post_id") or answer.get("id", "")


TODAY_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<meta property="og:type" content="website"><meta property="og:title" content="{title}">
<meta property="og:description" content="{description}"><meta property="og:url" content="{url}">
<meta property="og:image" content="{image}"><meta property="og:image:width" content="{width}">
<meta property="og:image:height" content="{height}">
<meta http-equiv="refresh" content="0; url=menu.pdf?v={stamp}"></head>
<body style="font:18px system-ui,sans-serif;margin:2em"><p><a href="menu.pdf?v={stamp}">Apri i menu di oggi (PDF)</a></p>
</body></html>
"""


def publish_summary_link(image: Path, text: str) -> str:
    """Post del giorno come POST CON LINK: l'anteprima è l'immagine orizzontale del riassunto e
    toccandola si apre menu.pdf. Facebook prende l'anteprima dalla pagina oggi.html del sito dei PDF
    (og:image = oggi.jpg), che rimanda subito a menu.pdf. Indirizzo con ?v=<ora> diverso ogni volta,
    così Facebook non usa un'anteprima vecchia. Prima di pubblicare si aspetta che la pagina sia
    online. Restituisce l'id del post."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        raise LookupError("collegamento Facebook non ancora fatto (Collega-Facebook.bat)")
    site = pdf_site()[0]
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    shutil.copy2(image, PDF_SITE_DIR / "oggi.jpg")
    url = f"{site}oggi.html?v={stamp}"
    (PDF_SITE_DIR / "oggi.html").write_text(TODAY_PAGE_HTML.format(
        title="I menu di oggi delle rosticcerie", description=html.escape(text, quote=True), url=url,
        image=f"{site}oggi.jpg?v={stamp}", width=SUMMARY_W * 2, height=SUMMARY_H * 2, stamp=stamp), encoding="utf-8")
    if not publish_pdf_site():
        raise RuntimeError("pagina dell'anteprima non pubblicata sul sito dei PDF")
    for _ in range(36):  # GitHub Pages impiega di solito 30-90 secondi
        try:
            with urllib.request.urlopen(f"{site}oggi.html?controllo={stamp}", timeout=20) as answer:
                if f"v={stamp}" in answer.read().decode("utf-8", "replace"):
                    break
        except Exception:
            pass
        time.sleep(5)
    else:
        print("   la pagina dell'anteprima non risulta ancora online: pubblico lo stesso")
    token, version = link["token"], link.get("versione", "")
    try:  # chiede a Facebook di leggere subito l'anteprima (immagine e titolo)
        facebook_call("", {"id": url, "scrape": "true", "access_token": token}, version=version, method="POST")
    except RuntimeError:
        pass
    # Nessuna descrizione nel post: solo l'anteprima cliccabile che apre il PDF.
    answer = facebook_call(f"{link['pagina_id']}/feed", {"link": url, "access_token": token},
                           version=version, method="POST")
    return answer.get("id", "")


def delete_facebook_posts(ids: list[str]) -> list[str]:
    """Cancella dalla Pagina i post/video indicati (quelli di oggi sostituiti da una nuova
    pubblicazione). Restituisce gli id che NON si sono potuti cancellare."""
    link = read_json(FACEBOOK_CONFIG, {})
    left = []
    for post in ids:
        try:
            facebook_call(post, {"access_token": link.get("token", "")}, version=link.get("versione", ""), method="DELETE")
            print(f"Tolto dalla Pagina: {post}")
        except Exception as exc:
            if "does not exist" in str(exc):
                continue  # già tolto (es. le foto di un post cancellato spariscono con il post)
            print(f"Post precedente {post} non cancellato: {exc}")
            left.append(post)
    return left


LINK_POSTS = DATA / "post-link.json"   # {"pdf": {"post", "commento", "ora"}, "video": {...}}


def link_post_image(title: str, target: Path, note: str = "Il link è nel primo commento") -> Path:
    """Immagine ORIZZONTALE 16:9 (1920x1080) per i post con il link nel commento: logo dell'app,
    la scritta grande (es. "I menu in pdf") e, sotto, dove trovare il link (note: per il post
    "La tua rosticceria" è "I link sono qui sotto, nel testo del post")."""
    from PIL import Image, ImageDraw
    width, height = 1920, 1080
    image = Image.new("RGB", (width, height), (255, 253, 247))
    draw = ImageDraw.Draw(image)
    accent = (232, 146, 30)
    draw.rounded_rectangle((40, 40, width - 40, height - 40), radius=60, outline=accent, width=16)
    side = 300
    if APP_LOGO.is_file():
        with Image.open(APP_LOGO) as logo:
            logo = video_rounded(logo.convert("RGB").resize((side, side), Image.LANCZOS), 48).convert("RGBA")
        image.paste(logo, ((width - side) // 2, 130), logo)
    font, title = video_fit_text(draw, title, 170, True, width - 240)
    draw.text((width / 2, 600), title, font=font, fill=(40, 40, 40), anchor="mm")
    draw.text((width / 2, 760), "Rosticcerie di Putignano e dintorni", font=video_font(64), fill=(90, 90, 90), anchor="mm")
    note_font, note = video_fit_text(draw, note, 64, True, width - 240)
    draw.text((width / 2, 880), note, font=note_font, fill=accent, anchor="mm")
    image.save(target, quality=92)
    return target


def updated_line(key: str = "pdf") -> str:
    """Seconda riga dei post "I menu in pdf" / "I menu in video", es.
    "Aggiornato martedì 20 ottobre 2026 alle ore 21:28 (3/13)": data e ora dell'ultima
    pubblicazione di PDF e video e, tra parentesi, rosticcerie con il menu di oggi / totale
    (dati/completo.json > "ora", "pronti", "locali"). "" se PDF e video non sono ancora stati fatti."""
    state = read_json(COMPLETE_STATE, {})
    if key == "video" and state.get("video_ora"):  # 18/11/2026: il video si rifà solo col Reel
        state = {"ora": state["video_ora"], "pronti": state.get("video_pronti"), "locali": state.get("video_locali")}
        if state["pronti"] is None:
            state.pop("pronti")
    try:
        when = datetime.fromisoformat(state.get("ora", ""))
    except (TypeError, ValueError):
        return ""
    day = f"{SUMMARY_WEEKDAYS[when.weekday()].lower()} {when.day} {list(MONTHS)[when.month - 1]} {when.year}"
    count = f" ({state['pronti']}/{state['locali']})" if "pronti" in state and state.get("locali") else ""
    return f"Aggiornato {day} alle ore {when:%H:%M}{count}"


UPDATED_LINE = re.compile(r"^\s*Aggiornato\b.*$", re.MULTILINE)


def link_text(key: str, current: str = "") -> str:
    """Testo del post "I menu in pdf" / "I menu in video". Si cambia SOLO la riga che comincia con
    "Aggiornato" (vedi updated_line): tutto il resto resta com'è (anche se scritto a mano sulla
    Pagina). Se la riga non c'è viene messa dopo la prima; se il post non ha testo si usa:
        Pdf: https://menurosticcerie.github.io/menu.pdf       (Video: .../video.mp4 per il video)
        Aggiornato martedì 20 ottobre 2026 alle ore 21:28 (3/13)"""
    line = updated_line(key)
    if not current.strip():
        site = pdf_site()[0]
        first = f"Pdf: {site}{COMPLETE_PDF}" if key == "pdf" else f"Video: {site}{COMPLETE_VIDEO}"
        text = f"{first}\n{line}" if line else first
        return with_hashtags(text, "menu del giorno", "rosticcerie", "Putignano")
    if not line:
        return with_hashtags(current, "menu del giorno", "rosticcerie", "Putignano")
    if UPDATED_LINE.search(current):
        text = UPDATED_LINE.sub(line, current, count=1)
    else:
        first, _, rest = current.partition("\n")
        text = f"{first}\n{line}" + (f"\n{rest}" if rest else "")
    return with_hashtags(text, "menu del giorno", "rosticcerie", "Putignano")


def link_comment(key: str) -> str:
    """Testo usato per i commenti ancora presenti sotto i due post (stesso testo del post nuovo)."""
    return link_text(key)


def post_message(post: str, token: str, version: str) -> str | None:
    """Testo attuale di un post della Pagina; None se il post non c'è più (o non si legge)."""
    try:
        return facebook_call(post, {"fields": "message", "access_token": token}, version=version).get("message", "")
    except RuntimeError as exc:
        print(f"   testo del post {post} non letto: {exc}")
        return None


def update_link_comments() -> None:
    """Dopo ogni nuova pubblicazione di PDF e video (publish_complete): nei due post "I menu in pdf"
    e "I menu in video" cambia SOLO la seconda riga del testo ("Aggiornato ... (N/13)"), il resto del
    post non cambia. Se sotto il post c'è ancora un commento con le stesse righe, anche lì si cambia
    solo quella riga; un commento cancellato non viene rifatto."""
    link = read_json(FACEBOOK_CONFIG, {})
    saved = read_json(LINK_POSTS, {})
    if not link.get("token"):
        return
    token, version = link["token"], link.get("versione", "")
    for key in ("pdf", "video"):
        entry = saved.get(key, {})
        if not entry.get("post"):
            continue
        current = post_message(entry["post"], token, version)
        if current is not None:
            text = link_text(key, current)
            if text != current:
                try:
                    facebook_call(entry["post"], {"message": text, "access_token": token}, version=version,
                                  method="POST")
                    print(f"Post \"I menu in {key}\": {updated_line(key)}")
                except RuntimeError as exc:
                    print(f"Post \"I menu in {key}\" NON aggiornato: {exc}")
        comment = entry.get("commento")
        if comment:
            try:
                old = facebook_call(comment, {"fields": "message", "access_token": token}, version=version).get("message", "")
                facebook_call(comment, {"message": link_text(key, old), "access_token": token},
                              version=version, method="POST")
            except RuntimeError as exc:
                if "not found" in str(exc).lower() or "does not exist" in str(exc).lower():
                    entry["commento"] = ""  # commento cancellato a mano: non si rifà
                    save_json(LINK_POSTS, saved)
                else:
                    print(f"Commento del post \"I menu in {key}\" NON aggiornato: {exc}")


def publish_link_posts(force: bool = False, keys: tuple[str, ...] = ("video", "pdf")) -> None:
    """Post-link-Facebook.bat (python Menu.py --post-link): i due post della Pagina con un'immagine
    16:9 ("I menu in pdf" e "I menu in video", link_post_image) e come testo due righe (link_text):
        Pdf: https://menurosticcerie.github.io/menu.pdf
        Aggiornato martedì 20 ottobre 2026 alle ore 21:28 (3/13)
    Se un post c'è già (id in dati/post-link.json) non viene rifatto, salvo force=True: allora se ne
    pubblica uno nuovo CON LO STESSO TESTO del vecchio (cambia solo la riga "Aggiornato") e il
    vecchio viene cancellato.
    ORDINE SULLA PAGINA: PRIMO il post del PDF, SECONDO quello del video, poi gli altri. Su Facebook
    il post più recente sta più in alto, quindi si pubblica prima il video e poi il PDF; dopo ogni
    post del giorno link_posts_after_daily ripubblica il video e poi il PDF, così tornano subito in
    cima nell'ordine giusto. Non ci si affida al "fissa in cima" (via API non è affidabile)."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        print("Collegamento Facebook non ancora fatto: prima Collega-Facebook.bat")
        return
    token, version = link["token"], link.get("versione", "")
    saved = read_json(LINK_POSTS, {})
    titles = {"video": "I menu in video", "pdf": "I menu in pdf"}
    folder = DATA / "post-link"
    folder.mkdir(parents=True, exist_ok=True)
    for key in [key for key in ("video", "pdf") if key in keys]:  # sempre prima il video, poi il PDF
        title = titles[key]
        old = saved.get(key, {})
        if old.get("post") and not force:
            print(f"\"{title}\": post già pubblicato (https://www.facebook.com/{old['post']}), non lo rifaccio.")
            continue
        previous = post_message(old["post"], token, version) if old.get("post") else ""
        text = link_text(key, previous or "")
        image = link_post_image(title, folder / f"{key}.jpg")
        try:
            post = publish_summary_facebook(image, text)
            print(f"\"{title}\": post pubblicato: https://www.facebook.com/{post}\n      " + text.replace("\n", "\n      "))
            entry = {"post": post, "ora": datetime.now().isoformat(timespec="seconds"), "commento": ""}
            if old.get("post"):
                delete_facebook_posts([old["post"]])  # il post vecchio va via
            saved[key] = entry
            save_json(LINK_POSTS, saved)
        except Exception as exc:
            print(f"\"{title}\": post NON pubblicato: {exc}")


def link_posts_after_daily() -> None:
    """Dopo il post del giorno (che su Facebook va in cima, sopra i post vecchi): ripubblica il post
    del video e POI quello del PDF, con lo stesso testo (cambia solo la riga "Aggiornato"), così in
    cima alla Pagina ci sono sempre 1) "I menu in pdf", 2) "I menu in video", poi tutti gli altri.
    Solo se i post sono già stati creati con --post-link."""
    saved = read_json(LINK_POSTS, {})
    if not saved.get("video", {}).get("post") and not saved.get("pdf", {}).get("post"):
        return
    publish_link_posts(force=True, keys=("video", "pdf"))

def clean_facebook_posts() -> None:
    """Pulisci-Facebook.bat (python Menu.py --pulisci-facebook): sulla Pagina deve restare UN SOLO
    post, quello con l'immagine del giorno e i link a PDF e video (il più recente pubblicato dal
    programma, dati/riassunti/pubblicati.json). Elenca TUTTI gli altri post e, dopo la conferma
    (s + Invio), li cancella insieme alle loro foto/video. Non tocca i cambi di immagine di copertina
    e del profilo (cancellandoli sparirebbero copertina e logo della Pagina)."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        print("Collegamento Facebook non ancora fatto: prima Collega-Facebook.bat")
        return
    token, version = link["token"], link.get("versione", "")
    keep_id = (read_json(SUMMARY_HISTORY, []) or [read_json(SUMMARY_STATE, {}).get("pubblicato", "")])[0]
    if not keep_id:
        print("Non so ancora qual è il post da tenere: prima premi \"Pubblica FB\" nel Monitor.")
        return
    fields = "id,created_time,message,story,attachments{media_type,target,subattachments{target,media_type}}"
    posts: list[dict[str, Any]] = []
    try:
        answer = facebook_call(f"{link['pagina_id']}/posts", {"fields": fields, "limit": "50", "access_token": token},
                               version=version)
        for _ in range(40):  # al massimo 2000 post
            posts += answer.get("data", [])
            after = answer.get("paging", {}).get("cursors", {}).get("after")
            if not after or not answer.get("paging", {}).get("next"):
                break
            answer = facebook_call(f"{link['pagina_id']}/posts", {"fields": fields, "limit": "50", "after": after,
                                                                  "access_token": token}, version=version)
    except RuntimeError as exc:
        print(f"Non riesco a leggere i post della Pagina: {exc}")
        return
    weather_ids = set(read_json(WEATHER_HISTORY, [])[:1])  # il post del meteo di oggi resta
    news_ids = set(read_json(NEWS_HISTORY, [])[:1])  # e il post orario delle notizie
    pharmacy_ids = set(read_json(PHARMACY_HISTORY, [])[:1])  # e la farmacia del prossimo weekend
    pharmacy_ids |= {read_json(FAVORITES_STATE, {}).get("pubblicato", "")} - {""}  # e "La tua rosticceria"
    pharmacy_ids |= set(read_json(FREQUENCY_HISTORY, [])[:1])  # e "Chi pubblica il menu" (11/11/2026)
    page_photo = re.compile(r"copertina|immagine del profilo|foto del profilo|cover photo|profile picture", re.I)
    remove, keep = [], []
    for post in posts:
        message = post.get("message") or ""
        first = next((line.strip() for line in message.splitlines() if line.strip()), "") or post.get("story", "")
        media = []
        for item in post.get("attachments", {}).get("data", []):
            for sub in item.get("subattachments", {}).get("data", []) or [item]:
                if sub.get("target", {}).get("id"):
                    media.append(sub["target"]["id"])
        if post["id"] == keep_id or post["id"] in news_ids or post["id"] in weather_ids or post["id"] in pharmacy_ids or (
                not message and page_photo.search(post.get("story", ""))):
            keep.append((post, first, []))
        else:
            remove.append((post, first, media))
    def show(rows):
        for post, first, media in rows:
            print(f"  {post.get('created_time', '')[:16].replace('T', ' ')}  {first[:80] or '(senza testo)'}")
    print(f"\nPost sulla Pagina: {len(posts)}.\n\nRESTANO ({len(keep)}): Menu, Chi pubblica il menu, News, Meteo, "
          "Farmacia, La tua rosticceria e i cambi di copertina/profilo")
    show(keep)
    print(f"\nDA CANCELLARE ({len(remove)}):")
    show(remove)
    if not remove:
        print("\nNiente da cancellare.")
        return
    if input(f"\nCancello dalla Pagina questi {len(remove)} post? Scrivi s e premi Invio: ").strip().lower() != "s":
        print("Non ho cancellato niente.")
        return
    gone = 0
    for post, first, media in remove:
        if not delete_facebook_posts([post["id"]]):
            gone += 1
        if media:
            delete_facebook_posts(media)  # foto/video caricati per il post (altrimenti restano negli album)
    save_json(LINK_POSTS, {})  # i vecchi post "I menu in pdf" / "I menu in video" non ci sono più
    print(f"\nCancellati {gone} post su {len(remove)}.")


SUMMARY_HISTORY = SUMMARIES / "pubblicati.json"   # id dei post del giorno ancora sulla Pagina


def summary_history() -> list[str]:
    """Id dei post del giorno pubblicati finora (di tutti i giorni): quelli salvati in
    dati/riassunti/pubblicati.json più quelli scritti nel registro dati/automatico.log
    ("Riassunto pubblicato su Facebook: https://www.facebook.com/<id>"), così si trovano anche i
    post pubblicati dalle versioni precedenti del programma."""
    ids = list(read_json(SUMMARY_HISTORY, []))
    try:
        text = AUTO_LOG.read_text(encoding="utf-8", errors="replace")
        ids += re.findall(r"(?:Riassunto|Post del giorno) pubblicato su Facebook: https://www\.facebook\.com/(\d+_\d+)", text)
    except OSError:
        pass
    return list(dict.fromkeys(ids))


def keep_only_summary(newest: str) -> None:
    """Sulla Pagina deve esserci UN SOLO post del giorno, il più recente: tutti gli altri (anche dei
    giorni precedenti) vengono cancellati. Quelli che non si riescono a cancellare restano in
    pubblicati.json e si riprova la volta dopo."""
    old = [post for post in summary_history() if post != newest]
    left = delete_facebook_posts(old) if old else []
    save_json(SUMMARY_HISTORY, [newest] + left)


def daily_summary(config: dict[str, Any], force: bool = False, refresh_pdf: bool = True) -> None:
    """Riassunto del giorno: crea immagine e testo e (se collegato) li pubblica su Facebook.
    Lo stato di oggi è in dati/riassunti/stato.json, così il post non parte due volte."""
    plan = summary_settings(config.get("impostazioni", {}))
    state = read_json(SUMMARY_STATE, {})
    if state.get("data") != date.today().isoformat():
        state = {"data": date.today().isoformat(), "tentativi": 0}
    if state.get("pubblicato") and not force:
        print(f"Riassunto di oggi già pubblicato su Facebook (post {state['pubblicato']})")
        return
    previous = state.get("pubblicato", "")  # post di oggi già sulla Pagina: verrà sostituito
    if refresh_pdf:
        try:  # PDF aggiornato prima del post (didascalia e immagine dicono l'ora del PDF)
            before = read_json(COMPLETE_STATE, {}).get("ora")
            publish_complete(config)
            if read_json(COMPLETE_STATE, {}).get("ora") != before:
                return  # PDF e video rifatti: publish_complete ha già ripubblicato il post
        except Exception as exc:
            print(f"PDF non aggiornato prima del post del giorno: {exc}")
    TIMER["fase"] = time.time()
    made = make_summary(config)
    tick("immagine del post del giorno")
    if not made:
        state.update({"creato": False, "da_ripubblicare": True})
        save_json(SUMMARY_STATE, state)
        return
    image, text = made
    state.update({"creato": True, "immagine": image.name, "ora": datetime.now().strftime("%H:%M"), "da_ripubblicare": False})
    # il post è SEMPRE l'immagine riassuntiva con il testo (dal 20/10/2026 niente più foto singole
    # dei menu né video: i menu completi sono nel PDF del pulsante "Scopri di più" della Pagina)
    previous_photos = state.get("foto_ids", [])  # foto di un vecchio post di oggi con le foto dei menu
    for old_key in ("video", "foto"):
        state.pop(old_key, None)
    state["foto_ids"] = []
    if plan.get("facebook", True):
        try:
            if read_json(FACEBOOK_CONFIG, {}).get("token"):
                state["tentativi"] = int(state.get("tentativi", 0)) + 1
            # dal 22/10/2026 sulla Pagina c'è UN SOLO post: questa immagine con i link a PDF e video
            state["pubblicato"] = publish_summary_facebook(image, text)  # foto verticale intera
            state["pubblicato_alle"] = datetime.now().isoformat(timespec="seconds")  # per menus_on_top
            print(f"Post del giorno pubblicato su Facebook: https://www.facebook.com/{state['pubblicato']}\n   {text}")
            keep_only_summary(state["pubblicato"])  # un solo post del giorno sulla Pagina
            state.pop("errore", None)
            state["tentativi"] = 0
            # una nuova pubblicazione nello stesso giorno (pulsante Pubblica FB) SOSTITUISCE quella di
            # prima: i post precedenti di oggi vengono tolti dalla Pagina, così non ci sono doppioni
            # (anche le foto caricate per il post precedente, che altrimenti resterebbero negli album)
            keep = {state["pubblicato"], *state.get("foto_ids", [])}
            old = [post for post in state.get("precedenti", []) + [previous] + previous_photos if post and post not in keep]
            state["precedenti"] = delete_facebook_posts(list(dict.fromkeys(old)))
            tick("pubblicazione su Facebook")
        except LookupError as exc:
            state["errore"] = str(exc)
            print(f"Riassunto NON pubblicato: {exc}. Immagine e testo sono in dati/riassunti")
        except Exception as exc:  # rete, Facebook: si riprova al giro successivo (max 3 volte)
            state.update({"errore": str(exc), "da_ripubblicare": True})
            print(f"Riassunto NON pubblicato su Facebook: {exc}")
            notify_phone(f"Riassunto Facebook non pubblicato: {str(exc)[:120]}")
    save_json(SUMMARY_STATE, state)


# ================================================================================================
# POST DEL METEO (dal 02/11/2026): ogni mattina, al primo giro automatico dalle 08:00, una foto
# verticale 1080x1350 con il meteo di oggi a Putignano, con la stessa grafica del Menu (colori,
# caratteri, logo). Dati gratuiti e senza chiave da Open-Meteo (https://open-meteo.com, licenza
# CC BY 4.0: va citata, lo fanno immagine e didascalia). Sulla Pagina resta UN SOLO post del meteo
# (quello di oggi): i precedenti vengono cancellati. Pubblicato PRIMA del controllo delle
# rosticcerie, così il post del giorno con i menu (rifatto a ogni giro con novità) resta in cima.
# ================================================================================================
WEATHER = DATA / "meteo"
WEATHER_STATE = WEATHER / "stato.json"          # {"data", "pubblicato", "tentativi", "errore"?...}
WEATHER_HISTORY = WEATHER / "pubblicati.json"   # id dei post del meteo ancora sulla Pagina
WEATHER_API = "https://api.open-meteo.com/v1/forecast"
# fasce orarie della striscia in basso: (nome, ora)
WEATHER_SLOTS = (("Mattina", 9), ("Pranzo", 13), ("Pomeriggio", 17), ("Sera", 21))
# codici WMO di Open-Meteo -> (descrizione, tipo di icona)
WEATHER_CODES = {
    0: ("Sereno", "sole"), 1: ("Quasi sereno", "sole"), 2: ("Poco nuvoloso", "sole_nuvole"),
    3: ("Nuvoloso", "nuvole"), 45: ("Nebbia", "nebbia"), 48: ("Nebbia con brina", "nebbia"),
    51: ("Pioggerella", "pioggia"), 53: ("Pioggerella", "pioggia"), 55: ("Pioggerella fitta", "pioggia"),
    56: ("Pioggerella gelata", "pioggia"), 57: ("Pioggerella gelata", "pioggia"),
    61: ("Pioggia debole", "pioggia"), 63: ("Pioggia", "pioggia"), 65: ("Pioggia forte", "pioggia"),
    66: ("Pioggia gelata", "pioggia"), 67: ("Pioggia gelata", "pioggia"),
    71: ("Neve debole", "neve"), 73: ("Neve", "neve"), 75: ("Neve forte", "neve"), 77: ("Nevischio", "neve"),
    80: ("Rovesci", "rovesci"), 81: ("Rovesci", "rovesci"), 82: ("Rovesci forti", "rovesci"),
    85: ("Rovesci di neve", "neve"), 86: ("Rovesci di neve", "neve"),
    95: ("Temporale", "temporale"), 96: ("Temporale con grandine", "temporale"),
    99: ("Temporale con grandine", "temporale"),
}
WET_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99}
# venti con il nome che si usa in Puglia (da dove arrivano): N, NE, E, SE, S, SO, O, NO
WIND_NAMES = ("tramontana", "grecale", "levante", "scirocco", "ostro", "libeccio", "ponente", "maestrale")
WIND_FROM = ("nord", "nord-est", "est", "sud-est", "sud", "sud-ovest", "ovest", "nord-ovest")
# sfondo della parte alta secondo il tempo (dal colore del cielo al crema del Menu)
WEATHER_SKY = {"sole": "#ffd982", "sole_nuvole": "#ffe3a3", "nuvole": "#d9dde3", "nebbia": "#e2e0dc",
               "pioggia": "#bccbdc", "rovesci": "#c4d2e2", "temporale": "#a9b2c4", "neve": "#e6eef6"}


def weather_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """impostazioni > "meteo" di locali.json (tutte facoltative): attivo, ora (da quando si
    pubblica), fino_alle (dopo quest'ora, se il PC era spento, il post di oggi si salta),
    facebook, luogo, latitudine, longitudine."""
    return {"attivo": True, "ora": "08:00", "fino_alle": "12:00", "facebook": True, "luogo": "Putignano",
            "latitudine": 40.8510, "longitudine": 17.1220, **settings.get("meteo", {})}


def clock_today(text: str) -> datetime:
    hour, minute = (int(part) for part in str(text).split(":")[:2])
    return datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)


def weather_due(settings: dict[str, Any]) -> bool:
    """È ora del post del meteo? Una volta al giorno, tra "ora" e "fino_alle". Se Facebook non ha
    risposto si riprova ai giri successivi (al massimo 3 volte)."""
    plan = weather_settings(settings)
    if not plan["attivo"] or not plan["facebook"]:
        return False
    state = read_json(WEATHER_STATE, {})
    if state.get("data") == date.today().isoformat() and (
            state.get("pubblicato") or int(state.get("tentativi", 0)) >= 3):
        return False
    return clock_today(plan["ora"]) <= datetime.now() <= clock_today(plan["fino_alle"])


def certifi_context(upgrade: bool = False):
    """Contesto SSL con i certificati aggiornati del pacchetto certifi (installato o aggiornato da
    solo con pip). Serve quando i certificati di Windows usati da Python sono vecchi
    ("certificate has expired" / CERTIFICATE_VERIFY_FAILED). None se certifi non si può avere."""
    import ssl
    if upgrade:
        print("Aggiorno i certificati di sicurezza di Python (certifi)...")
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "certifi"], check=False)
    for attempt in range(2):
        try:
            import importlib
            import certifi
            if upgrade:
                certifi = importlib.reload(certifi)
            return ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            if attempt == 0:
                print("Installo certifi (certificati di sicurezza aggiornati, serve una sola volta)...")
                subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "certifi"], check=False)
    return None


def weather_fetch(plan: dict[str, Any]) -> dict[str, Any]:
    """Previsioni di OGGI da Open-Meteo (giornaliere + orarie), ora di Roma.
    Se i certificati di Python sul PC sono scaduti si usano quelli di certifi (installato o
    aggiornato da solo); come ultima possibilità http semplice (sono previsioni pubbliche, nessun
    dato personale viaggia)."""
    import ssl
    import urllib.parse
    query = urllib.parse.urlencode({
        "latitude": plan["latitudine"], "longitude": plan["longitudine"], "timezone": "Europe/Rome",
        "forecast_days": 1, "wind_speed_unit": "kmh",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                 "precipitation_sum,wind_speed_10m_max,wind_gusts_10m_max,wind_direction_10m_dominant,"
                 "sunrise,sunset,uv_index_max",
        "hourly": "temperature_2m,weather_code,precipitation_probability,is_day",
    })
    url = f"{WEATHER_API}?{query}"
    # modi di collegarsi, in ordine: certificati del PC, certifi, certifi aggiornato, http semplice
    ways = [lambda: (url, None), lambda: (url, certifi_context()), lambda: (url, certifi_context(upgrade=True)),
            lambda: (url.replace("https://", "http://", 1), None)]
    last: Exception | None = None
    for way in ways:
        for attempt in range(2):
            try:
                address, context = way()
                if address.startswith("https://") and context is None and way is not ways[0]:
                    break  # certifi non disponibile: si passa al modo successivo
                with urllib.request.urlopen(address, timeout=30, context=context) as answer:
                    if way is not ways[0]:
                        print(f"   meteo letto con il modo n. {ways.index(way) + 1} (certificati del PC non validi)")
                    return json.loads(answer.read().decode("utf-8"))
            except Exception as exc:
                last = exc
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(exc).upper():
                    break  # problema di certificati: inutile riprovare allo stesso modo
                time.sleep(5 * (attempt + 1))  # rete lenta al risveglio del PC: si riprova
    raise RuntimeError(f"Open-Meteo non risponde: {last}")


def weather_data(plan: dict[str, Any], raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dati pronti per immagine e testo (numeri arrotondati, nomi in italiano)."""
    raw = raw or weather_fetch(plan)
    daily, hourly = raw["daily"], raw["hourly"]
    hours = {int(stamp[11:13]): index for index, stamp in enumerate(hourly["time"])}
    code = int(daily["weather_code"][0])
    rain = int(daily.get("precipitation_probability_max", [0])[0] or 0)
    if code in WET_CODES and rain < 35:
        # il codice del giorno è il "peggiore": per poche gocce improbabili si usa il tempo più
        # frequente tra le 8 e le 20
        day_codes = [int(hourly["weather_code"][hours[h]]) for h in range(8, 21) if h in hours]
        dry = [value for value in day_codes if value not in WET_CODES]
        if dry:
            code = max(set(dry), key=dry.count)
    label, kind = WEATHER_CODES.get(code, ("Variabile", "sole_nuvole"))
    slots = []
    for name, hour in WEATHER_SLOTS:
        if hour in hours:
            index = hours[hour]
            slot_code = int(hourly["weather_code"][index])
            slots.append({"nome": name, "ora": f"{hour:02d}", "temp": round(hourly["temperature_2m"][index]),
                          "pioggia": int(hourly["precipitation_probability"][index] or 0),
                          "tipo": WEATHER_CODES.get(slot_code, ("", "sole_nuvole"))[1],
                          "giorno": bool(hourly["is_day"][index])})
    direction = daily.get("wind_direction_10m_dominant", [None])[0]
    sector = int(((float(direction) + 22.5) % 360) // 45) if direction is not None else None
    return {"luogo": plan["luogo"], "giorno": date.today(), "codice": code, "testo": label, "tipo": kind,
            "max": round(daily["temperature_2m_max"][0]), "min": round(daily["temperature_2m_min"][0]),
            "pioggia": rain, "mm": round(float(daily.get("precipitation_sum", [0])[0] or 0), 1),
            "vento": round(daily.get("wind_speed_10m_max", [0])[0] or 0),
            "raffiche": round(daily.get("wind_gusts_10m_max", [0])[0] or 0),
            "vento_nome": WIND_NAMES[sector] if sector is not None else "",
            "vento_da": WIND_FROM[sector] if sector is not None else "",
            "alba": str(daily["sunrise"][0])[11:16], "tramonto": str(daily["sunset"][0])[11:16],
            "uv": round(daily.get("uv_index_max", [0])[0] or 0), "fasce": slots}


def weather_advice(data: dict[str, Any]) -> str:
    """Il consiglio della giornata, una frase semplice."""
    if data["tipo"] == "temporale" or data["pioggia"] >= 60 or data["mm"] >= 2:
        advice = "Porta l'ombrello"
    elif data["pioggia"] >= 30:
        advice = "Ombrello in borsa, non si sa mai"
    else:
        advice = "Niente ombrello oggi"
    if data["raffiche"] >= 50:
        advice += ", e tieniti forte: c'è vento"
    elif data["max"] >= 32:
        advice += ", e bevi tanta acqua: fa caldo"
    elif data["min"] <= 4:
        advice += ", e copriti bene: fa freddo"
    elif data["uv"] >= 8:
        advice += ", e occhio al sole"
    return advice


def weather_icon(kind: str, day: bool = True) -> str:
    """Icona SVG disegnata qui (stile del Menu: forme piene e morbide, niente emoji)."""
    sun = ('<g><circle cx="50" cy="50" r="19" fill="#f6a723"/>' + "".join(
        f'<rect x="47" y="12" width="6" height="13" rx="3" fill="#f6a723" transform="rotate({a} 50 50)"/>'
        for a in range(0, 360, 45)) + "</g>")
    moon = '<path d="M60 22a28 28 0 1 0 22 42A24 24 0 0 1 60 22z" fill="#8a97b5"/>'
    small_sun = f'<g transform="translate(-8 -10) scale(.78)">{sun if day else moon}</g>'
    cloud = ('<path d="M30 78h44a16 16 0 0 0 1-32 22 22 0 0 0-42-4 16 16 0 0 0-3 36z" '
             'fill="{c}" stroke="#ffffff" stroke-width="3"/>')
    drops = "".join(f'<path d="M{x} 84l-4 9a4 4 0 0 0 8 0z" fill="#2f78c4"/>' for x in (36, 50, 64))
    flakes = "".join(f'<circle cx="{x}" cy="{y}" r="3.6" fill="#7ea6d8"/>'
                     for x, y in ((36, 88), (50, 94), (64, 88)))
    bolt = '<path d="M52 72l-12 18h9l-5 14 15-20h-9l6-12z" fill="#f6a723" stroke="#fff" stroke-width="2"/>'
    fog = "".join(f'<rect x="{x}" y="{y}" width="{w}" height="7" rx="3.5" fill="#9aa1aa"/>'
                  for x, y, w in ((20, 42, 60), (14, 56, 72), (24, 70, 56)))
    body = {
        "sole": sun if day else moon,
        "sole_nuvole": small_sun + cloud.format(c="#e9edf2"),
        "nuvole": '<g transform="translate(10 -12) scale(.8)">' + cloud.format(c="#c9d0d9") + "</g>"
                  + cloud.format(c="#e1e6ec"),
        "nebbia": fog,
        "pioggia": cloud.format(c="#c3ccd7") + drops,
        "rovesci": small_sun + cloud.format(c="#d3dae2") + drops,
        "temporale": cloud.format(c="#a8b2c0") + bolt,
        "neve": cloud.format(c="#dfe5ec") + flakes,
    }.get(kind, small_sun + cloud.format(c="#e9edf2"))
    return f'<svg viewBox="0 0 100 106" xmlns="http://www.w3.org/2000/svg">{body}</svg>'


def weather_html(data: dict[str, Any]) -> str:
    """Pagina 1080x1350 da fotografare, PENSATA PER IL CELLULARE (nel feed è larga ~390 punti:
    nessuna scritta sotto i 28 px). In alto il cielo di oggi (colore secondo il tempo), poi la
    giornata in quattro fasce, vento/alba/tramonto e il consiglio; in fondo solo la fonte
    (dal 02/11/2026 senza il richiamo "E a pranzo? I menu delle rosticcerie su ...")."""
    day = data["giorno"]
    title = f"{SUMMARY_WEEKDAYS[day.weekday()]} {day.day} {list(MONTHS)[day.month - 1]}"
    sky = WEATHER_SKY.get(data["tipo"], "#ffe3a3")
    slots = "".join(
        f'<div class="sl"><div class="sn">{html.escape(slot["nome"])}</div><div class="si">'
        f'{weather_icon(slot["tipo"], slot["giorno"])}</div><div class="st D">{slot["temp"]}°</div>'
        f'<div class="sp{" hi" if slot["pioggia"] >= 40 else ""}">'
        f'pioggia {slot["pioggia"]}%</div></div>' for slot in data["fasce"])
    wind = f'{data["vento"]} km/h'
    wind_label = f'Vento · {data["vento_nome"]}' if data["vento_nome"] else "Vento"
    logo = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f'''<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:1080px;height:1350px;position:relative;overflow:hidden;color:#1e1a16;padding:46px 44px;
  background:linear-gradient(180deg,{sky} 0,#f4efe6 640px);font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.hd{{display:flex;align-items:center;gap:24px}}
.hd img{{width:120px;height:120px;border-radius:26px;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.1);object-fit:contain}}
.kk{{font-size:32px;letter-spacing:.06em;text-transform:uppercase;color:#8a5306;font-weight:700}}
h1{{font-size:78px;line-height:1;margin:2px 0 0;letter-spacing:-.02em}}
.hero{{display:flex;align-items:center;gap:40px;margin-top:70px;padding-left:10px}}
.big{{width:280px;height:280px;flex:none;filter:drop-shadow(0 8px 14px rgba(60,40,10,.15))}}
.big svg{{width:100%;height:100%}}
.cond{{font-size:62px;line-height:1.05;letter-spacing:-.01em}}
.tt{{display:flex;align-items:baseline;gap:26px;margin-top:14px}}
.mx{{font-size:150px;line-height:.9;color:#c2410c;letter-spacing:-.04em}}
.mn{{font-size:72px;line-height:1;color:#2f78c4;letter-spacing:-.02em}}
.lb{{font-size:28px;font-weight:700;color:#6b5f52;text-transform:uppercase;letter-spacing:.05em;display:block}}
.g{{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-top:70px}}
.sl{{background:#fff;border-radius:24px;padding:24px 10px 26px;text-align:center;box-shadow:0 3px 10px rgba(60,40,10,.10)}}
.sn{{font-size:30px;font-weight:700;color:#6b5f52}}
.si{{width:120px;height:120px;margin:6px auto 0}}.si svg{{width:100%;height:100%}}
.st{{font-size:64px;line-height:1}}
.sp{{font-size:28px;color:#6b5f52;margin-top:6px}}.sp.hi{{color:#2f78c4;font-weight:700}}
.inf{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:14px;margin-top:22px}}
.in{{background:#fff;border-radius:22px;padding:16px 20px;box-shadow:0 3px 10px rgba(60,40,10,.10)}}
.in b{{display:block;font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-size:42px;line-height:1.1}}
.in span{{font-size:28px;color:#6b5f52;font-weight:700}}
.tip{{margin-top:50px;background:#1d7f46;color:#fff;border-radius:26px;padding:24px 30px;font-size:44px;
  font-weight:700;line-height:1.15;display:flex;align-items:center;gap:20px}}
.tip i{{font-style:normal;font-size:52px}}
.ft{{position:absolute;left:44px;right:44px;bottom:34px;text-align:center}}
.ft .q{{font-size:34px;font-weight:700;color:#6b5f52}}
.ft .u{{font-size:52px;margin-top:2px}}.ft .u span{{color:#b8700a}}
.ft .src{{font-size:24px;color:#9a8f82}}
</style></head><body><div class="c">
<div class="hd"><img src="{logo}"><div><div class="kk">Meteo a {html.escape(data["luogo"])}</div>
<h1 class="D">{html.escape(title)}</h1></div></div>
<div class="hero"><div class="big">{weather_icon(data["tipo"])}</div><div>
<div class="cond D">{html.escape(data["testo"])}</div>
<div class="tt"><div><span class="lb">massima</span><span class="mx D">{data["max"]}°</span></div>
<div><span class="lb">minima</span><span class="mn D">{data["min"]}°</span></div></div></div></div>
<div class="g">{slots}</div>
<div class="inf"><div class="in"><span>{html.escape(wind_label)}</span><b>{html.escape(wind)}</b></div>
<div class="in"><span>Alba</span><b>{data["alba"]}</b></div><div class="in"><span>Tramonto</span><b>{data["tramonto"]}</b></div></div>
<div class="tip"><i>{"☂" if not weather_advice(data).startswith("Niente") else "👍"}</i>
<span>{html.escape(weather_advice(data))}</span></div>
<div class="ft"><div class="src">Previsioni: Open-Meteo.com</div></div>
</div></body></html>'''


def weather_caption(data: dict[str, Any]) -> str:
    """Didascalia del post del meteo, MASSIMA SEMPLICITÀ (voluta da Nino il 02/11/2026), es.
    "Putignano, il meteo di oggi, lunedì 2 novembre." Tutto il resto è nell'immagine (anche la
    fonte Open-Meteo, obbligatoria per la licenza)."""
    day = data["giorno"]
    text = (f"{data['luogo']}, il meteo di oggi, {SUMMARY_WEEKDAYS[day.weekday()].lower()} "
            f"{day.day} {list(MONTHS)[day.month - 1]}.")
    return with_hashtags(text, "meteo", data["luogo"], "previsioni del tempo")


def render_weather(data: dict[str, Any], target: Path) -> Path:
    """Fotografa weather_html in target (JPEG 1080x1350)."""
    page_file = target.with_suffix(".html")
    page_file.write_text(weather_html(data), encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1350})
            page.goto(page_file.as_uri(), wait_until="load", timeout=60000)
            try:
                page.evaluate("document.fonts.ready.then(() => true)")
            except Exception:
                pass
            page.wait_for_timeout(300)
            page.screenshot(path=str(target), type="jpeg", quality=90)
        finally:
            browser.close()
    return target


def make_weather(config: dict[str, Any]) -> tuple[Path, str]:
    """Crea dati/meteo/AAAA-MM-GG.jpg e .txt (immagine e didascalia del post del meteo)."""
    plan = weather_settings(config.get("impostazioni", {}))
    data = weather_data(plan)
    WEATHER.mkdir(parents=True, exist_ok=True)
    stem = WEATHER / date.today().isoformat()
    text = weather_caption(data)
    stem.with_suffix(".txt").write_text(text, encoding="utf-8")
    image = render_weather(data, stem.with_suffix(".jpg"))
    print(f"Meteo creato: {image.name} ({data['testo']}, {data['min']}°/{data['max']}°, pioggia {data['pioggia']}%)")
    return image, text


def weather_post(config: dict[str, Any], force: bool = False) -> None:
    """Post del meteo sulla Pagina: una volta al giorno (weather_due) oppure subito con force
    (--meteo). Toglie dalla Pagina i post del meteo precedenti: ne resta uno solo, quello di oggi."""
    plan = weather_settings(config.get("impostazioni", {}))
    if not force and not weather_due(config.get("impostazioni", {})):
        return
    state = read_json(WEATHER_STATE, {})
    if state.get("data") != date.today().isoformat():
        state = {"data": date.today().isoformat(), "tentativi": 0}
    TIMER["fase"] = time.time()
    state["tentativi"] = int(state.get("tentativi", 0)) + 1
    try:
        image, text = make_weather(config)
        if not plan["facebook"]:
            return
        # Tutto è già nell'immagine: nella descrizione resta soltanto l'ultimo rigo di hashtag.
        state["pubblicato"] = publish_summary_facebook(image, text.splitlines()[-1])
        state["ora"] = datetime.now().strftime("%H:%M")
        state["pubblicato_alle"] = datetime.now().isoformat(timespec="seconds")
        state.pop("errore", None)
        state["tentativi"] = 0  # ora il meteo esce ogni ora: si contano solo gli errori di fila
        print(f"Meteo pubblicato su Facebook: https://www.facebook.com/{state['pubblicato']}")
        old = [post for post in read_json(WEATHER_HISTORY, []) if post != state["pubblicato"]]
        save_json(WEATHER_HISTORY, [state["pubblicato"]] + (delete_facebook_posts(old) if old else []))
        tick("post del meteo")
    except LookupError as exc:  # Facebook non collegato: non serve riprovare
        state.update({"errore": str(exc), "tentativi": 3})
        print(f"Meteo NON pubblicato: {exc}")
    except Exception as exc:  # rete, Open-Meteo, Facebook: si riprova al giro dopo (max 3 volte)
        state["errore"] = str(exc)
        print(f"Meteo NON pubblicato: {exc}")
        if int(state.get("tentativi", 0)) >= 3:
            notify_phone(f"Post del meteo non pubblicato: {str(exc)[:120]}")
    finally:
        WEATHER.mkdir(parents=True, exist_ok=True)
        save_json(WEATHER_STATE, state)


# ================================================================================================
# FARMACIA DI TURNO (dal 04/11/2026): ogni mattina, al primo giro dalle 08:00, una scheda verticale
# 1080x1350 con la farmacia di Putignano del fine settimana successivo. Il post Facebook ha solo
# gli hashtag; il PDF contiene indirizzi e telefoni cliccabili.
# Alla fine di ogni giro l'ordine della Pagina viene ripristinato: menu, meteo, farmacia.
# ================================================================================================
PHARMACY = DATA / "farmacia"
PHARMACY_STATE = PHARMACY / "stato.json"
PHARMACY_HISTORY = PHARMACY / "pubblicati.json"
PHARMACY_SOURCE = "https://www.saperecomune.it/puglia/putignano/farmacie-di-turno"
GUARDIA_MEDICA = {"nome": "Continuità Assistenziale (Ex Guardia Medica)",
                  "indirizzo": "Via Cappuccini, 7, 70017 Putignano (BA)",
                  "telefono": "0805840815",
                  "orari": "Sabato 10:00–13:00 · 15:30–22:30  |  Domenica 8:00–13:00 · 15:30–22:30",
                  "fonte": "https://sist.sanita.puglia.it/web/asl-bari/continuita-assistenziale"}


def pharmacy_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """impostazioni > "farmacia" di locali.json (tutte facoltative)."""
    return {"attivo": True, "ora": "08:00", "fino_alle": "12:00", "facebook": True,
            "fonte": PHARMACY_SOURCE, **settings.get("farmacia", {})}


def next_weekend(day: date | None = None) -> tuple[date, date]:
    """Dal lunedì al sabato il sabato imminente; la domenica il fine settimana seguente."""
    day = day or date.today()
    days = (5 - day.weekday()) % 7
    if day.weekday() == 6:
        days = 6
    saturday = day + timedelta(days=days)
    return saturday, saturday + timedelta(days=1)


def pharmacy_due(settings: dict[str, Any]) -> bool:
    """È ora del post della farmacia? Una volta al giorno, con al massimo tre tentativi."""
    plan = pharmacy_settings(settings)
    if not plan["attivo"] or not plan["facebook"]:
        return False
    state = read_json(PHARMACY_STATE, {})
    if state.get("data") == date.today().isoformat() and (
            state.get("pubblicato") or int(state.get("tentativi", 0)) >= 3):
        return False
    return clock_today(plan["ora"]) <= datetime.now() <= clock_today(plan["fino_alle"])


def fetch_public_page(url: str) -> str:
    """Legge una pagina pubblica provando prima i certificati del PC e poi quelli di certifi."""
    import ssl
    request = urllib.request.Request(url, headers={"User-Agent": "MenuRosticcerie/1.0 (+pagina Facebook)"})
    context_builders = [lambda: None, lambda: certifi_context(), lambda: certifi_context(upgrade=True)]
    last: Exception | None = None
    for index, make_context in enumerate(context_builders):
        context = make_context()
        if context is None and index > 0:
            continue
        for attempt in range(2):
            try:
                with urllib.request.urlopen(request, timeout=35, context=context) as answer:
                    charset = answer.headers.get_content_charset() or "utf-8"
                    return answer.read().decode(charset, errors="replace")
            except Exception as exc:
                last = exc
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(exc).upper():
                    break
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"la pagina dei turni non risponde: {last}")


def html_text(fragment: str) -> str:
    """Testo semplice da un piccolo frammento HTML."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def pharmacy_when_covers(text: str, target: date) -> bool:
    """La dicitura del sito (giorno singolo oppure intervallo «da ... a ...») comprende target?"""
    value = plain(html_text(text)).lower()
    month_names = list(MONTHS)
    exact = f"{SUMMARY_WEEKDAYS[target.weekday()].lower()} {target.day} {month_names[target.month - 1]}"
    if value == plain(exact).lower():
        return True
    interval = re.fullmatch(r"da\s+\w+\s+(\d{1,2})(?:\s+(\w+))?\s+a\s+\w+\s+(\d{1,2})\s+(\w+)", value)
    if not interval:
        return False
    first_day, first_month, last_day, last_month = interval.groups()
    last_month_number = MONTHS.get(last_month)
    first_month_number = MONTHS.get(first_month or last_month)
    if not first_month_number or not last_month_number:
        return False
    start_year = target.year - 1 if first_month_number > last_month_number and target.month == last_month_number else target.year
    end_year = start_year + (1 if last_month_number < first_month_number else 0)
    try:
        start = date(start_year, first_month_number, int(first_day))
        end = date(end_year, last_month_number, int(last_day))
    except ValueError:
        return False
    return start <= target <= end


def pharmacy_data(source_html: str | None = None, today: date | None = None,
                  source_url: str = PHARMACY_SOURCE) -> dict[str, Any]:
    """Trova SOLO le farmacie nel Comune di Putignano assegnate al prossimo fine settimana."""
    saturday, sunday = next_weekend(today)
    wanted = {saturday.isoformat(): "sabato", sunday.isoformat(): "domenica"}
    page = source_html if source_html is not None else fetch_public_page(source_url)
    found: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"<article\b([^>]*)>(.*?)</article>", page, re.IGNORECASE | re.DOTALL):
        attrs, body = match.groups()
        css = re.search(r'class=["\']([^"\']*)', attrs, re.IGNORECASE)
        if not css or "ftc-pharm" not in css.group(1).split():
            continue
        days_match = re.search(r'data-giorni=["\']([^"\']*)', attrs, re.IGNORECASE)
        days = set(days_match.group(1).split()) if days_match else set()
        relevant = days.intersection(wanted)
        if not relevant:
            continue
        address_match = re.search(r'data-dove=["\']([^"\']+)', body, re.IGNORECASE)
        phone_match = re.search(r'data-tel=["\']([^"\']+)', body, re.IGNORECASE)
        name_match = re.search(r"<h3\b[^>]*>(.*?)</h3>", body, re.IGNORECASE | re.DOTALL)
        address = html.unescape(address_match.group(1)).replace(" · ", ", ").strip() if address_match else ""
        if "putignano" not in address.lower() or not phone_match or not name_match:
            continue
        name = html_text(re.sub(r"<span\b.*?</span>", "", name_match.group(1), flags=re.I | re.S))
        if not name.lower().startswith("farmacia "):
            name = "Farmacia " + name
        entry = {"nome": name, "indirizzo": address, "telefono": html.unescape(phone_match.group(1)).strip()}
        for iso_day in relevant:
            target = date.fromisoformat(iso_day)
            hours = ""
            for row in re.findall(r"<li\b[^>]*>(.*?)</li>", body, re.IGNORECASE | re.DOTALL):
                when_match = re.search(r'<span\b[^>]*class=["\'][^"\']*quando[^"\']*["\'][^>]*>(.*?)</span>',
                                       row, re.IGNORECASE | re.DOTALL)
                hour_match = re.search(r'<span\b[^>]*class=["\'][^"\']*ora[^"\']*["\'][^>]*>(.*?)</span>',
                                       row, re.IGNORECASE | re.DOTALL)
                if when_match and hour_match and pharmacy_when_covers(when_match.group(1), target):
                    hours = html_text(hour_match.group(1))
                    break
            if not hours:
                raise RuntimeError(f"orari non trovati per {target:%d/%m/%Y} ({name})")
            opening, marker, availability = hours.partition("reperibile")
            found[iso_day] = {**entry, "orari": opening.strip(" ·"),
                              "reperibilita": (marker + availability).strip() if marker else ""}
    missing = [iso for iso in wanted if iso not in found]
    if missing:
        readable = ", ".join(datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m/%Y") for iso in missing)
        raise RuntimeError(f"turno di Putignano non trovato per {readable}")
    # Due schede distinte anche se la farmacia è la stessa: gli orari del sabato e della domenica
    # possono essere diversi.
    entries = [{**found[day.isoformat()], "giorni": [day]} for day in (saturday, sunday)]
    return {"sabato": saturday, "domenica": sunday, "farmacie": entries,
            "fonte": source_url, "verificato": datetime.now()}


def format_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return f"{digits[:3]} {digits[3:6]} {digits[6:]}" if len(digits) == 10 else value


def weekend_title(data: dict[str, Any]) -> str:
    saturday, sunday = data["sabato"], data["domenica"]
    if saturday.month == sunday.month:
        return f"Sabato {saturday.day} e domenica {sunday.day} {list(MONTHS)[saturday.month - 1]}"
    return (f"Sabato {saturday.day} {list(MONTHS)[saturday.month - 1]} e domenica {sunday.day} "
            f"{list(MONTHS)[sunday.month - 1]}")


def pharmacy_icon() -> str:
    """Marchio farmacia moderno e immediatamente riconoscibile, nello stile delle icone del meteo."""
    return '''<svg viewBox="0 0 300 300" xmlns="http://www.w3.org/2000/svg">
<rect x="31" y="31" width="238" height="238" rx="58" fill="#fff"/>
<path d="M116 57h68v59h59v68h-59v59h-68v-59H57v-68h59z" fill="#159447"/>
<path d="M103 168h94c-5 30-23 48-47 48s-42-18-47-48z" fill="#fff"/>
<path d="M145 92c29 8 36 25 13 39-24 14-19 28 8 35" fill="none" stroke="#fff" stroke-width="13" stroke-linecap="round"/>
<circle cx="147" cy="87" r="10" fill="#fff"/>
</svg>'''


def pharmacy_html(data: dict[str, Any]) -> str:
    """Pagina 1080x1350 con LO STESSO LOOK del meteo (weather_html: intestazione con il logo, sfondo
    sfumato, icona grande a sinistra con il nome a destra, riquadri bianchi, barra verde, fonte in
    fondo). Pensata per il cellulare: nessuna scritta sotto i 28 px. I riquadri dei giorni hanno
    indirizzo e telefono marcati (data-link-kind) per i link del PDF farmacia.pdf."""
    entries = data["farmacie"]
    street = lambda text: re.sub(r",?\s*\d{5}\s+Putignano.*$", "", text or "", flags=re.I).strip()  # "Piazza Padre Pio"
    names = list(dict.fromkeys(entry["nome"] for entry in entries))
    first = entries[0]
    saturday, sunday = data["sabato"], data["domenica"]
    title = f"Sabato {saturday.day} e domenica {sunday.day}"
    month = list(MONTHS)[sunday.month - 1]
    cards = []
    for index, entry in enumerate(entries):
        day = entry["giorni"][0]
        hours = "".join(f"<b>{html.escape(part.strip())}</b>" for part in entry["orari"].split("·") if part.strip())
        other = (f'<div class="nm D" data-index="{index}" data-link-kind="nome-indirizzo">{html.escape(entry["nome"])}</div>' if len(names) > 1 else "")
        cards.append(f'<div class="sl"><div class="sn">{SUMMARY_WEEKDAYS[day.weekday()]} {day.day}</div>'
                     f'{other}<div class="hh D">{hours}</div>'
                     + (f'<div class="ad" data-index="{index}" data-link-kind="indirizzo">{html.escape(street(entry["indirizzo"]))}</div>'
                        f'<div class="ph D" data-index="{index}" data-link-kind="telefono">☎ {html.escape(format_phone(entry["telefono"]))}</div>'
                        if len(names) > 1 else "") + '</div>')
    if len(names) == 1:  # stessa farmacia sabato e domenica: indirizzo e telefono una volta sola, grandi
        hero_info = (f'<div class="addr" data-index="0" data-link-kind="indirizzo">{html.escape(street(first["indirizzo"]))}</div>'
                     f'<div class="tel D" data-index="0" data-link-kind="telefono">'
                     f'{html.escape(format_phone(first["telefono"]))}</div>')
        hero_name = names[0]
        hero_link = ' data-index="0" data-link-kind="nome-indirizzo"'  # nome cliccabile -> Maps
    else:
        hero_info = '<div class="addr">Due farmacie diverse, una per giorno</div>'
        hero_name = "Farmacie di turno"
        hero_link = ""
    logo = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f'''<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:1080px;height:1350px;position:relative;overflow:hidden;color:#1e1a16;padding:46px 44px;
  background:linear-gradient(180deg,#d6efdf 0,#f4efe6 640px);font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.hd{{display:flex;align-items:center;gap:24px}}
.hd img{{width:120px;height:120px;border-radius:26px;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.1);object-fit:contain}}
.kk{{font-size:32px;letter-spacing:.06em;text-transform:uppercase;color:#8a5306;font-weight:700}}
h1{{font-size:78px;line-height:1;margin:2px 0 0;letter-spacing:-.02em;white-space:nowrap}}
.hero{{display:flex;align-items:center;gap:40px;margin-top:{64 if len(names) == 1 else 36}px;padding-left:10px}}
.big{{width:250px;height:250px;flex:none;filter:drop-shadow(0 8px 14px rgba(60,40,10,.15))}}
.big svg{{width:100%;height:100%}}
.cond{{font-size:62px;line-height:1.05;letter-spacing:-.01em}}
.addr{{font-size:30px;color:#6b5f52;font-weight:700;margin:10px 0 12px;line-height:1.2}}
.tel{{font-size:84px;line-height:1;color:#15803d;letter-spacing:-.02em}}
.lb{{font-size:28px;font-weight:700;color:#6b5f52;text-transform:uppercase;letter-spacing:.05em;display:block}}
.g{{display:grid;grid-template-columns:1fr 1fr;gap:28px;margin-top:{60 if len(names) == 1 else 40}px}}
.sl{{background:#fff;border-radius:24px;padding:24px 22px 26px;text-align:center;box-shadow:0 3px 10px rgba(60,40,10,.10)}}
.sn{{font-size:30px;font-weight:700;color:#6b5f52;margin-bottom:8px}}
.nm{{font-size:32px;line-height:1.05;margin-bottom:10px;color:#15803d}}
.hh b{{display:block;font-size:56px;line-height:1.1;font-weight:800}}
.ad{{font-size:28px;color:#6b5f52;margin-top:10px}}.ph{{font-size:40px;color:#15803d;margin-top:4px}}
.in{{margin-top:22px;background:#fff;border-radius:22px;padding:18px 24px;box-shadow:0 3px 10px rgba(60,40,10,.10);
  display:flex;align-items:center;justify-content:space-between;gap:20px}}
.in span{{font-size:28px;color:#6b5f52;font-weight:700;display:block}}
.in b{{display:block;font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-size:40px;line-height:1.1}}
.in .gt{{font-size:42px;line-height:1.05}}
.in .gs{{font-size:30px;color:#6b5f52;font-weight:700;margin-top:2px}}
.in .gh{{font-size:28px;color:#1e1a16;font-weight:700;line-height:1.3;margin-top:8px}}
.tip{{margin-top:34px;background:#1d7f46;color:#fff;border-radius:26px;padding:24px 30px;font-size:44px;
  font-weight:700;line-height:1.15;display:flex;align-items:center;gap:20px}}
.tip i{{font-style:normal;font-size:52px}}
.ft{{position:absolute;left:44px;right:44px;bottom:34px;text-align:center}}
.ft .src{{font-size:24px;color:#9a8f82}}
</style></head><body><div class="c">
<div class="hd"><img src="{logo}"><div><div class="kk">Farmacia di turno · {html.escape(month)}</div>
<h1 class="D">{html.escape(title)}</h1></div></div>
<div class="hero"><div class="big">{pharmacy_icon()}</div><div>
<div class="cond D"{hero_link}>{html.escape(hero_name)}</div>{hero_info}</div></div>
<div class="g">{"".join(cards)}</div>
<div class="in"><div data-index="-1" data-link-kind="guardia-indirizzo"><div class="gt D">Continuità assistenziale</div><div class="gs">(ex Guardia medica)</div><div class="gh">Sabato 10:00–13:00 · 15:30–22:30<br>Domenica 8:00–13:00 · 15:30–22:30</div></div>
<div style="text-align:right"><span data-index="-1" data-link-kind="guardia-indirizzo">Via Cappuccini, 7</span>
<b data-index="-1" data-link-kind="guardia-telefono">{format_phone(GUARDIA_MEDICA['telefono'])}</b></div></div>
<div class="tip"><i>☎</i><span>Prima di andare, telefona</span></div>
<div class="ft"><div class="src">Fonti: SapereComune.it · ASL Bari · verificato alle {data['verificato']:%H:%M}</div></div>
</div></body></html>'''


def pharmacy_caption(data: dict[str, Any]) -> str:
    """Testo Facebook: qui indirizzo e telefono possono diventare collegamenti, nell'immagine no."""
    import urllib.parse
    lines = [f"Farmacia di turno a Putignano — {weekend_title(data).lower()}."]
    for entry in data["farmacie"]:
        day = entry["giorni"][0]
        days = f"{SUMMARY_WEEKDAYS[day.weekday()].lower()} {day.day} {list(MONTHS)[day.month - 1]}"
        query = urllib.parse.quote_plus(f"{entry['nome']}, {entry['indirizzo']}")
        digits = re.sub(r"\D", "", entry["telefono"])
        international = digits if digits.startswith("39") else "39" + digits
        lines += ["", f"{days.capitalize()} — {entry['nome']}", f"Apertura: {entry['orari']}"]
        lines += [f"Indirizzo: {entry['indirizzo']}",
                  f"Google Maps: https://www.google.com/maps/search/?api=1&query={query}",
                  f"Telefono: {format_phone(entry['telefono'])}", f"Chiama: tel:+{international}"]
    lines += ["", f"Apri il PDF cliccabile: {pdf_site()[0]}farmacia.pdf",
              "", "Ex Guardia Medica (Continuità Assistenziale)",
              f"Indirizzo: {GUARDIA_MEDICA['indirizzo']}",
              f"Telefono: {format_phone(GUARDIA_MEDICA['telefono'])}",
              f"Orari: {GUARDIA_MEDICA['orari']}",
              f"Fonti e aggiornamenti: {data['fonte']} · {GUARDIA_MEDICA['fonte']}",
              "Prima di andare, è consigliabile telefonare."]
    return with_hashtags("\n".join(lines), "farmacia di turno", "Putignano", "continuita assistenziale")


def render_pharmacy(data: dict[str, Any], target: Path, boxes: list | None = None) -> Path:
    page_file = target.with_suffix(".html")
    page_file.write_text(pharmacy_html(data), encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1350})
            page.goto(page_file.as_uri(), wait_until="load", timeout=60000)
            try:
                page.evaluate("document.fonts.ready.then(() => true)")
            except Exception:
                pass
            page.wait_for_timeout(300)
            if boxes is not None:
                found = page.evaluate("""() => {
                  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
                  return [...document.querySelectorAll('[data-link-kind]')]
                    .map(e => [Number(e.dataset.index), e.dataset.linkKind, box(e)]); }""")
                boxes.extend((index, kind, tuple(rect)) for index, kind, rect in found)
            page.screenshot(path=str(target), type="jpeg", quality=90)
        finally:
            browser.close()
    return target


def make_pharmacy(config: dict[str, Any]) -> tuple[Path, str]:
    plan = pharmacy_settings(config.get("impostazioni", {}))
    data = pharmacy_data(source_url=plan["fonte"])
    PHARMACY.mkdir(parents=True, exist_ok=True)
    stem = PHARMACY / date.today().isoformat()
    text = pharmacy_caption(data)
    stem.with_suffix(".txt").write_text(text, encoding="utf-8")
    boxes: list = []
    image = render_pharmacy(data, stem.with_suffix(".jpg"), boxes)
    from PIL import Image
    with Image.open(image) as opened:
        page = opened.convert("RGB")
    for index, kind, box in boxes:
        entry = GUARDIA_MEDICA if index < 0 else data["farmacie"][index]
        uri = maps_link(entry["nome"], entry["indirizzo"]) if kind.endswith("indirizzo") else tel_link(entry["telefono"])
        add_link(page, box, uri)
    pdf = stem.with_suffix(".pdf")
    save_pdf([page], pdf)
    # zone cliccabili ricordate accanto all'immagine: servono alle ultime pagine di menu.pdf (info_pages)
    save_json(stem.with_name(stem.name + "-link.json"), [[list(box), uri] for box, uri in page.info.get("links", [])])
    PDF_SITE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf, PDF_SITE_DIR / "farmacia.pdf")
    names = ", ".join(entry["nome"] for entry in data["farmacie"])
    print(f"Farmacia creata: {image.name} e {pdf.name} ({weekend_title(data)}: {names})")
    return image, text


PHARMACY_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<meta property="og:type" content="website"><meta property="og:title" content="{title}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{image}"><meta property="og:image:width" content="1080">
<meta property="og:image:height" content="1350">
<meta http-equiv="refresh" content="0; url=farmacia.pdf?v={stamp}"></head>
<body style="font:18px system-ui,sans-serif;margin:2em"><p><a href="farmacia.pdf?v={stamp}">Apri la farmacia di turno (PDF cliccabile)</a></p></body></html>
"""


def publish_pharmacy_link(image: Path, text: str) -> str:
    """Post Facebook CON LINK: toccando l'anteprima si apre farmacia.html, che porta subito al
    PDF. Nel PDF indirizzo e telefono sono vere zone cliccabili."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        raise LookupError("collegamento Facebook non ancora fatto (Collega-Facebook.bat)")
    site = pdf_site()[0]
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    PDF_SITE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(image, PDF_SITE_DIR / "farmacia.jpg")
    url = f"{site}farmacia.html?v={stamp}"
    (PDF_SITE_DIR / "farmacia.html").write_text(PHARMACY_PAGE_HTML.format(
        title="Farmacia di turno a Putignano", url=url,
        image=f"{site}farmacia.jpg?v={stamp}", stamp=stamp), encoding="utf-8")
    if not publish_pdf_site():
        raise RuntimeError("pagina della farmacia non pubblicata sul sito dei PDF")
    for _ in range(36):
        try:
            with urllib.request.urlopen(f"{site}farmacia.html?controllo={stamp}", timeout=20) as answer:
                if f"v={stamp}" in answer.read().decode("utf-8", "replace"):
                    break
        except Exception:
            pass
        time.sleep(5)
    else:
        print("   la pagina della farmacia non risulta ancora online: pubblico lo stesso")
    token, version = link["token"], link.get("versione", "")
    try:
        facebook_call("", {"id": url, "scrape": "true", "access_token": token}, version=version, method="POST")
    except RuntimeError:
        pass
    # Nessuna didascalia: Facebook mostra soltanto l'anteprima cliccabile della scheda.
    answer = facebook_call(f"{link['pagina_id']}/feed", {"link": url, "access_token": token},
                           version=version, method="POST")
    return answer.get("id", "")


def pharmacy_post(config: dict[str, Any], force: bool = False) -> bool:
    """Crea e pubblica il post; restituisce True solo se Facebook ha ricevuto il nuovo post."""
    plan = pharmacy_settings(config.get("impostazioni", {}))
    if not force and not pharmacy_due(config.get("impostazioni", {})):
        return False
    state = read_json(PHARMACY_STATE, {})
    if state.get("data") != date.today().isoformat():
        state = {"data": date.today().isoformat(), "tentativi": 0}
    TIMER["fase"] = time.time()
    state["tentativi"] = int(state.get("tentativi", 0)) + 1
    published = False
    try:
        image, text = make_pharmacy(config)
        if not plan["facebook"]:
            return False
        # Tutto è già nell'immagine: nella descrizione resta soltanto l'ultimo rigo di hashtag.
        state["pubblicato"] = publish_summary_facebook(image, text.splitlines()[-1])
        state["pdf"] = "farmacia.pdf"
        state["ora"] = datetime.now().strftime("%H:%M")
        state["pubblicato_alle"] = datetime.now().isoformat(timespec="seconds")
        state.pop("errore", None)
        print(f"Farmacia pubblicata su Facebook: https://www.facebook.com/{state['pubblicato']}")
        old = [post for post in read_json(PHARMACY_HISTORY, []) if post != state["pubblicato"]]
        save_json(PHARMACY_HISTORY, [state["pubblicato"]] + (delete_facebook_posts(old) if old else []))
        tick("post della farmacia")
        published = True
    except LookupError as exc:
        state.update({"errore": str(exc), "tentativi": 3})
        print(f"Farmacia NON pubblicata: {exc}")
    except Exception as exc:
        state["errore"] = str(exc)
        print(f"Farmacia NON pubblicata: {exc}")
        if int(state.get("tentativi", 0)) >= 3:
            notify_phone(f"Post della farmacia non pubblicato: {str(exc)[:120]}")
    finally:
        PHARMACY.mkdir(parents=True, exist_ok=True)
        save_json(PHARMACY_STATE, state)
    return published



# ------------------------------------------------------------------------------------------------
# REEL DEL GIORNO SULLA PAGINA FACEBOOK (vedi LEGGIMI.txt > Reel del giorno)
# Video VERTICALE 9:16 (1080x1920, sotto i 90 secondi come vuole Facebook): pagina riepilogativa e
# poi SOLO i locali che hanno già il menu di oggi, infine le schede di notizie, meteo e farmacia
# (le stesse dei post e delle ultime pagine di menu.pdf). Senza didascalia. UNA SOLA VOLTA AL GIORNO
# (dal 05/11/2026): appena tutte le rosticcerie hanno il menu, oppure alle 13:00 con quelli che ci
# sono; poi non si tocca più fino al giorno dopo. Dopo il Reel il post
# dei menu viene rifatto, così resta il primo della Pagina.
# DAL 07/11/2026 (richiesta di Nino): il Reel di ieri si CANCELLA appena inizia il nuovo giorno
# (primo giro dopo le 00:00, cioè quello orario delle 00:15: vedi reel_cleanup). Il Reel di oggi:
#   - esce SUBITO, a qualsiasi ora, appena tutte le rosticcerie hanno il menu di oggi (completo);
#   - altrimenti esce alle 11:00 con i menu che ci sono (parziale);
#   - se il parziale delle 11:00 c'è e più tardi si completano tutte, il parziale si cancella e
#     si pubblica quello completo; dopo il completo non si tocca più fino a mezzanotte.
# Impostazioni facoltative in locali.json > impostazioni > "reel":
#   {"attivo": true, "ora": "11:00", "facebook": true, "secondi_max": 88}
# ------------------------------------------------------------------------------------------------
REELS = DATA / "reel"
REEL_STATE = REELS / "stato.json"        # {"data", "pubblicati": [{"id", "ora", "pronti"}], "tentativi", "errore"?}
REEL_HISTORY = REELS / "pubblicati.json"  # id dei Reel ancora sulla Pagina
REEL_W, REEL_H, REEL_FPS = 1080, 1920, 30
REEL_FIRST_SECONDS = 5.0                  # pagina riepilogativa
REEL_PAGE_SECONDS = (3.5, 6.0)            # ogni locale: minimo e massimo
REEL_INFO_SECONDS = 5.0                   # ogni scheda finale: notizie, meteo, farmacia (05/11/2026)


def reel_settings(settings: dict[str, Any]) -> dict[str, Any]:
    plan = {"attivo": True, "ora": "11:00", "facebook": True, "secondi_max": 88}
    plan.update(settings.get("reel") or {})
    return plan


def reel_cleanup() -> list[str]:
    """Dal 07/11/2026: appena cambia il giorno toglie dalla Pagina i Reel dei giorni precedenti
    (quelli in pubblicati.json se oggi non è ancora uscito un Reel). Si chiama a ogni giro, anche
    quello orario delle notizie (00:15, 01:15...), così il Reel di ieri sparisce subito dopo
    mezzanotte o al primo giro utile se il PC era spento. Restituisce gli id tolti.
    Dal 08/11/2026 fa lo stesso su Instagram (instagram_cleanup)."""
    try:
        instagram_cleanup()
    except Exception as exc:
        print(f"Reel di ieri non tolto da Instagram (si riprova al giro dopo): {exc}")
    history = read_json(REEL_HISTORY, [])
    if not history:
        return []
    state = read_json(REEL_STATE, {})
    today = date.today().isoformat()
    keep = {item.get("id") for item in state.get("pubblicati", [])} if state.get("data") == today else set()
    old = [item for item in history if item not in keep]
    if not old:
        return []
    print(f"Reel di ieri da togliere dalla Pagina: {len(old)}")
    left = delete_facebook_posts(old)  # se un Reel non si riesce a togliere si riprova al giro dopo
    save_json(REEL_HISTORY, [item for item in history if item in keep] + left)
    return [item for item in old if item not in left]


def reel_due(config: dict[str, Any]) -> str:
    """Quando pubblicare il Reel di oggi (regole del 07/11/2026):
    - "completo": tutte le rosticcerie hanno il menu di oggi e oggi non c'è ancora un Reel completo
      (subito, a qualsiasi ora; se c'era il parziale delle 11:00, reel_post lo cancella);
    - "ore 11:00": sono le 11:00 passate, oggi nessun Reel e non sono ancora tutte (parziale);
    - "" in tutti gli altri casi (già uscito il completo, oppure parziale già uscito e si aspetta)."""
    plan = reel_settings(config.get("impostazioni", {}))
    if not plan["attivo"]:
        return ""
    now = datetime.now()
    at = lambda text: now.replace(hour=int(str(text).split(":")[0]), minute=int(str(text).split(":")[1]),
                                  second=0, microsecond=0)
    state = read_json(REEL_STATE, {})
    if state.get("data") != date.today().isoformat():
        state = {}
    done = state.get("pubblicati", [])
    if int(state.get("tentativi", 0)) >= 3 and state.get("errore"):
        return ""  # tre errori oggi: si riprova domani (o a mano con Pubblica-reel.bat)
    if any(item.get("completo") for item in done):
        return ""  # oggi c'è già il Reel completo: non si tocca più fino a domani
    if all_menus_ready(config):
        return "completo"  # subito; se c'è il parziale delle 11:00 viene sostituito
    if done:
        return ""  # c'è il parziale: si aspetta che arrivino tutti i menu
    return f"ore {plan['ora']}" if now >= at(plan["ora"]) else ""


def reel_frame(picture, title: str):
    """Una pagina del Reel: la pagina del locale (la stessa A4 di menu.pdf e del video) al centro di uno
    sfondo verticale 1080x1920, con la data in alto e l'indirizzo dell'app in basso."""
    from PIL import Image, ImageDraw
    frame = Image.new("RGB", (REEL_W, REEL_H), VIDEO_BG)
    picture = picture.convert("RGB")
    scale = min(REEL_W / picture.width, 1500 / picture.height)
    picture = picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.LANCZOS)
    top = (REEL_H - picture.height) // 2
    frame.paste(picture, ((REEL_W - picture.width) // 2, top))
    draw = ImageDraw.Draw(frame)
    size = 60
    while size > 30 and draw.textlength(title, font=video_font(size, bold=True)) > REEL_W - 80:
        size -= 2  # la data deve stare tutta nella larghezza
    draw.text((REEL_W / 2, top / 2), title, font=video_font(size, bold=True), fill=VIDEO_INK, anchor="mm")
    draw.text((REEL_W / 2, top + picture.height + (REEL_H - top - picture.height) / 2),
              "tinyurl.com/menurosticcerie", font=video_font(50, bold=True), fill=(246, 167, 35), anchor="mm")
    return frame


def make_reel(config: dict[str, Any], target: Path | None = None, seconds_max: float | None = None,
              timings: tuple[float, tuple[float, float], float] | None = None) -> tuple[Path, str, int] | None:
    """Crea dati/reel/AAAA-MM-GG.mp4 (9:16, 30 fotogrammi al secondo, audio AAC 48 kHz: i requisiti
    dei Reel di Facebook) e il testo. Restituisce (video, testo, quanti locali hanno il menu).
    seconds_max e timings (copertina, (minimo, massimo) per locale, scheda finale) servono alla
    Storia della Pagina (08/11/2026), che non può superare i 60 secondi: vedi page_story_post."""
    from PIL import Image
    plan = reel_settings(config.get("impostazioni", {}))
    first_seconds, page_seconds, info_seconds = timings or (REEL_FIRST_SECONDS, REEL_PAGE_SECONDS, REEL_INFO_SECONDS)
    day = date.today()
    title = f"Menu di oggi · {SUMMARY_WEEKDAYS[day.weekday()].lower()} {day.day} {list(MONTHS)[day.month - 1]}"
    pages = [page for page in all_shop_pages(config) if page["tipo"] == "menu"]
    REELS.mkdir(parents=True, exist_ok=True)
    target = target or REELS / f"{day.isoformat()}.mp4"
    data = summary_data(config)
    first = render_summary(data, REELS / f"{day.isoformat()}-copertina.jpg", height=REEL_H)
    # dopo i menu: notizie, meteo e farmacia, nell'ordine (le schede 1080x1350 dei post: vedi info_cards)
    labels = {NEWS: "Notizie", WEATHER: "Meteo", PHARMACY: "Farmacia di turno fine settimana"}
    # in alto solo il nome: la data è già scritta nella scheda (e la farmacia può essere del fine settimana)
    infos = [(card, labels.get(card.parent, "Info")) for card, _ in info_cards()]
    budget = float(seconds_max or plan["secondi_max"]) - first_seconds - info_seconds * len(infos)
    seconds = max(page_seconds[0], min(page_seconds[1], budget / len(pages))) if pages else 0
    # mai oltre i 90 secondi di Facebook. + 1e-6: senza, 42 // (42 / 13) dà 12 e l'ultimo locale spariva (08/11/2026)
    pages = pages[:int(budget / seconds + 1e-6)] if pages else []
    ffmpeg = video_ffmpeg()
    if not ffmpeg:
        print("Reel non creato: manca ffmpeg (pip install imageio-ffmpeg).")
        return None
    work = Path(tempfile.mkdtemp(prefix="menu-reel-"))
    try:
        with Image.open(first) as cover:
            frames = [(cover.convert("RGB").resize((REEL_W, REEL_H), Image.LANCZOS), first_seconds)]
        frames += [(reel_frame(page["a4"], title), seconds) for page in pages]  # stessa pagina di menu.pdf
        for card, label in infos:
            with Image.open(card) as opened:
                frames.append((reel_frame(opened, label), info_seconds))
        lines = []
        for index, (image, duration) in enumerate(frames):
            image.save(work / f"{index:03d}.png")
            lines += [f"file '{index:03d}.png'", f"duration {duration:.2f}"]
        lines.append(f"file '{len(frames) - 1:03d}.png'")
        (work / "elenco.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        total = sum(duration for _, duration in frames)
        command = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(work / "elenco.txt")]
        music = next((path for path in VIDEO_MUSIC if path.is_file()), None)
        if music:
            command += ["-stream_loop", "-1", "-i", str(music)]
        else:  # Facebook vuole una traccia audio: silenzio
            command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        command += ["-map", "0:v", "-map", "1:a", "-af", f"afade=t=out:st={max(0.0, total - 2):.2f}:d=2",
                    "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                    "-t", f"{total:.2f}", "-vf", f"fps={REEL_FPS},format=yuv420p", "-c:v", "libx264",
                    "-preset", "medium", "-crf", "23", "-profile:v", "high", "-level", "4.1",
                    "-movflags", "+faststart", str(target)]
        extra = f" + {', '.join(label.lower() for _, label in infos)}" if infos else ""
        print(f"Creo il video {target.stem}: copertina + {len(pages)} locali{extra}, {total:.0f} secondi...")
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if done.returncode != 0 or not target.is_file():
        print(f"Reel non creato: ffmpeg ha dato un errore. {(done.stderr or '').strip()[:300]}")
        return None
    text = ""  # 05/11/2026: il Reel si pubblica SENZA didascalia (richiesta di Nino)
    target.with_suffix(".txt").unlink(missing_ok=True)
    print(f"Reel pronto: {target.name} ({target.stat().st_size // 1024} KB)")
    return target, text, len(pages)


def publish_reel_facebook(video: Path, text: str) -> str:
    """Pubblica il video come Reel della Pagina (Reels Publishing API: start, caricamento su
    rupload.facebook.com, finish con video_state=PUBLISHED). Restituisce l'id del video."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        raise LookupError("collegamento Facebook non ancora fatto (Collega-Facebook.bat)")
    token, version, page = link["token"], link.get("versione", ""), link["pagina_id"]
    started = facebook_call(f"{page}/video_reels", {"upload_phase": "start", "access_token": token},
                            version=version, method="POST")
    video_id = started.get("video_id")
    if not video_id:
        raise RuntimeError(f"Facebook non ha dato l'id del Reel: {started}")
    data = video.read_bytes()
    request = urllib.request.Request(started.get("upload_url") or f"https://rupload.facebook.com/video-upload/{version or 'v21.0'}/{video_id}",
                                     data=data, method="POST",
                                     headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))})
    with urllib.request.urlopen(request, timeout=900) as answer:
        uploaded = json.loads(answer.read().decode("utf-8"))
    if not uploaded.get("success", True):
        raise RuntimeError(f"caricamento del Reel non riuscito: {uploaded}")
    finish = {"upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED", "access_token": token}
    if text:  # di norma vuoto: il Reel esce senza didascalia (05/11/2026)
        finish["description"] = text
    facebook_call(f"{page}/video_reels", finish, version=version, method="POST")
    return str(video_id)


def reel_post(config: dict[str, Any], force: bool = False) -> bool:
    """Reel del giorno (reel_due) oppure subito con force (--reel). Toglie i Reel precedenti (quello
    di ieri o il parziale di oggi) e rimette in cima il post dei menu. True se un Reel è uscito."""
    plan = reel_settings(config.get("impostazioni", {}))
    kind = "manuale" if force else reel_due(config)
    if not kind:
        return False
    state = read_json(REEL_STATE, {})
    if state.get("data") != date.today().isoformat():
        state = {"data": date.today().isoformat(), "pubblicati": [], "tentativi": 0}
    TIMER["fase"] = time.time()
    state["tentativi"] = int(state.get("tentativi", 0)) + 1
    try:
        made = make_reel(config)
        if not made or not plan["facebook"]:
            return False
        video, text, ready = made
        if not ready:
            print("Reel non pubblicato: oggi nessun locale ha ancora il menu.")
            return False
        complete = kind == "completo" or all_menus_ready(config)
        reel = publish_reel_facebook(video, text)
        state["pubblicati"].append({"id": reel, "ora": datetime.now().strftime("%H:%M"), "pronti": ready,
                                    "completo": complete})
        state.pop("errore", None)
        state["tentativi"] = 0
        print(f"Reel pubblicato su Facebook ({kind}): https://www.facebook.com/reel/{reel}")
        old = [item for item in read_json(REEL_HISTORY, []) if item != reel]
        save_json(REEL_HISTORY, [reel] + (delete_facebook_posts(old) if old else []))
        instagram_reel(video, keep_today=False)  # 08/11/2026: stesso Reel su Instagram (se collegato)
        tick("Reel del giorno")
        # 18/11/2026: il video del sito (video.mp4) si rifà SOLO qui, quando esce il Reel.
        # publish_complete lo invia a GitHub e ripubblica il post dei menu, che così torna primo
        # (il Reel è il più recente); se non riesce, il post si rimette in cima come prima.
        try:
            refreshed = publish_complete(config, force=True, with_video=True)
        except Exception as exc:
            refreshed = False
            print(f"Video del sito non rifatto: {exc}")
        if not refreshed or not read_json(FACEBOOK_CONFIG, {}).get("token") \
                or not summary_settings(config.get("impostazioni", {})).get("facebook", True):
            try:  # il Reel è il più recente: il post dei menu torna primo
                daily_summary(config, force=True, refresh_pdf=False)
            except Exception as exc:
                print(f"Post dei menu non rimesso in cima dopo il Reel: {exc}")
        return True
    except LookupError as exc:
        state.update({"errore": str(exc), "tentativi": 3})
        print(f"Reel NON pubblicato: {exc}")
    except Exception as exc:
        state["errore"] = str(exc)
        print(f"Reel NON pubblicato: {exc}")
        if int(state.get("tentativi", 0)) >= 3:
            notify_phone(f"Reel non pubblicato: {str(exc)[:120]}")
    finally:
        REELS.mkdir(parents=True, exist_ok=True)
        save_json(REEL_STATE, state)
    return False


# ------------------------------------------------------------------------------------------------
# STORIA DELLA PAGINA (08/11/2026): UNA volta al giorno, alle 11:00 (al primo giro dopo le 11:00 se
# il PC era spento), esce come Storia della Pagina Facebook lo stesso video del Reel, con i menu che
# ci sono in quel momento. Non si sostituisce e non si cancella: Facebook la toglie da solo dopo 24
# ore. Le storie non compaiono tra i post, quindi l'ordine della Pagina non cambia.
# Facebook: video 9:16 da 3 a 60 secondi (il Reel arriva a 88) e mai già usato in un altro post,
# quindi si crea un file a parte, più corto: dati/reel/AAAA-MM-GG-storia.mp4.
# Impostazioni facoltative in locali.json > impostazioni > "storia":
#   {"attivo": true, "ora": "11:00", "secondi_max": 58}
# ------------------------------------------------------------------------------------------------
PAGE_STORY_STATE = REELS / "storia.json"      # {"data", "id"?, "ora"?, "pronti"?, "tentativi", "errore"?}
PAGE_STORY_TIMINGS = (4.0, (2.5, 5.0), 4.0)   # copertina, ogni locale (minimo, massimo), ogni scheda finale


def page_story_settings(settings: dict[str, Any]) -> dict[str, Any]:
    plan = {"attivo": True, "ora": "11:00", "secondi_max": 58}
    plan.update(settings.get("storia") or {})
    plan["secondi_max"] = min(float(plan["secondi_max"]), 59.0)  # limite di Facebook: 60 secondi
    return plan


def page_story_due(config: dict[str, Any]) -> bool:
    """True dalle 11:00 ("ora") finché oggi la Storia non è uscita su Facebook e (se collegato) su
    Instagram (massimo 3 tentativi al giorno per ciascuno)."""
    plan = page_story_settings(config.get("impostazioni", {}))
    if not plan["attivo"]:
        return False
    now = datetime.now()
    hour, minute = (int(part) for part in str(plan["ora"]).split(":")[:2])
    if now < now.replace(hour=hour, minute=minute, second=0, microsecond=0):
        return False
    state = read_json(PAGE_STORY_STATE, {})
    if state.get("data") != date.today().isoformat():
        return True
    return bool(page_story_targets(state))


def page_story_targets(state: dict[str, Any]) -> list[str]:
    """Dove la Storia di oggi deve ancora uscire: "facebook" e/o "instagram" (solo se collegato)."""
    targets = []
    if not state.get("id") and int(state.get("tentativi", 0)) < 3:
        targets.append("facebook")
    if instagram_ready() and not state.get("instagram_id") and int(state.get("tentativi_instagram", 0)) < 3:
        targets.append("instagram")
    return targets


def publish_story_facebook(video: Path) -> str:
    """Pubblica il video come Storia della Pagina (Page Stories API: POST {pagina}/video_stories
    upload_phase=start -> caricamento su rupload.facebook.com -> upload_phase=finish).
    Restituisce l'id del post della storia."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        raise LookupError("collegamento Facebook non ancora fatto (Collega-Facebook.bat)")
    token, version, page = link["token"], link.get("versione", ""), link["pagina_id"]
    started = facebook_call(f"{page}/video_stories", {"upload_phase": "start", "access_token": token},
                            version=version, method="POST")
    video_id = started.get("video_id")
    if not video_id:
        raise RuntimeError(f"Facebook non ha dato l'id della Storia: {started}")
    data = video.read_bytes()
    request = urllib.request.Request(started.get("upload_url") or f"https://rupload.facebook.com/video-upload/{version or 'v21.0'}/{video_id}",
                                     data=data, method="POST",
                                     headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))})
    with urllib.request.urlopen(request, timeout=900) as answer:
        uploaded = json.loads(answer.read().decode("utf-8"))
    if not uploaded.get("success", True):
        raise RuntimeError(f"caricamento della Storia non riuscito: {uploaded}")
    done = facebook_call(f"{page}/video_stories", {"upload_phase": "finish", "video_id": video_id,
                                                   "access_token": token}, version=version, method="POST")
    if done.get("success") is False:
        raise RuntimeError(f"Facebook non ha pubblicato la Storia: {done}")
    return str(done.get("post_id") or video_id)


def make_page_story(config: dict[str, Any]) -> tuple[Path, str, int] | None:
    """Video della Storia: come il Reel ma al massimo 58 secondi (dati/reel/AAAA-MM-GG-storia.mp4)."""
    plan = page_story_settings(config.get("impostazioni", {}))
    REELS.mkdir(parents=True, exist_ok=True)
    return make_reel(config, REELS / f"{date.today().isoformat()}-storia.mp4",
                     seconds_max=plan["secondi_max"], timings=PAGE_STORY_TIMINGS)


def page_story_post(config: dict[str, Any], force: bool = False) -> bool:
    """Storia del giorno alle 11:00 (page_story_due) oppure subito con force (--storia).
    True se la Storia è uscita."""
    if not force and not page_story_due(config):
        return False
    state = read_json(PAGE_STORY_STATE, {})
    if state.get("data") != date.today().isoformat() or force:
        state = {"data": date.today().isoformat(), "tentativi": 0, "tentativi_instagram": 0}
    targets = page_story_targets(state)
    if not targets:
        return False
    TIMER["fase"] = time.time()
    published = False
    try:
        made = make_page_story(config)
        if not made:
            state["errore"] = "video non creato"
            return False
        video, _text, ready = made
        if not ready:  # nessun menu: si riprova al giro dopo (non conta come tentativo)
            print("Storia non pubblicata: oggi nessun locale ha ancora il menu.")
            return False
        state["pronti"] = ready
        for target in targets:  # Facebook e Instagram indipendenti: l'errore di uno non ferma l'altro
            tries, key, error = (("tentativi", "id", "errore") if target == "facebook" else
                                 ("tentativi_instagram", "instagram_id", "errore_instagram"))
            name = "Pagina Facebook" if target == "facebook" else "Instagram"
            state[tries] = int(state.get(tries, 0)) + 1
            try:
                story = publish_story_facebook(video) if target == "facebook" else instagram_publish_video(video, "STORIES")
                state.update({key: story, tries: 0, f"ora_{target}": datetime.now().strftime("%H:%M")})
                state.pop(error, None)
                print(f"Storia pubblicata su {name} ({ready} locali con il menu).")
                published = True
            except LookupError as exc:
                state.update({error: str(exc), tries: 3})
                print(f"Storia NON pubblicata su {name}: {exc}")
            except Exception as exc:
                state[error] = str(exc)
                print(f"Storia NON pubblicata su {name}: {exc}")
                if int(state.get(tries, 0)) >= 3:
                    notify_phone(f"Storia non pubblicata su {name}: {str(exc)[:110]}")
        if published:
            tick("Storia del giorno")
        return published
    except Exception as exc:
        state["errore"] = str(exc)
        print(f"Storia NON pubblicata: {exc}")
    finally:
        REELS.mkdir(parents=True, exist_ok=True)
        save_json(PAGE_STORY_STATE, state)
    return False


# ------------------------------------------------------------------------------------------------
# INSTAGRAM "Menu rosticcerie" (08/11/2026): stesso materiale della Pagina Facebook.
#   - Reel del giorno: lo stesso video e le stesse regole del Reel di Facebook (reel_post): subito se
#     completo, parziale alle 11:00 poi sostituito; quelli di ieri tolti dopo mezzanotte (reel_cleanup).
#   - Storia delle 11:00: lo stesso video della Storia di Facebook (page_story_post).
# Funziona solo quando l'account Instagram (professionale) è collegato alla Pagina e il codice in
# dati/facebook.json ha anche i permessi instagram_basic e instagram_content_publish (rifare
# Collega-Facebook.bat): fino ad allora tutto resta fermo senza errori (instagram_ready).
# Instagram non accetta file dal PC: vuole un indirizzo internet. Il video si mette quindi nel sito
# dei PDF (pdf-sito\ig\, https://menurosticcerie.github.io/ig/<nome>.mp4), si aspetta che GitHub
# Pages lo serva e poi lo si passa a Instagram. In ig\ restano solo i file di oggi.
# Impostazione facoltativa: locali.json > impostazioni > "instagram": false per spegnere tutto.
# ------------------------------------------------------------------------------------------------
INSTAGRAM_HISTORY = REELS / "instagram.json"   # Reel di Instagram ancora pubblicati: [{"id", "data"}]
_INSTAGRAM: dict[str, Any] = {}                 # id dell'account, letto una volta per esecuzione


def instagram_account() -> str:
    """Id dell'account Instagram collegato alla Pagina (salvato in dati/facebook.json > instagram_id
    al primo uso). LookupError se Instagram non è collegato o mancano i permessi."""
    if "id" in _INSTAGRAM:
        if not _INSTAGRAM["id"]:
            raise LookupError(_INSTAGRAM.get("motivo", "Instagram non collegato"))
        return _INSTAGRAM["id"]
    link = read_json(FACEBOOK_CONFIG, {})
    if read_json(CONFIG, {}).get("impostazioni", {}).get("instagram") is False:
        _INSTAGRAM.update({"id": "", "motivo": "Instagram spento in locali.json (impostazioni > instagram)"})
    elif not link.get("token"):
        _INSTAGRAM.update({"id": "", "motivo": "collegamento Facebook non ancora fatto (Collega-Facebook.bat)"})
    elif link.get("instagram_id"):
        _INSTAGRAM["id"] = link["instagram_id"]
    else:
        try:
            page = facebook_call(link["pagina_id"], {"fields": "instagram_business_account{id,username}",
                                                     "access_token": link["token"]}, version=link.get("versione", ""))
            account = page.get("instagram_business_account") or {}
        except RuntimeError as exc:
            account = {}
            _INSTAGRAM["motivo"] = f"Instagram non raggiungibile: {exc}"
        if account.get("id"):
            link.update({"instagram_id": account["id"], "instagram_nome": account.get("username", "")})
            save_json(FACEBOOK_CONFIG, link)
            _INSTAGRAM["id"] = account["id"]
        else:
            _INSTAGRAM["id"] = ""
            _INSTAGRAM.setdefault("motivo", "nessun account Instagram collegato alla Pagina, oppure mancano i "
                                            "permessi instagram_basic e instagram_content_publish (Collega-Facebook.bat)")
    return instagram_account()


def instagram_ready() -> bool:
    """True se si può pubblicare su Instagram (account collegato e permessi presenti)."""
    try:
        instagram_account()
        return True
    except LookupError:
        return False


def instagram_public_url(video: Path, name: str) -> str:
    """Copia il video nel sito dei PDF (pdf-sito\\ig\\<name>.mp4), lo invia a GitHub e aspetta (al
    massimo 5 minuti) che GitHub Pages lo serva tutto. Restituisce l'indirizzo pubblico."""
    folder = PDF_SITE_DIR / "ig"
    folder.mkdir(parents=True, exist_ok=True)
    today = date.today().strftime("%Y%m%d")
    for old in folder.glob("*"):
        if not old.name.startswith(today):  # solo i file di oggi: il sito non deve crescere
            remove_file(old)
    target = folder / f"{today}-{datetime.now():%H%M%S}-{name}.mp4"  # nome nuovo: niente copie vecchie in cache
    shutil.copyfile(video, target)
    if not publish_pdf_site():
        raise RuntimeError("video non inviato al sito (GitHub): Instagram non lo può scaricare")
    site, _repo = pdf_site()
    url = f"{site}ig/{target.name}"
    size = target.stat().st_size
    deadline = time.time() + 300
    while True:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30) as answer:
                if answer.status == 200 and int(answer.headers.get("Content-Length") or size) == size:
                    return url
        except Exception:
            pass
        if time.time() > deadline:
            raise RuntimeError(f"GitHub Pages non serve ancora {url} dopo 5 minuti")
        time.sleep(15)


def instagram_publish_video(video: Path, kind: str) -> str:
    """Pubblica un video su Instagram: kind "REELS" (Reel, anche nel profilo) o "STORIES" (Storia).
    Contenitore POST {ig}/media -> attesa di status_code FINISHED -> POST {ig}/media_publish.
    Senza didascalia, come su Facebook. Restituisce l'id del contenuto pubblicato."""
    account = instagram_account()
    link = read_json(FACEBOOK_CONFIG, {})
    token, version = link["token"], link.get("versione", "")
    url = instagram_public_url(video, "reel" if kind == "REELS" else "storia")
    params = {"media_type": kind, "video_url": url, "access_token": token}
    if kind == "REELS":
        params["share_to_feed"] = "true"  # il Reel compare anche nella griglia del profilo
    container = facebook_call(f"{account}/media", params, version=version, method="POST").get("id")
    if not container:
        raise RuntimeError("Instagram non ha creato il contenitore del video")
    deadline = time.time() + 600  # Instagram elabora il video: di solito meno di un minuto
    while True:
        time.sleep(15)
        status = facebook_call(container, {"fields": "status_code,status", "access_token": token},
                               version=version)
        code = status.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram non ha accettato il video: {status.get('status') or code}")
        if time.time() > deadline:
            raise RuntimeError("Instagram non ha finito di elaborare il video in 10 minuti")
    done = facebook_call(f"{account}/media_publish", {"creation_id": container, "access_token": token},
                         version=version, method="POST")
    if not done.get("id"):
        raise RuntimeError(f"Instagram non ha pubblicato il video: {done}")
    return str(done["id"])


def instagram_delete(ids: list[str]) -> list[str]:
    """Toglie da Instagram i contenuti indicati. Restituisce quelli che non si sono potuti togliere."""
    link = read_json(FACEBOOK_CONFIG, {})
    left = []
    for item in ids:
        try:
            facebook_call(item, {"access_token": link.get("token", "")}, version=link.get("versione", ""),
                          method="DELETE")
        except RuntimeError as exc:
            if "does not exist" in str(exc).lower() or "unsupported" in str(exc).lower():
                continue  # già tolto a mano: niente da fare
            print(f"Reel di Instagram {item} non tolto (si riprova al giro dopo): {exc}")
            left.append(item)
    return left


def instagram_reel(video: Path, keep_today: bool) -> None:
    """Pubblica il Reel su Instagram e toglie i precedenti (keep_today=False: anche quelli di oggi,
    cioè il parziale delle 11:00 sostituito dal completo). Gli errori non fermano Facebook."""
    if not instagram_ready():
        return
    try:
        reel = instagram_publish_video(video, "REELS")
    except Exception as exc:
        print(f"Reel NON pubblicato su Instagram: {exc}")
        return
    print("Reel pubblicato anche su Instagram.")
    history = [item for item in read_json(INSTAGRAM_HISTORY, []) if isinstance(item, dict)]
    today = date.today().isoformat()
    old = [item for item in history if not (keep_today and item.get("data") == today)]
    left = set(instagram_delete([item["id"] for item in old])) if old else set()
    kept = [item for item in history if item not in old or item["id"] in left]
    save_json(INSTAGRAM_HISTORY, [{"id": reel, "data": today}] + kept)


def instagram_cleanup() -> None:
    """Dopo mezzanotte toglie da Instagram i Reel dei giorni precedenti (come reel_cleanup)."""
    history = [item for item in read_json(INSTAGRAM_HISTORY, []) if isinstance(item, dict)]
    today = date.today().isoformat()
    old = [item for item in history if item.get("data") != today]
    if not old or not instagram_ready():
        return
    print(f"Reel di ieri da togliere da Instagram: {len(old)}")
    left = set(instagram_delete([item["id"] for item in old]))
    save_json(INSTAGRAM_HISTORY, [item for item in history if item not in old or item["id"] in left])


def instagram_check() -> None:
    """Dice se Instagram è collegato (Prova-instagram.bat), senza pubblicare nulla."""
    try:
        account = instagram_account()
        link = read_json(FACEBOOK_CONFIG, {})
        info = facebook_call(account, {"fields": "username,name,followers_count",
                                       "access_token": link["token"]}, version=link.get("versione", ""))
        print(f"Instagram collegato: @{info.get('username')} ({info.get('name', '')}), "
              f"follower: {info.get('followers_count', '?')}")
        limit = facebook_call(f"{account}/content_publishing_limit", {"access_token": link["token"]},
                              version=link.get("versione", ""))
        usage = (limit.get("data") or [{}])[0].get("quota_usage")
        if usage is not None:
            print(f"Pubblicazioni via programma nelle ultime 24 ore: {usage}")
    except LookupError as exc:
        print(f"Instagram NON collegato: {exc}")
    except Exception as exc:
        print(f"Instagram NON funzionante: {exc}")


# ================================================================================================
# NOTIZIE LOCALI: nuova immagine ogni ora alle hh:15. Il post ha solo hashtag e sostituisce
# quello dell'ora precedente. Dal 05/11/2026 alla stessa ora si rifà anche il Meteo (prima delle News). Subito dopo viene ripubblicato il Menu, così l'ordine della Pagina è:
# 1) Menu rosticcerie, 2) News, 3) Meteo, 4) Farmacie.
# ================================================================================================
NEWS = DATA / "notizie"
NEWS_STATE = NEWS / "stato.json"
NEWS_HISTORY = NEWS / "pubblicati.json"


def news_slot(now: datetime | None = None) -> str:
    """Identificatore dell'aggiornamento orario, per esempio 2026-11-04 13:15."""
    now = now or datetime.now()
    return now.replace(minute=15, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")


def news_due(now: datetime | None = None) -> bool:
    """True dal minuto 15 in poi, finché la fascia oraria corrente non è stata pubblicata."""
    now = now or datetime.now()
    if now.minute < 15:
        return False
    return read_json(NEWS_STATE, {}).get("fascia") != news_slot(now)


def make_news() -> tuple[Path, list[Any], list[str]]:
    """Crea la scheda 1080x1350 con le cinque notizie selezionate e il relativo JSON."""
    from Notizie import create
    image, items, errors = create(5)
    print(f"Notizie create: {image.name} ({len(items)} articoli)")
    for item in items:
        print(f"- {item.town}: {item.title} [{item.source}]")
    if errors:
        print("Fonti non raggiunte: " + " | ".join(errors))
    return image, items, errors


def news_post(force: bool = False) -> bool:
    """Crea e pubblica le News con soli hashtag pertinenti, eliminando il post precedente."""
    if not force and not news_due():
        return False
    state = read_json(NEWS_STATE, {})
    TIMER["fase"] = time.time()
    try:
        image, items, errors = make_news()
        if len(items) < 5:
            raise RuntimeError(f"trovate soltanto {len(items)} notizie valide")
        towns = [item.town for item in items]
        text = hashtag_line("notizie locali", *towns)
        newest = publish_summary_facebook(image, text)
        previous = [post for post in read_json(NEWS_HISTORY, []) if post and post != newest]
        left = delete_facebook_posts(previous) if previous else []
        save_json(NEWS_HISTORY, [newest] + left)
        state = {"data": date.today().isoformat(), "fascia": news_slot(), "pubblicato": newest,
                 "pubblicato_alle": datetime.now().isoformat(timespec="seconds"),
                 "immagine": image.name, "errori_fonti": errors}
        print(f"Notizie pubblicate su Facebook: https://www.facebook.com/{newest}")
        tick("post delle notizie")
        return True
    except Exception as exc:
        state["errore"] = str(exc)
        state["ultimo_tentativo"] = datetime.now().isoformat(timespec="seconds")
        print(f"Notizie NON pubblicate: {exc}")
        notify_phone(f"Post delle notizie non pubblicato: {str(exc)[:120]}")
        return False
    finally:
        NEWS.mkdir(parents=True, exist_ok=True)
        save_json(NEWS_STATE, state)


def news_hourly(config: dict[str, Any], force: bool = False) -> bool:
    """Ogni ora alle hh:15: aggiorna Meteo e News e rimette il Menu sopra, verificando i primi tre
    post. Facebook ordina per data di pubblicazione, quindi si pubblica dal basso: prima il Meteo
    (dal 05/11/2026 aggiornato ogni ora insieme alle News, prima solo al mattino), poi le News,
    infine il Menu. La Farmacia, più vecchia, resta quarta."""
    if not force and not news_due():
        return False
    weather_on = weather_settings(config.get("impostazioni", {}))["attivo"]
    if weather_on:
        weather_post(config, force=True)  # se non riesce le News escono lo stesso (ordine sistemato al giro dopo)
    if not news_post(force=force):
        return False
    # 11/11/2026: "Chi pubblica il menu" sta tra Menu e News, quindi si ripubblica dopo le News e
    # prima del Menu; se non riesce il resto esce lo stesso (ordine sistemato al giro dopo)
    frequency_ok = frequency_wanted(config)[1] and frequency_post(config)
    daily_summary(config, force=True, refresh_pdf=False)
    wanted = [read_json(SUMMARY_STATE, {}).get("pubblicato", "")]
    if frequency_ok:
        wanted.append(read_json(FREQUENCY_STATE, {}).get("pubblicato", ""))
    wanted.append(read_json(NEWS_STATE, {}).get("pubblicato", ""))
    if weather_on:
        wanted.append(read_json(WEATHER_STATE, {}).get("pubblicato", ""))
    current = facebook_top_posts(len(wanted))
    if not all(wanted) or current[:len(wanted)] != wanted:
        raise RuntimeError(f"ordine Facebook inatteso dopo notizie e meteo: {current[:len(wanted)]}")
    print("Ordine Facebook verificato: Menu rosticcerie, " + ("Chi pubblica il menu, " if frequency_ok else "")
          + "News" + (", Meteo" if weather_on else ""))
    return True


def facebook_top_posts(limit: int = 4) -> list[str]:
    """Id dei post più recenti pubblicati dalla Pagina, nell'ordine mostrato da Facebook."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        return []
    answer = facebook_call(f"{link['pagina_id']}/feed", {
        "fields": "id,created_time", "limit": str(limit), "access_token": link["token"]},
        version=link.get("versione", ""))
    return [str(post.get("id", "")) for post in answer.get("data", []) if post.get("id")]


def enforce_top_three(config: dict[str, Any], force: bool = False) -> None:
    """Mantiene i primi post nell'ordine fisso Menu, Chi pubblica il menu, News, Meteo, Farmacia
    (dal 11/11/2026 il secondo è la tabella "Chi pubblica il menu": frequency_post; se è spenta o
    oggi Facebook l'ha rifiutata due volte l'ordine resta quello di prima, senza di lei).

    Facebook ordina per data di pubblicazione, quindi i post vengono ricreati al contrario:
    prima Farmacia, poi Meteo, News e infine Menu. Ogni metodo elimina la versione precedente.
    Se l'ordine è già corretto non viene ripubblicato nulla.
    """
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token") or not link.get("pagina_id"):
        return
    today = date.today().isoformat()
    news = read_json(NEWS_STATE, {})
    if not force and news.get("data") != today:
        return
    pharmacy = read_json(PHARMACY_STATE, {})
    weather = read_json(WEATHER_STATE, {})
    summary = read_json(SUMMARY_STATE, {})
    frequency, frequency_on = frequency_wanted(config)
    wanted = [summary.get("pubblicato", "")] + ([frequency] if frequency_on else []) + [
        news.get("pubblicato", ""), weather.get("pubblicato", ""), pharmacy.get("pubblicato", "")]
    fixed = len(wanted)  # i post fissi prima di "La tua rosticceria": 4, oppure 5 con "Chi pubblica il menu"
    names = "Menu, " + ("Chi pubblica il menu, " if frequency_on else "") + "News, Meteo, Farmacia"
    # 09/11/2026: ultimo il post "La tua rosticceria" (link diretto di ogni locale), se c'è o se va
    # pubblicato; se i suoi link non sono pronti si controllano solo i primi quattro come prima
    favorite, favorite_due = favorites_wanted(config)
    if favorite or favorite_due:
        wanted.append(favorite)
    try:
        current = facebook_top_posts(len(wanted))
    except Exception as exc:
        current = []
        print(f"Ordine dei post non letto da Facebook: {exc}")
    if not force and not favorite_due and all(wanted) and current[:len(wanted)] == wanted:
        print(f"Ordine Facebook già corretto: {names}" + (", La tua rosticceria" if len(wanted) > fixed else ""))
        return

    print(f"Ripristino i primi post: {names}" + (", La tua rosticceria" if len(wanted) > fixed else ""))
    if len(wanted) > fixed:  # il più in basso si pubblica per primo; se non riesce gli altri escono lo stesso
        favorites_post(config, force=True)
    if not pharmacy_post(config, force=True):
        raise RuntimeError("non è stato possibile pubblicare il post Farmacia")
    weather_post(config, force=True)
    if not read_json(WEATHER_STATE, {}).get("pubblicato"):
        raise RuntimeError("non è stato possibile pubblicare il post Meteo")
    if not news_post(force=True):
        raise RuntimeError("non è stato possibile pubblicare il post News")
    # "Chi pubblica il menu" dopo le News e prima del Menu: se non riesce gli altri escono lo stesso
    frequency_ok = frequency_on and frequency_post(config)
    daily_summary(config, force=True, refresh_pdf=False)

    wanted = [read_json(SUMMARY_STATE, {}).get("pubblicato", "")] + (
        [read_json(FREQUENCY_STATE, {}).get("pubblicato", "")] if frequency_ok else []) + [
        read_json(NEWS_STATE, {}).get("pubblicato", ""),
        read_json(WEATHER_STATE, {}).get("pubblicato", ""),
        read_json(PHARMACY_STATE, {}).get("pubblicato", "")]
    fixed = len(wanted)
    names = "Menu, " + ("Chi pubblica il menu, " if frequency_ok else "") + "News, Meteo, Farmacia"
    current = facebook_top_posts(fixed + 1)
    if current[:fixed] != wanted:
        raise RuntimeError(f"ordine Facebook inatteso: {current[:fixed]}")
    favorite = read_json(FAVORITES_STATE, {}).get("pubblicato", "")
    if favorite and current[fixed:fixed + 1] != [favorite]:
        print(f"Post \"{FAVORITES_TITLE}\" non è al suo posto ({current[fixed:fixed + 1]}): sistemato al prossimo giro")
    print(f"Ordine Facebook verificato: {names}" + (", La tua rosticceria" if favorite and current[fixed:fixed + 1] == [favorite] else ""))


def menus_on_top(config: dict[str, Any]) -> None:
    """Compatibilità con i richiami esistenti: mantiene i quattro post fissi."""
    enforce_top_three(config)


# ================================================================================================
# "CHI PUBBLICA IL MENU" (dal 11/11/2026, richiesta di Nino): tabella con Nome, Chiusura (giorno di
# riposo), % pubblicazione (in quanti giorni di apertura il menu è arrivato, cioè il locale NON è
# rimasto "in attesa di pubblicazione") e Orario medio (a che ora, in media, il menu compare in Menu).
# È una foto verticale 1080x1350 con lo stesso look di News, Meteo e Farmacia, pubblicata SOLO come
# post della Pagina (non è in menu.pdf, video, Reel o Storia), SECONDA: subito dopo il post dei menu
# e prima delle News (ordine tenuto da enforce_top_three e news_hourly).
#
# DATI: dati\pubblicazioni.json, il registro di chi ha pubblicato ogni giorno:
#   {"ricostruito": "AAAA-MM-GG", "giorni": {"AAAA-MM-GG": {"<id locale>": {"tipo": "menu", "ora": "HH:MM"}
#                                                          oppure {"tipo": "chiuso"}}}}
# - record_publications (alla fine di ogni giro, in run): la PRIMA volta che un locale ha il menu
#   di oggi scrive l'ora di quel controllo; cartello di riposo o avviso di chiusura = "chiuso".
# - rebuild_publications (una volta sola, se manca "ricostruito"): ricostruisce i giorni passati
#   dall'archivio (archivio\<id>\AAAA-MM-GG_HHMMSS.*: giorno del menu e ora in cui è stato trovato)
#   e dagli avvisi in ingresso\<id>\ (..._riposo.*, ..._chiusura_fino_AAAAMMGG.*).
# CONTI (publication_stats), sugli ultimi "giorni" (predefinito 30) fino a IERI (oggi non è finito):
# - contano solo i giorni in cui il programma ha girato (almeno un menu trovato) e, per ogni locale,
#   solo da quando è seguito (primo giorno in cui compare nel registro);
# - NON contano i giorni di riposo settimanale (rest_days) e quelli di chiusura per avviso;
# - menu fisso (es. Guagliò: il menu del martedì vale fino a venerdì): nei giorni del menu fisso
#   il locale risulta pubblicato se in quella settimana il menu c'era; l'orario si conta solo nel
#   giorno in cui il menu è stato davvero trovato;
# - orario: i menu trovati prima dell'inizio dei controlli (impostazioni > automatico > dalle) valgono
#   come trovati a quell'ora (erano già pronti al primo controllo del mattino). L'orario è quello in
#   cui Menu ha trovato il menu, quindi ha la precisione dei controlli (ogni 30 minuti).
# Impostazioni facoltative in locali.json > impostazioni > "frequenza":
#   {"attivo": true, "facebook": true, "giorni": 30}
# Prova senza pubblicare: Prova-frequenza.bat (--frequenza-prova). Subito sulla Pagina:
# Pubblica-frequenza.bat (--frequenza).
# ================================================================================================
PUBLICATIONS = DATA / "pubblicazioni.json"
FREQUENCY = DATA / "frequenza"
FREQUENCY_STATE = FREQUENCY / "stato.json"          # {"data", "pubblicato", "pubblicato_alle", "tentativi", "tentativi_data", "errore"?}
FREQUENCY_HISTORY = FREQUENCY / "pubblicati.json"   # id dei post della tabella ancora sulla Pagina
FREQUENCY_TITLE = "Chi pubblica il menu"
FREQUENCY_KEEP_DAYS = 400                           # giorni tenuti nel registro
WEEKDAY_SHORT = ("Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom")
ARCHIVE_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(\d{2})$")


def frequency_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """impostazioni > "frequenza" di locali.json (tutte facoltative): attivo, facebook, giorni."""
    plan = {"attivo": True, "facebook": True, "giorni": 30, **settings.get("frequenza", {})}
    try:
        plan["giorni"] = max(7, int(plan["giorni"]))
    except (TypeError, ValueError):
        plan["giorni"] = 30
    return plan


def rebuild_publications(log: dict[str, Any]) -> None:
    """Ricostruisce nel registro i giorni passati (senza toccare quelli già scritti dai giri):
    dall'archivio il primo menu trovato ogni giorno da ogni locale, dalla cartella ingresso i
    cartelli di riposo e gli avvisi di chiusura (dal giorno dell'avviso alla data "fino")."""
    days = log.setdefault("giorni", {})
    today = date.today()
    if ARCHIVE.is_dir():
        for folder in sorted(item for item in ARCHIVE.iterdir() if item.is_dir()):
            first: dict[str, str] = {}
            for path in folder.iterdir():
                match = ARCHIVE_NAME.match(path.stem)
                if not match or path.suffix.lower() not in MENU_EXTENSIONS:
                    continue
                clock = f"{match.group(2)}:{match.group(3)}"
                if match.group(1) not in first or clock < first[match.group(1)]:
                    first[match.group(1)] = clock
            for day, clock in first.items():
                days.setdefault(day, {}).setdefault(folder.name, {"tipo": "menu", "ora": clock})
    if INPUT.is_dir():
        for folder in sorted(item for item in INPUT.iterdir() if item.is_dir()):
            for path in folder.iterdir():
                try:
                    start = date.fromisoformat(path.stem[:10])
                except ValueError:
                    continue
                end = None
                if path.stem.endswith("_riposo"):
                    end = start
                else:
                    match = re.search(r"_chiusura_fino_(\d{4})(\d{2})(\d{2})", path.stem)
                    if match:
                        try:
                            end = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
                        except ValueError:
                            end = None
                if end is None or end < start or (end - start).days > 120:
                    continue
                day = start
                while day <= min(end, today):
                    days.setdefault(day.isoformat(), {})[folder.name] = {"tipo": "chiuso"}
                    day += timedelta(days=1)
    log["ricostruito"] = today.isoformat()


def read_publications() -> dict[str, Any]:
    """Il registro dati\\pubblicazioni.json; la prima volta lo ricostruisce da archivio e ingresso."""
    log = read_json(PUBLICATIONS, {})
    if not isinstance(log, dict):
        log = {}
    log.setdefault("giorni", {})
    if not log.get("ricostruito"):
        rebuild_publications(log)
        log["giorni"] = dict(sorted(log["giorni"].items()))
        save_json(PUBLICATIONS, log)
        print(f"Registro delle pubblicazioni ricostruito dall'archivio: {len(log['giorni'])} giorni")
    return log


def record_publications(shops: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
    """Alla fine di ogni giro: per ogni locale che ha il menu di OGGI scrive nel registro, solo la
    prima volta, l'ora del controllo che l'ha trovato. Cartello di riposo o avviso di chiusura:
    "chiuso" (un menu vero arrivato dopo lo sostituisce). Menu fisso che vale anche oggi senza un
    file nuovo in archivio: non si scrive niente (lo conta publication_stats, senza orario)."""
    log = read_publications()
    today = date.today()
    key = today.isoformat()
    entries = log["giorni"].setdefault(key, {})
    by_id = {shop["id"]: shop for shop in shops}
    changed = False
    for item in results:
        shop_id = item.get("id")
        if not shop_id or item.get("menu_date") != key:
            continue
        closed = bool(item.get("nota")) or item.get("source") in ("riposo settimanale", "avviso")
        old = entries.get(shop_id)
        if old and (old.get("tipo") == "menu" or closed):
            continue
        if closed:
            entries[shop_id] = {"tipo": "chiuso"}
            changed = True
            continue
        shop = by_id.get(shop_id, {})
        if today.weekday() in fixed_menu_days(shop) and not any((ARCHIVE / shop_id).glob(f"{key}_*")):
            continue  # menu fisso dei giorni scorsi: oggi non è stato pubblicato niente di nuovo
        clock = datetime.now().strftime("%H:%M")
        try:
            checked = datetime.fromisoformat(str(item.get("checked_at", "")))
            if checked.date() == today:
                clock = checked.strftime("%H:%M")
        except ValueError:
            pass
        entries[shop_id] = {"tipo": "menu", "ora": clock}
        changed = True
    if not entries:
        log["giorni"].pop(key, None)
    if changed:
        limit = (today - timedelta(days=FREQUENCY_KEEP_DAYS)).isoformat()
        log["giorni"] = dict(sorted((day, value) for day, value in log["giorni"].items() if day >= limit))
        save_json(PUBLICATIONS, log)


def rest_days_text(shop: dict[str, Any]) -> str:
    """Colonna "Chiusura": il giorno di riposo per esteso ("Domenica"), più giorni abbreviati
    ("Lun, Mar"), "—" se il locale non ha un giorno di riposo."""
    days = sorted(rest_days(shop))
    if not days:
        return "—"
    if len(days) == 1:
        return SUMMARY_WEEKDAYS[days[0]]
    return ", ".join(WEEKDAY_SHORT[day] for day in days)


def publication_stats(config: dict[str, Any], until: date | None = None) -> dict[str, Any]:
    """Conti della tabella (regole nel commento qui sopra). Restituisce {"dal", "al" (date del
    periodo davvero coperto dai dati), "giorni" (giorni contati), "righe": [{"id", "nome", "comune",
    "chiusura", "aperti", "pubblicati", "percento" (0-100 o None), "ora" ("HH:MM" o "")}]},
    righe ordinate dalla percentuale più alta (a parità di percentuale: ordine alfabetico)."""
    settings = config.get("impostazioni", {})
    plan = frequency_settings(settings)
    until = until or date.today() - timedelta(days=1)
    start = until - timedelta(days=plan["giorni"] - 1)
    log = read_publications()["giorni"]
    opening = schedule_plan(settings)["dalle"]
    try:
        floor = int(opening[:2]) * 60 + int(opening[3:5])
    except ValueError:
        floor = 8 * 60
    is_menu = lambda day, shop_id: log.get(day.isoformat(), {}).get(shop_id, {}).get("tipo") == "menu"
    period = [start + timedelta(days=offset) for offset in range((until - start).days + 1)]
    # giorni in cui il programma ha girato: almeno un menu trovato (PC spento = giorno che non conta)
    worked = [day for day in period
              if any(entry.get("tipo") == "menu" for entry in log.get(day.isoformat(), {}).values())]
    rows = []
    for shop in config.get("locali", []):
        shop_id = shop["id"]
        followed = min((day for day, entries in log.items() if shop_id in entries), default="")
        rest, fixed = rest_days(shop), fixed_menu_days(shop)
        opened = published = 0
        minutes: list[int] = []
        for day in worked:
            if not followed or day.isoformat() < followed:
                continue
            entry = log.get(day.isoformat(), {}).get(shop_id, {})
            if entry.get("tipo") == "chiuso" or day.weekday() in rest:
                continue
            opened += 1
            if entry.get("tipo") == "menu":
                published += 1
                try:
                    clock = int(entry["ora"][:2]) * 60 + int(entry["ora"][3:5])
                    minutes.append(max(floor, clock))
                except (KeyError, TypeError, ValueError):
                    pass
            elif day.weekday() in fixed and any(
                    is_menu(day - timedelta(days=back), shop_id) for back in range(1, day.weekday() + 2)):
                published += 1  # menu fisso di questa settimana: vale anche oggi
        mean = round(sum(minutes) / len(minutes)) if minutes else None
        rows.append({"id": shop_id, "nome": shop.get("nome", shop_id), "comune": shop_town(shop),
                     "chiusura": rest_days_text(shop), "aperti": opened, "pubblicati": published,
                     "percento": round(100 * published / opened) if opened else None,
                     "ora": f"{mean // 60:02d}:{mean % 60:02d}" if mean is not None else "",
                     "minuti": mean})
    # dalla percentuale più alta; a parità di percentuale in ordine alfabetico (richiesta di Nino, 11/11/2026)
    rows.sort(key=lambda row: (-(row["percento"] if row["percento"] is not None else -1),
                               sort_key_name(row["nome"])))
    return {"dal": worked[0] if worked else start, "al": worked[-1] if worked else until,
            "giorni": len(worked), "righe": rows, "ogni_minuti": schedule_plan(settings)["ogni_minuti"],
            "dalle": opening}


USUAL_TIMES: dict[str, Any] = {}  # {"giorno": "AAAA-MM-GG", "ore": {"<id>": "HH:MM"}}: conti fatti una volta per esecuzione


def usual_time(shop: dict[str, Any]) -> str:
    """Orario medio di pubblicazione del locale ("HH:MM", lo stesso della tabella "Chi pubblica il
    menu"), "" se non c'è ancora o se i conti non riescono. Serve ai cartelli IN ATTESA
    (wait_sign_image per PDF/video e waitSign nella pagina, campo "ora_media" dei dati)."""
    today = date.today().isoformat()
    if USUAL_TIMES.get("giorno") != today:
        try:
            rows = publication_stats(read_json(CONFIG, {"impostazioni": {}, "locali": []}))["righe"]
            hours = {row["id"]: row["ora"] for row in rows}
        except Exception as exc:
            print(f"Orari medi di pubblicazione non calcolati: {exc!r}")
            hours = {}
        USUAL_TIMES.update({"giorno": today, "ore": hours})
    return USUAL_TIMES["ore"].get(shop.get("id", ""), "")


def frequency_percent(row: dict[str, Any]) -> str:
    return f"{row['percento']}%" if row["percento"] is not None else "—"


def frequency_html(data: dict[str, Any]) -> str:
    """Pagina 1080x1350 da fotografare, stesso look di Meteo, News e Farmacia e PENSATA PER IL
    CELLULARE (nessuna scritta sotto i 24 px, quelle della tabella da 28 in su): logo e titolo, la
    tabella Nome / Chiusura / % pubblicazione / Orario medio (una riga bianca per locale: altezza e
    caratteri si adattano da soli al numero di locali) e in fondo il periodo e come leggere i numeri.
    La percentuale è verde da 80 in su, arancione da 50 a 79, rossa sotto 50."""
    rows = data["righe"]
    count = max(1, len(rows))
    size = 34 if count <= 14 else 30 if count <= 19 else 28
    cells = []
    for row in rows:
        percent = row["percento"]
        tone = "na" if percent is None else "ok" if percent >= 80 else "mid" if percent >= 50 else "low"
        cells.append(
            f'<div class="r" data-shop="{html.escape(str(row["id"]))}"><div class="n">{html.escape(str(row["nome"]))}</div>'
            f'<div class="k">{html.escape(row["chiusura"])}</div>'
            f'<div class="p {tone}"><i><b style="width:{percent or 0}%"></b></i><span class="D">{frequency_percent(row)}</span></div>'
            f'<div class="o D">{row["ora"] or "—"}</div></div>')
    first, last = data["dal"], data["al"]
    month = lambda day: list(MONTHS)[day.month - 1]
    period = (f"Dal {first.day} al {last.day} {month(last)}" if (first.month, first.year) == (last.month, last.year)
              else f"Dal {first.day} {month(first)} al {last.day} {month(last)}")
    logo = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f'''<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:1080px;height:1350px;position:relative;overflow:hidden;color:#1e1a16;padding:46px 44px 30px;display:flex;flex-direction:column;
  background:linear-gradient(180deg,#cfe3f7 0,#f4efe6 520px);font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.hd{{display:flex;align-items:center;gap:24px}}
.hd img{{width:120px;height:120px;border-radius:26px;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.1);object-fit:contain}}
.kk{{font-size:32px;letter-spacing:.06em;text-transform:uppercase;color:#8a5306;font-weight:700}}
h1{{font-size:78px;line-height:1;margin:2px 0 0;letter-spacing:-.02em;white-space:nowrap}}
.r,.th{{display:grid;grid-template-columns:minmax(0,1fr) 160px 226px 178px;align-items:center;column-gap:14px;padding:0 20px}}
.th{{margin-top:26px;font-size:26px;font-weight:700;color:#6b5f52;height:44px;white-space:nowrap}}
.th div:nth-child(n+2),.k,.o{{text-align:center}}
.g{{flex:1;display:grid;grid-template-rows:repeat({count},1fr);gap:6px;min-height:0}}
.r{{background:#fff;border-radius:16px;box-shadow:0 2px 8px rgba(60,40,10,.09);min-height:0}}
.n{{font-size:{size}px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.k{{font-size:28px;color:#6b5f52;white-space:nowrap}}
.p{{display:flex;align-items:center;justify-content:flex-end;gap:12px}}
.p i{{flex:1;height:12px;border-radius:6px;background:#ece5d8;overflow:hidden;display:block}}
.p i b{{display:block;height:100%;border-radius:6px;background:currentColor}}
.p span{{font-size:{size + 4}px;width:96px;text-align:right;line-height:1}}
.p.ok{{color:#15803d}}.p.mid{{color:#c2610c}}.p.low{{color:#c8283f}}.p.na{{color:#9a8f82}}
.o{{font-size:{size + 4}px;line-height:1}}
.ft{{margin-top:16px;text-align:center;font-size:25px;line-height:1.3;color:#6b5f52}}
.ft b{{color:#1e1a16}}
</style></head><body><div class="c">
<div class="hd"><img src="{logo}"><div><div class="kk">Menu rosticcerie · ultimi {data["giorni"]} giorni</div>
<h1 class="D">{html.escape(FREQUENCY_TITLE)}</h1></div></div>
<div class="th"><div>Nome</div><div>Chiusura</div><div>% pubblicazione</div><div>Orario medio</div></div>
<div class="g">{"".join(cells)}</div>
<div class="ft"><b>{html.escape(period)}</b> · % = giorni con il menu sui giorni di apertura<br>
Orario = quando il menu compare in Menu (controlli ogni {data["ogni_minuti"]} minuti dalle {html.escape(data["dalle"])})</div>
</div></body></html>'''


def render_frequency(data: dict[str, Any], target: Path, boxes: list | None = None) -> Path:
    """Fotografa frequency_html in target (JPEG 1080x1350, come Meteo, News e Farmacia).
    boxes (se passato) riceve (id del locale, (x0, y0, x1, y1)) per ogni riga della tabella:
    servono a frequency_page per rendere cliccabili i nomi nel foglio di menu.pdf."""
    page_file = target.with_suffix(".html")
    page_file.write_text(frequency_html(data), encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1350})
            page.goto(page_file.as_uri(), wait_until="load", timeout=60000)
            try:
                page.evaluate("document.fonts.ready.then(() => true)")
            except Exception:
                pass
            page.wait_for_timeout(300)
            if boxes is not None:
                found = page.evaluate("""() => [...document.querySelectorAll('[data-shop]')].map(e => {
                  const r = e.getBoundingClientRect(); return [e.dataset.shop, [r.left, r.top, r.right, r.bottom]]; })""")
                boxes.extend((shop_id, tuple(rect)) for shop_id, rect in found)
            page.screenshot(path=str(target), type="jpeg", quality=90)
        finally:
            browser.close()
    return target


def frequency_page(config: dict[str, Any], page_of: dict[str, int]):
    """Foglio A4 (1240x1754) di menu.pdf con la tabella "Chi pubblica il menu", messo SUBITO DOPO
    l'ultimo locale e prima di notizie, meteo e farmacia (11/11/2026, richiesta di Nino). Stessa
    scheda del post (1080x1350) rimpicciolita e centrata come le altre schede finali (info_pages).
    Ogni riga della tabella (nome compreso) è cliccabile e porta all'inizio della pagina di quel
    locale nello stesso PDF (page_of = id del locale -> numero di pagina). None se la tabella è
    spenta (impostazioni > frequenza > attivo) o se nel registro non c'è ancora nessun giorno."""
    from PIL import Image
    if not frequency_settings(config.get("impostazioni", {}))["attivo"]:
        return None
    data = publication_stats(config)
    if not data["giorni"]:
        return None
    FREQUENCY.mkdir(parents=True, exist_ok=True)
    boxes: list = []
    card_file = render_frequency(data, FREQUENCY / "pdf.jpg", boxes)
    width, height = 1240, 1754
    scale = INFO_CARD_WIDTH / 1080
    card_w, card_h = INFO_CARD_WIDTH, round(1350 * scale)
    dx, dy = (width - card_w) // 2, (height - card_h) // 2
    page = Image.new("RGB", (width, height), (244, 239, 230))
    with Image.open(card_file) as opened:
        page.paste(opened.convert("RGB").resize((card_w, card_h), Image.LANCZOS), (dx, dy))
    names = {row["id"]: row["nome"] for row in data["righe"]}
    for shop_id, (x0, y0, x1, y1) in boxes:
        if shop_id in page_of:
            add_link(page, (x0 * scale + dx, y0 * scale + dy, x1 * scale + dx, y1 * scale + dy),
                     f"#pagina={page_of[shop_id]}", f"Vai al menu di {names.get(shop_id, shop_id)}")
    return page


def make_frequency(config: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    """Crea dati/frequenza/AAAA-MM-GG.jpg (e .html) con i conti fino a ieri. Tiene le immagini
    degli ultimi 10 giorni. Errore se nel registro non c'è ancora nessun giorno da contare."""
    data = publication_stats(config)
    if not data["giorni"]:
        raise RuntimeError("nel registro delle pubblicazioni non c'è ancora nessun giorno completo")
    FREQUENCY.mkdir(parents=True, exist_ok=True)
    stem = FREQUENCY / date.today().isoformat()
    image = render_frequency(data, stem.with_suffix(".jpg"))
    limit = (date.today() - timedelta(days=10)).isoformat()
    for old in FREQUENCY.glob("????-??-??.*"):
        if old.stem < limit:
            remove_file(old)
    print(f"Tabella \"{FREQUENCY_TITLE}\" creata: {image.name} ({len(data['righe'])} locali, {data['giorni']} giorni)")
    return image, data


def frequency_wanted(config: dict[str, Any]) -> tuple[str, bool]:
    """(id del post "Chi pubblica il menu" sulla Pagina, True se il post fa parte dell'ordine
    fisso). False se è spento (impostazioni > frequenza), se Facebook non è collegato o se oggi la
    pubblicazione è già fallita 2 volte (così non si ripubblicano tutti i post a ogni giro)."""
    plan = frequency_settings(config.get("impostazioni", {}))
    state = read_json(FREQUENCY_STATE, {})
    posted = state.get("pubblicato", "")
    if not plan["attivo"] or not plan["facebook"] or not read_json(FACEBOOK_CONFIG, {}).get("token"):
        return posted, False
    if state.get("tentativi_data") == date.today().isoformat() and int(state.get("tentativi", 0)) >= 2:
        return posted, False
    return posted, True


def frequency_post(config: dict[str, Any]) -> bool:
    """Crea la tabella e la pubblica sulla Pagina come foto con i soli hashtag, togliendo il post
    precedente (ne resta uno solo). True solo se Facebook ha ricevuto il nuovo post. Va chiamata
    dopo le News e prima del post dei menu: Facebook ordina per data di pubblicazione."""
    state = read_json(FREQUENCY_STATE, {})
    today = date.today().isoformat()
    TIMER["fase"] = time.time()
    try:
        image, _data = make_frequency(config)
        newest = publish_summary_facebook(image, hashtag_line("menu del giorno", "rosticcerie", "Putignano"))
        if not newest:
            raise RuntimeError("Facebook non ha restituito l'id del post")
        print(f"Tabella \"{FREQUENCY_TITLE}\" pubblicata su Facebook: https://www.facebook.com/{newest}")
        old = [post for post in read_json(FREQUENCY_HISTORY, []) if post and post != newest]
        save_json(FREQUENCY_HISTORY, [newest] + (delete_facebook_posts(old) if old else []))
        state = {"data": today, "pubblicato": newest, "immagine": image.name,
                 "pubblicato_alle": datetime.now().isoformat(timespec="seconds")}
        tick("post Chi pubblica il menu")
        return True
    except Exception as exc:
        tries = int(state.get("tentativi", 0)) + 1 if state.get("tentativi_data") == today else 1
        state.update({"tentativi": tries, "tentativi_data": today, "errore": str(exc)[:300]})
        print(f"Tabella \"{FREQUENCY_TITLE}\" NON pubblicata: {exc}")
        return False
    finally:
        FREQUENCY.mkdir(parents=True, exist_ok=True)
        save_json(FREQUENCY_STATE, state)



# ================================================================================================
# SUGGERISCI ROSTICCERIA (dal 02/11/2026): pagina suggerisci.html sul sito dei PDF con un modulo
# (nome, Comune, link facoltativo) che invia i dati allo script Google Registro_click.gs
# (?azione=suggerimento): una riga nel foglio "Suggerimenti" e un'email a s.mazzarisi@mazzarisi.it.
# Nessun commento pubblico: chi suggerisce non vede gli altri suggerimenti. Nella didascalia del
# post dei menu c'è la riga "Suggerisci rosticceria: <link corto TinyURL>".
# ================================================================================================
SUGGEST_PAGE = "suggerisci.html"
SHORT_LINKS = DATA / "link-corti.json"   # {"https://...lungo": "https://tinyurl.com/..."}: creati una volta
SUGGEST_ALIASES = ("suggrost", "suggerisci-rost", "suggeriscimenu", "suggeriscirosticceria")  # dal più corto
MENU_PDF_ALIASES = ("menurostpdf", "menuoggipdf", "menudioggi", "menurosticceriepdf")       # link corto di menu.pdf
LISTEN_ALIASES = ("menurostmp3", "menuascolta", "ascoltamenu", "menurosticceriemp3")       # link corto di ascolta.html

SUGGEST_PAGE_HTML = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Suggerisci una rosticceria</title>
<meta property="og:title" content="Suggerisci una rosticceria"><meta property="og:description" content="Menu rosticcerie di Putignano e dintorni: segnalaci una rosticceria che manca.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{box-sizing:border-box}html,body{margin:0}
body{background:#f4efe6;color:#1e1a16;font:18px "Atkinson Hyperlegible","Segoe UI",system-ui,sans-serif}
.w{max-width:480px;margin:0 auto;padding:22px 16px 40px}
.hd{display:flex;align-items:center;gap:14px}
.hd img{width:64px;height:64px;border-radius:16px;background:#fff;box-shadow:0 3px 10px rgba(0,0,0,.1);object-fit:contain}
.kk{font-size:14px;letter-spacing:.06em;text-transform:uppercase;color:#b8700a;font-weight:700}
h1{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800;font-size:30px;line-height:1.05;margin:2px 0 0;letter-spacing:-.01em}
p.in{margin:18px 0 20px;line-height:1.4;color:#4d443a}
.card{background:#fff;border-radius:20px;padding:20px 18px;box-shadow:0 3px 12px rgba(60,40,10,.10)}
label{display:block;font-weight:700;margin:0 0 6px}label span{font-weight:400;color:#8a7f73}
input{width:100%;font:inherit;padding:13px 14px;border:2px solid #e3d9c9;border-radius:14px;background:#fffdf9;margin-bottom:16px;outline:none}
input:focus{border-color:#e8921e}
.hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
button{width:100%;font:700 20px "Atkinson Hyperlegible","Segoe UI",sans-serif;padding:15px;border:0;border-radius:16px;background:#1d7f46;color:#fff;cursor:pointer}
button:disabled{opacity:.6}
.err{color:#b4501a;font-weight:700;min-height:1.2em;margin:-4px 0 12px}
.ok{display:none;text-align:center;padding:30px 10px}
.ok .v{width:76px;height:76px;border-radius:50%;background:#1d7f46;color:#fff;font-size:44px;display:grid;place-items:center;margin:0 auto 14px}
.ok h2{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-size:28px;margin:0 0 8px}
a.app{display:block;text-align:center;margin-top:22px;color:#b8700a;font-weight:700;text-decoration:none}
</style></head><body><div class="w">
<div class="hd"><img src="logo.jpg" alt=""><div><div class="kk">Menu rosticcerie</div><h1>Suggerisci una rosticceria</h1></div></div>
<p class="in">Conosci una rosticceria di Putignano o dintorni che pubblica il menu del giorno e che nell'app non c'è? Segnalacela: la valuteremo.</p>
<div class="card"><form id="f" novalidate>
<label for="nome">Nome della rosticceria</label><input id="nome" maxlength="80" autocomplete="off" required>
<label for="comune">Comune</label><input id="comune" maxlength="60" autocomplete="off" required>
<label for="link">Link <span>(facoltativo: pagina Facebook, Instagram o sito)</span></label><input id="link" maxlength="300" inputmode="url" autocomplete="off">
<div class="hp" aria-hidden="true"><input id="sito" tabindex="-1" autocomplete="off"></div>
<div class="err" id="err"></div><button id="b">Invia</button></form>
<div class="ok" id="ok"><div class="v">&#10003;</div><h2>Grazie!</h2><div>Il suggerimento è arrivato: lo valuteremo.</div></div></div>
<a class="app" href="{{APP}}">Apri l'app Menu &rarr;</a>
</div><script>
var LOG = "{{LOG}}";
var f = document.getElementById('f'), err = document.getElementById('err'), b = document.getElementById('b');
function v(id) { return document.getElementById(id).value.trim(); }
function fatto() { f.style.display = 'none'; document.getElementById('ok').style.display = 'block'; }
f.addEventListener('submit', function (e) {
  e.preventDefault(); err.textContent = '';
  if (!v('nome') || !v('comune')) { err.textContent = 'Scrivi il nome della rosticceria e il Comune.'; return; }
  if (!navigator.onLine) { err.textContent = 'Sembra che manchi la connessione: riprova.'; return; }
  b.disabled = true; b.textContent = 'Invio...';
  var q = new URLSearchParams({azione: 'suggerimento', nome: v('nome'), comune: v('comune'), link: v('link'),
                               hp: v('sito'), dispositivo: navigator.userAgent.slice(0, 100)});
  fetch(LOG + '?' + q.toString(), {redirect: 'follow'}).then(function (r) { return r.text(); }).then(function (t) {
    t = (t || '').trim();
    if (t === 'ok') return fatto();
    b.disabled = false; b.textContent = 'Invia';
    err.textContent = t === 'troppi' ? 'Oggi sono arrivati già molti suggerimenti: riprova domani.'
                                     : 'Invio non riuscito: riprova tra poco.';
  }).catch(function () { fatto(); });  // risposta non leggibile dal browser: la richiesta è comunque partita
});
</script></body></html>
"""


def open_url(address: str, timeout: int = 30) -> bytes:
    """Legge un indirizzo https. Se i certificati di Python sul PC sono scaduti
    (CERTIFICATE_VERIFY_FAILED) riprova con certifi e poi con certifi aggiornato."""
    import ssl
    last: Exception | None = None
    for context in (lambda: None, certifi_context, lambda: certifi_context(upgrade=True)):
        try:
            with urllib.request.urlopen(address, timeout=timeout, context=context()) as answer:
                return answer.read()
        except Exception as exc:
            last = exc
            if not (isinstance(getattr(exc, "reason", exc), ssl.SSLError) or "CERTIFICATE" in str(exc).upper()):
                raise
    raise RuntimeError(f"certificati non validi: {last}")


def short_link(url: str, aliases: tuple[str, ...] = ()) -> str:
    # memoria per url E nomi provati: cambiando l'elenco dei nomi (es. nomi più corti, 04/11/2026)
    # il link si ricrea da solo invece di riusare quello vecchio
    return short_link_cached(url, aliases, f"{url} | {','.join(aliases)}" if aliases else url)


def short_link_cached(url: str, aliases: tuple[str, ...], key: str) -> str:
    """Link corto TinyURL per url, creato UNA volta e salvato in dati/link-corti.json. Prova prima i
    nomi in aliases (tinyurl.com/<nome>), poi un codice qualsiasi. Se TinyURL non risponde restituisce
    url (lungo) e riprova la volta dopo."""
    import urllib.parse
    saved = read_json(SHORT_LINKS, {})
    if saved.get(key):
        return saved[key]
    for alias in list(aliases) + [""]:
        query = {"url": url, **({"alias": alias} if alias else {})}
        try:
            text = open_url("https://tinyurl.com/api-create.php?" + urllib.parse.urlencode(query), 20)
            text = text.decode("utf-8", "replace").strip()
        except Exception as exc:
            print(f"   link corto non creato ({alias or 'senza nome'}): {exc}")
            continue
        if text.startswith("https://tinyurl.com/") or text.startswith("http://tinyurl.com/"):
            short = text.replace("http://", "https://", 1)
            saved[key] = short
            save_json(SHORT_LINKS, saved)
            print(f"Link corto creato: {short} -> {url}")
            return short
    return url


def write_suggest_page(config: dict[str, Any]) -> bool:
    """Scrive pdf-sito/suggerisci.html (e logo.jpg) se c'è l'indirizzo dello script Google
    (impostazioni > registro_click_url). True se la pagina c'è."""
    log = config.get("impostazioni", {}).get("registro_click_url", "")
    if not log:
        return False
    (PDF_SITE_DIR / SUGGEST_PAGE).write_text(
        SUGGEST_PAGE_HTML.replace("{{LOG}}", log).replace("{{APP}}", SHORT_URL), encoding="utf-8")
    if APP_LOGO.is_file():
        try:
            from PIL import Image
            with Image.open(APP_LOGO) as logo:
                logo.convert("RGB").resize((192, 192), Image.LANCZOS).save(PDF_SITE_DIR / "logo.jpg", quality=90)
        except Exception:
            shutil.copy2(APP_LOGO, PDF_SITE_DIR / "logo.jpg")
    return True


def suggest_line() -> str:
    """Riga della didascalia del post dei menu, es. "Suggerisci rosticceria: https://tinyurl.com/...".
    "" se la pagina non è ancora sul sito dei PDF."""
    if not (PDF_SITE_DIR / SUGGEST_PAGE).is_file():
        return ""
    return f"Suggerisci rosticceria: {suggest_link()}"


def suggest_link() -> str:
    """Link corto della pagina suggerisci.html ("" se non è ancora sul sito dei PDF)."""
    if not (PDF_SITE_DIR / SUGGEST_PAGE).is_file():
        return ""
    return short_link(pdf_site()[0] + SUGGEST_PAGE, SUGGEST_ALIASES)


def listen_link() -> str:
    """Link corto di ascolta.html (Menu.mp3 in sottofondo + le pagine di menu.pdf) per il post dei
    menu; "" se sul sito dei PDF mancano la pagina o la musica (es. Menu.mp3 tolto dalla cartella)."""
    if not (PDF_SITE_DIR / LISTEN_PAGE).is_file() or not (PDF_SITE_DIR / SITE_SONG).is_file() \
            or not (ROOT / SONG).is_file():
        return ""
    return short_link(pdf_site()[0] + LISTEN_PAGE, LISTEN_ALIASES)


# ================================================================================================
# PAGINA DI OGNI ROSTICCERIA CON IL CUORE (dal 09/11/2026, richiesta di Nino): sul sito dei PDF
# https://menurosticcerie.github.io/r/<id>/ c'è una pagina per ogni locale, aperta dal pulsante
# rosso "♥ Salva" di ogni foglio di menu.pdf e dai link del post "La tua rosticceria". Mostra il
# menu di oggi (stessa immagine A4 del PDF del locale) e due pulsanti:
#   ♥ Metti sul telefono / sul desktop: la pagina è una piccola "app" (manifest con nome del locale
#     e logo di Menu rosticcerie): Chrome/Edge su PC e Chrome su Android mostrano la finestra
#     "Installa" (un clic: icona sul desktop / sulla Home che apre subito questo menu). Dove non si
#     può (iPhone, dentro Facebook, Firefox) un riquadro spiega i due passaggi da fare.
#   Condividi: il pannello Condividi del telefono (navigator.share) con nome e link corto; sul PC
#     senza pannello copia il link.
# File: r/icona-180.png, r/icona-192.png, r/icona-512.png (logo di Menu, una volta) e per ogni
# locale r/<id>/index.html, manifest.webmanifest, sw.js (necessario a qualche browser per
# l'installazione: non salva niente, passa tutto alla rete), logo.jpg, menu.jpg (salvato come le
# pagine di ascolta.html: stessi byte, quindi git non lo invia due volte).
# ================================================================================================
SHOP_PAGES = "r"   # cartella del sito dei PDF con le pagine dei locali


def shop_page_url(shop_id: str, settings: dict[str, Any] | None = None) -> str:
    """Indirizzo della pagina del locale sul sito dei PDF (senza nome e cognome)."""
    return f"{pdf_site(settings)[0]}{SHOP_PAGES}/{shop_id}/"


def favorite_aliases(shop_id: str) -> tuple[str, ...]:
    """Nomi da provare per il link corto della pagina di una rosticceria, dal più corto
    (fantasiamenu, menu-fantasia, ...). I nomi menu<id> erano dei vecchi link ai PDF (09/11 pomeriggio)
    e restano a quelli: TinyURL non permette di cambiare dove porta un nome."""
    plain = re.sub(r"[^a-z0-9]", "", shop_id.lower())
    return (f"{plain}menu", f"menu-{plain}", f"menurost-{plain}", f"rosticceria-{plain}")


SHOP_PAGE_HTML = r"""<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>@@NAME@@ · menu del giorno</title>
<meta name="description" content="Il menu del giorno di @@NAME@@ (@@TOWN@@), sempre aggiornato. Menu rosticcerie: servizio gratuito e senza scopo di lucro.">
<meta property="og:title" content="@@NAME@@ · menu del giorno"><meta property="og:description" content="Il menu di oggi di @@NAME@@, sempre aggiornato">
<meta property="og:image" content="@@SITE@@@@DIR@@menu.jpg"><meta property="og:url" content="@@SITE@@@@DIR@@">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" href="../icona-192.png"><link rel="apple-touch-icon" href="../icona-180.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="@@SHORT@@"><meta name="theme-color" content="#e8921e">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{box-sizing:border-box}html,body{margin:0}
body{background:#f4efe6;color:#1e1a16;font:18px "Atkinson Hyperlegible","Segoe UI",system-ui,sans-serif}
.w{max-width:760px;margin:0 auto;padding:16px 14px 40px}
.hd{display:flex;align-items:center;gap:14px}
.hd img{width:64px;height:64px;border-radius:16px;background:#fff;box-shadow:0 3px 10px rgba(0,0,0,.1);object-fit:contain;flex:none}
.kk{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#b8700a;font-weight:700}
h1{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800;font-size:28px;line-height:1.05;margin:2px 0 0;letter-spacing:-.01em}
.tw{color:#6b5f52;font-size:16px}
.bt{display:flex;gap:10px;margin:16px 0 12px}
.bt button{flex:1;font:700 18px "Atkinson Hyperlegible","Segoe UI",sans-serif;padding:14px 8px;border:0;border-radius:16px;cursor:pointer;
  display:flex;align-items:center;justify-content:center;gap:8px;color:#fff;min-height:54px}
#inst{background:#c8283f}#cond{background:#1d7f46}
.bt svg{width:22px;height:22px;flex:none}
.aiuto{display:none;background:#fff;border:3px solid #c8283f;border-radius:18px;padding:14px 16px;margin:0 0 14px;line-height:1.35}
.aiuto.on{display:block}.aiuto b{color:#c8283f}.aiuto ol{margin:8px 0 0;padding-left:22px}.aiuto li{margin:4px 0}
.aiuto .x{float:right;border:0;background:none;font-size:26px;line-height:1;color:#6b5f52;cursor:pointer;padding:0 0 0 10px}
.ok{display:none;background:#1d7f46;color:#fff;border-radius:14px;padding:10px 14px;margin:0 0 12px;font-weight:700}
.ok.on{display:block}
.menu{display:block;width:100%;height:auto;border-radius:14px;background:#fff;box-shadow:0 3px 12px rgba(60,40,10,.12)}
.ft{text-align:center;margin-top:18px}.ft a{color:#b8700a;font-weight:700;text-decoration:none;display:inline-block;margin:6px 10px}
.st .bt #inst{display:none}
.freccia{position:fixed;left:50%;bottom:6px;transform:translateX(-50%);font-size:44px;color:#c8283f;display:none;animation:su 1s infinite}
.freccia.on{display:block}@keyframes su{50%{transform:translate(-50%,-10px)}}
</style></head><body><div class="w">
<div class="hd"><img src="logo.jpg?v=@@V@@" alt=""><div><div class="kk">Menu rosticcerie</div><h1>@@NAME@@</h1><div class="tw">@@TOWN@@</div></div></div>
<div class="bt"><button id="inst" type="button"><svg viewBox="0 0 24 24"><path fill="#fff" d="M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.7 4.5c2.1 0 3.5 1.1 4.3 2.4.8-1.3 2.2-2.4 4.3-2.4 3.7 0 5.8 3.9 4.3 7.3C19.5 16.4 12 21 12 21z"/></svg><span id="instL">Metti sul telefono</span></button>
<button id="cond" type="button"><svg viewBox="0 0 24 24"><path fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" d="M12 3v12M7 8l5-5 5 5M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/></svg>Condividi</button></div>
<div class="ok" id="ok"></div>
<div class="aiuto" id="aiuto"><button class="x" type="button" aria-label="Chiudi">&times;</button><div id="aiutoT"></div></div>
<img class="menu" id="menu" src="menu.jpg?v=@@V@@" alt="Menu di oggi di @@NAME@@" width="1240" height="1754">
<div class="ft"><a href="../../menu.pdf">Tutti i menu di oggi</a><a href="@@APP@@">App Menu</a></div>
</div><div class="freccia" id="freccia">&#8595;</div>
<script>
var NAME = @@JSNAME@@, LINK = @@JSLINK@@;
var ua = navigator.userAgent, ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
var android = /Android/.test(ua), mobile = ios || android, social = /FBAN|FBAV|FB_IAB|FBIOS|Instagram|Messenger/.test(ua);
var standalone = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
var firefox = /Firefox|FxiOS/.test(ua), edge = /Edg\//.test(ua), safari = ios && !/CriOS|FxiOS|EdgiOS/.test(ua);
var D = document, $ = function (id) { return D.getElementById(id); }, prompt = null;
if (standalone) D.body.className = 'st';
$('instL').textContent = mobile ? 'Metti sul telefono' : 'Metti sul desktop';
/* menu sempre fresco: l'immagine si ricarica con un numero che cambia ogni minuto */
$('menu').src = 'menu.jpg?t=' + Math.floor(Date.now() / 60000);
try { if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js'); } catch (e) {}
window.addEventListener('beforeinstallprompt', function (e) { e.preventDefault(); prompt = e; });
window.addEventListener('appinstalled', function () { mostraOk(mobile ? 'Fatto! Trovi ' + NAME + ' sulla schermata Home.' : 'Fatto! Trovi ' + NAME + ' sul desktop e nel menu Start.'); });
function mostraOk(t) { var o = $('ok'); o.textContent = t; o.className = 'ok on'; chiudiAiuto(); }
function aiuto(html, freccia) { $('aiutoT').innerHTML = html; $('aiuto').className = 'aiuto on'; $('freccia').className = 'freccia' + (freccia ? ' on' : ''); $('aiuto').scrollIntoView({behavior: 'smooth', block: 'nearest'}); }
function chiudiAiuto() { $('aiuto').className = 'aiuto'; $('freccia').className = 'freccia'; }
D.querySelector('.aiuto .x').onclick = chiudiAiuto;
$('inst').onclick = function () {
  if (prompt) { prompt.prompt(); prompt.userChoice.then(function (r) { prompt = null; if (r.outcome === 'accepted') mostraOk('Fatto! ' + NAME + (mobile ? ' è sulla schermata Home.' : ' è sul desktop.')); }); return; }
  if (android && social) {  /* dentro Facebook: si riapre la pagina in Chrome, che sa installarla */
    location.href = 'intent://' + location.host + location.pathname + '#Intent;scheme=https;package=com.android.chrome;end'; return; }
  if (ios && social) return aiuto('<b>Prima apri la pagina in Safari:</b><ol><li>tocca i <b>tre puntini</b> &middot;&middot;&middot; in alto a destra</li><li>tocca <b>Apri nel browser</b> (o Apri in Safari)</li><li>poi tocca di nuovo il cuore rosso &#9829;</li></ol>');
  if (ios) return aiuto('<b>Due tocchi e ' + NAME + ' è sul telefono:</b><ol><li>tocca il pulsante <b>Condividi</b> di ' + (safari ? 'Safari (il quadrato con la freccia, in basso)' : 'questo browser') + '</li><li>scorri e tocca <b>Aggiungi alla schermata Home</b>, poi <b>Aggiungi</b></li></ol>', safari);
  if (android) return aiuto('<b>Per mettere ' + NAME + ' sul telefono:</b><ol><li>tocca il menu <b>&#8942;</b> in alto a destra</li><li>tocca <b>Aggiungi a schermata Home</b> (o <b>Installa app</b>)</li></ol>');
  if (firefox) return aiuto('<b>Con Firefox:</b> trascina il <b>lucchetto</b> a sinistra dell\'indirizzo, in alto, sul desktop.<br>Con <b>Chrome</b> o <b>Edge</b> invece basta un clic su questo pulsante e l\'icona di Menu rosticcerie compare sul desktop.');
  return aiuto(edge ? '<b>In Edge:</b> menu <b>&middot;&middot;&middot;</b> in alto a destra &rarr; <b>App</b> &rarr; <b>Installa questo sito come app</b>, poi lascia la spunta su <b>Crea collegamento sul desktop</b>.'
                    : '<b>In Chrome:</b> menu <b>&#8942;</b> in alto a destra &rarr; <b>Trasmetti, salva e condividi</b> &rarr; <b>Installa pagina come app</b> (o <b>Crea scorciatoia</b>, con la spunta su <b>Apri come finestra</b>).');
};
$('cond').onclick = function () {
  var dati = {title: NAME + ' · menu del giorno', text: 'Il menu di oggi di ' + NAME + ':', url: LINK};
  if (navigator.share) { navigator.share(dati).catch(function () {}); return; }
  var fatto = function () { mostraOk('Link copiato: ' + LINK + ' (incollalo dove vuoi)'); };
  if (navigator.clipboard) navigator.clipboard.writeText(LINK).then(fatto, function () { prompt_copia(); }); else prompt_copia();
  function prompt_copia() { aiuto('<b>Copia questo link:</b><br><span style="user-select:all">' + LINK + '</span>'); }
};
</script></body></html>
"""

SHOP_PAGE_SW = """// Menu rosticcerie: serve solo perché il browser permetta di installare la pagina. Non salva
// niente: ogni richiesta va in rete, così il menu è sempre quello di oggi.
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (e) { e.respondWith(fetch(e.request)); });
"""


def write_shop_icons() -> None:
    """r/icona-180/192/512.png dal logo di Menu (rifatte solo se il logo cambia)."""
    folder = PDF_SITE_DIR / SHOP_PAGES
    folder.mkdir(parents=True, exist_ok=True)
    if not APP_LOGO.is_file():
        return
    stamp = file_hash(APP_LOGO)[:12]
    mark = folder / "icona.txt"
    if mark.is_file() and mark.read_text(encoding="utf-8").strip() == stamp \
            and all((folder / f"icona-{size}.png").is_file() for size in (180, 192, 512)):
        return
    from PIL import Image
    with Image.open(APP_LOGO) as logo:
        logo = logo.convert("RGB")
        side = max(logo.size)  # quadrato bianco con il logo al centro (icona mai deformata)
        square = Image.new("RGB", (side, side), (255, 255, 255))
        square.paste(logo, ((side - logo.width) // 2, (side - logo.height) // 2))
        for size in (180, 192, 512):
            square.resize((size, size), Image.LANCZOS).save(folder / f"icona-{size}.png", optimize=True)
    mark.write_text(stamp, encoding="utf-8")


def write_shop_pages(config: dict[str, Any], pages: list[dict[str, Any]]) -> None:
    """r/<id>/ per ogni locale delle pagine di menu.pdf (vedi il blocco sopra SHOP_PAGES)."""
    settings = config.get("impostazioni", {})
    site = pdf_site(settings)[0]
    write_shop_icons()
    version = datetime.now().strftime("%Y%m%d%H%M")
    shops = {shop.get("id"): shop for shop in config.get("locali", [])}
    for page in pages:
        entry = page.get("entry", {})
        shop_id = entry.get("id")
        if not shop_id or shop_id == "riepilogo" or page.get("tipo") == "riepilogo":
            continue
        shop = shops.get(shop_id, entry)
        name = str(shop.get("nome") or entry.get("nome") or shop_id)
        town = str(shop.get("comune") or entry.get("comune") or "")
        folder = PDF_SITE_DIR / SHOP_PAGES / shop_id
        folder.mkdir(parents=True, exist_ok=True)
        page["a4"].convert("RGB").save(folder / "menu.jpg", quality=PDF_JPEG_QUALITY, optimize=True)
        logo = shop_logo_source(shop)
        mark = folder / "logo.txt"  # logo rifatto solo se cambia quello in loghi
        if logo and (not (folder / "logo.jpg").is_file() or not mark.is_file()
                     or mark.read_text(encoding="utf-8") != file_hash(logo)[:12]):
            from PIL import Image
            with Image.open(logo) as picture:
                picture.convert("RGB").resize((192, 192), Image.LANCZOS).save(folder / "logo.jpg", quality=88)
            mark.write_text(file_hash(logo)[:12], encoding="utf-8")
        page_url = shop_page_url(shop_id, settings)
        link = short_link(page_url, favorite_aliases(shop_id))
        short = name if len(name) <= 14 else name.split(" - ")[0][:14].strip()
        # id ASSOLUTO e diverso per ogni locale: con "./" sarebbe la radice del sito per tutti e il
        # browser crederebbe che le rosticcerie siano la stessa app (se ne installerebbe una sola)
        manifest = {"id": f"/{SHOP_PAGES}/{shop_id}/", "name": name, "short_name": short,
                    "description": f"Il menu del giorno di {name}" + (f" ({town})" if town else "") + " - Menu rosticcerie",
                    "start_url": "./", "scope": "./", "display": "standalone", "lang": "it",
                    "background_color": "#f4efe6", "theme_color": "#e8921e",
                    "icons": [{"src": "../icona-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                              {"src": "../icona-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}]}
        (folder / "manifest.webmanifest").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        (folder / "sw.js").write_text(SHOP_PAGE_SW, encoding="utf-8")
        text = (SHOP_PAGE_HTML.replace("@@NAME@@", html.escape(name)).replace("@@TOWN@@", html.escape(town))
                .replace("@@SHORT@@", html.escape(short)).replace("@@SITE@@", site)
                .replace("@@DIR@@", f"{SHOP_PAGES}/{shop_id}/").replace("@@V@@", version)
                .replace("@@APP@@", SHORT_URL).replace("@@JSNAME@@", json.dumps(name))
                .replace("@@JSLINK@@", json.dumps(link)))
        (folder / "index.html").write_text(text, encoding="utf-8")


# ================================================================================================
# POST "LA TUA ROSTICCERIA" (dal 09/11/2026): su Facebook non si può mostrare a ogni utente un primo
# post diverso (la Pagina è uguale per tutti), quindi chi segue UNA sola rosticceria ha il suo link
# diretto. Ogni locale ha già sul sito dei PDF il suo <id>.pdf (menu di oggi, cartello CHIUSO o IN
# ATTESA), rifatto a ogni giro: per ognuno si crea UNA volta un link corto TinyURL
# (tinyurl.com/menu<id>, vedi FAVORITE_ALIASES) e sulla Pagina c'è un post fisso, QUINTO dopo Menu,
# News, Meteo e Farmacia (lo tiene lì enforce_top_three), con un'immagine 16:9 e nel testo
# l'elenco "Nome (Comune): link". L'utente salva il link della sua rosticceria (preferiti o Home del
# telefono) e con un tocco vede subito solo quel menu. menu.pdf e video.mp4 non cambiano.
# Il post si rifà da solo solo quando cambia il testo (es. una rosticceria aggiunta o tolta).
# Stato in dati/preferite/stato.json: {"pubblicato", "testo", "ora", "precedenti"}.
# ================================================================================================
FAVORITES = DATA / "preferite"
FAVORITES_STATE = FAVORITES / "stato.json"
FAVORITES_TITLE = "La tua rosticceria"
FAVORITES_FORMAT = "1080x1350-cuore"   # formato dell'immagine: se cambia, il post si ripubblica da solo


def favorite_shops(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Locali del post "La tua rosticceria": quelli con la loro pagina r/<id>/ sul sito, in ordine alfabetico."""
    shops = [shop for shop in config.get("locali", [])
             if shop.get("id") and (PDF_SITE_DIR / SHOP_PAGES / shop["id"] / "index.html").is_file()]
    return sorted(shops, key=lambda shop: sort_key_name(str(shop.get("nome") or shop["id"])))


def favorite_links(config: dict[str, Any]) -> list[tuple[str, str, str]] | None:
    """[(nome, Comune, link corto)] in ordine alfabetico, solo per i locali che hanno la loro pagina
    r/<id>/ sul sito (dal 09/11/2026 sera i link portano lì, prima al PDF del locale). None se manca
    anche un solo link corto (TinyURL non ha risposto): si riprova al giro dopo, così nel post non
    finiscono mai link lunghi con il nome del sito."""
    rows = []
    for shop in favorite_shops(config):
        shop_id = str(shop["id"])
        link = short_link(shop_page_url(shop_id, config.get("impostazioni", {})), favorite_aliases(shop_id))
        if not link.startswith("https://tinyurl.com/"):
            return None
        rows.append((str(shop.get("nome") or shop_id), str(shop.get("comune") or ""), link))
    return rows


def favorites_html(config: dict[str, Any]) -> str:
    """Pagina 1080x1350 da fotografare (stesso formato e grafica di Meteo, News e Farmacia, PENSATA
    PER IL CELLULARE: nessuna scritta sotto i 28 px): logo e titolo "La tua rosticceria", una riga di
    spiegazione, le rosticcerie in due colonne (logo, nome, Comune; le righe si adattano da sole al
    numero di locali), il riquadro verde "il link è nel testo del post" e in fondo l'indirizzo dell'app."""
    shops = favorite_shops(config)
    rows = max(1, -(-len(shops) // 2))
    name_size = 34 if rows <= 7 else 30 if rows <= 10 else 28
    logo_size = 74 if rows <= 7 else 62 if rows <= 10 else 50
    cards = []
    for shop in shops:
        logo = shop_logo_source(shop)
        picture = (f'<img src="{logo.as_uri()}">' if logo else
                   f'<div class="ni D">{html.escape(str(shop.get("nome") or "?")[:1].upper())}</div>')
        town = f'<div class="ct">{html.escape(str(shop.get("comune") or ""))}</div>' if shop.get("comune") else ""
        cards.append(f'<div class="cd">{picture}<div class="tx"><div class="nm">'
                     f'{html.escape(str(shop.get("nome") or shop["id"]))}</div>{town}</div></div>')
    app = APP_LOGO.as_uri() if APP_LOGO.exists() else ""
    return f'''<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,800&family=Atkinson+Hyperlegible:wght@400;700&display=swap">
<style>
*{{box-sizing:border-box}}html,body{{margin:0}}
.c{{width:1080px;height:1350px;position:relative;overflow:hidden;color:#1e1a16;padding:46px 44px;display:flex;flex-direction:column;
  background:linear-gradient(180deg,#ffe3a3 0,#f4efe6 520px);font-family:"Atkinson Hyperlegible","Segoe UI",sans-serif}}
.D{{font-family:"Bricolage Grotesque","Segoe UI",sans-serif;font-weight:800}}
.hd{{display:flex;align-items:center;gap:24px}}
.hd img{{width:120px;height:120px;border-radius:26px;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.1);object-fit:contain}}
.kk{{font-size:32px;letter-spacing:.06em;text-transform:uppercase;color:#8a5306;font-weight:700}}
h1{{font-size:78px;line-height:1;margin:2px 0 0;letter-spacing:-.02em}}
.in{{font-size:38px;line-height:1.2;margin:30px 4px 24px;font-weight:700}}
.g{{flex:1;display:grid;grid-template-columns:1fr 1fr;grid-template-rows:repeat({rows},1fr);gap:12px;min-height:0}}
.cd{{background:#fff;border-radius:22px;padding:0 18px;display:flex;align-items:center;gap:16px;min-width:0;
  box-shadow:0 3px 10px rgba(60,40,10,.10)}}
.cd img,.ni{{width:{logo_size}px;height:{logo_size}px;flex:none;border-radius:14px;object-fit:contain;background:#fff}}
.ni{{display:grid;place-items:center;background:#f4efe6;font-size:{logo_size // 2}px}}
.tx{{min-width:0}}
.nm{{font-size:{name_size}px;font-weight:700;line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.ct{{font-size:28px;color:#6b5f52;line-height:1.1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.tip{{margin-top:22px;background:#1d7f46;color:#fff;border-radius:26px;padding:22px 30px;font-size:40px;
  font-weight:700;line-height:1.15;display:flex;align-items:center;gap:20px}}
.tip i{{font-style:normal;font-size:52px}}
.ft{{text-align:center;margin-top:16px}}
.ft .u{{font-size:46px}}.ft .u span{{color:#b8700a}}
</style></head><body><div class="c">
<div class="hd"><img src="{app}"><div><div class="kk">Menu rosticcerie</div>
<h1 class="D">La tua rosticceria</h1></div></div>
<div class="in">Ti interessa una sola rosticceria? Mettila sul telefono o sul PC: un tocco e vedi subito il suo menu.</div>
<div class="g">{"".join(cards)}</div>
<div class="tip"><i>♥</i><span>Tocca il suo link nel testo del post, poi il cuore rosso: è sulla Home o sul desktop</span></div>
<div class="ft"><div class="u D">tinyurl.com/<span>menurosticcerie</span></div></div>
</div></body></html>'''


def render_favorites(config: dict[str, Any], target: Path) -> Path:
    """Fotografa favorites_html in target (JPEG 1080x1350, come Meteo, News e Farmacia)."""
    page_file = target.with_suffix(".html")
    page_file.write_text(favorites_html(config), encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1350})
            page.goto(page_file.as_uri(), wait_until="load", timeout=60000)
            try:
                page.evaluate("document.fonts.ready.then(() => true)")
            except Exception:
                pass
            page.wait_for_timeout(300)
            page.screenshot(path=str(target), type="jpeg", quality=90)
        finally:
            browser.close()
    return target


def favorites_text(config: dict[str, Any]) -> str:
    """Testo del post "La tua rosticceria" ("" se i link non sono ancora tutti pronti)."""
    rows = favorite_links(config)
    if not rows:
        return ""
    lines = ["Ti interessa una sola rosticceria?",
             "Tocca il link della tua preferita: si apre il suo menu del giorno, sempre aggiornato. "
             "Poi tocca il cuore rosso ♥ per metterla sulla Home del telefono o sul desktop del PC, "
             "oppure Condividi per mandarla a chi vuoi.", ""]
    lines += [f"{name}{f' ({town})' if town else ''}: {link}" for name, town, link in rows]
    lines += ["", f"Tutti i menu insieme: {SHORT_URL.replace('https://', '')}"]
    return "\n".join(lines)


def favorites_post(config: dict[str, Any], force: bool = False, test: bool = False) -> bool:
    """Pubblica il post "La tua rosticceria" se manca o se il testo è cambiato (force=True: sempre).
    Il post precedente viene tolto dalla Pagina. test=True: crea solo immagine e testo, apre
    l'immagine e stampa il testo, senza Facebook. True se il post è sulla Pagina (o in prova creato)."""
    FAVORITES.mkdir(parents=True, exist_ok=True)
    text = favorites_text(config)
    if not text:
        print("Post \"La tua rosticceria\": link corti non ancora pronti (TinyURL o PDF dei locali), riprovo al giro dopo.")
        return False
    state = read_json(FAVORITES_STATE, {})
    if test:
        image = render_favorites(config, FAVORITES / "prova.jpg")  # 1080x1350 come Meteo/News/Farmacia
        print(f"PROVA del post \"{FAVORITES_TITLE}\" (non pubblicato)\n\n{text}\n\nImmagine: {image}")
        if sys.platform == "win32":
            os.startfile(image)
        return True
    if state.get("pubblicato") and state.get("testo") == text and state.get("formato") == FAVORITES_FORMAT \
            and not force:
        return True
    image = render_favorites(config, FAVORITES / "post.jpg")  # 1080x1350 come Meteo/News/Farmacia
    try:
        post = publish_summary_facebook(image, text)
    except Exception as exc:
        print(f"Post \"{FAVORITES_TITLE}\" NON pubblicato: {exc}")
        today = date.today().isoformat()  # tentativi falliti di oggi: dopo 2 non si riprova fino a domani
        tries = int(state.get("tentativi", 0)) + 1 if state.get("tentativi_data") == today else 1
        save_json(FAVORITES_STATE, {**state, "tentativi": tries, "tentativi_data": today, "errore": str(exc)[:300]})
        return False
    print(f"Post \"{FAVORITES_TITLE}\" pubblicato: https://www.facebook.com/{post}")
    old = [p for p in state.get("precedenti", []) + [state.get("pubblicato", "")] if p and p != post]
    left = delete_facebook_posts(list(dict.fromkeys(old))) if old else []
    save_json(FAVORITES_STATE, {"pubblicato": post, "testo": text, "formato": FAVORITES_FORMAT, "precedenti": left,
                                "ora": datetime.now().isoformat(timespec="seconds")})
    return True


def favorites_wanted(config: dict[str, Any]) -> tuple[str, bool]:
    """(id del post "La tua rosticceria" sulla Pagina, True se va ripubblicato perché il testo è
    cambiato o il post manca). ("", False) se i link non sono pronti: allora non si tocca niente."""
    try:
        text = favorites_text(config)
    except Exception as exc:
        print(f"Post \"{FAVORITES_TITLE}\": link non preparati: {exc}")
        return read_json(FAVORITES_STATE, {}).get("pubblicato", ""), False
    state = read_json(FAVORITES_STATE, {})
    if not text:
        return state.get("pubblicato", ""), False
    if state.get("tentativi_data") == date.today().isoformat() and int(state.get("tentativi", 0)) >= 2:
        return state.get("pubblicato", ""), False  # Facebook lo rifiuta: non si ripubblica tutto a ogni giro
    return state.get("pubblicato", ""), (not state.get("pubblicato") or state.get("testo") != text
                                         or state.get("formato") != FAVORITES_FORMAT)


PAGE_STATS = DATA / "statistiche.json"  # ultimi numeri della Pagina, letti anche dal Monitor
# metriche delle statistiche della Pagina, in ordine di preferenza (Meta cambia nomi nel tempo:
# si usa la prima che risponde). "views" = visualizzazioni dei contenuti della Pagina.
VIEW_METRICS = ("page_media_view", "page_views_total", "page_impressions", "page_impressions_unique")


# CLIC DI OGGI (18/11/2026, richiesta di Nino): "Visualizzazioni: N oggi" del Monitor = clic fatti OGGI
# sui post della Pagina (aprire la foto, avviare il video, toccare un link verso PDF/video): metrica
# post_clicks di ogni post pubblicato negli ultimi 30 giorni (un'unica chiamata a published_posts con
# insights.metric(post_clicks); se Facebook non accetta la forma unica, una chiamata per post).
# post_clicks è il totale del post da quando esiste: i clic di OGGI = valore attuale - valore a inizio
# giornata. Inizio giornata = ultimo valore letto ieri (o 0 se il post è di oggi; per un post vecchio
# mai letto prima, il primo valore letto oggi). Siccome Menu cancella e ripubblica spesso i post, i
# valori letti restano salvati anche dopo che il post è stato cancellato, così i suoi clic non si
# perdono. Dati in dati\statistiche.json > "clic" {"data", "inizio": {post: n}, "ultimo": {post: n}}
# e "clic_oggi". Le visualizzazioni dei 28 giorni non si mostrano più (poco significative).
def post_clicks_now(page: str, token: str, version: str) -> dict[str, tuple[int, str]]:
    """{id del post: (clic totali, created_time)} dei post della Pagina degli ultimi 30 giorni."""
    since = int((datetime.now() - timedelta(days=30)).timestamp())

    def value_of(insights: dict[str, Any]) -> int | None:
        for item in (insights or {}).get("data") or []:
            series = item.get("values") or []
            value = series[-1].get("value") if series else None
            if isinstance(value, dict):
                value = sum(v for v in value.values() if isinstance(v, (int, float)))
            if isinstance(value, (int, float)):
                return int(value)
        return None
    found: dict[str, tuple[int, str]] = {}
    try:
        answer = facebook_call(f"{page}/published_posts", {"fields": "id,created_time,insights.metric(post_clicks)",
                                                           "since": str(since), "limit": "100", "access_token": token},
                               version=version)
        for item in answer.get("data") or []:
            value = value_of(item.get("insights"))
            if value is not None:
                found[item["id"]] = (value, item.get("created_time", ""))
        if found or not answer.get("data"):
            return found
    except RuntimeError:
        answer = facebook_call(f"{page}/published_posts", {"fields": "id,created_time", "since": str(since),
                                                           "limit": "100", "access_token": token}, version=version)
    for item in answer.get("data") or []:  # una chiamata per post
        try:
            value = value_of(facebook_call(f"{item['id']}/insights", {"metric": "post_clicks", "access_token": token},
                                           version=version))
        except RuntimeError:
            continue
        if value is not None:
            found[item["id"]] = (value, item.get("created_time", ""))
    return found


def clicks_today(found: dict[str, tuple[int, str]], store: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Clic di oggi da post_clicks_now e dal registro "clic" di statistiche.json (vedi sopra)."""
    today = date.today().isoformat()
    last = dict(store.get("ultimo", {}))
    start = dict(store.get("inizio", {})) if store.get("data") == today else dict(last)  # nuovo giorno: base = ieri
    for post, (value, created) in found.items():
        if post not in start:
            try:
                made = datetime.fromisoformat(created.replace("+0000", "+00:00")).astimezone().date().isoformat()
            except ValueError:
                made = ""
            start[post] = 0 if made == today else value
        last[post] = value
    total = sum(max(0, last[post] - start.get(post, 0)) for post in last if post in start)
    keep = {post for post in last if post in found or last[post] > start.get(post, 0)}
    return total, {"data": today, "inizio": {p: start[p] for p in keep if p in start},
                   "ultimo": {p: last[p] for p in keep}}


def page_stats(show: bool = True) -> dict[str, Any]:
    """Numeri della Pagina Facebook letti con il collegamento ufficiale (dati/facebook.json):
    follower (followers_count, e "mi piace" = fan_count) e visualizzazioni di oggi e degli ultimi
    28 giorni dalle statistiche della Pagina (servono i permessi pages_read_engagement e, per le
    visualizzazioni, read_insights). Salva tutto in dati/statistiche.json (lo mostra il Monitor)."""
    link = read_json(FACEBOOK_CONFIG, {})
    stats: dict[str, Any] = {"ora": datetime.now().isoformat(timespec="seconds")}
    if not link.get("token") or not link.get("pagina_id"):
        stats["errore"] = "collegamento Facebook non ancora fatto (Collega-Facebook.bat)"
    else:
        token, version, page = link["token"], link.get("versione", ""), link["pagina_id"]
        try:
            info = facebook_call(page, {"fields": "name,followers_count,fan_count", "access_token": token}, version=version)
            stats.update({"pagina": info.get("name", ""), "follower": info.get("followers_count"),
                          "mi_piace": info.get("fan_count")})
        except RuntimeError as exc:
            stats["errore"] = str(exc)
        problems = []
        for metric in VIEW_METRICS:
            values: dict[str, Any] = {}
            for period in ("day", "days_28"):
                # formato vecchio (serie di valori) e formato nuovo (metric_type=total_value)
                for extra in ({}, {"metric_type": "total_value"}):
                    try:
                        answer = facebook_call(f"{page}/insights", {"metric": metric, "period": period, **extra,
                                                                    "access_token": token}, version=version)
                    except RuntimeError as exc:
                        problems.append(f"{metric}/{period}: {str(exc)[:110]}")
                        continue
                    item = (answer.get("data") or [{}])[0]
                    series = item.get("values") or []
                    value = item.get("total_value", {}).get("value") if item.get("total_value") else (
                        series[-1].get("value") if series else None)
                    if isinstance(value, dict):  # valori divisi per tipo: si sommano
                        value = sum(v for v in value.values() if isinstance(v, (int, float)))
                    if value is not None:
                        values[period] = value
                        break
                    problems.append(f"{metric}/{period}: risposta vuota")
            if values:
                stats.update({"metrica": metric, "visualizzazioni_oggi": values.get("day"),
                              "visualizzazioni_28_giorni": values.get("days_28")})
                break
        if "metrica" not in stats and problems:
            stats["errore_visualizzazioni"] = "visualizzazioni non disponibili (forse manca il permesso read_insights)"
            stats["dettagli_visualizzazioni"] = problems
        try:  # 18/11/2026: clic di oggi su foto, video e link dei post (vedi CLIC DI OGGI)
            total, store = clicks_today(post_clicks_now(page, token, version), read_json(PAGE_STATS, {}).get("clic", {}))
            stats.update({"clic_oggi": total, "clic": store})
        except Exception as exc:
            stats["errore_clic"] = f"clic non letti: {str(exc)[:150]}"
            if read_json(PAGE_STATS, {}).get("clic"):
                stats["clic"] = read_json(PAGE_STATS, {})["clic"]
    old = read_json(PAGE_STATS, {})
    if stats.get("follower") is not None:  # storico giornaliero dei follower (ultimo valore di ogni giorno)
        history = old.get("storico", {})
        history[date.today().isoformat()] = stats["follower"]
        stats["storico"] = dict(sorted(history.items())[-90:])
    elif old.get("storico"):
        stats["storico"] = old["storico"]
    save_json(PAGE_STATS, stats)
    if show:
        print(f"\nPagina {stats.get('pagina', 'Menu rosticcerie')} - {datetime.now():%d/%m/%Y %H:%M}")
        print(f"  Follower:                 {stats.get('follower', '?')}")
        print(f"  Mi piace:                 {stats.get('mi_piace', '?')}")
        if "metrica" in stats:
            print(f"  Visualizzazioni oggi:     {stats.get('visualizzazioni_oggi', '?')}")
            print(f"  Visualizzazioni 28 giorni: {stats.get('visualizzazioni_28_giorni', '?')}  ({stats['metrica']})")
        if stats.get("clic_oggi") is not None:
            print(f"  Clic di oggi sui post:    {stats['clic_oggi']}  (foto, video, link a PDF e video)")
        for key in ("errore", "errore_visualizzazioni", "errore_clic"):
            if stats.get(key):
                print(f"  {stats[key]}")
        for line in dict.fromkeys(stats.get("dettagli_visualizzazioni", [])):  # senza righe doppie
            print(f"     - {line}")
        days = list(stats.get("storico", {}).items())
        if len(days) > 1:
            print("  Follower negli ultimi giorni: " + "  ".join(f"{day[8:10]}/{day[5:7]} {value}" for day, value in days[-7:]))
    return stats


def facebook_connect() -> None:
    """Procedura guidata (Collega-Facebook.bat): dal codice provvisorio preso su Meta for Developers
    ricava il codice di accesso della Pagina, che non scade, e lo salva in dati/facebook.json."""
    print("\nCOLLEGAMENTO UFFICIALE CON FACEBOOK (vedi Facebook\\Collegamento-Facebook.txt)")
    print("Per incollare in questa finestra: tasto destro del mouse oppure Ctrl+V, poi INVIO.\n")

    def ask(question: str, valid, hint: str, default: str = "") -> str:
        """Chiede un dato finché non ha il formato giusto (spazi e virgolette tolti)."""
        while True:
            value = re.sub(r"[\s\"']", "", input(question)) or default
            if valid(value):
                return value
            print(f"   Non sembra giusto: {hint}. Riprova.\n")

    # UN SOLO DATO: il codice che comincia con EAA. Va bene quello "che non scadrà mai" del Debugger
    # dei token (pulsante "Estendi token d'accesso"): non servono ID app né chiave segreta. Se invece
    # è un codice provvisorio (dura un'ora), dopo vengono chiesti anche ID app e chiave segreta.
    app_id = FACEBOOK_APP_ID
    long = ask("Codice di accesso (comincia con EAA; meglio quello del Debugger dei token dopo "
               "\"Estendi token d'accesso\"): ", lambda v: v.startswith("EAA") and len(v) > 100,
               "il codice comincia con EAA ed è molto lungo (copialo tutto)")
    try:
        probe = facebook_call("me/accounts", {"access_token": long, "fields": "id,access_token"}).get("data", [])
        permanent = bool(probe) and facebook_call("debug_token", {"input_token": probe[0]["access_token"],
                                                                  "access_token": probe[0]["access_token"]}
                                                  ).get("data", {}).get("expires_at", 1) == 0
    except RuntimeError as exc:
        print(f"   {exc}")
        permanent = False
    while not permanent:
        print("\nQuesto codice è provvisorio: servono anche ID app e chiave segreta per renderlo definitivo.")
        app_id = ask(f"ID app [{FACEBOOK_APP_ID}] (INVIO per confermare): ", lambda v: v.isdigit(),
                     "l'ID dell'app è fatto solo di cifre", FACEBOOK_APP_ID)
        app_secret = ask("Chiave segreta dell'app (Impostazioni app > Di base > Mostra): ",
                         lambda v: bool(re.fullmatch(r"[0-9a-f]{32}", v)),
                         "la chiave segreta è di 32 caratteri, solo cifre e lettere da a ad f "
                         "(premi \"Mostra\" e copia quella, non i pallini)")
        try:
            long = facebook_call("oauth/access_token", {"grant_type": "fb_exchange_token", "client_id": app_id,
                                                        "client_secret": app_secret, "fb_exchange_token": long})["access_token"]
            permanent = True
        except RuntimeError as exc:
            text = str(exc).lower()
            if "expired" in text or "190" in text:
                long = ask("   Il codice è scaduto: incollane uno nuovo (EAA...): ",
                           lambda v: v.startswith("EAA") and len(v) > 100, "il codice comincia con EAA")
            else:
                print(f"   {exc}\n   Reinserisci i dati.\n")
    pages = facebook_call("me/accounts", {"access_token": long, "fields": "id,name,username,access_token,tasks"}).get("data", [])
    if not pages:
        raise SystemExit("Nessuna Pagina trovata: nello Strumento di esplorazione scegli la Pagina "
                         "\"Menu rosticcerie\" e i permessi pages_show_list, pages_manage_posts, pages_read_engagement, "
                         "pages_manage_engagement, read_insights, business_management, instagram_basic, instagram_content_publish.")
    wanted = [page for page in pages if FACEBOOK_PAGE.lower() in (str(page.get("username", "")).lower(), page.get("id"))
              or page.get("name", "").lower() == "menu rosticcerie"]
    if not wanted:
        # 13/12/2026: MAI ripiegare su un'altra Pagina (prima prendeva la prima della lista e i post
        # sarebbero finiti per esempio su "Putignano Utile"). Il collegamento esistente resta com'era.
        raise SystemExit("\nATTENZIONE: il codice NON da' accesso alla Pagina \"Menu rosticcerie\".\n"
                         "Pagine autorizzate: " + ", ".join(p.get("name", "?") for p in pages) + "\n"
                         "Nulla e' stato salvato. Rigenera il codice e, nella finestra di Facebook, premi "
                         "\"Modifica impostazioni\" / \"Modifica accesso\" e SPUNTA la Pagina \"Menu rosticcerie\".\n"
                         "Se la Pagina non compare nell'elenco, aggiungi il permesso business_management "
                         "(la Pagina sta in un portfolio aziendale).")
    page = wanted[0]
    DATA.mkdir(exist_ok=True)
    save_json(FACEBOOK_CONFIG, {"pagina_id": page["id"], "pagina_nome": page.get("name", ""),
                                "token": page["access_token"], "app_id": app_id,
                                "salvato_il": datetime.now().isoformat(timespec="seconds")})
    print(f"\nCollegata la Pagina \"{page.get('name')}\" (id {page['id']}). Codice salvato in {FACEBOOK_CONFIG}")
    facebook_check()
    instagram_check()  # 08/11/2026: l'account Instagram collegato alla Pagina viene trovato e salvato da solo


def facebook_check() -> None:
    """Prova il collegamento senza pubblicare nulla: legge nome e indirizzo della Pagina."""
    link = read_json(FACEBOOK_CONFIG, {})
    if not link.get("token"):
        print("Collegamento Facebook non ancora fatto: doppio clic su Collega-Facebook.bat")
        return
    try:
        page = facebook_call(link["pagina_id"], {"fields": "name,link,username", "access_token": link["token"]},
                             version=link.get("versione", ""))
        print(f"Collegamento OK: Pagina \"{page.get('name')}\" ({page.get('link', '')})")
    except Exception as exc:
        print(f"Collegamento NON funzionante: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Raccoglie e pubblica menu da fonti configurabili.")
    parser.add_argument("--aggiungi", action="store_true", help="Aggiunge una rosticceria con procedura guidata.")
    parser.add_argument("--solo-html", action="store_true", help="Non prova fonti online; usa i file disponibili.")
    parser.add_argument("--visibile", action="store_true", help="Mostra il browser durante le acquisizioni online.")
    parser.add_argument("--pubblica", action="store_true", help="Dopo l'aggiornamento invia la pagina a GitHub Pages.")
    parser.add_argument("--salta-aggiornati", action="store_true",
                        help="Non ricontrolla online le rosticcerie che hanno già il menu di oggi "
                             "(pulsante \"Controlla\" della finestra di controllo; il giro automatico fa lo stesso).")
    parser.add_argument("--solo", metavar="ID",
                        help="Segnala una rosticceria (id di locali.json) come probabilmente sbagliata e la "
                             "ricontrolla a fondo: il menu di oggi va in dati/scartati e quella foto non verrà più "
                             "usata; le altre restano come all'ultimo giro (clic su una rosticceria nel Monitor).")
    parser.add_argument("--login", action="store_true", help="Apre Facebook e Instagram per salvare la sessione.")
    parser.add_argument("--prova-beep", action="store_true", help="Fa sentire i tre beep e termina.")
    parser.add_argument("--prova-notifica", action="store_true",
                        help="Manda una notifica di prova al cellulare (app Bark, tre beep) e termina.")
    parser.add_argument("--panorama", "--panoramica", dest="panorama", action="store_true",
                        help="Crea un PDF con la scheda di ogni locale sul sito e la sua fonte come appare adesso "
                             "(pulsante \"Panorama\" del Monitor) e lo apre.")
    parser.add_argument("--ocr", metavar="IMMAGINE", help="Mostra il testo letto in una foto e l'eventuale chiusura.")
    parser.add_argument("--leggi-ia", metavar="IMMAGINE",
                        help="Legge il menu della foto con l'intelligenza artificiale sul PC (Ollama), lo corregge e lo mostra.")
    parser.add_argument("--rileggi", dest="leggi_ia_rileggi", action="store_true",
                        help="Con --leggi-ia: rilegge la foto anche se il testo è già in memoria.")
    parser.add_argument("--pianifica", action="store_true",
                        help="Crea o aggiorna l'attività \"Menu\" di Windows con gli orari di locali.json "
                             "(impostazioni > automatico: dalle, alle, ogni_minuti).")
    parser.add_argument("--riassunto", action="store_true",
                        help="Ricontrolla subito TUTTE le rosticcerie e pubblica il sito, poi crea il riassunto di oggi "
                             "(immagine e testo in dati/riassunti) e, se collegato, lo pubblica su Facebook "
                             "(se oggi è già stato pubblicato non lo ripubblica).")
    parser.add_argument("--riassunto-prova", action="store_true",
                        help="Crea il riassunto di oggi e apre l'immagine, SENZA pubblicare su Facebook.")
    parser.add_argument("--pubblica-fb", "--pubblica-video", dest="pubblica_fb", action="store_true",
                        help="Pubblica SUBITO sulla Pagina Facebook l'immagine riassuntiva di questo momento con il testo "
                             "del riassunto (pulsante \"Pubblica FB\" del Monitor), anche se oggi è già stato pubblicato.")
    parser.add_argument("--completo", action="store_true",
                        help="Rifà subito PDF di ogni locale, PDF completo (menu.pdf) e video (video.mp4) e li "
                             "pubblica sul sito dei PDF (lo fa da solo ogni 30 minuti se qualcosa cambia).")
    parser.add_argument("--solo-pdf", action="store_true",
                        help="Rifà e pubblica SOLO i PDF (di ogni locale e menu.pdf), senza video e senza post "
                             "di Facebook (Rifai-solo-PDF.bat).")
    parser.add_argument("--post-link", action="store_true",
                        help="DISATTIVATO (22/10/2026): i vecchi post \"I menu in pdf\"/\"I menu in video\" non si usano più.")
    parser.add_argument("--forza", action="store_true",
                        help="Con --post-link: ripubblica i due post anche se ci sono già (i vecchi vengono tolti).")
    parser.add_argument("--post-rosticcerie", action="store_true",
                        help="Pubblica SUBITO sulla Pagina il post \"La tua rosticceria\" con il link diretto al menu di "
                             "ogni locale (quinto post) e rimette in ordine i primi post (Pubblica-rosticcerie.bat).")
    parser.add_argument("--post-rosticcerie-prova", action="store_true",
                        help="Crea immagine e testo del post \"La tua rosticceria\" SENZA pubblicarlo (Prova-rosticcerie.bat).")
    parser.add_argument("--pulisci-facebook", action="store_true",
                        help="Elenca TUTTI i post della Pagina tranne quello con l'immagine del giorno e i link e, dopo la conferma, "
                             "li cancella con le loro foto; restano i cambi di copertina e profilo (Pulisci-Facebook.bat).")
    parser.add_argument("--statistiche", action="store_true",
                        help="Mostra follower e visualizzazioni della Pagina Facebook (Statistiche.bat); "
                             "li salva in dati/statistiche.json, che il Monitor mostra.")
    parser.add_argument("--facebook-collega", action="store_true",
                        help="Collegamento ufficiale con la Pagina Facebook (Collega-Facebook.bat).")
    parser.add_argument("--facebook-prova", action="store_true",
                        help="Controlla che il collegamento con Facebook funzioni, senza pubblicare nulla.")
    parser.add_argument("--meteo", action="store_true",
                        help="Pubblica SUBITO il post del meteo di oggi (sostituisce quello già sulla Pagina).")
    parser.add_argument("--meteo-prova", action="store_true",
                        help="Crea immagine e testo del post del meteo e li apre, senza pubblicare.")
    parser.add_argument("--notizie", action="store_true",
                        help="Aggiorna e pubblica SUBITO le News come secondo post della Pagina.")
    parser.add_argument("--notizie-prova", action="store_true",
                        help="Crea e apre l'immagine delle cinque News, senza pubblicare.")
    parser.add_argument("--notizie-auto", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--farmacia", action="store_true",
                        help="Pubblica SUBITO la farmacia di turno del prossimo fine settimana.")
    parser.add_argument("--farmacia-prova", action="store_true",
                        help="Crea immagine e testo della farmacia di turno e li apre, senza pubblicare.")
    parser.add_argument("--frequenza", action="store_true",
                        help="Pubblica SUBITO la tabella \"Chi pubblica il menu\" (nome, chiusura, %% pubblicazione, "
                             "orario medio) come secondo post della Pagina e rimette in ordine i primi post.")
    parser.add_argument("--frequenza-prova", action="store_true",
                        help="Crea e apre l'immagine della tabella \"Chi pubblica il menu\", senza pubblicare.")
    parser.add_argument("--reel-prova", action="store_true",
                        help="Crea il Reel di oggi (video verticale) e lo apre, senza pubblicare.")
    parser.add_argument("--reel", action="store_true",
                        help="Pubblica SUBITO il Reel di oggi sulla Pagina (toglie quello precedente).")
    parser.add_argument("--instagram-prova", action="store_true",
                        help="Controlla che Instagram sia collegato (account e permessi), senza pubblicare nulla.")
    parser.add_argument("--storia-prova", action="store_true",
                        help="Crea il video della Storia di oggi (max 58 secondi) e lo apre, senza pubblicare.")
    parser.add_argument("--storia", action="store_true",
                        help="Pubblica SUBITO la Storia di oggi sulla Pagina (di norma esce da sola alle 11:00).")
    parser.add_argument("--automatico", action="store_true",
                        help="Per l'attività pianificata: solo nella fascia oraria, senza finestre, con log e pubblicazione.")
    args = parser.parse_args()
    if args.prova_beep:
        beep_three_times()
        return
    if args.prova_notifica:
        if not read_json(PHONE_CONFIG, {}).get("bark"):
            print(f"Manca {PHONE_CONFIG}: vedi LEGGIMI.txt > Notifica sul cellulare.")
        notify_phone("Prova: le notifiche del Menu funzionano")
        return
    if args.leggi_ia:
        foto = Path(args.leggi_ia)
        settings = ai_settings()
        if not ai_available(settings):
            print(f"Ollama non risponde su {settings['indirizzo']} o manca il modello {settings['modello']}.")
            print("Installa Ollama da https://ollama.com e lancia Installa-lettore-IA.bat")
            return
        print(f"Leggo {foto} con {settings['modello']} (la prima volta può volerci qualche minuto)...")
        locale = next((k for k in ("fantasia", "santantonio", "michela") if k in str(foto).lower()), "")
        text = ai_lines(foto, force=args.leggi_ia_rileggi, locale=locale)
        print("----- testo letto -----")
        print(text or "(nessun menu letto)")
        if text:
            print("\nCorreggo le parole lette male...")
            fixed = ai_correct(text, force=True)
            print("----- testo corretto -----")
            print(fixed)
            print("----- righe cambiate -----")
            changes = [(a, b) for a, b in zip(text.splitlines(), fixed.splitlines()) if a != b]
            for a, b in changes:
                print(f"  {a}  ->  {b}")
            if not changes:
                print("  nessuna")
            if locale:
                note: list[str] = []
                print(f"----- testo pubblicato, con i piatti soliti di {locale} (ricettario.json) -----")
                print(leggi_a_mano(text, locale))
                con_ricettario(text, locale, note)
                print("----- che cosa ha riconosciuto -----")
                print("\n".join("  " + n for n in note) or "  niente da cambiare")
        return
    if args.ocr:
        text = ocr_image(Path(args.ocr))
        print(f"Testo letto: {text or '(nessuno)'}")
        closed = closure_period(text)
        print(f"Chiusura: dal {closed[0]:%d/%m} al {closed[1]:%d/%m}" if closed else "Chiusura: nessuna")
        return
    make_folders()
    config = read_json(CONFIG, {"impostazioni": {}, "locali": []})
    if args.facebook_collega:
        facebook_connect()
        return
    if args.facebook_prova:
        facebook_check()
        return
    if args.statistiche:
        page_stats()
        return
    if args.instagram_prova:
        instagram_check()
        return
    if args.completo:  # PDF e video subito, anche se nulla è cambiato
        take_lock()  # se gira il controllo automatico aspetta che finisca (stesso invio a GitHub)
        try:
            publish_complete(config, force=True, with_video=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.solo_pdf:  # solo i PDF: niente video, niente Facebook
        take_lock()
        try:
            publish_complete(config, force=True, only_pdf=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.post_link:  # disattivato dal 22/10/2026: sulla Pagina c'è un solo post (vedi daily_summary)
        print("I post \"I menu in pdf\" e \"I menu in video\" non si usano più: sulla Pagina c'è un solo post,\n"
              "l'immagine del giorno con i link (si aggiorna da sola; subito: \"Pubblica FB\" nel Monitor).")
        return
    if args.post_rosticcerie_prova:
        favorites_post(config, test=True)
        return
    if args.post_rosticcerie:  # "La tua rosticceria": post con il link diretto di ogni locale (quinto)
        start_manual_log("post La tua rosticceria")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            if favorites_post(config, force=True):
                enforce_top_three(config, force=False)
        except Exception as exc:
            print(f"Ordine dei post non sistemato: {exc!r} (si sistema al prossimo giro automatico)")
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.pulisci_facebook:  # una tantum: toglie dalla Pagina i vecchi post con foto e video dei menu
        clean_facebook_posts()
        return
    if args.notizie_prova:
        image, _items, _errors = make_news()
        if sys.platform == "win32":
            os.startfile(image)
        return
    if args.notizie_auto:  # attività Windows separata: 00:15, 01:15, ... 23:15
        try:
            ensure_schedule(config.get("impostazioni", {}))
        except Exception:
            pass
        start_auto_log()
        if not take_lock():
            print("Un'altra esecuzione è in corso: le notizie verranno aggiornate al giro successivo.")
            return
        try:  # 07/11/2026: alle 00:15 (primo giro del giorno) sparisce il Reel di ieri
            reel_cleanup()
        except Exception as exc:
            print(f"Reel di ieri non tolto (si riprova al giro dopo): {exc!r}")
        try:
            news_hourly(config)
        except BaseException as exc:
            import traceback
            print(f"ERRORE NOTIZIE: {exc!r}\n{traceback.format_exc()}")
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.notizie:
        start_manual_log("post delle notizie")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            news_hourly(config, force=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.meteo_prova:  # solo per vedere il post del meteo: non pubblica, non tocca lo stato
        image, text = make_weather(config)
        print(f"\n{text}")
        if sys.platform == "win32":
            os.startfile(image)
        return
    if args.farmacia_prova:  # crea soltanto la schermata: nessuna modifica allo stato/Facebook
        image, text = make_pharmacy(config)
        print(f"\n{text}")
        if sys.platform == "win32":
            os.startfile(image)
        return
    if args.farmacia:  # pubblicazione immediata, anche se oggi è già stata fatta
        start_manual_log("farmacia di turno")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            enforce_top_three(config, force=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.meteo:  # Pubblica-meteo.bat: post del meteo subito (anche se oggi è già stato fatto)
        start_manual_log("post del meteo")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            enforce_top_three(config, force=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.frequenza_prova:  # solo per vedere la tabella: non pubblica, non tocca lo stato del post
        image, data = make_frequency(config)
        for row in data["righe"]:
            print(f"{row['nome']:<28} {row['chiusura']:<12} {frequency_percent(row):>5} {row['ora'] or '-':>6}"
                  f"   ({row['pubblicati']} giorni su {row['aperti']})")
        if sys.platform == "win32":
            os.startfile(image)
        return
    if args.frequenza:  # Pubblica-frequenza.bat: tabella subito, poi ordine dei primi post
        start_manual_log("tabella Chi pubblica il menu")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            enforce_top_three(config, force=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.reel_prova:  # solo per vedere il Reel: non pubblica, non tocca lo stato
        made = make_reel(config)
        if made:
            print(f"\n{made[1]}")
            if sys.platform == "win32":
                os.startfile(made[0])
        return
    if args.reel:  # Pubblica-reel.bat: Reel subito (anche se oggi è già stato fatto)
        start_manual_log("Reel del giorno")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            reel_post(config, force=True)
            menus_on_top(config)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.storia_prova:  # solo per vedere il video della Storia: non pubblica, non tocca lo stato
        made = make_page_story(config)
        if made and sys.platform == "win32":
            os.startfile(made[0])
        return
    if args.storia:  # Pubblica-storia.bat: Storia subito (anche se oggi è già uscita)
        start_manual_log("Storia del giorno")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            page_story_post(config, force=True)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.riassunto_prova:  # solo per vedere il post: non tocca lo stato, il post delle 11:30 parte lo stesso
        made = make_summary(config)
        if made and sys.platform == "win32":
            os.startfile(made[0])
        return
    if args.pubblica_fb:  # richiesta manuale (Monitor > Pubblica FB): riassunto di questo momento, subito
        start_manual_log("pubblicazione manuale su Facebook")
        if not take_lock():
            print("Un controllo è in corso o bloccato: riprova tra qualche minuto.")
            return
        try:
            daily_summary(config, force=True)
            enforce_top_three(config)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.riassunto:
        # come alle 11:30: prima un controllo COMPLETO (tutte le rosticcerie, anche quelle già
        # aggiornate) con pubblicazione del sito, poi immagine e post: niente post con dati vecchi
        start_manual_log("riassunto per Facebook")
        if not take_lock():
            print("Un altro controllo è bloccato da oltre 20 minuti: riprova più tardi.")
            return
        args.pubblica, args.salta_aggiornati, args.solo_html, args.solo = True, False, False, None
        try:
            run(args, config)
            fresh = read_json(CONFIG, config)
            daily_summary(fresh)
            enforce_top_three(fresh)
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.panorama:
        if not take_lock():
            print("Un controllo è in corso da oltre 20 minuti: riprova più tardi.")
            return
        browser = BrowserCollector(visible=False)
        try:
            print("Panorama: fotografo il sito e le fonti di ogni locale (qualche minuto)...")
            target = make_overview(config, browser)
            print(f"Creato: {target}")
            if sys.platform == "win32":
                os.startfile(target)  # apre il PDF
        finally:
            browser.stop()
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.pianifica:
        create_schedule(config.get("impostazioni", {}))
        return
    if args.automatico:
        try:  # orari cambiati in locali.json: l'attività di Windows viene aggiornata da sola
            ensure_schedule(config.get("impostazioni", {}))
        except Exception:
            pass
        if not in_time_window(config.get("impostazioni", {})):
            return  # fuori fascia: nessun accesso, nessun log
        start_auto_log()
        if not take_lock():
            print("Esecuzione precedente bloccata da oltre 20 minuti: salto questo giro.")
            return
        args.pubblica, args.solo_html, args.visibile, args.aggiungi, args.login = True, False, False, False, False
        # riassunto del giorno (dalle 11:30): prima si ricontrollano TUTTE le rosticcerie, anche quelle
        # già aggiornate, così nel post ci sono i menu più recenti; poi immagine, testo e Facebook
        # all'ora del riassunto si ricontrollano TUTTE le rosticcerie; prima di quell'ora il post parte
        # appena il giro appena fatto trova il menu di tutte (dati già freschi, nessun ricontrollo)
        summary = summary_due(config.get("impostazioni", {}))
        args.tutti = summary
        try:
            run(args, config)
            fresh = read_json(CONFIG, config)
            try:  # PDF di ogni locale, PDF completo e video sul sito (solo se qualcosa è cambiato)
                publish_complete(fresh)
            except Exception as exc:
                import traceback
                print(f"Menu completo non pubblicato: {exc!r}\n{traceback.format_exc()}")
            # il post della Pagina si rifà da solo quando cambiano PDF e video (publish_complete);
            # qui solo se l'ultima pubblicazione su Facebook non è riuscita (al massimo 3 volte)
            TIMER["fase"] = time.time()
            try:  # follower e visualizzazioni per il Monitor
                page_stats(show=False)
            except Exception as exc:
                print(f"Statistiche della Pagina non lette: {exc}")
            tick("statistiche della Pagina Facebook")
            last = read_json(SUMMARY_STATE, {})
            if last.get("da_ripubblicare") and int(last.get("tentativi", 0)) < 3:
                daily_summary(fresh, force=True, refresh_pdf=False)
            try:  # Reel di ieri via; Reel di oggi: subito se completo, se no alle 11:00 (poi sostituito dal completo)
                reel_cleanup()
                reel_post(fresh)
            except Exception as exc:
                print(f"Reel non pubblicato: {exc!r}")
            try:  # 08/11/2026: Storia della Pagina una volta al giorno, alle 11:00
                page_story_post(fresh)
            except Exception as exc:
                print(f"Storia non pubblicata: {exc!r}")
            try:  # Facebook mostra sempre: 1° Menu, 2° News, 3° Meteo, 4° Farmacia
                enforce_top_three(fresh)
            except Exception as exc:
                print(f"Ordine Menu/News/Meteo/Farmacia non ripristinato: {exc!r}")
            tick("TOTALE del giro", total=True)
        except BaseException as exc:  # nel log, non in una finestra che nessuno vede
            import traceback
            print(f"ERRORE: {exc!r}\n{traceback.format_exc()}")
        finally:
            AUTO_LOCK.unlink(missing_ok=True)
        return
    if args.login or args.aggiungi:
        run(args, config)
        return
    only = next((shop.get("nome", args.solo) for shop in config.get("locali", []) if shop.get("id") == args.solo), args.solo)
    start_manual_log(f"ricontrollo di {only}" if args.solo else "pubblicazione" if args.solo_html
                     else "controllo" if args.salta_aggiornati else "ricontrollo")
    if not take_lock():
        print("Un altro controllo è bloccato da oltre 20 minuti: riprova più tardi.")
        return
    try:
        run(args, config)
    finally:
        AUTO_LOCK.unlink(missing_ok=True)


class ResultsOnly:
    """Per la finestra DOS: lascia passare solo le righe dei risultati (es. "Fantasia: 2026-10-05
    (cartella)") e l'esito della pubblicazione. I dettagli (righe rientrate: testo letto, avvisi...)
    e "Creato: ..." finiscono solo nel registro dati/automatico.log."""

    def __init__(self, stream: Any) -> None:
        self.stream, self.pending = stream, ""

    def write(self, text: str) -> int:
        self.pending += text
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line.strip() and not line[:1].isspace() and not line.startswith("Creato:"):
                self.stream.write(line + "\n")
        return len(text)

    def flush(self) -> None:
        if self.pending and not self.pending[:1].isspace():  # es. domanda di input() senza a capo
            self.stream.write(self.pending)
            self.pending = ""
        self.stream.flush()


class Tee:
    """Scrive contemporaneamente a video e nel registro."""

    def __init__(self, *streams: Any) -> None:
        self.streams = [stream for stream in streams if stream is not None]

    def write(self, text: str) -> int:
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


def start_manual_log(kind: str = "ricontrollo") -> None:
    """Anche i giri lanciati a mano (Avvia.bat) finiscono in dati/automatico.log."""
    DATA.mkdir(exist_ok=True)
    stream = AUTO_LOG.open("a", encoding="utf-8", buffering=1)
    sys.stdout = Tee(ResultsOnly(sys.__stdout__) if sys.__stdout__ else None, stream)
    sys.stderr = Tee(sys.__stderr__, stream)  # gli errori si vedono sempre per intero
    print(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} === (manuale, {kind})")
    if kind.startswith("ricontrollo di "):
        print(f"RICONTROLLO di {kind[15:]}: solo questa rosticceria, le altre restano come all'ultimo giro")
    elif kind == "controllo":
        print("CONTROLLO: ricontrolla solo le rosticcerie non ancora aggiornate oggi")
    elif kind in ("ricontrollo", "riassunto per Facebook"):
        print("RICONTROLLO: ricontrolla tutte le rosticcerie, anche quelle già aggiornate")


def run(args: argparse.Namespace, config: dict[str, Any]) -> None:
    if args.aggiungi:
        add_shop(config)
        config = read_json(CONFIG, config)
    shops = config.get("locali", [])
    settings = config.get("impostazioni", {})
    ids = [shop.get("id") for shop in shops]
    if not shops or any(not value for value in ids) or len(ids) != len(set(ids)):
        raise SystemExit("locali.json non valido: servono locali con id univoci.")
    browser = BrowserCollector(visible=args.visibile or args.login)
    if args.login:
        browser.login()
        browser.stop()
        return
    global NOTICE_MINUTES
    NOTICE_MINUTES = int(settings.get("avvisi_ogni_minuti", NOTICE_MINUTES))
    FACEBOOK_LOGIN.clear()
    FACEBOOK_LOGIN.update(find_facebook_login(shops, settings))
    ALL_SHOPS[:] = shops
    SUSPECT.clear()
    if args.solo:
        SUSPECT.add(args.solo)  # clic sul nome nel Monitor = "questo locale ha probabilmente un menu sbagliato"
    results: list[dict[str, Any]] = []
    previous_sources = {item.get("id"): item.get("source", "") for item in read_json(STATE, {}).get("results", [])}
    # stesso ordine della finestra di controllo e del sito: prima quelle già aggiornate oggi
    # (secondo l'ultimo giro), poi le altre; in ciascun gruppo in ordine alfabetico
    previous_days = {item.get("id"): item.get("menu_date", "") for item in read_json(STATE, {}).get("results", [])}
    shops = sorted(shops, key=lambda item: (previous_days.get(item["id"]) != date.today().isoformat(),
                                            sort_key_name(item.get("nome", ""))))
    # giro lanciato dal Monitor: si segue esattamente l'ordine delle righe visibili nel Monitor
    # (scritto dal Monitor un attimo prima di lanciare il giro, quindi recente)
    try:
        wanted = read_json(MONITOR_ORDER, {})
        if wanted.get("ordine") and time.time() - MONITOR_ORDER.stat().st_mtime < 300:
            place = {key: index for index, key in enumerate(wanted["ordine"])}
            shops = sorted(shops, key=lambda item: place.get(item["id"], len(place)))
    except OSError:
        pass
    previous_records = {item.get("id"): item for item in read_json(STATE, {}).get("results", [])}
    TIMER["fase"] = TIMER["giro"] = time.time()
    try:
        for shop in shops:
            if args.solo and shop["id"] != args.solo and shop["id"] in previous_records:
                results.append(previous_records[shop["id"]])  # --solo: le altre restano come all'ultimo giro
                continue
            previous = previous_sources.get(shop["id"]) or "già acquisito oggi"
            save_json(IN_PROGRESS, {"id": shop["id"], "nome": shop.get("nome", "")})  # per il Monitor
            result = acquire(shop, browser, online=not args.solo_html,
                             skip_if_today=previous if (args.automatico and not getattr(args, "tutti", False))
                             or args.salta_aggiornati else None)
            show_old = bool(settings.get("mostra_menu_vecchi", False))
            publishable = bool(result.image and result.menu_day and (show_old or result.menu_day == date.today()))
            current = copy_current(shop, result.image, result.menu_day) if publishable else None
            if not publishable:
                remove_current(shop)
            record = {
                "id": shop["id"], "image": current.relative_to(ROOT).as_posix() if current else "",
                "menu_date": result.menu_day.isoformat() if result.menu_day else "", "source": result.source,
                "checked_at": result.checked_at, "error": result.error,
            }
            if current and closure_note(result.image):
                record["nota"] = closure_note(result.image)
            if current and current.suffix.lower() == TEXT_EXTENSION:
                record["image"] = ""
                record["sections"] = read_json(current, {}).get("sezioni", [])
            results.append(record)
            print(f"{shop['nome']}: {record['menu_date'] or 'nessun menu'} ({result.source})")
    finally:
        browser.stop()
        IN_PROGRESS.unlink(missing_ok=True)
    tick("controllo delle rosticcerie")
    old_state = read_json(STATE, {})
    prints = menu_fingerprints(results)
    names = {shop["id"]: shop["nome"] for shop in shops}
    # variazioni = menu nuovo o cambiato, oppure menu di oggi tolto dalla pagina.
    # I menu dei giorni precedenti che scadono non contano (niente beep al primo giro del mattino).
    news: list[str] = []
    if "firme" in old_state:
        old_prints = old_state["firme"]
        old_days = {item.get("id"): item.get("menu_date") for item in old_state.get("results", [])}
        news = [names[key] for key, value in prints.items() if old_prints.get(key) != value]
        news += [f"{names[key]} (tolto)" for key in old_prints
                 if key not in prints and key in names and old_days.get(key) == date.today().isoformat()]
    state = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
             "results": results, "firme": prints}
    save_json(STATE, state)
    try:  # 11/11/2026: registro di chi ha pubblicato oggi e a che ora (tabella "Chi pubblica il menu")
        record_publications(shops, results)
    except Exception as exc:
        print(f"Registro delle pubblicazioni non aggiornato: {exc!r}")
    make_icons()
    generate_html(settings, shops, results)
    print(f"Creato: {OUTPUT}")
    tick("pagina Menu.html")
    if args.pubblica:
        publish()
        tick("invio del sito Menu a GitHub")
        if not getattr(args, "automatico", False):  # il giro automatico lo fa da sé, subito dopo
            try:  # anche i giri a mano (Monitor, Avvia.bat) rifanno PDF e video se qualcosa è cambiato
                publish_complete(read_json(CONFIG, {}))
            except Exception as exc:
                print(f"Menu completo non pubblicato: {exc!r}")
    if news:
        print("Novità: " + ", ".join(news))  # anche la finestra di controllo legge questa riga
        beep_three_times()
        notify_phone("Novità: " + ", ".join(news))
        tick("avvisi (suono e cellulare)")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nOperazione annullata.")
