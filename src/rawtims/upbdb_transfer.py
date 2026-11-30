"""UPbDB reduction wire protocol. No numerical reduction and no Qt imports."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from rawtims import branding

CHUNK_BYTES = 8 * 1024 * 1024
PREFIX = 'tims/reduction/'


def canonical_json(value: dict) -> str:
    """upbdb-json/1 (Python binary64 spelling, including -0.0)."""
    if not isinstance(value, dict):
        raise TypeError('Canonical documents must be objects')
    def check_keys(item):
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise TypeError('Canonical JSON object keys must be strings')
            for child in item.values():
                check_keys(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check_keys(child)
    check_keys(value)
    text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    text.encode('utf-8', errors='strict')  # Reject unpaired surrogates.
    return text


def parse_canonical(text: str) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key: ' + key)
            result[key] = value
        return result
    value = json.loads(text, object_pairs_hook=pairs)
    if canonical_json(value) != text:
        raise ValueError('Noncanonical upbdb-json/1 document')
    return value


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode('utf-8') if isinstance(data, str) else data).hexdigest()


def acquisition_content_key(files) -> str | None:
    """Round 2 identity: sorted (kind, digest) multiset; raw uses manifest hashes.

    The identity is an array, unlike canonical publication documents, whose roots
    must remain objects. File names, accounts, element and links are excluded.
    """
    identities = [{'kind': f['kind'], 'sha256': f['sha256']} for f in files]
    for item in identities:
        if (item['kind'] not in ('raw', 'xls', 'trip') or not isinstance(item['sha256'], str)
                or len(item['sha256']) != 64 or any(c not in '0123456789abcdef' for c in item['sha256'])):
            raise ValueError('Invalid acquisition file identity')
    identities.sort(key=lambda f: (f['kind'], f['sha256']))
    return sha256(json.dumps(identities, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False)) if identities else None


def file_digest(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with Path(path).open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def uid(value) -> str:
    return str(UUID(str(value)))


def bundle_path(text: str) -> str:
    if (not text or len(text) > 1000 or text != unicodedata.normalize('NFC', text)
            or any(c in text for c in ':\\') or any(unicodedata.category(c) == 'Cc' for c in text)
            or any(p in ('', '.', '..') for p in text.split('/')) or text.startswith('/')):
        raise ValueError('Unsafe raw bundle path: ' + repr(text))
    return text


def raw_manifest(folder: Path) -> tuple[str, dict[str, Path]]:
    folder = Path(folder)
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError('Select a regular raw directory')
    files, paths = [], {}
    for root, dirs, names in os.walk(folder, followlinks=False):
        # Reject links rather than silently omit evidence or follow it outside the selection.
        if any((Path(root) / n).is_symlink() for n in [*dirs, *names]):
            raise ValueError('Raw bundles cannot contain symbolic links')
        for name in names:
            path = Path(root) / name
            if not path.is_file():
                raise ValueError('Raw bundles contain regular files only')
            rel = bundle_path(path.relative_to(folder).as_posix())
            digest, size = file_digest(path)
            files.append({'path': rel, 'sha256': digest, 'size_bytes': size})
            paths[rel] = path
            if len(files) > 20000:
                raise ValueError('Raw bundle exceeds 20,000 files')
    text = canonical_json({'format': 'tims-raw-bundle/1', 'files': sorted(files, key=lambda f: f['path'])})
    if len(text) > 8000000:
        raise ValueError('Raw bundle manifest exceeds 8,000,000 characters')
    return text, paths


def parse_deep_link(link: str) -> tuple[str, str]:
    p = urlsplit(link)
    if (p.scheme != branding.URL_SCHEME or p.netloc not in ('fraction', 'batch') or p.query or p.fragment
            or p.username or p.password or len(p.path.split('/')) != 2):
        raise ValueError(f'Expected {branding.URL_SCHEME}://fraction/<UUID> or {branding.URL_SCHEME}://batch/<UUID>')
    return p.netloc, uid(p.path[1:])


class Journal:
    """Atomic, process-safe operation receipts. Never contains credentials."""
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS records (key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    @contextmanager
    def connect(self):
        # sqlite's own context manager commits but does not close the connection.
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            yield db

    def get(self, key, default=None):
        with self.connect() as db:
            row = db.execute('SELECT value FROM records WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO records VALUES (?,?)', (key, canonical_json(value)))

    def put_if_absent(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO records VALUES (?,?)', (key, canonical_json(value)))

    def reserve(self, key):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO records VALUES (?,?)', (key, canonical_json({'key': str(uuid4())})))
            return json.loads(db.execute('SELECT value FROM records WHERE key=?', (key,)).fetchone()[0])['key']

    def entries(self, prefix):
        with self.connect() as db:
            return [(k, json.loads(v)) for k, v in db.execute(
                'SELECT key,value FROM records WHERE key>=? AND key<? ORDER BY key', (prefix, prefix + '\uffff'))]


class ReductionAPI:
    """Mixin for upbdb.Client; all transport calls share its auth and redirect policy."""
    def reduction_journal(self):
        account = self.account.get('id') or self.account.get('username')
        if not account:
            from rawtims.upbdb import DatabaseError
            raise DatabaseError('Sign in before accessing reduction evidence.')
        return Journal(self.reduction_root / sha256(account) / 'journal.sqlite3')

    def _reduction(self, method, path, **kw):
        return self._request(method, PREFIX + path, **kw)

    def reduction_get(self, path, *, cached=False):
        return self._reduction_read('GET', path, cached=cached)

    def reduction_post_read(self, path, payload, *, cached=False, accepted=()):
        """Read-only POST with account- and body-specific conditional metadata cache."""
        return self._reduction_read('POST', path, payload=payload, cached=cached, accepted=accepted)

    def _reduction_read(self, method, path, *, payload=None, cached=False, accepted=()):
        from rawtims.upbdb import ConnectionFailed, DatabaseError
        journal = self.reduction_journal()
        key = 'get:' + path if method == 'GET' else 'post:' + path + ':' + sha256(canonical_json(payload))
        previous = journal.get(key)
        try:
            r = self._reduction(method, path, **({'payload': payload} if method == 'POST' else {}),
                                headers={'If-None-Match': previous['etag']} if previous and previous.get('etag') else {},
                                accepted=accepted)
        except ConnectionFailed:
            if cached and previous:
                self.status = 'offline · metadata from local cache'
                return previous['payload']
            raise
        except DatabaseError as e:
            if e.status in (401, 403, 404):
                journal.put(key, {})
            raise
        if r.status == 304:
            if not previous or 'payload' not in previous:
                raise DatabaseError('304 without cached evidence metadata')
            return previous['payload']
        if r.status == 413 and r.payload.get('code') != 'too_large':
            raise DatabaseError('Unexpected bulk detail error', status=413, metadata=r.payload)
        headers = {k.lower(): v for k, v in r.headers.items()}
        self.status = f"signed in as {self.account.get('username', '?')}"
        journal.put(key, {'payload': r.payload, 'etag': headers.get('etag'), 'next': headers.get('x-next-cursor')})
        return r.payload

    def reduction_list(self, endpoint, **params):
        params = {k: v for k, v in params.items() if v is not None}
        params.setdefault('limit', 500)
        result, after, seen = [], None, set()
        journal = self.reduction_journal()
        while True:
            path = endpoint + '?' + urlencode({**params, **({'after': after} if after else {})})
            data = self.reduction_get(path, cached=True)
            if not isinstance(data, list):
                raise ValueError('Expected a reduction list')  # noqa: TRY004 — malformed server response
            result.extend(data)
            after = journal.get('get:' + path, {}).get('next')
            if not after:
                return result
            if after in seen:
                raise ValueError('Repeated reduction pagination cursor')
            seen.add(after)

    def overview(self, *, fraction_ids=None, sample_id=None, batch_id=None):
        if sum(v is not None for v in (fraction_ids, sample_id, batch_id)) != 1:
            raise ValueError('Choose exactly one fraction, sample or batch selector')
        if fraction_ids is not None:
            ids = list(dict.fromkeys(uid(v) for v in fraction_ids))
            return [row for start in range(0, len(ids), 500)
                    for row in self.reduction_list('fractions', fraction_ids=','.join(ids[start:start + 500]))]
        return self.reduction_list('fractions', sample_id=uid(sample_id) if sample_id else None,
                                   batch_id=uid(batch_id) if batch_id else None)

    def acquisitions(self, *, lab_id=None, fraction_id=None, unlinked=None, element=None, sha256=None):
        return self.reduction_list('acquisitions', lab_id=uid(lab_id) if lab_id else None,
                                   fraction_id=uid(fraction_id) if fraction_id else None,
                                   unlinked=str(unlinked).lower() if unlinked is not None else None,
                                   element=element, sha256=sha256)

    def suggest_links_batch(self, lab_id, names):
        """Ordered suggestions, including repeated names; bounded candidates stay explicit."""
        names = list(names)
        result = []
        for start in range(0, len(names), 500):
            selection = names[start:start + 500]
            page = self.reduction_post_read('suggest-links', {'lab_id': uid(lab_id), 'names': selection}, cached=True)
            if not isinstance(page, list) or len(page) != len(selection):
                raise ValueError('Suggestion response does not match the selected names')
            result.extend(page)
        return result

    def revision_details(self, kind, ids):
        """Fetch complete ratio/date details in batches, recovering bounded responses.

        Returns details in first-occurrence input order; missing/hidden IDs are
        omitted. Only oversized items (or singleton defensive failures) use GET.
        """
        from rawtims.upbdb import DatabaseError
        if kind not in ('ratio', 'date'):
            raise ValueError('Choose ratio or date revisions')
        ids = list(dict.fromkeys(uid(i) for i in ids))
        endpoint = kind + '-revisions'
        found = {}

        def individual(item_id):
            try:
                found[item_id] = self.reduction_get(endpoint + '/' + item_id, cached=True)
            except DatabaseError as error:
                if error.status != 404:
                    raise

        def fetch(selection):
            try:
                # Retain typed 413 recovery instructions as metadata too, so an
                # offline replay can follow the same split/fallback cache paths.
                page = self.reduction_post_read(endpoint + '/details', {'ids': selection}, cached=True, accepted=(413,))
            except DatabaseError as error:
                if error.status != 413 or error.code != 'too_large':
                    raise
                page = error.metadata
            if page.get('code') == 'too_large' and not all(key in page for key in ('missing_ids', 'remaining_ids', 'too_large_ids')):
                if len(selection) == 1:
                    individual(selection[0])
                else:
                    midpoint = len(selection) // 2
                    fetch(selection[:midpoint])
                    fetch(selection[midpoint:])
                return
            items = page.get('items', [])
            partitions = [i['id'] for i in items] + page['missing_ids'] + page['remaining_ids'] + page['too_large_ids']
            if len(partitions) != len(selection) or set(partitions) != set(selection):
                raise ValueError('Invalid bulk revision detail partitions')
            found.update((item['id'], item) for item in items)
            for item_id in page['too_large_ids']:
                individual(item_id)
            remaining = page['remaining_ids']
            if remaining:
                if len(remaining) == len(selection):
                    raise ValueError('Bulk revision details made no progress')
                fetch(remaining)

        for start in range(0, len(ids), 200):
            fetch(ids[start:start + 200])
        return [found[item_id] for item_id in ids if item_id in found]

    def suggest_links(self, lab_id, name):
        result, cursor, seen = None, None, set()
        while True:
            path = 'suggest-links?' + urlencode(dict(lab_id=uid(lab_id), name=name, limit=500, **({'after': cursor} if cursor else {})))
            page = self.reduction_get(path, cached=True)
            if result is None:
                result = {**page, 'candidates': list(page['candidates'])}
            else:
                result['candidates'].extend(page['candidates'])
            cursor = self.reduction_journal().get('get:' + path, {}).get('next')
            if not cursor:
                return result
            if cursor in seen:
                raise ValueError('Repeated suggestions cursor')
            seen.add(cursor)

    def _allocated_post(self, path, payload, identity):
        """Persist ID and request key BEFORE/after allocation; recover a lost reply safely."""
        journal = self.reduction_journal()
        key = 'allocation:' + path + ':' + identity
        receipt = journal.get(key)
        if receipt:
            return self.reduction_get('acquisitions/' + uid(receipt['id'])) if path == 'acquisitions' else receipt
        request_key = journal.reserve('request:' + key)
        response = self._reduction('POST', path, payload=payload, headers={'Idempotency-Key': request_key}).payload
        journal.put(key, response)
        return response

    def upload_blob(self, source: Path | bytes, lab_id, *, retries=3):
        from rawtims.upbdb import ConnectionFailed, DatabaseError
        lab_id = uid(lab_id)
        digest, size = (sha256(source), len(source)) if isinstance(source, bytes) else file_digest(Path(source))
        journal = self.reduction_journal()
        key = 'upload:' + lab_id + ':' + digest
        upload = journal.get(key) or None
        attempts, chunk_size = 0, CHUNK_BYTES
        with (io.BytesIO(source) if isinstance(source, bytes) else Path(source).open('rb')) as stream:
            while True:
                try:
                    if upload is None:
                        # Dedupe server-side; sessions allocate IDs, so persist a request key first.
                        request_key = journal.reserve('request:' + key)
                        upload = self._reduction('POST', 'uploads', payload={'lab_id': lab_id, 'sha256': digest, 'size_bytes': size},
                                                 headers={'Idempotency-Key': request_key}).payload
                        journal.put(key, upload)
                    if upload.get('blob_id'):
                        return upload['blob_id']
                    status = self._reduction('GET', 'uploads/' + uid(upload['id'])).payload
                    if status.get('state') == 'expired':
                        raise DatabaseError('Upload expired', status=410, code='upload_expired')
                    if status.get('blob_id'):
                        journal.put(key, status)
                        return status['blob_id']
                    offset = status['received_bytes']
                    if not 0 <= offset <= size:
                        raise ValueError('Invalid upload offset')
                    stream.seek(offset)
                    chunk = stream.read(chunk_size)
                    headers = {'Content-Type': 'application/octet-stream'}
                    if size:
                        headers['Content-Range'] = f'bytes {offset}-{offset + len(chunk) - 1}/{size}'
                    upload = self._reduction('PUT', 'uploads/' + uid(upload['id']) + '/bytes', raw=chunk,
                                             headers=headers, accepted=(308,)).payload
                    # Progress must retain the session identity; final response has only blob_id.
                    if not upload.get('blob_id') and upload.get('received_bytes', 0) <= offset:
                        raise ValueError('Upload made no progress')
                    journal.put(key, upload)
                    attempts = 0
                except (ConnectionFailed, DatabaseError) as e:
                    retry = isinstance(e, ConnectionFailed) or e.status in (409, 410, 413, 429, 500, 502, 503, 504)
                    if not retry or attempts >= retries or (e.status == 409 and e.code != 'invalid_range'):
                        raise
                    attempts += 1
                    if e.status == 410:
                        upload = None
                        journal.put(key, {})
                        journal.put('request:' + key, {'key': str(uuid4())})
                    if e.status == 413:
                        chunk_size = max(1, chunk_size // 2)
                    # Resume using server offset on the next iteration; don't trust the failed reply.

    def upload_bundle(self, folder, lab_id):
        text, paths = raw_manifest(Path(folder))
        manifest = parse_canonical(text)
        for item in manifest['files']:
            path = paths[item['path']]
            self.upload_blob(path, lab_id)
            if file_digest(path) != (item['sha256'], item['size_bytes']):
                raise ValueError('Raw evidence changed during attachment')
        return self._reduction('POST', 'bundles', payload={'lab_id': uid(lab_id), 'sha256': sha256(text), 'canonical_manifest': text}).payload

    def create_acquisition(self, payload, *, identity):
        # A content-key replay returns the original metadata/link unchanged.
        # Callers reconcile it through explicit expected-value link/state writes.
        return self._allocated_post('acquisitions', payload, identity)

    def link_acquisition(self, acquisition_id, fraction_id, *, expected_fraction_id, note):
        return self._reduction('POST', f'acquisitions/{uid(acquisition_id)}/link', payload={
            'fraction_id': uid(fraction_id) if fraction_id else None,
            'expected_fraction_id': uid(expected_fraction_id) if expected_fraction_id else None, 'note': note}).payload

    def set_acquisition_state(self, acquisition_id, state, *, expected_state, note):
        return self._reduction('POST', f'acquisitions/{uid(acquisition_id)}/state', payload={
            'state': state, 'expected_state': expected_state, 'note': note}).payload

    def parameter_set(self, lab_id, parameters):
        text = canonical_json(parameters)
        return self._reduction('POST', 'parameter-sets', payload={'lab_id': uid(lab_id), 'schema_name': 'rawtims reduction parameters',
            'schema_version': '1', 'canonical_json': text, 'sha256': sha256(text)}).payload

    def create_ratio_revision(self, payload):
        payload = {**payload, 'warnings': payload.get('warnings', [])}
        for key in ('lab_id', 'fraction_id', 'author_id', 'parameters_id', 'session_blob_id'):
            payload[key] = uid(payload[key])
        payload['parent_id'] = uid(payload['parent_id']) if payload['parent_id'] else None
        payload['evidence'] = [{**e, 'file_id': uid(e['file_id'])} for e in payload['evidence']]
        parse_canonical(payload['canonical_row'])
        payload['row_hash'] = sha256(payload['canonical_row'])
        payload.pop('revision_hash', None)
        payload['revision_hash'] = sha256(canonical_json(payload))
        return self._reduction('POST', 'ratio-revisions', payload=payload).payload

    def set_current_ratio(self, revision, *, expected_current_id, request_key=None):
        return self._reduction('POST', f"fractions/{uid(revision['fraction_id'])}/current", payload={
            'kind': 'ratio', 'revision_id': uid(revision['id']), 'revision_hash': revision['revision_hash'],
            'expected_current_id': uid(expected_current_id) if expected_current_id else None,
            'expected_parent_id': uid(revision['parent_id']) if revision.get('parent_id') else None},
            headers={'Idempotency-Key': request_key or str(uuid4())}).payload

    def download_blob(self, file):
        """Verify existing CAS bytes and each download; atomic replacement, bounded memory."""
        from rawtims.upbdb import ConnectionFailed, DatabaseError
        blob_id, digest, size = uid(file.get('blob_id') or file.get('id')), file['sha256'], file['size_bytes']
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('Invalid blob digest')
        # Cache bytes are account scoped, even if another account knows the digest.
        root = self.reduction_journal().path.parent / 'blobs' / digest[:2]
        path = root / digest
        if path.is_file() and file_digest(path) == (digest, size):
            if not self.offline_only:
                # Revalidate visibility before returning private cached bytes.
                try:
                    self.reduction_get('blobs/' + blob_id)
                except ConnectionFailed:
                    self.status = 'offline · verified evidence from local cache'
            return path
        if self.offline_only:
            raise ConnectionFailed('Evidence is not available in the verified offline cache')
        root.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=root, prefix='.download-')
        try:
            response = self._reduction('GET', 'blobs/' + blob_id + '/bytes', headers={'Accept': 'application/octet-stream'})
            headers = {k.lower(): v for k, v in response.headers.items()}
            stream = io.BytesIO(response.payload) if isinstance(response.payload, bytes) else response.payload
            with os.fdopen(fd, 'wb') as output, stream:
                fd = None
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
            if headers.get('x-content-sha256', digest) != digest or file_digest(Path(temporary)) != (digest, size):
                raise DatabaseError('Evidence SHA-256 or length verification failed; preserve originals and notify the operator.', code='sha256_mismatch')
            os.replace(temporary, path)
            return path
        finally:
            if fd is not None:
                os.close(fd)
            Path(temporary).unlink(missing_ok=True)

    def materialize_file(self, file):
        """Preserve original workbook names (strict .trip replay checks names)."""
        name = file['original_name']
        if name in ('', '.', '..') or any(c in name for c in '/\\:') or any(ord(c) < 32 for c in name):
            raise ValueError('Unsafe evidence filename')
        root = self.reduction_journal().path.parent / 'files' / uid(file['id'])
        root.mkdir(parents=True, exist_ok=True)
        target = root / name
        if file['kind'] != 'raw':
            source = self.download_blob(file)
            self._copy_evidence(source, target)
            return target
        bundle = self.reduction_get('bundles/' + uid(file['bundle_id']), cached=True)
        manifest = parse_canonical(bundle['canonical_manifest'])
        if sha256(bundle['canonical_manifest']) != file['sha256']:
            raise ValueError('Raw bundle digest mismatch')
        if target.is_dir():
            try:
                if sha256(raw_manifest(target)[0]) == file['sha256']:
                    return target
            except ValueError:
                pass  # Rebuild a changed cache tree from verified CAS members.
        entries = self.reduction_list('bundles/' + uid(file['bundle_id']) + '/files')
        expected = {bundle_path(f['path']): (f['sha256'], f['size_bytes']) for f in manifest['files']}
        if len(expected) != len(manifest['files']) or len(entries) != len(expected):
            raise ValueError('Raw bundle member mismatch')
        # Rebuild a clean directory; no stale extra files may participate in reduction.
        import shutil
        staging = Path(tempfile.mkdtemp(dir=root, prefix='.bundle-'))
        try:
            for entry in entries:
                rel = bundle_path(entry['path'])
                if expected.pop(rel, None) != (entry['sha256'], entry['size_bytes']):
                    raise ValueError('Raw bundle member digest/size mismatch')
                self._copy_evidence(self.download_blob(entry), staging / rel)
            if target.exists():
                shutil.rmtree(target)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return target

    @staticmethod
    def _copy_evidence(source, target):
        import shutil
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=target.parent, prefix='.evidence-')
        try:
            with os.fdopen(fd, 'wb') as out, source.open('rb') as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
