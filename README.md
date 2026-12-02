# calendar-mcp-server

Serveur **MCP (Model Context Protocol)** qui permet à un assistant IA de consulter un agenda,
**réserver, déplacer et annuler des rendez-vous**, avec une attention particulière à la sécurité
d'un SaaS **multi-tenant** : un assistant ne voit jamais les données d'un autre client.

Transport **Streamable HTTP**, SDK MCP officiel pour Python (v2), stockage SQLite, tests Pytest, image Docker.

## Outils exposés

| Outil | Scope requis | Rôle |
|---|---|---|
| `list_appointments` | `calendar:read` | Rendez-vous d'une période — **paginés**, champs projetés |
| `list_available_slots` | `calendar:read` | Créneaux libres de 30 min d'une journée |
| `book_appointment` | `calendar:write` | Réserve un créneau libre |
| `reschedule_appointment` | `calendar:write` | Déplace un rendez-vous |
| `cancel_appointment` | `calendar:delete` | Annule — **en deux temps, avec confirmation** |

Chaque outil porte des annotations MCP (`readOnlyHint`, `destructiveHint`) pour que le client
sache lesquels demandent la validation de l'utilisateur.

## Sécurité : menaces et réponses

| Risque | Réponse dans le code |
|---|---|
| Jeton falsifié, expiré ou destiné à un autre service | Vérification JWT : signature, algorithme imposé (`HS256`, jamais `none`), `exp`, `iss`, `aud`, claims obligatoires (`security.py`) |
| Fuite de données entre clients | `tenant_id` lu **uniquement dans le jeton signé**, jamais dans les arguments ; toutes les requêtes SQL filtrent sur `tenant_id` ; un rendez-vous d'un autre tenant renvoie la même erreur qu'un id inexistant |
| Droits trop larges | Scopes **par outil** (lecture / écriture / suppression) — principe du moindre privilège |
| Prompt injection via les données | `tenant_id` absent du schéma des outils ; instructions serveur rappelant que les données sont des données ; suppression soumise à confirmation |
| Actions en masse non voulues | Limitation de débit des écritures par (tenant, utilisateur) |
| Absence de traçabilité | Journal d'audit JSON de chaque appel : outil, tenant, utilisateur, résultat |

## Erreurs pensées pour un LLM

Les erreurs ont un **code stable**, un message clair et une **suggestion d'action** :

```
[SLOT_TAKEN] Le créneau 2027-03-15T09:30 est déjà réservé.
Suggestion : Appelle list_available_slots pour proposer un autre créneau.
```

## Démarrer

```bash
pip install -e ".[dev]"
cp .env.example .env            # puis choisir un JWT_SECRET d'au moins 32 caractères
export $(grep -v '^#' .env | xargs)

uvicorn calendar_mcp.server:build_app --factory --port 8000
python scripts/make_token.py --tenant cabinet-dupont        # jeton de démo
```

Le serveur écoute sur `http://localhost:8000/mcp`. Pour le tester à la main, utiliser
[MCP Inspector](https://github.com/modelcontextprotocol/inspector) (transport *Streamable HTTP*,
en-tête `Authorization: Bearer <jeton>`).

Avec Docker :

```bash
docker build -t calendar-mcp .
docker run -p 8000:8000 --env-file .env -v calendar-data:/data calendar-mcp
```

## Tests

```bash
pytest
```

20 tests : logique métier (double réservation, horaires, pagination, cas limites de dates) et
**tests de bout en bout** où un vrai client MCP dialogue en HTTP avec le serveur : jetons invalides
(401), isolation entre tenants, scopes, confirmation avant annulation, limitation de débit.

## Architecture

```
calendar_mcp/
├── service.py    # logique métier + SQLite, isolation par tenant, erreurs lisibles par un LLM
├── security.py   # vérification JWT, scopes, limitation de débit, audit
└── server.py     # outils MCP, décorateur commun (identité → scope → débit → audit)
```

## Pistes d'amélioration

- Remplacer le secret partagé HS256 par une vérification **RS256 / JWKS** d'un vrai serveur OAuth.
- Mesurer le coût en tokens de chaque réponse d'outil et l'optimiser.
- Utiliser l'*elicitation* MCP pour la confirmation d'annulation côté client.
- Stockage PostgreSQL et limitation de débit partagée (Redis) pour plusieurs instances.
