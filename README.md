# Délestage Bonvillars — version 2

Système de délestage dynamique pour le NanoPi R2S Plus et deux bornes go-e Charger Core. La version logicielle est `2.0.0`.

## Fichiers

- `delestage_bonvillars.py` : acquisition Modbus/HTTP, cycle de contrôle, écritures volatile, santé, NFC et traces.
- `delestage_core.py` : moteur de décision pur et testable.
- `dashboard_web.py` : tableau de bord HTTP avec Vue d'ensemble (jauges, photos Go-e Core, journaux et traces), Santé, Flux d'énergie, Tags NFC et Mode simulation.
- `tag_store.py` : stockage persistant des tags et de leur historique par borne dans `/opt/delestage/tags.json`.
- `history_archive.py` : module autonome de compaction hebdomadaire et de requêtes bornées pour l’historique long terme ; il n’est ni importé par le contrôleur ni déployé sur le NanoPi dans cette itération.
- `pam_auth.py` : vérification du mot de passe du compte Linux `delestage` pour les modifications des tags et le téléchargement du pack.
- `simulation_pack.py` : authentification du dashboard, génération du pack et session technicien unique avec heartbeats.
- `simulation_client.py` : gabarit du client PC autonome avec GUI Tkinter, photo Go-e Core embarquée et heartbeats HTTP.
- `goe_core.png` : photo utilisée par le dashboard et incorporée dans le pack généré.
- `simu_bonvillars.py` : simulateur Modbus TCP limité à `127.0.0.1`.
- `Deploy-Delestage.ps1` : sauvegarde Windows, déploiement et vérification syntaxique.
- `Test-Delestage-Dashboard.ps1` : utilitaire Windows de test limité du dashboard sur le NanoPi, sans démarrer ni redémarrer `delestage.service`.
- `test_delestage.py`, `test_integration.py`, `test_dashboard.py`, `test_simulation_pack.py`, `test_history_archive.py` : tests unitaires, HTTP et d'intégration.
- `requirements.txt` : dépendance Python externe verrouillée.

## Dépendances

- Python 3 et `pymodbus==3.8.6`, listés dans `requirements.txt`.
- `urllib.request` et `http.server` pour HTTP ; la bibliothèque `requests` n'est pas utilisée.
- PAM via la bibliothèque système `libpam.so.0` pour l'authentification du compte `delestage`.
- Aucune installation de paquet n'est réalisée automatiquement sur le NanoPi isolé.

## Vue d'ensemble, jauges et traces

- Les photos Go-e Core et leurs 24 LED sont affichées dès le chargement, avec une photo agrandie à droite et des informations alignées en haut à gauche. Chaque carte indique le statut, le mode monophasé/triphasé, le mode automate et la santé, puis un tableau de 4 colonnes sur 5 lignes : titre **Courants**, phases L1/L2/L3, **Limite automate**, **Mesuré** et **Demande VE**. La demande véhicule est détaillée par phase, avec 0 A sur les phases inutilisées en monophasé (A→L2, B→L3). La puissance actuelle reste superposée à la photo en blanc, sans unité, et n’est pas répétée dans le tableau ; le schéma Santé reprend la même valeur et le même format sur la photo de chaque borne uniquement pendant sa charge. Le GUI utilise le même tableau. Sur le dashboard, la jauge de cooldown est masquée hors cooldown et affiche le temps restant en minutes pendant une attente de remontée triphasé ; le GUI conserve sa jauge avec le temps restant.
- En Off, le quadrant supérieur droit respire bleu avec 1,2 secondes à chaque transition ; en Neutral (en attente de branchement véhicule), il est bleu fixe. Off est prioritaire pour l’animation lorsqu’une borne est à la fois Off et sans voiture. En charge, un arc de 1/8 de tour tourne dans le sens horaire en monophasé, ou trois arcs déphasés d'un tiers de tour en triphasé, avec une vitesse proportionnelle au courant mesuré.
- La première rangée a des cartes de hauteur égale et des libellés courts pour les phases en monophasé. Sur grand écran, les deux bornes et le bloc Journaux et traces occupent la deuxième rangée. Les valeurs des jauges restent à droite avec des espacements verticaux réduits. Le remplissage bleu représente le courant mesuré sur les jauges de l'introduction générale comme sur celles des appartements A et B.
- L'onglet **Santé** regroupe la température du NanoPi (SoC), la charge CPU, la répartition indicative de la RAM et de l'eMMC, puis l'état de connexion de l'onduleur SolarEdge, du Go-E Controller et des bornes Go-E Appt A/B, y compris lorsque le contrôleur est inactif. En mode simulation, les charges simulées restent identifiées comme telles ; les cartes de santé du bas affichent l’état réel actualisé par lectures périodiques dès qu’il est disponible, sans inventer de connexion ou de santé réelle. L'API `/api/sys` lit `/proc/stat`, `/proc/meminfo` et `statvfs` sans écrire sur l'eMMC ; les catégories RAM sont utilisée/cache-tampons/autres/libre et celles de l'eMMC sont utilisé/réservé système/autres/libre. La température et le %SoC ont un graphique SVG des 5 dernières minutes avec graduations adaptatives, valeur courante et unité près du point récent, point blanc avec halo discret et échelle de temps commune en pointillés ; le texte SVG reste net aux changements de taille d’écran. Les % RAM utilisée et % eMMC utilisé partagent des colonnes resserrées et alignées horizontalement avec les autres métriques, leur répartition restant visible dans la colonne graphique ; une fine ligne sépare RAM et eMMC ; l’ordre est Temp SoC, %SoC, % RAM utilisée avec sa répartition, % eMMC utilisé avec sa répartition ; le CPU, la RAM et l’eMMC utilisent la charte vert sous 50 %, orange de 50 à 79 % et rouge à partir de 80 %. Le schéma réseau SVG contourne les composants et leurs légendes avec des liaisons à angles arrondis, intercale le SolarEdge entre le NanoPi et le Go-E Controller, relie directement le NanoPi au Tenda et fait partir le lien Tenda–Delta directement du côté droit du Tenda. Les mentions WAN/LAN sont placées sous les ports du NanoPi et les câbles partent à leur proximité. Sur smartphone, le schéma présente deux rangées borne + voiture (A puis B), avec une légende discrète des couleurs Ethernet et des bornes utilisant la photo Go-e Core avec leur grande lettre A/B. Le bloc température, charge et stockage est placé en premier dans l’onglet Santé. Sur PC, le schéma suit avec Delta remonté en haut, un décalage vers la gauche et une hauteur limitée au viewport pour rester visible sans défilement. Les mentions WAN/LAN sont calculées dans la partie transparente basse de l’image du NanoPi, dans sa moitié droite et légèrement décalées vers la droite, et les câbles partent de leur centre. Sur PC, les composants sont harmonisés en taille, les bornes restent plus grandes pour la lisibilité, les voitures ont une hauteur proche des bornes et les liens borne–voiture sont horizontaux dans la rangée A / voiture A / B / voiture B et relient les zones visibles des images détourées en tenant compte de l’intervalle réel entre elles, et les câbles Delta–bornes partent du bas du switch Delta.
- Le bloc **Représentation du réseau** place juste à droite de son titre les libellés `Etat réel` et `Etat simulé` et le switch sont encadrés ensemble d’une fine ligne : le côté activé est vert, l’autre rouge. La vue réelle utilise `network_real`, la vue simulée utilise `network_simulated` ; le toggle ne modifie ni le mode du contrôleur ni les consignes. Pendant une simulation confirmée, un échantillonneur distinct relit les équipements toutes les 5 secondes avec ses propres clients Modbus, en lecture seule et sans créer de marqueur de détection. Ces mesures alimentent le schéma réel et les cartes de santé du bas de l’onglet Santé ; en simulation, ces cartes sont limitées à la santé réelle et aux erreurs de lecture, sans détails de charge. Le moteur de délestage continue d’ignorer les mesures réelles pour son contrôle. Si la première lecture réelle n’est pas encore disponible, le schéma affiche une attente explicite au lieu de présenter les données simulées comme réelles.
- L’onglet **Flux d’énergie** propose `Mode réel` et `Mode simulé`, avec une synchronisation automatique au changement de mode du contrôleur tout en permettant un basculement manuel. Le NanoPi transmet dans `energy_data.real` et `energy_data.simulated` les courants triphasés de l’introduction et des appartements, les courants et tensions des bornes, leurs validité et les indicateurs `intro_ok`/`ctrl_ok` ; il ne calcule pas de `energy_flow` pour ce diagramme. Le navigateur calcule les puissances, les sens et les hauteurs : les canaux horizontaux vont de gauche à droite en consommation et de droite à gauche en production, et leur hauteur représente la puissance absolue sur une échelle commune. Les particules animées et les flèches indiquent le sens. En mode réel, le diagramme est indisponible si l’onduleur ou le Go-E Controller est indisponible, si les mesures ou les tensions du Controller sont invalides, ou si les courants d’une borne connectée sont inconnus. En mode simulé, la convention 230 V est utilisée et la disponibilité des équipements réels ne bloque pas la simulation.
- Une borne dont l’état est `OFFLINE` ou `INDISPONIBLE` affiche un grand point d’interrogation blanc centré verticalement dans son anneau de LEDs, avec des lettres A/B réduites. Cet indicateur disparaît au rétablissement. En vue simulée, l’état réel des bornes ne provoque ni point d’interrogation ni lien rouge : seuls les états explicitement simulés (`OFFLINE`, `DEGRADED`, etc.) sont représentés, et un état `NOT_VERIFIED` est traité comme inconnu plutôt que comme une panne. Le schéma utilise la Tesla détoursée pour une capacité triphasé déclarée et le Tucson détoursé pour une capacité monophasé, selon `requested_phase`, jamais la phase actuelle de délestage.
- Les lignes du bloc **Contrôle** sont masquées lorsque aucune décision n'est disponible. La pastille de mode à côté du titre affiche ACTIF, SIMULATION ou INDISPONIBLE avec une taille adaptée au titre. Sous le tour de montée, une seconde ligne `L1/L2/L3 : X / Y / Z A` affiche l'enveloppe globale disponible par phase, actualisée avec chaque décision ; les valeurs négatives sont présentées comme 0 A. Si l'onduleur est indisponible, aucune marge chiffrée n'est publiée : le dashboard affiche « Enveloppe générale indisponible en raison de l'indisponibilité de l'onduleur ».
- L'introduction générale utilise une échelle allant jusqu'à 63 A avec des graduations tous les 10 A, une cible logicielle de 48 A et une limite physique de 50 A. Son minimum s'adapte à l'injection : phase la plus basse retranchée de 2 A, puis arrondi à 10 A vers le bas, sans dépasser 0 A ; à 0 A, l'échelle commence à −10 A. Le remplissage part de zéro vers la valeur positive ou négative.
- Chaque phase des appartements A et B utilise une échelle de 0 à 35 A avec des graduations tous les 5 A, une cible de 25 A et une limite de 32 A. La valeur de chaque phase est affichée à droite de sa jauge, en blanc sous 80 % de la cible, orange de 80 % jusqu’à la cible et rouge à la cible ou au-dessus.
- En mode simulation, les jauges affichent les sliders du GUI plus les courants réellement simulés des bornes, phase par phase : introduction = Communs + appartement A + appartement B (Keba incluse une seule fois dans l’appartement B) + borne A + borne B, appartement A = slider A + borne A, appartement B = slider B + Keba + borne B. Le GUI envoie l’introduction de base complète au contrôleur ; l’allocation utilise ces mesures totales pour appliquer les limites, puis publie les totaux une seule fois, sans double comptage. Les consignes et les courants délivrés restent distincts.
- Les journaux sont regroupés sous la vue générale, dans **Journaux et traces**. La zone commence avec au moins 12 lignes visibles et s'étire pour remplir la hauteur de la rangée des deux bornes, avec un espacement de 8 px sous les boutons. Le retour à la ligne automatique des lignes longues est conservé, sans défilement horizontal, et le défilement vertical va vers la plus récente. L'utilisateur peut redimensionner verticalement la zone et remonter pour lire les lignes plus anciennes.
- L'onglet **Tags NFC** utilise une colonne de gestion d'un tiers et un historique de deux tiers sur grand écran. Le tableau des tags affiche Serial NFC, Libellé, Nombre de lectures et Dernière lecture ; le bouton Enregistrer reste désactivé tant que le serial et le mot de passe ne sont pas valides. Chaque scan reçu préremplit le serial, y compris pour un tag encore inconnu et le premier scan après initialisation, sans activer l'autoconsommation lors de cette initialisation, afin de permettre d'en choisir un libellé. Les champs serial et libellé sont exclus des heuristiques de remplissage des gestionnaires de mots de passe, avec les attributs `data-bwignore`, `data-1p-ignore` et `data-lpignore` pour Bitwarden et les autres gestionnaires. L'historique peut être filtré par date, tag ou libellé et trié par date, tag ou libellé.
- **Aperçu CSV — 60 dernières lignes** appelle `/api/trace_tail` : il montre l'en-tête et les 60 dernières lignes de la trace courante, sans les archives.
- **Télécharger la trace complète CSV** appelle `/api/trace.csv` : il télécharge la trace courante et les archives CSV compressées. Les deux fonctions sont donc complémentaires et restent disponibles avec des libellés distincts.

## Limites et règles de commande

- Introduction générale : 48 A maximum par phase en consigne logicielle ; fusibles physiques 50 A.
- Chaque appartement : 25 A maximum par phase.
- Chaque borne : 16 A maximum, en monophasé comme en triphasé.
- Borne A en monophasé : toujours L2. Borne B en monophasé : toujours L3. Borne Keba en monophasé : toujours L1.
- Montée en charge toutes les 2 secondes : 25 % de l'enveloppe libre, avec un minimum de 1 A dès qu'au moins 1 A est disponible ; en dessous de 1 A, pas de hausse.
- Une borne en veille ou sans voiture ne consomme pas de tour de montée. Si une seule borne est éligible, elle utilise chaque tour ; si les deux sont éligibles, elles alternent.
- Les mesures de l'appartement du Controller incluent la borne. Le moteur soustrait donc l'estimation de la borne avant de calculer l'enveloppe de l'appartement.
- Les registres de courant go-e sont lus dans l'ordre officiel L1/L2/L3 : 114/115, 116/117, 118/119.
- Seuls les registres volatile 299 (ampérage), 332 (phase) et 337 (force) sont écrits ; une garde refuse toute autre adresse. Le registre EEPROM 300 n'est ni lu ni écrit, y compris dans les états simulés. Après une écriture, seule la relecture des registres réellement modifiés est effectuée. Le Go-E Controller est lu en lecture seule : tensions L1/L2/L3 Float32 aux registres d'entrée 1000–1005 et courants aux registres 1010 (12 registres) ; aucune écriture holding, EEPROM ou API n'est effectuée sur lui. En production, la puissance des bornes utilise ces tensions mesurées ; si elles sont indisponibles, les tensions L1/L2/L3 des bornes Go-e (registres d'entrée 108–113) sont utilisées en repli. Sans tension mesurée fiable, la puissance reste inconnue. Le diagramme Flux d’énergie utilise les tensions mesurées du Go-E Controller pour tous ses nœuds, sans conversion des tensions ligne-ligne de l’onduleur. En simulation, la convention 230 V est conservée.
- Sans voiture en mode Normal, la présence est lue toutes les 10 s et les mesures complètes seulement toutes les 60 s ; avec une voiture, les mesures de commande restent à 2 s. Le polling API vehicle est suspendu en Neutral et le fallback HTTP NFC est limité à 30 s, le RFID Modbus étant interrogé toutes les 5 s.
- Une panne de l'onduleur ou du Controller impose la consigne Off aux deux bornes. Une borne injoignable n'est jamais comptée comme consommant 0 A ; son estimation conservative est conservée pour protéger l'autre borne.
- `HEALTHY` indique des lectures et écritures récentes sans erreur. `DEGRADED` signale une erreur de lecture ou d'écriture et interdit la montée en charge, tout en permettant une réduction de sécurité. `OFFLINE` signale une borne dont les lectures sont perdues ou périmées ; aucune commande n'est envoyée tant qu'elle reste dans cet état. Les erreurs d'écriture restent `DEGRADED` afin de permettre la resynchronisation.
- Le mode Normal est le mode par défaut. L'autoconsommation est activée par un tag enregistré scanné sur la borne concernée, soit avec une voiture déjà branchée, soit avec une voiture branchée dans les 60 secondes suivant le scan. Le débranchement impose le retour en Normal. Si l'objectif 0 A est impossible même à 6 A monophasé, le retour automatique en Normal est autorisé.
- Les tags sont stockés dans `/opt/delestage/tags.json`, avec leur dernière utilisation et leur nombre total de lectures, même lorsque l'historique détaillé est limité aux 100 derniers scans. Les UID courts sont acceptés avec les formes de remplissage go-e ; le fichier et son verrou sont partageables entre le dashboard et le compte `delestage`. La lecture des tags utilise un verrou partagé en lecture seule lorsque possible et ne nécessite pas de créer ou ouvrir le lock en écriture ; un échec de stockage n’empêche pas la pré-saisie du dernier serial scanné.

## Hiérarchie des scores d'allocation

- Hors contrainte générale : maximiser la puissance totale, puis minimiser les changements de phase, puis rester proche de la consigne actuelle.
- Introduction générale contrainte avec deux bornes actives : minimiser d'abord l'écart à la répartition proportionnelle des enveloppes libres des appartements, puis maximiser la puissance et minimiser les changements de phase.
- Mode mixte Normal/Autoconsommation : maximiser d'abord la puissance de la borne Normal, puis préserver sa phase, puis optimiser la borne en Autoconsommation tout en respectant l'objectif 0 A sur ses phases actives.
- Deux bornes en Autoconsommation : maximiser le nombre de bornes actives, égaliser les consommations totales des appartements sur la phase la plus contrainte, puis minimiser les changements et maximiser la puissance.
- Toute candidate qui viole une limite de sécurité est écartée avant ces scores.

## Stabilité mémoire

- Les journaux du dashboard sont conservés dans un `deque` limité à 300 lignes.
- Les traces sont fermées et compressées chaque heure ; au maximum 72 archives horaires sont conservées, au lieu d'une croissance illimitée.
- Par défaut, l'état temps réel, les traces et la session de simulation sont dans `/dev/shm` (RAM), et non sur l'eMMC. Les écritures persistantes sont limitées à la base des tags et aux mises à jour de déploiement ; les scans NFC sont les seules écritures de tags à la volée.
- L'historique NFC détaillé est limité à 100 scans par tag, tandis que le compteur total de lectures reste persistant.
- Ces limites bornent les structures qui peuvent croître sans contrôle, mais ne remplacent pas un essai de longue durée pour détecter une fuite mémoire éventuelle.

## Historique long terme — itération hors production

- **Le délestage dynamique réactif est prioritaire.** Aucune tâche d’archivage ou d’affichage ne doit retarder, interrompre ou modifier sa boucle de commande. L’utilisateur peut attendre l’affichage d’un graphique sans jamais compromettre cette priorité.
- `history_archive.py` est une première itération autonome, testée localement, mais **non activée et non chargée sur le NanoPi**. Le contrôleur n’est pas modifié et `Deploy-Delestage.ps1` ne contient pas ce module. Aucun hook n’est ajouté à la boucle temps réel et aucune écriture eMMC n’est effectuée par cette itération.
- La compaction est effectuée en flux, une semaine à la fois, avec une ligne par minute et des archives hebdomadaires immuables. Les valeurs manquantes restent vides plutôt que d’être transformées en zéro. La rétention est gérée par suppression d’archives hebdomadaires entières, sans réécrire l’historique conservé.
- Les requêtes de graphique sont limitées à sept jours et à un nombre borné de points. Elles ne chargent pas les cinq ans de données en RAM. L’archive à une minute ne permet pas de reconstruire un détail à 30 secondes ; une résolution plus fine devra être conservée séparément pour la période récente.
- L’onglet **Courbes**, son canvas et la route `/api/history` sont conditionnés par `DELESTAGE_HISTORY_ENABLED=1`. Par défaut, le drapeau est désactivé : aucun onglet et aucune route ne sont exposés. L’activation future nécessitera une revue séparée, l’ajout explicite du module au déploiement et une validation sur le NanoPi.

## Horloge et performance

Les décisions utilisent un timestamp monotone passé explicitement à `allocate` et aux fonctions de santé. En simulation, le bouton **+1 minute** ajoute exactement 60 secondes à cette horloge de décision, sans modifier le heartbeat, le délai de grâce ou la reprise de production, qui restent fondés sur l'horloge réelle. Les timestamps UNIX servent uniquement aux traces et à la dernière utilisation des tags. Le dashboard et le CSV exposent `cycle_duration_s`, `cycle_budget_s` et `cycle_late` pour mesurer le respect du budget de 2 secondes sur le NanoPi.

## Déploiement depuis Windows PowerShell

Le dépôt GitHub ne nécessite pas l'application GitHub sur le PC. Le script peut télécharger les fichiers de production et la photo depuis la branche, puis sauvegarder le NanoPi avant toute écriture distante.

Pour déployer une branche de pull request, utiliser deux commandes indépendantes, chacune complète et autonome. Ne pas coller ces commandes dans bash et ne pas les fractionner en plusieurs lignes dont les variables devraient persister d'une commande à l'autre.

### 1. Sauvegarde puis déploiement

Remplacer `<COMMIT_COMPLET>` par le hash complet du commit à déployer et `<BRANCHE_A_DEPLOLDER>` par la branche exacte de la pull request, puis exécuter cette unique ligne dans Windows PowerShell :

```powershell
$ErrorActionPreference='Stop'; $m="$env:TEMP\Deploy-Delestage.ps1"; Remove-Item $m -Force -ErrorAction SilentlyContinue; Invoke-WebRequest -Uri "https://raw.githubusercontent.com/Oscar7601/delestage/<COMMIT_COMPLET>/Deploy-Delestage.ps1" -UseBasicParsing -OutFile $m; Unblock-File -Path $m; powershell -NoProfile -ExecutionPolicy RemoteSigned -File $m -SourceRef "<BRANCHE_A_DEPLOLDER>"
```

Le script sauvegarde automatiquement le NanoPi avant de déployer les fichiers. Il ne redémarre aucun service par défaut. Le hash dans l'URL fixe le script téléchargé, mais les fichiers de production sont ensuite téléchargés depuis `-SourceRef` : cette branche doit donc avoir pour tête le commit que l'on veut déployer. Ne pas mélanger un hash ancien avec une branche différente.

### 2. Redémarrage et vérification des services

Exécuter séparément cette unique ligne dans le même Windows PowerShell :

```powershell
ssh -t delestage@192.168.50.1 'sudo systemctl restart delestage.service dashboard.service && systemctl is-active delestage.service dashboard.service'
```

Les valeurs par défaut du script sont :

- SSH : `delestage@192.168.50.1` ;
- sauvegarde : `%USERPROFILE%\Desktop\NanoPi_Backup\sauvegarde_AAAAMMJJ_HHMMSS` ;
- source GitHub : la branche explicitement passée avec `-SourceRef`, sans supposer une ancienne branche par défaut.

Les mots de passe SSH sont demandés par OpenSSH ; aucun mot de passe n'est enregistré dans le script. La sauvegarde contient `/opt/delestage`, `/dev/shm` et les configurations systemd du dashboard et du contrôleur, avec `manifest.csv` et l'archive `nano_backup.tar.gz`. Les traces et les fichiers d'état volatils en cours d'écriture sont exclus de l'archive pour éviter une erreur `tar` pendant la sauvegarde. Le script crée aussi `/etc/systemd/system/dashboard.service.d/zz-tags.conf` et `/etc/systemd/system/delestage.service.d/zz-tags.conf` avec `ReadWritePaths=/opt/delestage` pour permettre l'enregistrement et l’historique des tags sur les deux services ; le redémarrage reste dans la commande SSH séparée.

Sans option, le script déploie les fichiers après la sauvegarde. Pour effectuer **uniquement la sauvegarde**, sans modifier les fichiers du NanoPi :

```powershell
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1" -BackupOnly
```

Aucun service n'est redémarré par défaut. Pour redémarrer uniquement des services dont les noms ont été vérifiés :

```powershell
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1" -RestartServices nom_du_service.service
```

Pour connaître les noms des unités présentes :

```powershell
ssh delestage@192.168.50.1 'systemctl list-unit-files --type=service | grep -i delestage'
```

Pour utiliser la branche `main` après fusion de la pull request :

```powershell
& "$env:USERPROFILE\Downloads\Deploy-Delestage.ps1" -SourceRef main
```

## Test limité du dashboard sur le NanoPi

Télécharger `Test-Delestage-Dashboard.ps1` depuis la page **Files changed** de la PR #4 et l'enregistrer dans `Downloads`. Le script télécharge lui-même `Deploy-Delestage.ps1` depuis la même branche, effectue la sauvegarde, déploie les fichiers et lance uniquement le dashboard sur le port `8080`. Il refuse de continuer si `delestage.service` ou un processus `delestage_bonvillars.py` est actif.

Exécuter le script complet depuis PowerShell :

```powershell
& "$env:USERPROFILE\Downloads\Test-Delestage-Dashboard.ps1" -Action Start
```

Si Windows refuse l'exécution parce que le script n'est pas signé, débloquez-le puis lancez-le avec la stratégie `RemoteSigned` pour ce processus seulement, sans modifier la stratégie globale :

```powershell
Unblock-File -Path "$env:USERPROFILE\Downloads\Test-Delestage-Dashboard.ps1"
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "$env:USERPROFILE\Downloads\Test-Delestage-Dashboard.ps1" -Action Start
```

Le script demande les mots de passe SSH lorsque OpenSSH les demande. Il ne passe aucune liste de services à redémarrer et utilise `-SkipTagsConfiguration` pour ne pas modifier la configuration systemd. Une fois le test terminé, ouvrir :

```text
http://192.168.50.1:8080/
```

Pour arrêter uniquement le dashboard de test, sans toucher à `delestage.service` :

```powershell
& "$env:USERPROFILE\Downloads\Test-Delestage-Dashboard.ps1" -Action Stop
```

Les tags et la session de simulation de ce test utilisent des fichiers séparés dans `/tmp`. Le dashboard lit l'état et les traces existants sans les modifier. Ce test ne met pas en route la simulation réelle et ne valide pas PAM ; ces validations restent nécessaires avant tout usage sur les vraies bornes.

## Vérification PAM des tags

La gestion des tags exige que PAM puisse authentifier le compte Linux `delestage`. Tester cette capacité avant d'utiliser les formulaires, sans inscrire le mot de passe dans une commande :

```powershell
ssh delestage@192.168.50.1 'cd /opt/delestage && python3 -c "import getpass,pam_auth; print(pam_auth.authenticate(getpass.getpass()))"'
```

Le résultat attendu est `True`. Le dashboard n'enregistre ni ne journalise le mot de passe. Les tags sont ajoutés ou supprimés depuis l'onglet **Tags NFC**, avec le mot de passe du compte `delestage`.

## Tests et simulation

Depuis la racine du dépôt, dans un environnement de développement Python 3 :

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -v
```

Ne lancez pas cette installation sur le NanoPi isolé ; vérifiez simplement que sa version de `pymodbus` est compatible avec `3.8.6`.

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

## Mode simulation et session technicien

L'onglet **Mode simulation** demande le mot de passe du compte Linux `delestage`. Le bouton **Télécharger le pack** authentifie le technicien puis télécharge directement le fichier unique `Delestage-Simulation.bat`. Le mot de passe est vérifié sur le NanoPi, transmis dans le corps d'une requête JSON et jamais journalisé ou enregistré.

Le technicien double-clique ensuite sur **`Delestage-Simulation.bat`**. Le lanceur extrait le pack Python dans `%TEMP%\Delestage-Simulation.pyw`, puis utilise `pyw` ou `pythonw` pour ouvrir la GUI sans terminal, avec des solutions de repli sur `py` ou `python`. L'ouverture de la GUI envoie automatiquement la demande de démarrage ; le dashboard ne passe à `SIMULATION` qu'après confirmation du NanoPi. Ce fonctionnement ne dépend pas de l'association Windows des fichiers `.py`. Python 3 avec Tkinter doit être installé sur le PC.

Le pack contient la GUI Tkinter, l'agent de session, la photo Go-e Core et un jeton d'enregistrement à usage unique. Il est autonome : aucun second fichier n'est nécessaire sur le PC. Les représentations de borne utilisent la photo avec 24 LED positionnées sur l'anneau blanc. Par défaut, le PC contacte `192.168.50.1` sur le port du dashboard ; le NanoPi apprend l'IP source du PC à chaque connexion, sans IP fixe à préconfigurer. Seule une session est acceptée à la fois. Un second pack reçoit une réponse `409` tant que la session active ou la reprise n'est pas terminée.

Pour une session distante via Tailscale, définir sur `dashboard.service` `DELESTAGE_SIMULATION_HOST` avec l'adresse que le PC doit utiliser (par exemple l'adresse Tailscale du Raspberry Pi qui relaie le dashboard), et éventuellement `DELESTAGE_SIMULATION_PORT`. Cette adresse est intégrée au pack lors de son téléchargement ; sans cette variable, le comportement local reste inchangé. Télécharger à nouveau le pack après avoir configuré l'adresse. La demande de démarrage transporte immédiatement les mesures du PC, sans attendre le premier heartbeat, ce qui évite une attente inutile lorsque la latence réseau est élevée.

Le PC envoie un heartbeat chaque seconde pendant la simulation, et le contrôleur publie les mesures simulées à la même cadence. Pendant 120 secondes après le dernier heartbeat, la session peut reprendre ; après ce délai, elle passe en reprise de production. Le PC ne peut pas se déclarer lui-même `ACTIVE` : seule la confirmation du contrôleur NanoPi fait passer la session à `ACTIVE`. Celui-ci met OFF et vérifie uniquement les bornes Go-E détectées depuis son dernier démarrage ; une borne jamais détectée est ignorée pour cette activation. Cette mémoire est stockée dans `/dev/shm` : elle survit au redémarrage du contrôleur, mais est effacée au redémarrage du NanoPi. Les marqueurs de détection sont exclus de la sauvegarde de déploiement.

Dans la GUI V4, le bloc **Communs** ne contient qu'un curseur **PAC + PV + Batterie (pour pompe à chaleur)**, appliqué aux trois phases ; les charges des appartements A/B sont ensuite ajoutées à l'introduction de base. Les appartements A/B conservent trois curseurs par phase, avec une charte sombre proche du dashboard. Pour chaque appartement, un bouton radio unique permet de choisir entre absence de voiture, voiture compatible triphasé, voiture monophasé uniquement et voiture branchée en pause. Les curseurs **Demande voiture Go-e** (16 A par défaut, avec « Pas de voiture branchée » sélectionné au lancement) et **Demande Keba** sont indépendants. La case Keba active ajoute sa consommation aux trois phases des sliders de l'appartement B pour former la mesure `appt_b` envoyée ; l'état `keba_b` n'est jamais transmis au NanoPi. La GUI s'ouvre maximisée sous Windows, sans couvrir la barre des tâches, avec un bandeau de titre sombre ; le bouton de restauration reste disponible. Le bouton **+1 minute** est placé dans la barre supérieure du GUI pour rester visible. Le bouton **Quitter** ou la croix rouge envoient immédiatement la commande d'arrêt au NanoPi, sans attendre l'expiration du heartbeat. Les cartes de bornes ont un fond uniforme, affichent la photo Go-e entière avec le tableau **Limite automate / Mesuré / Demande VE** à gauche et la photo à droite, sans coupe verticale. Le statut et le mode restent sous la photo, sans répétition de la puissance, et les survols des boutons radio et de la case Keba utilisent un bleu sombre légèrement plus clair que le fond pour conserver un texte lisible.

Le GUI lit `/api/data` sur le NanoPi pour afficher la consigne NanoPi, les courants délivrés par phase, les LED, le mode et la puissance des bornes. Il ne fabrique pas de consigne ou d'état de borne local : les curseurs restent des demandes véhicule, tandis que le NanoPi reste la source de la vue des bornes. L'API Go-e expose `acu` (courant actuellement autorisé) et `amp` (consigne PWM demandée) ; ces valeurs sont affichées séparément des courants mesurés par Modbus. `acu` ne doit pas être assimilé au maximum propre de la voiture sans validation sur le véhicule.

Le contrôleur lit la session partagée et ne publie `SIMULATION` qu'après avoir reçu des mesures valides du PC et après avoir écrit et relu l'état Off de chaque borne Go-E détectée depuis le dernier démarrage, avec des courants proches de zéro. Les bornes jamais détectées ne bloquent pas l'activation ; les mesures de l'onduleur et du Go-E Controller ne sont pas exigées pour cette confirmation. Pendant la session confirmée, les mesures SolarEdge/Controller et les mesures réelles des bornes sont ignorées pour le contrôle ; le moteur utilise la charge utile du GUI et ne lui envoie aucune consigne de production. Leur lecture séparée toutes les 5 secondes alimente la vue `affichage état réel` du schéma et les cartes de santé du bas, sans écrire sur les équipements. Une demande de courant véhicule limite le courant simulé délivré sans modifier la consigne de l'automate. Le mode « monophasé uniquement » impose A sur L2 et B sur L3. Le mode « compatible triphasé » privilégie le triphasé mais autorise le repli monophasé lorsque les limites l’exigent, puis peut revenir au triphasé si la marge redevient disponible ; ces choix sont appliqués pendant la génération des candidats de montée. Le retour du monophasé vers le triphasé est subordonné à un cooldown individuel de 180 secondes par borne. Tout nouvel événement qui rend le triphasé impossible pour une borne redémarre uniquement son cooldown ; un événement concernant l’autre borne ne le réinitialise pas. Le bouton **+1 minute** de la GUI permet de tester ces temporisations en avançant de 60 secondes l’horloge de simulation.

À la demande d'arrêt volontaire, le contrôleur entame immédiatement la reprise et vérifie de nouveau les équipements et la fraîcheur/cohérence des mesures avant de republier `ACTIF`. En cas de perte du heartbeat, le délai de grâce de 120 secondes est conservé avant cette vérification. Chaque borne est réarmée individuellement seulement après une relecture Off ; une borne injoignable reste inhibée avec une estimation conservative sans bloquer l'autre borne. Un redémarrage du contrôleur pendant une session active impose une nouvelle vérification Off avant de confirmer `ACTIVE`.

**Validation restante :** les tests logiciel couvrent ces transitions avec de faux équipements Modbus. La GUI Tkinter, les animations, la mise Off effective des vraies bornes et la reprise sur le NanoPi doivent encore être validées sur banc d'essai avant utilisation sur l'installation réelle. Le moteur ACTIF n'utilise pas encore `acu` comme limite de consigne : la modélisation de la demande véhicule par phase reste à valider et à implémenter séparément.

Le pack ne contient ni mot de passe ni dépendance Python externe. Il utilise uniquement la bibliothèque standard et Tkinter. Les commandes partent du GUI vers le NanoPi ; les animations et les puissances des bornes dans sa GUI reflètent le dernier état publié par le NanoPi, sans commande directe vers les vraies bornes.

Pour exécuter le pack sur un PC Windows avec Python 3 et Tkinter, double-cliquez simplement sur `Delestage-Simulation.bat`. Si vous souhaitez lancer manuellement le fichier Python déjà extrait, vous pouvez utiliser :

```powershell
pyw -3 "$env:TEMP\Delestage-Simulation.pyw"
```
