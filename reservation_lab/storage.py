"""Durable SQLite records and an at-least-once local job/event queue.

Pass an injected seconds clock to test leasing/expiry without sleeping. Every
public mutation can participate in a caller's transaction through ``conn``.
Only one background worker is intended; leases recover jobs after a crash.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import re
import sqlite3
import time
import uuid

from .domain import clean_text

RECORD_TABLES = ('watches', 'offers', 'clients', 'conversations', 'messages', 'attempts', 'traces', 'episodes',
                 'daemon_logs', 'mail_receipts', 'mail_cursors', 'app_meta')
PROVIDER_TABLES = ('provider_offers', 'provider_bookings', 'provider_submissions')
ACCOUNT_TABLES = ('accounts', 'sessions', 'payment_methods')


def _safe_log_details(value, depth=0):
    """Keep bounded JSON diagnostics while excluding mail bodies and credentials."""
    if depth > 6:
        return '[truncated]'
    if isinstance(value, dict):
        sensitive = ('password', 'secret', 'token', 'credential', 'api_key', 'payment_reference',
                     'authorization', 'body', 'raw', 'content', 'headers')
        return {str(key)[:120]: '[redacted]' if any(part in str(key).lower() for part in sensitive)
                else _safe_log_details(item, depth+1) for key, item in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_safe_log_details(item, depth+1) for item in value[:50]]
    if isinstance(value, str):
        # Payment references can also appear inside an otherwise safe diagnostic.
        value = re.sub(r'\btest_[A-Za-z0-9_-]+', '[redacted]', value)
        return value.encode('utf-8', errors='replace').decode()[:1000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise ValueError('log details must be JSON-compatible')


class Store:
    """Open/create a SQLite database at ``path`` using ``clock()`` UTC seconds.

    ``path`` is a filesystem path, shared by the HTTP process and single worker.
    Parent directories must exist. Record values must be JSON serializable and
    contain a nonempty string id. Use ``transaction`` to commit records and jobs
    together. Table names are restricted to known application/provider tables.
    """
    def __init__(self, path, clock=time.time):
        self.path = str(path)
        self.clock = clock
        self._memory = None
        if self.path == ':memory:':
            self.path = f'file:reservation-{uuid.uuid4().hex}?mode=memory&cache=shared'
            self._memory = self._connect()
        with self.transaction() as conn:
            for table in RECORD_TABLES + PROVIDER_TABLES + ACCOUNT_TABLES:
                conn.execute(f'CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
            conn.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                dedupe_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
                lease_until REAL, created_at REAL NOT NULL, error TEXT)''')
            conn.execute('''CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                dedupe_key TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, job_id TEXT NOT NULL)''')
            conn.execute('CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state,available_at,lease_until)')
        with closing(self._connect()) as conn:
            conn.execute('PRAGMA journal_mode=WAL')

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None, uri=self.path.startswith('file:'))
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=10000')
        return conn

    @contextmanager
    def transaction(self):
        """Yield a connection under BEGIN IMMEDIATE, committing or rolling back."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _using(self, conn):
        if conn is not None:
            yield conn
        else:
            with self.transaction() as own:
                yield own

    @staticmethod
    def _table(table):
        if table not in RECORD_TABLES + PROVIDER_TABLES + ACCOUNT_TABLES:
            raise ValueError('unknown record table')
        return table

    def get(self, table, id, conn=None):
        """Return a record by string id or None; optionally use a transaction."""
        table = self._table(table)
        with self._using(conn) as connection:
            row = connection.execute(f'SELECT data FROM {table} WHERE id=?', (id,)).fetchone()
            return json.loads(row['data']) if row else None

    def list(self, table, conn=None):
        """Return all records from a supported table in insertion order."""
        table = self._table(table)
        with self._using(conn) as connection:
            return [json.loads(row['data']) for row in connection.execute(f'SELECT data FROM {table} ORDER BY rowid')]

    def put(self, table, record, conn=None):
        """Upsert a JSON record with nonempty string id, joining ``conn`` if set."""
        table = self._table(table)
        if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not record['id']:
            raise ValueError('record must contain a nonempty string id')
        encoded = json.dumps(record, allow_nan=False)
        with self._using(conn) as connection:
            connection.execute(f'INSERT INTO {table}(id,data) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data', (record['id'], encoded))
        return record

    def enqueue(self, kind, payload, key, conn=None, delay=0):
        """Queue JSON ``payload`` once per nonempty ``key``; return the job id.

        ``kind`` is a nonempty dispatch name; ``delay`` is nonnegative seconds.
        Repeated keys retain the original work, including completed jobs. Reuse
        with a different kind or payload raises ValueError instead of losing work.
        """
        if not isinstance(kind, str) or not kind or not isinstance(key, str) or not key or delay < 0:
            raise ValueError('job kind/key must be nonempty and delay nonnegative')
        with self._using(conn) as connection:
            encoded = json.dumps(payload, allow_nan=False)
            old = connection.execute('SELECT id,kind,payload FROM jobs WHERE dedupe_key=?', (key,)).fetchone()
            if old:
                if old['kind'] != kind or json.loads(old['payload']) != json.loads(encoded):
                    raise ValueError('job key conflicts with different work')
                return old['id']
            job_id = uuid.uuid4().hex
            now = self.clock()
            connection.execute('INSERT INTO jobs(id,kind,payload,dedupe_key,state,available_at,created_at) VALUES (?,?,?,?,?,?,?)', (job_id, kind, encoded, key, 'queued', now+delay, now))
            return job_id

    def claim(self, lease_seconds=60):
        """Atomically lease one due or abandoned job; return its dict or None.

        ``lease_seconds`` must be positive. A restarted worker may claim an
        expired running job. Callers must make side effects replay safe.
        """
        if lease_seconds <= 0:
            raise ValueError('lease_seconds must be positive')
        with self.transaction() as conn:
            now = self.clock()
            row = conn.execute("SELECT * FROM jobs WHERE (state='queued' AND available_at<=?) OR (state='running' AND lease_until<=?) ORDER BY created_at,rowid LIMIT 1", (now,now)).fetchone()
            if not row:
                return None
            conn.execute("UPDATE jobs SET state='running',attempts=attempts+1,lease_until=? WHERE id=?", (now+lease_seconds,row['id']))
            return self._job(conn.execute('SELECT * FROM jobs WHERE id=?', (row['id'],)).fetchone())

    def finish(self, job_id, conn=None):
        """Mark a job done, optionally atomically with application updates."""
        with self._using(conn) as connection:
            connection.execute("UPDATE jobs SET state='done',lease_until=NULL WHERE id=?", (job_id,))

    def retry(self, job_id, error, delay=1):
        """Requeue a failed job with an error string and nonnegative delay."""
        if delay < 0:
            raise ValueError('delay must be nonnegative')
        with self.transaction() as conn:
            conn.execute("UPDATE jobs SET state='queued',lease_until=NULL,available_at=?,error=? WHERE id=?", (self.clock()+delay,str(error)[:2000],job_id))

    @staticmethod
    def _job(row):
        result = dict(row)
        result['key'] = result.pop('dedupe_key')
        result['payload'] = json.loads(result['payload'])
        return result

    def jobs(self):
        """Return durable queue records, including delivered/completed history."""
        with self.transaction() as conn:
            return [self._job(row) for row in conn.execute('SELECT * FROM jobs ORDER BY created_at,rowid')]

    def event(self, kind, payload, key, conn=None):
        """Record and queue an event atomically; duplicate keys return the original.

        Return shape: id,kind,payload,key,created_at,job_id. Event payload is the
        worker job payload. ``conn`` joins an existing application transaction.
        An existing unrelated job using this event's reserved key raises
        ValueError atomically rather than silently replacing event work.
        """
        with self._using(conn) as connection:
            old = connection.execute('SELECT * FROM events WHERE dedupe_key=?', (key,)).fetchone()
            if old:
                return self._event(old)
            job_key = f'event:{key}'
            if connection.execute('SELECT 1 FROM jobs WHERE dedupe_key=?', (job_key,)).fetchone():
                raise ValueError('event job key conflicts with existing work')
            event_id = uuid.uuid4().hex
            job_id = self.enqueue(kind, payload, job_key, connection)
            connection.execute('INSERT INTO events(id,kind,payload,dedupe_key,created_at,job_id) VALUES (?,?,?,?,?,?)', (event_id,kind,json.dumps(payload, allow_nan=False),key,self.clock(),job_id))
            return self._event(connection.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone())

    @staticmethod
    def _event(row):
        result = dict(row)
        result['key'] = result.pop('dedupe_key')
        result['payload'] = json.loads(result['payload'])
        return result

    def events(self):
        """Return immutable application event history in insertion order."""
        with self.transaction() as conn:
            return [self._event(row) for row in conn.execute('SELECT * FROM events ORDER BY created_at,rowid')]

    def log(self, kind, message, details=None, conn=None, key=None):
        """Persist one daemon activity record, optionally with application state.

        ``kind`` is a lowercase event name (letters/digits/underscores, 1..64).
        ``message`` is nonempty application-owned text of at most 1000 characters;
        never pass a raw email body or exception containing credentials here.
        ``details`` is an optional JSON object of diagnostics: credential/mail-body
        keys are redacted recursively, synthetic payment references are scrubbed,
        and collection/string sizes are bounded. ``conn`` joins a transaction.
        A nonempty stable ``key`` (<=200 characters) deduplicates retries across
        restarts. The returned record contains id,kind,message,details,created_at.
        """
        if not isinstance(kind, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', kind):
            raise ValueError('log kind must be a lowercase event name of at most 64 characters')
        message = clean_text(message, 'log message', 1000)
        if not message:
            raise ValueError('log message must not be empty')
        if details is not None and not isinstance(details, dict):
            raise ValueError('log details must be an object')
        if key is not None:
            key = clean_text(key, 'log key', 200)
            if not key:
                raise ValueError('log key must not be empty')
        record_id = 'log_' + (hashlib.sha256(key.encode()).hexdigest() if key else uuid.uuid4().hex)
        with self._using(conn) as connection:
            existing = self.get('daemon_logs', record_id, connection)
            if existing:
                return existing
            record = {'id':record_id, 'kind':kind,
                      'message':re.sub(r'\btest_[A-Za-z0-9_-]+', '[redacted]', message),
                      'details':_safe_log_details(details or {}), 'created_at':self.clock()}
            self.put('daemon_logs', record, connection)
            return record

    def logs(self, limit=200):
        """Return the latest ``limit`` daemon records, oldest first in that window.

        ``limit`` is an integer 1..1000 (booleans are rejected). Insertion order
        is stable even when the injected clock gives multiple records one time.
        """
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('log limit must be an integer from 1 through 1000')
        with self.transaction() as conn:
            rows = conn.execute('SELECT data FROM daemon_logs ORDER BY rowid DESC LIMIT ?', (limit,)).fetchall()
            return [json.loads(row['data']) for row in reversed(rows)]

    def reset(self):
        """Atomically remove application records, queued work and fake-provider state."""
        with self.transaction() as conn:
            for table in RECORD_TABLES + PROVIDER_TABLES + ('events', 'jobs'):
                conn.execute(f'DELETE FROM {table}')
