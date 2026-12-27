# Délestage Bonvillars

Système de délestage dynamique pour le NanoPi R2S Plus et deux bornes go-e Charger Core.

## Fichiers

- `delestage_bonvillars.py` : acquisition Modbus/HTTP, cycle de contrôle, écritures volatile, santé, NFC et traces.
- `delestage_core.py` : moteur de décision pur et testable.
- `dashboard_web.py` : tableau de bord HTTP, onglets Vue d'ensemble, Santé, Logs et Tags NFC.
- `tag_store.py` : stockage persistant des tags dans `/opt/delestage/tags.json`.
- `pam_auth.py` : authentification PAM du compte `delestage` pour les modifications des tags.
- `simu_bonvillars.py` : simulateur Modbus TCP limité à `127.0.0.1`.
- `Deploy-Delestage.ps1` : sauvegarde Windows, déploiement et vérification syntaxique.
- `test_delestage.py`, `test_integration.py` : tests unitaires et tests d'intégration.

## Limites et règles de commande

- Introduction générale : 48 A maximum par phase en consigne logicielle ; fusibles physiques 50 A.
- Chaque appartement : 25 A maximum par phase.
- Chaque borne : 16 A maximum, en monophasé comme en triphasé.
- Borne A en monophasé : toujours L2. Borne B en monophasé : toujours L3.
- Montée en charge toutes les 2 secondes : 25 % de l'enveloppe libre, avec un incrément d'au moins 1 A ; en dessous de 1 A, pas de hausse.
- Une borne en veille ou sans voiture ne consomme pas de tour de montée. Si une seule borne est éligible, elle utilise chaque tour ; si les deux sont éligibles, elles alternent.
- Les mesures de l'appartement du Controller incluent la borne. Le moteur soustrait donc l'estimation de la borne avant de calculer l'enveloppe de l'appartement.
- Les registres de courant go-e sont lus dans l'ordre officiel L1/L2/L3 : 114/115, 116/117, 118/119.
- Seuls les registres volatile 299, 332 et 337 sont écrits. Le registre EEPROM 300 n'est jamais écrit.
- Une panne de l'onduleur ou du Controller impose la consigne Off aux deux bornes. Une borne injoignable n'est jamais comptée comme consommant 0 A ; son estimation conservative est conservée pour protéger l'autre borne.
- `HEALTHY` indique des lectures et écritures récentes sans erreur. `DEGRADED` signale une erreur de lecture ou d'écriture et interdit la montée en charge, tout en permettant une réduction de sécurité. `OFFLINE` signale une borne dont les lectures sont perdues ou périmées ; aucune commande n'est envoyée tant qu'elle reste dans cet état. Les erreurs d'écriture restent `DEGRADED` afin de permettre la resynchronisation.
- Le mode Normal est le mode par défaut. L'autoconsommation est activée par un tag enregistré scanné sur la borne concernée. Le débranchement impose le retour en Normal. Si l'objectif 0 A est impossible même à 6 A monophasé, le retour automatique en Normal est autorisé.
- Les tags sont stockés dans `/opt/delestage/tags.json`, avec leur dernière utilisation. Les UID courts sont acceptés avec les formes de remplissage go-e ; le fichier et son verrou sont partageables entre le dashboard et le compte `delestage`.

## Déploiement depuis Windows PowerShell

Le dépôt GitHub ne nécessite pas l'application GitHub sur le PC. Le script peut télécharger les six fichiers de production depuis la branche, puis sauvegarder le NanoPi avant toute écriture distante.

Télécharger `Deploy-Delestage.ps1` depuis la page **Files changed** de la pull request et l'enregistrer dans `Downloads`, puis exécuter :

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1"
```

Pour télécharger et exécuter le script en une seule ligne, sans application GitHub :

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/Oscar7601/delestage/refs/heads/vibe/delestage-securise-fea392/Deploy-Delestage.ps1" -UseBasicParsing -OutFile "$env:TEMP\Deploy-Delestage.ps1"; & "$env:TEMP\Deploy-Delestage.ps1"
```

Le script utilise par défaut :

- SSH : `delestage@192.168.50.1` ;
- sauvegarde : `%USERPROFILE%\Desktop\NanoPi_Backup\sauvegarde_AAAAMMJJ_HHMMSS` ;
- source GitHub : branche `vibe/delestage-securise-fea392`.

Les mots de passe SSH sont demandés par OpenSSH ; aucun mot de passe n'est enregistré dans le script. La sauvegarde contient `/opt/delestage` et `/dev/shm`, avec `manifest.csv` et l'archive `nano_backup.tar.gz`.

Aucun service n'est redémarré par défaut. Pour redémarrer uniquement des services dont les noms ont été vérifiés :

```powershell
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1" -RestartServices nom_du_service.service,autre_service.service
```

Pour connaître les noms des unités présentes :

```powershell
ssh delestage@192.168.50.1 'systemctl list-unit-files --type=service | grep -i delestage'
```

Pour utiliser la branche `main` après fusion de la pull request :

```powershell
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1" -SourceRef main
```

## Vérification PAM des tags

La gestion des tags exige que PAM puisse authentifier le compte Linux `delestage`. Tester cette capacité avant d'utiliser les formulaires, sans inscrire le mot de passe dans une commande :

```powershell
ssh delestage@192.168.50.1 'cd /opt/delestage && python3 -c "import getpass,pam_auth; print(pam_auth.authenticate(getpass.getpass()))"'
```

Le résultat attendu est `True`. Le dashboard n'enregistre ni ne journalise le mot de passe. Les tags sont ajoutés ou supprimés depuis l'onglet **Tags NFC**, avec le mot de passe du compte `delestage`.

## Tests et simulation

Depuis la racine du dépôt, avec Python 3 et `pymodbus` 3.8.6 :

```bash
python3 -m unittest -v test_delestage.py test_integration.py
```

Simulation locale, uniquement sur loopback :

```bash
python3 simu_bonvillars.py
```

Dans un second terminal :

```bash
DELESTAGE_TRACE_DIR=/tmp/delestage_sim DELESTAGE_STATE=/tmp/delestage_sim/state.json DELESTAGE_TAGS=/tmp/delestage_sim/tags.json python3 delestage_bonvillars.py --simu
```

Le fichier JSON optionnel `DELESTAGE_SIMU_SCENARIO` permet de faire varier les charges, les voitures connectées, les tags et les pannes des équipements.

## Réseau

Le dashboard utilise volontairement HTTP sur le réseau local isolé, sans HTTPS. Il écoute par défaut sur `192.168.50.1:80`. Le simulateur, lui, écoute exclusivement sur `127.0.0.1`.
