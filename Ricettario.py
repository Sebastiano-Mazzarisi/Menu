"""Ricettario.py - riconosce i piatti nei menu scritti a mano (modulo usato da Menu.py).

L'intelligenza artificiale (Ollama) legge la lavagna riga per riga, ma storpia qualche parola
("TRUOLO DI TONNO IN / CROSTA DI OLIVE"). Ogni rosticceria pero' scrive quasi sempre gli stessi
piatti: ricettario.json li elenca, locale per locale, e questo modulo
  1. unisce le righe spezzate dello stesso piatto;
  2. confronta ogni piatto letto con quelli del ricettario e, se e' lui, scrive il nome giusto;
  3. lascia com'e' un piatto nuovo, correggendo solo le singole parole quasi uguali a parole note;
  4. toglie il prezzo quando non e' uno di quelli soliti del piatto (sul gesso 4 e 6 si confondono):
     meglio nessun prezzo che un prezzo sbagliato.

Uso da solo (prova):  python Ricettario.py fantasia testo.txt
"""
import difflib
import json
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).resolve().parent / "ricettario.json"
SEZIONI = ("ANTIPASTI", "PRIMI", "SECONDI", "CONTORNI", "DOLCI")
NON_PIATTI = re.compile(r"^(tel|cell)\b|gastronomia|rosticceria|facebook|instagram", re.I)   # piede del cartello
PICCOLE = {"DI", "A", "AL", "ALLA", "ALLE", "AI", "ALL", "CON", "E", "IN", "DEL", "DELL", "DELLA", "O", "SU", "IL", "LA"}
SOGLIA = 0.74            # somiglianza minima (0-1) tra il piatto letto e quello del ricettario
SOGLIA_STACCO = 0.64     # basta questa se il piatto (di 2-3 righe) somiglia a uno solo del ricettario
SOGLIA_PAROLA = 0.80     # somiglianza minima per correggere una parola sola
PREZZO = re.compile(r"(?:€|\bEURO\b|£)\s*\d*(?:[.,]\s*\d{1,2})?(?:\s*(?:KG|PZ|PEZZ\w*)\b\.?)?|\b\d+[.,]\d{2}\b(?:\s*(?:KG|PZ|PEZZ\w*)\b\.?)?", re.I)


def piatto_nudo(testo):
    """Maiuscolo, senza accenti ne' punteggiatura: "Rolle' di pollo" -> "ROLLE DI POLLO"."""
    t = unicodedata.normalize("NFD", str(testo).upper())
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", "".join(c for c in t if not unicodedata.combining(c))).split())


def carica(file=None):
    try:
        return json.loads(Path(file or FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _voci(ricette, locale):
    """[(sezione, nome giusto, nome nudo, prezzi soliti)] del locale."""
    fuori = []
    for sezione, piatti in ((ricette.get(locale) or {}).get("piatti") or {}).items():
        for p in piatti:
            nome, *prezzi = [x.strip() for x in str(p).split("|")]
            fuori.append((sezione.upper(), nome, piatto_nudo(nome), {float(x.replace(",", ".")) for x in " ".join(prezzi).split()}))
    return fuori


def parole_note(ricette):
    return {w for k in ricette if isinstance(ricette[k], dict) for v in _voci(ricette, k) for w in v[2].split() if len(w) > 2}


@lru_cache(maxsize=60000)
def _simile(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _pesanti(nudo):
    return [w for w in nudo.split() if w not in PICCOLE]


def somiglianza(letto, voce, note):
    """0-1. Conta le lettere (senza spazi: il gesso attacca e stacca le parole) e boccia il confronto
    se il menu dice chiaramente un ingrediente diverso (es. SPIGOLA non puo' diventare ORATA)."""
    A, B = _pesanti(letto), _pesanti(voce)
    if not A or not B:
        return 0.0
    s = max(_simile("".join(A), "".join(B)), _simile(letto.replace(" ", ""), voce.replace(" ", "")))
    if s >= 0.97:
        return s
    uguali = sum(max(_simile(w, z) for w in A) >= 0.75 for z in B)
    for w in A:                                      # parola di cucina vera, ma estranea al piatto: e' un altro piatto
        if w in note and w not in "".join(B) and max(_simile(w, z) for z in B) < (0.38 if uguali >= 3 else 0.62):
            return min(s, 0.5)
    for z in B:                                      # parola del piatto che nel testo letto non c'e' proprio
        if len(z) > 3 and z not in "".join(A) and max(_simile(z, w) for w in A) < 0.45:
            s -= 0.12
    return s


def sezione_di(riga):
    """"PRIMI PIATTI EUR 5,00" -> "PRIMI"; None se non e' un titolo."""
    n = piatto_nudo(PREZZO.sub(" ", riga)).replace(" PIATTI", "").replace(" VARI", "")
    if not n or len(n.split()) > 1:
        return None
    m = max(SEZIONI, key=lambda x: _simile(x, n))
    return m if _simile(m, n) >= 0.82 else None


def _prezzo(righe):
    trovati = [m.group(0).strip() for r in righe for m in PREZZO.finditer(r) if re.search(r"\d", m.group(0))]
    return trovati[-1] if trovati else ""


def _valore(prezzo):
    m = re.search(r"\d+(?:[.,]\s*\d+)?", prezzo)
    return float(m.group(0).replace(",", ".").replace(" ", "")) if m else None


def _correggi_parole(testo, note):
    def una(m):
        w = piatto_nudo(m.group(0))
        if len(w) < 5 or w in note:
            return m.group(0)
        meglio = max(note, key=lambda x: _simile(w, x), default="")
        return meglio if meglio and _simile(w, meglio) >= SOGLIA_PAROLA and abs(len(w) - len(meglio)) <= 2 else m.group(0)
    return re.sub(r"[A-Za-zÀ-ÿ]+", una, testo)


def riconosci(testo, locale, ricette=None, note_uscita=None, vere=()):
    """Testo letto -> testo con un piatto per riga e i nomi giusti. Senza ricettario del locale: com'e'.
    vere = altre parole di cucina conosciute (PAROLE_VERE_BASE di Menu.py): servono a riconoscere i piatti nuovi."""
    ricette = carica() if ricette is None else ricette
    voci = _voci(ricette, locale)
    if not testo or not voci:
        return testo
    note = parole_note(ricette) | {piatto_nudo(w) for w in vere if len(w) > 2}
    diario = note_uscita if note_uscita is not None else []
    blocchi, corrente = [], [None, "", []]
    for riga in testo.splitlines():
        riga = " ".join(riga.split())
        if not riga or NON_PIATTI.search(riga) and corrente[0]:
            continue
        s = sezione_di(riga)
        if s:
            blocchi.append(corrente)
            corrente = [s, riga, []]
        else:                                        # "PATATE AL FORNO/INSALATA" sono due piatti (non "LASAGNA/BIANCA")
            pezzi = re.split(r"\s*/\s*|(?<=\w)\s+(?=IN ?SALATA)", riga, flags=re.I) if corrente[0] == "CONTORNI" else [riga]
            if corrente[2] and not piatto_nudo(PREZZO.sub(" ", riga)) and PREZZO.search(riga):     # riga col solo prezzo: e' del piatto sopra
                corrente[2][-1] += "" if PREZZO.search(corrente[2][-1]) else " " + riga
                continue
            corrente[2] += [p for p in pezzi if p]
    blocchi.append(corrente)
    titolato, trovati, uscita = any(b[0] for b in blocchi), 0, []
    for s, titolo, righe in blocchi:
        if titolo:
            p = _prezzo([titolo])
            uscita.append(s + (" PIATTI" if "PIATT" in titolo.upper() else "") + (" " + p if p else ""))
        if s is None and titolato:  # intestazione della foto (MENU DEL GIORNO)
            uscita += righe
            continue
        assenti = {x for x in SEZIONI if s in SEZIONI and x not in {b[0] for b in blocchi} and SEZIONI.index(x) > SEZIONI.index(s)}
        quali = [v for v in voci if v[0] == s or v[0] in assenti] or voci     # titolo saltato dall'IA: si guarda anche li'
        nudi = [piatto_nudo(PREZZO.sub(" ", r)) for r in righe]
        interi = [x in {z[2] for z in quali} for x in nudi]      # righe che sono gia' un piatto intero
        n, meglio = len(righe), [(0.0, None)] * (len(righe) + 1)
        for i in range(n - 1, -1, -1):               # divide le righe in piatti (1-3 righe l'uno) nel modo migliore
            scelte = [(meglio[i + 1][0] + 0.45, (1, None, 0))]
            for k in (1, 2, 3):
                if i + k > n:
                    break
                letto = " ".join(x for x in nudi[i:i + k] if x)
                if not letto:
                    continue
                voti = sorted(((somiglianza(letto, z[2], note), j) for j, z in enumerate(quali)), reverse=True)
                p, v = voti[0][0], quali[voti[0][1]]
                if k > 1 and p < 0.99 and any(interi[i:i + k]):      # un piatto intero non si unisce al vicino, se non dà un nome esatto
                    continue
                stacco = p - (voti[1][0] if len(voti) > 1 else 0)   # somiglia solo a quello: basta un po' meno
                if p >= SOGLIA or p >= SOGLIA_STACCO and stacco >= 0.12 and k > 1:
                    scelte.append((meglio[i + k][0] + p * k, (k, v, p)))
            meglio[i] = max(scelte, key=lambda x: x[0])
        i, visti, ultima = 0, set(), s
        while i < n:
            k, v, p = meglio[i][1]
            pezzo, letto = righe[i:i + k], " ".join(righe[i:i + k])
            i += k
            prezzo = _prezzo(pezzo)
            if v:
                if v[1] in visti:
                    continue
                visti.add(v[1])
                trovati += 1
                if (not titolato or v[0] in assenti) and v[0] != ultima and v[0] in SEZIONI and SEZIONI.index(v[0]) > (SEZIONI.index(ultima) if ultima else -1):
                    ultima = v[0]                    # lavagna senza titoli (es. Michela): li mette il ricettario
                    uscita.append(ultima)
                if prezzo and v[3] and _valore(prezzo) not in v[3]:
                    diario.append(f"PREZZO TOLTO {prezzo!r} a {v[1]!r} (di solito {sorted(v[3])})")
                    prezzo = ""
                if piatto_nudo(PREZZO.sub(" ", letto)) != v[2]:
                    diario.append(f"RICONOSCIUTO ({p:.2f}) {letto!r} -> {v[1]!r}")
                uscita.append(v[1] + (" " + prezzo if prezzo else ""))
            elif piatto_nudo(PREZZO.sub(" ", letto)):
                nuovo = _correggi_parole(letto, note)
                diario.append(f"PIATTO NUOVO {letto!r}" + (f" -> {nuovo!r}" if nuovo != letto else ""))
                uscita.append(nuovo)
    if not titolato and trovati < 3:                 # non e' un menu (avviso, chiusura): non si tocca
        diario.clear()
        return testo
    return "\n".join(uscita)


def elenco_per_ia(locale, ricette=None):
    """I piatti soliti del locale, da suggerire al modello che guarda la foto ("" se non ce ne sono)."""
    return "; ".join(dict.fromkeys(v[1] for v in _voci(carica() if ricette is None else ricette, locale)))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    appunti = []
    print(riconosci(Path(sys.argv[2]).read_text(encoding="utf-8"), sys.argv[1], note_uscita=appunti))
    print("\n" + "\n".join(appunti))
