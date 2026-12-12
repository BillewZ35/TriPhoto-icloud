#!/usr/bin/env python3
"""
Tri Photos — trier une grosse photothèque en local (Windows / Linux / macOS).

  python tri_photos.py "D:\\Photos iCloud"

Analyse le dossier (doublons, rafales, photos floues, sombres, captures d'écran,
images reçues, grosses vidéos…) puis ouvre une interface dans le navigateur avec
un mode « swipe » pour décider vite : garder ou jeter.

Rien n'est jamais supprimé : les fichiers « à jeter » sont DÉPLACÉS dans le
sous-dossier _A_SUPPRIMER, que tu vides toi-même quand tu es sûr.
"""
import argparse
import hashlib
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

try:
    from flask import Flask, Response, jsonify, request, send_file
    from PIL import Image, ImageOps
except ImportError:
    print("Il manque des modules. Lance : pip install -r requirements.txt")
    sys.exit(1)

PHOTO_EXT = {'.jpg', '.jpeg', '.png', '.heic', '.heif', '.webp', '.gif',
             '.tif', '.tiff', '.bmp', '.dng'}
VIDEO_EXT = {'.mov', '.mp4', '.m4v', '.avi', '.3gp', '.mkv', '.webm'}
# Formats que le navigateur n'affiche pas : convertis en JPEG à la volée.
CONVERT_EXT = {'.heic', '.heif', '.tif', '.tiff', '.dng', '.bmp'}
TRASH_DIR = '_A_SUPPRIMER'
DATA_DIR = '.tri-photos'
HERE = Path(__file__).resolve().parent


# --------------------------------------------------------------------------
# Analyse d'un fichier (exécutée dans des processus séparés, en parallèle)
# --------------------------------------------------------------------------

def _register_heif():
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass


def _init_worker():
    _register_heif()
    try:
        import cv2
        cv2.setNumThreads(1)
    except ImportError:
        pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _image_metrics(img, thumb_path):
    """img : PIL RGB déjà réduite (~1024 px). Miniature + netteté + luminosité + hash."""
    import numpy as np
    import cv2
    import imagehash
    thumb = img.copy()
    thumb.thumbnail((420, 420))
    thumb.save(thumb_path, 'JPEG', quality=80)
    gray = np.asarray(img.convert('L'))
    return {
        'blur': float(cv2.Laplacian(gray, cv2.CV_64F).var()),
        'bright': float(gray.mean()),
        'phash': str(imagehash.phash(img)),
    }


def _parse_exif_date(s):
    try:
        s = str(s).strip('\x00 ')[:19]
        return time.mktime(time.strptime(s, '%Y:%m:%d %H:%M:%S'))
    except Exception:
        return None


def _analyze_photo(path, thumb_path):
    with Image.open(path) as im:
        exif = im.getexif()
        w, h = im.size
        if exif.get(274) in (5, 6, 7, 8):  # photo pivotée
            w, h = h, w
        make = ' '.join(str(exif.get(t, '')).strip('\x00 ') for t in (271, 272)).strip()
        dt = None
        try:
            dt = exif.get_ifd(0x8769).get(36867)  # DateTimeOriginal
        except Exception:
            pass
        dt = dt or exif.get(306)
        try:
            im.draft('RGB', (1600, 1600))  # accélère beaucoup le décodage JPEG
        except Exception:
            pass
        img = ImageOps.exif_transpose(im).convert('RGB')
    img.thumbnail((1024, 1024))
    res = {'width': w, 'height': h, 'make': make or None,
           'taken': _parse_exif_date(dt) if dt else None}
    res.update(_image_metrics(img, thumb_path))
    return res


def _analyze_video(path, thumb_path):
    import cv2
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError('vidéo illisible')
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    res = {'width': w, 'height': h,
           'duration': (n / fps) if fps > 0 and n > 0 else None}
    target = int(n * 0.3) if n > 2 else 0
    if target:
        cap.set(cv2.CAP_PROP_POS_FRAMES, target)
    ok, frame = cap.read()
    if not ok and target:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        ok, frame = cap.read()
    cap.release()
    if ok:
        fh, fw = frame.shape[:2]
        res['width'], res['height'] = fw, fh
        img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        img.thumbnail((1024, 1024))
        m = _image_metrics(img, thumb_path)
        res['bright'] = m['bright']
        res['phash'] = m['phash']
    return res


def analyze(job):
    fid, path, kind, thumb_path, need_sha = job
    out = {'id': fid}
    try:
        out.update((_analyze_photo if kind == 'photo' else _analyze_video)(path, thumb_path))
    except Exception as e:
        out['error'] = f'{type(e).__name__}: {e}'[:300]
    if need_sha:
        try:
            out['sha'] = sha256_file(path)
        except Exception as e:
            out.setdefault('error', f'{type(e).__name__}: {e}'[:300])
    return out


# --------------------------------------------------------------------------
# Catégories
# --------------------------------------------------------------------------

SCREEN_SQL = ("kind='photo' AND analyzed=1 AND (lower(rel) LIKE '%screenshot%' OR lower(rel) LIKE '%capture d%'"
              " OR (ext='.png' AND COALESCE(make,'')=''))")
RECEIVED_SQL = ("kind='photo' AND analyzed=1 AND COALESCE(make,'')='' AND ext IN ('.jpg','.jpeg','.webp','.gif')"
                " AND lower(rel) NOT LIKE '%screenshot%'")
# Mode iCloud : pas d'EXIF, mais iCloud sait lui-même ce qui est une capture d'écran.
ICLOUD_SCREEN_SQL = "kind='photo' AND screenshot=1"
ICLOUD_RECEIVED_SQL = ("kind='photo' AND COALESCE(screenshot,0)=0 AND ext IN ('.jpg','.jpeg','.png','.webp','.gif')"
                       " AND upper(COALESCE(name,'')) NOT LIKE 'IMG%'")


def default_data_dir(key):
    """Index et miniatures : dans le dossier personnel, JAMAIS dans le dossier photos
    (un dossier synchronisé, comme iCloud pour Windows, enverrait les miniatures dans le cloud)."""
    return Path.home() / '.tri-photos' / hashlib.sha1(str(key).encode('utf-8')).hexdigest()[:12]


def is_synced_icloud_folder(path):
    low = str(path).lower().replace('\\', '/')
    return 'icloudphotos' in low or 'icloud photos' in low or 'icloud drive' in low or 'iclouddrive' in low


def categories(blur_t, dark_t, icloud=False):
    screens, received = (ICLOUD_SCREEN_SQL, ICLOUD_RECEIVED_SQL) if icloud else (SCREEN_SQL, RECEIVED_SQL)
    # (clé, titre, description, filtre SQL, tri SQL, type d'affichage)
    return [
        ('all', 'Tout', 'Toute la photothèque, la plus récente en premier.',
         '1=1', 'taken DESC', 'grid'),
        ('videos', 'Vidéos', "Les plus lourdes d'abord : c'est là que se trouve la place.",
         "kind='video'", 'size DESC', 'grid'),
        ('dup', 'Doublons exacts', "Fichiers strictement identiques. On garde un exemplaire.",
         'dup_group IS NOT NULL', 'dup_group, id', 'groups'),
        ('sim', 'Rafales / similaires', "Photos quasi identiques prises à quelques secondes d'écart. "
         "La meilleure est pré-sélectionnée.", 'sim_group IS NOT NULL', 'sim_group, taken', 'groups'),
        ('blurry', 'Photos floues', 'Les plus floues en premier (attention aux portraits avec fond flou).',
         f"kind='photo' AND blur IS NOT NULL AND blur < {blur_t}", 'blur ASC', 'grid'),
        ('dark', 'Trop sombres', 'Photos quasi noires : poche, objectif caché…',
         f"kind='photo' AND bright IS NOT NULL AND bright < {dark_t}", 'bright ASC', 'grid'),
        ('screens', "Captures d'écran", "Souvent utiles sur le moment, rarement ensuite.",
         screens, 'taken DESC', 'grid'),
        ('received', 'Images reçues', "Sans infos d'appareil photo : WhatsApp, Internet, mèmes…",
         received, 'taken DESC', 'grid'),
        ('small', 'Petites images', 'Moins de 0,4 mégapixel : stickers, miniatures…',
         "kind='photo' AND width IS NOT NULL AND width*height < 400000", 'size ASC', 'grid'),
        ('photos', 'Toutes les photos', 'Les photos, la plus récente en premier.',
         "kind='photo'", 'taken DESC', 'grid'),
        ('trash', 'À supprimer', "Ce que tu as marqué. Rien n'est encore supprimé." if icloud
         else "Ce que tu as marqué. Rien n'est encore déplacé.",
         "status='trash'", 'size DESC', 'trash'),
        ('moved', 'Supprimées sur iCloud' if icloud else 'Déjà déplacées',
         "Envoyées dans « Supprimés récemment » d'iCloud : récupérables 30 jours depuis l'iPhone ou icloud.com."
         if icloud else f'Fichiers déplacés dans {TRASH_DIR}. Tu peux encore les restaurer.',
         "status='moved'", 'size DESC', 'moved'),
    ]


def _phash_dist(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count('1')


# --------------------------------------------------------------------------
# Bibliothèque (index SQLite)
# --------------------------------------------------------------------------

class Library:
    mode = 'local'

    def __init__(self, root, blur_t=40.0, dark_t=22.0, workers=None, sim_threshold=8, sim_window=90,
                 data_dir=None):
        self.root = Path(root).resolve() if root else None
        self.data = Path(data_dir) if data_dir else default_data_dir(self.root)
        self.cloud_only = 0
        self.thumbs = self.data / 'thumbs'
        self.thumbs.mkdir(parents=True, exist_ok=True)
        self.blur_t, self.dark_t = blur_t, dark_t
        self.workers = workers or max(1, (os.cpu_count() or 2) - 1)
        self.sim_threshold, self.sim_window = sim_threshold, sim_window
        self.cats = categories(blur_t, dark_t, icloud=self.mode == 'icloud')
        self.cat_by_key = {c[0]: c for c in self.cats}
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.data / 'index.db'), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.progress = {'phase': 'init', 'done': 0, 'total': 0, 'message': 'Démarrage…'}
        with self.lock:
            self.db.executescript('''
            CREATE TABLE IF NOT EXISTS files(
                id INTEGER PRIMARY KEY, rel TEXT UNIQUE, kind TEXT, ext TEXT,
                size INTEGER, mtime REAL, taken REAL, width INTEGER, height INTEGER,
                duration REAL, blur REAL, bright REAL, phash TEXT, sha TEXT, make TEXT,
                analyzed INTEGER DEFAULT 0, error TEXT, status TEXT, moved_to TEXT,
                live_of INTEGER, dup_group INTEGER, sim_group INTEGER);
            CREATE TABLE IF NOT EXISTS done_groups(gkey TEXT PRIMARY KEY);
            CREATE INDEX IF NOT EXISTS i_status ON files(status);
            CREATE INDEX IF NOT EXISTS i_live ON files(live_of);
            ''')
            cols = {r[1] for r in self.db.execute('PRAGMA table_info(files)')}
            for col, typ in (('name', 'TEXT'), ('screenshot', 'INTEGER'), ('live', 'INTEGER')):
                if col not in cols:
                    self.db.execute(f'ALTER TABLE files ADD COLUMN {col} {typ}')
            self.db.commit()

    # -- utilitaires -------------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def path_of(self, row):
        if row['status'] == 'moved' and row['moved_to']:
            return self.root / row['moved_to']
        return self.root / row['rel']

    def where(self, cat, undecided=False):
        c = self.cat_by_key[cat]
        w = f"({c[3]}) AND live_of IS NULL"
        if cat not in ('trash', 'moved'):
            w += " AND COALESCE(status,'') != 'moved'"
        if undecided:
            w += " AND status IS NULL"
        return w, c[4]

    # -- scan ----------------------------------------------------------------
    def scan(self):
        try:
            self._scan()
        except Exception as e:  # on affiche l'erreur dans l'interface
            import traceback
            traceback.print_exc()
            self.progress.update(phase='error', message=f'Erreur : {e}')

    def _scan(self):
        self.progress.update(phase='listing', message='Recherche des fichiers…', done=0, total=0)
        found = {}
        cloud_only = set()
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames
                           if d not in (DATA_DIR, TRASH_DIR) and not d.startswith('.')]
            for fn in filenames:
                if fn.startswith('._'):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                kind = 'photo' if ext in PHOTO_EXT else 'video' if ext in VIDEO_EXT else None
                if not kind:
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, self.root).replace(os.sep, '/')
                found[rel] = (kind, ext, st.st_size, st.st_mtime)
                # Windows : fichier « disponible en ligne uniquement » (OneDrive, iCloud…).
                # L'ouvrir le téléchargerait : on ne l'analyse pas.
                if getattr(st, 'st_file_attributes', 0) & (0x400000 | 0x40000 | 0x1000):
                    cloud_only.add(rel)
                if len(found) % 500 == 0:
                    self.progress['message'] = f'Recherche des fichiers… {len(found)}'

        with self.lock:
            existing = {r['rel']: r for r in self.db.execute(
                'SELECT id, rel, size, mtime, status FROM files')}
            for rel, r in existing.items():
                if rel not in found and r['status'] != 'moved':
                    self.db.execute('DELETE FROM files WHERE id=?', (r['id'],))
            for rel, (kind, ext, size, mtime) in found.items():
                r = existing.get(rel)
                if r and r['status'] == 'moved':
                    # restauré à la main : on le considère comme nouveau
                    self.db.execute("UPDATE files SET status=NULL, moved_to=NULL WHERE id=?", (r['id'],))
                if r and r['size'] == size and abs((r['mtime'] or 0) - mtime) < 2:
                    continue
                if r:
                    self.db.execute('''UPDATE files SET kind=?, ext=?, size=?, mtime=?, analyzed=0,
                        sha=NULL, error=NULL WHERE id=?''', (kind, ext, size, mtime, r['id']))
                else:
                    self.db.execute('INSERT INTO files(rel, kind, ext, size, mtime, taken) VALUES(?,?,?,?,?,?)',
                                    (rel, kind, ext, size, mtime, mtime))
            self._link_live_photos()
            self.db.commit()

            # Taille identique = doublon possible -> on calcule l'empreinte complète.
            dup_sizes = {r[0] for r in self.db.execute(
                "SELECT size FROM files WHERE COALESCE(status,'')!='moved' AND live_of IS NULL "
                "GROUP BY size HAVING COUNT(*) > 1")}
            todo = [r for r in self.db.execute(
                "SELECT id, rel, kind, size, analyzed, sha, live_of FROM files "
                "WHERE COALESCE(status,'')!='moved'")
                if r['rel'] not in cloud_only and (
                    not r['analyzed'] or (r['size'] in dup_sizes and not r['sha'] and r['live_of'] is None))]
        self.cloud_only = len(cloud_only)

        total = len(todo)
        self.progress.update(phase='analyzing', done=0, total=total,
                             message=f'Analyse de {total} fichiers ({self.workers} cœurs)…')
        if total:
            jobs = [(r['id'], str(self.root / r['rel']), r['kind'],
                     str(self.thumbs / f"{r['id']}.jpg"),
                     r['size'] in dup_sizes and r['live_of'] is None) for r in todo]
            started = time.time()
            with ProcessPoolExecutor(self.workers, initializer=_init_worker) as ex:
                futures = [ex.submit(analyze, j) for j in jobs]
                batch = []
                for i, fut in enumerate(as_completed(futures), 1):
                    batch.append(fut.result())
                    if len(batch) >= 50 or i == total:
                        self._save_results(batch)
                        batch = []
                    el = time.time() - started
                    rest = el / i * (total - i)
                    self.progress.update(done=i, message=(
                        f'Analyse : {i} / {total} — reste environ {int(rest // 60)} min {int(rest % 60)} s'))

        self.progress.update(phase='grouping', message='Recherche des doublons et des rafales…')
        self.compute_groups()
        n = self.q("SELECT COUNT(*) FROM files")[0][0]
        msg = f'Analyse terminée : {n} fichiers.'
        if self.cloud_only:
            msg += (f' ⚠ {self.cloud_only} fichiers ne sont que dans le cloud et n\'ont pas été téléchargés :'
                    ' utilise plutôt le mode iCloud direct.')
        self.progress.update(phase='ready', message=msg)

    def _save_results(self, results):
        with self.lock:
            for r in results:
                taken = r.get('taken')
                self.db.execute('''UPDATE files SET analyzed=1, width=?, height=?, duration=?, blur=?,
                    bright=?, phash=?, make=?, error=?, sha=COALESCE(?, sha),
                    taken=COALESCE(?, taken) WHERE id=?''',
                                (r.get('width'), r.get('height'), r.get('duration'), r.get('blur'),
                                 r.get('bright'), r.get('phash'), r.get('make'), r.get('error'),
                                 r.get('sha'), taken, r['id']))
            self.db.commit()

    def _link_live_photos(self):
        """Une Live Photo = IMG_1234.HEIC + IMG_1234.MOV (ou IMG_1234_HEVC.MOV avec icloudpd).
        La petite vidéo est rattachée à la photo : on la garde/jette avec elle."""
        photos = {}
        for r in self.db.execute("SELECT id, rel FROM files WHERE kind='photo'"):
            d, fn = os.path.split(r['rel'])
            photos[(d, os.path.splitext(fn)[0].lower())] = r['id']
        self.db.execute("UPDATE files SET live_of=NULL")
        for r in self.db.execute("SELECT id, rel FROM files WHERE kind='video'").fetchall():
            d, fn = os.path.split(r['rel'])
            s = os.path.splitext(fn)[0].lower()
            pid = photos.get((d, s)) or (photos.get((d, s[:-5])) if s.endswith('_hevc') else None)
            if pid:
                self.db.execute("UPDATE files SET live_of=? WHERE id=?", (pid, r['id']))

    def compute_groups(self):
        with self.lock:
            self.db.execute("UPDATE files SET dup_group=NULL, sim_group=NULL")
            by_sha = {}
            for r in self.db.execute("SELECT id, sha FROM files WHERE sha IS NOT NULL AND live_of IS NULL "
                                     "AND COALESCE(status,'')!='moved'"):
                by_sha.setdefault(r['sha'], []).append(r['id'])
            dup_rep = {}
            for ids in by_sha.values():
                if len(ids) > 1:
                    g = min(ids)
                    for i in ids:
                        dup_rep[i] = g
                    self.db.execute(f"UPDATE files SET dup_group=? WHERE id IN ({','.join('?' * len(ids))})",
                                    [g, *ids])

            rows = [r for r in self.db.execute(
                "SELECT id, taken, phash FROM files WHERE kind='photo' AND phash IS NOT NULL "
                "AND live_of IS NULL AND COALESCE(status,'')!='moved' ORDER BY taken")
                if dup_rep.get(r['id'], r['id']) == r['id']]  # 1 seul exemplaire par doublon
            parent = {}

            def find(x):
                while parent.get(x, x) != x:
                    parent[x] = parent.get(parent[x], parent[x])
                    x = parent[x]
                return x

            for i, a in enumerate(rows):
                for b in rows[i + 1:i + 60]:
                    if (b['taken'] or 0) - (a['taken'] or 0) > self.sim_window:
                        break
                    if _phash_dist(a['phash'], b['phash']) <= self.sim_threshold:
                        ra, rb = find(a['id']), find(b['id'])
                        if ra != rb:
                            parent[max(ra, rb)] = min(ra, rb)
            groups = {}
            for r in rows:
                groups.setdefault(find(r['id']), []).append(r['id'])
            for g, ids in groups.items():
                if len(ids) > 1:
                    self.db.execute(f"UPDATE files SET sim_group=? WHERE id IN ({','.join('?' * len(ids))})",
                                    [g, *ids])
            self.db.commit()

    # -- lecture -------------------------------------------------------------
    def item(self, r):
        tags = []
        if r['kind'] == 'photo':
            if r['blur'] is not None and r['blur'] < self.blur_t:
                tags.append('floue')
            if r['bright'] is not None and r['bright'] < self.dark_t:
                tags.append('sombre')
            if r['width'] and r['height'] and r['width'] * r['height'] < 400000:
                tags.append('petite')
            mk = r['make'] or ''
            low = r['rel'].lower()
            if self.mode == 'icloud':
                if r['screenshot']:
                    tags.append("capture d'écran")
                elif r['ext'] in ('.jpg', '.jpeg', '.png', '.webp', '.gif') and \
                        not (r['name'] or '').upper().startswith('IMG'):
                    tags.append('reçue')
            elif not r['analyzed']:
                pass
            elif 'screenshot' in low or 'capture d' in low or (r['ext'] == '.png' and not mk):
                tags.append("capture d'écran")
            elif not mk and r['ext'] in ('.jpg', '.jpeg', '.webp', '.gif'):
                tags.append('reçue')
        if r['dup_group']:
            tags.append('doublon')
        if r['sim_group']:
            tags.append('rafale')
        if r['error']:
            tags.append('illisible')
        return {
            'id': r['id'], 'name': r['name'] or os.path.basename(r['rel']), 'rel': r['name'] or r['rel'],
            'kind': r['kind'],
            'ext': r['ext'], 'size': r['size'], 'taken': r['taken'], 'width': r['width'],
            'height': r['height'], 'duration': r['duration'], 'status': r['status'],
            'blur': r['blur'], 'tags': tags, 'make': r['make'],
            'live': bool(r['live']) if self.mode == 'icloud' else
            bool(self.q("SELECT 1 FROM files WHERE live_of=? LIMIT 1", (r['id'],))),
        }

    def stats(self):
        cats = []
        for key, title, desc, _, _, view in self.cats:
            w, _ = self.where(key)
            n, size = self.q(f"SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE {w}")[0]
            und = self.q(f"SELECT COUNT(*) FROM files WHERE {w} AND status IS NULL")[0][0]
            if view == 'groups':
                und = self.groups(key, 0, 0)['total']
            cats.append({'key': key, 'title': title, 'desc': desc, 'view': view,
                         'count': n, 'size': size, 'undecided': und})
        trash = self.q("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE status='trash'")[0]
        total = self.q("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files "
                       "WHERE COALESCE(status,'')!='moved'")[0]
        return {'root': self.label(), 'mode': self.mode, 'progress': self.progress, 'cats': cats,
                'trash': {'count': trash[0], 'size': trash[1]},
                'total': {'count': total[0], 'size': total[1]}}

    def label(self):
        return str(self.root)

    # -- fichiers (redéfinis par le mode iCloud) --------------------------------
    def serve_media(self, r):
        p = self.path_of(r)
        if not p.exists():
            return 'fichier introuvable', 404
        if r['kind'] == 'video':
            mt = 'video/mp4' if r['ext'] in ('.mov', '.mp4', '.m4v') else None
            return send_file(p, mimetype=mt, conditional=True)
        if r['ext'] in CONVERT_EXT:
            try:
                with Image.open(p) as im:
                    img = ImageOps.exif_transpose(im).convert('RGB')
                img.thumbnail((2560, 2560))
                buf = io.BytesIO()
                img.save(buf, 'JPEG', quality=88)
                buf.seek(0)
                return send_file(buf, mimetype='image/jpeg')
            except Exception:
                return send_file(self.thumbs / f"{r['id']}.jpg", mimetype='image/jpeg')
        return send_file(p, conditional=True)

    def open_external(self, r):
        p = str(self.path_of(r))
        if sys.platform.startswith('win'):
            os.startfile(p)  # noqa
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', p])
        else:
            subprocess.Popen(['xdg-open', p])
        return True

    def list(self, cat, offset, limit, undecided):
        w, order = self.where(cat, undecided)
        total = self.q(f"SELECT COUNT(*) FROM files WHERE {w}")[0][0]
        rows = self.q(f"SELECT * FROM files WHERE {w} ORDER BY {order}, id LIMIT ? OFFSET ?", (limit, offset))
        return {'total': total, 'items': [self.item(r) for r in rows]}

    def ids(self, cat, undecided):
        w, order = self.where(cat, undecided)
        return [r[0] for r in self.q(f"SELECT id FROM files WHERE {w} ORDER BY {order}, id")]

    def items(self, ids):
        if not ids:
            return []
        rows = {r['id']: r for r in self.q(
            f"SELECT * FROM files WHERE id IN ({','.join('?' * len(ids))})", ids)}
        return [self.item(rows[i]) for i in ids if i in rows]

    @staticmethod
    def _quality(r):
        return ((r['width'] or 0) * (r['height'] or 0), r['blur'] or 0, r['size'])

    def groups(self, kind, offset, limit):
        col = 'dup_group' if kind == 'dup' else 'sim_group'
        rows = self.q(f"SELECT * FROM files WHERE {col} IS NOT NULL AND live_of IS NULL "
                      f"AND COALESCE(status,'')!='moved' ORDER BY {col}, taken, id")
        done = {r[0] for r in self.q("SELECT gkey FROM done_groups")}
        groups = {}
        for r in rows:
            groups.setdefault(r[col], []).append(r)
        out = []
        for g, members in groups.items():
            alive = [m for m in members if m['status'] != 'trash']
            key = f"{kind}:{g}:{len(members)}"
            if len(alive) < 2 or key in done:
                continue
            best = max(alive, key=self._quality)
            out.append({'key': key, 'best': best['id'],
                        'size': sum(m['size'] for m in alive), 'members': members})
        if kind == 'dup':
            out.sort(key=lambda g: -g['size'])
        page = out[offset:offset + limit]
        for g in page:
            g['items'] = [self.item(m) for m in g.pop('members')]
        return {'total': len(out), 'groups': page}

    # -- écriture ------------------------------------------------------------
    def decide(self, ids, status):
        if status not in ('keep', 'trash', None) or not ids:
            return
        ph = ','.join('?' * len(ids))
        with self.lock:
            self.db.execute(f"UPDATE files SET status=? WHERE (id IN ({ph}) OR live_of IN ({ph})) "
                            f"AND COALESCE(status,'')!='moved'", [status, *ids, *ids])
            self.db.commit()

    def decide_category(self, cat, status, undecided):
        """Marque d'un coup tout ce qui est affiché dans une catégorie. Renvoie l'état d'avant (pour annuler)."""
        w, _ = self.where(cat, undecided)
        rows = self.q(f"SELECT id, status, size FROM files WHERE {w} AND COALESCE(status,'') != 'moved'")
        before = [[r['id'], r['status']] for r in rows if r['status'] != status]
        self.decide([r['id'] for r in rows], status)
        return {'count': len(before), 'size': sum(r['size'] or 0 for r in rows if r['status'] != status),
                'before': before}

    def set_statuses(self, pairs):
        with self.lock:
            for fid, st in pairs:
                if st in ('keep', 'trash', None):
                    self.db.execute("UPDATE files SET status=? WHERE (id=? OR live_of=?) "
                                    "AND COALESCE(status,'')!='moved'", (st, fid, fid))
            self.db.commit()

    def prefetch(self, ids):
        pass   # utile seulement en mode iCloud

    def group_done(self, key, keep, trash):
        self.decide(keep, 'keep')
        self.decide(trash, 'trash')
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO done_groups VALUES(?)", (key,))
            self.db.commit()

    def apply_trash(self):
        rows = self.q("SELECT * FROM files WHERE status='trash'")
        moved, errors, size = 0, [], 0
        for r in rows:
            src = self.root / r['rel']
            dst_rel = f"{TRASH_DIR}/{r['rel']}"
            dst = self.root / dst_rel
            n = 1
            while dst.exists():
                stem, ext = os.path.splitext(r['rel'])
                dst_rel = f"{TRASH_DIR}/{stem} ({n}){ext}"
                dst = self.root / dst_rel
                n += 1
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
            except Exception as e:
                errors.append(f"{r['rel']} : {e}")
                continue
            with self.lock:
                self.db.execute("UPDATE files SET status='moved', moved_to=? WHERE id=?", (dst_rel, r['id']))
            moved += 1
            size += r['size']
        with self.lock:
            self.db.commit()
        self.compute_groups()
        return {'moved': moved, 'size': size, 'errors': errors[:50]}

    def restore(self, ids):
        if not ids:
            return {'restored': 0, 'errors': []}
        ph = ','.join('?' * len(ids))
        rows = self.q(f"SELECT * FROM files WHERE status='moved' AND (id IN ({ph}) OR live_of IN ({ph}))",
                      [*ids, *ids])
        done, errors = 0, []
        for r in rows:
            src, dst = self.root / r['moved_to'], self.root / r['rel']
            try:
                if dst.exists():
                    raise FileExistsError('un fichier existe déjà à cet endroit')
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
            except Exception as e:
                errors.append(f"{r['rel']} : {e}")
                continue
            with self.lock:
                self.db.execute("UPDATE files SET status='keep', moved_to=NULL WHERE id=?", (r['id'],))
            done += 1
        with self.lock:
            self.db.commit()
        self.compute_groups()
        return {'restored': done, 'errors': errors}


# --------------------------------------------------------------------------
# Serveur web local
# --------------------------------------------------------------------------

def make_app(lib):
    app = Flask(__name__)

    def row(fid):
        rows = lib.q("SELECT * FROM files WHERE id=?", (fid,))
        return rows[0] if rows else None

    @app.get('/')
    def index():
        return send_file(HERE / 'ui.html')

    @app.get('/api/stats')
    def stats():
        return jsonify(lib.stats())

    @app.get('/api/list')
    def lst():
        a = request.args
        return jsonify(lib.list(a.get('cat', 'all'), int(a.get('offset', 0)),
                                min(int(a.get('limit', 120)), 500), a.get('undecided') == '1'))

    @app.get('/api/ids')
    def ids():
        a = request.args
        return jsonify(lib.ids(a.get('cat', 'all'), a.get('undecided') == '1'))

    @app.get('/api/items')
    def items():
        ids = [int(x) for x in request.args.get('ids', '').split(',') if x.strip().isdigit()]
        return jsonify(lib.items(ids[:300]))

    @app.get('/api/groups')
    def groups():
        a = request.args
        return jsonify(lib.groups(a.get('type', 'dup'), int(a.get('offset', 0)), int(a.get('limit', 30))))

    @app.post('/api/decide')
    def decide():
        d = request.get_json(force=True)
        lib.decide([int(i) for i in d.get('ids', [])], d.get('status'))
        return jsonify(ok=True)

    @app.post('/api/decide_cat')
    def decide_cat():
        d = request.get_json(force=True)
        if d.get('cat') in ('all', 'photos', 'moved') or d.get('status') not in ('keep', 'trash', None):
            return jsonify(error='non autorisé'), 400
        return jsonify(lib.decide_category(d['cat'], d.get('status'), bool(d.get('undecided'))))

    @app.post('/api/set_statuses')
    def set_statuses():
        d = request.get_json(force=True)
        lib.set_statuses([(int(i), st) for i, st in d.get('pairs', [])])
        return jsonify(ok=True)

    @app.post('/api/prefetch')
    def prefetch():
        d = request.get_json(force=True)
        lib.prefetch([int(i) for i in d.get('ids', [])][:5])
        return jsonify(ok=True)

    @app.post('/api/group_done')
    def group_done():
        d = request.get_json(force=True)
        lib.group_done(d['key'], [int(i) for i in d.get('keep', [])], [int(i) for i in d.get('trash', [])])
        return jsonify(ok=True)

    @app.post('/api/apply')
    def apply():
        return jsonify(lib.apply_trash())

    @app.post('/api/restore')
    def restore():
        d = request.get_json(force=True)
        return jsonify(lib.restore([int(i) for i in d.get('ids', [])]))

    @app.post('/api/rescan')
    def rescan():
        if lib.progress['phase'] in ('ready', 'error'):
            threading.Thread(target=lib.scan, daemon=True).start()
        return jsonify(ok=True)

    @app.post('/api/open/<int:fid>')
    def open_file(fid):
        r = row(fid)
        if not r:
            return jsonify(ok=False), 404
        return jsonify(ok=bool(lib.open_external(r)))

    @app.get('/thumb/<int:fid>')
    def thumb(fid):
        p = lib.thumbs / f'{fid}.jpg'
        if p.exists():
            resp = send_file(p, mimetype='image/jpeg')
            resp.headers['Cache-Control'] = 'max-age=3600'
            return resp
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
               '<rect width="100%" height="100%" fill="#2a2a32"/>'
               '<text x="50%" y="50%" fill="#888" font-family="sans-serif" font-size="16" '
               'text-anchor="middle">pas d\'aperçu</text></svg>')
        return Response(svg, mimetype='image/svg+xml')

    @app.get('/media/<int:fid>')
    def media(fid):
        r = row(fid)
        if not r:
            return 'introuvable', 404
        return lib.serve_media(r)

    return app


def choose_folder():
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        d = filedialog.askdirectory(title='Choisis le dossier de tes photos')
        root.destroy()
        return d
    except Exception:
        return input('Chemin du dossier de photos : ').strip().strip('"')


def ask_mode():
    print("\n  Tri Photos\n")
    print("  1. Trier directement sur iCloud (recommandé : rien n'est téléchargé en entier,")
    print("     les suppressions vont dans « Supprimés récemment » d'iCloud)")
    print("  2. Trier un dossier de photos déjà téléchargées sur ce PC")
    while True:
        c = input("\n  Ton choix (1 ou 2) : ").strip()
        if c in ('1', '2'):
            return c


def main():
    ap = argparse.ArgumentParser(description='Trier une grosse photothèque iCloud.')
    ap.add_argument('dossier', nargs='?', help='dossier de photos sur le PC (sinon : choix au démarrage)')
    ap.add_argument('--icloud', nargs='?', const='', metavar='EMAIL',
                    help='trier directement sur iCloud (adresse Apple facultative)')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--seuil-flou', type=float, default=None,
                    help='en dessous = photo floue (défaut 40 en local, 100 en mode iCloud ; '
                         'monte-le pour en attraper plus)')
    ap.add_argument('--seuil-sombre', type=float, default=22.0, help='luminosité moyenne 0-255 (défaut 22)')
    ap.add_argument('--similarite', type=int, default=8,
                    help='écart max entre deux photos « similaires » (défaut 8 ; plus bas = plus strict)')
    ap.add_argument('--coeurs', type=int, default=None, help="nombre de processus d'analyse")
    ap.add_argument('--pas-de-navigateur', action='store_true')
    a = ap.parse_args()

    use_icloud = a.icloud is not None
    if not use_icloud and not a.dossier:
        use_icloud = ask_mode() == '1'

    _register_heif()
    if use_icloud:
        from icloud_mode import ICloudLibrary, login
        api, email = login(a.icloud or None)
        lib = ICloudLibrary(api, email, blur_t=a.seuil_flou or 100.0, dark_t=a.seuil_sombre,
                            sim_threshold=a.similarite)
    else:
        folder = a.dossier or choose_folder()
        if not folder or not os.path.isdir(folder):
            print('Dossier introuvable :', folder)
            sys.exit(1)
        if is_synced_icloud_folder(folder):
            print("\n  ⚠ Ce dossier est synchronisé avec iCloud (iCloud pour Windows).")
            print("  L'analyser téléchargerait toute ta photothèque, et déplacer des fichiers")
            print("  dedans modifierait ton iCloud. Utilise plutôt le mode « iCloud direct » :")
            print("  relance l'outil et choisis 1.\n")
            sys.exit(1)
        lib = Library(folder, blur_t=a.seuil_flou or 40.0, dark_t=a.seuil_sombre,
                      workers=a.coeurs, sim_threshold=a.similarite)
    threading.Thread(target=lib.scan, daemon=True).start()

    url = f'http://127.0.0.1:{a.port}/'
    print(f'\n  Tri Photos — {lib.label()}\n  Interface : {url}\n  (Ctrl+C pour quitter)\n')
    if not a.pas_de_navigateur:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    import logging
    logging.getLogger('werkzeug').setLevel(logging.WARNING)
    make_app(lib).run(host='127.0.0.1', port=a.port, threaded=True)


if __name__ == '__main__':
    main()
