"""
Mode « iCloud direct » de Tri Photos.

Rien n'est téléchargé en entier : l'outil lit la liste de la photothèque iCloud,
ne récupère que les petites miniatures (quelques dizaines de Ko chacune) pour
l'analyse, et diffuse la version 720p d'une vidéo seulement quand tu la regardes.

Supprimer = envoyer dans « Supprimés récemment » d'iCloud (récupérable 30 jours),
exactement comme sur icloud.com.
"""
import getpass
import hashlib
import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from flask import Response, request, send_file
from PIL import Image

from tri_photos import Library, _image_metrics

SESSION_DIR = Path.home() / '.tri-photos' / 'session-icloud'
EXT_BY_UTI = {
    'public.heic': '.heic', 'public.heif': '.heif', 'public.jpeg': '.jpg', 'public.png': '.png',
    'com.apple.quicktime-movie': '.mov', 'public.mpeg-4': '.mp4', 'com.apple.m4v-video': '.m4v',
    'com.compuserve.gif': '.gif', 'org.webmproject.webp': '.webp',
}


# --------------------------------------------------------------------------
# Connexion (dans le terminal, avant d'ouvrir l'interface)
# --------------------------------------------------------------------------

def login(email=None):
    try:
        from pyicloud import PyiCloudService
        from pyicloud import exceptions as ex
    except ImportError:
        raise SystemExit("Il manque le module pyicloud. Lance : pip install -r requirements.txt")

    print("\n=== Connexion à iCloud ===")
    print("Ton mot de passe sert uniquement à te connecter à Apple depuis ce PC ; il n'est pas enregistré.\n")
    email = email or input("Identifiant Apple (adresse e-mail) : ").strip()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    password = getpass.getpass("Mot de passe Apple (rien ne s'affiche quand tu tapes, c'est normal) : ")
    try:
        api = PyiCloudService(email, password, cookie_directory=str(SESSION_DIR))
    except ex.PyiCloudFailedLoginException as e:
        raise SystemExit(f"\nConnexion refusée par Apple : identifiant ou mot de passe incorrect ({e}).")
    except ex.PyiCloudException as e:
        raise SystemExit(f"\nConnexion impossible : {e}")

    if api.requires_2fa:
        print("\nApple demande un code de validation (double authentification).")
        try:
            if not api.request_2fa_code():
                raise SystemExit("Ce compte demande une clé de sécurité physique : non géré par l'outil.")
            notice = getattr(api, 'two_factor_delivery_notice', None)
            print(notice or "Un code a été envoyé sur ton iPhone / tes appareils Apple.")
        except ex.PyiCloudAPIResponseException:
            print("Si ton iPhone affiche déjà un code, tape-le ci-dessous.")
            api.use_existing_trusted_device_code()
        for attempt in range(3):
            code = input("Code à 6 chiffres : ").strip().replace(' ', '')
            try:
                if api.validate_2fa_code(code):
                    break
            except ex.PyiCloudTrustedDeviceChallengeRequiredException:
                print("Ce code a expiré, un nouveau a été demandé.")
                api.request_2fa_code()
                continue
            print("Code refusé." + (" Réessaie." if attempt < 2 else ""))
        else:
            raise SystemExit("Trop d'essais. Relance l'outil.")
        if not api.is_trusted_session:
            api.trust_session()   # évite de redemander le code pendant quelques semaines
    elif api.requires_2sa:
        raise SystemExit("Ce compte utilise l'ancienne « validation en deux étapes » : non gérée par l'outil.")

    try:
        api.photos  # noqa : vérifie que Photos iCloud est accessible
    except ex.PyiCloudServiceNotActivatedException as e:
        raise SystemExit(
            "\nPhotos iCloud n'est pas accessible depuis le web.\n"
            "Si la « Protection avancée des données » est activée : sur l'iPhone, Réglages > [ton nom] > iCloud >"
            " active « Accéder aux données iCloud sur le Web », puis relance.\n" + str(e))
    print("Connecté !\n")
    return api, email


# --------------------------------------------------------------------------
# Bibliothèque iCloud
# --------------------------------------------------------------------------

def _field(record, name):
    from pyicloud.services.photos.mappers import record_field_value
    try:
        return record_field_value(record, name)
    except Exception:
        return None


def _thumb_analysis(data, thumb_path):
    img = Image.open(io.BytesIO(data)).convert('RGB')
    img.thumbnail((1024, 1024))
    return _image_metrics(img, thumb_path)


class ICloudLibrary(Library):
    mode = 'icloud'

    def __init__(self, api, email, **kw):
        self.api = api
        self.email = email
        self.api_lock = threading.Lock()   # la session pyicloud n'aime pas les appels simultanés
        self.assets = {}
        self.http = None
        key = 'icloud:' + email.lower()
        data_dir = Path.home() / '.tri-photos' / ('icloud-' + hashlib.sha1(key.encode()).hexdigest()[:12])
        super().__init__(None, data_dir=data_dir, **kw)

    def label(self):
        return f'iCloud ({self.email})'

    # -- téléchargement léger --------------------------------------------------
    def _make_http(self):
        """Session HTTP séparée (mêmes cookies) pour télécharger miniatures et vidéos en parallèle
        sans abîmer la session de connexion."""
        import requests
        s = requests.Session()
        s.headers.update({k: v for k, v in self.api.session.headers.items()
                          if k.lower() in ('user-agent', 'origin', 'referer')})
        for c in self.api.session.cookies:
            s.cookies.set_cookie(c)
        adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
        s.mount('https://', adapter)
        return s

    def _asset(self, asset_id, refresh=False):
        a = self.assets.get(asset_id)
        if a is None or refresh:
            with self.api_lock:
                a = self.api.photos.all.get(asset_id)
            if a is not None:
                self.assets[asset_id] = a
        return a

    def _url(self, asset, kind, versions):
        for v in versions:
            try:
                url = asset.download_url(v)
            except Exception:
                url = None
            if url:
                return url, v
        return None, None

    def _get_bytes(self, asset_id, versions):
        for attempt in (0, 1):
            asset = self._asset(asset_id, refresh=attempt == 1)
            if asset is None:
                return None
            url, v = self._url(asset, None, versions)
            if not url:
                return None
            try:
                r = self.http.get(url, timeout=60)
                if r.status_code == 200 and r.content:
                    return r.content
            except Exception:
                pass
            # Repli : téléchargement par pyicloud lui-même (un à la fois).
            try:
                with self.api_lock:
                    data = asset.download(v)
                if data:
                    return data
            except Exception:
                pass
        return None

    # -- scan ------------------------------------------------------------------
    def _scan(self):
        self.http = self._make_http()
        self.progress.update(phase='listing', message='Lecture de la photothèque iCloud…', done=0, total=0)
        found = {}
        album = self._wait_for_library()
        it = iter(album)
        while True:
            with self.api_lock:
                try:
                    a = next(it)
                except StopIteration:
                    break
            self.assets[a.id] = a
            try:
                found[a.id] = self._describe(a)
            except Exception as e:
                print('Fichier ignoré :', a.id, e)
            if len(found) % 200 == 0:
                self.progress['message'] = f'Lecture de la photothèque iCloud… {len(found)} éléments'

        self.progress['message'] = "Recherche des captures d'écran…"
        screenshots = set()
        try:
            with self.api_lock:
                albums = self.api.photos.albums
                sc = albums.find('Screenshots') if hasattr(albums, 'find') else albums['Screenshots']
                if sc is not None:
                    screenshots = {a.id for a in sc}
        except Exception as e:
            print("Album « Screenshots » illisible :", e)

        with self.lock:
            existing = {r['rel']: r for r in self.db.execute('SELECT id, rel, status, analyzed FROM files')}
            for rel, r in existing.items():
                if rel not in found and r['status'] != 'moved':
                    self.db.execute('DELETE FROM files WHERE id=?', (r['id'],))
            for aid, d in found.items():
                vals = (d['name'], d['kind'], d['ext'], d['size'], d['taken'], d['width'], d['height'],
                        d['duration'], d['fingerprint'], 1 if aid in screenshots else 0, d['live'])
                if aid in existing:
                    self.db.execute('''UPDATE files SET name=?, kind=?, ext=?, size=?, taken=?, width=?, height=?,
                        duration=?, sha=?, screenshot=?, live=? WHERE rel=?''', (*vals, aid))
                else:
                    self.db.execute('''INSERT INTO files(name, kind, ext, size, taken, width, height, duration,
                        sha, screenshot, live, rel, mtime, make) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,NULL)''',
                                    (*vals, aid))
            self.db.commit()
            todo = [(r['id'], r['rel'], r['kind']) for r in self.db.execute(
                "SELECT id, rel, kind FROM files WHERE analyzed=0 AND COALESCE(status,'')!='moved'")]

        total = len(todo)
        self.progress.update(phase='analyzing', done=0, total=total,
                             message=f'Téléchargement des miniatures : {total} (aucune photo en taille réelle)')
        if total:
            started = time.time()
            with ThreadPoolExecutor(8) as ex:
                futures = [ex.submit(self._analyze_one, *t) for t in todo]
                batch = []
                for i, fut in enumerate(as_completed(futures), 1):
                    batch.append(fut.result())
                    if len(batch) >= 50 or i == total:
                        with self.lock:
                            for res in batch:
                                self.db.execute('''UPDATE files SET analyzed=1, blur=?, bright=?, phash=?, error=?
                                    WHERE id=?''', (res.get('blur'), res.get('bright'), res.get('phash'),
                                                    res.get('error'), res['id']))
                            self.db.commit()
                        batch = []
                    rest = (time.time() - started) / i * (total - i)
                    self.progress.update(done=i, message=(
                        f'Miniatures : {i} / {total} — reste environ {int(rest // 60)} min {int(rest % 60)} s'))

        self.progress.update(phase='grouping', message='Recherche des doublons et des rafales…')
        self.compute_groups()
        n = self.q("SELECT COUNT(*) FROM files WHERE COALESCE(status,'')!='moved'")[0][0]
        self.progress.update(phase='ready', message=f'Analyse terminée : {n} éléments dans iCloud.')

    def _wait_for_library(self):
        """La première fois qu'une photothèque est lue depuis le web, Apple doit l'« indexer » :
        de quelques minutes à quelques heures pour une grosse photothèque. On patiente et on réessaie."""
        start, attempt = time.time(), 0
        while True:
            try:
                with self.api_lock:
                    return self.api.photos.all
            except Exception as e:
                if 'index' not in str(e).lower():
                    raise
            attempt += 1
            waited = int((time.time() - start) // 60)
            for left in range(120, 0, -1):
                self.progress.update(phase='waiting', done=0, total=0, message=(
                    "Apple prépare ta photothèque pour l'accès depuis le PC (normal la première fois ; "
                    "de quelques minutes à quelques heures pour une grosse photothèque). "
                    f"Attente depuis {waited} min — nouvel essai dans {left} s. Laisse l'outil ouvert."))
                time.sleep(1)

    def _describe(self, a):
        kind = 'video' if a.item_type == 'movie' else 'photo'
        name = a.filename or a.id
        ext = os.path.splitext(name)[1].lower()
        if not ext:
            ext = EXT_BY_UTI.get(_field(a.master_record, 'resOriginalFileType') or '', '')
        w, h = a.dimensions
        try:
            taken = a.asset_date.timestamp()
        except Exception:
            taken = None
        dur = _field(a.asset_record, 'duration') or _field(a.master_record, 'duration')
        try:
            dur = float(dur) if dur is not None else None
        except (TypeError, ValueError):
            dur = None
        fp = _field(a.master_record, 'resOriginalFingerprint')
        return {'name': name, 'kind': kind, 'ext': ext, 'size': a.size or 0, 'taken': taken,
                'width': w, 'height': h, 'duration': dur, 'fingerprint': fp,
                'live': 1 if a.is_live_photo else 0}

    def _analyze_one(self, fid, asset_id, kind):
        out = {'id': fid}
        thumb = str(self.thumbs / f'{fid}.jpg')
        versions = ('thumb_image', 'medium_image') if kind == 'video' else ('thumb', 'medium')
        try:
            data = self._get_bytes(asset_id, versions)
            if not data:
                raise RuntimeError('miniature indisponible')
            m = _thumb_analysis(data, thumb)
            out.update(m)
            if kind == 'video':
                out['blur'] = None   # la netteté d'une vignette de vidéo ne veut rien dire
        except Exception as e:
            out['error'] = f'{type(e).__name__}: {e}'[:300]
        return out

    # -- vidéos : version légère + préchargement ----------------------------------
    CACHE_MAX = 3 * 1024 ** 3   # 3 Go de vidéos préchargées au maximum

    def _cache_path(self, fid):
        d = self.data / 'videos'
        d.mkdir(exist_ok=True)
        return d / f'{fid}.mp4'

    def prefetch(self, ids):
        """Télécharge en fond la version légère des prochaines vidéos du swipe."""
        if not hasattr(self, '_prefetcher'):
            self._prefetcher = ThreadPoolExecutor(2)
            self._prefetching = set()
        for fid in ids:
            rows = self.q("SELECT id, rel, kind FROM files WHERE id=?", (fid,))
            if not rows or rows[0]['kind'] != 'video' or fid in self._prefetching \
                    or self._cache_path(fid).exists():
                continue
            self._prefetching.add(fid)
            self._prefetcher.submit(self._download_video, fid, rows[0]['rel'])

    def _download_video(self, fid, asset_id):
        dst = self._cache_path(fid)
        tmp = dst.with_suffix('.part')
        try:
            for attempt in (0, 1):
                asset = self._asset(asset_id, refresh=attempt == 1)
                url, _ = self._url(asset, 'video', ('thumb', 'medium')) if asset else (None, None)
                if not url:
                    return
                try:
                    with self.http.get(url, stream=True, timeout=120) as up:
                        if up.status_code != 200:
                            continue
                        with open(tmp, 'wb') as f:
                            for chunk in up.iter_content(1024 * 1024):
                                f.write(chunk)
                    os.replace(tmp, dst)
                    self._trim_cache()
                    return
                except Exception:
                    continue
        finally:
            self._prefetching.discard(fid)
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _trim_cache(self):
        files = sorted((self.data / 'videos').glob('*.mp4'), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        while files and total > self.CACHE_MAX:
            p = files.pop(0)
            total -= p.stat().st_size
            p.unlink(missing_ok=True)

    # -- affichage ---------------------------------------------------------------
    def serve_media(self, r):
        """Photo : version moyenne (JPEG ~1-2 Mo). Vidéo : version légère (préchargée si possible),
        ou 720p avec ?q=hd."""
        hd = request.args.get('q') == 'hd'
        if r['kind'] == 'video':
            cached = self._cache_path(r['id'])
            if not hd and cached.exists():
                return send_file(cached, mimetype='video/mp4', conditional=True)
            versions = ('medium', 'thumb', 'original') if hd else ('thumb', 'medium', 'original')
            mimetype = 'video/mp4'
        else:
            versions = ('medium', 'original') if r['ext'] in ('.jpg', '.jpeg', '.png', '.gif', '.webp') \
                else ('medium',)
            mimetype = None
        rng = request.headers.get('Range')
        for attempt in (0, 1):
            asset = self._asset(r['rel'], refresh=attempt == 1)
            if asset is None:
                break
            url, v = self._url(asset, r['kind'], versions)
            if not url:
                break
            try:
                up = self.http.get(url, headers={'Range': rng} if rng else {}, stream=True, timeout=60)
            except Exception:
                continue
            if up.status_code not in (200, 206):
                up.close()
                continue
            headers = {h: up.headers[h] for h in ('Content-Length', 'Content-Range', 'Accept-Ranges')
                       if h in up.headers}
            mt = mimetype or up.headers.get('Content-Type', 'image/jpeg')
            if r['kind'] == 'video' and v == 'original' and r['ext'] == '.mov':
                mt = 'video/mp4'
            return Response(up.iter_content(256 * 1024), status=up.status_code, headers=headers, mimetype=mt)
        p = self.thumbs / f"{r['id']}.jpg"
        if p.exists() and r['kind'] == 'photo':
            return send_file(p, mimetype='image/jpeg')
        return 'indisponible', 404

    def open_external(self, r):
        return False   # rien à ouvrir en local : tout est sur iCloud

    # -- suppression ---------------------------------------------------------------
    def apply_trash(self):
        rows = self.q("SELECT * FROM files WHERE status='trash'")
        done, size, errors = 0, 0, []
        self.progress.update(phase='deleting', done=0, total=len(rows),
                             message=f'Suppression sur iCloud : 0 / {len(rows)}')
        for i, r in enumerate(rows, 1):
            ok = False
            for attempt in (0, 1):
                asset = self._asset(r['rel'], refresh=attempt == 1)
                if asset is None:
                    break
                try:
                    with self.api_lock:
                        ok = asset.delete()
                except Exception as e:
                    if attempt == 1:
                        errors.append(f"{r['name']} : {e}")
                if ok:
                    break
            if ok:
                with self.lock:
                    self.db.execute("UPDATE files SET status='moved' WHERE id=?", (r['id'],))
                    self.db.commit()
                self.assets.pop(r['rel'], None)
                done += 1
                size += r['size'] or 0
            elif len(errors) < 50 and not any(e.startswith(f"{r['name']} :") for e in errors):
                errors.append(f"{r['name']} : refusé par iCloud")
            self.progress.update(done=i, message=f'Suppression sur iCloud : {i} / {len(rows)}')
        self.progress.update(phase='ready', message=(
            f'{done} éléments envoyés dans « Supprimés récemment » sur iCloud.'))
        self.compute_groups()
        return {'moved': done, 'size': size, 'errors': errors[:50]}

    def restore(self, ids):
        return {'restored': 0, 'errors': [
            "Pour récupérer un élément supprimé : app Photos de l'iPhone (ou icloud.com/photos) > "
            "album « Supprimés récemment » > Récupérer. Il y reste 30 jours."]}
