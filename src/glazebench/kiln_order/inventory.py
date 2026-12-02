"""Persistent batch stock and atomic issuance book.

Two commissions submitted at the same time may draw the same tile batch.  The
invariant is that the total pieces signed out of a batch never exceed its
stock.  Every issuance reserves all of its batch lines inside one
``BEGIN IMMEDIATE`` transaction with a conditional update
(``issued + pieces <= stock``); concurrent writers serialize on the SQLite
write lock and the losing reservation raises :class:`InventoryShortage`
without leaving any partial reservation.
"""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3

from ..domain import InputError, canonical


class InventoryShortage(InputError):
    """A requested batch cannot cover the line inside the issuance transaction."""

    def __init__(self, batch, requested, stock, issued):
        self.batch = batch
        self.requested = requested
        self.stock = int(stock)
        self.issued = int(issued)
        self.available = max(0, self.stock - self.issued)
        super().__init__(
            f'batch {batch}: requested {requested} pieces but only {self.available} '
            f'available (stock {self.stock}, already issued {self.issued})')


class KilnOrderBook:
    def __init__(self, storage):
        self.database = Path(storage)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS kiln_batch_stock(
                    batch TEXT PRIMARY KEY,
                    stock INTEGER NOT NULL CHECK(stock >= 0),
                    issued INTEGER NOT NULL DEFAULT 0 CHECK(issued >= 0 AND issued <= stock)
                );
                CREATE TABLE IF NOT EXISTS kiln_order_receipts(
                    token TEXT PRIMARY KEY,
                    commission TEXT NOT NULL,
                    temperature REAL,
                    status TEXT NOT NULL,
                    cursor INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kiln_order_lines(
                    token TEXT NOT NULL,
                    glaze TEXT NOT NULL,
                    batch TEXT NOT NULL,
                    pieces INTEGER NOT NULL CHECK(pieces > 0),
                    PRIMARY KEY(token, glaze),
                    FOREIGN KEY(token) REFERENCES kiln_order_receipts(token)
                );
                CREATE INDEX IF NOT EXISTS kiln_order_line_batch
                    ON kiln_order_lines(batch);
            ''')

    @contextmanager
    def connect(self):
        handle = sqlite3.connect(self.database, isolation_level=None, timeout=8)
        handle.execute('PRAGMA foreign_keys = ON')
        try:
            yield handle
        finally:
            handle.close()

    @contextmanager
    def session(self, write=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN DEFERRED')
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    def seed_stock(self, stock):
        """Insert initial stock for batches that do not exist yet (no overwrite)."""
        items = [(str(batch), int(amount)) for batch, amount in (stock or {}).items() if str(batch)]
        if not items:
            return
        with self.session(write=True) as db:
            db.executemany(
                'INSERT INTO kiln_batch_stock(batch, stock, issued) VALUES (?, ?, 0) '
                'ON CONFLICT(batch) DO NOTHING', items)

    def set_stock(self, batch, stock):
        """Create or replace a batch's stock (operator setup / tests)."""
        with self.session(write=True) as db:
            db.execute(
                'INSERT INTO kiln_batch_stock(batch, stock, issued) VALUES (?, ?, 0) '
                'ON CONFLICT(batch) DO UPDATE SET stock = excluded.stock',
                (str(batch), int(stock)))

    def stock_view(self):
        with self.connect() as db:
            rows = db.execute('SELECT batch, stock, issued FROM kiln_batch_stock ORDER BY batch').fetchall()
        return {batch: {'stock': stock, 'issued': issued, 'available': stock - issued}
                for batch, stock, issued in rows}

    def issued_total(self, batch):
        with self.connect() as db:
            row = db.execute('SELECT issued FROM kiln_batch_stock WHERE batch=?', (str(batch),)).fetchone()
        return int(row[0]) if row else 0

    def get_receipt(self, token):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM kiln_order_receipts WHERE token=?', (token,)).fetchone()
        return json.loads(row[0]) if row else None

    def commit_receipt(self, token, payload, lines, created_at):
        """Atomically reserve every batch line and store the signed receipt.

        ``lines`` is an iterable of ``(glaze, batch, pieces)``.  An empty batch
        string means the line is not tracked against a physical batch stock.
        Returns the stored payload (an earlier receipt for the same token is
        replayed without reserving twice).
        """
        with self.session(write=True) as db:
            existing = db.execute('SELECT payload FROM kiln_order_receipts WHERE token=?', (token,)).fetchone()
            if existing is not None:
                return json.loads(existing[0])
            for glaze, batch, pieces in lines:
                if not batch:
                    continue
                cursor = db.execute(
                    'UPDATE kiln_batch_stock SET issued = issued + ? '
                    'WHERE batch = ? AND issued + ? <= stock',
                    (int(pieces), str(batch), int(pieces)))
                if cursor.rowcount != 1:
                    row = db.execute('SELECT stock, issued FROM kiln_batch_stock WHERE batch=?',
                                     (str(batch),)).fetchone()
                    if row is None:
                        raise InventoryShortage(batch, pieces, 0, 0)
                    stock, issued = row
                    raise InventoryShortage(batch, pieces, stock, issued)
            db.execute(
                'INSERT INTO kiln_order_receipts(token, commission, temperature, status, cursor, '
                'created_at, payload) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (token, str(payload.get('commission', '')), payload.get('temperature'),
                 payload['status'], int(payload.get('cursor', 0)), int(created_at), canonical(payload)))
            db.executemany(
                'INSERT INTO kiln_order_lines(token, glaze, batch, pieces) VALUES (?, ?, ?, ?)',
                [(token, str(glaze), str(batch or ''), int(pieces)) for glaze, batch, pieces in lines])
            return payload

    def save_rejection(self, token, payload, created_at):
        """Persist a rejected decision for audit and idempotent replay."""
        with self.session(write=True) as db:
            db.execute(
                'INSERT OR IGNORE INTO kiln_order_receipts(token, commission, temperature, status, '
                'cursor, created_at, payload) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (token, str(payload.get('commission', '')), payload.get('temperature'),
                 'rejected', int(payload.get('cursor', 0)), int(created_at), canonical(payload)))
