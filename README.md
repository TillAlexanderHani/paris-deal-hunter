# Paris Deal Hunter

Les « coups de bambou » **au départ de Paris** (Roissy-CDG et Orly), envoyés par **e-mail**, 100 % gratuit.
Même modèle que `bordeaux-deal-hunter`, qui reste indépendant (tout comme le projet Londres).

## Ce que contient l'e-mail

Envoyé seulement s'il y a de **nouveaux** bons plans, 3 au maximum, les meilleurs toutes rubriques confondues.
Un deal déjà envoyé ne revient que s'il baisse d'au moins 10 % ou au bout de 14 jours.

1. **Air France · KLM · SkyTeam (cash)** — allers-retours long et moyen-courrier jusqu'à 11 mois, en économie
   d'abord ; premium et business seulement s'ils sont proches du prix d'un éco. XP Flying Blue estimés.
2. **Week-ends depuis Paris** — 2 ou 3 nuits, départ jeudi ou vendredi, retour dimanche ou lundi, toutes compagnies,
   jusqu'à 4 mois, compagnie et horaires du vol le moins cher, hôtels bien notés près du centre.
3. **Billets Prime Flying Blue** — vraies anomalies en miles, en économie, premium et business (en éco, le cash
   est souvent plus rentable : seules les vraies anomalies sont signalées).

**Alerte Flying Blue quotidienne** (mêmes règles que MAYDAY) : tous les jours, un tiers des destinations
long-courrier. E-mail immédiat si un aller-retour Air France / KLM / SkyTeam sort du lot : éco 35 % sous le prix
habituel de la ligne ; premium 30 % sous son prix habituel ou presque au prix du billet éco le moins cher ;
business 40 % sous son prix habituel ou au plus 1,6 fois ce billet éco.

**Planning (heures UTC)** : scan complet lundi, mercredi et vendredi à 6h53 (secours 10h29 et 14h47, sans doublon) ;
alerte Flying Blue tous les jours à 16h07 (secours 19h27).

## Mise en route

Dépôt GitHub privé, puis **Settings → Secrets and variables → Actions** :

| Secret | Valeur |
|---|---|
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_USER` | l'adresse Gmail d'envoi |
| `SMTP_PASSWORD` | son mot de passe d'application (16 lettres, sans espaces) |
| `SMTP_FROM` | ex. `Coups de bambou <adresse@gmail.com>` |
| `ALERT_EMAIL_TO` | l'adresse de la destinataire |
| `ALERT_EMAIL_CC` | ton adresse, en copie |
| `EMAIL_GREETING` | son prénom (« Bonjour … ») |
| `EMAIL_SUBJECT` (optionnel) | début de l'objet, par défaut « Coup de bambou au départ de Paris » |

Puis **Actions → Paris deal scan → Run workflow** : « Envoyer le dernier e-mail généré » pour tester, puis un scan `deep`.

## Réglages (`config.toml`)

- `weekend` : jours, nuits, destinations, prix maximum.
- `skyteam_cash`, `fb_alert.rules` : sensibilité des deals Air France / KLM.
- `awards` : cabines suivies en miles.
- `digest.travellers` : nombre de voyageurs (1 : prix par personne).
