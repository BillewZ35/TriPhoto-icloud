# 📷 Tri Photos

Un outil **100 % local** (rien n'est envoyé sur Internet) pour trier une grosse photothèque iCloud,
sur Windows ou Linux. Il s'ouvre dans ton navigateur.

- **Analyse automatique** : doublons exacts, rafales / photos quasi identiques, photos floues,
  trop sombres, captures d'écran, images reçues (WhatsApp, Internet…), petites images.
- **Vidéos triées par poids** : les plus lourdes d'abord (idéal pour les vidéos de la salle).
- **Mode swipe** : ← jeter, → garder, à la souris, au clavier ou au doigt. Les vidéos se lancent
  toutes seules, et tu peux accélérer en 2× ou 4× (touche `S`).
- **Doublons et rafales par groupes** : la meilleure version est pré-cochée. Un clic suffit pour valider toute la page.
- **Live Photos** : la petite vidéo reste attachée à sa photo et part ou reste avec elle.
- **Rien n'est supprimé** : les fichiers jetés sont *déplacés* dans le dossier `_A_SUPPRIMER`
  (dans ton dossier photos). Tu peux encore les restaurer depuis l'appli. Tu supprimes ce dossier
  toi-même quand tu es sûr.
- Tu peux t'arrêter quand tu veux : tes choix sont enregistrés. Au relancement, seuls les nouveaux
  fichiers sont analysés.

---

## Étape 1 — Récupérer tes photos iCloud sur le PC

L'outil travaille sur un **dossier de ton ordinateur**. Pour y mettre tes photos iCloud, utilise **icloudpd**,
un outil gratuit qui télécharge toute la photothèque, y compris les originaux et les vidéos.

1. Installe Python : https://www.python.org/downloads/ (sous Windows, coche **« Add python.exe to PATH »**).
2. Dans un terminal (Windows : touche Windows, tape `cmd`) :

   ```
   pip install icloudpd
   icloudpd --directory "D:\Photos iCloud" --username ton.adresse@icloud.com --folder-structure {:%Y/%m}
   ```

   Il te demande ton mot de passe Apple et le code de double authentification.
   Pour 100 Go, compte quelques heures. Si ça coupe, relance la même commande : il reprend là où il s'était arrêté.

> ⚠️ N'utilise **pas** le dossier de l'appli « iCloud pour Windows » : ce dossier est synchronisé, donc
> déplacer ou supprimer dedans touche aussi ton iCloud. Travaille sur la copie téléchargée par icloudpd.

## Étape 2 — Lancer Tri Photos

- **Windows** : double-clique sur `lancer-windows.bat`.
- **Linux** : `./lancer-linux.sh`

Au premier lancement, il installe ce qu'il faut (quelques minutes), puis te demande de choisir ton dossier
de photos. Tu peux aussi le donner directement : `lancer-windows.bat "D:\Photos iCloud"`.

Le navigateur s'ouvre sur http://127.0.0.1:8765. L'analyse tourne en fond. Compte environ 20 à 60 minutes
pour 100 Go selon ton PC. Tu peux commencer à trier pendant ce temps.

## Étape 3 — Trier (l'ordre conseillé)

1. **Doublons exacts** → « Valider les groupes de cette page ». Gain de place immédiat et sans risque.
2. **Vidéos** → mode swipe. Ce sont les plus lourdes, donc c'est là que tu libères le plus.
   `S` accélère (2×, 4×), `M` met le son.
3. **Rafales / similaires** → vérifie vite que la photo gardée (en vert) te va, puis valide.
4. **Captures d'écran**, **Images reçues**, **Floues**, **Trop sombres** → mode swipe.
5. **À supprimer** → vérifie, puis « Déplacer dans _A_SUPPRIMER ».

| Touche | Action |
|---|---|
| `→` ou glisser à droite | garder |
| `←` ou glisser à gauche | jeter |
| `↑` | passer (décider plus tard) |
| `Retour arrière` | annuler la dernière décision |
| `Espace` | pause vidéo |
| `S` / `M` | vitesse / son de la vidéo |
| `O` | ouvrir le fichier avec le lecteur du PC |
| `Échap` | fermer |

## Étape 4 — Libérer de la place sur iCloud

Le tri se fait sur la copie locale. Pour libérer iCloud ensuite, la méthode la plus simple et la plus sûre :

1. Copie ton dossier trié (sans `_A_SUPPRIMER`) sur un **disque externe**. Idéalement, fais une deuxième copie ailleurs.
2. Vérifie que la copie s'ouvre bien.
3. Sur iCloud, supprime ce qui est sauvegardé. Par exemple, garde seulement la dernière année :
   `icloudpd ... --keep-icloud-recent-days 365` supprime d'iCloud tout ce qui a plus de 365 jours **après l'avoir téléchargé**.
   Sinon, supprime à la main depuis l'iPhone ou icloud.com.
4. Vide l'album **« Supprimés récemment »** sur iCloud, sinon la place n'est libérée qu'après 30 jours.

## Réglages (optionnel)

```
python tri_photos.py "D:\Photos" --seuil-flou 80      # attrape plus de photos floues (défaut 40)
python tri_photos.py "D:\Photos" --similarite 5       # rafales plus strictes (défaut 8)
python tri_photos.py "D:\Photos" --seuil-sombre 30    # plus de photos « sombres » (défaut 22)
python tri_photos.py "D:\Photos" --coeurs 2           # utilise moins de processeur pendant l'analyse
```

## Bon à savoir

- Certaines vidéos d'iPhone sont en HEVC. Chrome et Edge les lisent sur la plupart des PC récents.
  Sinon, l'appli te propose de l'ouvrir avec le lecteur de l'ordinateur (touche `O`).
- La détection « floue » se trompe parfois sur les portraits avec arrière-plan flou ou les photos de ciel :
  c'est pour ça que c'est toi qui décides.
- L'index et les miniatures sont dans le dossier caché `.tri-photos` de ton dossier photos. Tu peux le supprimer à la fin.
