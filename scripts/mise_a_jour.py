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


def demander(modele: str, consigne: str, schema: dict, max_tokens: int = 8000) -> dict:
    """Demande à Claude de remplir un formulaire (outil) : la réponse est un JSON structuré."""
    outil = {"name": "enregistrer", "description": "Enregistre le résultat.", "input_schema": schema}
    choix = {"type": "tool", "name": "enregistrer"}
    derniere_erreur = None
    for essai in range(4):
        try:
            rep = client.messages.create(
                model=modele,
                max_tokens=max_tokens,
                tools=[outil],
                tool_choice=choix,
                messages=[{"role": "user", "content": consigne + "\n\nTu DOIS répondre en appelant l'outil « enregistrer »."}],
            )
            for bloc in rep.content:
                if bloc.type == "tool_use":
                    return bloc.input
            texte = "".join(getattr(b, "text", "") for b in rep.content)
            debut, fin = texte.find("{"), texte.rfind("}")
            if debut != -1 and fin > debut:
                try:
                    return json.loads(texte[debut : fin + 1])
                except json.JSONDecodeError:
                    pass
            derniere_erreur = f"pas de réponse structurée (stop_reason={rep.stop_reason})"
        except anthropic.BadRequestError as e:
            derniere_erreur = e
            if "tool_choice" in str(e) and choix["type"] != "auto":
                # certains modèles refusent d'être forcés : on les laisse choisir l'outil eux-mêmes
                choix = {"type": "auto"}
                continue
        except anthropic.APIError as e:
            derniere_erreur = e
        print(f"  essai {essai + 1} raté : {derniere_erreur}")
        time.sleep(3 * (essai + 1))
    raise RuntimeError(f"Claude n'a pas pu répondre : {derniere_erreur}")


TEXTE = {"type": "string"}
SCHEMA_ACTIONS = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "produit": TEXTE, "original": TEXTE, "prix": TEXTE, "ancien": TEXTE,
                    "rabais": {"type": ["integer", "null"]}, "fin": TEXTE,
                },
                "required": ["produit", "prix"],
            },
        }
    },
    "required": ["items"],
}
SCHEMA_RECETTES = {
    "type": "object",
    "properties": {
        "recettes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "titre": TEXTE, "resume": TEXTE, "temps": {"type": "integer"}, "difficulte": TEXTE,
                    "ingredients": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "nom": TEXTE, "quantite": TEXTE, "action": {"type": "boolean"},
                                "magasin": {"type": ["string", "null"]}, "prix": {"type": ["string", "null"]},
                            },
                            "required": ["nom", "quantite", "action"],
                        },
                    },
                    "etapes": {"type": "array", "items": TEXTE},
                    "astuce": TEXTE,
                    "prix_estime": {"type": "number"},
                },
                "required": ["titre", "temps", "ingredients", "etapes", "prix_estime"],
            },
        }
    },
    "required": ["recettes"],
}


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
        if not texte or texte == precedent or not re.search(r"\d+\.\d\d", texte):
            break
        precedent = texte
        try:
            donnees = demander(
            MODELE_LECTURE,
            f"""Voici le texte d'une page du site suisse aktionis.ch avec des actions {nom}. Nous sommes le {aujourd_hui}.
Garde UNIQUEMENT les produits alimentaires utiles pour cuisiner un repas : viande, poisson, légumes, fruits,
fromages et produits laitiers, pâtes, riz, sauces, conserves, pommes de terre, pain, plats préparés.
Ignore : l'alcool, les boissons, les chips et snacks, les biscuits, bonbons et chocolats (sauf chocolat à cuisiner),
le café et le thé, la nourriture pour animaux et tout ce qui n'est pas de la nourriture.
S'il n'y a aucun produit à garder, renvoie une liste vide.
Pour chaque produit : "produit" (nom court traduit en français avec la quantité, ex. "Brocoli 500 g"),
"original" (nom d'origine), "prix" (prix action en CHF, texte, ex. "1.20"), "ancien" (ancien prix ou ""),
"rabais" (nombre entier de pourcents ou null), "fin" (fin de validité AAAA-MM-JJ, ou "").
Enregistre le résultat avec l'outil.

TEXTE :
{texte[:40000]}""",
            SCHEMA_ACTIONS,
        )
        except RuntimeError as e:
            print(f"{nom} page {page} ignorée : {e}")
            continue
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
    donnees = demander(
        MODELE_RECETTES,
        f"""Tu es un cuisinier de Suisse romande. Propose {NB_RECETTES} recettes de plats principaux variés pour 2 personnes, en français.
Règles :
- Chaque recette utilise au moins un produit de la liste des actions ci-dessous, idéalement deux ou trois.
- Respecte strictement les exceptions notées entre parenthèses (ex. « poisson (sauf le thon…) » : le thon reste permis).
- N'utilise JAMAIS ces aliments, ni rien qui en contient (sauces, jus, zestes et garnitures compris) : {", ".join(exclus) if exclus else "(aucun)"}.
- Consignes du foyer : {gouts.get("consignes") or "(aucune)"}
- Mélange des plats rapides (20 min), des plats de semaine (30-45 min) et un ou deux plats de week-end.
- Varie les protéines et utilise des produits Coop ET Migros.
- Les autres ingrédients doivent être faciles à trouver chez Coop ou Migros. Quantités pour 2 personnes, unités métriques.
- Pour chaque ingrédient qui vient de la liste des actions, mets "action": true avec son "magasin" et son "prix".
Actions disponibles (JSON) : {json.dumps(liste, ensure_ascii=False)}
Enregistre les recettes avec l'outil ("resume" = une phrase, "temps" en minutes, "difficulte" = facile ou moyen, "astuce" = une astuce courte,
"prix_estime" = coût total estimé du plat en CHF pour 2 personnes : prix d'action pour les produits en action,
prix courant Coop/Migros pour le reste, au prorata de la quantité utilisée ; arrondi à 0.50 près).""",
        SCHEMA_RECETTES,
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
