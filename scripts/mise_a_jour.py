"""Robot hebdomadaire de l'application « Recettes des actions ».

1. Lit les pages Coop et Migros d'aktionis.ch et garde les produits utiles pour cuisiner.
2. Demande à Claude des recettes pour 2 personnes avec ces actions, sans les aliments de gouts.json.

Utilisation :
    python scripts/mise_a_jour.py            # tout (actions + recettes)
    python scripts/mise_a_jour.py recettes   # seulement les recettes (après un changement de gouts.json)

La clé API doit être dans la variable d'environnement ANTHROPIC_API_KEY.
"""

import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import anthropic
import requests
from bs4 import BeautifulSoup

RACINE = Path(__file__).resolve().parent.parent
MAGASINS = {"Coop": "coop", "Migros": "migros"}
PAGES_MAX = 20
NB_RECETTES = 10
MODELE_LECTURE = "claude-haiku-5-5"
MODELE_RECETTES = "claude-sonnet-5-5"
ENTETES = {"User-Agent": "Mozilla/5.0 (recettes-familiales; une fois par semaine)"}

client = anthropic.Anthropic()


def demander_json(modele: str, consigne: str, max_tokens: int = 8000):
    """Envoie une consigne à Claude et renvoie la réponse JSON (dict)."""
    for essai in range(3):
        rep = client.messages.create(
            model=modele,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": consigne}],
        )
        texte = "".join(b.text for b in rep.content if b.type == "text")
        debut, fin = texte.find("{"), texte.rfind("}")
        if debut != -1 and fin > debut:
            try:
                return json.loads(texte[debut : fin + 1])
            except json.JSONDecodeError:
                pass
        time.sleep(2 * (essai + 1))
    raise RuntimeError("Claude n'a pas renvoyé de JSON valide.")


def texte_de_la_page(url: str) -> str | None:
    r = requests.get(url, headers=ENTETES, timeout=30)
    if r.status_code != 200:
        return None
    soupe = BeautifulSoup(r.text, "html.parser")
    for balise in soupe(["script", "style", "noscript", "header", "footer", "nav", "svg"]):
        balise.decompose()
    texte = re.sub(r"\n\s*\n+", "\n", soupe.get_text("\n"))
    return texte.strip()


def lire_actions(nom: str, slug: str) -> list[dict]:
    aujourd_hui = dt.date.today().isoformat()
    produits, vus, precedent = [], set(), None
    for page in range(1, PAGES_MAX + 1):
        url = f"https://www.aktionis.ch/vendors/{slug}" + (f"/{page}" if page > 1 else "")
        texte = texte_de_la_page(url)
        if not texte or texte == precedent:
            break
        precedent = texte
        donnees = demander_json(
            MODELE_LECTURE,
            f"""Voici le texte d'une page du site suisse aktionis.ch avec des actions {nom}. Nous sommes le {aujourd_hui}.
Garde UNIQUEMENT les produits alimentaires utiles pour cuisiner un repas : viande, poisson, légumes, fruits,
fromages et produits laitiers, pâtes, riz, sauces, conserves, pommes de terre, pain, plats préparés.
Ignore : l'alcool, les boissons, les chips et snacks, les biscuits, bonbons et chocolats (sauf chocolat à cuisiner),
le café et le thé, la nourriture pour animaux et tout ce qui n'est pas de la nourriture.
Si la page ne contient aucune action, renvoie {{"items": [], "vide": true}}.
Pour chaque produit : "produit" (nom court traduit en français avec la quantité, ex. "Brocoli 500 g"),
"original" (nom d'origine), "prix" (prix action en CHF, texte, ex. "1.20"), "ancien" (ancien prix ou ""),
"rabais" (nombre entier de pourcents ou null), "fin" (fin de validité AAAA-MM-JJ, ou "").
Réponds uniquement en JSON : {{"items": [...], "vide": false}}

TEXTE :
{texte[:40000]}""",
        )
        if donnees.get("vide"):
            break
        for p in donnees.get("items", []):
            cle = (p.get("original") or p.get("produit") or "").lower()
            if p.get("produit") and cle not in vus:
                vus.add(cle)
                rabais = p.get("rabais")
                produits.append({
                    "magasin": nom,
                    "produit": str(p["produit"]),
                    "original": str(p.get("original") or ""),
                    "prix": str(p.get("prix") or ""),
                    "ancien": str(p.get("ancien") or ""),
                    "rabais": int(rabais) if isinstance(rabais, (int, float)) else None,
                    "fin": p.get("fin") if re.fullmatch(r"\d{4}-\d\d-\d\d", str(p.get("fin") or "")) else "",
                })
        print(f"{nom} page {page} : {len(produits)} produits au total")
        time.sleep(1.5)  # on reste poli avec le site
    return produits


def creer_recettes(actions: list[dict], gouts: dict) -> list[dict]:
    exclus = sorted({x for p in gouts.get("personnes", []) for x in p.get("exclus", [])})
    liste = [{"m": a["magasin"], "p": a["produit"], "prix": a["prix"]} for a in actions]
    donnees = demander_json(
        MODELE_RECETTES,
        f"""Tu es un cuisinier de Suisse romande. Propose {NB_RECETTES} recettes de plats principaux variés pour 2 personnes, en français.
Règles :
- Chaque recette utilise au moins un produit de la liste des actions ci-dessous, idéalement deux ou trois.
- N'utilise JAMAIS ces aliments, ni rien qui en contient : {", ".join(exclus) if exclus else "(aucun)"}.
- Consignes du foyer : {gouts.get("consignes") or "(aucune)"}
- Mélange des plats rapides (20 min), des plats de semaine (30-45 min) et un ou deux plats de week-end.
- Varie les protéines et utilise des produits Coop ET Migros.
- Les autres ingrédients doivent être faciles à trouver chez Coop ou Migros. Quantités pour 2 personnes, unités métriques.
- Pour chaque ingrédient qui vient de la liste des actions, mets "action": true avec son "magasin" et son "prix".
Actions disponibles (JSON) : {json.dumps(liste, ensure_ascii=False)}
Réponds uniquement en JSON :
{{"recettes":[{{"titre":"","resume":"une phrase","temps":30,"difficulte":"facile","ingredients":[{{"nom":"","quantite":"","action":false,"magasin":null,"prix":null}}],"etapes":[""],"astuce":"une astuce courte"}}]}}""",
        max_tokens=16000,
    )
    return [r for r in donnees.get("recettes", []) if r.get("titre")]


def ecrire(nom: str, contenu: dict) -> None:
    (RACINE / nom).write_text(json.dumps(contenu, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    maintenant = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    gouts = json.loads((RACINE / "gouts.json").read_text(encoding="utf-8"))

    fichier_actions = RACINE / "actions.json"
    if "recettes" not in sys.argv[1:] or not fichier_actions.exists():
        actions = []
        for nom, slug in MAGASINS.items():
            actions += lire_actions(nom, slug)
        if not actions:
            sys.exit("Aucune action trouvée : le site a peut-être changé. Rien n'est modifié.")
        ecrire("actions.json", {"maj": maintenant, "source": "aktionis.ch", "items": actions})
    else:
        actions = json.loads(fichier_actions.read_text(encoding="utf-8"))["items"]

    recettes = creer_recettes(actions, gouts)
    ecrire("recettes.json", {"maj": maintenant, "recettes": recettes})
    print(f"{len(actions)} actions, {len(recettes)} recettes.")


if __name__ == "__main__":
    main()
