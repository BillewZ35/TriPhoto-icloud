# 📷 Tri Photos

Un outil pour trier une grosse photothèque iCloud depuis ton PC, sur Windows ou Linux.
Il s'ouvre dans ton navigateur.

- **Mode iCloud direct (recommandé)** : rien n'est téléchargé en entier. L'outil lit la liste de ta photothèque,
  récupère seulement les **miniatures** (quelques centaines de Mo pour 10 000 photos, au lieu de centaines de Go),
  et diffuse une vidéo en 720p seulement quand tu la regardes.
- **Analyse automatique** : doublons exacts, rafales / photos quasi identiques, photos floues,
  trop sombres, captures d'écran, images reçues (WhatsApp, Internet…), petites images.
- **Vidéos triées par poids** : les plus lourdes d'abord (idéal pour les vidéos de la salle).
- **Mode swipe** : ← jeter, → garder, à la souris, au clavier ou au doigt. Les vidéos se lancent
  toutes seules, et tu peux accélérer en 2× ou 4× (touche `S`).
- **Tout jeter / tout garder d'un coup** : dans chaque catégorie (captures d'écran, images reçues…),
  un bouton marque tout en une fois, avec un bouton « Annuler » juste après.
- **Vidéos rapides** : la vignette s'affiche tout de suite, la vidéo se lit en version légère, et les
  3 suivantes se préchargent pendant que tu regardes (touche `H` pour passer en 720p).
- **Doublons et rafales par groupes** : la meilleure version est pré-cochée. Un clic suffit pour valider toute la page.
- **Rien n'est supprimé sans ton feu vert** : tu marques, tu vérifies la liste « À supprimer », puis tu cliques
  sur « Supprimer sur iCloud ». Les éléments vont dans l'album **« Supprimés récemment »** d'iCloud,
  où ils restent récupérables 30 jours, exactement comme une suppression sur l'iPhone.
- Tu peux t'arrêter quand tu veux : tes choix sont enregistrés. Au relancement, seules les nouvelles
  photos sont analysées.

---

## Étape 1 — Installer

1. Installe Python 3.10 ou plus récent : https://www.python.org/downloads/ (sous Windows, coche **« Add python.exe to PATH »**).
   Sous Debian/Ubuntu : `sudo apt install python3 python3-venv`.
2. Télécharge ce dépôt (bouton vert **Code** → **Download ZIP**) et décompresse-le.

## Étape 2 — Lancer

- **Windows** : double-clique sur `lancer-windows.bat`.
- **Linux** : `./lancer-linux.sh`

Au premier lancement, il installe ce qu'il faut (quelques minutes). Ensuite, il te demande :

```
  1. Trier directement sur iCloud (recommandé)
  2. Trier un dossier de photos déjà téléchargées sur ce PC
```

Choisis **1**. Il te demande alors ton identifiant Apple, ton mot de passe, puis le code à 6 chiffres
qui s'affiche sur ton iPhone. La connexion est mémorisée quelques semaines : tu n'auras pas à retaper
le code à chaque fois. Ton mot de passe n'est pas enregistré, et rien ne passe par un autre serveur
que ceux d'Apple.

Le navigateur s'ouvre sur http://127.0.0.1:8765. La lecture de la photothèque puis le téléchargement
des miniatures prennent environ 10 à 30 minutes pour 10 000 éléments. Tu peux commencer à trier pendant ce temps.

> Si la **Protection avancée des données** est activée sur ton compte, active d'abord sur l'iPhone :
> Réglages → [ton nom] → iCloud → **Accéder aux données iCloud sur le Web**.

> ⚠️ N'utilise **pas** le mode 2 sur le dossier de l'appli « iCloud pour Windows » (`iCloudPhotos`) :
> l'outil refuse, car ça téléchargerait toute la photothèque et modifierait ton iCloud. Le mode 2 sert
> pour un dossier de photos déjà copiées sur le PC ou un disque externe.

## Étape 3 — Trier (l'ordre conseillé)

1. **Doublons exacts** → « Valider les groupes de cette page ». Gain de place immédiat et sans risque.
2. **Vidéos** → mode swipe. Ce sont les plus lourdes, donc c'est là que tu libères le plus.
   `S` accélère (2×, 4×), `M` met le son.
3. **Rafales / similaires** → vérifie vite que la photo gardée (en vert) te va, puis valide.
4. **Captures d'écran**, **Images reçues**, **Floues**, **Trop sombres** → mode swipe.
5. **À supprimer** → vérifie, puis « Supprimer sur iCloud » (en mode 2 : « Déplacer dans _A_SUPPRIMER »).

| Touche | Action |
|---|---|
| `→` ou glisser à droite | garder |
| `←` ou glisser à gauche | jeter |
| `↑` | passer (décider plus tard) |
| `Retour arrière` | annuler la dernière décision |
| `Espace` | pause vidéo |
| `S` / `M` | vitesse / son de la vidéo |
| `H` | qualité vidéo : légère (rapide) ou 720p (mode iCloud) |
| `O` | ouvrir le fichier avec le lecteur du PC |
| `Échap` | fermer |

## Étape 4 — Libérer vraiment la place

Les éléments supprimés restent 30 jours dans **« Supprimés récemment »** et comptent encore dans ton stockage.
Pour libérer la place tout de suite : app Photos de l'iPhone → Albums → **Supprimés récemment** → Sélectionner → **Tout supprimer**.

Tant que tu ne l'as pas vidé, tu peux encore récupérer n'importe quel élément depuis cet album.

### En mode 2 (dossier sur le PC)

Les fichiers jetés sont déplacés dans le dossier `_A_SUPPRIMER`, à l'intérieur de ton dossier photos,
et tu peux encore les restaurer depuis l'appli. Tu supprimes ce dossier toi-même quand tu es sûr.

## Réglages (optionnel)

```
python tri_photos.py --icloud --seuil-flou 150         # attrape plus de photos floues (défaut 100 en mode iCloud, 40 en local)
python tri_photos.py "D:\Photos" --similarite 5       # rafales plus strictes (défaut 8)
python tri_photos.py "D:\Photos" --seuil-sombre 30    # plus de photos « sombres » (défaut 22)
python tri_photos.py "D:\Photos" --coeurs 2           # utilise moins de processeur pendant l'analyse
```

## Bon à savoir

- En mode iCloud, les vidéos sont lues dans la version 720p préparée par Apple, que tous les navigateurs savent lire.
- En mode 2, certaines vidéos d'iPhone sont en HEVC. Chrome et Edge les lisent sur la plupart des PC récents.
  Sinon, l'appli te propose de l'ouvrir avec le lecteur de l'ordinateur (touche `O`).
- La détection « floue » se trompe parfois sur les portraits avec arrière-plan flou ou les photos de ciel :
  c'est pour ça que c'est toi qui décides.
- L'index et les miniatures sont dans le dossier `.tri-photos` de ton dossier personnel
  (`C:\Users\<toi>\.tri-photos` sous Windows), jamais dans le dossier photos. Tu peux le supprimer à la fin.
- En mode iCloud, la détection « floue » travaille sur les miniatures : elle est moins précise qu'en local.
