"""Scarica da Normattiva i testi unici allegati a un decreto di approvazione e li indicizza.

Uso:
    uv run python scripts/fetch_testi_unici.py
    uv run python scripts/fetch_testi_unici.py --solo tu-iva

Stesso difetto dei codici: il corpus, e `fetch_atto.py`, catturano il decreto di
approvazione ("E' approvato l'allegato testo unico...") e non il testo unico, che sta
nell'allegato. Normattiva serve l'allegato all'URN del decreto con il suffisso `:1`, ma lo
consegna come blocchi `### Allegato` con l'articolo scritto nel testo ("ART. 45 Cessioni
all'esportazione (articolo 8 ...) 1. ..."), che il parser non riconosce. Qui ogni blocco
diventa `### Art. N.` seguito dal testo, rubrica e norme di provenienza comprese, e le
tabelle e gli allegati finali diventano `### Allegato <lettera>`, così che il parser esistente le renda
unità citabili senza modifiche. I file vanno in `data/codici-extra/Testi unici/` e si
reindicizzano soltanto loro.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import frontmatter

from legal_consultant import update
from legal_consultant.config import CORPUS_PATH, EXTRA_CORPUS_PATH, INDEX_PATH, STATE_PATH
from legal_consultant.index import fts

TESTI_UNICI = [
    {"slug": "tu-iva", "tipo": "DECRETO LEGISLATIVO", "numero": "10", "data": "2026-01-19",
     "titolo": "Testo unico delle disposizioni legislative in materia di imposta sul valore "
               "aggiunto. (26G00022)",
     "urn": "urn:nir:stato:decreto.legislativo:2026-01-19;10", "cr": "26G00022"},
    {"slug": "tu-imposte-redditi", "tipo": "DECRETO LEGISLATIVO", "numero": "117",
     "data": "2026-06-19",
     "titolo": "Testo unico delle disposizioni legislative in materia di imposte sui "
               "redditi. (26G00131)",
     "urn": "urn:nir:stato:decreto.legislativo:2026-06-19;117", "cr": "26G00131"},
]

_ART = re.compile(r"\bART\. (\d+(?:-[a-z]+)?) ")
_TABELLA = re.compile(r"^(?:TESTO UNICO\b.*?)?\bTabella ([A-Z])\b")
_ALLEGATO = re.compile(r"^allegato ([A-Z])\b", re.I)
# Inizio di una tabella successiva dentro lo stesso blocco: "...12,91 netti. Tabella B
# Prodotti soggetti...". Il punto prima e la maiuscola dopo escludono i rinvii nel testo,
# come "di cui alla Tabella B".
_TABELLA_SEGUENTE = re.compile(r"(?<=\. )(?=Tabella [A-Z] [A-Z])")


def _frontmatter(t: dict) -> str:
    return (
        "---\n"
        f"tipo: {t['tipo']}\n"
        f"numero: {t['numero']}\n"
        f"data: '{t['data']}'\n"
        f"titolo: \"{t['titolo']}\"\n"
        f"urn: {t['urn']}\n"
        f"codice_redazionale: {t['cr']}\n"
        "vigente: true\n"
        "---\n"
    )


def articola(body: str) -> tuple[str, int, int, int]:
    """Riscrive i blocchi `### Allegato` in intestazioni che il parser riconosce.

    Ritorna il testo, il numero di articoli, di tabelle e di blocchi lasciati com'erano.
    """
    parti = re.split(r"^### Allegato\s*$", body, flags=re.M)
    out = [parti[0].rstrip() + "\n"]
    n_art = n_tab = n_altro = 0
    for blocco in parti[1:]:
        testo = blocco.strip()
        m = _ART.search(testo)
        if m and m.start() < 400:
            prima = testo[:m.start()].strip()
            if prima:
                out.append(prima + "\n")
            out.append(f"### Art. {m.group(1)}.\n\n{testo[m.end():].strip()}\n")
            n_art += 1
            continue
        a = _ALLEGATO.match(testo)
        if a:
            out.append(f"### Allegato {a.group(1).upper()}\n\n{testo}\n")
            n_tab += 1
            continue
        if _TABELLA.search(testo):
            # Normattiva mette a volte piu' tabelle in un solo blocco (TU IVA: A, B, C e D
            # insieme): ciascuna diventa un'unita' citabile con la propria lettera.
            for pezzo in _TABELLA_SEGUENTE.split(testo):
                t = _TABELLA.search(pezzo.strip())
                if t:
                    out.append(f"### Allegato {t.group(1)}\n\n{pezzo.strip()}\n")
                    n_tab += 1
                else:
                    out.append(pezzo.strip() + "\n")
                    n_altro += 1
            continue
        out.append(testo + "\n")
        n_altro += 1
    return "\n".join(out), n_art, n_tab, n_altro


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--solo", help="slug di un solo testo unico, es. tu-iva")
    args = ap.parse_args(argv)
    scelti = [t for t in TESTI_UNICI if not args.solo or t["slug"] == args.solo]
    if not scelti:
        print(f"Nessun testo unico con slug {args.solo!r}.")
        return 2
    if not Path(INDEX_PATH).exists():
        print(f"Indice non trovato in {INDEX_PATH}. Esegui prima scripts/bootstrap_index.py.")
        return 1

    root = Path(EXTRA_CORPUS_PATH)
    outdir = root / "Testi unici"
    outdir.mkdir(parents=True, exist_ok=True)
    scritti: list[str] = []
    errori = 0
    for t in scelti:
        print(f"== {t['titolo']} ==")
        try:
            with tempfile.TemporaryDirectory() as td:
                raw = Path(td) / "raw.md"
                subprocess.run(
                    ["uvx", "normattiva2md",
                     f"https://www.normattiva.it/uri-res/N2Ls?{t['urn']}:1", str(raw)],
                    check=True,
                )
                body = frontmatter.load(str(raw)).content
        except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
            errori += 1
            print(f"  ERRORE: download/conversione fallita: {e}")
            continue
        testo, n_art, n_tab, n_altro = articola(body)
        if n_art == 0:
            errori += 1
            print("  ERRORE: nessun articolo riconosciuto nell'allegato, file non scritto.")
            continue
        dest = outdir / f"{t['slug']}.md"
        dest.write_text(_frontmatter(t) + "\n" + testo, encoding="utf-8")
        scritti.append(dest.relative_to(root).as_posix())
        print(f"  salvato {dest.name}: {n_art} articoli, {n_tab} tabelle, "
              f"{n_altro} blocchi non riconosciuti")

    if scritti:
        conn = fts.connect(INDEX_PATH)
        try:
            n = update.reindex_paths(conn, root, scritti, [])
            n_atti, n_chunks = fts.corpus_stats(conn)
            commit, data = update.corpus_revision(CORPUS_PATH)
            update.write_state(STATE_PATH, commit, data, n_atti, n_chunks)
        finally:
            conn.close()
        print(f"Indicizzati {len(scritti)} testi unici, {n} chunk.")
    return 1 if errori else 0


if __name__ == "__main__":
    sys.exit(main())
